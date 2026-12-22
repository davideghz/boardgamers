"""JSON API backing the Telegram Mini App.

Every endpoint authenticates from the signed `initData` header — see
`telegram_miniapp_auth` — never from the Django session.
"""

import json

from django.db.models import Prefetch, prefetch_related_objects
from django.http import JsonResponse
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from webapp.models import Event, GuestProfile, Location, LocationAccess, Player, Table
from webapp.services import event_attendance
from webapp.services.appointments import events_at
from webapp.services.attend import choosable_days, event_attend as attend_state, is_held_only
from webapp.services.event_attendance import (
    EventActionError, attend_event, attendance_by_day, cancel_attendance, day_attendance, event_attendees,
)
from webapp.services.tables import (
    TableActionError, add_guest, can_manage_roster, join_table, leave_table,
    remove_guest, set_member_names, viewer_member_location_ids,
)
from webapp.services.telegram import START_PARAM_SEPARATOR
from webapp.templatetags.custom_tags import render_markdown
from webapp.views.decorators import telegram_miniapp_auth
from webapp.views.event_views import upcoming_events_queryset
from webapp.views.telegram_app_views import ui_strings


def _members_note(host, profile):
    """Why the viewer may not join the tables of `host`, a location or an event, when they are for the
    members: the client offers no seat there, only to leave one."""
    if not host.table_join_access(profile).needs_membership:
        return ''
    location = host.organizer_location if isinstance(host, Event) else host
    return _('Reserved for members of %(name)s') % {'name': location.name}


def _serialize_table(table, joined_table_ids, players_by_table, members_note):
    players = [p.display_name for p in players_by_table[table.pk]]
    return {
        'slug': table.slug,
        'title': table.display_title,
        'game': table.game.name if table.game else '',
        'date': table.date.isoformat(),
        # 'l j E' = weekday + day + month in the locale's long-date form
        # ("Venerdì 11 Settembre"); the client groups by `date`, not by this.
        'day_label': formats.date_format(table.date, 'l j E'),
        'time_label': table.time.strftime('%H:%M'),
        'players_count': table.total_players,
        'max_players': table.max_players,
        'seats_available': max(0, table.seats_available),
        'unlimited_seats': table.unlimited_seats,
        'players': players,
        'is_joined': table.id in joined_table_ids,
        'members_note': members_note,
    }


def _players_prefetch():
    return Prefetch('player_set', queryset=Player.objects.select_related(
        'user_profile__user', 'guest_profile', 'guest_profile__owner'))


def _players_by_table(tables, profile):
    """Each table's players (prefetched), with the member registry's names where the viewer
    is a member of the table's location too (services.tables.set_member_names)."""
    players = {table.pk: list(table.player_set.all()) for table in tables}
    set_member_names([(table, players[table.pk]) for table in tables], viewer_member_location_ids(profile))
    return players


def _upcoming_tables():
    """The tables one may still join or leave, by date and time, ready to be serialized."""
    return (
        Table.objects.public()
        .filter(date__gte=timezone.localdate(), status__in=Table.JOIN_LEAVE_STATUSES)
        .select_related('game')
        .prefetch_related(_players_prefetch())
        .order_by('date', 'time')
    )


def _joined_ids(tables, profile):
    if profile is None:
        return set()
    return set(Player.objects.filter(user_profile=profile, table__in=tables).values_list('table_id', flat=True))


def _resolve_start(param):
    """(location, event slug or '') of a link's start param: `<location>` or `<location>__<event>`."""
    location = Location.objects.filter(slug=param).first()
    if location:
        return location, ''
    slug, _separator, event_slug = param.partition(START_PARAM_SEPARATOR)
    return Location.objects.filter(slug=slug).first(), event_slug


