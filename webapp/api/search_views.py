"""JSON searches behind the search pickers (forms.SearchPickerWidget), the location
filters of the list pages included. Each result carries `id`, `title`, `subtitle` and
`image_url`, the fields static/js/search_picker.js renders; user results also carry
`badge` (exact email match) and `is_favorite` (a favorite of the viewer)."""
from django.conf import settings
from django.db.models import Q, Case, Count, When, Value, IntegerField, Exists, OuterRef, Subquery
from django.db.models.functions import Lower
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone

from webapp.forms import USER_SEARCH_MIN_LENGTH
from webapp.models import (
    Event, EventDate, FavoriteUser, Location, LocationPerm, Festival, FestivalDate, FestivalLinkRequest,
    Member, Membership, Table, UserProfile,
)
from webapp.services.appointments import appointment_filter_locations
from webapp.services.game_loans import active_members, member_profiles
from webapp.services.tables import can_manage_roster
from webapp.services.festivals import days_off_calendar, linkable_events, open_festivals, unrequested, with_event_fit
from webapp.services.viewer import get_viewer

#: Maximum number of results returned by every search.
SEARCH_LIMIT = 12

#: Characters to type before the location search runs.
LOCATION_SEARCH_MIN_LENGTH = 2


def search_user_profiles(query, owner=None, excluded=(), within=None):
    """Users matching `query`, for the user picker.

    Every word must match the nickname, or the first/last name of users who
    chose to show their full name. A whole email address matches exactly:
    partial emails never match, so addresses can't be guessed piece by piece.
    The favorites of `owner` come right after an exact nickname match; the
    `excluded` ids (e.g. players already at the table) are left out; `within`,
    a queryset of profiles, narrows the search to them.
    """
    query = query.strip()
    if len(query) < USER_SEARCH_MIN_LENGTH:
        return UserProfile.objects.none()

    public_name = Q(show_full_name=True)
    words = Q()
    for word in query.split():
        words &= Q(nickname__icontains=word) | (public_name & (
            Q(user__first_name__icontains=word) | Q(user__last_name__icontains=word)))

    is_favorite = Exists(FavoriteUser.objects.filter(owner=owner, favorite=OuterRef('pk')))
    return ((within if within is not None else UserProfile.objects)
            .filter(user__is_active=True)
            .filter(words | Q(user__email__iexact=query))
            .exclude(pk__in=excluded)
            .select_related('user')
            .annotate(is_favorite=is_favorite)
            .annotate(rank=Case(
                When(nickname__iexact=query, then=Value(0)),
                When(is_favorite=True, then=Value(1)),
                When(nickname__istartswith=query, then=Value(2)),
                default=Value(3),
                output_field=IntegerField(),
            ))
            .order_by('rank', Lower('nickname'))[:SEARCH_LIMIT])


def favorite_user_profiles(owner):
    """The favorite users of `owner`, by nickname: the picker's quick picks."""
    return (UserProfile.objects
            .filter(favorited_by__owner=owner, user__is_active=True)
            .select_related('user')
            .order_by(Lower('nickname')))


def user_profile_result(profile):
    return {
        'id': profile.pk,
        'title': profile.nickname,
        'subtitle': profile.public_full_name,
        'image_url': profile.avatar_url,
    }


def _excluded_ids(request):
    """Ids listed in ?exclude=1,2,3 (e.g. the players already at the table)."""
    return [int(pk) for pk in request.GET.get('exclude', '').split(',') if pk.strip().isdigit()]


def _members_of_table(request, profile):
    """The profiles of the members (any membership) of the location of the table in
    ?members_of_table=, for who manages its players; None without the parameter, False when
    not allowed."""
    slug = request.GET.get('members_of_table')
    if not slug:
        return None
    table = Table.objects.visible_to(request.user).select_related('location').filter(slug=slug).first()
    if not table or not table.location or not can_manage_roster(profile, table):
        return False
    return member_profiles(table.location)


def user_search_view(request):
    """Users for the user picker. The email is never returned: `badge` only
    flags an exact email match. With `favorites=1` it returns the current
    user's favorites instead of searching. `members_of_table=<slug>` keeps only
    the members of that table's location (the add-player picker)."""
    if not request.user.is_authenticated:
        return JsonResponse({'results': []}, status=403)
    owner = request.user.user_profile
    excluded = _excluded_ids(request)
    within = _members_of_table(request, owner)
    if within is False:
        return JsonResponse({'results': []}, status=403)
    if request.GET.get('favorites'):
        favorites = favorite_user_profiles(owner).exclude(pk__in=excluded)
        if within is not None:
            favorites = favorites.filter(pk__in=within.values('pk'))
        return JsonResponse({'results': [
            {**user_profile_result(profile), 'is_favorite': True}
            for profile in favorites
        ]})
    query = request.GET.get('q', '').strip()
    return JsonResponse({'results': [
        {
            **user_profile_result(profile),
            'badge': profile.user.email.lower() == query.lower(),
            'is_favorite': profile.is_favorite,
        }
        for profile in search_user_profiles(query, owner, excluded, within)
    ]})


