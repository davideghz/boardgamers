import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _, pgettext
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from meta.views import Meta

from webapp import emails
from webapp.forms import (
    AddEventManagerForm, EventDateForm, FestivalInitiativeCreateForm, LinkEventToFestivalForm,
    FestivalForm, SponsorForm, TransferOwnershipForm,
)
from webapp.messages import MSG_VERIFY_EMAIL_BEFORE_PROCEEDING
from webapp.models import Event, EventDate, Location, LocationPerm, Festival, FestivalDate, FestivalLinkRequest, Table
from webapp.services.attend import festival_attend, with_gaps
from webapp.services.event_attendance import festival_attendance, select_festival_days
from webapp.services.presence import festival_locks
from webapp.services.new_events import notify_new_festival
from webapp.services.festival_catalog import FestivalCatalog, festival_nav
from webapp.services.festivals import (
    collaborators, copy_venue_from_festival, linkable_events, public_children, public_program, request_or_link,
    set_festival,
)
from webapp.services.my_activities import festival_activities
from webapp.services.cancellation import festival_cancel_blocker
from webapp.services.viewer import get_viewer
from webapp.views.cancellation_views import Cancelled, shows_cancelled
from webapp.views.event_views import answer_link_request, event_program_filters, link_outcome_message, library_context, program_context, program_grid


logger = logging.getLogger(__name__)


def managed_festival(request, slug, *, lock=False):
    festivals = Festival.objects.select_for_update() if lock else Festival.objects.all()
    festival = get_object_or_404(festivals, slug=slug)
    if not festival.can_manage(request.user):
        raise PermissionDenied
    return festival


@require_safe
def visible_festival(request, slug):
    festival = get_object_or_404(Festival.objects.select_related('venue_location'), slug=slug)
    can_manage = festival.can_manage(request.user)
    can_approve = Festival.can_approve(request.user)
    if not (festival.is_published or can_manage or can_approve):
        if festival.cancelled_publicly:
            raise Cancelled(festival)
        raise Http404
    return festival, can_manage, can_approve


def _lock_reason(lock):
    """Why a festival's day is held, by the lowest reason (services/presence.festival_locks): the
    tables first, then the initiatives the user chose; '' when it is not held."""
    if not lock:
        return ''
    reasons = []
    if lock['tables']:
        tables = ', '.join(f'«{table}» {table.time:%H:%M}' for table in lock['tables'])
        reasons.append(_('Your table: %(tables)s') % {'tables': tables})
    if lock['events']:
        events = ', '.join(f'«{event.name}»' for event in lock['events'])
        reasons.append(_('You attend %(events)s') % {'events': events})
    return ' · '.join(reasons)


def festival_context(request, festival, tab):
    """What every page of the festival needs (festivals/base_festival.html): the banner, whole on the
    overview and reduced on the others, the bar with `tab` current, and «Partecipa» (`attend`): its
    days, the ones the user chose, the panel to choose them, with the people expected."""
    days = with_gaps(festival.dates.all())
    attendance = festival_attendance(festival, days)
    today = timezone.localdate()
    selected, locks = set(), {}
    if request.user.is_authenticated:
        # The user's days, chosen or held by their initiatives (services/presence.py)
        profile = request.user.user_profile
        selected = set(profile.festival_registrations.filter(
            festival_date__festival=festival, festival_date__date__gte=today,
        ).values_list('festival_date_id', flat=True))
        locks = festival_locks(profile, festival)
    shown = festival.show_participants  # else the people expected are for the management panel
    for day in days:
        day.expected = len(attendance[day.date]) if shown else None
        day.selected = day.pk in selected
        day.locked_by = _lock_reason(locks.get(day.date))
    is_concluded = festival.is_concluded()
    held_only = bool(selected) and not any(day.selected and not day.locked_by for day in days)
    attend = festival_attend(request, festival, days=[day for day in days if day.date >= today],
                             has_registration=bool(selected), is_concluded=is_concluded, held_only=held_only)
    return {
        'festival': festival, 'festival_nav': festival_nav(festival), 'festival_tab': tab,
        'hero_compact': tab != 'overview', 'is_concluded': is_concluded,
        'days': days, 'today': today, 'attend': attend,
        'just_joined': attend.state == 'joined' and request.session.pop('festival_just_joined', None) == festival.pk,
        'unique_people': len(set().union(*attendance.values())) if shown else None,
    }


