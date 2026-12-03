import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _, pgettext
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from meta.views import Meta

from webapp import emails
from webapp.forms import (
    AddEventManagerForm, EventDateForm, FestivalInitiativeCreateForm, LinkEventToMasterForm,
    MasterEventForm, SponsorForm, TransferOwnershipForm,
)
from webapp.models import Event, EventDate, Location, MasterEvent, MasterEventDate, MasterEventLinkRequest, Table
from webapp.services.attend import festival_attend, with_gaps
from webapp.services.event_attendance import manifestation_attendance, select_festival_days
from webapp.services.presence import festival_locks
from webapp.services.new_events import notify_new_festival
from webapp.services.master_catalog import MasterCatalog, festival_nav
from webapp.services.master_events import (
    collaborators, copy_venue_from_master, linkable_events, public_children, public_program, request_or_link,
    set_master,
)
from webapp.services.my_activities import festival_activities
from webapp.services.cancellation import festival_cancel_blocker
from webapp.services.viewer import get_viewer
from webapp.views.cancellation_views import Cancelled, shows_cancelled
from webapp.views.event_views import answer_link_request, event_program_filters, link_outcome_message, library_context, program_context, program_grid


logger = logging.getLogger(__name__)


def managed_master(request, slug, *, lock=False):
    masters = MasterEvent.objects.select_for_update() if lock else MasterEvent.objects.all()
    master = get_object_or_404(masters, slug=slug)
    if not master.can_manage(request.user):
        raise PermissionDenied
    return master


@require_safe
def visible_master(request, slug):
    master = get_object_or_404(MasterEvent.objects.select_related('venue_location'), slug=slug)
    can_manage = master.can_manage(request.user)
    can_approve = MasterEvent.can_approve(request.user)
    if not (master.is_published or can_manage or can_approve):
        if master.cancelled_publicly:
            raise Cancelled(master)
        raise Http404
    return master, can_manage, can_approve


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


