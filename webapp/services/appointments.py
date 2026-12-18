from datetime import date, time

from django.core.paginator import Paginator
from django.db.models import Count, Exists, F, Max, OuterRef, Q, Subquery, Value, prefetch_related_objects
from django.utils import timezone

from webapp.models import Event, Festival, FestivalDate, Location, Table


SCHEDULE_FIELDS = {
    'table': ('date', 'time'),
    'event': ('matching_date', 'matching_time'),
    'festival': ('matching_date', 'matching_time'),
}


def appointment_filter_locations(scope):
    locations = Location.objects.all()
    published_events = Event.objects.filter(status=Event.PUBLISHED)
    if scope == 'organizer':
        return locations.filter(Exists(published_events.filter(organizer_location_id=OuterRef('pk'))))
    if scope == 'venue':
        return locations.filter(
            Exists(published_events.filter(venue_location_id=OuterRef('pk')))
            | Exists(Festival.objects.filter(status=Event.PUBLISHED, venue_location_id=OuterRef('pk')))
            | Exists(Table.objects.filter(event__isnull=True, location_id=OuterRef('pk'))),
        )
    return locations


def with_matching_day(items, days, *, newest_first, undated=None):
    dates = days.order_by('-date' if newest_first else 'date')
    matching = Exists(dates)
    if undated is not None:
        matching |= Exists(undated)
    return items.filter(matching).annotate(
        matching_date=Subquery(dates.values('date')[:1]),
        matching_time=Subquery(dates.values('opening_time')[:1]),
    )


def paginate_appointments(querysets, page_number, *, newest_first, per_page=15):
    """Page over dates and IDs, then load full cards for that page."""
    rows = []
    for kind, queryset in querysets.items():
        date_field, time_field = SCHEDULE_FIELDS[kind]
        rows.append(queryset.order_by().annotate(
            result_date=F(date_field), result_time=F(time_field), result_kind=Value(kind),
        ).values('pk', 'result_date', 'result_time', 'result_kind'))

    results = rows[0].union(*rows[1:], all=True) if len(rows) > 1 else rows[0]
    date = F('result_date')
    time = F('result_time')
    ordering = (date.desc(nulls_last=True), time.desc(nulls_last=True)) if newest_first else (
        date.asc(nulls_last=True), time.asc(nulls_last=True),
    )
    paginator = Paginator(results.order_by(*ordering, 'result_kind', 'pk'), per_page)
    page = paginator.get_page(page_number)
    ids = {kind: [] for kind in querysets}
    for row in page.object_list:
        ids[row['result_kind']].append(row['pk'])
    objects = {kind: queryset.order_by().in_bulk(ids[kind]) for kind, queryset in querysets.items()}

    items = []
    for row in page.object_list:
        kind = row['result_kind']
        item = objects[kind].get(row['pk'])
        if item is not None:
            item.matching_date = row['result_date']
            item.matching_time = row['result_time']
            items.append((kind, item))
    with_row_counts(items)
    return page, items


def with_row_counts(items):
    """What a row counts, as the cards do, for many rows at once: the players of the tables
    (their `player_set`) and the people expected on an event's day (`row_attendance`, from
    event_attendance.day_attendance). `items` are (kind, item) with `matching_date` on the events."""
    from webapp.services.event_attendance import day_attendance

    tables = [item for kind, item in items if kind == 'table']
    events = [item for kind, item in items if kind == 'event' and item.status == Event.PUBLISHED]
    prefetch_related_objects(tables, 'player_set')
    prefetch_related_objects([item for kind, item in items if kind == 'festival'], 'dates')
    counts = day_attendance(events) if events else {}
    for event in events:
        event.row_attendance = counts.get((event.pk, getattr(event, 'matching_date', None)), 0)
    return items


# ── «Attività»: tables and events together, by day (the home and a location's page) ──

#: The cards of an «Attività»: two rows of three on a desktop, a short strip on a phone; «Vedi tutte»
#: leads to the rest
ACTIVITY_CARDS = 6
#: The home's festivals, twice as wide: two rows of two on a desktop
FESTIVAL_CARDS = 4


def festival_cards(today):
    """The published festivals with a day from `today`, by that day, as their cards want them: the
    days prefetched and their public initiatives counted (`initiative_count`)."""
    return with_matching_day(
        Festival.objects.filter(status=Event.PUBLISHED).select_related('venue_location').prefetch_related('dates'),
        FestivalDate.objects.filter(festival_id=OuterRef('pk'), date__gte=today), newest_first=False,
    ).annotate(
        initiative_count=Count('events', filter=Q(events__status=Event.PUBLISHED), distinct=True),
    ).order_by('matching_date', 'name', 'pk')


def events_at(location_ids):
    """The events of these locations: those they organize, host or sponsor."""
    return Event.objects.filter(
        Q(organizer_location__in=location_ids) | Q(venue_location__in=location_ids)
        | Q(sponsor_locations__in=location_ids))


def by_day(tables, events, today, *, past=False):
    """Tables and events in one list of (kind, item), by day and time: an upcoming event by its
    next day from today, a past one by its last day, with that day's opening time. Past ones come
    from the most recent."""
    def event_day(event):
        dates = event.sorted_dates
        day = dates[-1] if past and dates else next((d for d in dates if d.date >= today), None)
        return (day.date, day.opening_time or time.min) if day else (date.max, time.max)

    items = [((table.date, table.time or time.min), 'table', table) for table in tables]
    items += [(event_day(event), 'event', event) for event in events]
    items.sort(key=lambda item: item[0], reverse=past)
    return [(kind, item) for _key, kind, item in items]


def past_events(location_ids=None, limit=6):
    """Published events whose days are all past, the most recent first; those of `location_ids`
    (organizing, hosting or sponsoring) when given."""
    events = Event.objects.filter(status=Event.PUBLISHED)
    if location_ids is not None:
        events = events.filter(pk__in=events_at(location_ids).values('pk'))
    return list(
        events.annotate(last_date=Max('dates__date'))
        .filter(last_date__lt=timezone.localdate())
        .select_related('organizer_location', 'venue_location', 'festival')  # read by every event card
        .prefetch_related('dates')
        .order_by('-last_date', 'name')[:limit])
