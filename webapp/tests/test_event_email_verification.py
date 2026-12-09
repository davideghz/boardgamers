from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from webapp.models import EventParticipant, FestivalDateParticipant
from webapp.services.tables import TableActionError, join_table
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

VERIFY = 'Please verify your email before proceeding'


class EventEmailVerificationTest(TestCase):
    """As for tables, attending an event and creating one need a verified email: who attends
    already may still change their days or leave, and superusers create without one."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def as_unverified(self, persona):
        profile = self.data.profile(persona)
        profile.is_email_verified = False
        profile.save(update_fields=['is_email_verified'])
        self.client.force_login(profile.user)
        return profile

    def join(self, event):
        days = [str(pk) for pk in event.dates.values_list('pk', flat=True)]
        return self.client.post(reverse('event-join', args=[event.slug]), {'days': days}, follow=True)

    def test_unverified_users_cannot_attend(self):
        newcomer = self.as_unverified('newcomer')
        response = self.join(self.data.open_day)
        self.assertContains(response, italian(VERIFY))
        self.assertFalse(EventParticipant.objects.filter(event=self.data.open_day, user_profile=newcomer).exists())

        newcomer.is_email_verified = True
        newcomer.save(update_fields=['is_email_verified'])
        self.join(self.data.open_day)
        self.assertTrue(EventParticipant.objects.filter(event=self.data.open_day, user_profile=newcomer).exists())

    def test_who_attends_already_may_change_days_and_leave(self):
        member = self.as_unverified('member')  # attends two of the Associazione's evenings
        night = self.data.night
        response = self.join(night)
        self.assertNotContains(response, italian(VERIFY))
        participant = EventParticipant.objects.get(event=night, user_profile=member)
        self.assertEqual(participant.selected_dates.filter(chosen=True).count(), night.dates.count())
        self.client.post(reverse('event-leave', args=[night.slug]))
        self.assertFalse(EventParticipant.objects.filter(event=night, user_profile=member).exists())

    def test_unverified_users_cannot_create_or_duplicate_events(self):
        associazione = self.data.associazione
        create = reverse('location-event-create', args=[associazione.slug])
        self.as_unverified('member')  # members propose events at the Associazione
        response = self.client.get(create)
        self.assertRedirects(response, reverse('location-detail', args=[associazione.slug]))

        self.as_unverified('manager')
        night = self.data.night
        response = self.client.get(reverse('event-duplicate', args=[night.slug]))
        self.assertRedirects(response, reverse('event_detail', args=[night.slug]))

    def register(self, festival):
        days = [str(pk) for pk in festival.dates.filter(date__gte=timezone.localdate()).values_list('pk', flat=True)]
        return self.client.post(reverse('festival-register', args=[festival.slug]), {'days': days}, follow=True)

    def test_unverified_users_cannot_register_to_a_festival(self):
        festival = self.data.festival
        newcomer = self.as_unverified('newcomer')
        response = self.register(festival)
        self.assertContains(response, italian(VERIFY))
        self.assertFalse(FestivalDateParticipant.objects.filter(
            festival_date__festival=festival, user_profile=newcomer).exists())

        # Who is registered already may still change their days
        FestivalDateParticipant.objects.create(festival_date=festival.dates.order_by('date').last(),
                                               user_profile=newcomer)
        response = self.register(festival)
        self.assertNotContains(response, italian(VERIFY))
        self.assertEqual(FestivalDateParticipant.objects.filter(
            festival_date__festival=festival, user_profile=newcomer, chosen=True).count(),
            festival.dates.filter(date__gte=timezone.localdate()).count())

    def test_unverified_managers_cannot_create_initiatives(self):
        festival = self.data.festival
        self.as_unverified('manager')
        response = self.client.get(reverse('festival-create-initiative', args=[festival.slug]))
        self.assertRedirects(response, reverse('festival-initiatives', args=[festival.slug]))

    def test_superusers_create_without_a_verified_email(self):
        self.as_unverified('admin')
        response = self.client.get(reverse('location-event-create', args=[self.data.associazione.slug]))
        self.assertEqual(response.status_code, 200)

    def test_the_alert_names_all_activities(self):
        self.as_unverified('newcomer')
        response = self.client.get(reverse('home'))
        self.assertContains(response, italian('Verify your email to take part in the activities of the locations.'))

    def test_the_table_refusal_is_translated(self):
        newcomer = self.as_unverified('newcomer')
        with self.assertRaises(TableActionError) as ctx:
            join_table(newcomer, self.data.tables['upcoming'])
        with override('it'):
            self.assertEqual(str(ctx.exception.message), italian(VERIFY))
