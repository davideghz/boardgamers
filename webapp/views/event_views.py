import datetime
import json
import logging
from itertools import groupby
from types import SimpleNamespace
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Exists, F, Max, Min, OuterRef, Prefetch, Q, Subquery
from django.core.paginator import Paginator
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.utils.translation import gettext_lazy as _, ngettext, pgettext_lazy
from django.views import View
from django.views.generic import DetailView, UpdateView

from webapp import emails
from webapp.forms import (
    EventTableForm, EventManageDataForm, OrganizedEventCreateForm, OrganizedEventForm, EventDateForm, EventDateTimesForm,
    AddEventManagerForm, AddSponsorLocationForm, AddTableCreatorForm, EventTableCreationForm, RequestFestivalLinkForm, TableLinkFormSet,
    EventDuplicateForm, EventGameForm, EventGameTagForm, EventLibrarySettingsForm,
)
from webapp.views.table_views import _links_formset_open, duplicate_dates_context, table_form_context
from meta.views import Meta
from phonenumber_field.phonenumber import to_python

from webapp.messages import MSG_VERIFY_EMAIL_BEFORE_PROCEEDING
from webapp.models import Event, Table, Player, Game, PlayArea, EventDate, Location, EventParticipantDate, EventGame, EventGameTag, LocationAccess, Festival, FestivalLinkRequest, UserProfile, GuestProfile
from webapp.services.appointments import with_matching_day, with_row_counts
from webapp.services import event_attendance
from webapp.services.attend import choosable_days, event_attend, is_held_only, with_gaps
from webapp.services.duplication import can_duplicate_event, duplicate_event, duplicate_event_draft, loses_venue_layout
from webapp.services.event_attendance import (
    EventActionError, attend_event, attendance_by_day, cancel_attendance, event_attendees,
)
from webapp.services.manager_todo import events_without_tables
from webapp.services.new_events import notify_new_event
from webapp.services.event_games import catalog_entries, effective_catalog, library_preview, library_queryset
from webapp.services.festival_catalog import festival_nav
from webapp.services.game_filters import game_filters
from webapp.services.festivals import (
    decide_link_request, linkable_festivals, open_festivals, request_or_link, set_festival, unrequested,
)
from webapp.services.station_conflicts import station_conflict_ids
from webapp.services.tables import (
    can_comment_event, can_delete_comment, can_manage_roster, can_moderate_comments, event_comment_badges,
)
from webapp.services.cancellation import event_cancel_blocker
from webapp.views.cancellation_views import Cancelled, cancelled_response
from webapp.views.ordered_items import (
    AREAS, CATEGORIES, STATIONS, OrderedItemDeleteView, OrderedItemsReorderView, OrderedItemsView, reorder,
)
from webapp.views.table_views import TABLE_BACK_PAGES, BaseTableDetailView, CommentPostMixin, warn_station_conflict

logger = logging.getLogger(__name__)


#: The tables the event page lists for a day; the program has them all
EVENT_PAGE_TABLES = 10


def _participant_list(attendees):
    """The people of {('profile' | 'guest', pk): days}, as the event page lists them: who (a profile
    or a guest), their name and their days in order, by name."""
    profiles = UserProfile.objects.in_bulk([pk for kind, pk in attendees if kind == 'profile'])
    guests = GuestProfile.objects.select_related('owner').in_bulk([pk for kind, pk in attendees if kind == 'guest'])
    people = []
    for (kind, pk), days in attendees.items():
        who = (profiles if kind == 'profile' else guests).get(pk)
        if who is not None:
            people.append(SimpleNamespace(
                profile=who if kind == 'profile' else None, guest=who if kind == 'guest' else None,
                name=who.nickname if kind == 'profile' else who.name, days=sorted(days)))
    return sorted(people, key=lambda person: person.name.lower())


#: The same event sent again within this time is the same click, not a second event
DOUBLE_SUBMIT_WINDOW = datetime.timedelta(minutes=2)


def _event_just_created(location, creator, event_data, date_data):
    """The event a double click on "Create event" has already created, if any.

    Both requests check the slug before either commits: the second one failed on the unique slug.
    Locking the creator makes it wait for the first, and then find its event. Call it in a transaction.
    """
    UserProfile.objects.select_for_update(no_key=True).only('pk').get(pk=creator.pk)
    return Event.objects.filter(
        organizer_location=location, creator=creator, created_at__gte=timezone.now() - DOUBLE_SUBMIT_WINDOW,
        name=event_data['name'], type=event_data['type'], description=event_data['description'],
        pk__in=EventDate.objects.filter(**date_data).values('event'),
    ).order_by('-pk').first()


class EventCreateView(LoginRequiredMixin, View):
    template_name = 'events/event_create.html'

    def get(self, request):
        locations = list(Location.event_creation_locations(request.user).order_by('name', 'pk'))
        if len(locations) == 1:
            return redirect('location-event-create', slug=locations[0].slug)
        return render(request, self.template_name, {
            'locations': locations,
            'meta': Meta(title=_('Create event')),
        })


@login_required
@transaction.atomic
def organized_event_create(request, slug):
    location = get_object_or_404(Location, slug=slug)
    if not location.can_create_events(request.user):
        raise PermissionDenied
    if not (request.user.user_profile.is_email_verified or request.user.is_superuser):
        # As creating a table (table_views._table_creation_refusal)
        messages.error(request, MSG_VERIFY_EMAIL_BEFORE_PROCEEDING, extra_tags="danger")
        return redirect('location-detail', location.slug)
    # At the location itself, with its tables and its game library: the management page changes them
    event = Event(organizer_location=location, creator=request.user.user_profile, venue_location=location,
                  layout_mode=Event.LayoutMode.VENUE, catalog_mode=Event.CATALOG_LOCATION)
    form = OrganizedEventCreateForm(request.POST if request.method == 'POST' else None, request.FILES or None,
                                    instance=event)
    date_form = EventDateForm(request.POST if request.method == 'POST' else None)
    can_manage = request.user.is_superuser or location.is_manager(request.user.user_profile)
    if request.method == 'POST':
        # Validate both forms without short-circuiting so error_summary lists every problem at once
        form_valid = form.is_valid()
        date_valid = date_form.is_valid()
        if form_valid and date_valid:
            created = _event_just_created(location, request.user.user_profile, form.cleaned_data, date_form.cleaned_data)
            if created:
                event = created
            else:
                event = form.save()
                EventDate.objects.create(event=event, **date_form.cleaned_data)
            messages.success(request, _('Event created as a draft.'))
            if can_manage:
                return redirect('event-manage', slug=event.slug)
            # A member's proposal: its page says it waits for the managers
            return redirect('event_detail', slug=event.slug)
    return render(request, 'events/location_event_form.html', {
        'location': location, 'form': form, 'date_form': date_form, 'can_manage_location_events': can_manage,
        'meta': Meta(title=_('Create event')),
    })


@login_required
def event_duplicate_view(request, slug):
    """Copies of a location's event on new dates, as drafts (services.duplication)."""
    source = get_object_or_404(Event.objects.select_related('organizer_location', 'venue_location', 'festival'),
                               slug=slug)
    if not can_duplicate_event(request.user.user_profile, source):
        raise PermissionDenied
    if not (request.user.user_profile.is_email_verified or request.user.is_superuser):
        messages.error(request, MSG_VERIFY_EMAIL_BEFORE_PROCEEDING, extra_tags="danger")
        return redirect('event_detail', slug=source.slug)
    form = EventDuplicateForm(request.POST if request.method == 'POST' else None, request.FILES or None,
                              instance=duplicate_event_draft(source))
    if request.method == 'POST' and form.is_valid():
        copies = duplicate_event(source, form.instance, form.cleaned_data['dates'], by=request.user.user_profile)
        messages.success(request, ngettext(
            "%(count)d event was created as a draft", "%(count)d events were created as drafts", len(copies),
        ) % {'count': len(copies)})
        return redirect('event-manage', slug=copies[0].slug)
    return render(request, 'events/location_event_form.html', {
        'form': form, 'duplicate_source': source, 'location': source.organizer_location,
        **duplicate_dates_context(request, source.start_date),
        'event_days': len(source.sorted_dates),
        'loses_venue_layout': loses_venue_layout(source),
        # Copied details stay locked unless the user unlocked them or must fix one of them
        'details_unlocked': request.POST.get('edit_details') == '1' or bool(set(form.errors) - {'dates'}),
        'meta': Meta(title=f"{_('Duplicate event')} – {source.name}"),
    })


