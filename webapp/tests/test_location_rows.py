from django.test import TestCase
from django.urls import reverse

from webapp.factories import GameFactory, TableFactory
from webapp.models import Event
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

#: The frame of components/location_row.html
ROW = 'rounded-xl border border-divider bg-surface p-2'


class LocationRowsTest(TestCase):
    """A location named in a page is one row (components/location_row.html): cover, name and city,
    whatever it adds on the right."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def row_of(self, html, location):
        """The row that leads to `location`, from its frame to the end of its name."""
        link = html.index(f'href="{reverse("location-detail", args=[location.slug])}"')
        return html[html.rindex(ROW, 0, link):html.index('</a>', link)]

    def test_an_events_organizer(self):
        html = self.client.get(self.data.night.get_absolute_url()).content.decode()
        side = html[html.index(italian('Organized by')):]
        row = self.row_of(side, self.data.associazione)
        self.assertIn('>Milano</p>', row)

    def test_an_old_events_sponsors_and_their_management(self):
        event = self.data.night
        Event.objects.filter(pk=event.pk).update(organizer_location=None)
        event.sponsor_locations.add(self.data.negozio, self.data.circolo)
        html = self.client.get(event.get_absolute_url()).content.decode()
        sponsors = html[html.index(italian('Sponsored by')):]
        for location in (self.data.negozio, self.data.circolo):
            self.assertIn(location.name, self.row_of(sponsors, location))

        self.client.force_login(self.data.admin.user)
        html = self.client.get(reverse('event-manage-locations', args=[event.slug])).content.decode()
        remove = reverse('event-manage-location-remove', args=[event.slug, self.data.negozio.pk])
        self.assertIn(f'data-remove-url="{remove}"', html)
        self.assertIn(f'data-name="{self.data.negozio.name}"', html)
        self.row_of(html, self.data.negozio)

    def test_where_a_game_is_played(self):
        game = GameFactory()
        TableFactory.create_batch(2, game=game, location=self.data.negozio, author=self.data.manager)
        html = self.client.get(reverse('game-detail', args=[game.slug])).content.decode()
        self.assertIn('>2 tavoli</span>', html)
        self.assertIn('>Milano</p>', self.row_of(html, self.data.negozio))
