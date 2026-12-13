import datetime
import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import Event, EventDate, TelegramGroupConfig
from webapp.services.telegram import miniapp_link
from webapp.tests.test_telegram_miniapp_bootstrap import make_table

CHAT_ID = -100123

BOT = dict(TELEGRAM_BOT_USERNAME='board_gamers_bot',
           TELEGRAM_MINIAPP_SHORT_NAME='join',
           TELEGRAM_WEBHOOK_SECRET='test-secret')


@override_settings(**BOT)
class MiniAppLinkTest(TestCase):
    def test_link_carries_the_location_in_startapp(self):
        location = LocationFactory(creator=UserProfileFactory())

        self.assertEqual(
            miniapp_link(location),
            f"https://t.me/board_gamers_bot/join?startapp={location.slug}")

    @override_settings(TELEGRAM_BOT_USERNAME='')
    def test_link_is_empty_when_the_bot_is_not_configured(self):
        location = LocationFactory(creator=UserProfileFactory())

        self.assertEqual(miniapp_link(location), '')


@override_settings(**BOT)
class BotCommandTest(TestCase):
    def setUp(self):
        self.location = LocationFactory(creator=UserProfileFactory())
        self.config = TelegramGroupConfig.objects.create(
            location=self.location, chat_id=CHAT_ID, chat_title='Gruppo')

    def send(self, text, chat_id=CHAT_ID):
        """Post a Telegram update to the webhook, capturing what the bot replies."""
        payload = {'message': {'chat': {'id': chat_id, 'title': 'Gruppo'},
                               'text': text}}
        with patch('webapp.api.telegram_views.send_message') as send:
            response = self.client.post(
                reverse('telegram-webhook'),
                data=json.dumps(payload),
                content_type='application/json',
                headers={'X-Telegram-Bot-Api-Secret-Token': 'test-secret'})
        self.assertEqual(response.status_code, 200)
        return send

    def buttons(self, send):
        markup = send.call_args.kwargs.get('reply_markup') or {}
        return [b for row in markup.get('inline_keyboard', []) for b in row]

    # ── /join ─────────────────────────────────────────────────────────────

    def test_join_posts_a_button_to_this_locations_mini_app(self):
        send = self.send('/join')

        buttons = self.buttons(send)
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0]['url'], miniapp_link(self.location))
        self.assertIn(self.location.name, send.call_args.args[1])

    def test_join_strips_the_bot_suffix_telegram_adds_in_groups(self):
        send = self.send('/join@board_gamers_bot')

        self.assertEqual(self.buttons(send)[0]['url'], miniapp_link(self.location))

    def test_join_in_an_unconfigured_group_explains_itself(self):
        send = self.send('/join', chat_id=-999)

        self.assertEqual(self.buttons(send), [])
        self.assertIn('non è ancora configurato', send.call_args.args[1])

    @override_settings(TELEGRAM_BOT_USERNAME='')
    def test_join_without_a_configured_mini_app_says_so(self):
        send = self.send('/join')

        self.assertEqual(self.buttons(send), [])
        self.assertIn('Mini App non è configurata', send.call_args.args[1])

    # ── /tables ───────────────────────────────────────────────────────────

    def test_tables_leads_with_the_mini_app_button(self):
        make_table(location=self.location, author=UserProfileFactory())

        send = self.send('/tables')

        buttons = self.buttons(send)
        self.assertEqual(buttons[0]['url'], miniapp_link(self.location))

    def test_tables_without_tables_still_offers_the_mini_app(self):
        send = self.send('/tables')

        self.assertIn('Nessun tavolo o evento', send.call_args.args[1])
        self.assertEqual(self.buttons(send)[0]['url'], miniapp_link(self.location))

    def test_tables_offers_creating_one(self):
        make_table(location=self.location, author=UserProfileFactory())

        send = self.send('/tables')

        labels = [b['text'] for b in self.buttons(send)]
        self.assertIn('Crea un tavolo', labels)

    def test_empty_listing_offers_creating_one(self):
        send = self.send('/tables')

        labels = [b['text'] for b in self.buttons(send)]
        self.assertIn('Crea un tavolo', labels)

    def test_tables_shows_only_booking_and_create_buttons(self):
        make_table(location=self.location, author=UserProfileFactory())

        send = self.send('/tables')

        labels = [b['text'] for b in self.buttons(send)]
        self.assertEqual(labels, ['Tavoli ed eventi', 'Crea un tavolo'])
        self.assertEqual(self.buttons(send)[1]['url'].rstrip('/').rsplit('/', 1)[-1],
                         self.location.slug)

    def test_tables_shows_infinite_seats_for_unlimited_tables(self):
        make_table(location=self.location, author=UserProfileFactory(),
                   max_players=4, unlimited_seats=True)

        text = self.send('/tables').call_args.args[1]

        self.assertIn('0/∞', text)
        self.assertNotIn('0/4', text)

    def test_tables_shows_seats_taken_over_max_players(self):
        make_table(location=self.location, author=UserProfileFactory(), max_players=4)

        text = self.send('/tables').call_args.args[1]

        self.assertIn('0/4', text)

    def test_tables_groups_tables_under_one_header_per_day(self):
        author = UserProfileFactory()
        make_table(location=self.location, author=author, title='Primo')
        make_table(location=self.location, author=author, title='Secondo',
                   time=datetime.time(21, 30))

        text = self.send('/tables').call_args.args[1]

        self.assertEqual(text.count('<b>'), 1)
        self.assertLess(text.index('Primo'), text.index('Secondo'))

    def test_tables_escapes_html_in_names(self):
        make_table(location=self.location, author=UserProfileFactory(), title='Tom & Jerry')

        text = self.send('/tables').call_args.args[1]

        self.assertIn('Tom &amp; Jerry', text)

    # ── /tables: the location's events ────────────────────────────────────

    def make_event(self, days_ahead=7, opening_time=datetime.time(21, 0), **kwargs):
        event = Event.objects.create(**{
            'name': 'Game Night', 'organizer_location': self.location, 'status': Event.PUBLISHED,
            'creator': self.location.creator, **kwargs})
        self.add_day(event, days_ahead, opening_time)
        return event

    def add_day(self, event, days_ahead, opening_time=datetime.time(21, 0)):
        return EventDate.objects.create(
            event=event, date=timezone.localdate() + datetime.timedelta(days=days_ahead),
            opening_time=opening_time)

    def lines(self):
        return self.send('/tables').call_args.args[1].split('\n')

    def test_tables_lists_events_and_tables_by_day_and_time(self):
        author = UserProfileFactory()
        make_table(location=self.location, author=author, title='Presto', time=datetime.time(20, 30))
        make_table(location=self.location, author=author, title='Tardi', time=datetime.time(21, 30))
        event = self.make_event()

        lines = self.lines()

        self.assertEqual(len(lines), 4)  # one day: its header and three lines
        self.assertIn('Presto', lines[1])
        self.assertTrue(lines[2].startswith('21:00 · <a href="'))
        self.assertTrue(lines[2].endswith(f'/events/{event.slug}/">Game Night</a>'))
        self.assertIn('Tardi', lines[3])

    def test_an_event_alone_is_listed_without_a_link_preview(self):
        self.make_event()

        send = self.send('/tables')

        self.assertIn('Game Night', send.call_args.args[1])
        self.assertIs(send.call_args.kwargs['link_preview'], False)

    def test_an_events_tables_are_counted_not_listed(self):
        event = self.make_event()
        make_table(event=event, author=UserProfileFactory(), title='Wingspan')
        self.assertTrue(self.lines()[1].endswith('</a> · 1 tavolo'))

        make_table(event=event, author=UserProfileFactory(), title='Cascadia')
        lines = self.lines()
        self.assertTrue(lines[1].endswith('</a> · 2 tavoli'))
        self.assertEqual(len(lines), 2)

    def test_tables_not_open_to_the_public_are_not_counted(self):
        event = self.make_event(table_booking_enabled=False)
        make_table(event=event, author=UserProfileFactory())

        self.assertTrue(self.lines()[1].endswith('</a>'))

    def test_an_event_of_more_days_is_on_its_next_one_only(self):
        event = self.make_event(days_ahead=-1)
        self.add_day(event, 3, datetime.time(15, 0))
        self.add_day(event, 4)

        lines = self.lines()

        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith('15:00 · '))

    def test_an_event_without_an_opening_time_has_no_hour(self):
        self.make_event(opening_time=None)

        self.assertTrue(self.lines()[1].startswith('<a href='))

    def test_events_hosted_here_are_listed_others_and_drafts_are_not(self):
        elsewhere = LocationFactory(creator=UserProfileFactory())
        self.make_event(name='Ospite', organizer_location=elsewhere, venue_location=self.location)
        self.make_event(name='Altrove', organizer_location=elsewhere)
        self.make_event(name='Bozza', status=Event.DRAFT)

        text = self.send('/tables').call_args.args[1]

        self.assertIn('Ospite', text)
        self.assertNotIn('Altrove', text)
        self.assertNotIn('Bozza', text)

    def test_the_limit_covers_tables_and_events_together(self):
        for day in range(1, 7):
            make_table(location=self.location, author=UserProfileFactory(), days_ahead=day)
            self.make_event(days_ahead=day, name=f'Evento {day}')

        lines = self.lines()

        self.assertEqual(sum(' · ' in line for line in lines), 10)

    def test_event_names_are_escaped(self):
        self.make_event(name='Dungeons & <Dragons>')

        self.assertIn('Dungeons &amp; &lt;Dragons&gt;', self.lines()[1])

    def test_inactive_config_is_ignored(self):
        self.config.active = False
        self.config.save()

        send = self.send('/join')

        self.assertIn('non è ancora configurato', send.call_args.args[1])

    # ── Dispatch ──────────────────────────────────────────────────────────

    def test_unknown_command_is_ignored(self):
        send = self.send('/somethingelse')

        send.assert_not_called()

    def test_plain_chatter_is_ignored(self):
        send = self.send('ci vediamo giovedì')

        send.assert_not_called()

    def test_setup_escapes_location_name_in_html_reply(self):
        self.location.name = 'Dungeons & <Dragons>'
        self.location.save(update_fields=['name'])
        from datetime import timedelta
        from django.utils import timezone
        from webapp.models import TelegramSetupToken
        token = TelegramSetupToken.objects.create(
            location=self.location, token='tok-escape',
            expires_at=timezone.now() + timedelta(hours=1),
        )

        send = self.send(f'/setup {token.token}')

        text = send.call_args.args[1]
        self.assertIn('<b>Dungeons &amp; &lt;Dragons&gt;</b>', text)
        self.assertNotIn('<Dragons>', text)


