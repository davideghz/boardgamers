"""The notification preferences page, per persona, and the notifications about events and festivals
behind it: «Nuovo evento», the cancellations' emails, the festival links in the app, and how their
emails leave (at once, or in bulk through SES with a template per language)."""
import io
import json
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from webapp.management.commands.send_push_notifications import _build_payload
from webapp.models import Event, LocationFollower, MasterEventLinkRequest, Notification, NotificationType, UserProfile
from webapp.services.master_events import ACCEPT, decide_link_request
from webapp.services.new_events import notify_new_event, notify_new_festival
from webapp.services.notification_emails import deliver
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

PAGE = reverse('account-notifications-edit')
SES_SETTINGS = {'AWS_SES_REGION_NAME': 'eu', 'AWS_SES_ACCESS_KEY_ID': 'key', 'AWS_SES_SECRET_ACCESS_KEY': 'secret'}


class NotificationPreferencesPageTest(TestCase):
    """Each persona gets the sections that concern them; every switch saves at once and a save never
    resets what the page doesn't show."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def page(self, persona):
        self.client.force_login(self.data.profile(persona).user)
        return self.client.get(PAGE)

    def test_sections_per_persona(self):
        management = italian('Festivals and initiatives')
        for persona, manages in (('newcomer', False), ('player', False), ('member', False), ('manager', True),
                                 ('organizer', True), ('admin', False)):
            with self.subTest(persona):
                page = self.page(persona)
                self.assertContains(page, italian('Tables'))
                self.assertContains(page, italian('Events and festivals'))
                self.assertContains(page, italian('Event or festival cancelled'))
                self.assertContains(page, italian('Always'))
                if manages:
                    self.assertContains(page, management)
                    self.assertContains(page, 'name="notification_festival_links"')
                else:
                    self.assertNotContains(page, management)
                    self.assertNotContains(page, 'name="notification_festival_links"')
                self.assertNotContains(page, 'notification_leaderboard')

    def test_who_follows_nothing_is_told_how(self):
        hint = italian("You don't follow any location yet: follow one to hear about its tables and events.")
        self.assertContains(self.page('newcomer'), hint)
        self.assertNotContains(self.page('player'), hint)

    def test_a_switch_saves_in_the_background(self):
        player = self.data.player
        self.page('player')
        response = self.client.post(PAGE, {'notification_new_event': 'on', 'push_notification_new_table': 'on'},
                                    HTTP_X_REQUESTED_WITH='fetch')
        self.assertEqual(response.status_code, 204)
        player.refresh_from_db()
        self.assertTrue(player.notification_new_event)
        self.assertTrue(player.push_notification_new_table)
        self.assertFalse(player.push_notification_new_event)
        # What the page doesn't show stays as it was
        self.assertTrue(player.notification_leaderboard_update)
        self.assertFalse(player.notification_festival_links)

    def test_without_javascript_the_button_saves_and_comes_back(self):
        self.page('manager')
        response = self.client.post(PAGE, {'notification_festival_links': 'on'})
        self.assertRedirects(response, PAGE)
        self.data.manager.refresh_from_db()
        self.assertTrue(self.data.manager.notification_festival_links)

    def test_without_an_email_the_push_still_save(self):
        newcomer = self.data.newcomer
        newcomer.user.email = ''
        newcomer.user.save(update_fields=['email'])
        UserProfile.objects.filter(pk=newcomer.pk).update(notification_new_table=True)
        page = self.page('newcomer')
        self.assertContains(page, italian('Add an email address to receive them there too.'))
        self.assertContains(page, 'name="notification_new_table" class="sr-only peer"\n       '
                                  'aria-describedby="id_notification_new_table-help" disabled')
        self.client.post(PAGE, {'push_notification_new_event': 'on'}, HTTP_X_REQUESTED_WITH='fetch')
        newcomer.refresh_from_db()
        self.assertTrue(newcomer.push_notification_new_event)
        self.assertTrue(newcomer.notification_new_table)  # disabled: kept


class NewEventNotificationTest(TestCase):
    """«Nuovo evento»: the followers of its locations hear about it once, never who published it."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def new_events(self, **filters):
        return Notification.objects.filter(notification_type=NotificationType.NEW_EVENT, **filters)

    def test_publishing_tells_the_followers_once(self):
        data = self.data
        event = data.draft_event  # the Associazione's, which the member follows
        self.client.force_login(data.manager.user)
        Event.objects.filter(pk=event.pk).update(description='Una serata di giochi.')
        self.client.post(reverse('event-manage-publish', args=[event.slug]))
        event.refresh_from_db()
        self.assertEqual(event.status, Event.PUBLISHED)
        self.assertEqual(list(self.new_events(event=event).values_list('recipient', flat=True)), [data.member.pk])
        notify_new_event(event, data.manager)  # published again: nobody twice
        self.assertEqual(self.new_events(event=event).count(), 1)

    def test_the_followers_of_its_sponsors_and_not_who_publishes(self):
        data = self.data
        event = data.night  # the Associazione's
        event.sponsor_locations.add(data.negozio)
        LocationFollower.objects.create(user_profile=data.manager, location=data.negozio)
        notify_new_event(event, data.manager)
        self.assertEqual(sorted(self.new_events(event=event).values_list('recipient', flat=True)),
                         sorted([data.member.pk, data.player.pk]))

    def test_a_festival_tells_the_followers_of_its_locations(self):
        data = self.data
        notify_new_festival(data.manifestation, data.organizer)
        recipients = set(self.new_events(master_event=data.manifestation, event__isnull=True)
                         .values_list('recipient', flat=True))
        self.assertIn(data.player.pk, recipients)  # follows the Negozio, at the fair
        notification = self.new_events(recipient=data.player).get()
        self.assertEqual(notification.title, italian('New festival'))

    def test_an_initiative_joining_tells_its_followers(self):
        data = self.data
        invitation = MasterEventLinkRequest.objects.get(event=data.invited_event)
        decide_link_request(invitation, data.manager.user, ACCEPT, side=MasterEventLinkRequest.EVENT)
        self.assertTrue(self.new_events(recipient=data.member, master_event=data.manifestation).exists())


