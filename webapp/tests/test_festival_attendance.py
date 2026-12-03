from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import (
    Event, EventParticipant, EventParticipantDate, GuestProfile, Festival, FestivalDate,
    FestivalDateParticipant, Player, Table,
)
from webapp.services.profile_merge import merge_accounts


class FestivalAttendanceTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.first_person = UserProfileFactory()
        cls.second_person = UserProfileFactory()
        cls.festival = Festival.objects.create(name='Festival', status=Event.PUBLISHED)
        cls.day = timezone.localdate() + timedelta(days=2)
        cls.first = FestivalDate.objects.create(festival=cls.festival, date=cls.day)
        cls.second = FestivalDate.objects.create(festival=cls.festival, date=cls.day + timedelta(days=2))
        cls.url = reverse('festival-register', args=[cls.festival.slug])
        cls.detail = cls.festival.get_absolute_url()

    def register_directly(self, profile, *dates):
        for day in dates:
            FestivalDateParticipant.objects.create(festival_date=day, user_profile=profile)

    def person_days(self, page):
        """The daily attendances: each day's people expected, added up (the managers' panel shows it)."""
        return sum(day.expected for day in page.context['days'])

    def test_registration_before_the_program_and_idempotent_updates(self):
        self.assertRedirects(self.client.post(self.url, {'days': self.first.pk}), reverse('login') + f'?next={self.url}')
        self.client.force_login(self.first_person.user)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        past = FestivalDate.objects.create(festival=self.festival, date=timezone.localdate() - timedelta(days=1))
        other = Festival.objects.create(name='Other festival')
        foreign_day = FestivalDate.objects.create(festival=other, date=self.first.date)
        self.register_directly(self.first_person, past, foreign_day)
        self.register_directly(self.second_person, self.first)

        self.assertContains(self.client.get(self.detail), self.url)
        requested = [self.first.pk, self.second.pk, self.second.pk]
        for _ in range(2):
            self.assertRedirects(self.client.post(self.url, {'days': requested}),
                                 self.detail)
        registrations = self.first_person.festival_registrations
        original = {past.pk, foreign_day.pk, self.first.pk, self.second.pk}
        self.assertEqual(set(registrations.values_list('festival_date_id', flat=True)), original)
        for invalid in (past.pk, foreign_day.pk, 'invalid'):
            self.client.post(self.url, {'days': [self.first.pk, invalid]})
            self.assertEqual(set(registrations.values_list('festival_date_id', flat=True)), original)
        self.client.post(self.url, {'days': [self.first.pk]})
        self.assertEqual(set(registrations.values_list('festival_date_id', flat=True)),
                         {past.pk, foreign_day.pk, self.first.pk})
        self.client.post(self.url, {})
        self.assertEqual(set(registrations.values_list('festival_date_id', flat=True)), {past.pk, foreign_day.pk})
        self.assertTrue(self.first.participants.filter(user_profile=self.second_person).exists())

    def test_draft_and_ended_manifestations_do_not_accept_registrations(self):
        draft = Festival.objects.create(name='Draft festival')
        draft.managers.add(self.first_person)
        draft_day = FestivalDate.objects.create(festival=draft, date=self.day)
        draft_url = reverse('festival-register', args=[draft.slug])
        self.client.force_login(self.first_person.user)
        self.assertNotContains(self.client.get(draft.get_absolute_url()), draft_url)
        self.assertEqual(self.client.post(draft_url, {'days': draft_day.pk}).status_code, 404)

        ended = Festival.objects.create(name='Ended festival', status=Event.PUBLISHED)
        ended_day = FestivalDate.objects.create(festival=ended, date=timezone.localdate() - timedelta(days=1))
        ended_url = reverse('festival-register', args=[ended.slug])
        self.assertNotContains(self.client.get(ended.get_absolute_url()), ended_url)
        self.assertEqual(self.client.post(ended_url, {'days': ended_day.pk}).status_code, 302)
        self.assertFalse(FestivalDateParticipant.objects.exists())

    def test_daily_union_and_cancellations_keep_the_sources_independent(self):
        self.register_directly(self.first_person, self.first, self.second)
        named_guest = GuestProfile.objects.create(owner=self.first_person, name='Named guest')
        event = Event.objects.create(
            name='Tournament', organizer_location=LocationFactory(), festival=self.festival, status=Event.PUBLISHED,
        )
        event_date = event.dates.create(date=self.day)
        participant = EventParticipant.objects.create(event=event, user_profile=self.first_person)
        EventParticipantDate.objects.create(participant=participant, event_date=event_date)
        bookings = []
        for title in ('Morning session', 'Evening session'):
            table = Table.objects.create(event=event, date=self.day, title=title, external_players=3)
            bookings.append(Player.objects.create(table=table, user_profile=self.first_person))
            Player.objects.create(table=table, guest_profile=named_guest)
        standalone = Table.objects.create(location=event.organizer_location, date=self.day, title='Standalone')
        Player.objects.create(table=standalone, user_profile=self.second_person)

        page = self.client.get(self.detail)
        self.assertEqual((page.context['unique_people'], self.person_days(page)), (2, 3))
        self.assertEqual([day.expected for day in page.context['days']], [2, 1])
        for booking in bookings:
            booking.delete()
        self.assertEqual(self.person_days(self.client.get(self.detail)), 3)
        self.client.force_login(self.first_person.user)
        self.client.post(self.url, {})
        self.assertTrue(participant.selected_dates.exists())
        page = self.client.get(self.detail)
        self.assertEqual((page.context['unique_people'], self.person_days(page)), (2, 2))

    def test_public_attendance_excludes_draft_events_and_private_table_bookings(self):
        organizer = LocationFactory()
        private_program = Event.objects.create(
            name='Private program', organizer_location=organizer, festival=self.festival,
            status=Event.PUBLISHED, table_booking_enabled=False,
        )
        event_date = private_program.dates.create(date=self.day)
        participant = EventParticipant.objects.create(event=private_program, user_profile=self.first_person)
        EventParticipantDate.objects.create(participant=participant, event_date=event_date)
        table = Table.objects.create(event=private_program, date=self.day, title='Private table')
        Player.objects.create(table=table, user_profile=self.second_person)
        self.assertEqual(self.person_days(self.client.get(self.detail)), 1)
        private_program.status = Event.DRAFT
        private_program.save(update_fields=['status'])
        self.assertEqual(self.person_days(self.client.get(self.detail)), 0)

    def test_registered_dates_are_protected_until_people_cancel(self):
        self.register_directly(self.first_person, self.first)
        self.festival.managers.add(self.second_person)
        self.client.force_login(self.second_person.user)
        calendar = reverse('festival-calendar', args=[self.festival.slug])
        self.client.post(calendar, {'remove': self.first.pk})
        self.assertTrue(self.festival.dates.filter(pk=self.first.pk).exists())
        with self.assertRaises(ValidationError), transaction.atomic():
            self.festival.dates.all().delete()
        self.first.date += timedelta(days=1)
        with self.assertRaises(ValidationError):
            self.first.save()

        self.client.force_login(self.first_person.user)
        self.client.post(self.url, {})
        self.client.force_login(self.second_person.user)
        self.client.post(calendar, {'remove': self.first.pk})
        self.assertFalse(self.festival.dates.filter(pk=self.first.pk).exists())

    def test_account_merge_keeps_one_registration_per_date(self):
        self.first_person.user.set_password('local-merge-password')
        self.first_person.user.save(update_fields=['password'])
        self.register_directly(self.first_person, self.first)
        self.register_directly(self.second_person, self.first, self.second)
        merge_accounts(self.first_person.pk, self.second_person.pk)
        self.assertCountEqual(
            self.first_person.festival_registrations.values_list('festival_date_id', flat=True),
            [self.first.pk, self.second.pk],
        )
