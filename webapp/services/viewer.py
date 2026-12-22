"""Who is looking at the page: the user's roles and relation to each location, computed
once per request and only when a page asks.

Views get it with `get_viewer(request)`; templates read `viewer` (see
context_processors.viewer) and `{% location_relation location as rel %}`. Every fact is a
cached set, so asking about many locations costs one query per fact, not per location.
"""
from collections import namedtuple

from django.db.models import Exists, FilteredRelation, OuterRef, Q
from django.utils import timezone
from django.utils.functional import cached_property

from webapp.models import (
    ALL_LOCATION_PERMS, Event, EventParticipant, FavoriteUser, FestivalDateParticipant, Location, LocationFollower,
    LocationPerm, Membership, Player, Table,
)

Participations = namedtuple('Participations', 'table_ids event_ids')

# Relations of a viewer to a location, strongest first.
MANAGER, STAFF, MEMBER, PENDING, FOLLOWER, VISITOR, ANONYMOUS = (
    'manager', 'staff', 'member', 'pending', 'follower', 'visitor', 'anonymous')


class Viewer:
    def __init__(self, user, *, as_visitor=False):
        self.user = user
        self.profile = user.user_profile if user.is_authenticated else None
        self._as_visitor = as_visitor

    @property
    def is_authenticated(self):
        return self.profile is not None

    # ── Locations ────────────────────────────────────────────────────────────

    @cached_property
    def _ties(self):
        """Every location the user has a tie with, and which ties and management scopes, in one query."""
        empty = {
            'created': frozenset(), 'full_managed': frozenset(), 'staff': frozenset(),
            'managed': frozenset(), 'activities_managed': frozenset(), 'managed_scopes': {},
            'member': frozenset(), 'pending': frozenset(), 'followed': frozenset(), 'event_creation': frozenset(),
        }
        if not self.profile:
            return empty
        profile = self.profile
        role = FilteredRelation('manager_roles', condition=Q(manager_roles__user_profile=profile))
        member = Exists(Membership.active_for(profile).filter(member__location_id=OuterRef('pk')))
        pending = Exists(Membership.objects.filter(
            member__location_id=OuterRef('pk'), member__user_profile=profile, status=Membership.PENDING))
        followed = Exists(LocationFollower.objects.filter(location_id=OuterRef('pk'), user_profile=profile))
        rows = (
            Location.objects
            .annotate(my_role=role, is_member=member, is_pending=pending, is_followed=followed)
            .filter(
                Q(creator=profile) | Q(my_role__isnull=False) | Q(is_member=True)
                | Q(is_pending=True) | Q(is_followed=True)
            )
            .values_list(
                'pk', 'creator_id',
                'my_role__is_full_manager', 'my_role__can_manage_members',
                'my_role__can_manage_library', 'my_role__can_manage_activities', 'my_role__can_manage_info',
                'is_member', 'is_pending', 'is_followed', 'event_creation_permission',
            )
        )
        ties = {key: set() for key in empty if key != 'managed_scopes'}
        managed_scopes = {}
        for (
            pk, creator_id,
            is_full, can_members, can_library, can_activities, can_info,
            is_member, is_pending, is_followed, event_permission,
        ) in rows:
            is_creator = creator_id == profile.pk
            if is_creator:
                ties['created'].add(pk)
            if is_creator or is_full:
                scopes = ALL_LOCATION_PERMS
            else:
                scopes = frozenset(
                    perm for perm, flag in (
                        (LocationPerm.MEMBERS, can_members),
                        (LocationPerm.LIBRARY, can_library),
                        (LocationPerm.ACTIVITIES, can_activities),
                        (LocationPerm.INFO, can_info),
                    )
                    if flag
                )
            if scopes:
                managed_scopes[pk] = scopes
                ties['managed'].add(pk)
                if LocationPerm.ADMIN in scopes:
                    ties['full_managed'].add(pk)
                else:
                    ties['staff'].add(pk)
            runs_activities = LocationPerm.ACTIVITIES in scopes
            if runs_activities:
                ties['activities_managed'].add(pk)
            # As Location.event_creation_locations: activities managers/staff, or members where members may
            event_creation = runs_activities or (is_member and event_permission == Location.PERM_MEMBERS_ONLY)
            for key, flag in (('member', is_member), ('pending', is_pending),
                              ('followed', is_followed), ('event_creation', event_creation)):
                if flag:
                    ties[key].add(pk)
        result = {key: frozenset(ids) for key, ids in ties.items()}
        result['managed_scopes'] = managed_scopes
        return result

    @property
    def created_location_ids(self):
        return self._ties['created']

    @property
    def full_managed_location_ids(self):
        """Created or full manager."""
        return self._ties['full_managed']

    @property
    def staff_location_ids(self):
        """Locations where the user is staff with partial areas."""
        return self._ties['staff']

    @property
    def managed_location_ids(self):
        """Created, full manager, or staff with at least one management area."""
        return self._ties['managed']

    @property
    def activities_managed_location_ids(self):
        """Locations where the user has the activities and spaces scope."""
        return self._ties['activities_managed']

    @property
    def managed_scopes(self):
        """Map of location id to frozenset of LocationPerm values held by the viewer."""
        return self._ties['managed_scopes']

    def location_scopes(self, location):
        return self._ties['managed_scopes'].get(location.pk, frozenset())

    def has_location_permission(self, location, perm):
        if perm not in ALL_LOCATION_PERMS:
            raise ValueError(f'Unknown location permission: {perm!r}')
        return perm in self.location_scopes(location)

    @property
    def member_location_ids(self):
        """Where a membership covers today."""
        return self._ties['member']

    @property
    def has_no_location(self):
        """Signed in, with no location of their own: they neither run one nor are a member of one.
        The home invites them, and only them, to add their location."""
        return self.is_authenticated and not self.managed_location_ids and not self.member_location_ids

    @property
    def pending_location_ids(self):
        """Where a membership request waits for approval."""
        return self._ties['pending']

    @property
    def followed_location_ids(self):
        return self._ties['followed']

    @property
    def can_create_events(self):
        """Location.event_creation_locations(user) is not empty, without a query of its own."""
        return bool(self.profile) and (self.user.is_superuser or bool(self._ties['event_creation']))

    @property
    def own_location_ids(self):
        """The locations the user has a tie with: run, joined as a member, or followed."""
        return self.managed_location_ids | self.member_location_ids | self.followed_location_ids

    @cached_property
    def my_locations(self):
        """"Your locations" of the home and of the locations index: (location, role) for every
        location the user has a tie with or waits to join, by role (created, managed, member,
        pending membership, followed), then by name."""
        ids = self.own_location_ids | self.pending_location_ids
        if not ids:
            return []

        def role(location):
            if location.creator_id == self.profile.pk:
                return 'creator'
            if location.pk in self.full_managed_location_ids:
                return MANAGER
            if location.pk in self.staff_location_ids:
                return STAFF
            if location.pk in self.member_location_ids:
                return MEMBER
            return PENDING if location.pk in self.pending_location_ids else FOLLOWER

        roles = ['creator', MANAGER, STAFF, MEMBER, PENDING, FOLLOWER]
        # sorted() keeps the query's order by name within each role
        return sorted(((location, role(location)) for location in Location.objects.filter(pk__in=ids).order_by('name')),
                      key=lambda item: roles.index(item[1]))

    @property
    def sees_as_visitor(self):
        """?as=visitor, honored only for managers and staff: they preview their location as a visitor."""
        return self._as_visitor and bool(self.managed_location_ids)

    def relation(self, location):
        if not self.profile:
            return ANONYMOUS
        pk = location.pk
        if self.sees_as_visitor:
            return VISITOR
        if pk in self.full_managed_location_ids:
            return MANAGER
        if pk in self.staff_location_ids:
            return STAFF
        if pk in self.member_location_ids:
            return MEMBER
        if pk in self.pending_location_ids:
            return PENDING
        if pk in self.followed_location_ids:
            return FOLLOWER
        return VISITOR

    # Same rules as Location.*_access, from the cached sets (real permissions: ?as=visitor
    # only changes what the page shows).
    def _access(self, location, permission):
        pk = location.pk
        if pk in self.member_location_ids:
            membership = Membership.ACTIVE
        elif pk in self.pending_location_ids:
            membership = Membership.PENDING
        else:
            membership = None
        is_activities_manager = pk in self.activities_managed_location_ids
        return Location.decide_access(
            permission, signed_in=self.is_authenticated, is_manager=is_activities_manager,
            membership=None if is_activities_manager else membership,
            is_superuser=self.user.is_superuser,
        )

    def table_creation_access(self, location):
        return self._access(location, location.table_creation_permission)

    def table_join_access(self, location):
        return self._access(location, location.table_join_permission)

    def event_creation_access(self, location):
        return self._access(location, location.event_creation_permission)

    def event_join_access(self, location):
        return self._access(location, location.event_join_permission)

    # ── Activity ─────────────────────────────────────────────────────────────

    @cached_property
    def upcoming_table_ids(self):
        """The upcoming tables the user plays at."""
        if not self.profile:
            return frozenset()
        tables = Table.objects.visible_to(self.user).filter(players=self.profile, date__gte=timezone.localdate())
        return frozenset(tables.values_list('pk', flat=True))

    @cached_property
    def attended_festival_ids(self):
        """The festivals the user chose days of («Stai partecipando» on their cards)."""
        if not self.profile:
            return frozenset()
        days = FestivalDateParticipant.objects.filter(user_profile=self.profile, chosen=True)
        return frozenset(days.values_list('festival_date__festival_id', flat=True))

    @cached_property
    def upcoming_participations(self):
        """The upcoming tables the user plays at and the published events they joined."""
        if not self.profile:
            return Participations(frozenset(), frozenset())
        events = Event.objects.filter(
            participants__user_profile=self.profile, status=Event.PUBLISHED, dates__date__gte=timezone.localdate())
        return Participations(self.upcoming_table_ids, frozenset(events.values_list('pk', flat=True)))

    @cached_property
    def favorite_profile_ids(self):
        """The gamers the user marked as favorites (the star beside their names, templatetags/favorites)."""
        if not self.profile:
            return frozenset()
        return frozenset(FavoriteUser.objects.filter(owner=self.profile).values_list('favorite_id', flat=True))

    @cached_property
    def manages_events(self):
        return bool(self.profile) and Event.objects.managed_by(self.profile).exists()

    @cached_property
    def manages_festivals(self):
        return bool(self.profile) and self.profile.managed_festivals.exists()

    @cached_property
    def has_activity(self):
        """Ever joined a table, an event or a festival day."""
        return bool(self.profile) and (
            Player.objects.filter(user_profile=self.profile).exists()
            or EventParticipant.objects.filter(user_profile=self.profile).exists()
            or FestivalDateParticipant.objects.filter(user_profile=self.profile).exists())


def get_viewer(request):
    """The request's Viewer, created on first use and shared by the view and its templates."""
    viewer = getattr(request, '_viewer', None)
    if viewer is None:
        viewer = request._viewer = Viewer(request.user, as_visitor=request.GET.get('as') == 'visitor')
    return viewer
