"""The P0 security fixes: JSON-LD escaping, protected table fields, POST-only and
server-counted roster changes, CSV formulas, push endpoints and language values."""

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.forms import EventTableForm, TableForm
from webapp.models import Player
from webapp.services.csv_export import neutralize
from webapp.services.tables import join_table
from webapp.templatetags.custom_tags import jsonld
from webapp.tests.test_telegram_miniapp_bootstrap import make_table
from webapp.views.pwa_views import is_push_service_endpoint

PROTECTED_TABLE_FIELDS = ('result_mode', 'game_outcome', 'coop_score', 'season', 'external_players')


class JsonLdFilterTest(SimpleTestCase):
    def test_user_text_cannot_close_the_script_tag(self):
        rendered = jsonld('{"name": "</script><script>alert(1)</script> & co"}')

        self.assertNotIn('<', rendered)
        self.assertNotIn('>', rendered)
        self.assertIn('\\u003c/script\\u003e', rendered)
        self.assertIn('\\u0026 co', rendered)


class TableFormProtectedFieldsTest(SimpleTestCase):
    def test_results_season_and_external_players_are_not_form_fields(self):
        for form_class in (TableForm, EventTableForm):
            fields = form_class._meta.exclude
            for name in PROTECTED_TABLE_FIELDS:
                self.assertIn(name, fields, f'{form_class.__name__} accepts {name}')
        self.assertIn('location', EventTableForm._meta.exclude)


class RosterChangesTest(TestCase):
    def setUp(self):
        self.author = UserProfileFactory()
        self.location = LocationFactory(creator=self.author)
        self.table = make_table(location=self.location, author=self.author, max_players=2)
        self.client.force_login(self.author.user)

    def test_removing_a_player_needs_a_post(self):
        player_profile = UserProfileFactory()
        join_table(player_profile, self.table)
        player = Player.objects.get(table=self.table, user_profile=player_profile)

        response = self.client.get(reverse('remove-player', kwargs={
            'slug': self.table.slug, 'player_id': player.id}))

        self.assertEqual(response.status_code, 405)
        self.assertTrue(Player.objects.filter(id=player.id).exists())

    def test_external_players_stop_at_the_real_free_seats(self):
        url = reverse('add_external_player', kwargs={'slug': self.table.slug, 'available_seats': 99})
        for _ in range(4):
            self.client.post(url)

        self.table.refresh_from_db()
        self.assertEqual(self.table.external_players, 2)


class CsvNeutralizeTest(SimpleTestCase):
    def test_formulas_get_a_leading_quote(self):
        for value in ('=HYPERLINK("http://x")', '+cmd', '-2+3', '@SUM(A1)', '\t=1'):
            self.assertEqual(neutralize(value), "'" + value)

    def test_plain_values_and_numbers_are_left_alone(self):
        for value in ('Mario', '+39 333 123 4567', '-12.5', '', None, 42):
            self.assertEqual(neutralize(value), value)


class PushEndpointTest(SimpleTestCase):
    def test_browser_push_services_are_accepted(self):
        for endpoint in ('https://fcm.googleapis.com/fcm/send/abc',
                         'https://updates.push.services.mozilla.com/wpush/v2/abc',
                         'https://web.push.apple.com/abc',
                         'https://wns2-par02p.notify.windows.com/w/?token=abc'):
            self.assertTrue(is_push_service_endpoint(endpoint), endpoint)

    def test_other_hosts_and_plain_http_are_refused(self):
        for endpoint in ('http://fcm.googleapis.com/fcm/send/abc',
                         'https://169.254.169.254/latest/meta-data/',
                         'https://evil.com/fcm.googleapis.com',
                         'https://fcm.googleapis.com.evil.com/abc',
                         'not a url'):
            self.assertFalse(is_push_service_endpoint(endpoint), endpoint)


class LanguageValuesTest(TestCase):
    def test_an_unknown_language_cookie_is_ignored(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = '/evil.com'

        response = self.client.get('/')

        self.assertNotIn('evil.com', response.get('Location', ''))

    def test_an_unknown_language_is_not_saved_on_the_profile(self):
        profile = UserProfileFactory()
        self.client.force_login(profile.user)
        before = profile.preferred_language

        self.client.post(reverse('set_language'), {'language': 'xx', 'next': '/'})

        profile.refresh_from_db()
        self.assertEqual(profile.preferred_language, before)
