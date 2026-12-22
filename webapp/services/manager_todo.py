"""What waits for the managers of some locations: pending membership requests, games on loan
past their due date, venue layout requests, draft events, and published events open to table
booking that have no table yet, unless they are free play.

Used by the home page's to-do module; the management pages (plan G1, G2) reuse it.
"""
from collections import namedtuple

from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce, Lower
from django.urls import reverse
from django.utils import timezone

from webapp.models import Event, EventDate, Location, LocationGameLoan, FestivalLinkRequest, Membership

TodoItem = namedtuple('TodoItem', 'key count location url')

MEMBERSHIP_REQUESTS = 'membership_requests'
OVERDUE_LOANS = 'overdue_loans'
LAYOUT_REQUESTS = 'layout_requests'
FESTIVAL_INVITATIONS = 'festival_invitations'
DRAFT_EVENTS = 'draft_events'
EVENTS_WITHOUT_TABLES = 'events_without_tables'


def _count(queryset, field):
    """Rows of `queryset` pointing at the outer location through `field`, as a subquery."""
    counted = (queryset.filter(**{field: OuterRef('pk')}).order_by().values(field)
               .annotate(n=Count('pk', distinct=True)).values('n')[:1])
    return Coalesce(Subquery(counted, output_field=IntegerField()), 0)


def manager_todo(location_ids):
    """TodoItems for the locations in `location_ids`, one per location and kind, in this
    order: membership requests, overdue loans, layout requests, festival invitations, drafts, events without
    tables. One query."""
    if not location_ids:
        return []
    today = timezone.localdate()
    counts = {
        MEMBERSHIP_REQUESTS: _count(Membership.objects.filter(status=Membership.PENDING), 'member__location_id'),
        OVERDUE_LOANS: _count(LocationGameLoan.objects.filter(returned_at__isnull=True, due_date__lt=today), 'location_id'),
        LAYOUT_REQUESTS: _count(Event.objects.filter(venue_layout_approved=False), 'venue_layout_requested_from_id'),
        FESTIVAL_INVITATIONS: _count(
            FestivalLinkRequest.objects.awaiting_answer(today).filter(initiated_by=FestivalLinkRequest.FESTIVAL),
            'event__organizer_location_id',
        ),
        DRAFT_EVENTS: _count(Event.objects.filter(status=Event.DRAFT), 'organizer_location_id'),
        EVENTS_WITHOUT_TABLES: _count(events_without_tables(today), 'organizer_location_id'),
    }
    # The one event without tables, when there is one: the item leads to it
    first_without_tables = (events_without_tables(today).filter(organizer_location_id=OuterRef('pk'))
                            .order_by('pk').values('slug')[:1])
    locations = (Location.objects.filter(pk__in=location_ids).annotate(**counts)
                 .annotate(event_without_tables=Subquery(first_without_tables)).order_by(Lower('name'), 'pk'))
    url_names = {
        MEMBERSHIP_REQUESTS: 'location-manage-members', OVERDUE_LOANS: 'location-manage-games',
        LAYOUT_REQUESTS: 'location-venue-layout-requests',
        FESTIVAL_INVITATIONS: 'location-festival-invitations',
        DRAFT_EVENTS: 'location-manage-events', EVENTS_WITHOUT_TABLES: 'location-manage-events',
    }
    # The drafts tab of the organized events (plan G3), the overdue loans, the events without tables
    queries = {DRAFT_EVENTS: {'show': 'drafts'}, OVERDUE_LOANS: {'status': 'on_loan'},
               EVENTS_WITHOUT_TABLES: {'tables': 'none'}}

    def url(location, key):
        if key == EVENTS_WITHOUT_TABLES and getattr(location, key) == 1:
            return reverse('event_detail', args=[location.event_without_tables]) + '#event-tables'
        return reverse(url_names[key], args=[location.slug], query=queries.get(key))

    items = [TodoItem(key, getattr(location, key), location, url(location, key))
             for location in locations for key in counts if getattr(location, key)]
    return sorted(items, key=lambda item: list(counts).index(item.key))  # stable: by kind, then name


def events_without_tables(today):
    """The published events with a day from `today` whose tables are open to the public but still
    none: not those without tables by choice, tables closed to the public or free play
    (`Event.is_free_play`)."""
    upcoming = Exists(EventDate.objects.filter(event_id=OuterRef('pk'), date__gte=today))
    participants_create = Q(table_creation_permission__in=Event.PARTICIPANTS_CREATE) | Q(
        table_creation_permission=Event.TABLE_CREATION_LOCATION,
        organizer_location__table_creation_permission__in=Event.PARTICIPANTS_CREATE)
    return Event.objects.filter(
        upcoming, status=Event.PUBLISHED, table_booking_enabled=True, tables__isnull=True,
    ).exclude(participants_create, free_play=True)
