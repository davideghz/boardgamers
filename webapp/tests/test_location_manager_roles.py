from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from webapp.factories import LocationFactory, SuperUserFactory, UserProfileFactory
from webapp.models import (
    ALL_LOCATION_PERMS, Event, Location, LocationManager, LocationPerm, Member, Membership, Notification,
    SignedMembershipDocument,
)
from webapp.services.member_documents import _notify_managers
from webapp.services.memberships import notify_membership_request
from webapp.services.profile_merge import merge_accounts


class LocationManagerModelTests(TestCase):
    def setUp(self):
        self.owner = UserProfileFactory()
        self.user = UserProfileFactory()
        self.location = LocationFactory(creator=self.owner)

    def test_managers_add_defaults_to_full_manager(self):
        self.location.managers.add(self.user)
        role = LocationManager.objects.get(location=self.location, user_profile=self.user)
        self.assertTrue(role.is_full_manager)
        self.assertEqual(role.scopes, ALL_LOCATION_PERMS)
        self.assertTrue(role.has_permission(LocationPerm.ADMIN))
        self.assertTrue(role.has_permission(LocationPerm.MEMBERS))

    def test_staff_role_requires_at_least_one_scope(self):
        role = LocationManager(
            location=self.location,
            user_profile=self.user,
            is_full_manager=False,
        )
        with self.assertRaises(ValidationError):
            role.full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            role.save()

    def test_unique_role_per_location_and_profile(self):
        LocationManager.objects.create(location=self.location, user_profile=self.user, is_full_manager=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            LocationManager.objects.create(
                location=self.location, user_profile=self.user,
                is_full_manager=False, can_manage_library=True,
            )

    def test_unknown_permission_raises_value_error(self):
        role = LocationManager.objects.create(
            location=self.location, user_profile=self.user,
            is_full_manager=False, can_manage_library=True,
        )
        with self.assertRaises(ValueError):
            role.has_permission('unknown')
        with self.assertRaises(ValueError):
            self.location.has_permission(self.user, 'unknown')
        with self.assertRaises(ValueError):
            self.location.managers_with_permission('unknown')


class LocationPermissionAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = UserProfileFactory(nickname='owner')
        cls.full_manager = UserProfileFactory(nickname='full_mgr')
        cls.members_staff = UserProfileFactory(nickname='members_staff')
        cls.library_staff = UserProfileFactory(nickname='library_staff')
        cls.activities_staff = UserProfileFactory(nickname='activities_staff')
        cls.info_staff = UserProfileFactory(nickname='info_staff')
        cls.multi_staff = UserProfileFactory(nickname='multi_staff')
        cls.outsider = UserProfileFactory(nickname='outsider')

        cls.location = LocationFactory(
            creator=cls.owner,
            table_creation_permission=Location.PERM_MANAGERS_ONLY,
            event_creation_permission=Location.PERM_MANAGERS_ONLY,
        )
        LocationManager.objects.create(location=cls.location, user_profile=cls.full_manager, is_full_manager=True)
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
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.multi_staff,
            is_full_manager=False, can_manage_library=True, can_manage_info=True,
        )

    def test_owner_and_full_manager_have_all_permissions(self):
        for profile, expected_role in ((self.owner, 'creator'), (self.full_manager, 'manager')):
            self.assertEqual(self.location.role_for(profile), expected_role)
            self.assertEqual(self.location.scopes_for(profile), ALL_LOCATION_PERMS)
            self.assertTrue(self.location.has_any_management_access(profile))
            self.assertTrue(self.location.is_manager(profile))
            for perm in ALL_LOCATION_PERMS:
                self.assertTrue(self.location.has_permission(profile, perm))

    def test_single_scope_staff_permissions(self):
        cases = (
            (self.members_staff, LocationPerm.MEMBERS),
            (self.library_staff, LocationPerm.LIBRARY),
            (self.activities_staff, LocationPerm.ACTIVITIES),
            (self.info_staff, LocationPerm.INFO),
        )
        for profile, granted in cases:
            with self.subTest(profile=profile.nickname, granted=granted):
                self.assertEqual(self.location.role_for(profile), 'staff')
                self.assertEqual(self.location.scopes_for(profile), frozenset({granted}))
                self.assertTrue(self.location.has_any_management_access(profile))
                # Fail-closed until Phase 3 migrates view checks to scoped permissions
                self.assertFalse(self.location.is_manager(profile))
                for perm in ALL_LOCATION_PERMS:
                    self.assertEqual(self.location.has_permission(profile, perm), perm == granted)

    def test_multi_scope_staff(self):
        self.assertEqual(self.location.role_for(self.multi_staff), 'staff')
        self.assertEqual(
            self.location.scopes_for(self.multi_staff),
            frozenset({LocationPerm.LIBRARY, LocationPerm.INFO}),
        )
        self.assertTrue(self.location.has_permission(self.multi_staff, LocationPerm.LIBRARY))
        self.assertTrue(self.location.has_permission(self.multi_staff, LocationPerm.INFO))
        self.assertFalse(self.location.has_permission(self.multi_staff, LocationPerm.MEMBERS))
        self.assertFalse(self.location.has_permission(self.multi_staff, LocationPerm.ACTIVITIES))
        self.assertFalse(self.location.has_permission(self.multi_staff, LocationPerm.ADMIN))

    def test_outsider_and_none(self):
        for profile in (self.outsider, None):
            self.assertIsNone(self.location.role_for(profile))
            self.assertEqual(self.location.scopes_for(profile), frozenset())
            self.assertFalse(self.location.has_any_management_access(profile))
            self.assertFalse(self.location.is_manager(profile))
            for perm in ALL_LOCATION_PERMS:
                self.assertFalse(self.location.has_permission(profile, perm))

    def test_managers_with_permission_filters_and_deduplicates(self):
        # Even if the owner also has a LocationManager row, they appear only once.
        LocationManager.objects.create(location=self.location, user_profile=self.owner, is_full_manager=True)
        self.assertEqual(
            {p.pk for p in self.location.managers_with_permission(LocationPerm.ADMIN)},
            {self.owner.pk, self.full_manager.pk},
        )
        self.assertEqual(
            {p.pk for p in self.location.managers_with_permission(LocationPerm.MEMBERS)},
            {self.owner.pk, self.full_manager.pk, self.members_staff.pk},
        )
        self.assertEqual(
            {p.pk for p in self.location.managers_with_permission(LocationPerm.LIBRARY)},
            {self.owner.pk, self.full_manager.pk, self.library_staff.pk, self.multi_staff.pk},
        )
        self.assertEqual(
            {p.pk for p in self.location.managers_with_permission(LocationPerm.MEMBERS, exclude_id=self.owner.pk)},
            {self.full_manager.pk, self.members_staff.pk},
        )

    def test_only_members_staff_hear_about_members(self):
        expected = {self.owner.pk, self.full_manager.pk, self.members_staff.pk}
        member = Member.objects.create(location=self.location, first_name='Ada', last_name='Rossi')
        membership = Membership.objects.create(member=member, status=Membership.PENDING)
        with patch('webapp.emails.send_notification_membership_request'):
            notify_membership_request(membership)
        self.assertEqual(
            set(Notification.objects.filter(member=member).values_list('recipient_id', flat=True)), expected)
        with patch('webapp.emails.send_notification_document_signed') as send:
            _notify_managers(SignedMembershipDocument(member=member))
        self.assertEqual({call.args[0].pk for call in send.call_args_list}, expected)

    def test_managed_by_with_and_without_perm(self):
        other_location = LocationFactory(creator=self.outsider)
        self.assertEqual(list(Location.managed_by(self.library_staff)), [self.location])
        self.assertEqual(list(Location.managed_by(self.library_staff, perm=LocationPerm.LIBRARY)), [self.location])
        self.assertEqual(list(Location.managed_by(self.library_staff, perm=LocationPerm.MEMBERS)), [])
        self.assertEqual(list(Location.managed_by(self.owner, perm=LocationPerm.ADMIN)), [self.location])
        self.assertEqual(list(Location.managed_by(self.outsider)), [other_location])
        self.assertEqual(list(Location.managed_by(None)), [])

    def test_creation_location_pickers_do_not_grant_access_to_unrelated_staff(self):
        self.assertIn(self.location, Location.table_creation_locations(self.full_manager.user))
        self.assertIn(self.location, Location.event_creation_locations(self.full_manager.user))
        self.assertNotIn(self.location, Location.table_creation_locations(self.library_staff.user))
        self.assertNotIn(self.location, Location.event_creation_locations(self.library_staff.user))


