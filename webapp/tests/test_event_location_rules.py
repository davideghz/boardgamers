import datetime
from importlib import import_module

from django.apps import apps
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from webapp.models import Event, EventDate, Location, Table
from webapp.services.event_overlaps import event_hours
from webapp.services.manager_todo import events_without_tables
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

FOLLOWS = Event.TABLE_CREATION_LOCATION
MANAGERS, MEMBERS, ANYONE = Location.PERM_MANAGERS_ONLY, Location.PERM_MEMBERS_ONLY, Location.PERM_ANYONE


class EventRulesTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.location = cls.data.negozio
        cls.day = timezone.localdate() + datetime.timedelta(days=30)
        cls.event = Event.objects.create(
            name='Serata a tema', creator=cls.data.manager, status=Event.PUBLISHED,
            organizer_location=cls.location, venue_location=cls.location)
        cls.event_date = EventDate.objects.create(
            event=cls.event, date=cls.day, opening_time=datetime.time(20), closing_time=datetime.time(23, 30))

    def set_rules(self, location, event=FOLLOWS, **fields):
        Location.objects.filter(pk=self.location.pk).update(table_creation_permission=location)
        Event.objects.filter(pk=self.event.pk).update(table_creation_permission=event, **fields)
        self.event = Event.objects.get(pk=self.event.pk)

    def get(self, persona, url):
        self.client.logout()
        self.client.force_login(self.data.profile(persona).user)
        return self.client.get(url)


class EventFollowsLocationTest(EventRulesTestCase):
    """An event's tables are created by whom the location says, unless the event chose otherwise
    (`Event.table_creation_rule`), and its management pages say which rule holds."""

    def test_the_management_says_the_rule_and_where_it_comes_from(self):
        page = reverse('event-manage-table-creators', args=[self.event.slug])
        panel = reverse('event-manage', args=[self.event.slug])
        for permission, label in ((ANYONE, 'Anyone'), (MANAGERS, 'Managers only')):
            self.set_rules(permission)
            expected = escape(f"{italian('As the location')} ({italian(label)})")
            with self.subTest(permission=permission):
                self.assertContains(self.get('manager', panel), expected)
                response = self.get('manager', page)
                self.assertContains(response, expected)
                self.assertContains(response, 'value="location" checked')
        self.assertContains(response, italian('Different for this event'))
        self.client.post(page, {'table_creation_permission': ANYONE})
        self.event.refresh_from_db()
        self.assertEqual(self.event.table_creation_permission, ANYONE)
        self.assertNotContains(self.get('manager', panel), escape(italian('As the location')))

    def test_free_play_ends_when_the_location_closes_its_tables(self):
        self.set_rules(ANYONE, free_play=True)
        self.assertTrue(self.event.is_free_play)
        self.assertNotIn(self.event, events_without_tables(timezone.localdate()))
        self.set_rules(MANAGERS)
        self.assertEqual(self.event.tables_mode, Event.TABLES_ORGANIZERS)
        self.assertIn(self.event, events_without_tables(timezone.localdate()))

    def test_choosing_free_play_goes_back_to_the_location_when_that_is_enough(self):
        for location, event, result in ((MEMBERS, MANAGERS, FOLLOWS), (ANYONE, MANAGERS, FOLLOWS),
                                        (MANAGERS, FOLLOWS, ANYONE), (MEMBERS, FOLLOWS, FOLLOWS)):
            self.set_rules(location, event)
            self.event.set_tables_mode(Event.TABLES_PARTICIPANTS)
            with self.subTest(location=location, event=event):
                self.assertEqual(self.event.table_creation_permission, result)
                self.assertTrue(self.event.is_free_play)
        self.set_rules(MEMBERS, MANAGERS)
        self.assertContains(
            self.get('manager', reverse('event-manage-data', args=[self.event.slug])),
            escape(italian('Now they cannot create tables: with this choice the members can, as at the location.')))

    def test_the_migration_lets_only_the_events_with_the_same_rule_follow(self):
        migration = import_module('webapp.migrations.0151_event_tables_as_the_location')
        cases = ((ANYONE, ANYONE, FOLLOWS), (MEMBERS, ANYONE, ANYONE), (ANYONE, MANAGERS, MANAGERS),
                 (MANAGERS, Event.TABLE_CREATION_STAFF, Event.TABLE_CREATION_STAFF))
        for location, event, result in cases:
            self.set_rules(location, event)
            migration.follow_the_location(apps, None)
            self.event.refresh_from_db()
            with self.subTest(location=location, event=event):
                self.assertEqual(self.event.table_creation_permission, result)
        self.set_rules(MEMBERS)
        migration.copy_the_location(apps, None)
        self.event.refresh_from_db()
        self.assertEqual(self.event.table_creation_permission, MEMBERS)