@require_GET
@telegram_miniapp_auth
def bootstrap(request):
    """Everything the Mini App needs on open: who the viewer is, which location
    the link pointed at, and that location's upcoming tables and events."""
    slug = request.telegram_start_param
    if not slug:
        return JsonResponse({'error': 'no_location'}, status=400)

    location, event_slug = _resolve_start(slug)
    if not location:
        return JsonResponse({'error': 'unknown_location'}, status=404)

    profile = request.telegram_profile

    tables = list(_upcoming_tables().filter(location=location))
    joined_table_ids = _joined_ids(tables, profile)
    players_by_table = _players_by_table(tables, profile)
    members_note = _members_note(location, profile)
    # As the location's page: the events it organizes, hosts or sponsors
    events = list(upcoming_events_queryset().filter(pk__in=events_at([location.pk]).values('pk')))

    return JsonResponse({
        # Re-sent in the viewer's own language: the shell was rendered before
        # anyone knew who was opening it.
        'strings': ui_strings(),
        'linked': profile is not None,
        'telegram_user': {
            'first_name': request.telegram_user.get('first_name', ''),
        },
        'profile': {'nickname': profile.nickname} if profile else None,
        'location': {
            'name': location.name,
            'slug': location.slug,
            'city': location.city or '',
            'cover_url': location.cover_url,
            'web_url': request.build_absolute_uri(
                reverse('location-detail', kwargs={'slug': location.slug})),
        },
        'tables': [_serialize_table(t, joined_table_ids, players_by_table, members_note) for t in tables],
        'events': _serialize_events(events, profile),
        # The event the link points at, opened right away
        'open_event': event_slug,
    })


# ── Events ────────────────────────────────────────────────────────────────────

def _time_label(value):
    return value.strftime('%H:%M') if value else ''


def _seats_available(tables):
    """The free seats of these tables in all; None when one of them has no limit."""
    if any(table.unlimited_seats for table in tables):
        return None
    return sum(max(0, table.seats_available) for table in tables)


def _attend_action(attend):
    """What «Partecipa» does for the viewer: 'attend', 'leave', 'choose' (the days, on the event's
    page), 'held' (in through their tables, nothing to cancel), 'members' or None."""
    if attend.state == 'join':
        return 'choose' if attend.choose else 'attend'
    if attend.state == 'members':
        return 'members'
    if attend.state != 'joined':
        return None
    if not attend.days:  # an event without an organizer: no days to choose
        return 'leave'
    if not attend.free_days:
        return 'held'
    if attend.choose:
        return 'choose'
    return 'leave' if attend.chosen_free else 'attend'


def _serialize_event(event, profile, tables, expected):
    """An event as its card wants it. `tables`: those one may book; `expected`: day_attendance."""
    today = timezone.localdate()
    dates = event.sorted_dates
    day = next((d for d in dates if d.date >= today), dates[-1] if dates else None)
    participant = event.participants.filter(user_profile=profile).first() if profile else None
    access = (event.organizer_location.event_join_access(profile)
              if event.organizer_location_id else LocationAccess())
    attend = attend_state(
        profile, event, days=choosable_days(event, profile, participant, dates, today),
        is_participant=participant is not None, is_concluded=event.is_concluded(today),
        access=access, held_only=is_held_only(event, participant))
    return {
        'slug': event.slug,
        'name': event.name,
        'type': event.get_type_display(),
        'place': event.place_label,
        'date': day.date.isoformat() if day else '',
        'day_label': formats.date_format(day.date, 'l j E') if day else '',
        'time_label': _time_label(day.opening_time) if day else '',
        'end_time_label': _time_label(day.closing_time) if day else '',
        'participants_count': (
            expected.get((event.pk, day.date), 0) if day and event.show_participants else 0),
        'participation_enabled': event.participation_enabled,
        'tables_count': len(tables),
        'seats_available': _seats_available(tables),
        'is_attending': attend.state == 'joined',
        'action': _attend_action(attend),
        'attend_day': attend.one_day,
        # Why the viewer may not attend; its tables have their own
        'members_note': _('Reserved for members of %(name)s') % {'name': event.organizer_location.name}
                        if access.needs_membership else '',
        'days': [
            {
                'id': d.pk,
                'label': formats.date_format(d.date, 'l j E'),
                'time_label': '–'.join(filter(None, [_time_label(d.opening_time), _time_label(d.closing_time)])),
                'selected': d.selected,
                'locked_by': d.locked_by,
            }
            for d in attend.days
        ],
    }


def _serialize_events(events, profile):
    tables = {event.pk: [] for event in events}
    for table in _upcoming_tables().filter(event__in=events):
        tables[table.event_id].append(table)
    expected = day_attendance(events)
    return [_serialize_event(event, profile, tables[event.pk], expected) for event in events]


