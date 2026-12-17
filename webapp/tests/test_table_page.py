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
                self.assertIn(open_badge, html)  # status_badge, not a pill written by hand
                for raw in ('bg-green-500', 'bg-orange-500', 'from-indigo-500'):
                    self.assertNotIn(raw, html)
                # No cover of its own nor a game with one: the banner's brand gradient, no facts tiles
                self.assertIn('rounded-2xl px-6 lg:px-10 pt-10 lg:pt-14 pb-7 lg:pb-9 bg-brand-gradient', html)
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

    def test_the_game_box_is_shown_whole_on_its_blurred_cover(self):
        table = self.data.tables['upcoming']
        Table.objects.filter(pk=table.pk).update(custom_cover='table-covers/box.jpg')
        table.refresh_from_db()
        hero = self.hero(table)
        self.assertEqual(hero.count(f'src="{table.own_cover_url}"'), 2)  # the blurred ground and the box
        self.assertIn('blur-2xl', hero)
        self.assertIn('md:bg-slate-900', hero)  # a tablet already gets the dark banner
        self.assertNotIn('grayscale', hero)
        self.assertNotIn('bg-brand-gradient', hero)
        # On the phones' light card the lines are read, not skimmed: not the muted grey
        self.assertIn('text-content-soft md:text-slate-200', hero)
        self.assertNotIn('text-content-muted', hero[hero.index('<h1'):])

    def test_the_free_seats_stand_out(self):
        table = self.data.tables['upcoming']
        hero = self.hero(table, persona=None)
        self.assertIn('font-bold bg-success-soft text-success', hero)  # a pill, read on the dark blue too
        html = self.page(table, persona=None).content.decode()
        card = html[html.index('id="table-cta-card"'):]
        self.assertIn('text-sm font-bold text-success', card)

    def test_one_seat_and_one_player_are_singular(self):
        table = self.data.tables['upcoming']
        players = Player.objects.filter(table=table)
        taken = players.count() + table.external_players
        Table.objects.filter(pk=table.pk).update(max_players=taken + 1)
        html = self.page(table, persona=None).content.decode()
        self.assertIn('1 posto disponibile', html)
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
            self.assertIn(f'>{pgettext("status", "Closed")}</span>', hero)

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
