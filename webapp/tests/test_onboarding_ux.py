"""Onboarding UX: OTP email verification, anti-spam gating, OAuth profile defaults, ?next=, push opt-in."""
from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_recaptcha.fields import ReCaptchaField

from webapp.emails import send_user_email_verification_code
from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import EmailVerificationCode, LocationFollower, UserProfile
from webapp.pipeline import create_user_profile
from webapp.services import email_verification
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_signup import PASSWORD


class EmailVerificationOTPTest(TestCase):
    def setUp(self):
        cache.clear()
        self.profile = UserProfileFactory(is_email_verified=False)
        self.client.force_login(self.profile.user)
        self.verify_url = reverse('email-verify-code')
        self.resend_url = reverse('send_email_verification_code')

    def test_valid_6_digit_code_verifies_and_redirects_to_next(self):
        code, remaining = email_verification.issue_verification_code(self.profile, force=True)
        self.assertEqual(remaining, 0)
        self.assertEqual(len(code), 6)

        target = reverse('locations-index')
        response = self.client.post(f'{self.verify_url}?next={target}', {'code': f' {code[:3]} {code[3:]} '})
        self.assertRedirects(response, target)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.is_email_verified)
        self.assertFalse(EmailVerificationCode.objects.filter(user_profile=self.profile).exists())

    def test_invalid_code_locks_out_after_5_attempts(self):
        code, _ = email_verification.issue_verification_code(self.profile, force=True)
        wrong = '000000' if code != '000000' else '111111'
        for _ in range(4):
            self.client.post(self.verify_url, {'code': wrong})
            self.assertTrue(EmailVerificationCode.objects.filter(user_profile=self.profile).exists())

        # 5th wrong attempt locks the code: the right one no longer works
        self.client.post(self.verify_url, {'code': wrong})
        self.assertEqual(email_verification.verify_code(self.profile, code), 'too_many_attempts')
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.is_email_verified)

    def test_lockout_keeps_the_resend_cooldown(self):
        email_verification.issue_verification_code(self.profile, force=True)
        for _ in range(5):
            self.client.post(self.verify_url, {'code': 'wrong'})
        mail.outbox.clear()
        self.client.post(self.resend_url)
        self.assertEqual(mail.outbox, [])

        # After the cooldown a new code unlocks the verification
        EmailVerificationCode.objects.filter(user_profile=self.profile).update(
            sent_at=timezone.now() - timedelta(seconds=61),
        )
        self.client.post(self.resend_url)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(email_verification.verify_code(self.profile, 'wrong'), 'invalid')

    def test_text_email_is_not_html_escaped(self):
        self.profile.nickname = "D'Artagnan"
        send_user_email_verification_code(self.profile, next_url='/search/?a=1&b=2')
        self.assertIn("D'Artagnan", mail.outbox[-1].body)
        self.assertNotIn('&amp;', mail.outbox[-1].body)

    def test_expired_code_and_email_change_reject_verification(self):
        code, _ = email_verification.issue_verification_code(self.profile, force=True)
        EmailVerificationCode.objects.filter(user_profile=self.profile).update(
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        self.assertEqual(email_verification.verify_code(self.profile, code), 'expired')

        code2, _ = email_verification.issue_verification_code(self.profile, force=True)
        self.profile.user.email = 'changed@example.com'
        self.profile.user.save(update_fields=['email'])
        self.assertEqual(email_verification.verify_code(self.profile, code2), 'expired')

    def test_resend_enforces_60s_cooldown_and_requires_post(self):
        # GET is rejected
        self.assertEqual(self.client.get(self.resend_url).status_code, 405)

        # Clear initial signup OTP so the first resend goes through
        EmailVerificationCode.objects.filter(user_profile=self.profile).delete()
        mail.outbox.clear()
        self.client.post(self.resend_url)
        self.assertEqual(len(mail.outbox), 1)
        # Immediate second resend is blocked by cooldown
        self.client.post(self.resend_url)
        self.assertEqual(len(mail.outbox), 1)

        # Once 61 seconds pass, resend works again
        EmailVerificationCode.objects.filter(user_profile=self.profile).update(
            sent_at=timezone.now() - timedelta(seconds=61),
        )
        self.client.post(self.resend_url)
        self.assertEqual(len(mail.outbox), 2)


class AntiSpamCapabilityGatingTest(TestCase):
    def setUp(self):
        self.location = LocationFactory(creator=UserProfileFactory(), enable_membership=True)
        self.unverified = UserProfileFactory(is_email_verified=False)
        self.client.force_login(self.unverified.user)

    def test_unverified_user_can_follow_but_not_create_location_or_request_membership(self):
        # Following is allowed immediately (no public content or emails to others)
        follow_url = reverse('follow-location', args=[self.location.slug])
        self.client.post(follow_url)
        self.assertTrue(LocationFollower.objects.filter(user_profile=self.unverified, location=self.location).exists())

        # Creating a location redirects to OTP verification preserving `next`
        create_url = reverse('location-create')
        self.assertRedirects(
            self.client.get(create_url),
            reverse('email-verify-code', query={'next': create_url}),
        )

        # Requesting membership redirects to OTP verification preserving `next`
        req_url = reverse('location-request-membership', args=[self.location.slug])
        self.assertRedirects(
            self.client.get(req_url),
            reverse('email-verify-code', query={'next': req_url}),
        )

    @patch.object(ReCaptchaField, 'validate', lambda self, value: None)
    def test_signup_rate_limit_blocks_excessive_attempts(self):
        cache.clear()
        self.client.logout()
        with patch.object(email_verification, 'SIGNUP_RATE_LIMIT', 1):
            self.client.post(reverse('signup'), {
                'email': 'first@example.com', 'password': PASSWORD, 'nickname': 'firstuser',
                'g-recaptcha-response': 'token',
            })
            self.client.logout()
            response = self.client.post(reverse('signup'), {
                'email': 'second@example.com', 'password': PASSWORD, 'nickname': 'seconduser',
                'g-recaptcha-response': 'token',
            })
            self.assertRedirects(response, reverse('signup'))
            self.assertFalse(User.objects.filter(email='second@example.com').exists())


    def test_signup_rate_limit_ignores_forged_addresses(self):
        cache.clear()
        with patch.object(email_verification, 'SIGNUP_RATE_LIMIT', 2):
            allowed = [
                email_verification.check_signup_rate_limit(
                    RequestFactory().post('/', HTTP_X_FORWARDED_FOR=f'10.0.0.{n}, 93.184.216.34'))
                for n in range(3)
            ]
        self.assertEqual(allowed, [True, True, False])


class OAuthProfileAndNavigationUXTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_google_signup_creates_clean_profile_without_change_me(self):
        user = User.objects.create_user(username='google@example.com', email='google@example.com')
        backend = Mock()
        backend.name = 'google-oauth2'
        create_user_profile(backend, user, response={})

        profile = UserProfile.objects.get(user=user)
        self.assertEqual(profile.address, '')
        self.assertEqual(profile.city, '')
        self.assertIsNone(profile.latitude)
        self.assertIsNone(profile.longitude)

        # Home checklist marks `city` as NOT done and never shows "Change Me"
        self.client.force_login(user)
        response = self.client.get(reverse('home'))
        steps = {key: done for key, done, _url in response.context['getting_started']}
        self.assertFalse(steps['city'])
        self.assertFalse(steps['follow'])
        self.assertNotContains(response, 'Change Me')

    def test_navigation_preserves_next_on_location_page_and_shows_mobile_login(self):
        loc_url = reverse('location-detail', args=[self.data.circolo.slug])
        response = self.client.get(loc_url)
        expected_login = reverse('login', query={'next': loc_url})
        expected_signup = reverse('signup', query={'next': loc_url})
        self.assertContains(response, expected_login)
        self.assertContains(response, expected_signup)

    @override_settings(VAPID_PUBLIC_KEY='test-vapid-key')
    def test_push_prompt_is_not_fired_cold_and_shows_after_follow(self):
        self.client.force_login(self.data.newcomer.user)
        loc_url = reverse('location-detail', args=[self.data.negozio.slug])

        # Cold load never auto-prompts Notification.requestPermission()
        cold = self.client.get(loc_url)
        self.assertContains(cold, "Notification.permission === 'granted'")
        self.assertNotContains(cold, "Notification.permission !== 'denied'")
        self.assertNotContains(cold, 'id="push-soft-prompt"')

        # After following, the contextual soft-prompt is rendered once
        response = self.client.post(reverse('follow-location', args=[self.data.negozio.slug]), follow=True)
        self.assertContains(response, 'id="push-soft-prompt"')
        self.assertNotContains(self.client.get(loc_url), 'id="push-soft-prompt"')
