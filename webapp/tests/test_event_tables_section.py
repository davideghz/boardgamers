from datetime import time

from django.test import TestCase
from django.urls import reverse

from webapp.models import Event, Player, Table
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian
from webapp.views.event_views import EVENT_PAGE_TABLES


class EventTablesSectionTest(TestCase):
    """With tables open to the public, the event page lists them: the tables of a day as the
    compact rows of My activities (appointment_row), the viewer's marked «You're in», and «Only my
    tables» instead of the old «Your tables»."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.event = cls.data.event  # one day at the Negozio; the player is at «Tavolo dell'evento»
        cls.day = cls.event.dates.get().date

    def page(self, persona=None, event=None, **params):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get((event or self.event).get_absolute_url(), params)

    def section(self, response):
        html = response.content.decode()
        start = html.index('id="event-tables"')
        return html[start:html.index('</section>', start)]

    def table(self, title, at=time(15, 0), day=None, event=None):
        event = event or self.event
        return Table.objects.create(title=title, author=self.data.manager, event=event,
                                    date=day or self.day, time=at)

    def test_the_tables_are_on_the_page(self):
        response = self.page()
        section = self.section(response)
        self.assertIn("Tavolo dell&#x27;evento", section)
        self.assertNotIn(italian("You're in"), section)
        # No button in the header any more, and no «Your tables»
        self.assertNotIn(italian('Bookable tables'), response.content.decode())
        self.assertNotIn(italian('Your tables'), response.content.decode())

    def test_rows_as_the_activities(self):
        """The rows of My activities, without the event and its venue, which go without saying;
        the table's category in the second line."""
        table = self.table('Categorized table', at=time(18, 0))
        table.category = self.event.table_categories.get_or_create(name='Torneo')[0]
        table.save(update_fields=['category'])
        section = self.section(self.page())
        self.assertIn(italian('Table'), section)  # the type, as in every row
        self.assertNotIn(self.event.name, section)
        self.assertNotIn(self.event.venue_label, section)
        self.assertIn('Torneo', section)

    def test_the_viewers_tables_say_so(self):
        section = self.section(self.page('player'))
        self.assertIn(italian("You're in"), section)
        self.assertIn(italian('Only my tables'), section)
        self.assertNotIn(italian('Only my tables'), self.section(self.page('newcomer')))

    def test_only_my_tables(self):
        self.table('Another table', at=time(18, 0))
        everything = self.section(self.page('player'))
        self.assertIn('Another table', everything)
        mine = self.section(self.page('player', tables='mine'))
        self.assertNotIn('Another table', mine)
        self.assertIn("Tavolo dell&#x27;evento", mine)
        self.assertIn('aria-current="true"', mine)

    def test_overlapping_tables_are_marked(self):
        clash = self.table('Clashing table', at=time(15, 30))
        Player.objects.create(table=clash, user_profile=self.data.player)
        section = self.section(self.page('player'))
        self.assertIn(italian('Some of your tables overlap in time.'), section)
        self.assertEqual(section.count(f'</span>{italian("Overlaps")}'), 2)  # the rows' note

    def test_the_first_tables_then_the_program(self):
        for n in range(EVENT_PAGE_TABLES + 1):
            self.table(f'Extra {n}', at=time(16, 0))
        response = self.page()
        self.assertEqual(len(response.context['tables_shown']), EVENT_PAGE_TABLES)
        self.assertEqual(response.context['tables_more'],
                         Table.objects.filter(event=self.event).count() - EVENT_PAGE_TABLES)
        self.assertIn(f'href="{reverse("event-program", args=[self.event.slug])}?date={self.day:%Y-%m-%d}"',
                      self.section(response))

    def test_more_days_pick_one(self):
        fair = Event.objects.get(name='Negozio Demo in fiera')  # two days, tables open to the public
        first, second = sorted(d.date for d in fair.dates.all())
        self.table('Second day table', day=second, event=fair)
        self.assertNotIn('Second day table', self.section(self.page(event=fair)))
        section = self.section(self.page(event=fair, day=second.isoformat()))
        self.assertIn('Second day table', section)
        response = self.client.get(fair.get_absolute_url(), {'day': second.isoformat()})
        self.assertEqual(response.context['hero_day'].date, second)
        Event.objects.filter(pk=fair.pk).update(show_participants=False)
        self.assertNotIn('hero_expected', self.client.get(fair.get_absolute_url()).context)
        self.assertIn(f'?day={first:%Y-%m-%d}', section)

    def test_who_may_create_a_table_gets_the_button(self):
        create = reverse('event-table-create', args=[self.event.slug])
        self.assertIn(create, self.section(self.page('manager')))
        self.assertNotIn(create, self.section(self.page('newcomer')))
        self.assertNotIn(create, self.section(self.page()))


class TableCoverTest(TestCase):
    """No placeholder artwork, with or without a game."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_a_game_without_an_image(self):
        table = Table.objects.get(title='Tavolo in fiera')  # the demo's Catan has no image
        self.assertFalse(table.game.image)
        url = reverse('event_table_detail', args=[table.event.slug, table.slug])
        response = self.client.get(url)
        self.assertNotContains(response, italian('Game TBD'))
        self.assertNotContains(response, f'src="{table.cover_url}"')
        self.assertContains(response, 'bg-brand-gradient')
        section = self.client.get(table.event.get_absolute_url()).content.decode()
        section = section.split('id="event-tables"', 1)[1].split("</section>", 1)[0]
        self.assertIn(str(table.game), section)
        self.assertNotIn(f'src="{table.cover_url}"', section)

    def test_a_table_without_a_game(self):
        table = Table.objects.get(title='Tavolo in fiera')
        Table.objects.filter(pk=table.pk).update(game=None)
        url = reverse('event_table_detail', args=[table.event.slug, table.slug])
        self.assertContains(self.client.get(url), italian('Game TBD'))
