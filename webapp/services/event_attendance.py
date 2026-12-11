from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from webapp.messages import MSG_VERIFY_EMAIL_BEFORE_PROCEEDING
from webapp.models import Event, EventParticipant, EventParticipantDate, FestivalDateParticipant, Player
from webapp.services import presence


class EventActionError(Exception):
    """An action on an event refused by the rules, as tables.TableActionError: `code` for the JSON
    API, `message` for people."""

    def __init__(self, code, message=''):
        super().__init__(message)
        self.code = code
        self.message = message


# What «Partecipa» and «Annulla partecipazione» led to
JOINED, SAVED, ALREADY_IN, LEFT, HELD, NOT_IN = 'joined', 'saved', 'already_in', 'left', 'held', 'not_in'


def _open_event(profile, event, concluded_message):
    """The event, locked for a change to its participants: visible to `profile` and not over."""
    event = Event.objects.select_for_update().get(pk=event.pk)
    if not event.is_published and not (profile.user.is_superuser or event.is_manager(profile)):
        raise EventActionError('unknown_event')
    if event.is_concluded():
        raise EventActionError('event_concluded', concluded_message)
    return event


@transaction.atomic
def attend_event(profile, event, day_ids):
    """«Partecipa» of `profile` at `event`, on the days `day_ids`; without any, who is in leaves (no
    day left in the panel). JOINED, SAVED (the days changed), ALREADY_IN, or cancel_attendance's."""
    event = _open_event(profile, event, _("This event has already ended, registration is closed."))
    if event.organizer_location_id and not event.organizer_location.can_join_events(profile):
        raise EventActionError('members_only', _('This event is reserved for members.'))
    if not event.participation_enabled:
        raise EventActionError('participation_off', _('This event does not collect participants.'))
    is_participant = event.participants.filter(user_profile=profile).exists()
    if event.organizer_location_id and not day_ids and is_participant:
        return _cancel(event, profile)
    if not (profile.is_email_verified or is_participant):
        # As joining a table: a new participation needs a verified email; who is in already may
        # still change their days or leave
        raise EventActionError('email_not_verified', MSG_VERIFY_EMAIL_BEFORE_PROCEEDING)
    if not event.organizer_location_id:
        _participant, created = EventParticipant.objects.get_or_create(event=event, user_profile=profile)
        return JOINED if created else ALREADY_IN
    try:
        return JOINED if select_event_days(event, profile, day_ids) else SAVED
    except ValidationError as error:
        raise EventActionError('invalid_days', error.messages[0]) from error


@transaction.atomic
def cancel_attendance(profile, event):
    """«Annulla partecipazione»: LEFT, HELD (a seat still holds a day) or NOT_IN."""
    event = _open_event(profile, event, _("This event has already ended, you can't leave it."))
    return _cancel(event, profile)


def _cancel(event, profile):
    return {True: LEFT, False: HELD, None: NOT_IN}[leave_event(event, profile)]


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
def select_festival_days(festival, profile, eligible, selected):
    """The festival's days `profile` chooses among `eligible` (pks); a day held by one of their
    initiatives stays, unchosen. (first choice, any day chosen now, any day still held)."""
    rows = profile.festival_registrations.filter(festival_date_id__in=eligible).select_related(
        'festival_date')
    first_choice = not rows.filter(chosen=True).exists()
    held = set(presence.festival_locks(profile, festival))
    for row in rows.filter(chosen=True).exclude(festival_date_id__in=selected):
        if row.festival_date.date in held:
            row.chosen = False
            row.save(update_fields=['chosen'])
        else:
            row.delete()
    FestivalDateParticipant.objects.bulk_create([
        FestivalDateParticipant(user_profile=profile, festival_date_id=pk) for pk in selected
    ], ignore_conflicts=True)
    rows.filter(festival_date_id__in=selected, chosen=False).update(chosen=True)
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


def event_attendees(event, days):
    """Who comes to `event` and when, {identity: its days}, from its attendance_by_day, with who
    registered without any day. An event without an organizer only has undated registrations."""
    attendees = defaultdict(set)
    if not event.organizer_location_id:
        return {('profile', pk): set() for pk in event.participants.values_list('user_profile_id', flat=True)}
    for day, people in days.items():
        for who in people:
            attendees[who].add(day)
    for pk in event.participants.filter(selected_dates__isnull=True).values_list('user_profile_id', flat=True):
        attendees.setdefault(('profile', pk), set())
    return attendees


def _players(players, public):
    """The seats a count adds to the presences: the guests at the tables open to the public and,
    not `public`, everyone at the internal ones. (date, profile, guest), event first with `with_event`."""
    open_tables = Q(table__event__table_booking_enabled=True)
    seats = players.filter(open_tables, guest_profile__isnull=False)
    if not public:
        seats = players.filter(Q(open_tables, guest_profile__isnull=False) | ~open_tables)
    return seats.filter(Q(user_profile__isnull=False) | Q(guest_profile__isnull=False)).order_by().values_list(
        'table__date', 'user_profile_id', 'guest_profile_id').distinct()


def festival_attendance(festival, calendar):
    """Who is at the festival on each of its days: its presences (chosen, or held by its published
    initiatives) and the guests at their tables open to the public."""
    if not calendar:
        return {}
    days = defaultdict(set)
    for day, profile in FestivalDateParticipant.objects.filter(festival_date__festival=festival).values_list(
            'festival_date__date', 'user_profile_id'):
        days[day].add(('profile', profile))
    guests = Player.objects.filter(table__event__festival=festival, table__event__status=Event.PUBLISHED)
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
