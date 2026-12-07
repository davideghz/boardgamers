from django.test import TestCase

from webapp.models import Event
from webapp.services.ui_personas import EVENT_GAMES, SHOP_GAMES, seed_ui_personas


class DemoEventsTest(TestCase):
    """The demo has the three usual events, one day each at the organizer's own place with its
    play areas and stations: without bookable tables, with them and the location's game library,
    with them and a library of the event's own."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def assert_standard(self, event):
        self.assertEqual(event.dates.count(), 1)
        self.assertEqual(event.venue_location, event.organizer_location)
        self.assertEqual(event.layout_mode, Event.LayoutMode.VENUE)

    def test_without_tables(self):
        event = self.data.open_day
        self.assert_standard(event)
        self.assertFalse(event.table_booking_enabled)
        self.assertEqual(event.catalog_mode, Event.CATALOG_LOCATION)

    def test_with_tables_and_the_locations_library(self):
        event = self.data.event
        self.assert_standard(event)
        self.assertTrue(event.table_booking_enabled)
        self.assertEqual(event.catalog_mode, Event.CATALOG_LOCATION)
        self.assertEqual(sorted(event.organizer_location.location_games.values_list('game__name', flat=True)),
                         sorted(SHOP_GAMES))
        self.assertTrue(event.catalog_is_public)

    def test_with_tables_and_a_library_of_its_own(self):
        event = self.data.library_event
        self.assert_standard(event)
        self.assertTrue(event.table_booking_enabled)
        self.assertEqual(event.catalog_mode, Event.CATALOG_SELECTED)
        self.assertEqual(sorted(event.games.values_list('game__name', flat=True)), sorted(EVENT_GAMES))
        self.assertEqual(event.games.filter(tags__show_on_event_page=True).count(), 1)
        self.assertTrue(event.catalog_is_public)
        self.assertContains(self.client.get(event.get_absolute_url()), EVENT_GAMES[0])
