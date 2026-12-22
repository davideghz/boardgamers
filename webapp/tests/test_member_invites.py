from datetime import timedelta
from unittest import mock
from urllib.parse import quote

from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import LocationFollower, Member, MemberClaimDismissal
from webapp.services import memberships as memberships_service
from webapp.services.ui_personas import PERSONAS, seed_ui_personas


class MemberEmailInviteFlowTest(TestCase):
    def setUp(self):
        translation.activate('it')
        self.addCleanup(translation.deactivate)
        self.manager = UserProfileFactory(preferred_language='it', is_email_verified=True)
        self.location = LocationFactory(creator=self.manager, enable_membership=True)
        self.member = Member.objects.create(
            location=self.location,
            first_name='Giulia',
            last_name='Bianchi',
            fiscal_code='BNCGLI92C55F205X',
            email='giulia.club@example.com',
            address='Via Segreta 99',
        )

    def test_single_invite_email_cooldown_and_email_change_invalidates_old_link(self):
        self.client.force_login(self.manager.user)
        detail_url = reverse('location-member-detail', kwargs={
            'slug': self.location.slug, 'member_uuid': self.member.uuid,
        })
        invite_url = reverse('location-member-send-invite', kwargs={
            'slug': self.location.slug, 'member_uuid': self.member.uuid,
        })

        detail = self.client.get(detail_url)
        self.assertContains(detail, invite_url)

        # Send single invite
        resp = self.client.post(invite_url)
        self.assertRedirects(resp, detail_url)
        self.member.refresh_from_db()
        self.assertIsNotNone(self.member.invite_sent_at)
        self.assertEqual(len(mail.outbox), 1)
        sent_mail = mail.outbox[0]
        self.assertEqual(sent_mail.to, ['giulia.club@example.com'])
        self.assertIn(self.location.name, sent_mail.subject)
        # Sensitive personal data is never leaked into the invite email
        self.assertNotIn('BNCGLI92C55F205X', sent_mail.body)
        self.assertNotIn('Via Segreta 99', sent_mail.body)

        old_token = memberships_service.make_member_invite_token(self.member)

        # Immediate resend is blocked by 7-day cooldown
        self.client.post(invite_url)
        self.assertEqual(len(mail.outbox), 1)

        # Fixing a typo in email resets cooldown and invalidates the old token
        self.client.post(detail_url, {
            'first_name': 'Giulia',
            'last_name': 'Bianchi',
            'email': 'giulia.fixed@example.com',
            'fiscal_code': 'BNCGLI92C55F205X',
        })
        self.member.refresh_from_db()
        self.assertIsNone(self.member.invite_sent_at)
        self.assertIsNone(memberships_service.resolve_member_invite(self.location, old_token))

        # Manager can immediately resend to the corrected email
        self.client.post(invite_url)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, ['giulia.fixed@example.com'])

    def test_accept_invite_links_account_with_different_email_and_auto_follows(self):
        token = memberships_service.make_member_invite_token(self.member)
        accept_url = reverse('location-accept-member-invite', kwargs={
            'slug': self.location.slug, 'token': token,
        })

        # Anonymous landing shows first name and location, never sensitive data, and never mutates
        anon_resp = self.client.get(accept_url)
        self.assertEqual(anon_resp.status_code, 200)
        self.assertEqual(anon_resp.context['state'], 'anonymous')
        self.assertContains(anon_resp, 'Giulia')
        self.assertNotContains(anon_resp, 'BNCGLI92C55F205X')
        self.assertNotContains(anon_resp, 'giulia.club@example.com')
        self.assertContains(anon_resp, f'?next={quote(accept_url, safe="")}')
        self.member.refresh_from_db()
        self.assertIsNone(self.member.user_profile_id)

        # Anonymous POST redirects to login with ?next=
        anon_post = self.client.post(accept_url)
        self.assertEqual(anon_post.status_code, 302)
        self.assertIn(reverse('login'), anon_post['Location'])

        # Signed-in user with a completely different email (e.g. personal Gmail)
        user_profile = UserProfileFactory(nickname='giulia_g', is_email_verified=False)
        user_profile.user.email = 'personal.gmail@example.com'
        user_profile.user.save(update_fields=['email'])
        MemberClaimDismissal.objects.create(user_profile=user_profile, member=self.member)

        self.client.force_login(user_profile.user)
        # GET renders confirmation without linking yet
        ready_resp = self.client.get(accept_url)
        self.assertEqual(ready_resp.status_code, 200)
        self.assertEqual(ready_resp.context['state'], 'ready')
        self.member.refresh_from_db()
        self.assertIsNone(self.member.user_profile_id)

        # POST links member, clears dismissals, auto-follows location, and arms push soft-prompt
        post_resp = self.client.post(accept_url)
        self.assertTrue(self.client.session.get('prompt_push'))
        self.assertRedirects(post_resp, reverse('location-detail', kwargs={'slug': self.location.slug}))
        self.member.refresh_from_db()
        self.assertEqual(self.member.user_profile_id, user_profile.pk)
        self.assertTrue(LocationFollower.objects.filter(location=self.location, user_profile=user_profile).exists())
        self.assertFalse(MemberClaimDismissal.objects.filter(member=self.member).exists())

        # Re-opening as the same user shows already_linked_to_me
        again = self.client.get(accept_url)
        self.assertEqual(again.context['state'], 'already_linked_to_me')

        # Opening as another user shows already_linked_other
        other = UserProfileFactory()
        self.client.force_login(other.user)
        other_resp = self.client.get(accept_url)
        self.assertEqual(other_resp.context['state'], 'already_linked_other')

    def test_accept_invite_rejects_expired_wrong_location_and_already_member_user(self):
        token = memberships_service.make_member_invite_token(self.member)

        # Wrong location slug
        other_loc = LocationFactory(creator=self.manager)
        wrong_loc_url = reverse('location-accept-member-invite', kwargs={
            'slug': other_loc.slug, 'token': token,
        })
        self.assertEqual(self.client.get(wrong_loc_url).context['state'], 'invalid')

        # Tampered token
        bad_url = reverse('location-accept-member-invite', kwargs={
            'slug': self.location.slug, 'token': token + 'x',
        })
        self.assertEqual(self.client.get(bad_url).context['state'], 'invalid')

        # Expired token (>30 days)
        accept_url = reverse('location-accept-member-invite', kwargs={
            'slug': self.location.slug, 'token': token,
        })
        with mock.patch.object(memberships_service, 'MEMBER_INVITE_MAX_AGE', -1):
            self.assertEqual(self.client.get(accept_url).context['state'], 'invalid')

        # User already has another Member record at the same location
        existing_user = UserProfileFactory()
        Member.objects.create(location=self.location, user_profile=existing_user, first_name='Altro', last_name='Socio')
        self.client.force_login(existing_user.user)
        self.assertEqual(self.client.get(accept_url).context['state'], 'user_already_member')
        post_resp = self.client.post(accept_url)
        self.assertEqual(post_resp.status_code, 200)
        self.assertEqual(post_resp.context['state'], 'user_already_member')
        self.member.refresh_from_db()
        self.assertIsNone(self.member.user_profile_id)

    def test_bulk_invites_respects_daily_quota_batch_limit_cooldown_and_tenant_scope(self):
        self.client.force_login(self.manager.user)
        bulk_url = reverse('location-manage-members-invites', kwargs={'slug': self.location.slug})

        m2 = Member.objects.create(location=self.location, first_name='Luca', last_name='Verdi', email='luca@example.com')
        m3 = Member.objects.create(location=self.location, first_name='Sara', last_name='Neri', email='sara@example.com')
        # Recently invited (within last 24h -> both on 7-day cooldown and counts toward daily quota)
        m_cd = Member.objects.create(
            location=self.location, first_name='Paolo', last_name='Blu',
            email='paolo@example.com', invite_sent_at=timezone.now() - timedelta(hours=2),
        )
        # No email -> not listed
        Member.objects.create(location=self.location, first_name='Senza', last_name='Email')
        # Foreign location member -> ignored even if UUID is submitted
        other_loc = LocationFactory(creator=self.manager)
        foreign = Member.objects.create(location=other_loc, first_name='Esterno', last_name='Club', email='ext@example.com')

        page = self.client.get(bulk_url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['eligible_count'], 3)
        self.assertEqual(len(page.context['rows']), 4)  # includes m_cd as disabled

        # Enforce daily quota = 3 (1 already sent via m_cd in last 24h -> only 2 remaining!)
        with mock.patch.object(memberships_service, 'MAX_INVITES_PER_LOCATION_PER_DAY', 3):
            resp = self.client.post(bulk_url, {
                'members': [str(self.member.uuid), str(m2.uuid), str(m3.uuid), str(m_cd.uuid), str(foreign.uuid)],
            })
        self.assertRedirects(resp, bulk_url)
        self.assertEqual(len(mail.outbox), 2)
        foreign.refresh_from_db()
        self.assertIsNone(foreign.invite_sent_at)


class MemberInvitePermissionsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.unlinked = Member.objects.create(
            location=cls.data.circolo,
            first_name='Invitato',
            last_name='Demo',
            email='invitato@example.com',
        )

    def test_only_location_managers_can_send_member_invites(self):
        slug = self.data.circolo.slug
        bulk_url = reverse('location-manage-members-invites', kwargs={'slug': slug})
        single_url = reverse('location-member-send-invite', kwargs={
            'slug': slug, 'member_uuid': self.unlinked.uuid,
        })

        # Anonymous -> login redirect
        self.assertEqual(self.client.get(bulk_url).status_code, 302)
        self.assertEqual(self.client.post(bulk_url).status_code, 302)
        self.assertEqual(self.client.post(single_url).status_code, 302)

        # Non-manager personas -> 403
        for persona in PERSONAS:
            if persona == 'manager':
                continue
            self.client.force_login(self.data.profile(persona).user)
            with self.subTest(persona=persona):
                self.assertEqual(self.client.get(bulk_url).status_code, 403)
                self.assertEqual(self.client.post(bulk_url).status_code, 403)
                self.assertEqual(self.client.post(single_url).status_code, 403)

        # Manager -> allowed
        self.client.force_login(self.data.profile('manager').user)
        self.assertEqual(self.client.get(bulk_url).status_code, 200)
