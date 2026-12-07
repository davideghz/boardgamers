from datetime import time, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.models import Table
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian
from webapp.services.appointments import ACTIVITY_CARDS


class LocationActivitiesTest(TestCase):
    """A location's page lists its tables and the events it organizes, hosts or sponsors together,
    by day, in «Attività», as the home does: one section instead of «Tavoli in questa
    associazione», «Eventi organizzati» and «Eventi a cui partecipiamo»."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def get(self, location, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(reverse('location-detail', args=[location.slug]))

    def names(self, response, key='upcoming_appointments'):
        return [(kind, getattr(item, 'title', None) or item.name) for kind, item in response.context[key]]

    def test_one_section_by_day(self):
        response = self.get(self.data.negozio)
        items = self.names(response)
        self.assertIn(('table', 'Tavolo aperto'), items)
        self.assertIn(('event', 'Evento Demo'), items)
        self.assertIn(('event', 'Pomeriggio Demo'), items)
        today = timezone.localdate()
        days = [item.date if kind == 'table' else min(d.date for d in item.dates.all() if d.date >= today)
                for kind, item in response.context['upcoming_appointments']]
        self.assertEqual(days, sorted(days))
        html = response.content.decode()
        self.assertIn('id="location-activities-title"', html)
        for old in ('Tables at this location', 'Organized events', 'Events we take part in'):
            self.assertNotIn(f'>{italian(old)}</h2>', html)

    def test_past_tables_and_events(self):
        names = self.names(self.get(self.data.associazione), 'past_appointments')
        self.assertIn(('event', 'Serata Demo passata'), names)
        self.assertIn(('table', 'Tavolo passato'), self.names(self.get(self.data.negozio), 'past_appointments'))

    def test_a_sponsored_event_is_listed_too(self):
        self.assertNotIn(('event', 'Serata Demo'), self.names(self.get(self.data.negozio)))
        self.data.night.sponsor_locations.add(self.data.negozio)
        self.assertIn(('event', 'Serata Demo'), self.names(self.get(self.data.negozio)))

    def test_see_all_leads_to_the_search_here(self):
        html = self.get(self.data.circolo).content.decode()
        search = reverse('appointment-search')
        self.assertIn(f'href="{search}?at={self.data.circolo.slug}"', html)
        self.assertIn(f'data-past-href="{search}?when=past&amp;at={self.data.circolo.slug}"', html)

    def test_see_all_comes_after_the_cards_as_on_the_home(self):
        # One section for the home and a location (partials/_activities_section.html)
        pages = [self.get(self.data.negozio).content.decode(), self.client.get('/').content.decode()]
        for html, prefix in zip(pages, ('location-', 'appointments-')):
            link = html.index(f'data-tab-link="{prefix}"')
            self.assertGreater(link, html.index(f'id="{prefix}tab-past"'))
            self.assertGreater(link, html.index('class="group relative flex h-full'))

    def test_create_event_only_for_who_may(self):
        create = reverse('location-event-create', args=[self.data.associazione.slug])
        self.assertContains(self.get(self.data.associazione, 'member'), create)  # members propose events there
        self.assertContains(self.get(self.data.associazione, 'manager'), create)
        self.assertNotContains(self.get(self.data.associazione, 'newcomer'), create)
        self.assertNotContains(self.get(self.data.associazione), create)

    def test_at_most_the_first_cards(self):
        day = timezone.localdate() + timedelta(days=1)
        for n in range(ACTIVITY_CARDS + 3):
            Table.objects.create(title=f'Extra {n}', author=self.data.manager, location=self.data.negozio,
                                 date=day, time=time(18, 0))
        self.assertEqual(len(self.get(self.data.negozio).context['upcoming_appointments']), ACTIVITY_CARDS)
