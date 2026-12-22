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
from webapp.services.tables import TableActionError, join_table
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

FOLLOWS = Event.TABLES_AS_LOCATION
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
    """Who creates and who joins an event's tables is as at the location, unless the event chose
    otherwise (`Event.table_creation_rule`, `table_join_rule`); its management says which rule holds."""

    def test_the_management_says_the_rule_and_where_it_comes_from(self):
        page = reverse('event-manage-table-creators', args=[self.event.slug])
        panel = reverse('event-manage', args=[self.event.slug])
        for permission, label in ((ANYONE, 'Anyone'), (MANAGERS, 'Owners and managers only')):
            self.set_rules(permission)
            expected = escape(f"{italian('As the location')} ({italian(label)})")
            with self.subTest(permission=permission):
                self.assertContains(self.get('manager', panel), expected)
                response = self.get('manager', page)
                self.assertContains(response, expected)
                self.assertContains(response, 'value="location" checked', count=2)
        self.assertContains(response, italian('Different for this event'), count=2)
        self.event.allowed_table_creators.add(self.data.member)
        self.assertContains(self.get('manager', panel), expected + ' · 1')
        self.client.post(page, {'table_creation_permission': ANYONE, 'table_join_permission': FOLLOWS})
        self.assertNotContains(self.get('manager', panel), escape(italian('As the location')))

    def test_joining_says_members_where_the_events_are_for_them(self):
        page = reverse('event-manage-table-creators', args=[self.event.slug])
        anyone, members = (f"{italian('As the location')} ({italian(label)})" for label in ('Anyone', 'Members and managers'))

        def join_options():
            return {option['value']: option for option in
                    self.get('manager', page).context['permission_form'].table_join_options}

        options = join_options()
        self.assertEqual(options[FOLLOWS]['label'], anyone)
        self.assertFalse(options[ANYONE]['disabled'])
        Location.objects.filter(pk=self.location.pk).update(
            event_join_permission=MEMBERS, enable_membership=True)
        options = join_options()
        self.assertEqual(options[FOLLOWS]['label'], members)
        self.assertTrue(options[ANYONE]['disabled'])
        self.assertFalse(options[MEMBERS]['disabled'])
        response = self.get('manager', page)
        self.assertContains(response, italian("The location's events are for its members only: so are their tables."))
        self.assertNotContains(response, italian('Needs membership requests.'))
        # A choice made before stays, so that the page can still be saved
        self.set_rules(ANYONE, FOLLOWS, table_join_permission=ANYONE)
        self.assertFalse(join_options()[ANYONE]['disabled'])

    def test_the_reminder_follows_the_location(self):
        for location, event, reminded in ((ANYONE, FOLLOWS, False), (MEMBERS, FOLLOWS, False),
                                          (MANAGERS, FOLLOWS, True), (ANYONE, MANAGERS, True),
                                          (MANAGERS, ANYONE, False)):
            self.set_rules(location, event)
            with self.subTest(location=location, event=event):
                self.assertEqual(self.event in events_without_tables(timezone.localdate()), reminded)
                self.assertEqual(self.event.participants_create_tables, not reminded)

    def test_who_joins_the_tables(self):
        """(events of the location, tables of the location, the event's choice) -> its rule."""
        table = Table.objects.create(title='Tavolo', event=self.event, date=self.day, time=datetime.time(21))
        member, outsider = self.data.member, self.data.newcomer
        location = self.data.circolo  # the member's
        Event.objects.filter(pk=self.event.pk).update(organizer_location=location, venue_location=location)
        url = reverse('event_table_detail', args=[self.event.slug, table.slug])
        for events, tables, choice, rule in (
                (ANYONE, ANYONE, FOLLOWS, ANYONE), (ANYONE, MEMBERS, FOLLOWS, MEMBERS),
                (ANYONE, MEMBERS, ANYONE, ANYONE), (ANYONE, ANYONE, MEMBERS, MEMBERS),
                (MEMBERS, ANYONE, FOLLOWS, MEMBERS), (MEMBERS, ANYONE, ANYONE, MEMBERS)):
            Location.objects.filter(pk=location.pk).update(event_join_permission=events, table_join_permission=tables)
            Event.objects.filter(pk=self.event.pk).update(table_join_permission=choice, table_creation_permission=ANYONE)
            event = Event.objects.get(pk=self.event.pk)
            with self.subTest(events=events, tables=tables, choice=choice):
                self.assertEqual(event.table_join_rule, rule)
                self.assertTrue(event.table_join_access(member).allowed)
                self.assertEqual(event.table_join_access(outsider).allowed, rule == ANYONE)
                # Who cannot join a table does not open one
                self.assertEqual(event.can_create_table(outsider), rule == ANYONE)
                self.assertEqual(self.get('newcomer', url).context['table_join'].allowed, rule == ANYONE)
                table = Table.objects.get(pk=table.pk)
                if rule == MEMBERS:
                    with self.assertRaises(TableActionError):
                        join_table(outsider, table)
                else:
                    join_table(outsider, table)
                    table.player_set.filter(user_profile=outsider).delete()

    def test_the_table_staff_joins_where_only_the_members_do(self):
        table = Table.objects.create(title='Tavolo', event=self.event, date=self.day, time=datetime.time(21))
        Event.objects.filter(pk=self.event.pk).update(table_join_permission=MEMBERS)
        event, guest = Event.objects.get(pk=self.event.pk), self.data.newcomer
        self.assertFalse(event.table_join_access(guest).allowed)
        event.allowed_table_creators.add(guest)  # a guest game master, not a member
        self.assertTrue(event.table_join_access(guest).allowed)
        join_table(guest, Table.objects.get(pk=table.pk))
        self.assertFalse(event.table_join_access(None).allowed)

    def test_the_migration_lets_only_the_events_with_the_same_rule_follow(self):
        migration = import_module('webapp.migrations.0152_event_table_permissions')
        self.event.allowed_table_creators.add(self.data.member)
        cases = ((ANYONE, ANYONE, FOLLOWS, ANYONE), (MEMBERS, ANYONE, ANYONE, ANYONE),
                 (ANYONE, 'staff', MANAGERS, 'staff'), (MANAGERS, 'staff', FOLLOWS, 'staff'))
        for location, event, result, back in cases:
            self.set_rules(location, event)
            with self.subTest(location=location, event=event):
                migration.follow_the_location(apps, None)
                self.event.refresh_from_db()
                self.assertEqual(self.event.table_creation_permission, result)
                migration.copy_the_location(apps, None)
                self.event.refresh_from_db()
                self.assertEqual(self.event.table_creation_permission, back)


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

    def test_the_managers_are_told_too(self):
        self.set_rules(ANYONE, MANAGERS)
        response = self.get('manager', self.create_url())
        self.assertContains(response, f'data-start="{self.day}T20:00" data-end="{self.day}T23:30" hidden')
        self.assertContains(response, reverse('event-table-create', args=[self.event.slug]) + f'?date={self.day}')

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
