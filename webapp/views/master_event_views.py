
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

from webapp.forms import AddEventManagerForm, EventDateForm, MasterEventForm, SponsorForm
from webapp.models import Event, MasterEvent, MasterEventDate, Table
from webapp.services.attend import festival_attend, with_gaps
from webapp.services.event_attendance import manifestation_attendance, select_festival_days
from webapp.services.presence import festival_locks
from webapp.services.master_catalog import MasterCatalog, festival_nav
from webapp.services.master_events import collaborators, linkable_events, public_children, public_program, set_master
from webapp.services.my_activities import festival_activities
from webapp.views.event_views import event_program_filters, library_context, program_context, program_grid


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
        'can_manage': can_manage, 'can_approve': can_approve and master.status == Event.DRAFT,
        'my_activities': festival_activities(request.user, master) if request.user.is_authenticated else [],
        'open_tables': public_program(master).filter(status=Table.OPEN, date__gte=today).count()
        if nav['has_program'] else 0,
        'library_total': MasterCatalog(master).games().count() if nav['has_library'] else 0,
        'sponsors': master.sponsors.all(),
        'collaborators': collaborators(master),
        'meta': Meta(title=master.name, image=request.build_absolute_uri(master.cover_url)),
    })


@require_safe
def initiatives(request, slug):
    """The festival's initiatives: its public events, one row each with what it brings (tables
    open to the public, a library, or just free play), so one knows where to book and where to play."""
    master, *_permissions = visible_master(request, slug)
    games_per_event = MasterCatalog(master).games_per_event()
    events = list(public_children(master).prefetch_related('dates'))
    for event in events:
        event.library_games = games_per_event.get(event.pk, 0)
        event.library_games_label = str(event.library_games)
    return render(request, 'masters/initiatives.html', {
        **festival_context(request, master, 'initiatives'), 'events': events,
        'meta': Meta(title=_('Initiatives – %(name)s') % {'name': master.name}),
    })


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
    """The festival's management panel (plan G4): approval and what is missing on top, then
    its four pages: data, dates, linked events, sponsors and managers."""
    master = managed_master(request, slug)
    date_count = master.dates.count()
    # The attendance figures, for its managers only (the public page has the people expected)
    days = list(master.dates.all())
    attendance = manifestation_attendance(master, days)
    pending = []
    if not date_count:
        pending.append(_('Add at least one date: a festival is published with its calendar.'))
    if not master.events.exists():
        pending.append(_('Link the events that take place during the festival.'))
    return render(request, 'masters/manage_index.html', {
        'master': master, 'can_approve': MasterEvent.can_approve(request.user), 'pending': pending,
        'date_count': date_count, 'event_count': master.events.count(),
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
    return _manage_page(
        request, master, 'masters/manage_events.html', _('Linked events'),
        linked_events=master.events.select_related('organizer_location').order_by('name', 'pk'),
        linkable_events=linkable_events(request.user, master).select_related('organizer_location').order_by('name', 'pk'),
    )


@login_required
@require_safe
def manage_people(request, slug):
    master = managed_master(request, slug)
    return _manage_page(request, master, 'masters/manage_people.html', _('Sponsors and managers'),
                        sponsors=master.sponsors.all(), manager_form=AddEventManagerForm())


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
@transaction.atomic
def managers(request, slug):
    master = managed_master(request, slug, lock=True)
    if request.POST.get('remove'):
        try:
            profile_id = int(request.POST['remove'])
        except ValueError:
            raise Http404
        profile = get_object_or_404(master.managers, pk=profile_id)
        if master.managers.count() > 1:
            master.managers.remove(profile)
        else:
            messages.error(request, _('Keep at least one manager.'))
    else:
        form = AddEventManagerForm(request.POST)
        if form.is_valid():
            master.managers.add(form.cleaned_data['manager'])
        else:
            messages.error(request, _('Select a manager'))
    return redirect('master-event-manage-people', slug=slug)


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
        set_master(event, master, request.user, unlink=unlink)
    except (Event.DoesNotExist, MasterEvent.DoesNotExist):
        raise Http404
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, _('Event unlinked.') if unlink else _('Event linked.'))
    return redirect('master-event-manage-events', slug=slug)


@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def sponsors(request, slug, pk=None):
    is_post = request.method == 'POST'
    master = managed_master(request, slug, lock=is_post)
    destination = reverse('master-event-manage-people', args=[slug]) + '#master-event-sponsors'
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
def approve(request, slug):
    if not MasterEvent.can_approve(request.user):
        raise PermissionDenied
    master = get_object_or_404(MasterEvent, slug=slug)
    try:
        if master.approve(request.user):
            messages.success(request, _('%(name)s was published.') % {'name': master.name})
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    return redirect('master-event-detail', slug=slug)
