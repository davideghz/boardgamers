"""The P0 security fixes: JSON-LD escaping, protected table fields, POST-only and
server-counted roster changes, CSV formulas, push endpoints and language values."""

import io
import json
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.forms import EventTableForm, TableForm
from webapp.management.commands.send_push_notifications import _send_to_subscription
from webapp.models import Event, Player, PushSubscription
from webapp.services import csv_export
from webapp.services.bgg import BGGCollectionError, _get_collection
from webapp.services.csv_export import neutralize
from webapp.services.tables import join_table
from webapp.templatetags.custom_tags import jsonld
from webapp.tests.test_telegram_miniapp_bootstrap import make_table
from webapp.services.push import is_push_service_endpoint

PROTECTED_TABLE_FIELDS = ('result_mode', 'game_outcome', 'coop_score', 'season', 'external_players')


class JsonLdFilterTest(SimpleTestCase):
    def test_user_text_cannot_close_the_script_tag(self):
        rendered = jsonld('{"name": "</script><script>alert(1)</script> & co"}')

        self.assertNotIn('<', rendered)
        self.assertNotIn('>', rendered)
        self.assertIn('\\u003c/script\\u003e', rendered)
        self.assertIn('\\u0026 co', rendered)


class TableFormProtectedFieldsTest(TestCase):
    def test_results_season_and_external_players_are_not_form_fields(self):
        for form_class in (TableForm, EventTableForm):
            fields = form_class.base_fields
            for name in PROTECTED_TABLE_FIELDS:
                self.assertNotIn(name, fields, f'{form_class.__name__} accepts {name}')
        self.assertNotIn('event', TableForm.base_fields)
        self.assertNotIn('location', EventTableForm.base_fields)

    def test_table_form_ignores_event_and_protected_fields_on_post(self):
        author = UserProfileFactory()
        location = LocationFactory(creator=author)
        event = Event.objects.create(name='Weekend', organizer_location=location)
        form = TableForm(
            data={
                'title': 'Catan night',
                'location': location.pk,
                'event': event.pk,
                'min_players': 2,
                'max_players': 4,
                'date': '2026-12-20',
                'time': '20:30',
                'duration': 120,
                'external_players': 99,
                'result_mode': 'ranked',
            },
            location=location,
            user=author.user,
        )
        self.assertTrue(form.is_valid(), form.errors)
        table = form.save(commit=False)
        self.assertIsNone(table.event_id)
        self.assertEqual(table.external_players, 0)
        self.assertIsNone(table.result_mode)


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

    def test_external_player_endpoints_need_a_post(self):
        self.table.external_players = 1
        self.table.save(update_fields=['external_players'])
        for url in (
            reverse('add_external_player', kwargs={'slug': self.table.slug, 'available_seats': 1}),
            reverse('remove_external_player', kwargs={'slug': self.table.slug}),
            reverse('clear_external_players', kwargs={'slug': self.table.slug}),
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 405, url)

        self.table.refresh_from_db()
        self.assertEqual(self.table.external_players, 1)

    def test_external_players_stop_at_the_real_free_seats(self):
        url = reverse('add_external_player', kwargs={'slug': self.table.slug, 'available_seats': 99})
        for _ in range(4):
            self.client.post(url)

        self.table.refresh_from_db()
        self.assertEqual(self.table.external_players, 2)


class CsvNeutralizeTest(SimpleTestCase):
    def test_formulas_get_a_leading_quote(self):
        for value in ('=HYPERLINK("http://x")', '+cmd', '-2+3', '@SUM(A1)', '\t=1',
                      ' =HYPERLINK("http://x")', '\n=1+1', '+1/0', '+'):
            self.assertEqual(neutralize(value), "'" + value, repr(value))

    def test_plain_values_and_numbers_are_left_alone(self):
        for value in ('Mario', '+39 333 123 4567', '-12.5', '   ', '', None, 42):
            self.assertEqual(neutralize(value), value, repr(value))

    def test_safe_writer_neutralizes_writerow_and_writerows(self):
        buf = io.StringIO()
        w = csv_export.writer(buf)
        w.writerow(['=1+1', '+39 333 1234567'])
        w.writerows([[' @SUM(A1)', 'Mario']])

        lines = buf.getvalue().splitlines()
        self.assertEqual(lines[0], "'=1+1,+39 333 1234567")
        self.assertEqual(lines[1], "' @SUM(A1),Mario")