@login_required
def location_manage_events(request, slug):
    location = get_object_or_404(Location, slug=slug)
    if not (request.user.is_superuser or location.is_manager(request.user.user_profile)):
        raise PermissionDenied
    # Drafts, upcoming or past (plan G3): each listed by its next day, or its last one when over
    show = request.GET.get('show')
    if show not in ('drafts', 'past'):
        show = 'upcoming'
    today = timezone.localdate()
    events = location.organized_events.select_related('venue_location', 'organizer_location', 'festival')
    upcoming_days = EventDate.objects.filter(event_id=OuterRef('pk'), date__gte=today)
    drafts = events.filter(status=Event.DRAFT)
    if show == 'drafts':
        events = drafts.annotate(matching_date=Subquery(upcoming_days.order_by('date').values('date')[:1]))
        events = events.order_by(F('matching_date').asc(nulls_last=True), '-created_at')
    elif show == 'past':
        events = with_matching_day(
            events.exclude(status=Event.DRAFT).exclude(Exists(upcoming_days)),
            EventDate.objects.filter(event_id=OuterRef('pk'), date__lt=today), newest_first=True,
        ).order_by('-matching_date')
    else:
        events = with_matching_day(events.exclude(status=Event.DRAFT), upcoming_days, newest_first=False)
        events = events.order_by('matching_date', 'matching_time')
    # «Senza tavoli», where the reminder of the events without tables leads (services/manager_todo.py)
    without_tables = events_without_tables(today).filter(organizer_location=location)
    without_tables_count = without_tables.count() if show == 'upcoming' else 0
    only_without_tables = show == 'upcoming' and request.GET.get('tables') == 'none'
    if only_without_tables:
        events = events.filter(pk__in=without_tables.values('pk'))
    events = [event for _kind, event in with_row_counts([('event', event) for event in events])]
    return render(request, 'locations/location_manage_events.html', {
        'location': location, 'events': events, 'show': show, 'past': show == 'past', 'draft_count': drafts.count(),
        'without_tables_count': without_tables_count, 'only_without_tables': only_without_tables,
        'tabs': [('drafts', _('Drafts')), ('upcoming', _('Upcoming')), ('past', pgettext_lazy('events', 'Past'))],
        'can_create': location.can_create_events(request.user),
        'meta': Meta(title=_('Organized events – %(name)s') % {'name': location.name}),
    })


class EventManagerMixin(LoginRequiredMixin):
    """Ensures the logged-in user is a manager of the event (resolved via slug kwarg)."""

    @transaction.atomic
    def dispatch(self, request, *args, **kwargs):
        # Check before running the view: anonymous users fall through to
        # LoginRequiredMixin, which redirects them to the login page.
        if request.user.is_authenticated:
            event = self._get_event()
            user_profile = request.user.user_profile
            if not (request.user.is_superuser or event.is_manager(user_profile)):
                raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def _get_event(self):
        if not hasattr(self, '_event_cache'):
            events = Event.objects.select_for_update() if self.request.method == 'POST' else Event.objects.all()
            self._event_cache = get_object_or_404(events, slug=self.kwargs['slug'])
        return self._event_cache


class EventOwnLayoutMixin:
    """Respect venue permissions after the event permission check."""

    def dispatch(self, request, *args, **kwargs):
        event = self._get_event()
        if event.layout_mode == Event.LayoutMode.VENUE:
            if request.method in ('GET', 'HEAD') and hasattr(self, 'get'):
                if event.can_manage_venue_layout(request.user):
                    return redirect(self.venue_management_view, slug=event.venue_location.slug)
                if self.venue_management_view == 'location-manage-stations':
                    resources = event.layout_stations_for(request.user)
                    heading = _('Venue stations')
                else:
                    resources = event.effective_play_areas()
                    heading = _('Venue play areas')
                return render(request, 'events/event_venue_layout_resources.html', {
                    'event': event, 'resources': resources, 'heading': heading,
                })
            if request.method == 'POST':
                raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class EventAreaManagerMixin(EventManagerMixin, EventOwnLayoutMixin):
    venue_management_view = 'location-manage-areas'


class EventStationManagerMixin(EventManagerMixin, EventOwnLayoutMixin):
    venue_management_view = 'location-manage-stations'


class EventSectionUnavailable(Http404):
    def __init__(self, event, title):
        super().__init__()
        self.event = event
        self.title = title


class EventPublicAccessMixin:
    """Resolve the event by slug, enforcing visibility (managers can preview
    their own unpublished events; with `proposer_preview`, so can the member who proposed a draft and
    the managers of the festival it belongs to or asks to join)."""
    proposer_preview = False
    previewed_by_proposer = False

    def get(self, request, *args, **kwargs):
        try:
            return super().get(request, *args, **kwargs)
        except Cancelled as cancelled:
            return cancelled_response(request, cancelled.item)
        except Http404 as error:
            title = _('Event unavailable')
            public_event = None
            if isinstance(error, EventSectionUnavailable) and error.event.is_published:
                title = error.title
                public_event = error.event
            response = render(request, 'events/event_not_found.html', {
                'title': title,
                'public_event': public_event,
                'meta': Meta(title=title),
            }, status=404)
            add_never_cache_headers(response)
            return response

    def get_object(self, queryset=None):
        event = super().get_object(queryset)
        user_profile = self.request.user.user_profile if self.request.user.is_authenticated else None
        if not event.is_published:
            if not (user_profile and (self.request.user.is_superuser or event.is_manager(user_profile))):
                if event.cancelled_publicly:
                    raise Cancelled(event)
            if not user_profile:
                raise Http404
            if not (self.request.user.is_superuser or event.is_manager(user_profile)):
                if not (self.proposer_preview and event.status == Event.DRAFT
                        and (event.creator_id == user_profile.pk or self._festival_preview(event, user_profile))):
                    raise Http404
                self.previewed_by_proposer = True
        return event

    @staticmethod
    def _festival_preview(event, user_profile):
        """A festival's managers see the page of a draft that is one of its initiatives, or asks to be."""
        return Festival.objects.filter(managers=user_profile).filter(
            Q(pk=event.festival_id) | Q(link_requests__event=event)).exists()


def _event_hero(event):
    """The event page's head. On top its organizer (a link), or its city. An event of a public
    festival belongs to it: the festival's band and bar on top (`festival`, `festival_nav`,
    festivals/_festival_band.html), then the event's head in the page (events/_initiative_head.html)
    with its own cover only: the festival's is in the band, its organizer's would be one image too
    many. Otherwise the hero (partials/_hero.html) with its own cover, or its organizer's."""
    festival = event.festival if event.festival_id and event.festival.is_published else None
    if festival:
        hero = {'festival': festival, 'festival_nav': festival_nav(festival),
                'hero_image': event.cover.url if event.cover else None}
    else:
        hero = {'festival': None, 'hero_image': event.cover_url if event.cover or (
            event.organizer_location_id and event.organizer_location.cover) else None}
    if event.organizer_location_id:
        hero.update(hero_kicker=event.organizer_location.name, hero_kicker_url=reverse(
            'location-detail', args=[event.organizer_location.slug]))
    elif event.venue.city:
        hero.update(hero_kicker=event.venue.city, hero_kicker_icon='map-pin')
    return hero


def tables_section(request, tables, days, today, user_profile):
    """«Tavoli» (events/_event_tables.html) on an event's or a festival's page, while they are open
    to the public: of `tables`, those of one day of `days` (`?day=`, else the next one, else the
    last), at most EVENT_PAGE_TABLES of them, or with `?tables=mine` all those the user joined.
    Their rows say «You're in», and «Overlaps» when two of them clash in time."""
    tables = (tables.select_related('game', 'play_area', 'physical_table', 'category', 'event__organizer_location')
              .prefetch_related('player_set')
              .order_by('date', 'time', 'pk'))
    mine = list(tables.filter(players=user_profile)) if user_profile else []
    overlapping = set()
    for i, table in enumerate(mine):
        for other in mine[i + 1:]:
            if table.overlaps_with(other):
                overlapping |= {table.pk, other.pk}

    try:
        day = datetime.date.fromisoformat(request.GET.get('day', ''))
    except ValueError:
        day = None
    if day not in days:
        day = next((d for d in days if d >= today), days[-1] if days else None)
    only_mine = bool(mine) and request.GET.get('tables') == 'mine'
    shown = mine if only_mine else (list(tables.filter(date=day)) if day else [])
    return {
        'tables_day': day,
        'tables_days': days if len(days) > 1 else [],
        'tables_shown': shown if only_mine else shown[:EVENT_PAGE_TABLES],
        'tables_more': 0 if only_mine else max(len(shown) - EVENT_PAGE_TABLES, 0),
        'only_my_tables': only_mine,
        'has_my_tables': bool(mine),
        'joined_table_ids': {table.pk for table in mine},
        'overlapping_table_ids': overlapping,
    }