@override_settings(**BOT)
class ManagePageLinkTest(TestCase):
    """The link is only useful if a manager can find and copy it."""

    def setUp(self):
        self.owner = UserProfileFactory()
        self.location = LocationFactory(creator=self.owner)

    def test_manager_sees_the_booking_link(self):
        self.client.force_login(self.owner.user)

        response = self.client.get(
            reverse('location-manage-telegram', kwargs={'slug': self.location.slug}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, miniapp_link(self.location))

    @override_settings(TELEGRAM_BOT_USERNAME='')
    def test_link_section_is_hidden_when_the_bot_is_not_configured(self):
        self.client.force_login(self.owner.user)

        response = self.client.get(
            reverse('location-manage-telegram', kwargs={'slug': self.location.slug}))

        self.assertNotContains(response, 'startapp=')


class WebhookSecretTest(TestCase):
    def post(self, secret=None):
        headers = {'X-Telegram-Bot-Api-Secret-Token': secret} if secret is not None else {}
        return self.client.post(reverse('telegram-webhook'), data='{}',
                                content_type='application/json', headers=headers)

    @override_settings(TELEGRAM_WEBHOOK_SECRET='test-secret')
    def test_wrong_or_missing_secret_is_refused(self):
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(self.post('nope').status_code, 403)
        self.assertEqual(self.post('test-secret').status_code, 200)

    @override_settings(TELEGRAM_WEBHOOK_SECRET='')
    def test_everything_is_refused_without_a_configured_secret(self):
        self.assertEqual(self.post('').status_code, 403)
