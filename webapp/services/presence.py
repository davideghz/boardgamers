"""Who is at an event or a festival on a day, kept as rows on every level so that the pages only count
them. A row is there because the user chose the day (`chosen`) or because a lower level holds it:

- an event's day (EventParticipantDate): a seat at one of its tables open to the public that day;
- a festival's day (MasterEventDateParticipant): a presence at one of its published initiatives that day.

A held day is locked in the days panel (`event_locks`, `festival_locks`) and goes with its reason,
unless the user chose it too. `sync_*` bring a person's rows in line with their reasons, from the
table up to the festival; the write paths call them (signals for the tables, the services for the
choices). Legacy events without an organizing location keep their undated registrations.
"""
from collections import defaultdict

from webapp.models import (
    Event, EventDate, EventParticipant, EventParticipantDate, MasterEventDate, MasterEventDateParticipant, Player,
)


def _seats(event_id, date):
    """The seats that hold an event's day: its tables open to the public, once it is published."""
    return Player.objects.filter(
        table__event_id=event_id, table__date=date, user_profile__isnull=False,
        table__event__status=Event.PUBLISHED, table__event__table_booking_enabled=True,
    )


def _initiative_days(master_id, date):
    """The presences that hold a festival's day: at its published initiatives that day."""
    return EventParticipantDate.objects.filter(
        participant__event__master_event_id=master_id, participant__event__status=Event.PUBLISHED,
        event_date__date=date,
    )


def sync_event_day(profile_id, event_date):
    """A person's row on an event's day, as their seats there say; then its festival's day."""
    event = event_date.event
    if not event.organizer_location_id:
        return
    held = _seats(event.pk, event_date.date).filter(user_profile_id=profile_id).exists()
    row = EventParticipantDate.objects.filter(participant__event=event, participant__user_profile_id=profile_id,
                                              event_date=event_date).first()
    if held and not row:
        participant, _created = EventParticipant.objects.get_or_create(event=event, user_profile_id=profile_id)
        EventParticipantDate.objects.create(participant=participant, event_date=event_date, chosen=False)
    elif row and not held and not row.chosen:
        participant = row.participant
        row.delete()
        if not participant.selected_dates.exists():
            participant.delete()  # nothing chosen, nothing held: no longer there
    if event.master_event_id:
        sync_festival_day(profile_id, event.master_event_id, event_date.date)


def sync_festival_day(profile_id, master_id, date):
    """A person's row on a festival's day, as their presences at its initiatives say."""
    master_date = MasterEventDate.objects.filter(master_event_id=master_id, date=date).first()
    if not master_date:
        return
    held = _initiative_days(master_id, date).filter(participant__user_profile_id=profile_id).exists()
    row = MasterEventDateParticipant.objects.filter(master_event_date=master_date, user_profile_id=profile_id).first()
    if held and not row:
        MasterEventDateParticipant.objects.create(master_event_date=master_date, user_profile_id=profile_id,
                                                  chosen=False)
    elif row and not held and not row.chosen:
        row.delete()


def sync_event_festival_days(profile_id, event):
    """After a person's choices at an event: its festival's days on the event's dates."""
    if event.master_event_id:
        for date in event.dates.values_list('date', flat=True):
            sync_festival_day(profile_id, event.master_event_id, date)


def sync_seat(profile_id, event_id, date):
    """After a seat taken or given up at an event's table on `date`."""
    event_date = EventDate.objects.select_related('event').filter(event_id=event_id, date=date).first()
    if profile_id and event_date:
        sync_event_day(profile_id, event_date)


def sync_event(event, master_ids=()):
    """After a change to the whole event (tables opened or closed to the public, published,
    linked to a festival or taken out of one, in `master_ids`): everyone with a seat or a row there."""
    if not event.organizer_location_id:
        return
    people = set(EventParticipant.objects.filter(event=event).values_list('user_profile_id', flat=True))
    people |= set(Player.objects.filter(table__event=event, user_profile__isnull=False)
                  .values_list('user_profile_id', flat=True))
    days = list(event.dates.all())
    for profile_id in people:
        for event_date in days:
            sync_event_day(profile_id, event_date)
            for master_id in master_ids:
                if master_id != event.master_event_id:
                    sync_festival_day(profile_id, master_id, event_date.date)


def event_locks(profile, event):
    """The event's days held by the user's seats: {date: the tables, as «Title, 15:00»}."""
    locks = defaultdict(list)
    if profile and event.organizer_location_id:
        for player in Player.objects.filter(
                user_profile=profile, table__event=event, table__event__status=Event.PUBLISHED,
                table__event__table_booking_enabled=True).select_related('table__game').order_by('table__time'):
            table = player.table
            locks[table.date].append(table)
    return dict(locks)


def festival_locks(profile, master):
    """The festival's days held by the user, by the lowest reason, the one to remove to free the
    day: {date: {'tables': their seats' tables, 'events': the initiatives they chose themselves}}.
    An initiative's day held only by a seat names the table, not the initiative."""
    locks = defaultdict(lambda: {'tables': [], 'events': []})
    if profile:
        rows = EventParticipantDate.objects.filter(
            participant__user_profile=profile, participant__event__master_event=master,
            participant__event__status=Event.PUBLISHED,
        ).select_related('participant__event', 'event_date').order_by('participant__event__name')
        for row in rows:
            if row.chosen:
                locks[row.event_date.date]['events'].append(row.participant.event)
        seats = Player.objects.filter(
            user_profile=profile, table__event__master_event=master, table__event__status=Event.PUBLISHED,
            table__event__table_booking_enabled=True,
        ).select_related('table__game').order_by('table__time')
        for seat in seats:
            locks[seat.table.date]['tables'].append(seat.table)
    return dict(locks)
