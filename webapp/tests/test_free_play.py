import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.models import Event, EventDate, Location, Table
from webapp.services.duplication import DUPLICATED_EVENT_FIELDS
from webapp.services.manager_todo import EVENTS_WITHOUT_TABLES, manager_todo
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class FreePlayTest(TestCase):
    """«Gioco libero» (Event.free_play): the participants propose the tables, so an event without
    any is no gap for its managers, and its pages say who proposes them."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.location = cls.data.negozio
        cls.event = cls.new_event('Serata libera')

    @classmethod
    def new_event(cls, name):
        event = Event.objects.create(
            name=name, creator=cls.data.manager, status=Event.PUBLISHED,
            organizer_location=cls.location, venue_location=cls.location)
        EventDate.objects.create(event=event, date=timezone.localdate() + datetime.timedelta(days=7))
        return event

    def get(self, persona, url):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(url)

    def without_tables(self):
        return next((item for item in manager_todo({self.location.pk}) if item.key == EVENTS_WITHOUT_TABLES), None)

    def event_url(self, event=None):
        return reverse('event_detail', args=[(event or self.event).slug])

    def test_the_reminder_leads_to_the_one_event_then_to_the_filtered_list(self):
        item = self.without_tables()
        self.assertEqual(item.count, 1)
        self.assertEqual(item.url, self.event_url() + '#event-tables')

        other = self.new_event('Altra serata')
        item = self.without_tables()
        self.assertEqual(item.count, 2)
        list_url = reverse('location-manage-events', args=[self.location.slug]) + '?tables=none'
        self.assertEqual(item.url, list_url)
        # The list, filtered «Senza tavoli», shows only those two
        response = self.get('manager', list_url)
        self.assertEqual({event.pk for event in response.context['events']}, {self.event.pk, other.pk})
        self.assertContains(response, italian('Without tables'))
        unfiltered = self.get('manager', reverse('location-manage-events', args=[self.location.slug]))
        self.assertGreater(len(unfiltered.context['events']), 2)

    def test_free_play_leaves_the_reminder(self):
        self.event.free_play = True
        self.event.save(update_fields=['free_play'])
        self.assertIsNone(self.without_tables())
        response = self.get('manager', reverse('location-manage-events', args=[self.location.slug]))
        self.assertNotContains(response, italian('Without tables'))

    def test_managers_choose_free_play_from_the_empty_tables(self):
        response = self.get('manager', self.event_url())
        self.assertContains(response, italian('Choose free play'))
        response = self.client.post(reverse('event-manage-free-play', args=[self.event.slug]))
        self.assertRedirects(response, self.event_url() + '#event-tables', fetch_redirect_response=False)
        self.event.refresh_from_db()
        self.assertTrue(self.event.free_play)
        response = self.get('manager', self.event_url())
        self.assertNotContains(response, italian('Choose free play'))
        self.assertContains(response, italian('Free play'))

    def test_only_managers_choose_free_play(self):
        self.client.force_login(self.data.profile('member').user)
        response = self.client.post(reverse('event-manage-free-play', args=[self.event.slug]))
        self.assertEqual(response.status_code, 403)
        self.event.refresh_from_db()
        self.assertFalse(self.event.free_play)
        self.assertNotContains(self.get('member', self.event_url()), italian('Choose free play'))

    def test_the_participants_are_told_they_propose_the_tables(self):
        self.event.free_play = True
        self.event.save(update_fields=['free_play'])
        detail = italian('The organizers prepare no tables: the participants propose them, and the others book a seat.')
        # Visitors log in to propose one; a player may create one (anyone, by default)
        visitor = self.get(None, self.event_url())
        self.assertContains(visitor, detail)
        self.assertContains(visitor, italian('Log in to propose a table'))
        player = self.get('player', self.event_url())
        self.assertContains(player, detail)
        self.assertContains(player, reverse('event-table-create', args=[self.event.slug]))
        self.assertNotContains(player, italian('Choose free play'))
        # The program says so too, not «check back in a few days»
        self.event.table_creation_permission = Location.PERM_MEMBERS_ONLY
        self.event.save(update_fields=['table_creation_permission'])
        program = self.get('player', reverse('event-program', args=[self.event.slug]))
        self.assertContains(program, italian('The organizers prepare no tables: the participants propose them.'))
        self.assertNotContains(program, italian(
            'The organizers are still putting the program together: check back in a few days.'))

    def test_free_play_needs_the_tables_open_to_the_public(self):
        self.event.free_play = True
        self.event.table_booking_enabled = False
        self.assertFalse(self.event.is_free_play)

    def test_free_play_needs_a_rule_that_lets_the_participants_in(self):
        self.event.free_play = True
        for permission, mode in ((Location.PERM_ANYONE, Event.TABLES_PARTICIPANTS),
                                 (Location.PERM_MEMBERS_ONLY, Event.TABLES_PARTICIPANTS),
                                 (Event.TABLE_CREATION_STAFF, Event.TABLES_ORGANIZERS),
                                 (Location.PERM_MANAGERS_ONLY, Event.TABLES_ORGANIZERS)):
            with self.subTest(permission=permission):
                self.event.table_creation_permission = permission
                self.event.save()
                self.assertEqual(self.event.tables_mode, mode)
                # The organizers are reminded of the tables they are to prepare
                self.assertEqual(self.without_tables() is None, mode == Event.TABLES_PARTICIPANTS)

    def post_data(self, mode):
        self.client.force_login(self.data.manager.user)
        return self.client.post(reverse('event-manage-data', args=[self.event.slug]), {
            'name': self.event.name, 'type': self.event.type, 'venue_mode': 'registered',
            'venue_location': self.location.pk, 'layout_mode': self.event.layout_mode, 'tables_mode': mode})

    def test_one_choice_sets_who_prepares_the_tables(self):
        url = reverse('event-manage-data', args=[self.event.slug])
        self.assertContains(self.get('manager', url), 'name="tables_mode" value="organizers" checked')
        for mode, fields in ((Event.TABLES_PARTICIPANTS, (True, True)), (Event.TABLES_NONE, (False, False)),
                             (Event.TABLES_ORGANIZERS, (True, False))):
            with self.subTest(mode=mode):
                self.assertEqual(self.post_data(mode).status_code, 302)
                self.event.refresh_from_db()
                self.assertEqual((self.event.table_booking_enabled, self.event.free_play), fields)
                self.assertEqual(self.event.tables_mode, mode)
                self.assertContains(self.get('manager', url), f'name="tables_mode" value="{mode}" checked')
        self.assertIn('tables_mode', self.post_data('').context['form'].errors)

    def test_choosing_free_play_opens_the_tables_to_the_participants(self):
        warning = italian('Now they cannot create tables: with this choice anyone can.')
        url = reverse('event-manage-data', args=[self.event.slug])
        self.assertNotContains(self.get('manager', url), warning)
        Event.objects.filter(pk=self.event.pk).update(table_creation_permission=Location.PERM_MANAGERS_ONLY)
        self.assertContains(self.get('manager', url), warning)
        self.post_data(Event.TABLES_PARTICIPANTS)
        self.event.refresh_from_db()
        self.assertTrue(self.event.is_free_play)
        self.assertEqual(self.event.table_creation_permission, Location.PERM_ANYONE)
        # A narrower rule that still lets participants in stays
        Event.objects.filter(pk=self.event.pk).update(table_creation_permission=Location.PERM_MEMBERS_ONLY)
        self.client.post(reverse('event-manage-free-play', args=[self.event.slug]))
        self.event.refresh_from_db()
        self.assertEqual(self.event.table_creation_permission, Location.PERM_MEMBERS_ONLY)

    def test_an_event_without_a_location_has_no_free_play(self):
        legacy = Event.objects.create(name='Vecchio evento', creator=self.data.manager, status=Event.PUBLISHED,
                                      free_play=True)
        self.assertFalse(legacy.is_free_play)
        response = self.get('manager', reverse('event-manage-data', args=[legacy.slug]))
        self.assertNotContains(response, 'name="tables_mode" value="participants"')
        self.assertNotContains(self.get('manager', self.event_url(legacy)), italian('Choose free play'))
        response = self.client.post(reverse('event-manage-free-play', args=[legacy.slug]))
        self.assertEqual(response.status_code, 404)

    def test_a_table_ends_the_empty_state(self):
        Table.objects.create(title='Proposto', event=self.event, date=self.event.dates.first().date,
                             time=datetime.time(21))
        self.assertIsNone(self.without_tables())
        self.assertNotContains(self.get('manager', self.event_url()), italian('Choose free play'))

    def test_duplicates_keep_free_play(self):
        self.assertIn('free_play', DUPLICATED_EVENT_FIELDS)
