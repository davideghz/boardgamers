from datetime import date, time, timedelta

from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase
from django.urls import reverse

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import Event, EventDate, Festival, FestivalDate, FestivalLinkRequest, Table
from webapp.services.festivals import ACCEPT, decide_link_request, request_or_link, set_festival


class FestivalProgramTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager, cls.organizer = [UserProfileFactory() for _ in range(2)]
        cls.club = LocationFactory(creator=cls.organizer)
        cls.festival = Festival.objects.create(name='Spring Festival', status=Event.PUBLISHED)
        cls.festival.managers.add(cls.manager)
        cls.day = date(2030, 5, 3)
        cls.second_day = cls.day + timedelta(days=2)
        cls.first = FestivalDate.objects.create(festival=cls.festival, date=cls.day)
        cls.second = FestivalDate.objects.create(festival=cls.festival, date=cls.second_day)
        cls.event = Event.objects.create(name='Tournament', organizer_location=cls.club, status=Event.PUBLISHED)
        EventDate.objects.create(event=cls.event, date=cls.day)
        cls.link = reverse('festival-link', args=[cls.festival.slug])
        cls.manage = reverse('festival-manage-events', args=[cls.festival.slug])

    def _link_with_consent(self, event=None, festival=None):
        event = event or self.event
        festival = festival or self.festival
        request_or_link(event, festival, self.manager.user, initiated_by=FestivalLinkRequest.FESTIVAL)
        req = FestivalLinkRequest.objects.get(event=event, festival=festival)
        decide_link_request(req, self.organizer.user, ACCEPT, side=FestivalLinkRequest.EVENT)

    def test_link_and_unlink_require_consent_between_different_organizers(self):
        self.client.force_login(self.organizer.user)
        self.assertEqual(self.client.post(self.link, {'event': self.event.pk}).status_code, 403)
        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get(self.link).status_code, 405)
        self.assertEqual(self.client.post(self.link, {'event': 'invalid'}).status_code, 404)
        # Inviting another location's event sends an invitation instead of linking immediately.
        self.assertRedirects(
            self.client.post(self.link, {'event': self.event.pk}), self.manage,
        )
        self.event.refresh_from_db()
        self.assertIsNone(self.event.festival_id)
        invitation = FestivalLinkRequest.objects.get(
            festival=self.festival, event=self.event, initiated_by=FestivalLinkRequest.FESTIVAL,
        )
        # Accepting from the event side links the event.
        self.client.force_login(self.organizer.user)
        self.client.post(
            reverse('event-festival-request-decision', args=[self.event.slug, invitation.pk]),
            {'action': 'accept'},
        )
        self.event.refresh_from_db()
        self.assertEqual(self.event.festival_id, self.festival.pk)

        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get(reverse('event-manage-data', args=[self.event.slug])).status_code, 403)

        other = Festival.objects.create(name='Another festival', status=Event.PUBLISHED)
        other.managers.add(self.manager)
        other_link = reverse('festival-link', args=[other.slug])
        self.assertEqual(self.client.post(other_link, {'event': self.event.pk}).status_code, 404)
        self.assertEqual(self.client.post(other_link, {'remove': self.event.pk}).status_code, 404)
        self.client.post(self.link, {'remove': self.event.pk})
        self.event.refresh_from_db()
        self.assertIsNone(self.event.festival_id)
        self.assertEqual(self.event.organizer_location, self.club)
        self.assertEqual(self.event.dates.get().date, self.day)

    def test_only_eligible_events_can_be_selected_or_linked(self):
        other_draft = Event.objects.create(name='Private draft', organizer_location=self.club)
        own_draft = Event.objects.create(name='My draft', organizer_location=LocationFactory(creator=self.manager))
        blocked = Event.objects.create(name='Blocked event', organizer_location=self.club, status=Event.BLOCKED)
        legacy = Event.objects.create(name='Legacy event', status=Event.PUBLISHED)

        self.client.force_login(self.manager.user)
        search_url = reverse('festival-linkable-search', args=[self.festival.slug])
        suggested = self.client.get(search_url, {'suggested': '1'}).json()['results']
        suggested_ids = {item['id'] for item in suggested}
        self.assertIn(own_draft.pk, suggested_ids)
        for unavailable in (other_draft, blocked, legacy):
            self.assertNotIn(unavailable.pk, suggested_ids)
            self.assertEqual(self.client.post(self.link, {'event': unavailable.pk}).status_code, 404)
        # Same manager on both sides links immediately.
        self.client.post(self.link, {'event': own_draft.pk})
        self.assertTrue(self.festival.events.filter(pk=own_draft.pk).exists())
        self.assertNotContains(self.client.get(self.festival.get_absolute_url()), own_draft.name)

    def test_unapproved_festivals_only_link_the_events_of_their_managers(self):
        Festival.objects.filter(pk=self.festival.pk).update(status=Event.DRAFT)
        own = Event.objects.create(name='Own event', organizer_location=LocationFactory(creator=self.manager),
                                   status=Event.PUBLISHED)
        self.client.force_login(self.manager.user)
        search_url = reverse('festival-linkable-search', args=[self.festival.slug])
        suggested_ids = {item['id'] for item in self.client.get(search_url, {'suggested': '1'}).json()['results']}
        self.assertIn(own.pk, suggested_ids)
        self.assertNotIn(self.event.pk, suggested_ids)
        self.assertEqual(self.client.post(self.link, {'event': self.event.pk}).status_code, 404)
        with self.assertRaises(ValidationError):
            request_or_link(self.event, self.festival, self.manager.user, initiated_by=FestivalLinkRequest.FESTIVAL)
        self.client.post(self.link, {'event': own.pk})
        self.assertEqual(list(self.festival.events.all()), [own])

    def test_organizer_sees_the_festival_and_can_leave_it(self):
        self._link_with_consent()
        Festival.objects.filter(pk=self.festival.pk).update(status=Event.BLOCKED)
        unlink = reverse('event-festival-unlink', args=[self.event.slug])
        self.client.force_login(UserProfileFactory().user)
        self.assertEqual(self.client.post(unlink, {'festival': self.festival.pk}).status_code, 403)
        self.client.force_login(self.organizer.user)
        # The panel names it on its «Festival» entry, where it is left
        manage = reverse('event-manage-festival', args=[self.event.slug])
        self.assertContains(self.client.get(reverse('event-manage', args=[self.event.slug])), self.festival.name)
        self.assertContains(self.client.get(manage), self.festival.name)
        self.assertContains(self.client.get(manage), unlink)

        other = Festival.objects.create(name='Another festival')
        self.client.post(unlink, {'festival': other.pk})
        self.assertTrue(self.festival.events.exists())
        self.assertRedirects(self.client.post(unlink, {'festival': self.festival.pk}), manage)
        self.assertFalse(self.festival.events.exists())
        self.assertNotContains(self.client.get(manage), unlink)
        outside = self.day + timedelta(days=1)
        EventDate.objects.create(event=self.event, date=outside)
        self.assertEqual(self.client.post(unlink, {'festival': self.festival.pk}).status_code, 302)

    def test_all_event_dates_must_fit_before_linking(self):
        outside = EventDate.objects.create(event=self.event, date=self.day + timedelta(days=1))
        self.client.force_login(self.manager.user)
        with self.settings(LANGUAGE_CODE='en'):
            self.client.cookies['django_language'] = 'en'
            response = self.client.post(self.link, {'event': self.event.pk}, follow=True)
            self.assertContains(response, 'Add these dates to the festival calendar before linking the event')
        self.assertFalse(self.festival.events.exists())
        self.assertFalse(FestivalLinkRequest.objects.exists())
        FestivalDate.objects.create(festival=self.festival, date=outside.date)
        self.client.post(self.link, {'event': self.event.pk})
        self.assertTrue(FestivalLinkRequest.objects.filter(festival=self.festival, event=self.event).exists())

    def test_linked_event_dates_stay_in_the_festival_calendar(self):
        self._link_with_consent()
        outside = self.day + timedelta(days=1)
        self.client.force_login(self.organizer.user)
        url = reverse('event-manage-dates', args=[self.event.slug])
        response = self.client.post(url, {'date': outside, 'opening_time': '10:00', 'closing_time': '19:00'})
        self.assertTrue(response.context['form']['date'].errors)
        self.assertFalse(self.event.dates.filter(date=outside).exists())
        with self.assertRaises(ValidationError):
            EventDate.objects.create(event=self.event, date=outside)
        self.assertEqual(self.client.post(url, {
            'date': self.second_day, 'opening_time': '10:00', 'closing_time': '19:00',
        }).status_code, 302)
        self.assertTrue(self.event.dates.filter(date=self.second_day).exists())

    def test_used_festival_dates_cannot_be_removed_or_moved(self):
        self._link_with_consent()
        self.client.force_login(self.manager.user)
        calendar = reverse('festival-calendar', args=[self.festival.slug])
        self.client.post(calendar, {'remove': self.first.pk})
        self.assertTrue(self.festival.dates.filter(pk=self.first.pk).exists())
        with self.assertRaises(ValidationError), transaction.atomic():
            self.festival.dates.filter(pk__in=[self.first.pk, self.second.pk]).delete()
        self.first.date += timedelta(days=1)
        with self.assertRaises(ValidationError):
            self.first.save()
        self.client.post(calendar, {'remove': self.second.pk})
        self.assertFalse(self.festival.dates.filter(pk=self.second.pk).exists())

    def test_public_program_uses_public_event_and_table_visibility(self):
        self._link_with_consent()
        table = Table.objects.create(event=self.event, date=self.day, time=time(10), title='Final round')
        Table.objects.create(event=self.event, date=self.day, time=time(9), title='Opening round')
        Table.objects.create(date=self.day, location=self.club, title='Standalone session')
        page = self.festival.get_absolute_url()
        initiatives = reverse('festival-initiatives', args=[self.festival.slug])
        program = reverse('festival-program', args=[self.festival.slug])
        response = self.client.get(initiatives)
        self.assertContains(response, self.event.name)
        self.assertContains(response, self.club.name)
        response = self.client.get(program)
        self.assertContains(response, table.get_absolute_url())
        self.assertLess(response.content.index(b'Opening round'), response.content.index(b'Final round'))
        self.assertNotContains(response, 'Standalone session')
        self.assertContains(self.client.get(self.event.get_absolute_url()), page)

        self.event.table_booking_enabled = False
        self.event.save(update_fields=['table_booking_enabled'])
        self.assertContains(self.client.get(initiatives), self.event.name)
        self.assertNotContains(self.client.get(program), table.title)
        self.event.status = Event.DRAFT
        self.event.save(update_fields=['status'])
        self.assertNotContains(self.client.get(initiatives), self.event.name)

    def test_public_event_does_not_disclose_unpublished_festival(self):
        self._link_with_consent()
        self.festival.status = Event.DRAFT
        self.festival.save(update_fields=['status'])
        self.assertNotContains(self.client.get(self.event.get_absolute_url()), self.festival.name)
        self.assertEqual(self.client.get(self.festival.get_absolute_url()).status_code, 404)

    def test_event_admin_save_preserves_a_link_made_after_loading_the_event(self):
        admin_event = Event.objects.get(pk=self.event.pk)
        self._link_with_consent()
        admin_event.description = 'Updated by an administrator'
        admin.site.get_model_admin(Event).save_model(None, admin_event, None, change=True)
        admin_event.refresh_from_db()
        self.assertEqual(admin_event.festival_id, self.festival.pk)
        self.assertEqual(admin_event.description, 'Updated by an administrator')
