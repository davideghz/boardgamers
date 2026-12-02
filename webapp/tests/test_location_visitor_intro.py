from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation

from webapp.models import Event, Location, Table
from webapp.services.appointments import events_at
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


def upcoming(count):
    with translation.override('it'):
        return translation.ngettext(
            '%(n)s upcoming activity', '%(n)s upcoming activities', count) % {'n': count}


class LocationVisitorIntroTest(TestCase):
    """The «In breve» chips at the top of a location's page, for who has no tie to it."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def get(self, location, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(reverse('location-detail', args=[location.slug]))

    def test_counts_the_upcoming_tables_and_events_together(self):
        location = self.data.negozio
        today = timezone.localdate()
        # An event's tables count as the event, once
        tables = Table.objects.filter(location=location, date__gte=today, event__isnull=True).count()
        events = Event.objects.filter(
            pk__in=events_at([location.pk]).values('pk'), status=Event.PUBLISHED, dates__date__gte=today,
        ).distinct().count()
        self.assertTrue(tables and events)
        for persona in (None, 'newcomer'):
            with self.subTest(persona=persona):
                self.assertContains(self.get(location, persona), upcoming(tables + events))

    def test_one_chip_when_tables_and_events_have_the_same_rule(self):
        # The shop: everyone may join both
        response = self.get(self.data.negozio)
        self.assertContains(response, italian('Activities open to everyone'))
        self.assertNotContains(response, italian('Tables open to everyone'))
        self.assertNotContains(response, italian('Events open to everyone'))

        location = self.data.circolo
        location.event_join_permission = Location.PERM_MEMBERS_ONLY
        location.save(update_fields=['event_join_permission'])
        response = self.get(location, 'newcomer')
        self.assertContains(response, italian('Activities for members only'))
        self.assertNotContains(response, italian('Tables for members only'))

    def test_one_chip_each_when_the_rules_differ(self):
        # The club keeps its tables to its members, the association its events
        response = self.get(self.data.circolo, 'newcomer')
        self.assertContains(response, italian('Tables for members only'))
        self.assertContains(response, italian('Events open to everyone'))
        self.assertNotContains(response, italian('Activities open to everyone'))

        response = self.get(self.data.associazione)
        self.assertContains(response, italian('Tables open to everyone'))
        self.assertContains(response, italian('Events for members only'))

    def test_the_permissions_tile_names_events_too(self):
        self.client.force_login(self.data.profile('manager').user)
        response = self.client.get(reverse('location-manage', args=[self.data.circolo.slug]))
        self.assertContains(response, italian('Control who can create and join tables and events'))
