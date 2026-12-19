"""In-app, email, and push notifications for membership requests and approval/rejection decisions."""
import datetime

from django.core import mail
from django.test import TestCase
from django.urls import reverse

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.management.commands.send_push_notifications import SUPPORTED_TYPES, _build_payload
from webapp.models import Member, Membership, Notification, NotificationType
from webapp.services.memberships import notify_membership_decision, notify_membership_request


class MembershipNotificationsTest(TestCase):
    def setUp(self):
        self.owner = UserProfileFactory(preferred_language='it')
        self.co_manager = UserProfileFactory(preferred_language='en')
        self.location = LocationFactory(creator=self.owner, enable_membership=True)
        self.location.managers.add(self.co_manager)
        self.applicant = UserProfileFactory(preferred_language='it')
        self.request_url = reverse('location-request-membership', args=[self.location.slug])

    def test_membership_request_notifies_all_managers_in_app_email_and_push(self):
        self.client.force_login(self.applicant.user)
        mail.outbox.clear()

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.request_url, {
                'first_name': 'Mario', 'last_name': 'Rossi',
                'email': self.applicant.user.email, 'notes': 'Socio dal 2024',
                'follow_location': 'on',
            })

        member = Member.objects.get(location=self.location, user_profile=self.applicant)
        notifs = list(Notification.objects.filter(notification_type=NotificationType.MEMBERSHIP_REQUEST))
        self.assertEqual({n.recipient_id for n in notifs}, {self.owner.pk, self.co_manager.pk})

        expected_path = reverse('location-member-detail', args=[self.location.slug, member.uuid])
        for n in notifs:
            self.assertEqual(n.link_path, expected_path)
            payload = _build_payload(n)
            self.assertTrue(payload['url'].endswith(expected_path))
            self.assertIn('Mario Rossi', payload['body'])

        self.assertIn(NotificationType.MEMBERSHIP_REQUEST, SUPPORTED_TYPES)
        self.assertEqual(len(mail.outbox), 2)
        by_to = {m.to[0]: m for m in mail.outbox}
        self.assertIn('Nuova richiesta di adesione', by_to[self.owner.user.email].subject)
        self.assertIn('New membership request', by_to[self.co_manager.user.email].subject)

        # Notification appears clickable in manager's notifications list
        self.client.force_login(self.owner.user)
        self.assertContains(self.client.get(reverse('account-notifications')), f'href="{expected_path}"')

    def test_text_emails_are_not_html_escaped(self):
        self.location.name = "L'Arca"
        self.location.save()
        member = Member.objects.create(
            location=self.location, user_profile=self.applicant, first_name="Dell'Orto", last_name='Rossi')
        membership = Membership.objects.create(member=member, status=Membership.PENDING, notes="Un'amica")
        mail.outbox.clear()
        notify_membership_request(membership)
        notify_membership_decision(membership, approved=True)
        notify_membership_decision(membership, approved=False)
        self.assertEqual(len(mail.outbox), 4)
        for message in mail.outbox:
            self.assertIn("L'Arca", message.body)
            self.assertNotIn('&#x27;', message.body)
        self.assertIn("Dell'Orto", mail.outbox[0].body)
        # The HTML version still escapes what users write
        self.assertIn('Dell&#x27;Orto', mail.outbox[0].alternatives[0][0])

    def test_approving_membership_notifies_member(self):
        member = Member.objects.create(
            location=self.location, user_profile=self.applicant, first_name='Mario', last_name='Rossi',
        )
        Membership.objects.create(member=member, status=Membership.PENDING)
        approve_url = reverse('location-approve-membership', args=[self.location.slug, member.uuid])

        self.client.force_login(self.owner.user)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(approve_url, {
                'action': 'approve',
                'start_date': datetime.date.today().isoformat(),
                'end_date': (datetime.date.today() + datetime.timedelta(days=365)).isoformat(),
            })

        notif = Notification.objects.get(
            recipient=self.applicant, notification_type=NotificationType.MEMBERSHIP_APPROVED,
        )
        location_url = reverse('location-detail', args=[self.location.slug])
        self.assertEqual(notif.link_path, location_url)
        self.assertIn(NotificationType.MEMBERSHIP_APPROVED, SUPPORTED_TYPES)
        self.assertTrue(_build_payload(notif)['url'].endswith(location_url))

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.applicant.user.email])
        self.assertIn('Adesione approvata', mail.outbox[0].subject)

        self.client.force_login(self.applicant.user)
        self.assertContains(
            self.client.get(reverse('account-notifications')),
            f'href="{location_url}"',
        )

    def test_rejecting_membership_notifies_member(self):
        member = Member.objects.create(
            location=self.location, user_profile=self.applicant, first_name='Mario', last_name='Rossi',
        )
        Membership.objects.create(member=member, status=Membership.PENDING)
        approve_url = reverse('location-approve-membership', args=[self.location.slug, member.uuid])

        self.client.force_login(self.owner.user)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(approve_url, {'action': 'reject'})

        notif = Notification.objects.get(
            recipient=self.applicant, notification_type=NotificationType.MEMBERSHIP_REJECTED,
        )
        self.assertEqual(notif.link_path, reverse('account-memberships'))
        self.assertIn(NotificationType.MEMBERSHIP_REJECTED, SUPPORTED_TYPES)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.applicant.user.email])
