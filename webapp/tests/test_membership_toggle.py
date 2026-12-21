from importlib import import_module

from django.apps import apps
from django.test import TestCase, Client
from django.urls import reverse

from webapp.factories import UserProfileFactory, LocationFactory
from webapp.models import Location
from webapp.tests.test_location_table_access import italian


class MembershipToggleTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.owner = UserProfileFactory()
        self.manager = UserProfileFactory()
        self.outsider = UserProfileFactory()
        self.location = LocationFactory(creator=self.owner)
        self.location.managers.add(self.manager)
        self.members_url = reverse('location-manage-members', kwargs={'slug': self.location.slug})
        self.toggle_url = reverse('location-toggle-membership', kwargs={'slug': self.location.slug})
        self.request_url = reverse('location-request-membership', kwargs={'slug': self.location.slug})

    def test_membership_is_off_by_default(self):
        self.assertFalse(self.location.enable_membership)

    def test_management_area_is_available_while_off(self):
        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get(self.members_url).status_code, 200)
        self.assertEqual(self.client.get(reverse('location-add-member', kwargs={'slug': self.location.slug})).status_code, 200)

    def test_manage_index_always_links_to_members(self):
        self.client.force_login(self.owner.user)
        response = self.client.get(reverse('location-manage', kwargs={'slug': self.location.slug}))
        self.assertContains(response, self.members_url)

    def test_visitors_cannot_request_membership_while_off(self):
        self.client.force_login(self.outsider.user)
        self.assertEqual(self.client.get(self.request_url).status_code, 403)
        detail = self.client.get(reverse('location-detail', kwargs={'slug': self.location.slug}))
        self.assertNotContains(detail, self.request_url)

    def test_manager_can_turn_it_on_and_off(self):
        self.client.force_login(self.manager.user)

        self.client.post(self.toggle_url, {'enabled': 'on'})
        self.location.refresh_from_db()
        self.assertTrue(self.location.enable_membership)

        self.client.force_login(self.outsider.user)
        self.assertEqual(self.client.get(self.request_url).status_code, 200)

        self.client.force_login(self.manager.user)
        self.client.post(self.toggle_url, {})
        self.location.refresh_from_db()
        self.assertFalse(self.location.enable_membership)

    def test_turning_off_resets_members_only_permissions(self):
        self.location.enable_membership = True
        self.location.table_creation_permission = Location.PERM_MEMBERS_ONLY
        self.location.table_join_permission = Location.PERM_MEMBERS_ONLY
        self.location.save()

        self.client.force_login(self.owner.user)
        self.client.post(self.toggle_url, {})
        self.location.refresh_from_db()
        self.assertFalse(self.location.enable_membership)
        self.assertEqual(self.location.table_creation_permission, Location.PERM_ANYONE)
        self.assertEqual(self.location.table_join_permission, Location.PERM_ANYONE)

    def test_turning_off_turns_off_the_loans(self):
        self.location.enable_membership = True
        self.location.enable_game_loans = True
        self.location.enable_member_game_loans = True
        self.location.show_game_loan_borrower = True
        self.location.save()

        self.client.force_login(self.owner.user)
        response = self.client.post(self.toggle_url, {}, follow=True)
        self.location.refresh_from_db()
        self.assertEqual((self.location.enable_game_loans, self.location.enable_member_game_loans,
                          self.location.show_game_loan_borrower), (False, False, False))
        self.assertContains(response, italian('Game loans have been turned off.'))

        # Turned on again, the loans stay off
        self.client.post(self.toggle_url, {'enabled': 'on'})
        self.location.refresh_from_db()
        self.assertFalse(self.location.enable_game_loans)

    def test_migration_turns_off_the_loans_without_membership_requests(self):
        migration = import_module('webapp.migrations.0138_game_loan_settings_follow_loans')
        loans = {'enable_game_loans': True, 'enable_member_game_loans': True, 'show_game_loan_borrower': True}
        closed = LocationFactory(enable_membership=False, **loans)
        open_ = LocationFactory(enable_membership=True, **loans)
        migration.turn_off_without_loans(apps, None)
        for location, expected in ((closed, False), (open_, True)):
            location.refresh_from_db()
            for field in loans:
                self.assertEqual(getattr(location, field), expected, field)

    def test_turning_off_without_loans_says_nothing_of_them(self):
        self.location.enable_membership = True
        self.location.save()
        self.client.force_login(self.owner.user)
        response = self.client.post(self.toggle_url, {}, follow=True)
        self.assertNotContains(response, italian('Game loans have been turned off.'))

    def test_managers_only_permission_is_kept_when_turning_off(self):
        self.location.enable_membership = True
        self.location.table_creation_permission = Location.PERM_MANAGERS_ONLY
        self.location.save()

        self.client.force_login(self.owner.user)
        self.client.post(self.toggle_url, {})
        self.location.refresh_from_db()
        self.assertEqual(self.location.table_creation_permission, Location.PERM_MANAGERS_ONLY)

    def test_outsider_cannot_toggle(self):
        self.client.force_login(self.outsider.user)
        self.assertEqual(self.client.post(self.toggle_url, {'enabled': 'on'}).status_code, 403)
        self.location.refresh_from_db()
        self.assertFalse(self.location.enable_membership)

    def test_settings_page_turns_requests_on_and_off(self):
        settings_url = reverse('location-manage-members-settings', kwargs={'slug': self.location.slug})
        self.client.force_login(self.outsider.user)
        self.assertEqual(self.client.get(settings_url).status_code, 403)
        self.assertEqual(self.client.post(settings_url, {'enable_membership': 'on'}).status_code, 403)

        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(self.members_url), settings_url)
        self.assertEqual(self.client.get(settings_url).status_code, 200)

        resp = self.client.post(settings_url, {'enable_membership': 'on'})
        self.assertRedirects(resp, self.members_url)
        self.location.refresh_from_db()
        self.assertTrue(self.location.enable_membership)

        self.location.table_join_permission = Location.PERM_MEMBERS_ONLY
        self.location.enable_game_loans = True
        self.location.save()

        resp_off = self.client.post(settings_url, {})
        self.assertRedirects(resp_off, self.members_url)
        self.location.refresh_from_db()
        self.assertFalse(self.location.enable_membership)
        self.assertEqual(self.location.table_join_permission, Location.PERM_ANYONE)
        self.assertFalse(self.location.enable_game_loans)
