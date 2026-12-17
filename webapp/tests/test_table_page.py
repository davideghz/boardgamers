from django.test import TestCase
from django.urls import reverse
from django.utils import translation
from django.utils.translation import pgettext

from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class TablePageTest(TestCase):
    """A table's page is one, at a location or at an event: the state as a status_badge, the
    description through partials/_about.html, the facts on the theme's tokens; the event's table
    adds its event's card, the location's its location's card and «Duplica»."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def page(self, table, persona='manager'):
        self.client.force_login(self.data.profile(persona).user)
        url = (reverse('event_table_detail', args=[table.event.slug, table.slug]) if table.event_id
               else reverse('table-detail', args=[table.slug]))
        response = self.client.get(url)
        self.assertTemplateUsed(response, 'tables/table_detail.html')
        return response

    def test_both_kinds_share_the_page(self):
        with translation.override('it'):
            open_badge = f'>{pgettext("status", "Open")}</span>'
        for key in ('upcoming', 'event'):
            with self.subTest(key):
                html = self.page(self.data.tables[key]).content.decode()
                html = html[html.index('<main'):]  # the page, not base.html's styles
                self.assertIn(open_badge, html)  # status_badge, not a pill written by hand
                for raw in ('bg-green-500', 'bg-orange-500', 'from-indigo-500'):
                    self.assertNotIn(raw, html)
                self.assertIn('rounded-xl bg-brand-gradient', html)  # the facts tiles keep the brand gradient
                self.assertIn('id="table-cta-bar"', html)  # the phone bar steps aside for the card

    def test_what_belongs_to_the_event_or_the_location(self):
        event_table, location_table = self.data.tables['event'], self.data.tables['upcoming']
        html = self.page(event_table).content.decode()
        self.assertIn(f'href="{reverse("event_detail", args=[event_table.event.slug])}"', html)
        self.assertIn(event_table.physical_table.name, html)  # its station, as a location's table
        self.assertNotIn(reverse('table-duplicate', args=[event_table.slug]), html)
        html = self.page(location_table).content.decode()
        self.assertIn(reverse('table-duplicate', args=[location_table.slug]), html)
        self.assertIn(f'href="{reverse("location-detail", args=[location_table.location.slug])}"', html)

    def test_long_description_unfolds_through_about(self):
        table = self.data.tables['event']
        type(table).objects.filter(pk=table.pk).update(description='Lorem ipsum dolor sit amet. ' * 20)
        html = self.page(table).content.decode()
        self.assertIn('aria-controls="table-description"', html)
        self.assertNotIn('table-description-toggle', html)

    def test_untitled_table_does_not_repeat_game_name_and_shows_game_section(self):
        """When title is empty (or matches the game), the page shows the game name once in h1
        with a «Game page» link, and keeps the game's BGG description separate from table notes."""
        table = self.data.tables['fair']
        game = table.game
        orig_title, orig_desc = table.title, game.description
        type(table).objects.filter(pk=table.pk).update(title='')
        type(game).objects.filter(pk=game.pk).update(description='A rich Eurogame about industrial Lancashire.')
        try:
            for persona in ('anonymous', 'player', 'manager'):
                with self.subTest(persona=persona):
                    if persona == 'anonymous':
                        self.client.logout()
                    else:
                        self.client.force_login(self.data.profile(persona).user)
                    url = reverse('event_table_detail', args=[table.event.slug, table.slug])
                    html = self.client.get(url).content.decode()
                    self.assertIn(f'>{game.name}</h1>', html)
                    self.assertNotIn(f'>{game.name}</a>', html)
                    self.assertEqual(html.count(italian('Game page')), 1)
                    self.assertIn(italian('About the game'), html)
                    self.assertIn('A rich Eurogame about industrial Lancashire.', html)
        finally:
            type(table).objects.filter(pk=table.pk).update(title=orig_title)
            type(game).objects.filter(pk=game.pk).update(description=orig_desc)

    def test_game_link_returns_to_its_table_when_visible(self):
        """Opening the game page from a table carries ?from_table= so its back link leads back
        to the table (location or event), unless the table is not visible to the viewer."""
        event_table = self.data.tables['fair']
        location_table = self.data.tables['upcoming']
        game = event_table.game
        orig_loc_game = location_table.game_id
        type(location_table).objects.filter(pk=location_table.pk).update(game=game)
        try:
            for table, expected_url in (
                (location_table, reverse('table-detail', args=[location_table.slug])),
                (event_table, reverse('event_table_detail', args=[event_table.event.slug, event_table.slug])),
            ):
                with self.subTest(table=table.slug):
                    detail_html = self.page(table).content.decode()
                    game_url = f'{reverse("game-detail", args=[game.slug])}?from_table={table.slug}'
                    self.assertIn(f'href="{game_url}"', detail_html)
                    game_html = self.client.get(game_url).content.decode()
                    self.assertIn(f'href="{expected_url}"', game_html)
                    self.assertIn(table.display_title, game_html)

            # A table hidden from anonymous visitors (draft event) must not be leaked via ?from_table=
            orig_status = event_table.event.status
            type(event_table.event).objects.filter(pk=event_table.event_id).update(status='draft')
            try:
                self.client.logout()
                game_html = self.client.get(
                    f'{reverse("game-detail", args=[game.slug])}?from_table={event_table.slug}'
                ).content.decode()
                self.assertNotIn(
                    reverse('event_table_detail', args=[event_table.event.slug, event_table.slug]),
                    game_html,
                )
            finally:
                type(event_table.event).objects.filter(pk=event_table.event_id).update(status=orig_status)
        finally:
            type(location_table).objects.filter(pk=location_table.pk).update(game_id=orig_loc_game)
