import datetime

from django.test import TestCase
from django.urls import reverse

from webapp.factories import UserProfileFactory
from webapp.models import Event, EventDate, EventTableCategory, PlayArea
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class EventProgramFiltersTest(TestCase):
    """The program's filters are chips with a menu at every width (filter_menu_chip, as the
    libraries): each reads its value when on; «Azzera» drops them and keeps the day."""

    def setUp(self):
        self.event = Event.objects.create(
            name="Con", slug="con", creator=UserProfileFactory(), status=Event.PUBLISHED)
        EventDate.objects.create(event=self.event, date=datetime.date(2030, 9, 13))
        self.area = PlayArea.objects.create(event=self.event, name="Cortile")
        PlayArea.objects.create(event=self.event, name="Salone")
        self.category = EventTableCategory.objects.create(event=self.event, name="Wargames")
        EventTableCategory.objects.create(event=self.event, name="Party")
        self.url = reverse('event-program', kwargs={'slug': self.event.slug})

    def test_no_active_filters(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context['active_filter_count'], 0)
        self.assertContains(response, 'popovertarget="filter-area-menu"')
        self.assertContains(response, 'popovertarget="filter-category-menu"')
        self.assertNotContains(response, 'id="program-filters"')  # no more bottom panel
        self.assertNotContains(response, 'id="game-filter-modal"')

    def test_a_single_value_is_no_filter(self):
        PlayArea.objects.exclude(pk=self.area.pk).delete()
        response = self.client.get(self.url)
        self.assertNotContains(response, 'popovertarget="filter-area-menu"')
        self.assertContains(response, 'popovertarget="filter-category-menu"')
        # Chosen through a link, it stays to be removed
        self.assertContains(self.client.get(self.url, {'area': self.area.id}), 'popovertarget="filter-area-menu"')

    def test_active_filters_read_their_value(self):
        response = self.client.get(self.url, {'area': self.area.id, 'category': self.category.id, 'date': '2030-09-13'})
        self.assertEqual(response.context['active_filter_count'], 2)
        html = response.content.decode()
        self.assertIn('</span>Cortile</span>', html)
        self.assertIn('</span>Wargames</span>', html)
        # Each menu's «all» drops just that filter; «Azzera» drops them all, the day stays
        self.assertIn(f'href="?category={self.category.id}&amp;date=2030-09-13"', html)
        self.assertIn('href="?date=2030-09-13"', html)


class EventProgramDemoTest(TestCase):
    """Evento Demo's program has what to filter by and a grid to look at: the shop's two rooms
    and three stations, two categories, four tables."""

    @classmethod
    def setUpTestData(cls):
        cls.demo = seed_ui_personas()
        cls.url = reverse('event-program', kwargs={'slug': cls.demo.event.slug})

    def test_every_audience_gets_the_area_and_category_filters(self):
        for persona in (None, 'player', 'manager'):
            with self.subTest(persona=persona):
                if persona:
                    self.client.force_login(getattr(self.demo, persona).user)
                response = self.client.get(self.url)
                self.assertEqual([name for _id, name in response.context['area_options']],
                                 ['Sala grande', 'Saletta'])
                self.assertEqual([name for _id, name in response.context['category_options']],
                                 ['Per iniziare', 'Torneo'])
                self.assertContains(response, 'popovertarget="filter-area-menu"')
                self.assertContains(response, 'popovertarget="filter-category-menu"')
                self.client.logout()

    def test_the_grid_has_a_column_per_station(self):
        day = self.demo.event.dates.get().date
        grid = self.client.get(self.url, {'date': day.isoformat(), 'view': 'grid'}).context['grid']
        self.assertEqual([(column['label'], column['sub']) for column in grid['columns']],
                         [('Tavolo 1', 'Sala grande'), ('Tavolo 2', 'Sala grande'), ('Tavolo 3', 'Saletta')])
        self.assertEqual([row['time'] for row in grid['rows']], [datetime.time(15, 0), datetime.time(17, 30)])

    def test_a_category_keeps_its_tables(self):
        category = self.demo.event.table_categories.get(name='Torneo')
        response = self.client.get(self.url, {'category': category.id})
        titles = [table.title for day in response.context['agenda_days']
                  for slot in day['slots'] for table in slot['tables']]
        self.assertEqual(titles, ['Torneo di Carcassonne'])

    def test_the_shop_at_the_fair_has_its_own_spaces_and_categories(self):
        """Its stand: two pavilions and three stations of its own, three categories, and a table
        with neither, which the grid puts in «No station»."""
        fair = Event.objects.get(name='Negozio Demo in fiera')
        url = reverse('event-program', kwargs={'slug': fair.slug})
        response = self.client.get(url)
        self.assertEqual([name for _id, name in response.context['area_options']], ['Padiglione A', 'Padiglione B'])
        self.assertEqual([name for _id, name in response.context['category_options']],
                         ['Per famiglie', 'Torneo', 'Dimostrazione'])
        second = fair.dates.order_by('date').last().date
        grid = self.client.get(url, {'date': second.isoformat(), 'view': 'grid'}).context['grid']
        self.assertEqual([column['label'] for column in grid['columns']],
                         ['Stand A1', 'Stand A2', 'Stand B1', italian('No station')])
        self.assertEqual(grid['rows'][1]['cells'][-1][0].title, 'Dixit in prova')
