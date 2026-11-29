from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from webapp.models import Event, EventParticipant, EventParticipantDate, MasterEventDateParticipant, Player


@transaction.atomic
def select_event_days(event, profile, ids):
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
    participant, created = EventParticipant.objects.get_or_create(event=event, user_profile=profile)
    participant.selected_dates.filter(event_date_id__in=eligible - selected, inferred_from_booking=False).delete()
    EventParticipantDate.objects.bulk_create([
        EventParticipantDate(participant=participant, event_date_id=pk) for pk in selected
    ], ignore_conflicts=True)
    participant.selected_dates.filter(
        event_date_id__in=selected, inferred_from_booking=True,
    ).update(inferred_from_booking=False)
    return created


def attendance_by_day(events, *, public=False):
    """A stable user or guest identity per day, across all the supplied events."""
    days = defaultdict(set)
    selections = EventParticipantDate.objects.filter(
        participant__event__in=events, inferred_from_booking=False,
    ).order_by().values_list(
        'event_date__date', 'participant__user_profile_id').distinct()
    for day, person in selections:
        days[day].add(('profile', person))
    players = Player.objects.filter(table__event__in=events)
    if public:
        players = players.filter(table__event__table_booking_enabled=True)
    for day, profile, guest in players.order_by().values_list('table__date', 'user_profile_id', 'guest_profile_id').distinct():
        if profile:
            days[day].add(('profile', profile))
        elif guest:
            days[day].add(('guest', guest))
    return days


def manifestation_attendance(master, calendar):
    """Union of direct registrations and public event attendance, keyed by day."""
    if not calendar:
        return {}
    days = attendance_by_day(master.events.filter(status=Event.PUBLISHED), public=True)
    direct = MasterEventDateParticipant.objects.filter(master_event_date__master_event=master)
    for day, profile in direct.values_list('master_event_date__date', 'user_profile_id'):
        days[day].add(('profile', profile))
    return {day.date: days[day.date] for day in calendar}


def day_attendance(events):
    """How many people are expected on each day of the given events, as their public pages count
    them (attendance_by_day with public=True): the days chosen by the participants and the players
    at the bookable tables. For many event cards in two queries: {(event pk, date): count}."""
    event_ids = {event.pk for event in events}
    people = defaultdict(set)  # (event pk, day) -> identities
    if event_ids:
        selections = EventParticipantDate.objects.filter(participant__event_id__in=event_ids, inferred_from_booking=False)
        for event_id, day, profile in selections.order_by().values_list(
                'participant__event_id', 'event_date__date', 'participant__user_profile_id').distinct():
            people[event_id, day].add(('profile', profile))
        players = Player.objects.filter(table__event_id__in=event_ids, table__event__table_booking_enabled=True)
        for event_id, day, profile, guest in players.order_by().values_list(
                'table__event_id', 'table__date', 'user_profile_id', 'guest_profile_id').distinct():
            if profile or guest:
                people[event_id, day].add(('profile', profile) if profile else ('guest', guest))
    return {key: len(who) for key, who in people.items()}
