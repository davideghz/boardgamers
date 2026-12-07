import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import Table
from webapp.tests.test_location_table_access import italian


class TableCoverAltTest(TestCase):
    def test_a_table_without_a_game_has_an_empty_alt_not_none(self):
        location = LocationFactory(creator=UserProfileFactory())
        table = Table.objects.create(
            title='Serata', location=location, author=location.creator,
            date=timezone.localdate() + datetime.timedelta(days=2), time=datetime.time(21))

        # The location's card shows the default cover; the table's page says the game is still to be
        # decided (partials/_table_cover.html), as an event's table
        response = self.client.get(reverse('location-detail', args=[location.slug]))
        self.assertNotContains(response, 'alt="None"')
        self.assertContains(response, f'src="{table.cover_url}" alt=""')
        response = self.client.get(reverse('table-detail', args=[table.slug]))
        self.assertNotContains(response, 'alt="None"')
        self.assertContains(response, italian('Game TBD'))
