"""What waits for the managers and staff of some locations: pending membership requests, games on
loan past their due date, venue layout requests, draft events, and published events whose tables only
the managers create and that have none yet. Filtered by each location's granted scopes.

Used by the home page's to-do module; the management pages (plan G1, G2) reuse it.
"""
from collections import namedtuple
from collections.abc import Mapping

from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce, Lower
from django.urls import reverse
from django.utils import timezone

from webapp.models import (
    ALL_LOCATION_PERMS, Event, EventDate, FestivalLinkRequest, Location, LocationGameLoan, LocationPerm, Membership,
)

TodoItem = namedtuple('TodoItem', 'key count location url')

MEMBERSHIP_REQUESTS = 'membership_requests'
OVERDUE_LOANS = 'overdue_loans'
LAYOUT_REQUESTS = 'layout_requests'
FESTIVAL_INVITATIONS = 'festival_invitations'
DRAFT_EVENTS = 'draft_events'
EVENTS_WITHOUT_TABLES = 'events_without_tables'

TODO_REQUIRED_PERM = {
    MEMBERSHIP_REQUESTS: LocationPerm.MEMBERS,
    OVERDUE_LOANS: LocationPerm.LIBRARY,
    LAYOUT_REQUESTS: LocationPerm.ACTIVITIES,
    FESTIVAL_INVITATIONS: LocationPerm.ACTIVITIES,
    DRAFT_EVENTS: LocationPerm.ACTIVITIES,
    EVENTS_WITHOUT_TABLES: LocationPerm.ACTIVITIES,
}


def _count(queryset, field):
    """Rows of `queryset` pointing at the outer location through `field`, as a subquery."""
    counted = (queryset.filter(**{field: OuterRef('pk')}).order_by().values(field)
               .annotate(n=Count('pk', distinct=True)).values('n')[:1])
    return Coalesce(Subquery(counted, output_field=IntegerField()), 0)


def manager_todo(location_ids_or_scopes):
    """TodoItems for the given locations, one per location and kind, in this order: membership
    requests, overdue loans, layout requests, festival invitations, drafts, events without tables.

    Accepts either `{location_id: scopes}` (filtered per location's `LocationPerm` set) or a
    collection of location ids (all scopes). One query at most, zero when no scope matches.
    """
    if not location_ids_or_scopes:
        return []
    if isinstance(location_ids_or_scopes, Mapping):
        scopes_by_location = {pk: scopes for pk, scopes in location_ids_or_scopes.items() if scopes}
    else:
        scopes_by_location = {pk: ALL_LOCATION_PERMS for pk in location_ids_or_scopes}
    if not scopes_by_location:
        return []
    needed_perms = set().union(*scopes_by_location.values())
    active_keys = [key for key, perm in TODO_REQUIRED_PERM.items() if perm in needed_perms]
    if not active_keys:
        return []

    today = timezone.localdate()
    all_counts = {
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
    counts = {key: all_counts[key] for key in active_keys}
    # The one event without tables, when there is one: the item leads to it
    first_without_tables = (events_without_tables(today).filter(organizer_location_id=OuterRef('pk'))
                            .order_by('pk').values('slug')[:1])
    locations = (Location.objects.filter(pk__in=scopes_by_location).annotate(**counts)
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

    items = [
        TodoItem(key, getattr(location, key), location, url(location, key))
        for location in locations
        for key in counts
        if TODO_REQUIRED_PERM[key] in scopes_by_location[location.pk] and getattr(location, key)
    ]
    return sorted(items, key=lambda item: active_keys.index(item.key))  # stable: by kind, then name


def events_without_tables(today):
    """The published events with a day from `today` that have tables (`table_booking_enabled`), which
    only the managers and the table staff create, and none yet. Where the members or anyone create
    them, no tables yet is nothing to remind the managers of."""
    upcoming = Exists(EventDate.objects.filter(event_id=OuterRef('pk'), date__gte=today))
    managers_create = Q(table_creation_permission=Location.PERM_MANAGERS_ONLY) | Q(  # Event.table_creation_rule
        table_creation_permission=Event.TABLES_AS_LOCATION,
        organizer_location__table_creation_permission=Location.PERM_MANAGERS_ONLY)
    return Event.objects.filter(
        upcoming, managers_create, status=Event.PUBLISHED, table_booking_enabled=True, tables__isnull=True)
