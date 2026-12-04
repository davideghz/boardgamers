from django.test import TestCase
from django.urls import reverse
from django.utils import translation
from django.utils.translation import pgettext

from webapp.services.ui_personas import seed_ui_personas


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
