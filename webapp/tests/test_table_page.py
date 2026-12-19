from django.test import TestCase
from django.urls import reverse
from django.utils import translation
from django.utils.translation import pgettext

from webapp.models import Player, Table
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class TablePageTest(TestCase):
    """A table's page is one, at a location or at an event: the banner of an event's page
    (partials/_hero.html) with the state as a status_badge, the facts and the call to join; the
    description through partials/_about.html; the event's table adds its event's card, the
    location's its location's card and «Duplica»."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def page(self, table, persona='manager'):
        if persona:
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
                self.assertNotIn(open_badge, self.banner(html))  # the usual state goes unsaid
                for raw in ('bg-green-500', 'bg-orange-500', 'from-indigo-500'):
                    self.assertNotIn(raw, html)
                # No cover of its own nor a game with one: the banner's brand gradient, no facts tiles
                self.assertIn('bg-brand-gradient"', self.banner(html))
                self.assertNotIn('rounded-xl bg-brand-gradient', html)
                self.assertIn('id="table-hero-action" class="hidden md:flex', html)  # from md up
                self.assertIn('id="table-cta-bar"', html)  # the phones' call, from the first screen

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

    @staticmethod
    def banner(html):
        """The banner, the page's first section."""
        page = html[html.index('<main'):]
        return page[:page.index('</section>')]

    def hero(self, table, persona='manager'):
        return self.banner(self.page(table, persona).content.decode())

    def test_its_own_cover_is_the_banner_whole_on_top(self):
        """A cover of its own is a banner: whole in a wide frame over its blurred copy, a tap opens it
        full size, and the title goes under it, never over the image."""
        table = self.data.tables['upcoming']
        Table.objects.filter(pk=table.pk).update(custom_cover='table-covers/box.jpg')
        table.refresh_from_db()
        hero = self.hero(table)
        self.assertEqual(hero.count(f'src="{table.own_cover_url}"'), 3)  # blurred, whole, full size
        self.assertIn('object-contain', hero)
        self.assertIn('blur-2xl', hero)
        self.assertIn('<dialog id="hero-art"', hero)
        self.assertNotIn('grayscale', hero)
        self.assertIn('leading-tight text-content md:text-4xl', hero)  # the title on light, under it

    def test_named_after_game_keeps_a_link_without_repeating_the_title(self):
        table = Table.objects.get(title='Tavolo in fiera')
        for title in ('', str(table.game), str(table.game).upper()):
            Table.objects.filter(pk=table.pk).update(title=title)
            html = self.page(table).content.decode()
            hero = self.banner(html)
            # The game's page at the end of «Sul gioco», under the banner
            about = html[html.index(italian('About the game')):]
            self.assertIn(italian('Game page'), about)
            self.assertIn(f'{reverse("game-detail", args=[table.game.slug])}?from_table={table.slug}', about)
            self.assertEqual(hero.lower().count(f'>{str(table.game).lower()}<'), 1)

    def test_the_free_seats_stand_out(self):
        table = self.data.tables['upcoming']
        hero = self.hero(table, persona=None)
        self.assertIn('gap-1.5 text-sm font-bold text-success', hero)  # the seats, under the band
        html = self.page(table, persona=None).content.decode()
        card = html[html.index('id="table-cta-card"'):]
        self.assertIn('text-sm font-bold text-success', card)

    def test_one_seat_and_one_player_are_singular(self):
        table = self.data.tables['upcoming']
        players = Player.objects.filter(table=table)
        taken = players.count() + table.external_players
        Table.objects.filter(pk=table.pk).update(max_players=taken + 1)
        html = self.page(table, persona=None).content.decode()
        self.assertIn(f'1 posto libero su {taken + 1}', html)
        self.assertNotIn('1 posti', html)
        Table.objects.filter(pk=table.pk).update(unlimited_seats=True)
        players.exclude(pk=players.first().pk).delete()
        Table.objects.filter(pk=table.pk).update(external_players=0)
        html = self.page(table, persona=None).content.decode()
        self.assertIn('1 giocatore', html)
        self.assertNotIn('1 giocatori', html)

    def test_a_closed_table_is_grey_with_nothing_to_join(self):
        table = self.data.tables['past']
        Table.objects.filter(pk=table.pk).update(status=Table.CLOSED, custom_cover='table-covers/box.jpg')
        hero = self.hero(table, persona=None)
        self.assertIn('grayscale', hero)
        self.assertNotIn(italian('Login to join table'), hero)
        with translation.override('it'):
            self.assertIn(pgettext('status', 'Past'), hero)  # its day is over, closed or not
            upcoming = self.data.tables['upcoming']
            Table.objects.filter(pk=upcoming.pk).update(status=Table.CLOSED)
            self.assertIn(pgettext('status', 'Closed'), self.hero(upcoming, persona=None))

    def test_the_banner_calls_to_join_as_the_side_column(self):
        table = self.data.tables['upcoming']
        self.assertIn(italian('Login to join table'), self.hero(table, persona=None))
        self.assertIn(italian('Join this table'), self.hero(table, persona='newcomer'))
        hero = self.hero(table, persona='player')  # plays it: «Ci sei», «Lascia il tavolo» on phones
        self.assertIn(italian("You're in"), hero)
        self.assertIn('leave-table-dialog', hero)
        self.assertNotIn(italian('Join this table'), hero)

    def test_members_only_leaves_the_banner_to_the_side_column(self):
        table = self.data.tables['members']
        html = self.page(table, persona='newcomer').content.decode()
        self.assertNotIn(italian('Join this table'), self.banner(html))
        self.assertIn('id="table-cta-card"', html)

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