def location_result(location):
    return {
        'id': location.pk,
        'slug': location.slug,
        'title': location.name,
        'subtitle': location.city or '',
        'image_url': location.cover_url,
    }


def suggested_locations(user):
    """Quick picks of the location filters: the user's own locations (run, joined as a
    member or followed), else the busiest ones, anonymous visitors included."""
    if user.is_authenticated:
        profile = user.user_profile
        own = (Location.objects
               .filter(Q(creator=profile) | Q(managers=profile) | Q(followers__user_profile=profile)
                       | Q(pk__in=Membership.active_for(profile).values('member__location_id')))
               .distinct().order_by(Lower('name'), 'pk'))
        if own.exists():
            return own[:SEARCH_LIMIT]
    return (Location.objects
            .annotate(tables_count=Count('tables'))
            .filter(tables_count__gt=0)
            .order_by('-tables_count', Lower('name'))[:6])


def location_search_view(request):
    """Locations by name or city, optionally scoped to a public appointment role.
    With `suggested=1` it returns the quick picks instead of searching."""
    if request.GET.get('suggested'):
        return JsonResponse({'results': [location_result(location) for location in suggested_locations(request.user)]})
    query = request.GET.get('q', '').replace('\x00', '').strip()
    if len(query) < LOCATION_SEARCH_MIN_LENGTH:
        return JsonResponse({'results': []})
    locations = (appointment_filter_locations(request.GET.get('scope'))
                 .filter(Q(name__icontains=query) | Q(city__icontains=query))
                 .annotate(rank=Case(When(name__istartswith=query, then=Value(0)),
                                     default=Value(1), output_field=IntegerField()))
                 .order_by('rank', Lower('name'), 'pk')[:SEARCH_LIMIT])
    return JsonResponse({'results': [location_result(location) for location in locations]})


def member_result(member, *, include_email=False):
    profile = member.user_profile
    return {
        'id': member.pk,
        'title': f"{member.first_name} {member.last_name}",
        'subtitle': profile.nickname if profile else (member.email if include_email else ''),
        'image_url': profile.avatar_url if profile else settings.STATIC_URL + settings.DEFAULT_AVATAR_URL,
    }


def member_search_view(request, slug):
    """Members of a location, for its members-area or library-area staff/managers.

    Library-only staff (without the members scope) never see unlinked members' emails.
    """
    location = get_object_or_404(Location, slug=slug)
    if not request.user.is_authenticated:
        return JsonResponse({'results': []}, status=403)
    profile = request.user.user_profile
    has_members = location.has_permission(profile, LocationPerm.MEMBERS)
    has_library = location.has_permission(profile, LocationPerm.LIBRARY)
    if not (has_members or has_library):
        return JsonResponse({'results': []}, status=403)
    query = request.GET.get('q', '').strip()
    if not query:
        return JsonResponse({'results': []})
    words = Q()
    for word in query.split():
        words &= (Q(first_name__icontains=word) | Q(last_name__icontains=word)
                  | Q(user_profile__nickname__icontains=word))
    queryset = active_members(location) if request.GET.get('active') == '1' else location.members.all()
    members = (queryset.filter(words)
               .select_related('user_profile')
               .annotate(is_favorite=Exists(FavoriteUser.objects.filter(
                   owner=profile, favorite_id=OuterRef('user_profile_id'),
               )))
               .order_by(Lower('last_name'), Lower('first_name'))[:SEARCH_LIMIT])
    return JsonResponse({'results': [
        {**member_result(member, include_email=has_members), 'is_favorite': member.is_favorite}
        for member in members
    ]})


def creatable_location_search_view(request):
    """The locations where the user may create tables (`?for=tables`, the default) or events
    (`?for=events`), by name or city; `suggested=1` lists the user's own ones among them."""
    if request.GET.get('for') == 'events':
        locations = Location.event_creation_locations(request.user)
    else:
        locations = Location.table_creation_locations(request.user)
    if request.GET.get('suggested'):
        own = get_viewer(request).own_location_ids
        locations = locations.filter(pk__in=own).order_by(Lower('name'), 'pk')[:SEARCH_LIMIT]
        return JsonResponse({'results': [location_result(location) for location in locations]})
    query = request.GET.get('q', '').replace('\x00', '').strip()
    if len(query) < LOCATION_SEARCH_MIN_LENGTH:
        return JsonResponse({'results': []})
    locations = (Location.objects.filter(pk__in=locations.values('pk'))
                 .filter(Q(name__icontains=query) | Q(city__icontains=query))
                 .annotate(rank=Case(When(name__istartswith=query, then=Value(0)),
                                     default=Value(1), output_field=IntegerField()))
                 .order_by('rank', Lower('name'), 'pk')[:SEARCH_LIMIT])
    return JsonResponse({'results': [location_result(location) for location in locations]})


