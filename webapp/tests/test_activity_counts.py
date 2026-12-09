from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import LocationFactory, TableFactory, UserProfileFactory
from webapp.models import Event, EventParticipant
from webapp.tests.test_location_table_access import italian
from webapp.views.static_page_views import site_stats


class ActivityCountsTest(TestCase):
    """The figures that count «Attività» (a location's stats, a profile, the About and the press
    pages) add the published events to the tables: drafts and cancelled events stay out."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = UserProfileFactory()
        cls.location = LocationFactory(creator=cls.owner)
        today = timezone.localdate()
        cls.tables = [TableFactory(location=cls.location, author=cls.owner, date=today + timedelta(days=days))
                      for days in (-1, 1)]
        cls.published = Event.objects.create(
            name='Serata pubblicata', creator=cls.owner, status=Event.PUBLISHED, organizer_location=cls.location)
        cls.hidden = Event.objects.create(
            name='Serata riservata', creator=cls.owner, status=Event.PUBLISHED, show_participants=False,
            venue_location=cls.location)
        cls.draft = Event.objects.create(
            name='Serata in bozza', creator=cls.owner, status=Event.DRAFT, organizer_location=cls.location)
        cls.cancelled = Event.objects.create(
            name='Serata annullata', creator=cls.owner, status=Event.CANCELLED, organizer_location=cls.location)

    def test_location_stats_count_its_tables_and_published_events(self):
        response = self.client.get(reverse('location-detail', args=[self.location.slug]))
        # Two tables and the two published events it organizes or hosts
        self.assertEqual(response.context['activities_count'], 4)
        self.assertContains(response, italian('Total activities'))

    def test_profile_counts_tables_played_and_events_attended(self):
        player = UserProfileFactory()
        self.tables[0].players.add(player)
        for event in (self.published, self.hidden, self.draft, self.cancelled):
            EventParticipant.objects.create(event=event, user_profile=player)

        response = self.client.get(reverse('user-profile-detail', args=[player.slug]))

        # The table and the published event; one that hides its participants is not told
        self.assertEqual(response.context['activities_count'], 2)
        self.assertContains(response, '2 attività')

    def test_about_and_press_count_tables_and_published_events(self):
        self.assertEqual(site_stats()['activities'], 4)
        about = self.client.get(reverse('about'))
        self.assertEqual(about.context['about_stats']['activities'], 4)
        self.assertContains(about, italian('activities created'))
        self.assertEqual(self.client.get(reverse('press')).context['stats']['activities'], 4)