@shows_cancelled
@require_safe
def detail(request, slug):
    """A festival's overview: «Your festival» (the user's tables and events there), what one can do
    (book a table, look at the library, the initiatives), «Informazioni», «Sponsor» and «In
    collaborazione con», the locations running its initiatives; the side column has «Partecipa»
    with the days, where it is, its contacts and links. Its tables, program and library have their
    own pages, in the festival's bar."""
    festival, can_manage, can_approve = visible_festival(request, slug)
    context = festival_context(request, festival, 'overview')
    today = timezone.localdate()
    nav = context['festival_nav']
    return render(request, 'festivals/detail.html', {
        **context,
        'can_manage': can_manage, 'can_publish': can_approve and festival.status == Event.DRAFT,
        'my_activities': festival_activities(request.user, festival) if request.user.is_authenticated else [],
        'open_tables': public_program(festival).filter(status=Table.OPEN, date__gte=today).count()
        if nav['has_program'] else 0,
        'library_total': FestivalCatalog(festival).games().count() if nav['has_library'] else 0,
        'sponsors': festival.sponsors.select_related('location'),
        'collaborators': collaborators(festival),
        'meta': Meta(title=festival.name, image=request.build_absolute_uri(festival.cover_url)),
    })


def _initiative_days(festival):
    """The festival's days a new initiative can still take."""
    return festival.dates.filter(date__gte=timezone.localdate()).order_by('date')


def _can_propose_initiative(request, festival, *, can_manage):
    """Location managers (and superusers) can propose an initiative for a festival with days to come."""
    if not request.user.is_authenticated or not (festival.is_published or can_manage):
        return False
    if not _initiative_days(festival).exists():
        return False
    return request.user.is_superuser or bool(get_viewer(request).activities_managed_location_ids)


@shows_cancelled
@require_safe
def initiatives(request, slug):
    """The festival's initiatives: its public events, one row each with what it brings (tables
    open to the public, a library, or just free play), so one knows where to book and where to play."""
    festival, can_manage, _can_approve = visible_festival(request, slug)
    games_per_event = FestivalCatalog(festival).games_per_event()
    events = list(public_children(festival).prefetch_related('dates'))
    for event in events:
        event.library_games = games_per_event.get(event.pk, 0)
        event.library_games_label = str(event.library_games)
    return render(request, 'festivals/initiatives.html', {
        **festival_context(request, festival, 'initiatives'), 'events': events,
        'can_manage': can_manage,
        'can_propose_initiative': _can_propose_initiative(request, festival, can_manage=can_manage),
        'meta': Meta(title=_('Initiatives – %(name)s') % {'name': festival.name}),
    })


@shows_cancelled
@require_safe
def catalog(request, slug):
    """The festival's library: the event library's page (events/_library.html) with the games of
    all its events' public libraries, each with who brings it, filtered by initiative as the program."""
    festival, *_permissions = visible_festival(request, slug)
    catalog = FestivalCatalog(festival)
    context = library_context(request, games=catalog.games(), entries=catalog.entries,
                              places=catalog.initiatives(), filter_place=catalog.games_of_initiative,
                              place_param='event', per_page=24)
    context.update({
        **festival_context(request, festival, 'library'), 'can_view_program': True,
        'games_program_url': reverse('festival-program', args=[festival.slug]), 'game_query': '',
        'places_label': pgettext('festival', 'Initiative'), 'places_all_label': _('All'),
        'meta': Meta(title=_('Library – %(name)s') % {'name': festival.name}),
    })
    return render(request, 'festivals/catalog.html', context)


@shows_cancelled
@require_safe
def program(request, slug):
    """The festival's program: the event program's page (events/_program.html) with all its
    events' public tables and, as a filter (`event`), its events: all of them have a column each
    in the grid, with the location running each under its name; the one chosen shows as its own
    program, with its areas, its categories and its stations as the grid's columns, as is the only
    one (no filter with a single value)."""
    festival, *_permissions = visible_festival(request, slug)
    events = [event for event in public_children(festival) if event.table_booking_enabled]
    picked = next((event for event in events if str(event.pk) == request.GET.get('event')), None)
    chosen = picked or (events[0] if len(events) == 1 else None)
    tables = public_program(festival)
    if chosen:
        tables, filters = tables.filter(event=chosen), event_program_filters(chosen, request.user)
    else:
        columns = [{'key': f'e{event.pk}', 'label': event.name,
                    'sub': event.organizer_location.name if event.organizer_location_id else ''} for event in events]
        filters = {'build_grid': lambda tables, area: program_grid(
            tables, columns, lambda table: f'e{table.event_id}', _('Other'))}
    context = program_context(request, dates=festival.dates.all(), tables=tables, **filters)
    context['active_filter_count'] += bool(picked)
    context.update({
        **festival_context(request, festival, 'program'),
        'program_back_url': festival.get_absolute_url(), 'program_back_label': _('Back to the festival'),
        'event_options': [(event.pk, event.name) for event in events],
        'events_label': pgettext('festival', 'Initiative'), 'all_events_label': _('All'),
        'program_back': 'festival-program', 'program_shows_event': len(events) > 1 and not chosen,
        'meta': Meta(title=_('Program – %(name)s') % {'name': festival.name}),
    })
    return render(request, 'festivals/program.html', context)