class PushEndpointTest(SimpleTestCase):
    def test_browser_push_services_are_accepted(self):
        for endpoint in ('https://fcm.googleapis.com/fcm/send/abc',
                         'https://updates.push.services.mozilla.com/wpush/v2/abc',
                         'https://web.push.apple.com/abc',
                         'https://wns2-par02p.notify.windows.com/w/?token=abc'):
            self.assertTrue(is_push_service_endpoint(endpoint), endpoint)

    def test_other_hosts_ports_userinfo_and_non_strings_are_refused(self):
        for endpoint in ('http://fcm.googleapis.com/fcm/send/abc',
                         'https://169.254.169.254/latest/meta-data/',
                         'https://evil.com/fcm.googleapis.com',
                         'https://fcm.googleapis.com.evil.com/abc',
                         'https://fcm.googleapis.com:8443/fcm/send/abc',
                         'https://user:pass@fcm.googleapis.com/fcm/send/abc',
                         'not a url', '', None, 123, ['https://fcm.googleapis.com/abc']):
            self.assertFalse(is_push_service_endpoint(endpoint), repr(endpoint))


class PushSubscribeViewTest(TestCase):
    def setUp(self):
        self.profile = UserProfileFactory()
        self.client.force_login(self.profile.user)
        self.url = reverse('push-subscribe')

    def test_disallowed_endpoint_is_rejected_with_400(self):
        body = {'endpoint': 'https://169.254.169.254/latest/meta-data/', 'keys': {'p256dh': 'k', 'auth': 'a'}}
        response = self.client.post(self.url, json.dumps(body), content_type='application/json')

        self.assertEqual(response.status_code, 400)
        self.assertFalse(PushSubscription.objects.exists())

    def test_malformed_payloads_return_400(self):
        for payload in ('not json', '[]', json.dumps({'endpoint': 123, 'keys': {'p256dh': 'k', 'auth': 'a'}}),
                        json.dumps({'endpoint': 'https://fcm.googleapis.com/abc', 'keys': None})):
            response = self.client.post(self.url, payload, content_type='application/json')
            self.assertEqual(response.status_code, 400, payload)

    def test_send_skips_preexisting_disallowed_endpoint(self):
        sub = PushSubscription.objects.create(
            user_profile=self.profile, endpoint='https://169.254.169.254/latest/meta-data/',
            p256dh='k', auth='a')
        with mock.patch('webapp.management.commands.send_push_notifications.webpush') as webpush:
            sent = _send_to_subscription(sub, {'title': 'hi', 'body': 'test', 'url': '/'})

        self.assertFalse(sent)
        webpush.assert_not_called()
        self.assertFalse(PushSubscription.objects.filter(pk=sub.pk).exists())


class AvatarUploadRedirectTest(TestCase):
    def test_external_next_url_is_ignored(self):
        profile = UserProfileFactory()
        self.client.force_login(profile.user)
        expected = reverse('user-profile-detail', args=[profile.slug])

        for bad_next in ('https://evil.com/phish', '//evil.com/phish'):
            response = self.client.get(reverse('upload-avatar'), {'next': bad_next})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response['Location'], expected)


class BggXmlSecurityTest(SimpleTestCase):
    def test_xxe_payload_is_handled_as_unavailable(self):
        xxe_xml = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "pwn">]><items><item>&xxe;</item></items>'
        fake_resp = mock.Mock(status_code=200, content=xxe_xml)

        with mock.patch('webapp.services.bgg.requests.get', return_value=fake_resp):
            with self.assertRaises(BGGCollectionError) as ctx:
                _get_collection({'username': 'test'}, deadline=float('inf'))

        self.assertEqual(ctx.exception.code, BGGCollectionError.UNAVAILABLE)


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