def festival_context(request, master, tab):
    """What every page of the festival needs (masters/base_festival.html): the banner, whole on the
    overview and reduced on the others, the bar with `tab` current, and «Partecipa» (`attend`): its
    days, the ones the user chose, the panel to choose them, with the people expected."""
    days = with_gaps(master.dates.all())
    attendance = manifestation_attendance(master, days)
    today = timezone.localdate()
    selected, locks = set(), {}
    if request.user.is_authenticated:
        # The user's days, chosen or held by their initiatives (services/presence.py)
        profile = request.user.user_profile
        selected = set(profile.master_event_registrations.filter(
            master_event_date__master_event=master, master_event_date__date__gte=today,
        ).values_list('master_event_date_id', flat=True))
        locks = festival_locks(profile, master)
    shown = master.show_participants  # else the people expected are for the management panel
    for day in days:
        day.expected = len(attendance[day.date]) if shown else None
        day.selected = day.pk in selected
        day.locked_by = _lock_reason(locks.get(day.date))
    is_concluded = master.is_concluded()
    held_only = bool(selected) and not any(day.selected and not day.locked_by for day in days)
    attend = festival_attend(request, master, days=[day for day in days if day.date >= today],
                             has_registration=bool(selected), is_concluded=is_concluded, held_only=held_only)
    return {
        'master': master, 'festival_nav': festival_nav(master), 'festival_tab': tab,
        'hero_compact': tab != 'overview', 'is_concluded': is_concluded,
        'days': days, 'today': today, 'attend': attend,
        'just_joined': attend.state == 'joined' and request.session.pop('festival_just_joined', None) == master.pk,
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
    master, can_manage, can_approve = visible_master(request, slug)
    context = festival_context(request, master, 'overview')
    today = timezone.localdate()
    nav = context['festival_nav']
    return render(request, 'masters/detail.html', {
        **context,
        'can_manage': can_manage, 'can_publish': can_approve and master.status == Event.DRAFT,
        'my_activities': festival_activities(request.user, master) if request.user.is_authenticated else [],
        'open_tables': public_program(master).filter(status=Table.OPEN, date__gte=today).count()
        if nav['has_program'] else 0,
        'library_total': MasterCatalog(master).games().count() if nav['has_library'] else 0,
        'sponsors': master.sponsors.all(),
        'collaborators': collaborators(master),
        'meta': Meta(title=master.name, image=request.build_absolute_uri(master.cover_url)),
    })


def _initiative_days(master):
    """The festival's days a new initiative can still take."""
    return master.dates.filter(date__gte=timezone.localdate()).order_by('date')


def _can_propose_initiative(request, master, *, can_manage):
    """Location managers (and superusers) can propose an initiative for a festival with days to come."""
    if not request.user.is_authenticated or not (master.is_published or can_manage):
        return False
    if not _initiative_days(master).exists():
        return False
    return request.user.is_superuser or bool(get_viewer(request).managed_location_ids)


@shows_cancelled
@require_safe
def initiatives(request, slug):
    """The festival's initiatives: its public events, one row each with what it brings (tables
    open to the public, a library, or just free play), so one knows where to book and where to play."""
    master, can_manage, _can_approve = visible_master(request, slug)
    games_per_event = MasterCatalog(master).games_per_event()
    events = list(public_children(master).prefetch_related('dates'))
    for event in events:
        event.library_games = games_per_event.get(event.pk, 0)
        event.library_games_label = str(event.library_games)
    return render(request, 'masters/initiatives.html', {
        **festival_context(request, master, 'initiatives'), 'events': events,
        'can_manage': can_manage,
        'can_propose_initiative': _can_propose_initiative(request, master, can_manage=can_manage),
        'meta': Meta(title=_('Initiatives – %(name)s') % {'name': master.name}),
    })


@shows_cancelled
@require_safe
def catalog(request, slug):
    """The festival's library: the event library's page (events/_library.html) with the games of
    all its events' public libraries, each with who brings it, filtered by initiative as the program."""
    master, *_permissions = visible_master(request, slug)
    catalog = MasterCatalog(master)
    context = library_context(request, games=catalog.games(), entries=catalog.entries,
                              places=catalog.initiatives(), filter_place=catalog.games_of_initiative,
                              place_param='event', per_page=24)
    context.update({
        **festival_context(request, master, 'library'), 'can_view_program': True,
        'games_program_url': reverse('master-event-program', args=[master.slug]), 'game_query': '',
        'places_label': pgettext('festival', 'Initiative'), 'places_all_label': _('All'),
        'meta': Meta(title=_('Library – %(name)s') % {'name': master.name}),
    })
    return render(request, 'masters/catalog.html', context)


@shows_cancelled
@require_safe
def program(request, slug):
    """The festival's program: the event program's page (events/_program.html) with all its
    events' public tables and, as a filter (`event`), its events: all of them have a column each
    in the grid, with the location running each under its name; the one chosen shows as its own
    program, with its areas, its categories and its stations as the grid's columns, as is the only
    one (no filter with a single value)."""
    master, *_permissions = visible_master(request, slug)
    events = [event for event in public_children(master) if event.table_booking_enabled]
    picked = next((event for event in events if str(event.pk) == request.GET.get('event')), None)
    chosen = picked or (events[0] if len(events) == 1 else None)
    tables = public_program(master)
    if chosen:
        tables, filters = tables.filter(event=chosen), event_program_filters(chosen, request.user)
    else:
        columns = [{'key': f'e{event.pk}', 'label': event.name,
                    'sub': event.organizer_location.name if event.organizer_location_id else ''} for event in events]
        filters = {'build_grid': lambda tables, area: program_grid(
            tables, columns, lambda table: f'e{table.event_id}', _('Other'))}
    context = program_context(request, dates=master.dates.all(), tables=tables, **filters)
    context['active_filter_count'] += bool(picked)
    context.update({
        **festival_context(request, master, 'program'),
        'program_back_url': master.get_absolute_url(), 'program_back_label': _('Back to the festival'),
        'event_options': [(event.pk, event.name) for event in events],
        'events_label': pgettext('festival', 'Initiative'), 'all_events_label': _('All'),
        'program_back': 'festival-program', 'program_shows_event': len(events) > 1 and not chosen,
        'meta': Meta(title=_('Program – %(name)s') % {'name': master.name}),
    })
    return render(request, 'masters/program.html', context)


@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def edit(request, slug=None):
    """A new festival, or the data of one (master-event-manage-data)."""
    master = managed_master(request, slug, lock=request.method == 'POST') if slug else MasterEvent()
    form = MasterEventForm(request.POST if request.method == 'POST' else None, request.FILES or None, instance=master)
    if request.method == 'POST' and form.is_valid():
        if not slug:
            # Who creates it owns it, and manages it
            master.creator = request.user.user_profile
        master = form.save()
        if not slug:
            master.managers.add(request.user.user_profile)
        return redirect('master-event-manage', slug=master.slug)
    return render(request, 'masters/edit.html', {
        'master': master, 'form': form, 'meta': Meta(title=master.name or _('Create festival')),
    })


@login_required
@require_safe
def manage_index(request, slug):
    """The festival's management panel (plan G4): what waits for its managers, its publication with
    what is missing, then its pages: data, dates, linked events, sponsors, managers."""
    master = managed_master(request, slug)
    date_count = master.dates.count()
    # The attendance figures, for its managers only (the public page has the people expected)
    days = list(master.dates.all())
    attendance = manifestation_attendance(master, days)
    link_requests = master.link_requests.awaiting_answer()
    incoming_request_count = link_requests.filter(initiated_by=MasterEventLinkRequest.EVENT).count()
    outgoing_invitation_count = link_requests.filter(initiated_by=MasterEventLinkRequest.MASTER).count()
    is_owner = master.is_owner(request.user)
    cancel = {}
    if master.status in (Event.DRAFT, Event.PUBLISHED):
        blocker = festival_cancel_blocker(master) if is_owner else _('Only its owner can cancel the festival.')
        cancel = {'cancel_blocker': blocker} if blocker else {
            'cancel_url': reverse('master-event-cancel', args=[master.slug])}
    return render(request, 'masters/manage_index.html', {
        'master': master, 'is_owner': is_owner, **cancel,
        'missing_publish_requirements': master.missing_publish_requirements() if master.status == Event.DRAFT else [],
        'date_count': date_count, 'event_count': master.events.count(),
        'incoming_request_count': incoming_request_count,
        'outgoing_invitation_count': outgoing_invitation_count,
        'sponsor_count': master.sponsors.count(), 'manager_count': master.managers.count(),
        'unique_people': len(set().union(*attendance.values())) if days else 0,
        'person_days': sum(map(len, attendance.values())) if days else 0,
        'meta': Meta(title=_('Manage – %(name)s') % {'name': master.name}),
    })


def _manage_page(request, master, template, title, **context):
    return render(request, template, {'master': master, 'page_title': title,
                                      'meta': Meta(title=f'{title} – {master.name}'), **context})


def _dates_page(request, master, form):
    """The festival's dates (components/dates_manager.html, as an event's): the hours are changed
    and a date removed through the calendar view, as a date is added."""
    calendar = reverse('master-event-calendar', args=[master.slug])
    dates = list(master.dates.all())
    for day in dates:
        day.update_url = day.remove_url = calendar
        day.remove_name = 'remove'
    return _manage_page(request, master, 'masters/manage_dates.html', _('Dates'), dates=dates, form=form,
                        add_url=calendar)


@login_required
@require_safe
def manage_dates(request, slug):
    return _dates_page(request, managed_master(request, slug), EventDateForm())


@login_required
@require_safe
def manage_events(request, slug):
    master = managed_master(request, slug)
    eligible = linkable_events(request.user, master)
    row_related = ('master_event', 'event__organizer_location', 'event__venue_location', 'event__master_event',
                   'created_by')
    link_requests = master.link_requests.awaiting_answer().select_related(*row_related).prefetch_related('event__dates')
    return _manage_page(
        request, master, 'masters/manage_events.html', _('Linked events'),
        linked_events=(master.events.select_related('organizer_location', 'venue_location', 'master_event')
                       .prefetch_related('dates').order_by('name', 'pk')),
        incoming_requests=list(link_requests.filter(initiated_by=MasterEventLinkRequest.EVENT)),
        outgoing_invitations=list(link_requests.filter(initiated_by=MasterEventLinkRequest.MASTER)),
        link_form=LinkEventToMasterForm(master, eligible),
        has_linkable_events=eligible.exists(),
        can_create_initiative=_can_propose_initiative(request, master, can_manage=True),
    )


@login_required
@require_safe
def manage_sponsors(request, slug):
    master = managed_master(request, slug)
    return _manage_page(request, master, 'masters/manage_sponsors.html', _('Sponsors'),
                        sponsors=master.sponsors.order_by('name', 'pk'))


@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def manage_managers(request, slug):
    """Its owner and managers, as a location's (partials/_team.html): every manager adds one, the
    owner removes them and hands the festival over (partials/_transfer_ownership.html)."""
    master = managed_master(request, slug, lock=request.method == 'POST')
    form = AddEventManagerForm(request.POST if request.method == 'POST' else None)
    if form.is_valid():
        master.managers.add(form.cleaned_data['manager'])
        messages.success(request, _('Manager added.'))
        return redirect('master-event-manage-managers', slug=slug)
    is_owner = master.is_owner(request.user)
    return _manage_page(
        request, master, 'masters/manage_managers.html', _('Managers'), form=form, is_owner=is_owner,
        managers=master.managers.exclude(pk=master.creator_id).order_by('nickname', 'pk'),
        transfer_form=TransferOwnershipForm() if is_owner else None,
    )


@login_required
@require_POST
@transaction.atomic
def manager_remove(request, slug, pk):
    """The owner removes a manager; the owner stays."""
    master = managed_master(request, slug, lock=True)
    if not master.is_owner(request.user):
        raise PermissionDenied
    profile = get_object_or_404(master.managers.exclude(pk=master.creator_id), pk=pk)
    master.managers.remove(profile)
    messages.success(request, _('Manager removed.'))
    return redirect('master-event-manage-managers', slug=slug)


@login_required
@require_POST
def transfer_ownership(request, slug):
    master = managed_master(request, slug)
    form = TransferOwnershipForm(request.POST)
    if not form.is_valid():
        messages.error(request, _('Select the new owner'))
        return redirect('master-event-manage-managers', slug=slug)
    new_owner = form.cleaned_data['new_owner']
    master.transfer_ownership(request.user, new_owner, stay_manager=form.cleaned_data['add_as_manager'])
    messages.success(request, _('Ownership transferred to %(name)s.') % {'name': new_owner.nickname})
    if master.can_manage(request.user):
        return redirect('master-event-manage-managers', slug=slug)
    return redirect('master-event-detail', slug=slug)


@login_required
@require_POST
@transaction.atomic
def register(request, slug):
    master = get_object_or_404(MasterEvent.objects.select_for_update(), slug=slug, status=Event.PUBLISHED)
    if not master.participation_enabled:
        raise PermissionDenied
    destination = master.get_absolute_url()
    eligible = set(master.dates.filter(date__gte=timezone.localdate()).values_list('pk', flat=True))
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

    first_choice, chosen, held = select_festival_days(master, request.user.user_profile, eligible, selected)
    if chosen:
        if first_choice:
            # Shown once by the page as a confirmation modal with the share CTA (joined_dialog)
            request.session['festival_just_joined'] = master.pk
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
    master = managed_master(request, slug, lock=True)
    if request.POST.get('remove'):
        try:
            day_id = int(request.POST['remove'])
        except ValueError:
            raise Http404
        day = get_object_or_404(master.dates, pk=day_id)
        try:
            with transaction.atomic():
                day.delete()
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(request, _('Date removed.'))
    else:
        form = EventDateForm(request.POST)
        if not form.is_valid():
            return _dates_page(request, master, form)  # the errors by each field, what was typed kept
        MasterEventDate.objects.update_or_create(
            master_event=master, date=form.cleaned_data['date'], defaults={
                'opening_time': form.cleaned_data['opening_time'], 'closing_time': form.cleaned_data['closing_time']})
        messages.success(request, _('Date saved.'))
    return redirect('master-event-manage-dates', slug=slug)


@login_required
@require_POST
def link(request, slug):
    master = managed_master(request, slug)
    unlink = 'remove' in request.POST
    try:
        event_id = int(request.POST['remove' if unlink else 'event'])
    except (KeyError, ValueError):
        raise Http404
    events = master.events.all() if unlink else linkable_events(request.user, master)
    event = get_object_or_404(events, pk=event_id)
    try:
        if unlink:
            set_master(event, master, request.user, unlink=True)
            messages.success(request, _('Event unlinked.'))
        else:
            outcome = request_or_link(event, master, request.user, initiated_by=MasterEventLinkRequest.MASTER)
            link_outcome_message(request, outcome, MasterEventLinkRequest.MASTER)
    except (Event.DoesNotExist, MasterEvent.DoesNotExist):
        raise Http404
    except ValidationError as error:
        messages.error(request, error.messages[0])
    return redirect('master-event-manage-events', slug=slug)


@login_required
@require_POST
def link_request_decision(request, slug, pk):
    master = managed_master(request, slug)
    link_request = get_object_or_404(master.link_requests, pk=pk)
    return answer_link_request(request, link_request, MasterEventLinkRequest.MASTER) or redirect(
        'master-event-manage-events', slug=slug)


@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def create_initiative(request, slug):
    """Create a draft event for a festival, pre-filled with the festival's venue and chosen dates."""
    master = get_object_or_404(
        MasterEvent.objects.select_related('venue_location').prefetch_related('dates'), slug=slug,
    )
    can_manage_master = master.can_manage(request.user)
    if not (master.is_published or can_manage_master):
        raise Http404
    if request.user.is_superuser:
        locations = Location.objects.order_by('name', 'pk')
        use_location_picker = True
    else:
        locations = Location.managed_by(request.user.user_profile).order_by('name', 'pk')
        use_location_picker = False
    if not locations.exists():
        raise PermissionDenied
    days = _initiative_days(master)
    if not days.exists():
        messages.error(request, _('This festival has no upcoming dates for new initiatives.'))
        return redirect('master-event-initiatives', slug=master.slug)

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
        event = form.save(commit=False)
        event.organizer_location = form.cleaned_data['organizer_location']
        event.creator = request.user.user_profile
        event.layout_mode = Event.LayoutMode.EVENT
        event.catalog_mode = ''
        copy_venue_from_master(event, master)
        event.save()
        for day in form.cleaned_data['dates']:
            EventDate.objects.create(
                event=event, date=day.date, opening_time=day.opening_time, closing_time=day.closing_time,
            )
        try:
            outcome = request_or_link(event, master, request.user, initiated_by=MasterEventLinkRequest.EVENT)
        except (PermissionDenied, ValidationError) as error:
            # Nothing is kept: the festival cannot take the initiative, the form says why
            transaction.set_rollback(True)
            form.add_error(None, error.messages[0] if isinstance(error, ValidationError)
                           else _('This festival is not open for requests.'))
        else:
            if outcome == 'linked':
                messages.success(request, _('Initiative created as a draft and linked to the festival.'))
            else:
                messages.success(request, _('Initiative created as a draft. Request sent to the festival organizers.'))
            return redirect('event-manage', slug=event.slug)

    title = _('Create initiative') if can_manage_master else _('Propose an initiative')
    return render(request, 'masters/create_initiative.html', {
        'master': master,
        'form': form,
        'single_location': single_location,
        'can_manage_master': can_manage_master,
        'page_title': title,
        'meta': Meta(title=f'{title} – {master.name}'),
    })


@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def sponsors(request, slug, pk=None):
    is_post = request.method == 'POST'
    master = managed_master(request, slug, lock=is_post)
    destination = reverse('master-event-manage-sponsors', args=[slug])
    linked_sponsors = master.sponsors.select_for_update(of=('self',)) if is_post else master.sponsors.all()
    sponsor = get_object_or_404(linked_sponsors, pk=pk) if pk is not None else None
    if is_post and sponsor and 'remove' in request.POST:
        master.sponsors.remove(sponsor)
        messages.success(request, _('Sponsor removed.'))
        return redirect(destination)

    form = SponsorForm(request.POST if is_post else None, request.FILES if is_post else None, instance=sponsor)
    if is_post and form.is_valid():
        if not sponsor or form.has_changed():
            edited = form.save(commit=False)
            if sponsor and sponsor.master_events.exclude(pk=master.pk).exists():
                # A manager's changes apply only to this manifestation.
                original_id = sponsor.pk
                edited.pk = None
                edited.save(force_insert=True)
                master.sponsors.remove(original_id)
            else:
                edited.save()
            master.sponsors.add(edited)
            messages.success(request, _('Sponsor updated.') if sponsor else _('Sponsor added.'))
        return redirect(destination)

    title = _('Edit sponsor') if sponsor else _('Add sponsor')
    return render(request, 'masters/sponsor.html', {
        'master': master, 'form': form, 'sponsor': sponsor, 'title': title, 'meta': Meta(title=title),
    })


@login_required
@require_POST
def publish(request, slug):
    """Publish a draft festival: its managers from the panel, staff reviewers from its page. Admins
    hear about it, so they can block an abusive one after the fact."""
    master = get_object_or_404(MasterEvent, slug=slug)
    try:
        published = master.publish(request.user)
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    else:
        if published:
            messages.success(request, _('%(name)s was published.') % {'name': master.name})
            notify_new_festival(master, request.user.user_profile)
            if not MasterEvent.can_approve(request.user):
                # It is published already: a mail error must not turn it into a 500.
                try:
                    emails.send_admin_notification_event_published(master, request.user.user_profile)
                except Exception:
                    logger.exception('Could not notify the admin about festival %s', master.pk)
    return redirect('master-event-manage' if master.can_manage(request.user) else 'master-event-detail', slug=slug)


@login_required
@require_POST
def unpublish(request, slug):
    """Back to draft: only its managers see it again."""
    master = managed_master(request, slug)
    if master.withdraw(request.user, Event.DRAFT):
        messages.success(request, _('The festival is back to draft and no longer visible to the public.'))
    return redirect('master-event-manage', slug=slug)