class EventDetailView(EventPublicAccessMixin, CommentPostMixin, DetailView):
    """Slim event landing page: intro, sponsors, contacts + CTA to the program."""
    queryset = Event.objects.select_related('creator', 'organizer_location', 'venue_location', 'festival')
    template_name = 'events/event_detail.html'
    slug_field = 'slug'
    slug_url_kwarg = 'slug'
    proposer_preview = True
    comment_field = 'event'

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except Cancelled as cancelled:
            return cancelled_response(request, cancelled.item)

    def has_comments(self):
        """Comments on, and not the preview of a proposed draft: its member has none yet."""
        return self.object.comments_enabled and not self.previewed_by_proposer

    def can_comment(self, profile, is_manager=None):
        return self.has_comments() and can_comment_event(profile, self.object, is_manager)

    def get_comment_redirect(self):
        return redirect('event_detail', slug=self.object.slug)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        event = self.object
        user_profile = self.request.user.user_profile if self.request.user.is_authenticated else None
        participant = event.participants.filter(user_profile=user_profile).first() if user_profile else None
        is_participant = participant is not None
        today = timezone.localdate()
        is_concluded = event.is_concluded(today)
        # «Ludoteca»: only an event's own library, not the location's (that is on the location's page).
        # The member who proposed a draft sees its page only: the program and the games wait for publishing
        is_manager = bool(user_profile and event.is_manager(user_profile))
        own_library = not event.uses_location_library and not self.previewed_by_proposer
        library_games, library_total = (
            library_preview(event) if own_library and event.catalog_is_public else ([], 0))
        # Its managers learn why the page shows no library: private, or chosen but still empty
        library_hint = None
        if own_library and is_manager and not library_total:
            if effective_catalog(event).exists():
                library_hint = 'private'
            elif event.catalog_mode == Event.CATALOG_SELECTED:
                library_hint = 'empty'
        event_dates = with_gaps(event.sorted_dates)
        context.update({
            'previewed_by_proposer': self.previewed_by_proposer,
            'is_manager': is_manager,
            'duplicate_url': reverse('event-duplicate', args=[event.slug]) if is_manager and can_duplicate_event(
                user_profile, event) else None,
            'is_participant': is_participant,
            'event_join': (event.organizer_location.event_join_access(user_profile)
                           if event.organizer_location_id else LocationAccess()),
            'login_url': f"{reverse('login')}?{urlencode({'next': self.request.path})}",
            'just_joined': is_participant and self.request.session.pop(
                'event_just_joined', None) == event.pk,
            'needs_phone': is_participant and not user_profile.phone,
            'event_dates': event_dates,
            'today': today,
            'is_concluded': is_concluded,
            'library_games': library_games,
            'library_total': library_total,
            'library_hint': library_hint,
            **_event_hero(event),
            'library_url': reverse('event-games', args=[event.slug]),
            'library_manage_url': reverse('event-manage-games', args=[event.slug]),
            'games_program_url': reverse('event-program', args=[event.slug]),
            'game_query': f'?from_event={event.slug}',
            'can_view_program': event.can_view_program(self.request.user),
            # Public link to the program: only while table booking is on.
            'program_url': (
                reverse('event-program', kwargs={'slug': event.slug})
                if event.table_booking_enabled and not self.previewed_by_proposer else None),
            'show_custom_button': bool(event.custom_button_title and event.custom_button_url),
            'can_comment': self.can_comment(user_profile, is_manager),
        })
        if self.has_comments():
            comments = list(event.comments.select_related('author', 'author__user'))
            badges = event_comment_badges(event, comments)
            can_moderate = can_moderate_comments(user_profile, event=event, is_manager=is_manager)
            for comment in comments:
                comment.badge = badges.get(comment.author_id)
                comment.can_delete = can_delete_comment(user_profile, comment, can_moderate)
            context['comments'] = comments
        # «Partecipa»: in the banner; the side column ticks the days chosen
        attend_days = choosable_days(event, user_profile, participant, event_dates, today)
        days = {}
        if event.organizer_location_id:
            days = attendance_by_day([event], public=not (context['is_manager'] or self.request.user.is_superuser))
            context['selected_days'] = {day.pk for day in event_dates if day.selected}
            for day in attend_days:  # the tiles of components/attend_days_dialog.html
                day.expected = len(days.get(day.date, ())) if event.show_participants else None
        attendees = event_attendees(event, days)
        context['participants'] = _participant_list(attendees)
        context['participant_count'] = len(context['participants'])
        context['attend'] = event_attend(
            user_profile, event, days=attend_days, is_participant=is_participant, is_concluded=is_concluded,
            access=context['event_join'], held_only=is_held_only(event, participant))
        context['multiple_days'] = len(event_dates) > 1
        if context['program_url']:
            context.update(tables_section(self.request, Table.objects.filter(event=event),
                                          [day.date for day in event_dates], today, user_profile))
            context['can_create_event_table'] = bool(self.request.user.is_authenticated and (
                self.request.user.is_superuser or event.can_create_table(user_profile)))
            # An empty «Tavoli»: free play says who proposes the tables, its managers may choose it
            context['event_has_tables'] = event.tables.exists()
            context['event_table_access'] = event.table_creation_access(user_profile)
            context['program_label'] = _('Program as a grid, by area')
        context['meta'] = event.as_meta(self.request)
        event_data = event.structured_data(self.request)
        context['event_jsonld'] = (
            json.dumps(event_data, ensure_ascii=False) if event_data else None)
        return context

class EventGamesView(EventPublicAccessMixin, DetailView):
    """Public list of the games in the event's library."""
    queryset = Event.objects.select_related('organizer_location')
    template_name = 'events/event_games.html'
    slug_field = 'slug'
    slug_url_kwarg = 'slug'
    paginate_by = 16

    def get_object(self, queryset=None):
        # Until the managers publish it, only they can see it, as a preview.
        event = super().get_object(queryset)
        if not event.can_view_catalog(self.request.user):
            raise EventSectionUnavailable(event, _('Game catalog unavailable'))
        return event

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        event = self.object
        selections = EventGame.objects.filter(event=event)
        context.update(library_context(
            self.request, games=effective_catalog(event),
            entries=lambda games: catalog_entries(event, games),
            tags=list(event.game_tags.all()),
            places=list(event.sponsor_locations.only('id', 'name').order_by('name')),
            filter_tag=lambda games, tag: games.filter(pk__in=selections.filter(tags=tag).values('game_id')),
            filter_place=lambda games, sponsor: games.filter(
                pk__in=selections.filter(sponsor_locations=sponsor).values('game_id')),
            per_page=self.paginate_by,
        ))
        user = self.request.user
        # «Gestisci» for its managers, as on the event's page
        can_manage = user.is_authenticated and (user.is_superuser or event.is_manager(user.user_profile))
        context.update({
            'library_manage_url': reverse('event-manage-games', args=[event.slug]) if can_manage else None,
            'can_view_program': event.can_view_program(self.request.user),
            'is_concluded': event.is_concluded(),
            'games_program_url': reverse('event-program', args=[event.slug]),
            'game_query': f'?from_event={event.slug}',
            'places_label': _('Sponsor location'), 'places_all_label': _('All locations'),
            'meta': Meta(
                title=_("Library – %(name)s") % {'name': event.name},
                description=_("Board games available at %(name)s.") % {'name': event.name},
            ),
        })
        return context


def library_context(request, *, games, entries, tags=(), places=(), filter_tag=None, filter_place=None,
                    place_param='sponsor', per_page=16):
    """What a library page shows (events/_library.html), for an event or a festival: the `games`
    (a queryset), searched by name and filtered by the games' own data (services.game_filters:
    players, playtime, mode, complexity), by tag and by `places` (an event's sponsor locations,
    a festival's initiatives) with the GET parameter `place_param`, a page of them as
    `entries(games)` (CatalogEntry). The filters are chips with a menu (filter_menu_chip)."""
    def selected(options, raw_id):
        return next((option for option in options if raw_id and str(option.pk) == raw_id), None)

    selected_tag = selected(tags, request.GET.get('tag'))
    selected_place = selected(places, request.GET.get(place_param))
    q = request.GET.get('q', '').strip()
    total_count = games.count()
    filters, games = game_filters(games, request.GET)
    if q:
        games = games.filter(name__icontains=q)
    if selected_tag:
        games = filter_tag(games, selected_tag)
    if selected_place:
        games = filter_place(games, selected_place)
    paginator = Paginator(games, per_page)
    page_obj = paginator.get_page(request.GET.get('page'))
    return {
        'entries': entries(page_obj.object_list),
        'total_count': total_count,
        'tag_options': [(tag.pk, tag.name) for tag in tags],
        'place_options': [(place.pk, place.name) for place in places],
        'place_param': place_param,
        'selected_tag': selected_tag,
        'selected_place': selected_place,
        'game_filters': filters,
        'filter_query': {spec['param']: spec['selected'] for spec in filters if spec['selected']},
        'has_filters': bool(q or selected_tag or selected_place or any(spec['selected'] for spec in filters)),
        'reset_url': request.path,
        'q': q,
        'paginator': paginator,
        'page_obj': page_obj,
        'is_paginated': page_obj.has_other_pages(),
    }


def upcoming_events_queryset(limit=None, managed_event_ids=()):
    """Published events with at least one date today or later, ordered by their
    next upcoming date. Prefetches `dates` so Event.start_date/end_date are cheap.

    Drafts among `managed_event_ids` are included too, so their managers can
    find them before publishing; those still without dates come last."""
    today = timezone.localdate()
    visible = Q(status=Event.PUBLISHED)
    if managed_event_ids:
        visible |= Q(status=Event.DRAFT, pk__in=managed_event_ids)
    qs = (
        Event.objects.filter(visible)
        .annotate(
            next_date=Min('dates__date', filter=Q(dates__date__gte=today)),
            date_count=Count('dates'),
        )
        .filter(Q(next_date__isnull=False) | Q(status=Event.DRAFT, date_count=0))
        .select_related('organizer_location', 'venue_location', 'festival')  # read by every event card
        .prefetch_related('dates')
        .order_by(F('next_date').asc(nulls_last=True), 'name')
    )
    return qs[:limit] if limit else qs