class PromoteStaffTests(TestCase):
    """A staff member made a manager becomes a full one, with no areas left from the old role."""

    def setUp(self):
        self.owner = UserProfileFactory()
        self.staff = UserProfileFactory()
        self.location = LocationFactory(creator=self.owner)
        self.client.force_login(self.owner.user)

    def make_staff(self, profile):
        LocationManager.objects.create(
            location=self.location, user_profile=profile, is_full_manager=False, can_manage_library=True)

    def assert_full_manager(self, profile):
        role = LocationManager.objects.get(location=self.location, user_profile=profile)
        self.assertTrue(role.is_full_manager)
        self.assertFalse(role.can_manage_library)

    def test_adding_a_staff_member_as_manager_promotes_them(self):
        self.make_staff(self.staff)
        self.client.post(reverse('location-add-manager', args=[self.location.slug]), {'manager': self.staff.pk})
        self.assert_full_manager(self.staff)

    def test_the_old_owner_stays_as_a_full_manager(self):
        self.make_staff(self.owner)
        new_owner = UserProfileFactory()
        self.client.post(reverse('location-transfer-ownership', args=[self.location.slug]),
                         {'new_owner': new_owner.pk, 'add_as_manager': 'on'})
        self.location.refresh_from_db()
        self.assertEqual(self.location.creator, new_owner)
        self.assert_full_manager(self.owner)


class EventActivitiesDelegationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = UserProfileFactory()
        cls.full_manager = UserProfileFactory()
        cls.activities_staff = UserProfileFactory()
        cls.library_staff = UserProfileFactory()
        cls.outsider = UserProfileFactory()

        cls.location = LocationFactory(creator=cls.owner)
        LocationManager.objects.create(location=cls.location, user_profile=cls.full_manager, is_full_manager=True)
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.activities_staff,
            is_full_manager=False, can_manage_activities=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.library_staff,
            is_full_manager=False, can_manage_library=True,
        )
        cls.event = Event.objects.create(
            name='Serata di prova',
            organizer_location=cls.location,
            venue_location=cls.location,
            creator=cls.owner,
        )
        cls.legacy_event = Event.objects.create(name='Evento legacy', creator=cls.outsider)
        cls.legacy_event.managers.add(cls.library_staff)

    def test_event_is_manager_delegates_to_activities_scope(self):
        self.assertTrue(self.event.is_manager(self.owner))
        self.assertTrue(self.event.is_manager(self.full_manager))
        self.assertTrue(self.event.is_manager(self.activities_staff))
        self.assertFalse(self.event.is_manager(self.library_staff))
        self.assertFalse(self.event.is_manager(self.outsider))

    def test_event_queryset_managed_by_respects_activities_scope(self):
        self.assertEqual(list(Event.objects.managed_by(self.owner)), [self.event])
        self.assertEqual(list(Event.objects.managed_by(self.full_manager)), [self.event])
        self.assertEqual(list(Event.objects.managed_by(self.activities_staff)), [self.event])
        self.assertEqual(list(Event.objects.managed_by(self.library_staff)), [self.legacy_event])
        self.assertEqual(list(Event.objects.managed_by(self.outsider)), [self.legacy_event])


