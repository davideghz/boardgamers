from django.template import Context, Template
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils.translation import override, pgettext

from webapp.models import Event
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class EventPagePlacesTest(TestCase):
    """The event page says who organizes it on top of the header and where it takes place under the
    dates; the side column has «Dove» and «Organizzato da». Cards and rows read the same place line."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.night = cls.data.night  # at the Associazione, its organizer
        cls.fair = Event.objects.get(name='Associazione Demo in fiera')  # at an unregistered venue

    def page(self, event):
        return self.client.get(event.get_absolute_url()).content.decode()

    def hero(self, html):
        start = html.index('<h1')  # the hero, or the head under a festival's band
        return html[start:html.index('</section>', start)]

    def test_at_the_organizing_location(self):
        html = self.page(self.night)
        organizer = reverse('location-detail', args=[self.data.associazione.slug])
        # Beside the date block, the organizer (a link) after the pin, its address under it
        hero = self.hero(html)
        self.assertIn(f'href="{organizer}" class="hover:underline">Associazione Demo', hero)
        self.assertIn('Via Demo 1, Milano', hero)
        with override('it'):
            at_location = pgettext('event venue', 'At the organizing location')
        self.assertIn(at_location, html)
        self.assertIn(italian('Organized by'), html)
        # The two-column box of the main column is gone
        self.assertNotIn(italian('Organizing location'), html)
        self.assertNotIn('{#', html)  # no template comment leaks onto the page

    def test_at_another_venue_part_of_a_festival(self):
        html = self.page(self.fair)
        hero = self.hero(html)
        self.assertIn('Associazione Demo · Fiera Demo', hero)  # the organizer, then the venue
        self.assertIn('Viale Fiera 1, Milano', hero)
        # The festival's band and bar on top, the event's head in the page
        self.assertIn(f'aria-label="{self.data.festival.name}"', html)
        self.assertNotIn('Fa parte di', html)
        with override('it'):
            at_location = pgettext('event venue', 'At the organizing location')
        self.assertNotIn(at_location, html)
        self.assertIn('https://www.google.com/maps/search/?api=1&query=Viale%20Fiera%201%2C%20Milano', html)
        self.assertIn(italian('Organized by'), html)

    def test_cards_and_rows_read_the_same_place_line(self):
        self.assertEqual(self.night.place_label, 'Associazione Demo')
        self.assertEqual(self.fair.place_label, 'Associazione Demo · Fiera Demo')
        request = RequestFactory().get('/')
        request.user = self.data.newcomer.user
        for event in (self.night, self.fair):
            with self.subTest(event.name):
                card = Template('{% load custom_tags %}{% event_card event %}').render(Context({'event': event}))
                row = Template('{% load custom_tags %}{% appointment_row "event" event %}').render(
                    Context({'event': event, 'request': request, 'user': request.user}))
                for html in (card, row):
                    self.assertIn(event.place_label, html)

    def test_with_and_without_bookable_tables(self):
        """The demo has both kinds of one-day events at the shop: Evento Demo with bookable tables,
        Pomeriggio Demo without (people just come and play)."""
        program = lambda event: reverse('event-program', args=[event.slug])
        with_tables, without = self.page(self.data.event), self.page(self.data.open_day)
        # The tables are on the page, with the way to the whole program
        self.assertIn('id="event-tables"', with_tables)
        self.assertIn(f'href="{program(self.data.event)}"', with_tables)
        self.assertNotIn('id="event-tables"', without)
        self.assertNotIn(f'href="{program(self.data.open_day)}"', without)
        self.assertIn('16:00', without)
