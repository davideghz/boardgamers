from django.test import TestCase
from django.urls import reverse

from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class AccountIndexByRoleTest(TestCase):
    """The account page for each demo persona (see `seed_ui_personas`)."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def get(self, persona):
        self.client.force_login(self.data.profile(persona).user)
        self.response = self.client.get(reverse('account-index'))
        return self.response

    def page(self, persona):
        """The page's own content, without the navigation that links to some of the same pages."""
        html = self.get(persona).content.decode()
        start = html.index(f'{self.data.profile(persona).nickname}</h1>')
        return html[start:html.index('<footer', start)]

    def test_entries_come_in_order(self):
        html = self.page('manager')
        order = ['user-profile-edit', 'account-activities', 'account-memberships', 'account-locations',
                 'account-guests', 'account-notifications-edit', 'password_change']
        positions = [html.index(f'href="{reverse(name)}"') for name in order]
        self.assertEqual(positions, sorted(positions))

    def test_who_runs_nothing_gets_no_management_entries(self):
        html = self.page('newcomer')

        self.assertNotIn(f">{italian('Management')}</h2>", html)
        self.assertNotIn(reverse('account-locations'), html)
        self.assertNotIn(reverse('account-tables'), html)
        self.assertNotIn(reverse('account-events'), html)
        self.assertIn(reverse('location-create'), html)

    def test_managers_get_their_locations_with_a_count(self):
        html = self.page('manager')

        self.assertIn(f">{italian('Management')}</h2>", html)
        self.assertIn(reverse('account-locations'), html)
        self.assertEqual(self.response.context['managed_locations_count'], 3)
        self.assertNotIn(reverse('location-create'), html)

    def test_staff_gets_management_entries_for_their_locations(self):
        html = self.page('staff')

        self.assertIn(f">{italian('Management')}</h2>", html)
        self.assertIn(reverse('account-locations'), html)
        self.assertEqual(self.response.context['managed_locations_count'], 2)
        self.assertNotIn(reverse('location-create'), html)

    def test_tables_and_events_one_runs_are_in_my_activities(self):
        # No entries of their own: My activities lists them with «Organizzo io»
        for persona in ('manager', 'organizer'):
            with self.subTest(persona=persona):
                html = self.page(persona)
                self.assertNotIn(reverse('account-tables'), html)
                self.assertNotIn(reverse('account-events'), html)
        self.assertNotIn(f">{italian('Management')}</h2>", self.page('organizer'))

    def test_my_events_leads_to_the_events_one_runs_in_my_activities(self):
        self.client.force_login(self.data.profile('organizer').user)
        response = self.client.get(reverse('account-events'))
        self.assertRedirects(response, reverse('account-activities', query={'type': 'events', 'role': 'organizer'}))

    def test_only_who_has_no_location_is_invited_to_add_one(self):
        # As on the home (viewer.has_no_location): not who runs one, nor who is a member
        create = reverse('location-create')
        self.assertIn(create, self.page('newcomer'))
        self.assertIn(create, self.page('player'))
        self.assertNotIn(create, self.page('member'))
        self.assertNotIn(create, self.page('manager'))

    def test_members_see_their_memberships_and_upcoming_activities(self):
        response = self.get('member')

        self.assertEqual(response.context['active_memberships_count'], 2)
        self.assertContains(response, '2 attive')
        # The members-only table they created and the evening they registered for
        self.assertEqual(response.context['upcoming_activities_count'], 2)
        self.assertContains(response, '2 in programma')

    def test_only_who_borrowed_a_game_gets_their_loans(self):
        html = self.page('member')
        self.assertIn(reverse('account-loans'), html)
        self.assertIn('1 da restituire', html)
        self.assertNotIn(reverse('account-loans'), self.page('newcomer'))

    def test_counters_stay_hidden_at_zero(self):
        html = self.page('newcomer')

        self.assertNotIn('in programma', html)
        self.assertNotIn('0 attive', html)

    def test_who_has_no_password_is_offered_to_set_one(self):
        # Signed up with Google or Telegram: the password page sets one instead of changing it
        persona = self.data.profile('newcomer').user
        persona.set_unusable_password()
        persona.save()
        html = self.page('newcomer')
        self.assertIn(italian('Set a password'), html)
        self.assertNotIn(f">{italian('Change password')}<", html)
        self.assertIn(italian('Change password'), self.page('player'))
