from importlib import import_module

from django.apps import apps
from django.test import TestCase
from django.urls import reverse

from webapp.models import (
    Event, EventParticipant, EventParticipantDate, GuestProfile, FestivalDateParticipant, Player, Table,
)
from webapp.services.event_attendance import attendance_by_day, festival_attendance
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class PresenceTest(TestCase):
    """Presences kept on every level (services/presence.py): a seat at a table open to the public
    holds its event's day, an initiative's day its festival's. A held day is locked in the days panel
    and goes with its reason, unless the user chose it too; the pages count the rows."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.festival = cls.data.festival
        cls.fair = Event.objects.get(name='Negozio Demo in fiera')  # two days at the festival, tables open
        cls.fair_table = Table.objects.get(title='Tavolo in fiera')  # its first day
        cls.day = cls.fair_table.date
        cls.newcomer = cls.data.profile('newcomer')

    def event_row(self, profile=None, event=None, day=None):
        return EventParticipantDate.objects.filter(
            participant__event=event or self.fair, participant__user_profile=profile or self.newcomer,
            event_date__date=day or self.day).first()

    def festival_row(self, profile=None, day=None):
        return FestivalDateParticipant.objects.filter(
            festival_date__festival=self.festival, user_profile=profile or self.newcomer,
            festival_date__date=day or self.day).first()

    def sit(self, table=None, profile=None):
        return Player.objects.create(table=table or self.fair_table, user_profile=profile or self.newcomer)

    def test_a_seat_holds_the_day_up_to_the_festival(self):
        seat = self.sit()
        self.assertFalse(self.event_row().chosen)
        self.assertFalse(self.festival_row().chosen)
        seat.delete()
        self.assertIsNone(self.event_row())
        self.assertIsNone(self.festival_row())
        self.assertFalse(EventParticipant.objects.filter(event=self.fair, user_profile=self.newcomer).exists())

    def test_the_author_who_sits_at_a_new_table_holds_the_day(self):
        self.assertIsNone(self.event_row())
        self.client.force_login(self.newcomer.user)
        self.client.post(reverse('event-table-create', args=[self.fair.slug]), {
            'title': 'Nuovo tavolo', 'date': self.day.isoformat(), 'time': '15:00', 'min_players': 2,
            'max_players': 4, 'join_table': 'on', 'links-TOTAL_FORMS': 0, 'links-INITIAL_FORMS': 0,
        })
        self.assertTrue(Player.objects.filter(table__title='Nuovo tavolo', user_profile=self.newcomer).exists())
        self.assertFalse(self.event_row().chosen)
        self.assertFalse(self.festival_row().chosen)

    def test_the_migration_holds_the_days_the_seats_missed(self):
        migration = import_module('webapp.migrations.0144_hold_the_days_of_table_authors')
        Player.objects.bulk_create([Player(table=self.fair_table, user_profile=self.newcomer)])  # no signals
        self.assertIsNone(self.event_row())
        for _run in range(2):  # running it again changes nothing
            migration.hold_the_missing_days(apps, None)
            self.assertEqual(EventParticipantDate.objects.filter(participant__user_profile=self.newcomer).count(), 1)
            self.assertFalse(self.event_row().chosen)
            self.assertFalse(self.festival_row().chosen)

    def test_a_chosen_day_stays_after_the_seat(self):
        seat = self.sit()
        self.client.force_login(self.newcomer.user)
        day = self.fair.dates.get(date=self.day)
        self.client.post(reverse('event-join', args=[self.fair.slug]), {'days': [day.pk]})
        self.assertTrue(self.event_row().chosen)
        seat.delete()
        self.assertTrue(self.event_row().chosen)
        self.assertFalse(self.festival_row().chosen)  # still held by the initiative's day

    def test_the_panels_lock_the_held_days(self):
        self.sit()
        self.client.force_login(self.newcomer.user)
        event_panel = self.client.get(self.fair.get_absolute_url()).content.decode()
        event_panel = event_panel[event_panel.index('<dialog id="attend-days"'):]
        self.assertIn(italian('Your table: %(tables)s') % {'tables': '«Tavolo in fiera» 11:00'}, event_panel)
        self.assertEqual(event_panel.count(' disabled>'), 1)
        # The festival names the lowest reason, the one to remove: the table, not its initiative
        festival_panel = self.client.get(self.festival.get_absolute_url()).content.decode()
        festival_panel = festival_panel[festival_panel.index('<dialog id="attend-days"'):]
        festival_panel = festival_panel[:festival_panel.index('</dialog>')]
        self.assertIn(italian('Your table: %(tables)s') % {'tables': '«Tavolo in fiera» 11:00'}, festival_panel)
        self.assertNotIn(italian('You attend %(events)s') % {'events': f'«{self.fair.name}»'}, festival_panel)
        # The initiative chosen too: both reasons
        self.client.post(reverse('event-join', args=[self.fair.slug]),
                         {'days': [self.fair.dates.get(date=self.day).pk]})
        festival_panel = self.client.get(self.festival.get_absolute_url()).content.decode()
        self.assertIn(italian('You attend %(events)s') % {'events': f'«{self.fair.name}»'}, festival_panel)

    def test_cancelling_keeps_the_held_days(self):
        self.sit()
        self.client.force_login(self.newcomer.user)
        other = self.festival.dates.exclude(date=self.day).get()
        self.client.post(reverse('festival-register', args=[self.festival.slug]), {'days': [other.pk]})
        self.assertTrue(self.festival_row(day=other.date).chosen)
        response = self.client.post(reverse('festival-register', args=[self.festival.slug]), follow=True)
        self.assertIsNone(self.festival_row(day=other.date))
        self.assertIsNotNone(self.festival_row())
        self.assertContains(response, italian(
            'You are still attending on the days of your tables or initiatives: leave them or cancel there.'))

    def test_only_with_a_seat_nothing_to_cancel_on_the_event(self):
        self.sit(Table.objects.get(title="Tavolo dell'evento"))  # the one-day event at the shop
        self.client.force_login(self.newcomer.user)
        html = self.client.get(self.data.event.get_absolute_url()).content.decode()
        self.assertIn(italian("You're attending"), html)
        self.assertIn(italian('You attend with your table: leave it to cancel.'), html)
        self.assertNotIn("getElementById('attend-leave')", html)

    def test_internal_tables_and_drafts_hold_nothing(self):
        Event.objects.filter(pk=self.fair.pk).update(table_booking_enabled=False)
        self.sit()
        self.assertIsNone(self.event_row())
        # Opened to the public: the seats hold their days; a draft again: they don't
        fair = Event.objects.get(pk=self.fair.pk)
        fair.table_booking_enabled = True
        fair.save()
        self.assertIsNotNone(self.event_row())
        fair.status = Event.DRAFT
        fair.save()
        self.assertIsNone(self.event_row())
        self.assertIsNone(self.festival_row())

    def test_out_of_the_festival_its_days_go(self):
        self.sit()
        fair = Event.objects.get(pk=self.fair.pk)
        fair.festival = None
        fair.save()
        self.assertIsNotNone(self.event_row())
        self.assertIsNone(self.festival_row())

    def test_a_moved_table_moves_the_day(self):
        self.sit()
        other = self.fair.dates.exclude(date=self.day).get()
        table = Table.objects.get(pk=self.fair_table.pk)
        table.date = other.date
        table.save()
        self.assertIsNone(self.event_row())
        self.assertFalse(self.event_row(day=other.date).chosen)

    def test_the_counts_read_the_rows_and_the_guests(self):
        self.sit()
        guest = GuestProfile.objects.create(name='Ospite', owner=self.newcomer)
        Player.objects.create(table=self.fair_table, guest_profile=guest)
        day_people = attendance_by_day([self.fair], public=True)[self.day]
        self.assertIn(('profile', self.newcomer.pk), day_people)
        self.assertIn(('guest', guest.pk), day_people)
        festival_people = festival_attendance(self.festival, list(self.festival.dates.all()))[self.day]
        self.assertIn(('profile', self.newcomer.pk), festival_people)
        self.assertIn(('guest', guest.pk), festival_people)

    def test_every_day_held_the_panel_still_opens(self):
        """Seats on both days of the fair: «Modifica partecipazione» stays, as always with more days;
        in the panel both days are locked with their tables and the button offers nothing to cancel."""
        self.sit()
        self.sit(Table.objects.get(title='Torneo di Catan'))  # its second day
        self.client.force_login(self.newcomer.user)
        html = self.client.get(self.fair.get_absolute_url()).content.decode()
        self.assertIn(italian('Edit participation'), html)
        panel = html[html.index('<dialog id="attend-days"'):]
        panel = panel[:panel.index('</dialog>')]
        self.assertEqual(panel.count(' disabled>'), 2)
        self.assertIn('data-cancel="" disabled', panel)
        self.assertNotIn(italian('Every day'), panel)

    def test_some_days_held_cancel_only_what_was_chosen(self):
        self.sit()  # the first day held, the second free and not chosen
        self.client.force_login(self.newcomer.user)
        html = self.client.get(self.fair.get_absolute_url()).content.decode()
        panel = html[html.index('<dialog id="attend-days"'):]
        panel = panel[:panel.index('</dialog>')]
        self.assertIn(italian('Edit participation'), html)
        self.assertIn('data-cancel=""', panel)  # nothing chosen: nothing to cancel
        self.assertIn('data-cancel="" disabled', panel)
        self.assertNotIn(italian('Every day'), panel)  # one free day
        # The free day chosen: now unticking it cancels it
        second = self.fair.dates.exclude(date=self.day).get()
        self.client.post(reverse('event-join', args=[self.fair.slug]), {'days': [second.pk]})
        panel = self.client.get(self.fair.get_absolute_url()).content.decode()
        self.assertIn(f'data-cancel="{italian("Cancel participation")}"', panel)