def _serialize_event_detail(event, profile, request):
    tables = list(_upcoming_tables().filter(event=event))
    joined = _joined_ids(tables, profile)
    players_by_table = _players_by_table(tables, profile)
    members_note = _members_note(event, profile)
    payload = _serialize_event(event, profile, tables, day_attendance([event]))
    return {
        **payload,
        'participants_count': (
            len(event_attendees(event, attendance_by_day([event], public=True)))
            if event.show_participants else 0),
        'cover_url': event.cover_url,
        'is_concluded': event.is_concluded(),
        # Sanitised as a table's description
        'description_html': str(render_markdown(event.description)),
        'tables': [_serialize_table(table, joined, players_by_table, members_note) for table in tables],
        'web_url': request.build_absolute_uri(event.get_absolute_url()),
    }


def _resolve_event(slug):
    return (
        Event.objects.filter(slug=slug, status=Event.PUBLISHED)
        .select_related('organizer_location', 'venue_location').prefetch_related('dates').first())


@require_GET
@telegram_miniapp_auth
def event_detail(request, slug):
    event = _resolve_event(slug)
    if event is None:
        return JsonResponse({'error': 'unknown_event', 'detail': _('Event not found.')}, status=404)
    return JsonResponse({'event': _serialize_event_detail(event, request.telegram_profile, request)})


def _event_action(request, slug, action):
    if request.telegram_profile is None:
        return JsonResponse(
            {'error': 'not_linked',
             'detail': _('Connect your Board-Gamers account to attend.')},
            status=403)

    event = _resolve_event(slug)
    if event is None:
        return JsonResponse({'error': 'unknown_event', 'detail': _('Event not found.')}, status=404)

    try:
        outcome = action(request.telegram_profile, event)
    except EventActionError as error:
        return JsonResponse({'error': error.code, 'detail': str(error.message)}, status=409)

    warnings = []
    if outcome == event_attendance.HELD:
        warnings.append({'code': 'held', 'detail': _(
            'You are still attending on the days of your tables: leave them to cancel.')})
    return JsonResponse({
        'event': _serialize_event_detail(_resolve_event(slug), request.telegram_profile, request),
        'warnings': warnings,
    })