@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def edit(request, slug=None):
    """A new festival, or the data of one (festival-manage-data)."""
    festival = managed_festival(request, slug, lock=request.method == 'POST') if slug else Festival()
    form = FestivalForm(request.POST if request.method == 'POST' else None, request.FILES or None, instance=festival)
    if request.method == 'POST' and form.is_valid():
        if not slug:
            # Who creates it owns it, and manages it
            festival.creator = request.user.user_profile
        festival = form.save()
        if not slug:
            festival.managers.add(request.user.user_profile)
        return redirect('festival-manage', slug=festival.slug)
    return render(request, 'festivals/edit.html', {
        'festival': festival, 'form': form, 'meta': Meta(title=_('Festival info') if slug else _('Create festival')),
    })


@login_required
@require_safe
def manage_index(request, slug):
    """The festival's management panel (plan G4): what waits for its managers, its publication with
    what is missing, then its pages: data, dates, linked events, sponsors, managers."""
    festival = managed_festival(request, slug)
    date_count = festival.dates.count()
    # The attendance figures, for its managers only (the public page has the people expected)
    days = list(festival.dates.all())
    attendance = festival_attendance(festival, days)
    link_requests = festival.link_requests.awaiting_answer()
    incoming_request_count = link_requests.filter(initiated_by=FestivalLinkRequest.EVENT).count()
    outgoing_invitation_count = link_requests.filter(initiated_by=FestivalLinkRequest.FESTIVAL).count()
    is_owner = festival.is_owner(request.user)
    cancel = {}
    if festival.status in (Event.DRAFT, Event.PUBLISHED):
        blocker = festival_cancel_blocker(festival) if is_owner else _('Only its owner can cancel the festival.')
        cancel = {'cancel_blocker': blocker} if blocker else {
            'cancel_url': reverse('festival-cancel', args=[festival.slug])}
    return render(request, 'festivals/manage_index.html', {
        'festival': festival, 'is_owner': is_owner, **cancel,
        'missing_publish_requirements': festival.missing_publish_requirements() if festival.status == Event.DRAFT else [],
        'date_count': date_count, 'event_count': festival.events.count(),
        'incoming_request_count': incoming_request_count,
        'outgoing_invitation_count': outgoing_invitation_count,
        'sponsor_count': festival.sponsors.count(), 'manager_count': festival.managers.count(),
        'unique_people': len(set().union(*attendance.values())) if days else 0,
        'person_days': sum(map(len, attendance.values())) if days else 0,
        'meta': Meta(title=_('Manage – %(name)s') % {'name': festival.name}),
    })


def _manage_page(request, festival, template, title, **context):
    return render(request, template, {'festival': festival, 'page_title': title,
                                      'meta': Meta(title=f'{title} – {festival.name}'), **context})


def _dates_page(request, festival, form):
    """The festival's dates (components/dates_manager.html, as an event's): the hours are changed
    and a date removed through the calendar view, as a date is added."""
    calendar = reverse('festival-calendar', args=[festival.slug])
    dates = list(festival.dates.all())
    for day in dates:
        day.update_url = day.remove_url = calendar
        day.remove_name = 'remove'
    return _manage_page(request, festival, 'festivals/manage_dates.html', _('Dates'), dates=dates, form=form,
                        add_url=calendar)


@login_required
@require_safe
def manage_dates(request, slug):
    return _dates_page(request, managed_festival(request, slug), EventDateForm())