def program_grid(tables, columns, col_key, unassigned_label):
    """A program's grid: `columns` ({'key', 'label', 'sub'}) × the tables' times; `col_key` gives a
    table's column, and the tables outside them go in a last column, `unassigned_label`."""
    UNASSIGNED = 'none'
    tables = list(tables)
    col_keys = {c['key'] for c in columns}
    if any(col_key(t) not in col_keys for t in tables):
        columns = columns + [{'key': UNASSIGNED, 'label': unassigned_label, 'sub': ''}]
    key_index = {c['key']: i for i, c in enumerate(columns)}
    rows = []
    for slot_time in sorted({t.time for t in tables}):
        cells = [[] for _ in columns]
        for t in tables:
            if t.time == slot_time:
                idx = key_index.get(col_key(t), key_index.get(UNASSIGNED))
                if idx is not None:
                    cells[idx].append(t)
        rows.append({'time': slot_time, 'cells': cells})
    return {'columns': columns, 'rows': rows}


def _build_program_grid(event, tables, selected_area, *, user):
    """Build a station/area × time grid. Columns adapt to the most granular
    structure available: stations, else play areas, else a single 'General'
    column ("area generale" fallback)."""
    assigned_stations = {table.physical_table_id for table in tables if table.physical_table_id}
    stations = event.layout_stations_for(user, include=assigned_stations).select_related('play_area')
    if selected_area:
        stations = stations.filter(play_area=selected_area)
    stations = list(stations)

    if stations:
        columns = [{'key': f's{s.id}', 'label': s.name,
                    'sub': s.play_area.name if s.play_area_id else ''} for s in stations]

        def col_key(t):
            return f's{t.physical_table_id}' if t.physical_table_id else 'none'
    else:
        areas = list(event.effective_play_areas())
        if selected_area:
            areas = [a for a in areas if a.id == selected_area.id]
        columns = [{'key': f'a{a.id}', 'label': a.name, 'sub': ''} for a in areas]

        def col_key(t):
            return f'a{t.play_area_id}' if t.play_area_id else 'none'

    return program_grid(tables, columns, col_key, _('No station') if columns else _('General'))


def event_program_filters(event, user):
    """An event's areas, categories and grid by station, for program_context: its program's, and its
    festival's when it is the event chosen there."""
    return {
        # Effective area: from the assigned station, or the table's own area
        'areas': list(event.effective_play_areas()),
        'area_filter': lambda qs, area: qs.filter(
            Q(physical_table__play_area=area) | Q(physical_table__isnull=True, play_area=area)),
        'categories': list(event.table_categories.all()),
        'build_grid': lambda tables, area: _build_program_grid(event, tables, area, user=user),
    }


def program_context(request, *, dates, tables, areas=(), area_filter=None, categories=(), build_grid,
                    can_view_private_conflicts=False):
    """What a program page shows (events/_program.html), for an event or a festival: its days
    (`dates`, objects with a `date`), the `tables` (a queryset), the filters by area (`areas`, objects
    with `id` and `name`, applied by `area_filter`), by category and by game, the agenda and the
    grid (`build_grid(tables, selected_area)`)."""
    today = timezone.localdate()

    # ── Date filtering ────────────────────────────────────────────────
    event_dates = dates
    show_past = request.GET.get('show_past') == '1'

    # "All days" (date=all) lists every day one after the other; it's the
    # default until the event starts. Single-day events don't need it.
    has_many_dates = len(event_dates) > 1
    selected_date_str = request.GET.get('date')
    selected_date = None
    all_days = False
    if selected_date_str == 'all':
        all_days = has_many_dates
    elif selected_date_str:
        try:
            selected_date = datetime.date.fromisoformat(selected_date_str)
        except ValueError:
            pass
    elif has_many_dates and event_dates[0].date > today:
        all_days = True

    if not selected_date and not all_days:
        future_dates = event_dates.filter(date__gte=today)
        if future_dates.exists():
            selected_date = future_dates.first().date
        elif event_dates.exists():
            selected_date = event_dates.first().date

    # Days that have at least one table: an empty day points to the first one.
    table_dates = set(tables.values_list('date', flat=True))
    first_table_date = next(
        (d.date for d in event_dates if d.date >= today and d.date in table_dates), None)

    # Dates shown in pills (past hidden unless show_past)
    visible_dates = event_dates if show_past else event_dates.filter(date__gte=today)
    has_past_dates = event_dates.filter(date__lt=today).exists()

    # ── Area, category and game filtering ─────────────────────────────
    def selected(options, raw_id):
        return next((option for option in options if raw_id and str(option.id) == raw_id), None)

    selected_area = selected(areas, request.GET.get('area'))
    selected_category = selected(categories, request.GET.get('category'))
    selected_game_id = request.GET.get('game')
    selected_game = None
    if selected_game_id:
        try:
            selected_game_id = int(selected_game_id)
            selected_game = Game.objects.filter(id=selected_game_id).first()
            if not selected_game:
                selected_game_id = None
        except (ValueError, TypeError):
            selected_game_id = None

    # ── Tables queryset ───────────────────────────────────────────────
    tables_qs = (
        tables
        .select_related('game', 'author', 'author__user', 'play_area', 'physical_table', 'category',
                        'event__organizer_location')
        .prefetch_related(
            Prefetch('player_set', queryset=Player.objects.select_related('user_profile__user', 'guest_profile'))
        )
    )
    if selected_date:
        tables_qs = tables_qs.filter(date=selected_date)
    elif all_days:
        tables_qs = tables_qs.filter(date__in=[d.date for d in visible_dates])
    if selected_area:
        tables_qs = area_filter(tables_qs, selected_area)
    if selected_game_id:
        tables_qs = tables_qs.filter(game_id=selected_game_id)
    if selected_category:
        tables_qs = tables_qs.filter(category=selected_category)

    tables_qs = tables_qs.order_by('date', 'time')

    tables_list = list(tables_qs)
    conflict_ids = station_conflict_ids(tables_list, public_only=not can_view_private_conflicts)
    for t in tables_list:
        t.has_conflict = t.id in conflict_ids

    # ── View mode: vertical agenda (default) or the grid ──────────────
    # The grid is per day, so "all days" is always an agenda; its «Grid» opens the first day
    # with tables.
    view_mode = 'grid' if request.GET.get('view') == 'grid' and not all_days else 'list'
    grid_date = selected_date or first_table_date or next((d.date for d in visible_dates), None)
    agenda_days = [
        {
            'date': day,
            'slots': [
                {'time': slot_time, 'tables': list(group)}
                for slot_time, group in groupby(day_tables, key=lambda tb: tb.time)
            ],
        }
        for day, day_tables in groupby(tables_list, key=lambda tb: tb.date)
    ]
    grid = build_grid(tables_list, selected_area) if view_mode == 'grid' else None

    # ── Games present in the program (for the game filter) ────────────
    game_ids = tables.filter(game__isnull=False).values_list('game_id', flat=True).distinct()
    games_in_event = Game.objects.filter(id__in=game_ids).order_by('name')

    active_filter_count = sum(bool(f) for f in (selected_area, selected_category, selected_game))

    return {
        'event_dates': event_dates,
        'visible_dates': visible_dates,
        'has_past_dates': has_past_dates,
        'show_past': show_past,
        'play_areas': areas,
        'selected_date': selected_date,
        'all_days': all_days,
        'has_many_dates': has_many_dates,
        'selected_area': selected_area,
        'selected_game': selected_game,
        'categories': categories,
        'selected_category': selected_category,
        # «Azzera» when one is on; the day is navigation, not a filter
        'active_filter_count': active_filter_count,
        'view_mode': view_mode,
        'view_qs': '&view=grid' if view_mode == 'grid' else '',
        'grid_date': grid_date,
        'agenda_days': agenda_days,
        'grid': grid,
        'has_tables': bool(tables_list),
        # Empty state: no tables at all, the filters hide the day's tables, or the day is empty.
        'event_has_tables': bool(table_dates),
        'filters_hide_tables': bool(active_filter_count) and (
            selected_date in table_dates if selected_date
            else any(d.date in table_dates for d in visible_dates)),
        'first_table_date': first_table_date if first_table_date != selected_date else None,
        'has_conflicts': bool(conflict_ids),
        # The filters as chips with a menu (filter_menu_chip): (value, label)
        'area_options': [(area.id, area.name) for area in areas],
        'areas_label': _('Area'),
        'all_areas_label': _('All areas'),
        'category_options': [(category.id, category.name) for category in categories],
        'game_options': list(games_in_event.values_list('id', 'name')),
        'today': today,
    }