@csrf_exempt
@require_POST
@telegram_miniapp_auth
def event_attend(request, slug):
    try:
        payload = json.loads(request.body or '{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = None
    days = payload.get('days', []) if isinstance(payload, dict) else None
    if not isinstance(days, list):
        return JsonResponse({'error': 'invalid_days'}, status=400)

    def action(profile, event):
        # attend_event takes no days as leaving, for the site's panel; here that is event_leave's job
        if event.organizer_location_id and not days:
            raise EventActionError('invalid_days', _('Choose one of the event dates.'))
        return attend_event(profile, event, days)

    return _event_action(request, slug, action)


@csrf_exempt
@require_POST
@telegram_miniapp_auth
def event_leave(request, slug):
    return _event_action(request, slug, cancel_attendance)


# ── Actions ───────────────────────────────────────────────────────────────────

def _resolve_table(slug):
    """The Mini App only operates on public tables: a location's, and a published event's with
    table booking on."""
    return Table.objects.public().filter(slug=slug).first()


def _table_state(table, profile):
    """The table as the client should redraw it after an action."""
    joined = set(
        Player.objects
        .filter(user_profile=profile, table=table)
        .values_list('table_id', flat=True)
    )
    prefetch_related_objects([table], _players_prefetch())
    return _serialize_table(table, joined, _players_by_table([table], profile),
                            _members_note(table.event or table.location, profile))


def _table_action(request, slug, action):
    if request.telegram_profile is None:
        return JsonResponse(
            {'error': 'not_linked',
             'detail': _('Connect your Board-Gamers account to book a seat.')},
            status=403)

    table = _resolve_table(slug)
    if table is None:
        return JsonResponse({'error': 'unknown_table'}, status=404)

    try:
        result = action(request.telegram_profile, table)
    except TableActionError as error:
        return JsonResponse(
            {'error': error.code, 'detail': str(error.message)}, status=409)

    warnings = getattr(result, 'warnings', [])
    table.refresh_from_db()
    return JsonResponse({
        'table': _table_state(table, request.telegram_profile),
        'warnings': [{'code': w.code, 'detail': str(w.message)} for w in warnings],
    })


@csrf_exempt
@require_POST
@telegram_miniapp_auth
def join(request, slug):
    return _table_action(request, slug, join_table)


@csrf_exempt
@require_POST
@telegram_miniapp_auth
def leave(request, slug):
    return _table_action(request, slug, leave_table)


# ── Detail ────────────────────────────────────────────────────────────────────

def _may_remove(player, table, profile):
    """Mirrors remove_guest's permission rule, so the client only draws a remove
    control where the action would actually succeed."""
    if profile is None:
        return False
    return (player.guest_profile.owner_id == profile.id
            or can_manage_roster(profile, table))


def _serialize_detail(table, profile, request):
    players = list(
        table.player_set
        .select_related('user_profile__user', 'guest_profile', 'guest_profile__owner')
        .all()
    )
    is_joined = any(p.user_profile_id == getattr(profile, 'id', None) for p in players)
    set_member_names([(table, players)], viewer_member_location_ids(profile))

    # Guests this viewer could still bring: their own, not already seated here.
    guests = []
    if profile and (is_joined or can_manage_roster(profile, table)):
        seated = {p.guest_profile_id for p in players if p.guest_profile_id}
        guests = [
            {'id': g.id, 'name': g.name}
            for g in GuestProfile.objects.filter(owner=profile).exclude(id__in=seated)
        ]

    return {
        'slug': table.slug,
        'title': table.display_title,
        'game': table.game.name if table.game else '',
        'cover_url': table.cover_url,
        'date': table.date.isoformat(),
        'day_label': formats.date_format(table.date, 'l j E'),
        'time_label': table.time.strftime('%H:%M'),
        'end_time_label': table.end_time.strftime('%H:%M'),
        # Sanitised by the same filter the website uses: p/strong/em/ul/ol/li/br.
        'description_html': str(render_markdown(table.description)),
        'players': [
            {
                'id': p.id,
                'name': p.display_name,
                'is_guest': p.is_guest,
                'can_remove': p.is_guest and _may_remove(p, table, profile),
            }
            for p in players
        ],
        'players_count': table.total_players,
        'max_players': table.max_players,
        'seats_available': max(0, table.seats_available),
        'unlimited_seats': table.unlimited_seats,
        'external_players': table.external_players,
        'is_joined': is_joined,
        'members_note': _members_note(table.event or table.location, profile),
        'links': [
            {'label': link.display_label, 'url': link.url}
            for link in table.links.all()
        ],
        'guests': guests,
        'web_url': request.build_absolute_uri(
            reverse('table-detail', kwargs={'slug': table.slug})),
    }


@require_GET
@telegram_miniapp_auth
def detail(request, slug):
    table = _resolve_table(slug)
    if table is None:
        return JsonResponse({'error': 'unknown_table'}, status=404)
    return JsonResponse(
        {'table': _serialize_detail(table, request.telegram_profile, request)})


# ── Guests ────────────────────────────────────────────────────────────────────

def _guest_action(request, slug, resolve, action):
    if request.telegram_profile is None:
        return JsonResponse(
            {'error': 'not_linked',
             'detail': _('Connect your Board-Gamers account to book a seat.')},
            status=403)

    table = _resolve_table(slug)
    if table is None:
        return JsonResponse({'error': 'unknown_table'}, status=404)

    target = resolve(request, table)
    if target is None:
        return JsonResponse({'error': 'unknown_guest'}, status=404)

    try:
        action(request.telegram_profile, table, target)
    except TableActionError as error:
        return JsonResponse(
            {'error': error.code, 'detail': str(error.message)}, status=409)

    table.refresh_from_db()
    return JsonResponse(
        {'table': _serialize_detail(table, request.telegram_profile, request)})


@csrf_exempt
@require_POST
@telegram_miniapp_auth
def guest_add(request, slug):
    def resolve(req, table):
        try:
            guest_id = json.loads(req.body or '{}').get('guest_id')
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        # Scoped to the viewer: nobody can seat someone else's guest.
        return GuestProfile.objects.filter(
            id=guest_id, owner=req.telegram_profile).first()

    return _guest_action(request, slug, resolve, add_guest)


@csrf_exempt
@require_POST
@telegram_miniapp_auth
def guest_remove(request, slug, player_id):
    def resolve(req, table):
        return Player.objects.filter(
            id=player_id, table=table, guest_profile__isnull=False).first()

    return _guest_action(request, slug, resolve, remove_guest)
