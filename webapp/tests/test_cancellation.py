import datetime

from django.contrib.admin import site
from django.core import mail
from django.forms import modelform_factory
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext

from webapp.admin import EventAdmin, EventStatusForm
from webapp.management.commands.send_push_notifications import _build_payload
from webapp.models import Event, EventDate, Festival, Notification, NotificationType, Player, Table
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
        festival = self.data.festival
        initiatives = list(festival.events.all())
        self.assertTrue(initiatives)
        audience = festival_audience(festival)
        self.client.force_login(self.data.organizer.user)
        self.assertContains(self.client.get(reverse('festival-manage', args=[festival.slug])),
                            reverse('festival-cancel', args=[festival.slug]))
        self.client.post(reverse('festival-cancel', args=[festival.slug]))
        festival.refresh_from_db()
        self.assertEqual(festival.status, Festival.CANCELLED)
        self.assertFalse(festival.events.exists())
        for event in initiatives:
            event.refresh_from_db()
            self.assertNotEqual(event.status, Event.CANCELLED)
        notified = Notification.objects.filter(notification_type=NotificationType.FESTIVAL_CANCELLED,
                                               festival=festival)
        self.assertTrue(notified.filter(recipient=self.data.manager, event__in=initiatives).exists())
        self.assertEqual(set(notified.filter(event=None).values_list('recipient_id', flat=True)),
                         audience - {self.data.organizer.pk})

        self.client.logout()
        response = self.client.get(festival.get_absolute_url())
        self.assertContains(response, italian('The organizers cancelled this festival.'), status_code=410)

        self.client.force_login(self.data.organizer.user)
        self.client.post(reverse('festival-restore', args=[festival.slug]))
        festival.refresh_from_db()
        self.assertEqual(festival.status, Event.DRAFT)

    def test_its_other_managers_cannot(self):
        festival = self.data.festival
        festival.managers.add(self.data.manager)
        self.client.force_login(self.data.manager.user)
        panel = self.client.get(reverse('festival-manage', args=[festival.slug]))
        self.assertNotContains(panel, reverse('festival-cancel', args=[festival.slug]))
        self.assertContains(panel, italian('Only its owner can cancel the festival.'))
        self.assertEqual(self.client.post(reverse('festival-cancel', args=[festival.slug])).status_code, 403)
        festival.refresh_from_db()
        self.assertEqual(festival.status, Event.PUBLISHED)


class InitiativeCancellationTest(TestCase):
    """Cancelling one of a festival's initiatives tells the festival's managers (its owner among them)
    in the app, by email and by push, with a link to the festival's initiatives; who cancels is not
    told, and who is also among its people hears it once, as a manager. The admin cancels through the
    same service: its status field no longer does it."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.stand = cls.data.tables['fair'].event  # Negozio Demo in fiera, run by the manager
        cls.festival = cls.data.festival  # run by the organizer

    def notices(self, profile):
        return Notification.objects.filter(recipient=profile, notification_type=NotificationType.EVENT_CANCELLED,
                                           event=self.stand)

    def cancel(self):
        self.client.force_login(self.data.manager.user)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('event-manage-cancel', args=[self.stand.slug]))

    def test_the_festivals_managers_hear_it_once_and_where_to_look(self):
        organizer = self.data.organizer
        Player.objects.create(table=self.data.tables['fair'], user_profile=organizer)  # also among its people
        self.assertIn(organizer.pk, event_audience(self.stand))
        self.client.force_login(self.data.manager.user)
        confirm = self.client.get(reverse('event-manage-cancel', args=[self.stand.slug]))
        self.assertContains(confirm, italian('The managers of the festival %(name)s will be notified.')
                            % {'name': self.festival.name})
        mail.outbox.clear()
        self.cancel()

        notice = self.notices(organizer).get()  # one, as a manager
        self.assertTrue(notice.is_initiative_cancelled)
        initiatives = reverse('festival-manage-events', args=[self.festival.slug])
        self.assertEqual(notice.link_path, initiatives)
        self.assertFalse(self.notices(self.data.manager).exists())  # who cancels
        self.assertEqual(_build_payload(notice)['url'].split('://', 1)[1].split('/', 1)[1], initiatives.lstrip('/'))

        self.client.force_login(organizer.user)
        page = self.client.get(reverse('account-notifications'))
        self.assertContains(page, f'href="{initiatives}"')
        self.assertContains(page, italian('Initiative cancelled'))
        email = next(message for message in mail.outbox if organizer.user.email in message.to)
        with translation.override('it'):
            self.assertEqual(email.subject, gettext('Initiative cancelled: %(name)s') % {'name': self.stand.name})
        self.assertIn(initiatives, email.body)

    def test_who_cancels_is_not_told_even_as_a_festival_manager(self):
        self.festival.managers.add(self.data.manager)
        self.cancel()
        self.assertFalse(self.notices(self.data.manager).exists())
        self.assertTrue(self.notices(self.data.organizer).exists())

    def test_the_admin_cancels_with_the_action_not_the_status(self):
        stand, admin_user = self.stand, self.data.admin.user
        status_form = modelform_factory(Event, form=EventStatusForm, fields=['status'])
        self.assertFalse(status_form({'status': Event.CANCELLED}, instance=stand).is_valid())
        self.assertTrue(status_form({'status': Event.DRAFT}, instance=stand).is_valid())
        request = RequestFactory().get('/')
        request.user = admin_user
        self.assertTrue(issubclass(EventAdmin(Event, site).get_changelist_form(request), EventStatusForm))

        self.client.force_login(admin_user)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('admin:webapp_event_changelist'),
                             {'action': 'cancel', '_selected_action': [stand.pk]})
        stand.refresh_from_db()
        self.assertEqual(stand.status, Event.CANCELLED)
        self.assertTrue(self.notices(self.data.organizer).exists())
        self.assertFalse(status_form({'status': Event.DRAFT}, instance=stand).is_valid())  # restored by the action
