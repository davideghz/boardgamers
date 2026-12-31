import re
from io import StringIO
from unittest import mock

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import TestCase, modify_settings, override_settings
from django.urls import reverse
from django.utils import translation

from webapp.factories import UserProfileFactory
from webapp.models import Event, Location, Festival, Table, UserProfile
from webapp.services.ui_personas import PERSONAS, seed_ui_personas

TITLE_RE = re.compile(r'<title>(.*?)</title>', re.S)



class UiSmokeTest(TestCase):
    """The main pages render for every audience of the UI, each with its own page title."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def _pages(self):
        data = self.data
        return {
            'home': reverse('home'),
            'locations': reverse('locations-index'),
            'negozio': reverse('location-detail', kwargs={'slug': data.negozio.slug}),
            'circolo': reverse('location-detail', kwargs={'slug': data.circolo.slug}),
            'associazione': reverse('location-detail', kwargs={'slug': data.associazione.slug}),
            'calendar': reverse('location-calendar', kwargs={'slug': data.associazione.slug}),
            'table': reverse('table-detail', kwargs={'slug': data.tables['upcoming'].slug}),
            'members_table': reverse('table-detail', kwargs={'slug': data.tables['members'].slug}),
            'event': reverse('event_detail', kwargs={'slug': data.event.slug}),
            'night': reverse('event_detail', kwargs={'slug': data.night.slug}),
            'festival': reverse('festival-detail', kwargs={'slug': data.festival.slug}),
            'search': reverse('appointment-search'),
            'tables': reverse('table-index'),
            'events': reverse('event-index'),
            'festivals': reverse('festival-list'),
            'circolo_library': reverse('location-games', kwargs={'slug': data.circolo.slug}),
            'organize_events': reverse('organize-events'),
            'organize_tables': reverse('organize-tables'),
            'guides': reverse('guide-index'),
            'guide': reverse('guide-detail', kwargs={'slug': 'first-event'}),
        }

    def _account_pages(self):
        return {
            'account': reverse('account-index'),
            'activities': reverse('account-activities'),
            'my_events': reverse('account-activities') + '?type=events&role=organizer',  # account-events redirects here
            'my_locations': reverse('account-locations'),
            'my_tables': reverse('account-activities') + '?type=tables&role=organizer',  # account-tables redirects here
            'memberships': reverse('account-memberships'),
            'loans': reverse('account-loans'),
            'notifications': reverse('account-notifications'),
            'guests': reverse('account-guests'),
            'edit_profile': reverse('user-profile-edit'),
            'notification_preferences': reverse('account-notifications-edit'),
        }

    def _manage_pages(self):
        """Management pages, each with the only persona that may open it."""
        data = self.data
        return {
            'manage_negozio': ('manager', reverse('location-manage', kwargs={'slug': data.negozio.slug})),
            'manage_circolo': ('manager', reverse('location-manage', kwargs={'slug': data.circolo.slug})),
            'manage_associazione': (
                'manager', reverse('location-manage', kwargs={'slug': data.associazione.slug})),
            'organized_events': (
                'manager', reverse('location-manage-events', kwargs={'slug': data.associazione.slug})),
            'festival_invitations': (
                'manager', reverse('location-festival-invitations', kwargs={'slug': data.associazione.slug})),
            'manage_event': ('manager', reverse('event-manage', kwargs={'slug': data.event.slug})),
            'manage_draft_event': ('manager', reverse('event-manage', kwargs={'slug': data.draft_event.slug})),
            'manage_festival': (
                'organizer', reverse('festival-manage', kwargs={'slug': data.festival.slug})),
            'create_initiative': (
                'manager', reverse('festival-create-initiative', kwargs={'slug': data.festival.slug})),
            'festival_events': (
                'organizer', reverse('festival-manage-events', kwargs={'slug': data.festival.slug})),
            'festival_sponsors': (
                'organizer', reverse('festival-manage-sponsors', kwargs={'slug': data.festival.slug})),
            'festival_managers': (
                'organizer', reverse('festival-manage-managers', kwargs={'slug': data.festival.slug})),
            # The libraries, a location's (with its loans) and an event's
            'library_circolo': ('manager', reverse('location-manage-games', kwargs={'slug': data.circolo.slug})),
            'library_game': ('manager', reverse('location-game-detail', kwargs={
                'slug': data.circolo.slug, 'game_uuid': data.circolo.location_games.order_by('pk').first().uuid})),
            'library_transfer': ('manager', reverse('location-manage-games-transfer', kwargs={'slug': data.circolo.slug})),
            'members_settings': ('manager', reverse('location-manage-members-settings', kwargs={'slug': data.circolo.slug})),
            'members_invites': ('manager', reverse('location-manage-members-invites', kwargs={'slug': data.circolo.slug})),
            'members_transfer': ('manager', reverse('location-manage-members-transfer', kwargs={'slug': data.circolo.slug})),
            'members_csv_import': ('manager', reverse('location-members-csv-import', kwargs={'slug': data.circolo.slug})),
            'members_duplicates': ('manager', reverse('location-manage-members-duplicates', kwargs={'slug': data.circolo.slug})),
            'library_settings': ('manager', reverse('location-manage-games-settings', kwargs={'slug': data.circolo.slug})),
            'library_tags': ('manager', reverse('location-manage-game-tags', kwargs={'slug': data.circolo.slug})),
            'library_event_settings': ('manager', reverse('event-manage-games-settings',
                                                          kwargs={'slug': data.library_event.slug})),
            'library_event_tags': ('manager', reverse('event-manage-game-tags', kwargs={'slug': data.library_event.slug})),
            'library_event': ('manager', reverse('event-manage-games', kwargs={'slug': data.library_event.slug})),
            'library_event_game': ('manager', reverse('event-manage-game-detail', kwargs={
                'slug': data.library_event.slug, 'game_uuid': data.library_event.games.order_by('pk').first().uuid})),
        }

    #: The management pages the administrator opens too: events and festivals, not locations.
    ADMIN_PAGES = {
        'organized_events', 'festival_invitations', 'manage_event', 'manage_draft_event',
        'manage_festival', 'create_initiative', 'festival_events', 'festival_sponsors',
        'festival_managers', 'library_event', 'library_event_game', 'library_event_settings', 'library_event_tags',
    }
    #: The management pages the demo staff persona opens: Circolo's library and Negozio's activities/info.
    STAFF_PAGES = {
        'manage_negozio', 'manage_circolo', 'manage_event', 'create_initiative',
        'library_circolo', 'library_game', 'library_transfer', 'library_settings', 'library_tags',
        'library_event', 'library_event_game', 'library_event_settings', 'library_event_tags',
    }

    def _login(self, persona):
        if persona == 'anonymous':
            self.client.logout()
        else:
            self.client.force_login(self.data.profile(persona).user)

    def _assert_renders(self, page, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        # base.html adds the site name: the view must set the page part.
        self.assertTrue(response.context['meta'] and response.context['meta'].title, 'no page title')
        match = TITLE_RE.search(response.content.decode())
        self.assertTrue(match.group(1).endswith(' – Board-Gamers.com'), match.group(1))

    def test_public_pages_render_for_every_audience(self):
        for persona in ('anonymous', *PERSONAS):
            self._login(persona)
            for page, url in self._pages().items():
                with self.subTest(persona=persona, page=page):
                    self._assert_renders(page, url)

    def test_account_pages_render_for_signed_in_users(self):
        for persona in PERSONAS:
            self._login(persona)
            for page, url in self._account_pages().items():
                with self.subTest(persona=persona, page=page):
                    self._assert_renders(page, url)

    def test_account_pages_ask_anonymous_visitors_to_sign_in(self):
        for page, url in self._account_pages().items():
            with self.subTest(page=page):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse('login'), response['Location'])

    def test_verify_email_page_renders_for_unverified_user(self):
        url = reverse('email-verify-code')
        anon = self.client.get(url)
        self.assertEqual(anon.status_code, 302)
        self.assertIn(reverse('login'), anon['Location'])

        unverified = UserProfileFactory(is_email_verified=False)
        self.client.force_login(unverified.user)
        self._assert_renders('email_verify_code', url)

    def test_manage_pages_render_for_their_manager(self):
        for page, (owner, url) in self._manage_pages().items():
            self._login(owner)
            with self.subTest(persona=owner, page=page):
                self._assert_renders(page, url)

    def test_back_links_name_their_destination(self):
        data = self.data
        manage = reverse('location-manage', kwargs={'slug': data.associazione.slug})
        self._login('manager')
        response = self.client.get(reverse('location-manage-events', kwargs={'slug': data.associazione.slug}))
        self.assertRegex(response.content.decode(), rf'href="{manage}"[^>]*aria-label="[^"]*Gestione"')
        self.assertContains(self.client.get(self._pages()['negozio']), 'aria-label="Torna a Associazioni"')

    def test_manage_pages_are_closed_to_everyone_else(self):
        for persona in ('anonymous', *PERSONAS):
            self._login(persona)
            for page, (owner, url) in self._manage_pages().items():
                if (
                    persona == owner
                    or (persona == 'admin' and page in self.ADMIN_PAGES)
                    or (persona == 'staff' and page in self.STAFF_PAGES)
                ):
                    continue
                with self.subTest(persona=persona, page=page):
                    response = self.client.get(url)
                    self.assertNotEqual(response.status_code, 200)

    def test_the_administrator_manages_events_and_festivals(self):
        self._login('admin')
        for page, (_owner, url) in self._manage_pages().items():
            if page in self.ADMIN_PAGES:
                with self.subTest(page=page):
                    self._assert_renders(page, url)

    def test_staff_opens_only_its_area_pages(self):
        self._login('staff')
        for page, (_owner, url) in self._manage_pages().items():
            if page in self.STAFF_PAGES:
                with self.subTest(page=page):
                    self._assert_renders(page, url)


class SeedUiPersonasCommandTest(TestCase):
    def _seed(self, *args):
        # The images are slow to draw and test_ui_personas_images covers them: here only the records
        with mock.patch('webapp.services.ui_personas.add_demo_images'):
            call_command('seed_ui_personas', *args, stdout=StringIO())

    def _counts(self):
        return [model.objects.count() for model in (UserProfile, Location, Table, Event, Festival)]

    @override_settings(DEBUG=False)
    def test_refuses_to_run_without_debug(self):
        with self.assertRaises(CommandError):
            self._seed()
        self.assertEqual(self._counts(), [0, 0, 0, 0, 0])

    @override_settings(DEBUG=True)
    def test_reset_recreates_the_data_without_duplicates(self):
        self._seed()
        counts = self._counts()
        with self.assertRaises(CommandError):
            self._seed()
        self._seed('--reset')
        self.assertEqual(self._counts(), counts)


# DEBUG=True through the client would also bring in the debug toolbar, whose URLs the test
# settings don't load: keep it off.
def WITH_DEBUG(test):
    return override_settings(DEBUG=True)(
        modify_settings(MIDDLEWARE={'remove': ['debug_toolbar.middleware.DebugToolbarMiddleware']})(test))


class PersonaSwitcherTest(TestCase):
    """/dev/personas/ signs in as a demo persona without a password: DEBUG only, demo users only."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        # In the default language: a test before may leave another one active, and the demo users
        # would be sent from /en/ back to their own language
        with translation.override(settings.LANGUAGE_CODE):
            cls.url = reverse('dev-personas')

    @override_settings(DEBUG=False)
    def test_closed_without_debug(self):
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, {'persona': 'manager'}).status_code, 404)
        self.assertNotIn('_auth_user_id', self.client.session)

    @WITH_DEBUG
    def test_signs_in_as_a_persona_and_out_as_a_visitor(self):
        for persona in PERSONAS:
            with self.subTest(persona):
                self.assertContains(self.client.get(self.url), f'value="{persona}"')
                self.assertRedirects(self.client.post(self.url, {'persona': persona}), reverse('home'),
                                     fetch_redirect_response=False)
                self.assertEqual(int(self.client.session['_auth_user_id']), self.data.profile(persona).user.pk)
        self.client.post(self.url, {'persona': 'visitor'})
        self.assertNotIn('_auth_user_id', self.client.session)

    @WITH_DEBUG
    def test_the_administrator_is_staff_and_links_to_the_admin(self):
        admin = self.data.admin.user
        self.assertTrue(admin.is_staff and admin.is_superuser)
        self.assertFalse(any(self.data.profile(persona).user.is_staff for persona in PERSONAS if persona != 'admin'))
        self.assertContains(self.client.get(self.url), f'href="{reverse("admin:index")}"', count=1)

    @WITH_DEBUG
    def test_only_demo_users(self):
        other = UserProfileFactory()
        for value in (other.user.username, 'root', ''):
            with self.subTest(value):
                self.assertEqual(self.client.post(self.url, {'persona': value}).status_code, 404)
        self.assertNotIn('_auth_user_id', self.client.session)
