import datetime

from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.models import Event, EventDate, MasterEvent, Notification, NotificationType, Table
from webapp.services.cancellation import event_audience, festival_audience
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class EventCancellationTest(TestCase):
    """An event's managers cancel it from its panel: it leaves the lists and the bookings, its page
    tells visitors it was cancelled, its people hear it once each; restored, it is a draft again."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def login(self, persona):
        self.client.force_login(self.data.profile(persona).user)

    def cancel(self, event, persona='manager'):
        self.login(persona)
        return self.client.post(reverse('event-manage-cancel', args=[event.slug]))

    def test_the_panel_offers_it_to_the_managers(self):
        event = self.data.event
        self.login('manager')
        panel = self.client.get(reverse('event-manage', args=[event.slug]))
        self.assertContains(panel, reverse('event-manage-cancel', args=[event.slug]))
        self.assertContains(panel, italian('Danger Zone'))
        page = self.client.get(reverse('event-manage-cancel', args=[event.slug]))
        self.assertContains(page, italian('Cancel the event?'))
        self.assertContains(page, italian('Whoever opens its link will see that it was cancelled.'))

    def test_only_its_managers_cancel_it(self):
        event = self.data.event
        for persona in ('player', 'member', 'organizer'):
            self.assertEqual(self.cancel(event, persona).status_code, 403)
        event.refresh_from_db()
        self.assertEqual(event.status, Event.PUBLISHED)

    def test_cancelling_tells_its_people_once_and_hides_it(self):
        event, player = self.data.event, self.data.player
        audience = event_audience(event)
        self.assertIn(player.pk, audience)
        self.assertRedirects(self.cancel(event), reverse('event-manage', args=[event.slug]))
        event.refresh_from_db()
        self.assertEqual((event.status, event.status_before_cancellation, event.cancelled_by),
                         (Event.CANCELLED, Event.PUBLISHED, self.data.manager))
        notified = Notification.objects.filter(notification_type=NotificationType.EVENT_CANCELLED, event=event)
        self.assertEqual(sorted(notified.values_list('recipient_id', flat=True)),
                         sorted(audience - {self.data.manager.pk}))
        self.assertEqual(notified.filter(recipient=player).count(), 1)  # one, however many tables
        self.assertEqual(mail.outbox, [])
        self.assertFalse(Table.objects.public().filter(event=event).exists())
        self.client.force_login(player.user)
        self.assertContains(self.client.get(reverse('account-notifications')), event.get_absolute_url())

    def test_its_page_says_it_was_cancelled(self):
        event = self.data.event
        table = self.data.tables['event']
        self.cancel(event)
        for persona in (None, 'player'):
            self.client.logout()
            if persona:
                self.login(persona)
            for url in (event.get_absolute_url(), reverse('event-program', args=[event.slug]),
                        reverse('event_table_detail', args=[event.slug, table.slug])):
                response = self.client.get(url)
                self.assertContains(response, italian('The organizers cancelled this event.'), status_code=410)
                self.assertNotContains(response, reverse('event-join', args=[event.slug]), status_code=410)
        self.login('manager')
        page = self.client.get(event.get_absolute_url())
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, italian('Only its managers see this page: whoever else opens the link sees '
                                          'that the event was cancelled.'))

    def test_a_cancelled_draft_stays_hidden(self):
        draft = self.data.draft_event
        self.assertEqual(self.cancel(draft).status_code, 302)
        draft.refresh_from_db()
        self.assertTrue(draft.is_cancelled and not draft.cancelled_publicly)
        self.client.logout()
        self.assertEqual(self.client.get(draft.get_absolute_url()).status_code, 404)
        self.assertFalse(Notification.objects.filter(event=draft).exists())

    def test_restoring_brings_back_a_draft(self):
        event = self.data.event
        self.cancel(event)
        self.assertContains(self.client.get(reverse('event-manage', args=[event.slug])),
                            reverse('event-manage-restore', args=[event.slug]))
        # A cancelled event is restored first, never published straight away
        self.client.post(reverse('event-manage-publish', args=[event.slug]))
        event.refresh_from_db()
        self.assertEqual(event.status, Event.CANCELLED)
        self.client.post(reverse('event-manage-restore', args=[event.slug]))
        event.refresh_from_db()
        self.assertEqual((event.status, event.cancelled_at, event.status_before_cancellation),
                         (Event.DRAFT, None, ''))
        self.client.post(reverse('event-manage-publish', args=[event.slug]))
        event.refresh_from_db()
        self.assertEqual(event.status, Event.PUBLISHED)

    def test_a_past_event_is_not_cancelled(self):
        event = self.data.event
        EventDate.objects.filter(event=event).update(date=timezone.localdate() - datetime.timedelta(days=3))
        self.login('manager')
        panel = self.client.get(reverse('event-manage', args=[event.slug]))
        self.assertNotContains(panel, reverse('event-manage-cancel', args=[event.slug]))
        self.assertContains(panel, italian('This event has already taken place.'))
        self.cancel(event)
        event.refresh_from_db()
        self.assertEqual(event.status, Event.PUBLISHED)


class FestivalCancellationTest(TestCase):
    """Only a festival's owner cancels it: its initiatives are unlinked and stay their locations'
    events, their managers and its people hear it."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_the_owner_cancels_it(self):
        master = self.data.manifestation
        initiatives = list(master.events.all())
        self.assertTrue(initiatives)
        audience = festival_audience(master)
        self.client.force_login(self.data.organizer.user)
        self.assertContains(self.client.get(reverse('master-event-manage', args=[master.slug])),
                            reverse('master-event-cancel', args=[master.slug]))
        self.client.post(reverse('master-event-cancel', args=[master.slug]))
        master.refresh_from_db()
        self.assertEqual(master.status, MasterEvent.CANCELLED)
        self.assertFalse(master.events.exists())
        for event in initiatives:
            event.refresh_from_db()
            self.assertNotEqual(event.status, Event.CANCELLED)
        notified = Notification.objects.filter(notification_type=NotificationType.FESTIVAL_CANCELLED,
                                               master_event=master)
        self.assertTrue(notified.filter(recipient=self.data.manager, event__in=initiatives).exists())
        self.assertEqual(set(notified.filter(event=None).values_list('recipient_id', flat=True)),
                         audience - {self.data.organizer.pk})

        self.client.logout()
        response = self.client.get(master.get_absolute_url())
        self.assertContains(response, italian('The organizers cancelled this festival.'), status_code=410)

        self.client.force_login(self.data.organizer.user)
        self.client.post(reverse('master-event-restore', args=[master.slug]))
        master.refresh_from_db()
        self.assertEqual(master.status, Event.DRAFT)

    def test_its_other_managers_cannot(self):
        master = self.data.manifestation
        master.managers.add(self.data.manager)
        self.client.force_login(self.data.manager.user)
        panel = self.client.get(reverse('master-event-manage', args=[master.slug]))
        self.assertNotContains(panel, reverse('master-event-cancel', args=[master.slug]))
        self.assertContains(panel, italian('Only its owner can cancel the festival.'))
        self.assertEqual(self.client.post(reverse('master-event-cancel', args=[master.slug])).status_code, 403)
        master.refresh_from_db()
        self.assertEqual(master.status, Event.PUBLISHED)