@login_required
@require_safe
def manage_events(request, slug):
    festival = managed_festival(request, slug)
    eligible = linkable_events(request.user, festival)
    row_related = ('festival', 'event__organizer_location', 'event__venue_location', 'event__festival',
                   'created_by')
    link_requests = festival.link_requests.awaiting_answer().select_related(*row_related).prefetch_related('event__dates')
    return _manage_page(
        request, festival, 'festivals/manage_events.html', _('Linked events'),
        linked_events=(festival.events.select_related('organizer_location', 'venue_location', 'festival')
                       .prefetch_related('dates').order_by('name', 'pk')),
        incoming_requests=list(link_requests.filter(initiated_by=FestivalLinkRequest.EVENT)),
        outgoing_invitations=list(link_requests.filter(initiated_by=FestivalLinkRequest.FESTIVAL)),
        link_form=LinkEventToFestivalForm(festival, eligible),
        has_linkable_events=eligible.exists(),
        can_create_initiative=_can_propose_initiative(request, festival, can_manage=True),
    )


@login_required
@require_safe
def manage_sponsors(request, slug):
    festival = managed_festival(request, slug)
    return _manage_page(request, festival, 'festivals/manage_sponsors.html', _('Sponsors'),
                        sponsors=festival.sponsors.order_by('name', 'pk'))


@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def manage_managers(request, slug):
    """Its owner and managers, as a location's (partials/_team.html): every manager adds one, the
    owner removes them and hands the festival over (partials/_transfer_ownership.html)."""
    festival = managed_festival(request, slug, lock=request.method == 'POST')
    form = AddEventManagerForm(request.POST if request.method == 'POST' else None)
    if form.is_valid():
        festival.managers.add(form.cleaned_data['manager'])
        messages.success(request, _('Manager added.'))
        return redirect('festival-manage-managers', slug=slug)
    is_owner = festival.is_owner(request.user)
    return _manage_page(
        request, festival, 'festivals/manage_managers.html', _('Managers'), form=form, is_owner=is_owner,
        managers=festival.managers.exclude(pk=festival.creator_id).order_by('nickname', 'pk'),
        transfer_form=TransferOwnershipForm() if is_owner else None,
    )


@login_required
@require_POST
@transaction.atomic
def manager_remove(request, slug, pk):
    """The owner removes a manager; the owner stays."""
    festival = managed_festival(request, slug, lock=True)
    if not festival.is_owner(request.user):
        raise PermissionDenied
    profile = get_object_or_404(festival.managers.exclude(pk=festival.creator_id), pk=pk)
    festival.managers.remove(profile)
    messages.success(request, _('Manager removed.'))
    return redirect('festival-manage-managers', slug=slug)


@login_required
@require_POST
def transfer_ownership(request, slug):
    festival = managed_festival(request, slug)
    form = TransferOwnershipForm(request.POST)
    if not form.is_valid():
        messages.error(request, _('Select the new owner'))
        return redirect('festival-manage-managers', slug=slug)
    new_owner = form.cleaned_data['new_owner']
    festival.transfer_ownership(request.user, new_owner, stay_manager=form.cleaned_data['add_as_manager'])
    messages.success(request, _('Ownership transferred to %(name)s.') % {'name': new_owner.nickname})
    if festival.can_manage(request.user):
        return redirect('festival-manage-managers', slug=slug)
    return redirect('festival-detail', slug=slug)


@login_required
@require_POST
@transaction.atomic
def register(request, slug):
    festival = get_object_or_404(Festival.objects.select_for_update(), slug=slug, status=Event.PUBLISHED)
    if not festival.participation_enabled:
        raise PermissionDenied
    destination = festival.get_absolute_url()
    profile = request.user.user_profile
    if not (profile.is_email_verified or profile.festival_registrations.filter(
            festival_date__festival=festival, chosen=True).exists()):
        # As attending an event (event_views.EventJoinView): who is in already may still change their days
        messages.error(request, MSG_VERIFY_EMAIL_BEFORE_PROCEEDING, extra_tags="danger")
        return redirect(destination)
    eligible = set(festival.dates.filter(date__gte=timezone.localdate()).values_list('pk', flat=True))
    if not eligible:
        messages.error(request, _('Registration is closed.'))
        return redirect(destination)
    try:
        selected = {int(value) for value in request.POST.getlist('days')}
    except ValueError:
        selected = None
    if selected is None or selected - eligible:
        messages.error(request, _('Choose a date in the festival calendar.'))
        return redirect(destination)

    first_choice, chosen, held = select_festival_days(festival, request.user.user_profile, eligible, selected)
    if chosen:
        if first_choice:
            # Shown once by the page as a confirmation modal with the share CTA (joined_dialog)
            request.session['festival_just_joined'] = festival.pk
        else:
            messages.success(request, _('Your dates were saved.'))
    elif held:
        messages.info(request, _('You are still attending on the days of your tables or initiatives: leave them or cancel there.'))
    elif not first_choice:
        messages.success(request, _('Your participation was cancelled.'))
    return redirect(destination)


