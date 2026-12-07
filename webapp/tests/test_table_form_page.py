from django.test import TestCase
from django.urls import reverse

from webapp.models import EventTableCategory
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class TableFormPageTest(TestCase):
    """A table's form is one, at a location or at an event: the same sections in the same order,
    the duration in both; the event's adds its days to pick from and its categories, the location's
    duplicates."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def page(self, url):
        self.client.force_login(self.data.manager.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tables/table_add_or_edit.html')
        return response.content.decode()

    def assert_order(self, html, *markers):
        positions = [html.index(marker) for marker in markers]
        self.assertEqual(positions, sorted(positions))

    def test_event_table(self):
        event, table = self.data.event, self.data.tables['event']
        EventTableCategory.objects.get_or_create(event=event, name='Per famiglie')
        html = self.page(reverse('event-table-create', args=[event.slug]))
        self.assertIn('<select name="date"', html)  # one of the event's days
        self.assertIn('name="category"', html)
        self.assertIn('name="duration"', html)
        self.assert_order(html, 'name="date"', 'name="duration"', 'name="title"', 'name="description"')
        self.assertIn(f'href="{reverse("event_detail", args=[event.slug])}"', html)  # back and «Annulla»

        html = self.page(reverse('event-table-update', args=[event.slug, table.slug]))
        self.assertIn(f'href="{reverse("event_table_detail", args=[event.slug, table.slug])}"', html)
        self.assertIn(italian('Delete table'), html)

    def test_location_table(self):
        negozio, table = self.data.negozio, self.data.tables['upcoming']
        html = self.page(reverse('location-table-create', args=[negozio.slug]))
        self.assertIn('name="duration"', html)  # it counts for the overlaps at a station
        self.assertNotIn('name="category"', html)
        self.assertNotIn('<select name="date"', html)
        self.assert_order(html, 'name="date"', 'name="duration"', 'name="title"', 'name="description"')

        html = self.page(reverse('location-table-update', args=[negozio.slug, table.slug]))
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
        html = self.page(reverse('location-table-create', args=[negozio.slug]))
        self.assertIn(f'{italian("Title")} <span class="font-normal text-content-muted">({italian("optional")})</span>', html)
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

    def test_duplicating_keeps_its_own_dates(self):
        table = self.data.tables['upcoming']
        html = self.page(reverse('table-duplicate', args=[table.slug]))
        self.assertIn(italian('Duplicate table'), html)
        self.assertNotIn('name="duration"', html)  # the copies keep the source's
