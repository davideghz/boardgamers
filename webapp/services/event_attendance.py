from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from webapp.models import Event, EventParticipant, EventParticipantDate, MasterEventDateParticipant, Player
from webapp.services import presence


@transaction.atomic
def select_event_days(event, profile, ids):
    """The days `profile` chooses at `event`, among the ones still to come. A day held by a seat
    (services/presence.py) stays, unchosen. True when the user had chosen nothing before («Ci sei!»)."""
    event = Event.objects.select_for_update().get(pk=event.pk)
    eligible = set(event.dates.filter(date__gte=timezone.localdate()).values_list('pk', flat=True))
    try:
        selected = {int(value) for value in ids}
    except (TypeError, ValueError) as error:
        raise ValidationError(_('Choose one of the event dates.')) from error
    if not selected and len(eligible) == 1:
        selected = eligible
    if not selected or selected - eligible:
        raise ValidationError(_('Choose one of the event dates.'))
    participant, _created = EventParticipant.objects.get_or_create(event=event, user_profile=profile)
    first_choice = not participant.selected_dates.filter(chosen=True).exists()
    _unchoose(participant, event, eligible - selected)
    EventParticipantDate.objects.bulk_create([
        EventParticipantDate(participant=participant, event_date_id=pk) for pk in selected
    ], ignore_conflicts=True)
    participant.selected_dates.filter(event_date_id__in=selected, chosen=False).update(chosen=True)
    presence.sync_event_festival_days(profile.pk, event)
    return first_choice


def _unchoose(participant, event, date_ids):
    """The days no longer chosen: gone, unless a seat holds them."""
    held = set(presence.event_locks(participant.user_profile, event))
    rows = participant.selected_dates.filter(event_date_id__in=date_ids, chosen=True).select_related('event_date')
    for row in rows:
        if row.event_date.date in held:
            row.chosen = False
            row.save(update_fields=['chosen'])
        else:
            row.delete()


@transaction.atomic
def leave_event(event, profile):
    """Cancels what `profile` chose at `event`; the days their seats hold stay. True when nothing is
    left (no longer attending), False when a seat still holds a day, None when there was nothing."""
    participant = EventParticipant.objects.filter(event=event, user_profile=profile).first()
    if not participant:
        return None
    if event.organizer_location_id:
        _unchoose(participant, event, participant.selected_dates.values_list('event_date_id', flat=True))
        if participant.selected_dates.exists():
            presence.sync_event_festival_days(profile.pk, event)
            return False
    participant.delete()
    presence.sync_event_festival_days(profile.pk, event)
    return True


@transaction.atomic
def select_festival_days(master, profile, eligible, selected):
    """The festival's days `profile` chooses among `eligible` (pks); a day held by one of their
    initiatives stays, unchosen. (first choice, any day chosen now, any day still held)."""
    rows = profile.master_event_registrations.filter(master_event_date_id__in=eligible).select_related(
        'master_event_date')
    first_choice = not rows.filter(chosen=True).exists()
    held = set(presence.festival_locks(profile, master))
    for row in rows.filter(chosen=True).exclude(master_event_date_id__in=selected):
        if row.master_event_date.date in held:
            row.chosen = False
            row.save(update_fields=['chosen'])
        else:
            row.delete()
    MasterEventDateParticipant.objects.bulk_create([
        MasterEventDateParticipant(user_profile=profile, master_event_date_id=pk) for pk in selected
    ], ignore_conflicts=True)
    rows.filter(master_event_date_id__in=selected, chosen=False).update(chosen=True)
    return first_choice, bool(selected), rows.filter(chosen=False).exists()


def attendance_by_day(events, *, public=False):
    """A stable user or guest identity per day, across the supplied events: their presences, chosen
    or held by a seat (services/presence.py), and the guests at their tables open to the public, who
    have no account to hold a presence. Not `public` (the managers' figures), also whoever plays at
    the internal tables."""
    days = defaultdict(set)
    presences = EventParticipantDate.objects.filter(participant__event__in=events).order_by().values_list(
        'event_date__date', 'participant__user_profile_id').distinct()
    for day, person in presences:
        days[day].add(('profile', person))
    for day, profile, guest in _players(Player.objects.filter(table__event__in=events), public):
        days[day].add(('profile', profile) if profile else ('guest', guest))
    return days


def _players(players, public):
    """The seats a count adds to the presences: the guests at the tables open to the public and,
    not `public`, everyone at the internal ones. (date, profile, guest), event first with `with_event`."""
    open_tables = Q(table__event__table_booking_enabled=True)
    seats = players.filter(open_tables, guest_profile__isnull=False)
    if not public:
        seats = players.filter(Q(open_tables, guest_profile__isnull=False) | ~open_tables)
    return seats.filter(Q(user_profile__isnull=False) | Q(guest_profile__isnull=False)).order_by().values_list(
        'table__date', 'user_profile_id', 'guest_profile_id').distinct()


def manifestation_attendance(master, calendar):
    """Who is at the festival on each of its days: its presences (chosen, or held by its published
    initiatives) and the guests at their tables open to the public."""
    if not calendar:
        return {}
    days = defaultdict(set)
    for day, profile in MasterEventDateParticipant.objects.filter(master_event_date__master_event=master).values_list(
            'master_event_date__date', 'user_profile_id'):
        days[day].add(('profile', profile))
    guests = Player.objects.filter(table__event__master_event=master, table__event__status=Event.PUBLISHED)
    for day, profile, guest in _players(guests, True):
        days[day].add(('guest', guest))
    return {day.date: days[day.date] for day in calendar}


def day_attendance(events):
    """How many people are expected on each day of the given events, as their public pages count
    them (attendance_by_day with public=True): their presences and the guests at their tables open to
    the public. For many event cards in two queries: {(event pk, date): count}."""
    event_ids = {event.pk for event in events}
    people = defaultdict(set)  # (event pk, day) -> identities
    if event_ids:
        presences = EventParticipantDate.objects.filter(participant__event_id__in=event_ids)
        for event_id, day, profile in presences.order_by().values_list(
                'participant__event_id', 'event_date__date', 'participant__user_profile_id').distinct():
            people[event_id, day].add(('profile', profile))
        guests = Player.objects.filter(table__event_id__in=event_ids, table__event__table_booking_enabled=True,
                                       guest_profile__isnull=False)
        for event_id, day, guest in guests.order_by().values_list(
                'table__event_id', 'table__date', 'guest_profile_id').distinct():
            people[event_id, day].add(('guest', guest))
    return {key: len(who) for key, who in people.items()}