@login_required
@require_POST
@transaction.atomic
def calendar(request, slug):
    festival = managed_festival(request, slug, lock=True)
    if request.POST.get('remove'):
        try:
            day_id = int(request.POST['remove'])
        except ValueError:
            raise Http404
        day = get_object_or_404(festival.dates, pk=day_id)
        try:
            with transaction.atomic():
                day.delete()
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(request, _('Date removed.'))
    else:
        form = EventDateForm(request.POST)
        if festival.is_published:  # as an event's: published with every date's hours, it keeps them
            form.fields['opening_time'].required = form.fields['closing_time'].required = True
        if not form.is_valid():
            return _dates_page(request, festival, form)  # the errors by each field, what was typed kept
        FestivalDate.objects.update_or_create(
            festival=festival, date=form.cleaned_data['date'], defaults={
                'opening_time': form.cleaned_data['opening_time'], 'closing_time': form.cleaned_data['closing_time']})
        messages.success(request, _('Date saved.'))
    return redirect('festival-manage-dates', slug=slug)


@login_required
@require_POST
def link(request, slug):
    festival = managed_festival(request, slug)
    unlink = 'remove' in request.POST
    try:
        event_id = int(request.POST['remove' if unlink else 'event'])
    except (KeyError, ValueError):
        raise Http404
    events = festival.events.all() if unlink else linkable_events(request.user, festival)
    event = get_object_or_404(events, pk=event_id)
    try:
        if unlink:
            set_festival(event, festival, request.user, unlink=True)
            messages.success(request, _('Event unlinked.'))
        else:
            outcome = request_or_link(event, festival, request.user, initiated_by=FestivalLinkRequest.FESTIVAL)
            link_outcome_message(request, outcome, FestivalLinkRequest.FESTIVAL)
    except (Event.DoesNotExist, Festival.DoesNotExist):
        raise Http404
    except ValidationError as error:
        messages.error(request, error.messages[0])
    return redirect('festival-manage-events', slug=slug)


@login_required
@require_POST
def link_request_decision(request, slug, pk):
    festival = managed_festival(request, slug)
    link_request = get_object_or_404(festival.link_requests, pk=pk)
    return answer_link_request(request, link_request, FestivalLinkRequest.FESTIVAL) or redirect(
        'festival-manage-events', slug=slug)