class LocationManagerProfileMergeTests(TestCase):
    def setUp(self):
        self.owner = UserProfileFactory()
        self.keeper = UserProfileFactory()
        self.keeper.user.set_password('keeper-password')
        self.keeper.user.save(update_fields=['password'])
        self.duplicate = UserProfileFactory()
        self.shared_location = LocationFactory(creator=self.owner)
        self.duplicate_only_location = LocationFactory(creator=self.owner)

    def test_merge_unions_overlapping_staff_scopes(self):
        LocationManager.objects.create(
            location=self.shared_location, user_profile=self.keeper,
            is_full_manager=False, can_manage_library=True,
        )
        LocationManager.objects.create(
            location=self.shared_location, user_profile=self.duplicate,
            is_full_manager=False, can_manage_activities=True, can_manage_info=True,
        )
        LocationManager.objects.create(
            location=self.duplicate_only_location, user_profile=self.duplicate,
            is_full_manager=False, can_manage_members=True,
        )

        merge_accounts(self.keeper.pk, self.duplicate.pk)

        shared_role = LocationManager.objects.get(location=self.shared_location, user_profile=self.keeper)
        self.assertFalse(shared_role.is_full_manager)
        self.assertFalse(shared_role.can_manage_members)
        self.assertTrue(shared_role.can_manage_library)
        self.assertTrue(shared_role.can_manage_activities)
        self.assertTrue(shared_role.can_manage_info)

        transferred = LocationManager.objects.get(location=self.duplicate_only_location, user_profile=self.keeper)
        self.assertFalse(transferred.is_full_manager)
        self.assertTrue(transferred.can_manage_members)

    def test_merge_promotes_staff_to_full_manager_when_duplicate_is_full(self):
        LocationManager.objects.create(
            location=self.shared_location, user_profile=self.keeper,
            is_full_manager=False, can_manage_library=True,
        )
        LocationManager.objects.create(
            location=self.shared_location, user_profile=self.duplicate,
            is_full_manager=True,
        )

        merge_accounts(self.keeper.pk, self.duplicate.pk)

        role = LocationManager.objects.get(location=self.shared_location, user_profile=self.keeper)
        self.assertTrue(role.is_full_manager)
        self.assertTrue(role.can_manage_library)


class LocationAdminInlineTests(TestCase):
    def test_location_admin_renders_manager_inline(self):
        owner = UserProfileFactory()
        staff = UserProfileFactory()
        location = LocationFactory(creator=owner)
        LocationManager.objects.create(
            location=location, user_profile=staff, is_full_manager=False, can_manage_library=True,
        )
        self.client.force_login(SuperUserFactory())
        response = self.client.get(reverse('admin:webapp_location_change', args=[location.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'manager_roles-TOTAL_FORMS')


class LocationManagerMigrationTests(TransactionTestCase):
    migrate_from = [('webapp', '0148_remove_faq_categories')]
    migrate_to = [('webapp', '0149_location_manager_roles')]

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)
        super().tearDown()

    def test_migration_preserves_managers_forward_and_reverse(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps

        User = old_apps.get_model('auth', 'User')
        UserProfile = old_apps.get_model('webapp', 'UserProfile')
        LocationModel = old_apps.get_model('webapp', 'Location')

        owner_user = User.objects.create(username='mig_owner@example.com', email='mig_owner@example.com')
        mgr_user = User.objects.create(username='mig_mgr@example.com', email='mig_mgr@example.com')
        owner = UserProfile.objects.create(user=owner_user, nickname='mig_owner', slug='mig-owner')
        mgr = UserProfile.objects.create(user=mgr_user, nickname='mig_mgr', slug='mig-mgr')
        loc = LocationModel.objects.create(name='Mig Club', slug='mig-club', description='desc', creator=owner)
        loc.managers.add(mgr)

        # Forward: 0148 -> 0149
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)
        new_apps = executor.loader.project_state(self.migrate_to).apps
        LocationManagerModel = new_apps.get_model('webapp', 'LocationManager')

        role = LocationManagerModel.objects.get(location_id=loc.pk, user_profile_id=mgr.pk)
        self.assertTrue(role.is_full_manager)
        self.assertFalse(role.can_manage_members)

        # Reverse: 0149 -> 0148
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        reverted_apps = executor.loader.project_state(self.migrate_from).apps
        OldLocation = reverted_apps.get_model('webapp', 'Location')
        reverted_loc = OldLocation.objects.get(pk=loc.pk)
        self.assertEqual(list(reverted_loc.managers.values_list('pk', flat=True)), [mgr.pk])