class EventProgramView(EventPublicAccessMixin, DetailView):
    """The event program: vertical time agenda with date/area/game filters."""
    model = Event
    template_name = 'events/event_program.html'
    slug_field = 'slug'
    slug_url_kwarg = 'slug'

    def get_object(self, queryset=None):
        event = super().get_object(queryset)
        if not event.can_view_program(self.request.user):
            raise EventSectionUnavailable(event, _('Program unavailable'))
        return event

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        event = self.object
        user_profile = self.request.user.user_profile if self.request.user.is_authenticated else None
        is_manager = bool(user_profile and event.is_manager(user_profile))
        context.update(program_context(
            self.request, dates=event.dates.all(), tables=Table.objects.filter(event=event),
            **event_program_filters(event, self.request.user),
            can_view_private_conflicts=is_manager or self.request.user.is_superuser,
        ))
        # An event of a public festival keeps the festival's band and bar, as its page
        hero = _event_hero(event)
        if hero['festival']:
            context.update(festival=hero['festival'], festival_nav=hero['festival_nav'])
        context.update({
            'event': event,
            'is_manager': is_manager,
            'can_create_table': bool(user_profile and event.can_create_table(user_profile)),
            'is_concluded': event.is_concluded(context['today']),
            'program_back_url': event.get_absolute_url(),
            'program_back_label': _('Back to the event'),
        })
        context['meta'] = event.as_meta(self.request)
        return context


class EventJoinView(LoginRequiredMixin, View):
    """Register the logged-in user as a participant of the event."""

    def post(self, request, slug):
        event = get_object_or_404(Event, slug=slug)
        try:
            outcome = attend_event(request.user.user_profile, event, request.POST.getlist('days'))
        except EventActionError as error:
            return _event_action_refused(request, event, error)
        return _event_action_done(request, event, outcome)


class EventLeaveView(LoginRequiredMixin, View):
    """Unregister the logged-in user from the event (not allowed once it ended)."""

    def post(self, request, slug):
        event = get_object_or_404(Event, slug=slug)
        try:
            outcome = cancel_attendance(request.user.user_profile, event)
        except EventActionError as error:
            return _event_action_refused(request, event, error)
        return _event_action_done(request, event, outcome)


def _event_action_refused(request, event, error):
    if error.code == 'unknown_event':
        raise Http404
    if error.code in ('members_only', 'participation_off'):
        raise PermissionDenied
    if error.code == 'event_concluded':
        messages.info(request, error.message)
    else:
        messages.error(request, error.message, extra_tags="danger" if error.code == 'email_not_verified' else '')
    return redirect('event_detail', slug=event.slug)


def _event_action_done(request, event, outcome):
    if outcome == event_attendance.JOINED:
        # Shown once by the detail page as a confirmation modal with the share CTA
        request.session['event_just_joined'] = event.pk
    elif outcome == event_attendance.SAVED:
        messages.success(request, _('Your dates were saved.'))
    elif outcome == event_attendance.ALREADY_IN:
        messages.info(request, _("You are already registered for this event."))
    elif outcome == event_attendance.LEFT:
        messages.success(request, _('Your participation was cancelled.'))
    elif outcome == event_attendance.HELD:
        messages.info(request, _('You are still attending on the days of your tables: leave them to cancel.'))
    return redirect('event_detail', slug=event.slug)


class EventSavePhoneView(LoginRequiredMixin, View):
    """Save the phone number a participant enters from the event page banner."""

    def post(self, request, slug):
        get_object_or_404(Event, slug=slug)
        user_profile = request.user.user_profile
        raw = (request.POST.get('phone') or '').strip()
        # intl-tel-input posts E.164, but validate server-side too: parse with
        # region IT so national numbers still work if JS is disabled.
        number = to_python(raw, region='IT') if raw else None
        if number and number.is_valid():
            user_profile.phone = number
            user_profile.save(update_fields=['phone'])
            messages.success(request, _("Phone number saved."))
        else:
            messages.error(request, _("Please enter a valid phone number."))
        return redirect('event_detail', slug=slug)


class EventTableDetailView(BaseTableDetailView):
    template_name = 'tables/table_detail.html'  # the same page as a location's table, with `event`
    slug_field = 'slug'
    slug_url_kwarg = 'table_slug'

    def get_queryset(self):
        qs = super().get_queryset()
        return qs.filter(event__slug=self.kwargs['event_slug'])

    def dispatch(self, request, *args, **kwargs):
        event = get_object_or_404(Event, slug=kwargs['event_slug'])
        if not event.is_published:
            user_profile = request.user.user_profile if request.user.is_authenticated else None
            if not (request.user.is_superuser or (user_profile and event.is_manager(user_profile))):
                if event.cancelled_publicly:
                    return cancelled_response(request, event)
                raise Http404
        return super().dispatch(request, *args, **kwargs)

    def get_comment_redirect(self):
        return redirect('event_table_detail',
                        event_slug=self.kwargs['event_slug'],
                        table_slug=self.object.slug)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        event = get_object_or_404(Event, slug=self.kwargs['event_slug'])
        user_profile = self.request.user.user_profile if self.request.user.is_authenticated else None
        table = self.get_object()
        # Phone buttons on participants: for who runs the table (its author, the event managers);
        # in a legacy event, for its table staff too, on every table
        manages_table = bool(user_profile and can_manage_roster(user_profile, table))
        can_view_player_phones = bool(
            self.request.user.is_superuser
            or (user_profile and (
                manages_table
                or (not event.organizer_location_id and event.can_create_table(user_profile))
            ))
        )
        # Who may join is the organizing location's rule for its events
        organizer = event.organizer_location
        # Back to where the table was opened: the festival's page or program, when the event is
        # part of a public festival; else the event
        back = ('event_detail', event.slug, event.name)
        festival = event.festival
        came_from = self.request.GET.get('from')
        if festival and festival.is_published and came_from in TABLE_BACK_PAGES:
            back = (('festival-program', festival.slug, _('Program')) if came_from == 'festival-program'
                    else ('festival-detail', festival.slug, festival.name))
        context.update({
            'event': event,
            'back': back,
            'table_join': organizer.event_join_access(user_profile) if organizer else LocationAccess(),
            'join_location': organizer,
            'is_event_manager': self.is_table_host,  # an event table: its host is the event
            'can_manage_roster': manages_table,
            'can_view_player_phones': can_view_player_phones,
        })
        return context


@login_required
@transaction.atomic
def event_table_create_view(request, event_slug):
    event = get_object_or_404(Event.objects.select_for_update() if request.method == 'POST' else Event, slug=event_slug)
    user_profile = request.user.user_profile

    if not event.can_create_table(user_profile) and not request.user.is_superuser:
        messages.error(request, _("You don't have permission to create tables at this event."), extra_tags="danger")
        return redirect('event_detail', slug=event_slug)

    if not (user_profile.is_email_verified or request.user.is_superuser):
        # As at a location (table_views._table_creation_refusal)
        messages.error(request, MSG_VERIFY_EMAIL_BEFORE_PROCEEDING, extra_tags="danger")
        return redirect('event_detail', slug=event_slug)

    if not event.dates.exists():
        messages.error(request, _("You must define at least one date for the event before creating tables."), extra_tags="danger")
        return redirect('event_detail', slug=event_slug)

    initial = {'event': event}
    if date_param := request.GET.get('date'):
        initial['date'] = date_param
    if area_param := request.GET.get('area'):
        try:
            initial['play_area'] = event.effective_play_areas().get(id=area_param)
        except (PlayArea.DoesNotExist, ValueError):
            pass

    if request.method == 'POST':
        form = EventTableForm(request.POST, request.FILES, event=event, user=request.user)
        link_formset = TableLinkFormSet(request.POST)
        if form.is_valid() and link_formset.is_valid():
            table = form.save(commit=False)
            table.author = user_profile
            table.event = event
            table.save()
            form.save_m2m()
            link_formset.instance = table
            link_formset.save()
            if request.POST.get("join_table"):
                # Not players.add(): it bulk-creates the seat, and the seat's signals would not hold
                # the event's day (services/presence.py)
                Player.objects.create(table=table, user_profile=user_profile)
            messages.success(request, _("Table was created successfully"))
            warn_station_conflict(request, table)
            return redirect('event_table_detail', event_slug=event_slug, table_slug=table.slug)
    else:
        form = EventTableForm(initial=initial, event=event, user=request.user)
        link_formset = TableLinkFormSet()

    return render(request, 'tables/table_add_or_edit.html', {
        'form': form,
        'event': event,
        'meta': Meta(title=_('New table')),
        'link_formset': link_formset,
        'links_formset_open': _links_formset_open(link_formset),
        **table_form_context(form, is_create=True, event=event, user=request.user),
    })


@login_required
@transaction.atomic
def event_table_update_view(request, event_slug, table_slug):
    event = get_object_or_404(Event.objects.select_for_update() if request.method == 'POST' else Event, slug=event_slug)
    table = get_object_or_404(Table, slug=table_slug, event=event)
    user_profile = request.user.user_profile

    if not can_manage_roster(user_profile, table):
        messages.error(request, _("You don't have permission to edit this table."), extra_tags="danger")
        return redirect('event_table_detail', event_slug=event_slug, table_slug=table_slug)

    if request.method == 'POST':
        form = EventTableForm(request.POST, request.FILES, instance=table, event=event, user=request.user)
        link_formset = TableLinkFormSet(request.POST, instance=table)
        if form.is_valid() and link_formset.is_valid():
            table = form.save(commit=False)
            table.event = event
            table.save()
            form.save_m2m()
            link_formset.save()
            messages.success(request, _("Table was updated successfully"))
            warn_station_conflict(request, table)
            return redirect('event_table_detail', event_slug=event_slug, table_slug=table.slug)
    else:
        form = EventTableForm(instance=table, event=event, user=request.user)
        link_formset = TableLinkFormSet(instance=table)

    return render(request, 'tables/table_add_or_edit.html', {
        'form': form,
        'event': event,
        'table': table,
        'meta': Meta(title=_('Edit table')),
        'link_formset': link_formset,
        'links_formset_open': _links_formset_open(link_formset),
        **table_form_context(form, is_create=False, event=event, user=request.user),
    })


