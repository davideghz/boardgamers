"""The hours a location's events take there: who creates a table at the location in those hours is
told of the event, where its table would be in the program (tables/_event_overlap.html)."""
import datetime

from django.utils import timezone

from webapp.models import Event, EventDate, LocationPerm


def event_hours(location, user_profile):
    """The days still to come of the location's published events held there that have tables, each
    with its `start` and `end` and, as `access`, whether `user_profile` may create tables in the event.
    A closing time not after the opening is the next day's; a day without hours is taken whole. None
    for the location's managers, who know their events."""
    if location.has_permission(user_profile, LocationPerm.ACTIVITIES):
        return []
    days = list(EventDate.objects.filter(
        date__gte=timezone.localdate() - datetime.timedelta(days=1),  # last night's, past midnight
        event__organizer_location=location, event__venue_location=location,
        event__status=Event.PUBLISHED, event__table_booking_enabled=True,
    ).select_related('event__organizer_location').order_by('date', 'pk'))
    access = {}
    for day in days:
        if day.event_id not in access:
            access[day.event_id] = day.event.table_creation_access(user_profile)
        day.access = access[day.event_id]
        day.start = datetime.datetime.combine(day.date, day.opening_time or datetime.time.min)
        day.end = datetime.datetime.combine(day.date, day.closing_time or datetime.time.min)
        if day.end <= day.start:
            day.end += datetime.timedelta(days=1)
    return days
