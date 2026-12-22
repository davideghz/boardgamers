import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from webapp.models import Event, EventDate, Location, Table
from webapp.services.manager_todo import EVENTS_WITHOUT_TABLES, manager_todo
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

MANAGERS, MEMBERS, ANYONE = Location.PERM_MANAGERS_ONLY, Location.PERM_MEMBERS_ONLY, Location.PERM_ANYONE


class EventHasTablesTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.location = cls.data.circolo
        cls.event = cls.new_event('Serata')

    @classmethod
    def new_event(cls, name, **fields):
        event = Event.objects.create(**{
            'name': name, 'creator': cls.data.manager, 'status': Event.PUBLISHED,
            'organizer_location': cls.location, 'venue_location': cls.location,
            'table_creation_permission': MANAGERS, **fields})
        EventDate.objects.create(event=event, date=timezone.localdate() + datetime.timedelta(days=7))
        return event

    def add_table(self):
        return Table.objects.create(title='Tavolo', event=self.event, date=self.event.dates.first().date,
                                    time=datetime.time(21))

    def get(self, persona, url):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(url)

    def event_url(self, event=None):
        return reverse('event_detail', args=[(event or self.event).slug])


class EventTablesSwitchTest(EventHasTablesTestCase):
    """«Tavoli» in the event's general info (Event.table_booking_enabled): whether it has any."""

    def post_data(self, **data):
        self.client.force_login(self.data.manager.user)
        return self.client.post(reverse('event-manage-data', args=[self.event.slug]), {
            'name': self.event.name, 'type': self.event.type, 'venue_mode': 'registered',
            'venue_location': self.location.pk, 'layout_mode': self.event.layout_mode, **data})

    def test_the_switch_comes_before_the_leaderboard_it_governs(self):
        url = reverse('event-manage-data', args=[self.event.slug])
        content = self.get('manager', url).content.decode()
        self.assertLess(content.index('name="table_booking_enabled"'), content.index('name="leaderboard_enabled"'))
        self.assertIn('<div id="leaderboard-switch">', content)
        self.post_data(leaderboard_enabled='on')
        self.assertContains(self.get('manager', url), '<div id="leaderboard-switch" hidden>')

    def test_off_the_event_has_no_tables_anywhere(self):
        self.assertEqual(self.post_data().status_code, 302)
        self.event.refresh_from_db()
        self.assertFalse(self.event.table_booking_enabled)
        for persona in (None, 'player', 'manager', 'admin'):
            with self.subTest(persona=persona):
                self.assertNotContains(self.get(persona, self.event_url()), 'id="event-tables"')
                self.assertEqual(self.get(persona, reverse('event-program', args=[self.event.slug])).status_code, 404)
        panel = self.get('manager', reverse('event-manage', args=[self.event.slug]))
        self.assertNotContains(panel, reverse('event-program', args=[self.event.slug]))
        self.assertContains(panel, escape(italian('This event has no tables.')))
        creators = self.get('manager', reverse('event-manage-table-creators', args=[self.event.slug]))
        self.assertContains(creators, reverse('event-manage-data', args=[self.event.slug]))
        self.assertNotContains(creators, 'name="table_creation_permission"')

    def test_it_stays_on_while_there_are_tables(self):
        table = self.add_table()
        self.assertIn('table_booking_enabled', self.post_data().context['form'].errors)
        self.event.refresh_from_db()
        self.assertTrue(self.event.table_booking_enabled)
        table.delete()
        self.assertEqual(self.post_data().status_code, 302)
        # An event whose switch was already off keeps saving its other data
        self.add_table()
        self.assertEqual(self.post_data().status_code, 302)