class EventManageIndexView(LoginRequiredMixin, DetailView):
    model = Event
    template_name = 'events/event_manage_index.html'
    slug_field = 'slug'
    slug_url_kwarg = 'slug'

    def get_object(self, queryset=None):
        event = super().get_object(queryset)
        user_profile = self.request.user.user_profile if self.request.user.is_authenticated else None
        if not (self.request.user.is_superuser or (user_profile and event.is_manager(user_profile))):
            raise Http404
        return event

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        event = self.object
        context['meta'] = Meta(title=f"{_('Manage event')} – {event.name}")
        context['catalog_count'] = effective_catalog(event).count()
        context['can_manage_venue_layout'] = (
            event.layout_mode == Event.LayoutMode.VENUE and event.can_manage_venue_layout(self.request.user)
        )
        context['station_count'] = event.layout_stations_for(self.request.user).count()
        if event.status == Event.DRAFT:
            context['missing_publish_requirements'] = event.missing_publish_requirements()
        elif event.is_published:
            # Spelled out in the "back to draft" confirmation: these people lose the page.
            participant_count, table_count = event.participants.count(), event.tables.count()
            confirm = [str(_('Back to draft? The event will disappear from the event list and its page will no '
                             'longer be reachable.'))]
            if participant_count:
                confirm.append(ngettext('%(n)s registered participant will lose access.',
                                        '%(n)s registered participants will lose access.',
                                        participant_count) % {'n': participant_count})
            if table_count:
                confirm.append(ngettext('%(n)s table is scheduled.', '%(n)s tables are scheduled.',
                                        table_count) % {'n': table_count})
            context['unpublish_confirm'] = ' '.join(confirm)
        if event.status in (Event.DRAFT, Event.PUBLISHED):
            context['cancel_blocker'] = event_cancel_blocker(event)
            if not context['cancel_blocker']:
                context['cancel_url'] = reverse('event-manage-cancel', args=[event.slug])
        context['has_festival_page'] = has_festival_page(event)
        if context['has_festival_page'] and not event.festival_id:
            link_requests = festival_link_requests(event)
            context['festival_link_count'] = len(link_requests)
            # The festivals' invitations wait for an answer from these managers: on top, as a to-do
            context['festival_invitation_count'] = sum(
                link_request.initiated_by == FestivalLinkRequest.FESTIVAL for link_request in link_requests)
        return context


def has_festival_page(event):
    """Whether the event's panel has «Festival»: linked to one, or organized and open to one."""
    return bool(event.festival_id) or (
        bool(event.organizer_location_id) and event.status in (Event.DRAFT, Event.PUBLISHED))


def festival_link_requests(event):
    """The festivals' invitations and the event's requests waiting for an answer."""
    return list(event.festival_link_requests.awaiting_answer()
                .select_related('festival__venue_location', 'created_by').prefetch_related('festival__dates'))


class EventManageFestivalView(EventManagerMixin, View):
    """«Festival» in the event's panel: the festival it is linked to, to leave it; else the invitations
    and requests waiting and «Link to a festival». Its own page, so the panel of the many events that
    have nothing to do with a festival stays short."""

    def get(self, request, slug):
        event = self._get_event()
        if not has_festival_page(event):
            raise Http404
        context = {'event': event, 'meta': Meta(title=f"{_('Festival')} – {event.name}")}
        if not event.festival_id:
            context['festival_link_requests'] = festival_link_requests(event)
            # Offered when a festival is to come: those without every day of the event are listed too,
            # with the days missing, so its managers know they are there
            festivals = unrequested(open_festivals(request.user, event), event)
            if festivals.exists():
                context['festival_request_form'] = RequestFestivalLinkForm(event, festivals)
        return render(request, 'events/event_manage_festival.html', context)


class EventVenueLayoutRequestView(EventManagerMixin, View):
    def post(self, request, slug):
        event = self._get_event()
        if not event.has_external_venue:
            raise Http404
        action = request.POST.get('action')
        if action == 'request' and event.venue_layout_requested_from_id is None:
            event.venue_layout_requested_from_id = event.venue_location_id
            message = _('Layout request sent to the venue.')
        elif action == 'cancel' and event.venue_layout_requested_from_id and not event.venue_layout_approved:
            event.venue_layout_requested_from_id = None
            message = _('Layout request withdrawn.')
        elif action in ('request', 'cancel'):
            # Submitted twice, or from a stale page: the dashboard shows the current state.
            return redirect('event-manage', slug=slug)
        else:
            return HttpResponseBadRequest()
        event.save(update_fields=['venue_layout_requested_from', 'updated_at'])
        messages.success(request, message)
        return redirect('event-manage', slug=slug)


class EventPublishView(EventManagerMixin, View):
    """Publish a draft event right away. Admins hear about it, so they can block
    an abusive one after the fact."""

    def post(self, request, slug):
        event = self._get_event()
        if event.status == Event.BLOCKED:
            messages.error(request, _("This event was blocked by an admin and can't be published."),
                           extra_tags="danger")
        elif event.is_cancelled:
            messages.error(request, _("This event was cancelled: restore it before publishing it."),
                           extra_tags="danger")
        elif event.is_published:
            messages.info(request, _("This event is already published."))
        elif missing := event.missing_publish_requirements():
            messages.error(request, _("Before publishing: %(missing)s.") % {
                'missing': ', '.join(str(item).lower() for item in missing)}, extra_tags="danger")
        else:
            event.status = Event.PUBLISHED
            event.save(update_fields=['status', 'updated_at'])
            notify_new_event(event, request.user.user_profile)
            # The event is already published: a mail error must not turn it into a 500.
            try:
                emails.send_admin_notification_event_published(event, request.user.user_profile)
            except Exception:
                logger.exception("Could not notify the admin about event %s", event.pk)
            messages.success(request, _("Your event is published and visible to everyone."))
        return redirect('event-manage', slug=slug)


class EventUnpublishView(EventManagerMixin, View):
    """Bring a published event back to draft, hiding it from everyone but its managers."""

    def post(self, request, slug):
        event = self._get_event()
        if event.is_published:
            event.status = Event.DRAFT
            event.save(update_fields=['status', 'updated_at'])
            messages.success(request, _("The event is back to draft and no longer visible to the public."))
        return redirect('event-manage', slug=slug)


class EventFreePlayView(EventManagerMixin, View):
    """«Scegli il gioco libero» from the event page's empty «Tavoli»: the participants propose the
    tables (`Event.tables_mode`, which the event's data form changes too)."""

    def post(self, request, slug):
        event = self._get_event()
        if not event.organizer_location_id:  # only its table staff creates tables
            raise Http404
        opened = not event.participants_create_tables
        event.set_tables_mode(Event.TABLES_PARTICIPANTS)
        event.save(update_fields=[*Event.TABLES_MODE_FIELDS, 'updated_at'])
        if not opened:
            message = _('Free play: the participants propose the tables.')
        elif event.table_creation_rule == Location.PERM_MEMBERS_ONLY:
            message = _('Free play: the participants propose the tables. Now the members can create them.')
        else:
            message = _('Free play: the participants propose the tables. Now anyone can create them.')
        messages.success(request, message)
        return redirect(reverse('event_detail', args=[slug]) + '#event-tables')


class EventFestivalUnlinkView(EventManagerMixin, View):
    """Let the organizer take the event out of the festival it is linked to."""

    def post(self, request, slug):
        event = self._get_event()
        # The page may be stale: only leave the festival it showed.
        if event.festival_id is None or request.POST.get('festival') != str(event.festival_id):
            messages.error(request, _('The event is no longer linked to this festival.'))
        else:
            set_festival(event, event.festival, request.user, unlink=True)
            event.refresh_from_db(fields=['festival'])
            messages.success(request, _('Event unlinked.'))
        # A cancelled event out of its festival has nothing left there
        return redirect('event-manage-festival' if has_festival_page(event) else 'event-manage', slug=slug)


#: What request_or_link did, as the user is told on either side
LINK_OUTCOME_MESSAGES = {
    FestivalLinkRequest.EVENT: {
        'linked': _('Event linked to the festival.'),
        'already_requested': _('A request is already waiting for this festival.'),
        'requested': _('Request sent to the festival organizers.'),
    },
    FestivalLinkRequest.FESTIVAL: {
        'linked': _('Event linked.'),
        'already_requested': _('An invitation is already waiting for this event.'),
        'requested': _('Invitation sent to the organizing location.'),
    },
}


def link_outcome_message(request, outcome, side):
    send = messages.info if outcome == 'already_requested' else messages.success
    send(request, LINK_OUTCOME_MESSAGES[side][outcome])


