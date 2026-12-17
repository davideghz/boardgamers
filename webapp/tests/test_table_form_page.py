import datetime
import io
import json
import urllib.parse
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from webapp.api.serializers import TableSerializer
from webapp.api.telegram_views import _table_label
from webapp.emails import send_email_notification_new_player
from webapp.factories import GameFactory, LocationFactory, UserProfileFactory
from webapp.management.commands.send_push_notifications import _build_payload
from webapp.models import EventTableCategory, LocationGame, Notification, NotificationType, PhysicalTable, Table
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class TableFormPageTest(TestCase):
    """A table's form is one, at a location or at an event: game comes first so its choice
    cascades into title default, duration and players; custom title stays folded on a fresh create
    and open on edit."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def page(self, url, persona='manager'):
        self.client.force_login(self.data.profile(persona).user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tables/table_add_or_edit.html')
        return response

    def assert_order(self, html, *markers):
        positions = [html.index(marker) for marker in markers]
        self.assertEqual(positions, sorted(positions))

    def test_event_table(self):
        event, table = self.data.event, self.data.tables['event']
        EventTableCategory.objects.get_or_create(event=event, name='Per famiglie')
        # Member is in the event's table staff and may create event tables
        response = self.page(reverse('event-table-create', args=[event.slug]), persona='member')
        html = response.content.decode()
        self.assertIn('<select name="date"', html)  # one of the event's days
        self.assertIn('name="category"', html)
        self.assertIn('name="duration"', html)
        self.assert_order(
            html, 'name="game"', 'name="title"', 'name="date"', 'name="duration"',
            'name="min_players"', 'name="description"',
        )
        self.assertIn('id="title-toggle"', html)
        self.assertIn('aria-expanded="false"', html)
        self.assertIn(f'href="{reverse("event_detail", args=[event.slug])}"', html)  # back and «Annulla»

        response = self.page(reverse('event-table-update', args=[event.slug, table.slug]))
        html = response.content.decode()
        self.assertNotIn('id="title-toggle"', html)
        self.assertIn(f'href="{reverse("event_table_detail", args=[event.slug, table.slug])}"', html)
        self.assertIn(italian('Delete table'), html)

    def test_location_table(self):
        negozio, table = self.data.negozio, self.data.tables['upcoming']
        # Player may create tables at an open location
        response = self.page(reverse('location-table-create', args=[negozio.slug]), persona='player')
        html = response.content.decode()
        self.assertIn('name="duration"', html)  # it counts for the overlaps at a station
        self.assertNotIn('name="category"', html)
        self.assertNotIn('<select name="date"', html)
        self.assert_order(
            html, 'name="game"', 'name="title"', 'name="date"', 'name="duration"',
            'name="min_players"', 'name="description"',
        )
        self.assertIn('id="title-toggle"', html)
        self.assertIn(f'href="{reverse("location-detail", args=[negozio.slug])}"', html)

        response = self.page(reverse('location-table-update', args=[negozio.slug, table.slug]))
        html = response.content.decode()
        self.assertNotIn('id="title-toggle"', html)
        self.assertIn(f'href="{reverse("table-detail", args=[table.slug])}"', html)

        response = self.client.post(reverse('location-table-update', args=[negozio.slug, table.slug]), {
            'location': negozio.pk, 'date': table.date.isoformat(), 'time': '21:00', 'duration': 180,
            'min_players': 2, 'max_players': 5, 'links-TOTAL_FORMS': 0, 'links-INITIAL_FORMS': 0,
        })
        self.assertEqual(response.status_code, 302)
        table.refresh_from_db()
        self.assertEqual(table.duration, 180)

    def test_title_and_description_are_optional_at_a_location_too(self):
        """Without a title a table is named after its game, else «Game TBD» (Table.display_title):
        on its page, in its form, in the lists."""
        negozio, table = self.data.negozio, self.data.tables['upcoming']
        html = self.page(reverse('location-table-create', args=[negozio.slug])).content.decode()
        self.assertIn(
            f'{italian("Title")} <span class="font-normal text-content-muted">({italian("optional")})</span>', html)
        response = self.client.post(reverse('location-table-update', args=[negozio.slug, table.slug]), {
            'location': negozio.pk, 'title': '', 'description': '', 'date': table.date.isoformat(),
            'time': '21:00', 'min_players': 2, 'max_players': 5, 'links-TOTAL_FORMS': 0, 'links-INITIAL_FORMS': 0,
        })
        self.assertEqual(response.status_code, 302)
        table.refresh_from_db()
        self.assertEqual((table.title, table.description), ('', ''))
        self.assertEqual(str(table), italian('Game TBD'))
        page = self.client.get(reverse('table-detail', args=[table.slug])).content.decode()
        self.assertIn(f'>{italian("Game TBD")}</h1>', page)

        game = self.data.tables['fair'].game
        type(table).objects.filter(pk=table.pk).update(game=game)
        page = self.client.get(reverse('table-detail', args=[table.slug])).content.decode()
        self.assertIn(f'>{game.name}</h1>', page)

    def test_failed_create_post_preserves_selected_game_and_opens_typed_title(self):
        negozio = self.data.negozio
        game = self.data.tables['fair'].game
        self.client.force_login(self.data.player.user)
        response = self.client.post(reverse('location-table-create', args=[negozio.slug]), {
            'location': negozio.pk,
            'game': game.pk,
            'title': 'Partita introduttiva',
            'date': (timezone.localdate() + datetime.timedelta(days=5)).isoformat(),
            'time': '21:00',
            'duration': 120,
            'min_players': 5,
            'max_players': 2,  # invalid: max < min
            'links-TOTAL_FORMS': 0,
            'links-INITIAL_FORMS': 0,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['selected_game'], game)
        self.assertTrue(response.context['title_section_open'])
        self.assertFalse(response.context['duration_touched'])
        html = response.content.decode()
        self.assertIn(f'value="{game.pk}"', html)
        self.assertIn(game.name, html)

        # A hand-typed duration survives a validation error so changing game won't overwrite it
        response_custom = self.client.post(reverse('location-table-create', args=[negozio.slug]), {
            'location': negozio.pk,
            'game': game.pk,
            'date': (timezone.localdate() + datetime.timedelta(days=5)).isoformat(),
            'time': '21:00',
            'duration': 180,
            'duration_touched': '1',
            'min_players': 5,
            'max_players': 2,
            'links-TOTAL_FORMS': 0,
            'links-INITIAL_FORMS': 0,
        })
        self.assertEqual(response_custom.status_code, 200)
        self.assertTrue(response_custom.context['duration_touched'])
        self.assertIn('var durationTouched = true;', response_custom.content.decode())

    def test_zero_players_is_rejected_on_limited_tables(self):
        negozio = self.data.negozio
        self.client.force_login(self.data.player.user)
        response = self.client.post(reverse('location-table-create', args=[negozio.slug]), {
            'location': negozio.pk,
            'date': (timezone.localdate() + datetime.timedelta(days=5)).isoformat(),
            'time': '21:00',
            'duration': 120,
            'min_players': 4,
            'max_players': 0,
            'links-TOTAL_FORMS': 0,
            'links-INITIAL_FORMS': 0,
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('max_players', response.context['form'].errors)

    def test_library_games_passed_to_bgg_modal_respecting_visibility(self):
        negozio = self.data.negozio
        game = GameFactory(name='Terraforming Mars', min_playtime=90, max_playtime=120)
        LocationGame.objects.get_or_create(location=negozio, game=game)

        # Public library: player sees the venue's games in the modal
        response = self.page(reverse('location-table-create', args=[negozio.slug]), persona='player')
        ids = {g['id'] for g in response.context['library_games']}
        self.assertIn(game.pk, ids)
        matched = next(g for g in response.context['library_games'] if g['id'] == game.pk)
        self.assertEqual((matched['min_playtime'], matched['max_playtime']), (90, 120))

        # Private library: player does not see it, manager still does
        type(negozio).objects.filter(pk=negozio.pk).update(enable_public_games=False, enable_game_loans=False)
        try:
            player_resp = self.page(reverse('location-table-create', args=[negozio.slug]), persona='player')
            self.assertEqual(player_resp.context['library_games'], [])
            manager_resp = self.page(reverse('location-table-create', args=[negozio.slug]), persona='manager')
            self.assertIn(game.pk, {g['id'] for g in manager_resp.context['library_games']})
        finally:
            type(negozio).objects.filter(pk=negozio.pk).update(enable_public_games=True)

    def test_duplicating_keeps_its_own_dates_and_uses_display_title(self):
        table = self.data.tables['upcoming']
        game = self.data.tables['fair'].game
        orig_title, orig_game_id = table.title, table.game_id
        type(table).objects.filter(pk=table.pk).update(title='', game=game)
        try:
            html = self.page(reverse('table-duplicate', args=[table.slug])).content.decode()
            self.assertIn(italian('Duplicate table'), html)
            self.assertNotIn('name="duration"', html)  # the copies keep the source's
            self.assertIn(game.name, html)
        finally:
            type(table).objects.filter(pk=table.pk).update(title=orig_title, game_id=orig_game_id)


class UntitledTableDisplayTitleTest(TestCase):
    """When a table is created with an empty title, every downstream consumer (calendar, SEO,
    emails, push notifications, API widget, Telegram, station assignment) falls back to
    Table.display_title instead of emitting an empty string."""

    def setUp(self):
        self.owner = UserProfileFactory()
        self.player = UserProfileFactory()
        self.location = LocationFactory(creator=self.owner, address='Via Roma 1, Milano')
        self.game = GameFactory(name='Brass: Birmingham', min_players=2, max_players=4)
        self.date = timezone.localdate() + datetime.timedelta(days=4)
        self.with_game = Table.objects.create(
            title='', description='', game=self.game, location=self.location,
            author=self.owner, date=self.date, time=datetime.time(21, 0),
        )
        self.without_game = Table.objects.create(
            title='', description='', game=None, location=self.location,
            author=self.owner, date=self.date, time=datetime.time(21, 0),
        )
        self.custom_title = Table.objects.create(
            title='Tavolo in fiera', description='', game=self.game, location=self.location,
            author=self.owner, date=self.date, time=datetime.time(21, 0),
        )
        self.title_containing_game = Table.objects.create(
            title='Brass: Birmingham per principianti', description='', game=self.game, location=self.location,
            author=self.owner, date=self.date, time=datetime.time(21, 0),
        )

    def test_calendar_meta_and_structured_data(self):
        date_str = self.date.strftime('%d/%m/%Y')
        for table, expected_single, expected_meta in (
            (self.with_game, 'Brass: Birmingham', f'Brass: Birmingham – {date_str}'),
            (self.without_game, italian('Game TBD'), f'{italian("Game TBD")} – {date_str}'),
            (self.custom_title, 'Tavolo in fiera (Brass: Birmingham)', f'Tavolo in fiera – Brass: Birmingham – {date_str}'),
            (self.title_containing_game, 'Brass: Birmingham per principianti', f'Brass: Birmingham per principianti – {date_str}'),
        ):
            with self.subTest(expected=expected_single):
                parsed = urllib.parse.parse_qs(urllib.parse.urlparse(table.google_calendar_url).query)
                self.assertEqual(parsed['text'], [expected_single])
                self.assertEqual(str(table.get_meta_title()), expected_meta)
                self.assertEqual(table.structured_data()['name'], expected_single)

    def test_serializer_and_telegram_label(self):
        self.assertEqual(TableSerializer(self.with_game).data['title'], 'Brass: Birmingham')
        self.assertEqual(TableSerializer(self.without_game).data['title'], italian('Game TBD'))
        self.assertIn('Brass: Birmingham', _table_label(self.with_game))
        self.assertIn(italian('Game TBD'), _table_label(self.without_game))
        self.assertIn('Tavolo in fiera (Brass: Birmingham)', _table_label(self.custom_title))
        self.assertNotIn('(Brass: Birmingham)', _table_label(self.title_containing_game))

    @override_settings(AWS_SES_REGION_NAME='eu', AWS_SES_ACCESS_KEY_ID='key', AWS_SES_SECRET_ACCESS_KEY='secret')
    def test_push_and_emails_use_display_title(self):
        for ntype in (NotificationType.NEW_TABLE, NotificationType.NEW_PLAYER, NotificationType.TABLES_ADDED):
            notif = Notification.objects.create(
                recipient=self.player, table=self.with_game, location=self.location,
                notification_type=ntype, message='10/12/2026',
            )
            self.assertIn('Brass: Birmingham', _build_payload(notif)['body'])

        mail.outbox.clear()
        send_email_notification_new_player(self.owner, self.with_game, self.player)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Brass: Birmingham', mail.outbox[0].body)

        client = mock.Mock()
        client.send_bulk_email.return_value = {'BulkEmailEntryResults': []}
        with mock.patch('webapp.management.commands.send_queued_notifications.boto3.client', return_value=client):
            call_command('send_queued_notifications', stdout=io.StringIO())
        payloads = [
            json.loads(entry['ReplacementEmailContent']['ReplacementTemplate']['ReplacementTemplateData'])
            for call in client.send_bulk_email.call_args_list
            for entry in call.kwargs['BulkEmailEntries']
        ]
        self.assertTrue(payloads)
        for data in payloads:
            self.assertEqual(data['title'], 'Brass: Birmingham')

    def test_station_assignment_shows_display_title_without_duplicating_game(self):
        PhysicalTable.objects.create(location=self.location, name='Tavolo 1')
        self.client.force_login(self.owner.user)
        response = self.client.get(reverse('location-manage-station-assignment', args=[self.location.slug]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        row_start = html.index(f'id="table-{self.with_game.pk}"')
        row_html = html[row_start:html.index('</li>', row_start)]
        self.assertEqual(row_html.count('Brass: Birmingham'), 1)
        self.assertIn(italian('Game TBD'), html)