def linkable_event_result(event, festival_dates=None):
    """An event in a picker; with `festival_dates`, one with days outside them can't be picked and says which."""
    parts = [event.organizer_location.name] if event.organizer_location_id else []
    if event.schedule_label:
        parts.append(event.schedule_label)
    if not event.is_published:
        parts.append(str(event.get_status_display()))
    result = {
        'id': event.pk,
        'title': event.name,
        'subtitle': ' · '.join(parts),
        'image_url': event.cover_url,
    }
    if festival_dates is not None and (
            note := days_off_calendar([day.date for day in event.dates.all()], festival_dates)):
        result.update(disabled=True, note=note)
    return result


def linkable_event_search_view(request, slug):
    """Events a festival's managers may link or invite, for LinkableEventPickerWidget: those with
    every day in the festival calendar first, then those the user manages; last those with days
    outside it, which can't be picked and say which. The suggestions leave out the events over."""
    if not request.user.is_authenticated:
        return JsonResponse({'results': []}, status=403)
    festival = get_object_or_404(Festival, slug=slug)
    if not festival.can_manage(request.user):
        return JsonResponse({'results': []}, status=403)
    events = (linkable_events(request.user, festival)
              .exclude(festival_link_requests__festival=festival,
                       festival_link_requests__initiated_by=FestivalLinkRequest.FESTIVAL)
              .select_related('organizer_location').prefetch_related('dates')
              .annotate(outside=Exists(EventDate.objects.filter(event_id=OuterRef('pk'))
                                       .exclude(date__in=festival.dates.values('date')))))
    if request.GET.get('suggested'):
        managed = Exists(Event.objects.managed_by(request.user.user_profile).filter(pk=OuterRef('pk')))
        over = (Exists(EventDate.objects.filter(event_id=OuterRef('pk')))
                & ~Exists(EventDate.objects.filter(event_id=OuterRef('pk'), date__gte=timezone.localdate())))
        results = events.exclude(over).annotate(managed=managed).order_by('outside', '-managed', Lower('name'), 'pk')
    else:
        query = request.GET.get('q', '').replace('\x00', '').strip()
        if len(query) < LOCATION_SEARCH_MIN_LENGTH:
            return JsonResponse({'results': []})
        results = (events.filter(Q(name__icontains=query) | Q(organizer_location__name__icontains=query)
                                 | Q(city__icontains=query))
                   .annotate(rank=Case(When(name__istartswith=query, then=Value(0)), default=Value(1),
                                       output_field=IntegerField()))
                   .order_by('outside', 'rank', Lower('name'), 'pk'))
    festival_dates = list(festival.dates.values_list('date', flat=True))
    return JsonResponse({'results': [linkable_event_result(event, festival_dates) for event in results[:SEARCH_LIMIT]]})


def festival_result(festival, event_dates=None):
    """A festival in a picker; with `event_dates`, one that lacks some of them can't be picked and says which."""
    parts = [part for part in (festival.venue_label or festival.city, festival.schedule_label) if part]
    if not festival.is_published:
        parts.append(str(festival.get_status_display()))
    result = {
        'id': festival.pk,
        'title': festival.name,
        'subtitle': ' · '.join(parts),
        'image_url': festival.cover_url,
    }
    if event_dates and (note := days_off_calendar(event_dates, [day.date for day in festival.dates.all()])):
        result.update(disabled=True, note=note)
    return result


def linkable_festival_search_view(request, slug):
    """Festivals to come for FestivalPickerWidget: those an event's managers may ask to join
    (linkable_festivals, unrequested) first, the next ones first; then those without every day of the event,
    which can't be picked and say which days they lack."""
    if not request.user.is_authenticated:
        return JsonResponse({'results': []}, status=403)
    event = get_object_or_404(Event, slug=slug)
    if not (request.user.is_superuser or event.is_manager(request.user.user_profile)):
        return JsonResponse({'results': []}, status=403)
    next_day = FestivalDate.objects.filter(festival_id=OuterRef('pk'), date__gte=timezone.localdate())
    festivals = (with_event_fit(unrequested(open_festivals(request.user, event), event), event)
                 .select_related('venue_location').prefetch_related('dates')
                 .annotate(next_day=Subquery(next_day.order_by('date').values('date')[:1])))
    if request.GET.get('suggested'):
        results = festivals.order_by('-fits', 'next_day', Lower('name'), 'pk')
    else:
        query = request.GET.get('q', '').replace('\x00', '').strip()
        if len(query) < LOCATION_SEARCH_MIN_LENGTH:
            return JsonResponse({'results': []})
        results = (festivals.filter(Q(name__icontains=query) | Q(city__icontains=query)
                                  | Q(venue_name__icontains=query) | Q(venue_location__name__icontains=query))
                   .annotate(rank=Case(When(name__istartswith=query, then=Value(0)), default=Value(1),
                                       output_field=IntegerField()))
                   .order_by('-fits', 'rank', 'next_day', Lower('name'), 'pk'))
    event_dates = list(event.dates.values_list('date', flat=True))
    return JsonResponse({'results': [festival_result(festival, event_dates) for festival in results[:SEARCH_LIMIT]]})