def answer_link_request(request, link_request, side):
    """Accept, decline or withdraw `link_request` for `side` with the posted `action`, telling the
    user how it went. The festival's, the event's and the location's pages all answer through it.
    Returns a 400 response for an action that does not fit the request, else None."""
    try:
        messages.success(request, decide_link_request(link_request, request.user, request.POST.get('action'),
                                                      side=side))
    except ValueError:
        return HttpResponseBadRequest()
    except ValidationError as error:
        messages.error(request, error.messages[0])
    return None


class EventFestivalRequestView(EventManagerMixin, View):
    """Ask to link an organized event to a festival (links immediately if the user manages both)."""

    def post(self, request, slug):
        event = self._get_event()
        if not event.organizer_location_id:
            raise Http404
        try:
            festival_id = int(request.POST['festival'])
        except (KeyError, ValueError):
            messages.error(request, _('Select a festival.'))
            return redirect('event-manage-festival', slug=slug)
        festival = get_object_or_404(linkable_festivals(request.user, event), pk=festival_id)
        try:
            outcome = request_or_link(event, festival, request.user, initiated_by=FestivalLinkRequest.EVENT)
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            link_outcome_message(request, outcome, FestivalLinkRequest.EVENT)
        return redirect('event-manage-festival', slug=slug)


class EventFestivalRequestDecisionView(EventManagerMixin, View):
    """Accept or decline a festival invitation, or withdraw an outgoing request."""

    def post(self, request, slug, pk):
        link_request = get_object_or_404(self._get_event().festival_link_requests, pk=pk)
        return answer_link_request(request, link_request, FestivalLinkRequest.EVENT) or redirect(
            'event-manage-festival', slug=slug)


# ── Event management sub-views ────────────────────────────────────────────────

class EventManageDataView(EventManagerMixin, UpdateView):
    model = Event
    def get_form_class(self):
        return OrganizedEventForm if self.object.organizer_location_id else EventManageDataForm

    def get_template_names(self):
        return ['events/location_event_form.html'] if self.object.organizer_location_id else super().get_template_names()

    template_name = 'events/event_manage_data.html'
    slug_field = 'slug'
    slug_url_kwarg = 'slug'

    def get_object(self, queryset=None):
        return self._get_event()

    def get_context_data(self, **kwargs):
        return super().get_context_data(meta=Meta(title=_('General info')), **kwargs)

    def get_success_url(self):
        messages.success(self.request, _("Event updated successfully"))
        return reverse('event-manage', kwargs={'slug': self.object.slug})


class EventManageDatesView(EventManagerMixin, View):
    """The event's dates (components/dates_manager.html): each with its hours, to change or remove;
    a published event of a location needs both times."""
    template_name = 'events/event_manage_dates.html'

    def _event(self):
        return self._get_event()

    def _page(self, request, event, form):
        dates = list(event.dates.all())
        for day in dates:
            day.update_url = reverse('event-manage-date-update', args=[event.slug, day.pk])
            day.remove_url = reverse('event-manage-date-delete', args=[event.slug, day.pk])
        return render(request, self.template_name, {
            'event': event, 'dates': dates, 'form': form,
            'meta': Meta(title=f"{_('Dates')} – {event.name}"),
        })

    def get(self, request, slug):
        return self._page(request, self._event(), EventDateForm())

    def post(self, request, slug):
        event = self._event()
        form = EventDateForm(request.POST)
        if event.organizer_location_id and event.is_published:
            form.fields['opening_time'].required = form.fields['closing_time'].required = True
        if form.is_valid():
            try:
                EventDate.objects.update_or_create(
                    event=event, date=form.cleaned_data['date'],
                    defaults={
                        'opening_time': form.cleaned_data['opening_time'],
                        'closing_time': form.cleaned_data['closing_time'],
                    },
                )
            except ValidationError as error:
                form.add_error('date', error)
            else:
                messages.success(request, _('Date saved.'))
                return redirect('event-manage-dates', slug=slug)
        return self._page(request, event, form)


class EventManageDateUpdateView(EventManagerMixin, View):
    def post(self, request, slug, pk):
        event = self._get_event()
        event_date = get_object_or_404(EventDate, pk=pk, event=event)
        form = EventDateTimesForm(request.POST, instance=event_date)
        if event.organizer_location_id and event.is_published:
            form.fields['opening_time'].required = form.fields['closing_time'].required = True
        if form.is_valid():
            form.save()
            messages.success(request, _("Opening hours updated."))
        else:
            messages.error(request, _("Invalid time."))
        return redirect('event-manage-dates', slug=slug)


class EventManageDateDeleteView(EventManagerMixin, View):
    def post(self, request, slug, pk):
        event = self._get_event()
        try:
            with transaction.atomic():
                get_object_or_404(EventDate, pk=pk, event=event).delete()
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(request, _("Date removed."))
        return redirect('event-manage-dates', slug=slug)


class EventAreas(EventAreaManagerMixin):
    kind, owner_field = AREAS, 'event'

    def get_owner(self):
        return self._get_event()


class EventManageAreasView(EventAreas, OrderedItemsView):
    pass


class EventManageAreaDeleteView(EventAreas, OrderedItemDeleteView):
    pass


class EventManageAreasReorderView(EventAreas, OrderedItemsReorderView):
    pass


class EventCategories(EventManagerMixin):
    kind, owner_field = CATEGORIES, 'event'

    def get_owner(self):
        return self._get_event()


class EventManageCategoriesView(EventCategories, OrderedItemsView):
    pass


class EventManageCategoryDeleteView(EventCategories, OrderedItemDeleteView):
    pass


class EventManageCategoriesReorderView(EventCategories, OrderedItemsReorderView):
    pass


#: Games a page of a library's management list (an event's, a location's)
LIBRARY_MANAGE_PAGE = 30
#: The list's place (its filter, search and page), which a game's page keeps to go back to it
LIBRARY_LIST_PARAMS = ('status', 'q', 'page')


def library_list_query(params):
    """`?status=…&q=…&page=…`, the library list's place in `params` (request.GET), or ''."""
    query = urlencode({key: params[key] for key in LIBRARY_LIST_PARAMS if params.get(key)})
    return f'?{query}' if query else ''


def _library_meta(event, title):
    """The title of a page of the event's library management: «Ludoteca – Evento Demo»."""
    return Meta(title=_("%(game)s – %(name)s") % {'game': title, 'name': event.name})


class EventManageGamesView(EventManagerMixin, View):
    """The event's library, where all of its management starts: its settings and its tags have a
    page each, linked from here."""

    def get(self, request, slug):
        event = self._get_event()
        q = request.GET.get('q', '').strip()
        entries = library_queryset(event)
        if q:
            entries = entries.filter(game__name__icontains=q)
        paginator = Paginator(entries, LIBRARY_MANAGE_PAGE)
        page_obj = paginator.get_page(request.GET.get('page'))
        return render(request, 'events/event_manage_games.html', {
            'event': event,
            'entries': page_obj.object_list,
            'paginator': paginator,
            'page_obj': page_obj,
            'is_paginated': page_obj.has_other_pages(),
            'q': q,
            'visibility': 'public' if event.catalog_is_public else 'private',
            # Its own switch is on, its location's library keeps it hidden
            'hidden_note': _('The event catalog stays hidden while the organizing location library is private.')
            if event.enable_public_games and not event.catalog_is_public else None,
            'tools': [  # the most used first
                {'label': _("Settings"), 'icon': 'cog', 'url': reverse('event-manage-games-settings', args=[slug])},
                {'label': _("Tags"), 'icon': 'tag', 'url': reverse('event-manage-game-tags', args=[slug])},
                {'label': _("View public page") if event.catalog_is_public else _("Preview"),
                 'icon': 'arrow-top-right', 'url': reverse('event-games', args=[slug])},
            ],
            'list_query': library_list_query(request.GET),
            'meta': _library_meta(event, _('Library')),
        })


class EventLibrarySettingsView(EventManagerMixin, View):
    """The library's settings: whether visitors see it and, for a location's event, its catalog."""

    def render_page(self, request, event, form):
        return render(request, 'events/event_manage_library_settings.html', {
            'event': event, 'form': form, 'meta': _library_meta(event, _('Library settings')),
        })

    def get(self, request, slug):
        event = self._get_event()
        return self.render_page(request, event, EventLibrarySettingsForm(instance=event))

    def post(self, request, slug):
        event = self._get_event()
        form = EventLibrarySettingsForm(request.POST, instance=event)
        if not form.is_valid():
            return self.render_page(request, event, form)
        form.save(commit=False).save(update_fields=[*form.fields, 'updated_at'])
        if event.enable_public_games and not event.catalog_is_public:
            messages.info(request, _('The event catalog stays hidden while the organizing location library is private.'))
        else:
            messages.success(request, _("Library settings saved."))
        return redirect('event-manage-games', slug=slug)


class EventManageGameTagsView(EventManagerMixin, View):
    """The library's tags: renamed, removed, reordered, added, and shown on the event page."""

    def get(self, request, slug):
        event = self._get_event()
        return render(request, 'events/event_manage_game_tags.html', {
            'event': event,
            'tags': event.game_tags.all(),
            'tag_form': EventGameTagForm(event=event),
            'meta': _library_meta(event, _('Tags')),
        })


