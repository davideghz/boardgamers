import datetime
from unittest.mock import patch

from django.core import mail
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from webapp.factories import GameFactory, LocationFactory, UserProfileFactory
from webapp.models import (
    ALL_LOCATION_PERMS, Event, EventDate, Festival, FestivalDate, FestivalLinkRequest, Location, LocationGame,
    LocationGameLoan, LocationManager, LocationPerm, Member, Membership, MembershipDocument, Notification,
    NotificationType, PhysicalTable, PlayArea, SignedMembershipDocument, Table,
)
from webapp.services import cancellation, festivals as festivals_service, member_documents, memberships as memberships_service
from webapp.services.manager_todo import (
    DRAFT_EVENTS, EVENTS_WITHOUT_TABLES, FESTIVAL_INVITATIONS, LAYOUT_REQUESTS, MEMBERSHIP_REQUESTS, OVERDUE_LOANS,
    manager_todo,
)
from webapp.services.viewer import MANAGER, STAFF, VISITOR, Viewer
from webapp.tests.test_location_table_access import ANYONE, MANAGERS, MEMBERS, add_membership


class ViewerScopedTiesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = UserProfileFactory(nickname='owner')
        cls.full_mgr = UserProfileFactory(nickname='full_mgr')
        cls.activities_staff = UserProfileFactory(nickname='act_staff')
        cls.library_staff = UserProfileFactory(nickname='lib_staff')
        cls.library_member_staff = UserProfileFactory(nickname='lib_member_staff')
        cls.library_pending_staff = UserProfileFactory(nickname='lib_pending_staff')
        cls.multi_user = UserProfileFactory(nickname='multi_user')

        cls.location = LocationFactory(
            name='Club Uno', creator=cls.owner, enable_membership=True,
            table_creation_permission=Location.PERM_MEMBERS_ONLY,
            table_join_permission=Location.PERM_MEMBERS_ONLY,
            event_creation_permission=Location.PERM_MANAGERS_ONLY,
            event_join_permission=Location.PERM_MEMBERS_ONLY,
        )
        LocationManager.objects.create(location=cls.location, user_profile=cls.full_mgr, is_full_manager=True)
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.activities_staff,
            is_full_manager=False, can_manage_activities=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.library_staff,
            is_full_manager=False, can_manage_library=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.library_member_staff,
            is_full_manager=False, can_manage_library=True,
        )
        add_membership(cls.location, cls.library_member_staff, Membership.ACTIVE)
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.library_pending_staff,
            is_full_manager=False, can_manage_library=True,
        )
        add_membership(cls.location, cls.library_pending_staff, Membership.PENDING)

        # Multi-location ties for single-query and role-ordering tests
        cls.loc_created = LocationFactory(name='Alpha', creator=cls.multi_user)
        cls.loc_full = LocationFactory(name='Beta', creator=cls.owner)
        LocationManager.objects.create(location=cls.loc_full, user_profile=cls.multi_user, is_full_manager=True)
        cls.loc_staff = LocationFactory(name='Gamma', creator=cls.owner)
        LocationManager.objects.create(
            location=cls.loc_staff, user_profile=cls.multi_user,
            is_full_manager=False, can_manage_library=True, can_manage_info=True,
        )
        cls.loc_member = LocationFactory(name='Delta', creator=cls.owner)
        add_membership(cls.loc_member, cls.multi_user, Membership.ACTIVE)

    def test_ties_load_all_scopes_in_one_query(self):
        viewer = Viewer(self.multi_user.user)
        locations = [self.loc_created, self.loc_full, self.loc_staff, self.loc_member, self.location]
        with CaptureQueriesContext(connection) as ctx:
            for loc in locations:
                viewer.relation(loc)
                viewer.location_scopes(loc)
                viewer.table_creation_access(loc)
                viewer.event_creation_access(loc)
        self.assertEqual(len(ctx), 1)
        self.assertEqual(viewer.created_location_ids, frozenset({self.loc_created.pk}))
        self.assertEqual(viewer.full_managed_location_ids, frozenset({self.loc_created.pk, self.loc_full.pk}))
        self.assertEqual(viewer.staff_location_ids, frozenset({self.loc_staff.pk}))
        self.assertEqual(
            viewer.managed_location_ids,
            frozenset({self.loc_created.pk, self.loc_full.pk, self.loc_staff.pk}),
        )
        self.assertEqual(viewer.location_scopes(self.loc_created), ALL_LOCATION_PERMS)
        self.assertEqual(viewer.location_scopes(self.loc_full), ALL_LOCATION_PERMS)
        self.assertEqual(
            viewer.location_scopes(self.loc_staff),
            frozenset({LocationPerm.LIBRARY, LocationPerm.INFO}),
        )
        self.assertTrue(viewer.has_location_permission(self.loc_staff, LocationPerm.LIBRARY))
        self.assertFalse(viewer.has_location_permission(self.loc_staff, LocationPerm.MEMBERS))
        with self.assertRaises(ValueError):
            viewer.has_location_permission(self.loc_staff, 'invalid')

    def test_my_locations_and_relation_for_staff(self):
        viewer = Viewer(self.multi_user.user)
        self.assertEqual(
            [(loc.pk, role) for loc, role in viewer.my_locations],
            [
                (self.loc_created.pk, 'creator'),
                (self.loc_full.pk, MANAGER),
                (self.loc_staff.pk, STAFF),
                (self.loc_member.pk, 'member'),
            ],
        )
        self.assertEqual(viewer.relation(self.loc_staff), STAFF)
        self.assertEqual(Viewer(self.library_staff.user).relation(self.location), STAFF)
        # ?as=visitor is honored for staff too
        as_visitor = Viewer(self.library_staff.user, as_visitor=True)
        self.assertTrue(as_visitor.sees_as_visitor)
        self.assertEqual(as_visitor.relation(self.location), VISITOR)

    def test_location_page_opens_for_staff_with_and_without_a_membership(self):
        for profile in (self.activities_staff, self.library_staff, self.library_member_staff,
                        self.library_pending_staff):
            with self.subTest(profile=profile.nickname):
                self.client.force_login(profile.user)
                response = self.client.get(reverse('location-detail', args=[self.location.slug]))
                self.assertEqual(response.status_code, 200)

    def test_activities_staff_bypasses_restrictions_while_library_staff_follows_membership(self):
        # Activities staff bypasses both members_only and managers_only
        act_viewer = Viewer(self.activities_staff.user)
        self.assertTrue(act_viewer.can_create_events)
        self.assertIn(self.location, Location.table_creation_locations(self.activities_staff.user))
        self.assertIn(self.location, Location.event_creation_locations(self.activities_staff.user))
        for action in ('table_creation', 'table_join', 'event_creation', 'event_join'):
            v_access = getattr(act_viewer, f'{action}_access')(self.location)
            m_access = getattr(self.location, f'{action}_access')(self.activities_staff)
            self.assertEqual(v_access, m_access)
            self.assertTrue(v_access.allowed)
            self.assertTrue(v_access.is_manager)

        # Library staff (not a member) is blocked by members_only & managers_only
        lib_viewer = Viewer(self.library_staff.user)
        self.assertFalse(lib_viewer.can_create_events)
        self.assertNotIn(self.location, Location.table_creation_locations(self.library_staff.user))
        self.assertNotIn(self.location, Location.event_creation_locations(self.library_staff.user))
        self.assertEqual(lib_viewer.table_creation_access(self.location), self.location.table_creation_access(self.library_staff))
        self.assertFalse(lib_viewer.table_creation_access(self.location).allowed)
        self.assertTrue(lib_viewer.table_creation_access(self.location).needs_membership)
        self.assertTrue(lib_viewer.event_creation_access(self.location).managers_only)

        # Library staff WITH active membership can access members_only, still blocked on managers_only
        lib_member_viewer = Viewer(self.library_member_staff.user)
        self.assertEqual(
            lib_member_viewer.table_creation_access(self.location),
            self.location.table_creation_access(self.library_member_staff),
        )
        self.assertTrue(lib_member_viewer.table_creation_access(self.location).allowed)
        self.assertTrue(lib_member_viewer.table_creation_access(self.location).is_active_member)
        self.assertFalse(lib_member_viewer.table_creation_access(self.location).is_manager)
        self.assertFalse(lib_member_viewer.event_creation_access(self.location).allowed)
        self.assertTrue(lib_member_viewer.event_creation_access(self.location).managers_only)

        # Library staff WITH pending membership gets membership_pending on members_only
        lib_pending_viewer = Viewer(self.library_pending_staff.user)
        self.assertEqual(
            lib_pending_viewer.table_join_access(self.location),
            self.location.table_join_access(self.library_pending_staff),
        )
        self.assertTrue(lib_pending_viewer.table_join_access(self.location).membership_pending)
        self.assertFalse(lib_pending_viewer.table_join_access(self.location).allowed)

    def test_viewer_matches_location_across_all_permissions_for_staff(self):
        fields = {
            'table_creation': [ANYONE, MEMBERS, MANAGERS],
            'table_join': [ANYONE, MEMBERS],
            'event_creation': [MANAGERS, MEMBERS],
            'event_join': [ANYONE, MEMBERS],
        }
        profiles = (self.activities_staff, self.library_staff, self.library_member_staff, self.library_pending_staff)
        for action, permissions in fields.items():
            for permission in permissions:
                setattr(self.location, f'{action}_permission', permission)
                for profile in profiles:
                    with self.subTest(action=action, permission=permission, profile=profile.nickname):
                        viewer = Viewer(profile.user)
                        self.assertEqual(
                            getattr(viewer, f'{action}_access')(self.location),
                            getattr(self.location, f'{action}_access')(profile),
                        )


class ScopedManagerTodoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        today = timezone.localdate()
        cls.owner = UserProfileFactory()
        cls.organizer = UserProfileFactory()
        cls.member_profile = UserProfileFactory()
        cls.applicant = UserProfileFactory()
        cls.location = LocationFactory(creator=cls.owner, enable_membership=True, enable_game_loans=True)
        cls.other_location = LocationFactory(creator=cls.organizer, enable_membership=True)

        # 1. Pending membership request
        add_membership(cls.location, cls.applicant, Membership.PENDING)
        add_membership(cls.other_location, cls.applicant, Membership.PENDING)

        # 2. Overdue loan
        active_membership = add_membership(cls.location, cls.member_profile, Membership.ACTIVE)
        loc_game = LocationGame.objects.create(location=cls.location, game=GameFactory())
        LocationGameLoan.objects.create(
            location=cls.location, location_game=loc_game, member=active_membership.member,
            loaned_by=cls.owner, loaned_at=timezone.now() - datetime.timedelta(days=10),
            due_date=today - datetime.timedelta(days=2),
        )

        # 3. Venue layout request from another location's event
        Event.objects.create(
            name='External layout event', organizer_location=cls.other_location, venue_location=cls.location,
            venue_layout_requested_from=cls.location, venue_layout_approved=False, creator=cls.organizer,
        )

        # 4. Festival invitation
        festival = Festival.objects.create(
            name='Fiera Todo', status=Event.PUBLISHED, creator=cls.organizer,
            venue_name='Fiera', address='Via Fiera 1', city='Milano',
        )
        festival.managers.add(cls.organizer)
        FestivalDate.objects.create(festival=festival, date=today + datetime.timedelta(days=20))
        invited_event = Event.objects.create(
            name='Invited Event', organizer_location=cls.location, venue_location=cls.location,
            status=Event.PUBLISHED, table_booking_enabled=False, creator=cls.owner,
        )
        EventDate.objects.create(event=invited_event, date=today + datetime.timedelta(days=20))
        FestivalLinkRequest.objects.create(
            festival=festival, event=invited_event,
            initiated_by=FestivalLinkRequest.FESTIVAL, created_by=cls.organizer,
        )

        # 5. Draft event
        Event.objects.create(
            name='Draft Event', organizer_location=cls.location, venue_location=cls.location,
            status=Event.DRAFT, creator=cls.owner,
        )

        # 6. Published upcoming event whose tables only the managers create, with none yet
        empty_event = Event.objects.create(
            name='Empty Table Event', organizer_location=cls.location, venue_location=cls.location,
            status=Event.PUBLISHED, table_booking_enabled=True, creator=cls.owner,
            table_creation_permission=Location.PERM_MANAGERS_ONLY,
        )
        EventDate.objects.create(event=empty_event, date=today + datetime.timedelta(days=10))

    def test_todo_filtered_per_scope(self):
        all_keys = {item.key for item in manager_todo({self.location.pk})}
        self.assertEqual(
            all_keys,
            {MEMBERSHIP_REQUESTS, OVERDUE_LOANS, LAYOUT_REQUESTS, FESTIVAL_INVITATIONS, DRAFT_EVENTS, EVENTS_WITHOUT_TABLES},
        )

        self.assertEqual(
            {item.key for item in manager_todo({self.location.pk: frozenset({LocationPerm.MEMBERS})})},
            {MEMBERSHIP_REQUESTS},
        )
        self.assertEqual(
            {item.key for item in manager_todo({self.location.pk: frozenset({LocationPerm.LIBRARY})})},
            {OVERDUE_LOANS},
        )
        self.assertEqual(
            {item.key for item in manager_todo({self.location.pk: frozenset({LocationPerm.ACTIVITIES})})},
            {LAYOUT_REQUESTS, FESTIVAL_INVITATIONS, DRAFT_EVENTS, EVENTS_WITHOUT_TABLES},
        )
        # INFO has no todo kinds -> zero queries
        with CaptureQueriesContext(connection) as ctx:
            self.assertEqual(manager_todo({self.location.pk: frozenset({LocationPerm.INFO})}), [])
        self.assertEqual(len(ctx), 0)

    def test_todo_filters_independently_across_multiple_locations(self):
        items = manager_todo({
            self.location.pk: frozenset({LocationPerm.LIBRARY}),
            self.other_location.pk: frozenset({LocationPerm.MEMBERS}),
        })
        self.assertEqual(
            {(item.location.pk, item.key) for item in items},
            {(self.location.pk, OVERDUE_LOANS), (self.other_location.pk, MEMBERSHIP_REQUESTS)},
        )

    def test_home_page_shows_only_staff_scoped_todos(self):
        library_staff = UserProfileFactory()
        LocationManager.objects.create(
            location=self.location, user_profile=library_staff,
            is_full_manager=False, can_manage_library=True,
        )
        self.client.force_login(library_staff.user)
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item.key for item in response.context['todo_items']], [OVERDUE_LOANS])


class ScopedLocationNotificationsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = UserProfileFactory(nickname='owner')
        cls.full_mgr = UserProfileFactory(nickname='full_mgr')
        cls.members_staff = UserProfileFactory(nickname='members_staff')
        cls.library_staff = UserProfileFactory(nickname='library_staff')
        cls.activities_staff = UserProfileFactory(nickname='activities_staff')
        cls.info_staff = UserProfileFactory(nickname='info_staff')

        cls.location = LocationFactory(creator=cls.owner, enable_membership=True)
        LocationManager.objects.create(location=cls.location, user_profile=cls.full_mgr, is_full_manager=True)
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.members_staff, is_full_manager=False, can_manage_members=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.library_staff, is_full_manager=False, can_manage_library=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.activities_staff, is_full_manager=False, can_manage_activities=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.info_staff, is_full_manager=False, can_manage_info=True,
        )

    def test_membership_request_notifies_only_members_scope(self):
        applicant = UserProfileFactory()
        membership = add_membership(self.location, applicant, Membership.PENDING)
        with patch('webapp.emails.send_notification_membership_request') as send_mail:
            memberships_service.notify_membership_request(membership)

        expected = {self.owner.pk, self.full_mgr.pk, self.members_staff.pk}
        notified = set(
            Notification.objects.filter(
                notification_type=NotificationType.MEMBERSHIP_REQUEST, location=self.location,
            ).values_list('recipient_id', flat=True)
        )
        self.assertEqual(notified, expected)
        emailed = {call.args[0].pk for call in send_mail.call_args_list}
        self.assertEqual(emailed, expected)

    def test_signed_membership_document_notifies_only_members_scope(self):
        applicant = UserProfileFactory()
        member = Member.objects.create(
            location=self.location, user_profile=applicant, first_name='Mario', last_name='Rossi',
            email=applicant.user.email,
        )
        doc = MembershipDocument.objects.create(location=self.location, name='Statuto', kind=MembershipDocument.ONLINE)
        signed = SignedMembershipDocument.objects.create(
            member=member, document=doc, document_name=doc.name, signed_by=applicant, signed_at=timezone.now(),
        )
        with patch('webapp.emails.send_notification_document_signed') as send_mail:
            member_documents._notify_managers(signed)
        emailed = {call.args[0].pk for call in send_mail.call_args_list}
        self.assertEqual(emailed, {self.owner.pk, self.full_mgr.pk, self.members_staff.pk})

    def test_festival_link_invitation_notifies_only_activities_scope(self):
        today = timezone.localdate()
        organizer = UserProfileFactory()
        festival = Festival.objects.create(
            name='Fiera Notifiche', status=Event.PUBLISHED, creator=organizer,
            venue_name='Fiera', address='Via Fiera 1', city='Milano',
        )
        festival.managers.add(organizer)
        FestivalDate.objects.create(festival=festival, date=today + datetime.timedelta(days=15))
        event = Event.objects.create(
            name='Iniziativa', organizer_location=self.location, venue_location=self.location,
            status=Event.PUBLISHED, creator=self.owner,
        )
        EventDate.objects.create(event=event, date=today + datetime.timedelta(days=15))
        link_request = FestivalLinkRequest.objects.create(
            festival=festival, event=event,
            initiated_by=FestivalLinkRequest.FESTIVAL, created_by=organizer,
        )
        with patch('webapp.emails.send_notification_festival_link') as send_mail:
            festivals_service.notify_link_request(link_request)

        expected = {self.owner.pk, self.full_mgr.pk, self.activities_staff.pk}
        notified = set(
            Notification.objects.filter(
                notification_type=NotificationType.FESTIVAL_LINK, event=event,
            ).values_list('recipient_id', flat=True)
        )
        self.assertEqual(notified, expected)
        emailed = {call.args[0].pk for call in send_mail.call_args_list}
        self.assertEqual(emailed, expected)

    def test_festival_cancellation_initiative_managers_only_activities_scope(self):
        event = Event.objects.create(
            name='Iniziativa annullata', organizer_location=self.location, venue_location=self.location,
            creator=self.owner,
        )
        self.assertEqual(
            cancellation._initiative_managers(event),
            {self.owner.pk, self.full_mgr.pk, self.activities_staff.pk},
        )

    def test_new_table_without_station_notifies_only_activities_scope(self):
        area = PlayArea.objects.create(location=self.location, name='Sala A')
        PhysicalTable.objects.create(location=self.location, play_area=area, name='Tavolo 1')
        author = UserProfileFactory()
        table = Table.objects.create(
            title='Partita senza postazione', author=author, location=self.location,
            date=timezone.localdate() + datetime.timedelta(days=3), time=datetime.time(21, 0),
        )
        notified = set(
            Notification.objects.filter(
                notification_type=NotificationType.NEW_TABLE, table=table,
            ).values_list('recipient_id', flat=True)
        )
        self.assertEqual(notified, {self.owner.pk, self.full_mgr.pk, self.activities_staff.pk})