class FestivalLinkNotificationTest(TestCase):
    """Invitations, requests and their answers reach the managers in the app; by email if they want."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_in_the_app_and_by_email_only_when_wanted(self):
        data = self.data
        UserProfile.objects.filter(pk=data.organizer.pk).update(notification_festival_links=True)
        invitation = MasterEventLinkRequest.objects.get(event=data.invited_event)
        with self.captureOnCommitCallbacks(execute=True):
            decide_link_request(invitation, data.manager.user, ACCEPT, side=MasterEventLinkRequest.EVENT)
        notification = Notification.objects.get(notification_type=NotificationType.FESTIVAL_LINK)
        self.assertEqual(notification.recipient, data.organizer)
        self.assertEqual(notification.message, Notification.LINK_INVITATION_ACCEPTED)
        self.assertEqual(notification.festival_link_url,
                         reverse('master-event-manage-events', args=[data.manifestation.slug]))
        self.assertEqual([message.to for message in mail.outbox], [[data.organizer.user.email]])

        request = MasterEventLinkRequest.objects.get(event=data.proposed_event)
        with self.captureOnCommitCallbacks(execute=True):
            decide_link_request(request, data.organizer.user, ACCEPT, side=MasterEventLinkRequest.MASTER)
        to_manager = Notification.objects.get(notification_type=NotificationType.FESTIVAL_LINK,
                                              recipient=data.manager)
        self.assertEqual(to_manager.festival_link_url, reverse('event-manage', args=[data.proposed_event.slug]))
        self.assertEqual(len(mail.outbox), 1)  # the manager turned the email off (the demo's default)
        self.client.force_login(data.manager.user)
        page = self.client.get(reverse('account-notifications'))
        self.assertContains(page, italian('Request accepted'))
        self.assertContains(page, to_manager.festival_link_url)


class EventEmailDeliveryTest(TestCase):
    """Few recipients: at once, in their language. More than the threshold: left to the bulk send."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def notify(self, profiles, notification_type=NotificationType.EVENT_CANCELLED):
        return [Notification.objects.create(recipient=profile, notification_type=notification_type,
                                            event=self.data.event, message=self.data.event.name).pk
                for profile in profiles]

    def test_few_leave_at_once_in_the_recipient_language(self):
        data = self.data
        UserProfile.objects.filter(pk=data.player.pk).update(preferred_language='en')
        ids = self.notify([data.player, data.member])
        deliver(ids)
        self.assertEqual(len(mail.outbox), 2)
        subjects = {message.to[0]: message.subject for message in mail.outbox}
        self.assertEqual(subjects[data.player.user.email], f'Event cancelled: {data.event.name}')
        self.assertEqual(subjects[data.member.user.email], f'Evento annullato: {data.event.name}')
        self.assertIn(data.event.get_absolute_url(), mail.outbox[0].body)
        self.assertFalse(Notification.objects.filter(pk__in=ids, sent=False).exists())

    @override_settings(EMAIL_BULK_THRESHOLD=1)
    def test_more_than_the_threshold_wait_for_the_bulk_send(self):
        ids = self.notify([self.data.player, self.data.member])
        deliver(ids)
        self.assertEqual(mail.outbox, [])
        self.assertEqual(Notification.objects.filter(pk__in=ids, sent=False).count(), 2)

    def test_who_turned_it_off_gets_none(self):
        ids = self.notify([self.data.player], NotificationType.NEW_EVENT)  # off in the demo
        deliver(ids)
        self.assertEqual(mail.outbox, [])
        self.assertTrue(Notification.objects.get(pk=ids[0]).sent)

    def test_cancelling_mails_its_people(self):
        data = self.data
        self.client.force_login(data.manager.user)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('event-manage-cancel', args=[data.event.slug]))
        recipients = Notification.objects.filter(notification_type=NotificationType.EVENT_CANCELLED)
        self.assertTrue(recipients.exists())
        self.assertEqual(sorted(message.to[0] for message in mail.outbox),
                         sorted(recipients.values_list('recipient__user__email', flat=True)))

    @override_settings(EMAIL_BULK_THRESHOLD=0, **SES_SETTINGS)
    def test_the_bulk_send_uses_the_template_of_each_language(self):
        data = self.data
        UserProfile.objects.filter(pk=data.player.pk).update(preferred_language='en')
        ids = self.notify([data.player, data.member])
        deliver(ids)
        client = mock.Mock()
        client.send_bulk_email.return_value = {'BulkEmailEntryResults': []}
        with mock.patch('webapp.management.commands.send_queued_notifications.boto3.client', return_value=client):
            call_command('send_queued_notifications', stdout=io.StringIO())
        calls = {call.kwargs['DefaultContent']['Template']['TemplateName']: call.kwargs['BulkEmailEntries']
                 for call in client.send_bulk_email.call_args_list}
        self.assertEqual(set(calls), {'EventNotification_en', 'EventNotification_it'})
        data_en = json.loads(calls['EventNotification_en'][0]['ReplacementEmailContent']['ReplacementTemplate']
                             ['ReplacementTemplateData'])
        self.assertEqual(data_en['subject_text'], f'Event cancelled: {data.event.name}')
        self.assertIn('title', data_en)
        self.assertFalse(Notification.objects.filter(pk__in=ids, sent=False).exists())

    @override_settings(**SES_SETTINGS)
    def test_setup_uploads_a_template_per_language(self):
        client = mock.Mock()
        client.exceptions.NotFoundException = type('NotFound', (Exception,), {})
        with mock.patch('webapp.management.commands.setup_ses_template.boto3.client', return_value=client):
            call_command('setup_ses_template', stdout=io.StringIO())
        created = {call.kwargs['TemplateName']: call.kwargs['TemplateContent']
                   for call in client.create_email_template.call_args_list}
        self.assertEqual(set(created), {f'{name}_{language}' for name in (
            'NewTableNotification', 'TablesAddedNotification', 'EventNotification') for language in ('en', 'it')})
        self.assertTrue(created['NewTableNotification_en']['Subject'].startswith('New table'))
        self.assertTrue(created['NewTableNotification_it']['Subject'].startswith('Nuovo tavolo'))
        self.assertEqual(created['EventNotification_it']['Subject'], '{{subject_text}}')
        self.assertIn('{{intro}}', created['EventNotification_it']['Html'])
        self.assertIn('{{intro_text}}', created['EventNotification_it']['Text'])
        self.assertIn('Quando:', created['EventNotification_it']['Html'])
        self.assertIn('When:', created['EventNotification_en']['Html'])

    def test_the_push_leads_to_the_event(self):
        notification = Notification.objects.get(pk=self.notify([self.data.player])[0])
        payload = _build_payload(notification)
        self.assertTrue(payload['url'].endswith(self.data.event.get_absolute_url()))
        self.assertEqual(payload['body'], self.data.event.name)