class EventWithoutTablesReminderTest(EventHasTablesTestCase):
    def reminder(self):
        return next((item for item in manager_todo({self.location.pk}) if item.key == EVENTS_WITHOUT_TABLES), None)

    def test_it_leads_to_the_one_event_then_to_the_filtered_list(self):
        item = self.reminder()
        self.assertEqual((item.count, item.url), (1, self.event_url() + '#event-tables'))

        # As the location, where only the managers create tables
        Location.objects.filter(pk=self.location.pk).update(table_creation_permission=MANAGERS)
        other = self.new_event('Altra serata', table_creation_permission=Event.TABLES_AS_LOCATION)
        self.new_event('Li propongono i soci', table_creation_permission=MEMBERS)
        self.new_event('Senza tavoli', table_booking_enabled=False)
        item = self.reminder()
        list_url = reverse('location-manage-events', args=[self.location.slug]) + '?tables=none'
        self.assertEqual((item.count, item.url), (2, list_url))
        response = self.get('manager', list_url)
        self.assertEqual({event.pk for event in response.context['events']}, {self.event.pk, other.pk})
        self.assertContains(response, italian('Without tables'))
        unfiltered = self.get('manager', reverse('location-manage-events', args=[self.location.slug]))
        self.assertGreater(len(unfiltered.context['events']), 2)

    def test_a_table_ends_it(self):
        self.add_table()
        self.assertIsNone(self.reminder())
        response = self.get('manager', reverse('location-manage-events', args=[self.location.slug]))
        self.assertNotContains(response, italian('Without tables'))


class NoTablesYetTest(EventHasTablesTestCase):
    """An event with none yet says who creates them, with the way to it for who may
    (events/_no_tables.html), on its page and in its program."""

    MESSAGES = {
        'propose': 'Propose a game and the others can join.', 'login': 'Log in to propose one.',
        'members': 'The members propose the tables.', 'organizers': 'The organizers prepare the tables.',
    }

    def assertMessage(self, persona, expected, **fields):
        if fields:
            Event.objects.filter(pk=self.event.pk).update(**fields)
        create_url = reverse('event-table-create', args=[self.event.slug])
        for url in (self.event_url(), reverse('event-program', args=[self.event.slug])):
            with self.subTest(persona=persona, url=url, **fields):
                response = self.get(persona, url)
                for key, text in self.MESSAGES.items():
                    (self.assertContains if key == expected else self.assertNotContains)(
                        response, escape(italian(text)))
                # The one invite to create, never twice on the page
                self.assertContains(response, create_url, count=1 if expected == 'propose' else 0)
        return response

    def test_each_viewer(self):
        for permission, expected in {
            ANYONE: {None: 'login', 'player': 'propose', 'newcomer': 'propose', 'manager': 'propose'},
            MEMBERS: {None: 'login', 'player': 'members', 'newcomer': 'members', 'member': 'propose',
                      'manager': 'propose'},
            # As the location, the Circolo: its members
            Event.TABLES_AS_LOCATION: {None: 'login', 'player': 'members', 'member': 'propose'},
            MANAGERS: {None: 'organizers', 'member': 'organizers', 'manager': 'propose'},
        }.items():
            for persona, key in expected.items():
                self.assertMessage(persona, key, table_creation_permission=permission, table_join_permission=ANYONE)
        # At the Circolo only the members join the tables: the others don't open one either
        self.assertMessage('player', 'members', table_creation_permission=ANYONE,
                           table_join_permission=Event.TABLES_AS_LOCATION)

    def test_the_way_to_become_a_member(self):
        membership_url = reverse('location-request-membership', args=[self.location.slug])
        # The player's request is pending, the newcomer has none
        pending = self.assertMessage('player', 'members', table_creation_permission=MEMBERS)
        self.assertContains(pending, italian('Your membership request is pending.'))
        self.assertNotContains(pending, membership_url)
        self.assertContains(self.get('newcomer', self.event_url()), membership_url)
        Location.objects.filter(pk=self.location.pk).update(enable_membership=False)
        closed = self.assertMessage('newcomer', 'members')
        self.assertNotContains(closed, membership_url)

    def test_no_invite_once_over_or_cancelled(self):
        self.assertMessage('manager', None, status=Event.CANCELLED)
        Event.objects.filter(pk=self.event.pk).update(
            status=Event.PUBLISHED, table_creation_permission=ANYONE)
        self.event.dates.update(date=timezone.localdate() - datetime.timedelta(days=3))
        for persona in (None, 'player', 'manager'):
            self.assertMessage(persona, None)
