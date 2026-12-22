import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import GameFactory, LocationFactory, UserProfileFactory
from webapp.models import LocationGame, LocationGameLoan, LocationManager, Membership
from webapp.tests.test_location_table_access import add_membership, italian


class ManagePanelVisibilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        today = timezone.localdate()
        cls.owner = UserProfileFactory(nickname='owner')
        cls.full_mgr = UserProfileFactory(nickname='full_mgr')
        cls.members_staff = UserProfileFactory(nickname='members_staff')
        cls.library_staff = UserProfileFactory(nickname='library_staff')
        cls.activities_staff = UserProfileFactory(nickname='activities_staff')
        cls.info_staff = UserProfileFactory(nickname='info_staff')
        cls.applicant = UserProfileFactory(nickname='applicant')
        cls.borrower = UserProfileFactory(nickname='borrower')

        cls.location = LocationFactory(
            name='Circolo UI', creator=cls.owner, enable_membership=True, enable_game_loans=True,
        )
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
        add_membership(cls.location, cls.applicant, Membership.PENDING)
        borrower_m = add_membership(
            cls.location, cls.borrower, Membership.ACTIVE,
            start_date=today - datetime.timedelta(days=10), end_date=today + datetime.timedelta(days=100),
        )
        loc_game = LocationGame.objects.create(location=cls.location, game=GameFactory(name='Wingspan'))
        LocationGameLoan.objects.create(
            location=cls.location, location_game=loc_game, member=borrower_m.member,
            loaned_by=cls.owner, loaned_at=timezone.now() - datetime.timedelta(days=10),
            due_date=today - datetime.timedelta(days=1),
        )

    def _get_panel(self, profile):
        self.client.force_login(profile.user)
        return self.client.get(reverse('location-manage', args=[self.location.slug]))

    def test_library_staff_sees_only_library_section_and_overdue_todo(self):
        slug = self.location.slug
        res = self._get_panel(self.library_staff)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, f'href="{reverse("location-manage-games", args=[slug])}"')
        self.assertEqual([item.key for item in res.context['todo']], ['overdue_loans'])
        for hidden in (
            'location-manage-members', 'location-manage-managers', 'location-manage-permissions',
            'location-manage-data', 'location-manage-events', 'location-manage-telegram',
        ):
            self.assertNotContains(res, f'href="{reverse(hidden, args=[slug])}"')

    def test_members_staff_sees_members_and_forms_but_not_team(self):
        slug = self.location.slug
        res = self._get_panel(self.members_staff)
        self.assertContains(res, f'href="{reverse("location-manage-members", args=[slug])}"')
        self.assertContains(res, f'href="{reverse("location-membership-documents", args=[slug])}"')
        self.assertEqual([item.key for item in res.context['todo']], ['membership_requests'])
        self.assertNotContains(res, f'href="{reverse("location-manage-managers", args=[slug])}"')
        self.assertNotContains(res, f'href="{reverse("location-manage-games", args=[slug])}"')

    def test_info_staff_sees_info_affiliations_and_integrations_but_not_permissions(self):
        slug = self.location.slug
        res = self._get_panel(self.info_staff)
        for visible in ('location-manage-data', 'location-manage-networks', 'location-manage-telegram', 'location-manage-widget'):
            self.assertContains(res, f'href="{reverse(visible, args=[slug])}"')
        self.assertEqual(res.context['todo'], [])
        self.assertNotContains(res, f'href="{reverse("location-manage-permissions", args=[slug])}"')
        self.assertNotContains(res, f'href="{reverse("location-manage-members", args=[slug])}"')

    def test_activities_staff_sees_activities_and_spaces_only(self):
        slug = self.location.slug
        res = self._get_panel(self.activities_staff)
        for visible in ('location-manage-events', 'location-manage-areas', 'location-manage-stations', 'location-manage-table-summary'):
            self.assertContains(res, f'href="{reverse(visible, args=[slug])}"')
        self.assertNotContains(res, f'href="{reverse("location-manage-members", args=[slug])}"')
        self.assertNotContains(res, f'href="{reverse("location-manage-games", args=[slug])}"')
        self.assertNotContains(res, f'href="{reverse("location-manage-data", args=[slug])}"')


class TeamPageUITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = UserProfileFactory(nickname='titolare_demo')
        cls.full_mgr = UserProfileFactory(nickname='gestore_demo')
        cls.staff_member = UserProfileFactory(nickname='staff_ludoteca')
        cls.location = LocationFactory(name='Circolo Team', creator=cls.owner)
        LocationManager.objects.create(location=cls.location, user_profile=cls.full_mgr, is_full_manager=True)
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.staff_member,
            is_full_manager=False, can_manage_library=True, can_manage_info=True,
        )

    def test_owner_and_full_manager_both_see_edit_and_remove_controls(self):
        url = reverse('location-manage-managers', args=[self.location.slug])
        edit_staff_url = reverse('location-edit-manager', args=[self.location.slug, self.staff_member.pk])
        remove_staff_url = reverse('location-remove-manager', args=[self.location.slug, self.staff_member.pk])
        remove_owner_url = reverse('location-remove-manager', args=[self.location.slug, self.owner.pk])
        transfer_url = reverse('location-transfer-ownership', args=[self.location.slug])

        for profile, expects_transfer in ((self.owner, True), (self.full_mgr, False)):
            with self.subTest(viewer=profile.nickname):
                self.client.force_login(profile.user)
                res = self.client.get(url)
                self.assertEqual(res.status_code, 200)
                self.assertContains(res, edit_staff_url)
                self.assertContains(res, remove_staff_url)
                self.assertNotContains(res, remove_owner_url)
                self.assertContains(res, 'name="role" value="staff"')
                self.assertContains(res, 'name="can_manage_members"')
                if expects_transfer:
                    self.assertContains(res, transfer_url)
                else:
                    self.assertNotContains(res, transfer_url)


    def post(self, name, *args, **data):
        return self.client.post(reverse(name, args=[self.location.slug, *args]), data, follow=True)

    def test_adding_someone_says_their_role(self):
        self.client.force_login(self.owner.user)
        nuovo, aiuto = UserProfileFactory(nickname='nuovo'), UserProfileFactory(nickname='aiuto')
        for data, message in (
            ({'manager': nuovo.pk, 'role': 'full'}, italian('%(name)s is now a manager.') % {'name': 'nuovo'}),
            ({'manager': aiuto.pk, 'role': 'staff', 'can_manage_info': 'on'},
             italian('%(name)s is now part of the staff.') % {'name': 'aiuto'}),
            # Already in the team: their role changes
            ({'manager': nuovo.pk, 'role': 'staff', 'can_manage_info': 'on'},
             italian('Permissions updated for %(name)s.') % {'name': 'nuovo'}),
        ):
            with self.subTest(data=data):
                response = self.post('location-add-manager', **data)
                self.assertEqual([str(message) for message in response.context['messages']], [message])

    def test_nobody_changes_their_own_role(self):
        self.client.force_login(self.full_mgr.user)
        response = self.client.get(reverse('location-manage-managers', args=[self.location.slug]))
        self.assertNotContains(response, reverse('location-edit-manager', args=[self.location.slug, self.full_mgr.pk]))
        self.assertContains(response, italian('Leave the team? You will no longer manage this location.'))
        data = {'role': 'staff', 'can_manage_info': 'on'}
        for response in (self.post('location-edit-manager', self.full_mgr.pk, **data),
                         self.post('location-add-manager', manager=self.full_mgr.pk, **data)):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.location.role_for(self.full_mgr), 'manager')

    def test_a_manager_who_leaves_goes_to_the_location_page(self):
        self.client.force_login(self.full_mgr.user)
        response = self.post('location-remove-manager', self.full_mgr.pk)
        self.assertRedirects(response, reverse('location-detail', args=[self.location.slug]))
        self.assertIsNone(self.location.role_for(self.full_mgr))

    def test_an_edit_without_a_known_role_changes_nothing(self):
        self.client.force_login(self.owner.user)
        for data in ({'can_manage_library': 'on'}, {'role': 'boss'}):
            with self.subTest(data=data):
                self.post('location-edit-manager', self.staff_member.pk, **data)
                self.assertEqual(self.location.role_for(self.staff_member), 'staff')


class StaffPublicPagesUITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        today = timezone.localdate()
        cls.owner = UserProfileFactory(nickname='owner')
        cls.lib_non_member = UserProfileFactory(nickname='lib_non_member')
        cls.lib_active_member = UserProfileFactory(nickname='lib_active_member')
        cls.info_staff = UserProfileFactory(nickname='info_staff')
        cls.location = LocationFactory(name='Circolo Pubblico', creator=cls.owner, enable_membership=True)
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.lib_non_member, is_full_manager=False, can_manage_library=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.lib_active_member, is_full_manager=False, can_manage_library=True,
        )
        add_membership(
            cls.location, cls.lib_active_member, Membership.ACTIVE,
            start_date=today - datetime.timedelta(days=10), end_date=today + datetime.timedelta(days=100),
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.info_staff, is_full_manager=False, can_manage_info=True,
        )

    def test_library_staff_sees_manage_without_edit_and_keeps_membership_cta(self):
        detail_url = reverse('location-detail', args=[self.location.slug])
        manage_url = reverse('location-manage', args=[self.location.slug])
        edit_url = reverse('location-manage-data', args=[self.location.slug])
        request_membership_url = reverse('location-request-membership', args=[self.location.slug])

        # Non-member library staff: Manage (no Edit), staff bar, and Request membership CTA
        self.client.force_login(self.lib_non_member.user)
        res = self.client.get(detail_url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, f'href="{manage_url}"')
        self.assertNotContains(res, f'href="{edit_url}"')
        self.assertContains(res, f'href="{request_membership_url}"')
        self.assertContains(res, '?as=visitor')

        # Active member library staff: sees both staff bar and membership card
        self.client.force_login(self.lib_active_member.user)
        res_mem = self.client.get(detail_url)
        self.assertEqual(res_mem.status_code, 200)
        self.assertContains(res_mem, f'href="{manage_url}"')
        self.assertContains(res_mem, '?as=visitor')
        self.assertIsNotNone(res_mem.context['membership'])

        # Info staff: sees both Edit and Manage in action bar
        self.client.force_login(self.info_staff.user)
        res_info = self.client.get(detail_url)
        self.assertContains(res_info, f'href="{edit_url}"')
        self.assertContains(res_info, f'href="{manage_url}"')

        # ?as=visitor hides action bar and staff bar for staff
        res_vis = self.client.get(f'{detail_url}?as=visitor')
        self.assertNotContains(res_vis, f'href="{manage_url}"')
        self.assertContains(res_vis, italian('You are seeing this location as a visitor does.'))

    def test_staff_location_appears_in_account_locations_with_gear(self):
        self.client.force_login(self.lib_non_member.user)
        res = self.client.get(reverse('account-locations'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, self.location.name)
        self.assertContains(res, f'href="{reverse("location-manage", args=[self.location.slug])}"')
        self.assertEqual(list(res.context['staff_locations']), [self.location])
        self.assertEqual(list(res.context['managed_locations']), [])