class EventManageGameAddView(EventManagerMixin, View):
    template_name = 'events/event_manage_game_detail.html'

    def get(self, request, slug):
        event = self._get_event()
        return render(request, self.template_name, {
            'event': event, 'entry': None, 'form': EventGameForm(event=event), 'is_new': True,
            'list_query': library_list_query(request.GET),
            'meta': _library_meta(event, _('Add game')),
        })

    def post(self, request, slug):
        event = self._get_event()
        form = EventGameForm(request.POST, event=event)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.event = event
            entry.save()
            form.save_m2m()
            messages.success(request, _("Game «%(name)s» added to the library.") % {'name': entry.game.name})
            if 'add_another' in request.POST:
                return redirect('event-manage-game-add', slug=slug)
            return redirect('event-manage-games', slug=slug)
        return render(request, self.template_name, {
            'event': event, 'entry': None, 'form': form, 'is_new': True,
            'list_query': library_list_query(request.GET),
            'meta': _library_meta(event, _('Add game')),
        })


class EventManageGameDetailView(EventManagerMixin, View):
    template_name = 'events/event_manage_game_detail.html'

    def get(self, request, slug, game_uuid):
        event = self._get_event()
        entry = get_object_or_404(EventGame.objects.select_related('game'), uuid=game_uuid, event=event)
        return render(request, self.template_name, {
            'event': event, 'entry': entry, 'form': EventGameForm(instance=entry, event=event), 'is_new': False,
            'list_query': library_list_query(request.GET),
            'meta': _library_meta(event, entry.game.name),
        })

    def post(self, request, slug, game_uuid):
        event = self._get_event()
        entry = get_object_or_404(EventGame.objects.select_related('game'), uuid=game_uuid, event=event)
        form = EventGameForm(request.POST, instance=entry, event=event)
        if form.is_valid():
            form.save()
            messages.success(request, _("Game updated."))
            return redirect(reverse('event-manage-games', args=[slug]) + library_list_query(request.GET))
        return render(request, self.template_name, {
            'event': event, 'entry': entry, 'form': form, 'is_new': False,
            'list_query': library_list_query(request.GET),
            'meta': _library_meta(event, entry.game.name),
        })


class EventManageGameDeleteView(EventManagerMixin, View):
    def post(self, request, slug, game_uuid):
        event = self._get_event()
        entry = get_object_or_404(EventGame.objects.select_related('game'), uuid=game_uuid, event=event)
        game_name = entry.game.name
        entry.delete()
        messages.success(request, _("Game «%(name)s» removed from the library.") % {'name': game_name})
        return redirect(reverse('event-manage-games', args=[slug]) + library_list_query(request.GET))


class EventManageGameTagAddView(EventManagerMixin, View):
    def post(self, request, slug):
        event = self._get_event()
        form = EventGameTagForm(request.POST, event=event)
        if form.is_valid():
            tag = form.save(commit=False)
            tag.event = event
            tag.order = (event.game_tags.aggregate(m=Max('order'))['m'] or 0) + 1
            tag.save()
            messages.success(request, _("Tag added."))
        else:
            messages.error(request, ' '.join(form.errors.get('name', [])))
        return redirect('event-manage-game-tags', slug=slug)


class EventManageGameTagUpdateView(EventManagerMixin, View):
    def post(self, request, slug, pk):
        event = self._get_event()
        tag = get_object_or_404(EventGameTag, pk=pk, event=event)
        form = EventGameTagForm(request.POST, instance=tag, event=event)
        if form.is_valid():
            form.save()
            messages.success(request, _("Tag updated."))
        else:
            messages.error(request, ' '.join(form.errors.get('name', [])))
        return redirect('event-manage-game-tags', slug=slug)


class EventManageGameTagDeleteView(EventManagerMixin, View):
    def post(self, request, slug, pk):
        event = self._get_event()
        EventGameTag.objects.filter(pk=pk, event=event).delete()
        messages.success(request, _("Tag removed."))
        return redirect('event-manage-game-tags', slug=slug)


class EventManageGameTagsReorderView(EventManagerMixin, View):
    def post(self, request, slug):
        return reorder(request, self._get_event().game_tags.all(), key='tags')


class EventManageParticipantsView(EventManagerMixin, View):
    template_name = 'events/event_manage_participants.html'

    def get(self, request, slug):
        event = self._get_event()
        participants = event.participants.select_related('user_profile__user').prefetch_related(
            Prefetch('selected_dates', queryset=EventParticipantDate.objects.select_related('event_date')
                     .order_by('event_date__date'))
        ).order_by('-created_at')
        daily_counts = []
        if event.organizer_location_id:
            attendance = attendance_by_day([event])
            daily_counts = [(day.date, len(attendance.get(day.date, ()))) for day in event.sorted_dates]
        return render(request, self.template_name, {
            'event': event,
            'participants': participants,
            'daily_counts': daily_counts,
        })


class EventStations(EventStationManagerMixin):
    kind, owner_field = STATIONS, 'event'

    def get_owner(self):
        return self._get_event()


class EventManagePhysicalTablesView(EventStations, OrderedItemsView):
    pass


class EventManagePhysicalTableDeleteView(EventStations, OrderedItemDeleteView):
    pass


class EventManagePhysicalTablesReorderView(EventStations, OrderedItemsReorderView):
    pass


class LegacyEventStaffMixin(EventManagerMixin):
    def _get_event(self):
        event = super()._get_event()
        if event.organizer_location_id:
            raise Http404
        return event


class EventManageManagersView(LegacyEventStaffMixin, View):
    template_name = 'events/event_manage_managers.html'

    def get(self, request, slug):
        event = self._get_event()
        return render(request, self.template_name, {
            'event': event,
            'managers': event.managers.all(),
            'form': AddEventManagerForm(),
        })

    def post(self, request, slug):
        event = self._get_event()
        form = AddEventManagerForm(request.POST)
        if form.is_valid():
            manager = form.cleaned_data['manager']
            event.managers.add(manager)
            messages.success(request, _("Manager added."))
            return redirect('event-manage-managers', slug=slug)
        return render(request, self.template_name, {
            'event': event,
            'managers': event.managers.all(),
            'form': form,
        })


class EventManageManagerRemoveView(LegacyEventStaffMixin, View):
    def post(self, request, slug, pk):
        event = self._get_event()
        from webapp.models import UserProfile as UP
        manager = get_object_or_404(UP, pk=pk)
        event.managers.remove(manager)
        messages.success(request, _("Manager removed."))
        return redirect('event-manage-managers', slug=slug)


class EventManageTableCreatorsView(EventManagerMixin, View):
    """«Who creates tables»: the event's choice (`EventTableCreationForm`, for an event of a location)
    and its table staff."""
    template_name = 'events/event_manage_table_creators.html'

    def get(self, request, slug):
        event = self._get_event()
        return self._render(request, event, EventTableCreationForm(instance=event), AddTableCreatorForm())

    def post(self, request, slug):
        event = self._get_event()
        if event.organizer_location_id and 'table_creation_permission' in request.POST:
            permission_form = EventTableCreationForm(request.POST, instance=event)
            if permission_form.is_valid():
                permission_form.save()
                messages.success(request, _("Permissions updated successfully"))
                return redirect('event-manage-table-creators', slug=slug)
            return self._render(request, event, permission_form, AddTableCreatorForm())
        form = AddTableCreatorForm(request.POST)
        if form.is_valid():
            event.allowed_table_creators.add(form.cleaned_data['table_creator'])
            messages.success(request, _("Added to the table staff."))
            return redirect('event-manage-table-creators', slug=slug)
        return self._render(request, event, EventTableCreationForm(instance=event), form)

    def _render(self, request, event, permission_form, form):
        return render(request, self.template_name, {
            'event': event,
            'permission_form': permission_form,
            'table_creators': event.allowed_table_creators.all(),
            'form': form,
            'meta': Meta(title=_('Who creates tables')),
        })


class EventManageTableCreatorRemoveView(EventManagerMixin, View):
    def post(self, request, slug, pk):
        event = self._get_event()
        event.allowed_table_creators.remove(get_object_or_404(UserProfile, pk=pk))
        messages.success(request, _("Removed from the table staff."))
        return redirect('event-manage-table-creators', slug=slug)


class EventManageLocationsView(LegacyEventStaffMixin, View):
    template_name = 'events/event_manage_locations.html'

    def get(self, request, slug):
        event = self._get_event()
        return render(request, self.template_name, {
            'event': event,
            'sponsor_locations': event.sponsor_locations.all(),
            'form': AddSponsorLocationForm(),
        })

    def post(self, request, slug):
        event = self._get_event()
        form = AddSponsorLocationForm(request.POST)
        if form.is_valid():
            location = form.cleaned_data['location']
            event.sponsor_locations.add(location)
            messages.success(request, _("Location added."))
            return redirect('event-manage-locations', slug=slug)
        return render(request, self.template_name, {
            'event': event,
            'sponsor_locations': event.sponsor_locations.all(),
            'form': form,
        })


class EventManageLocationRemoveView(LegacyEventStaffMixin, View):
    def post(self, request, slug, pk):
        event = self._get_event()
        location = get_object_or_404(Location, pk=pk)
        event.sponsor_locations.remove(location)
        messages.success(request, _("Location removed."))
        return redirect('event-manage-locations', slug=slug)
