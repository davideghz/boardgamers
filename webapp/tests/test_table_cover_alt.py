import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import Table
from webapp.tests.test_location_table_access import italian


class TableCoverAltTest(TestCase):
    def test_a_table_without_a_game_has_no_placeholder(self):
        location = LocationFactory(creator=UserProfileFactory())
        table = Table.objects.create(
            title='Serata', location=location, author=location.creator,
            date=timezone.localdate() + datetime.timedelta(days=2), time=datetime.time(21))

        response = self.client.get(reverse('location-detail', args=[location.slug]))
        self.assertNotContains(response, 'alt="None"')
        self.assertNotContains(response, f'src="{table.cover_url}" alt=""')
        response = self.client.get(reverse('table-detail', args=[table.slug]))
        self.assertNotContains(response, 'alt="None"')
        self.assertContains(response, italian('Game TBD'))