@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def create_initiative(request, slug):
    """Create a draft event for a festival, pre-filled with the festival's venue and chosen dates."""
    festival = get_object_or_404(
        Festival.objects.select_related('venue_location').prefetch_related('dates'), slug=slug,
    )
    can_manage_festival = festival.can_manage(request.user)
    if not (festival.is_published or can_manage_festival):
        raise Http404
    if request.user.is_superuser:
        locations = Location.objects.order_by('name', 'pk')
        use_location_picker = True
    else:
        locations = Location.managed_by(request.user.user_profile, perm=LocationPerm.ACTIVITIES).order_by('name', 'pk')
        use_location_picker = False
    if not locations.exists():
        raise PermissionDenied
    if not (request.user.user_profile.is_email_verified or request.user.is_superuser):
        # As creating an event (event_views.organized_event_create)
        messages.error(request, MSG_VERIFY_EMAIL_BEFORE_PROCEEDING, extra_tags="danger")
        return redirect('festival-initiatives', slug=festival.slug)
    days = _initiative_days(festival)
    if not days.exists():
        messages.error(request, _('This festival has no upcoming dates for new initiatives.'))
        return redirect('festival-initiatives', slug=festival.slug)

    single_location = locations.first() if (not use_location_picker and locations.count() == 1) else None
    post_data = None
    if request.method == 'POST':
        post_data = request.POST.copy()
        if single_location and not post_data.get('organizer_location'):
            post_data['organizer_location'] = str(single_location.pk)

    form = FestivalInitiativeCreateForm(
        post_data, request.FILES or None,
        days=days, locations=locations, use_location_picker=use_location_picker,
    )
    if request.method == 'POST' and form.is_valid():
        try:
            # A savepoint: when the festival cannot take the initiative nothing of it is kept, and the
            # page can still be drawn with the form saying why
            with transaction.atomic():
                event = form.save(commit=False)
                event.organizer_location = form.cleaned_data['organizer_location']
                event.creator = request.user.user_profile
                event.layout_mode = Event.LayoutMode.EVENT
                event.catalog_mode = ''
                copy_venue_from_festival(event, festival)
                event.save()
                for day in form.cleaned_data['dates']:
                    EventDate.objects.create(
                        event=event, date=day.date, opening_time=day.opening_time, closing_time=day.closing_time,
                    )
                outcome = request_or_link(event, festival, request.user, initiated_by=FestivalLinkRequest.EVENT)
        except (PermissionDenied, ValidationError) as error:
            form.add_error(None, error.messages[0] if isinstance(error, ValidationError)
                           else _('This festival is not open for requests.'))
        else:
            if outcome == 'linked':
                messages.success(request, _('Initiative created as a draft and linked to the festival.'))
            else:
                messages.success(request, _('Initiative created as a draft. Request sent to the festival organizers.'))
            return redirect('event-manage', slug=event.slug)

    title = _('Create initiative') if can_manage_festival else _('Propose an initiative')
    return render(request, 'festivals/create_initiative.html', {
        'festival': festival,
        'form': form,
        'single_location': single_location,
        'can_manage_festival': can_manage_festival,
        # A festival published before its hours were required, or a draft: the initiative sets its own
        'days_without_hours': days.filter(Q(opening_time__isnull=True) | Q(closing_time__isnull=True)).exists(),
        'page_title': title,
        'meta': Meta(title=f'{title} – {festival.name}'),
    })


@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def sponsors(request, slug, pk=None):
    is_post = request.method == 'POST'
    festival = managed_festival(request, slug, lock=is_post)
    destination = reverse('festival-manage-sponsors', args=[slug])
    linked_sponsors = festival.sponsors.select_for_update(of=('self',)) if is_post else festival.sponsors.all()
    sponsor = get_object_or_404(linked_sponsors, pk=pk) if pk is not None else None
    if is_post and sponsor and 'remove' in request.POST:
        festival.sponsors.remove(sponsor)
        messages.success(request, _('Sponsor removed.'))
        return redirect(destination)

    form = SponsorForm(request.POST if is_post else None, request.FILES if is_post else None, instance=sponsor)
    if is_post and form.is_valid():
        if not sponsor or form.has_changed():
            edited = form.save(commit=False)
            if sponsor and sponsor.festivals.exclude(pk=festival.pk).exists():
                # A manager's changes apply only to this festival.
                original_id = sponsor.pk
                edited.pk = None
                edited.save(force_insert=True)
                festival.sponsors.remove(original_id)
            else:
                edited.save()
            festival.sponsors.add(edited)
            messages.success(request, _('Sponsor updated.') if sponsor else _('Sponsor added.'))
        return redirect(destination)

    title = _('Edit sponsor') if sponsor else _('Add sponsor')
    return render(request, 'festivals/sponsor.html', {
        'festival': festival, 'form': form, 'sponsor': sponsor, 'title': title, 'meta': Meta(title=title),
    })


@login_required
@require_POST
def publish(request, slug):
    """Publish a draft festival: its managers from the panel, staff reviewers from its page. Admins
    hear about it, so they can block an abusive one after the fact."""
    festival = get_object_or_404(Festival, slug=slug)
    try:
        published = festival.publish(request.user)
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    else:
        if published:
            messages.success(request, _('%(name)s was published.') % {'name': festival.name})
            notify_new_festival(festival, request.user.user_profile)
            if not Festival.can_approve(request.user):
                # It is published already: a mail error must not turn it into a 500.
                try:
                    emails.send_admin_notification_event_published(festival, request.user.user_profile)
                except Exception:
                    logger.exception('Could not notify the admin about festival %s', festival.pk)
    return redirect('festival-manage' if festival.can_manage(request.user) else 'festival-detail', slug=slug)


@login_required
@require_POST
def unpublish(request, slug):
    """Back to draft: only its managers see it again."""
    festival = managed_festival(request, slug)
    if festival.withdraw(request.user, Event.DRAFT):
        messages.success(request, _('The festival is back to draft and no longer visible to the public.'))
    return redirect('festival-manage', slug=slug)