class EventOverlapTest(EventRulesTestCase):
    """Creating a table at a location in the hours of one of its events: a notice leads to the event,
    and blocks nothing."""

    def days(self, persona='player'):
        return [day for day in event_hours(self.location, self.data.profile(persona)) if day.event_id == self.event.pk]

    def create_url(self):
        return reverse('location-table-create', args=[self.location.slug])

    def test_the_hours_of_the_event(self):
        at = datetime.datetime.combine
        next_day = self.day + datetime.timedelta(days=1)
        for opening, closing, start, end in (
                (datetime.time(20), datetime.time(23, 30), at(self.day, datetime.time(20)), at(self.day, datetime.time(23, 30))),
                (datetime.time(21), datetime.time(1), at(self.day, datetime.time(21)), at(next_day, datetime.time(1))),
                (None, None, at(self.day, datetime.time()), at(next_day, datetime.time()))):
            EventDate.objects.filter(pk=self.event_date.pk).update(opening_time=opening, closing_time=closing)
            with self.subTest(opening=opening, closing=closing):
                [day] = self.days()
                self.assertEqual((day.start, day.end), (start, end))

    def test_only_public_events_with_tables_at_the_location(self):
        self.assertEqual(len(self.days()), 1)
        for fields in ({'status': Event.DRAFT}, {'table_booking_enabled': False},
                       {'venue_location': self.data.circolo}, {'organizer_location': self.data.circolo}):
            Event.objects.filter(pk=self.event.pk).update(**fields)
            with self.subTest(**fields):
                self.assertEqual(self.days(), [])
            Event.objects.filter(pk=self.event.pk).update(
                status=Event.PUBLISHED, table_booking_enabled=True, venue_location=self.location,
                organizer_location=self.location)

    def test_who_may_is_led_to_create_it_in_the_event(self):
        response = self.get('player', self.create_url())
        self.assertContains(response, 'id="event-overlap"')
        self.assertContains(response, f'data-start="{self.day}T20:00" data-end="{self.day}T23:30" hidden')
        self.assertContains(response, reverse('event-table-create', args=[self.event.slug]) + f'?date={self.day}')

    def test_who_may_not_is_led_to_the_event_with_the_reason(self):
        self.set_rules(ANYONE, MANAGERS)
        response = self.get('player', self.create_url())
        self.assertNotContains(response, reverse('event-table-create', args=[self.event.slug]))
        self.assertContains(response, italian(
            "The event's tables are prepared by its organizers: yours stays out of its program."))
        self.set_rules(ANYONE, MEMBERS)
        self.assertContains(self.get('player', self.create_url()), italian(
            'Only the members create tables in the event: yours stays out of its program.'))

    def test_the_managers_get_no_notice(self):
        self.assertNotContains(self.get('manager', self.create_url()), 'id="event-overlap"')

    def test_the_table_is_created_all_the_same(self):
        self.set_rules(ANYONE, MANAGERS)
        self.client.force_login(self.data.player.user)
        self.client.post(self.create_url(), {
            'location': self.location.pk, 'title': 'Fuori programma', 'date': self.day.isoformat(), 'time': '21:00',
            'duration': 120, 'min_players': 2, 'max_players': 4,
            'links-TOTAL_FORMS': 0, 'links-INITIAL_FORMS': 0})
        self.assertIsNone(Table.objects.get(title='Fuori programma').event)

    def test_a_duplicate_is_told_too(self):
        table = Table.objects.create(title='Da copiare', author=self.data.player, location=self.location,
                                     date=timezone.localdate(), time=datetime.time(21), duration=90)
        response = self.get('player', reverse('table-duplicate', args=[table.slug]))
        self.assertContains(response, 'data-duration="90"')
        self.assertContains(response, f'data-start="{self.day}T20:00"')
