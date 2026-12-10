"""A visitor who signs up from a page comes back to it, through the login and the email check."""
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import translation
from django_recaptcha.fields import ReCaptchaField

from webapp.models import UserProfile
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_signup import PASSWORD

EMAIL = 'mario@example.com'
EXTERNAL = 'https://evil.example/'


@patch.object(ReCaptchaField, 'validate', lambda self, value: None)
class SignupReturnTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        # The URLs depend on the active language
        cls.enterClassContext(translation.override(settings.LANGUAGE_CODE))
        cls.data = seed_ui_personas()
        cls.table = cls.data.tables['upcoming']
        cls.page = reverse('table-detail', args=[cls.table.slug])

    def setUp(self):
        self.enterContext(translation.override(settings.LANGUAGE_CODE))

    def url(self, name, next_url=None):
        return reverse(name, query={'next': next_url or self.page})

    def signup(self, next_url=None):
        mail.outbox.clear()
        return self.client.post(self.url('signup', next_url), {
            'email': EMAIL, 'password1': PASSWORD, 'password2': PASSWORD, 'nickname': 'mario',
            'address': 'Via Roma 1, Milano', 'city': 'Milano', 'latitude': '45.4642',
            'longitude': '9.1900', 'g-recaptcha-response': 'token',
        })

    def login(self, next_url=None):
        return self.client.post(self.url('login', next_url), {'username': EMAIL, 'password': PASSWORD})

    def link(self):
        """The verification link of the last email, without the domain."""
        start = mail.outbox[-1].body.index(settings.DOMAIN_URL)
        link = urlsplit(mail.outbox[-1].body[start:].split()[0])
        return f'{link.path}?{link.query}' if link.query else link.path

    def verified(self):
        return UserProfile.objects.get(user__email=EMAIL).is_email_verified

    def test_the_pages_pass_the_destination_on(self):
        self.assertContains(self.client.get(self.url('login')), f'href="{self.url("signup")}"')
        signup = self.client.get(self.url('signup'))
        self.assertContains(signup, f'href="{self.url("login")}"')
        self.assertContains(signup, f'<input type="hidden" name="next" value="{self.page}">', html=True)

    def test_without_a_destination_the_links_stay_bare(self):
        self.assertContains(self.client.get(reverse('login')), f'href="{reverse("signup")}"')
        signup = self.client.get(reverse('signup'))
        self.assertContains(signup, f'href="{reverse("login")}"')
        self.assertNotContains(signup, 'name="next" value=""')

    def test_whole_journey_logging_in_before_opening_the_email(self):
        self.assertRedirects(self.signup(), self.url('login'))
        self.assertRedirects(self.login(), self.page)

        join = reverse('join_table', args=[self.table.slug])
        self.client.post(join)
        self.assertFalse(self.table.players.filter(user__email=EMAIL).exists())

        # The login must not have voided the link, and who is logged in lands on the table
        response = self.client.get(self.link(), follow=True)
        self.assertEqual(response.redirect_chain[-1][0], self.page)
        self.assertTrue(self.verified())

        self.client.post(join)
        self.assertTrue(self.table.players.filter(user__email=EMAIL).exists())

    def test_opening_the_email_before_logging_in(self):
        self.signup()
        self.assertRedirects(self.client.get(self.link()), self.url('login'))
        self.assertTrue(self.verified())

    def test_signup_without_a_destination(self):
        with patch.object(self, 'url', lambda name, next_url=None: reverse(name)):
            self.signup()
        self.assertNotIn('next', self.link())
        self.assertRedirects(self.client.get(self.link()), reverse('login'))

    def test_a_destination_with_query_and_fragment_survives(self):
        target = f'{self.page}?from=event&a=1#attend-dialog'
        self.assertRedirects(self.signup(target), self.url('login', target))
        self.assertRedirects(self.login(target), target, fetch_redirect_response=False)
        self.assertRedirects(self.client.get(self.link()), self.url('login', target),
                             fetch_redirect_response=False)

    def test_other_sites_are_refused(self):
        for target in (EXTERNAL, '//evil.example/', 'javascript:alert(1)'):
            with self.subTest(target=target):
                for name in ('signup', 'login'):
                    self.assertEqual(self.client.get(self.url(name, target)).context['next'], '')
        self.assertRedirects(self.signup(EXTERNAL), reverse('login'))
        self.assertNotIn('next', self.link())
        link = f'{self.link()}?{urlencode({"next": EXTERNAL})}'
        self.assertRedirects(self.client.get(link), reverse('login'))

    def test_signed_in_users_skip_the_signup(self):
        self.client.force_login(self.data.profile('player').user)
        self.assertRedirects(self.client.get(self.url('signup')), self.page)
        self.assertRedirects(self.client.get(reverse('signup')), reverse('account-index'))
        self.assertRedirects(self.client.get(self.url('signup', EXTERNAL)), reverse('account-index'))

    def test_google_gets_the_destination_from_the_signup(self):
        self.client.post('/login/google-oauth2/', {'next': self.page})
        self.assertEqual(self.client.session['next'], self.page)

    def test_the_banner_resends_the_email_from_the_page(self):
        self.signup()
        self.login()
        resend = self.url('send_email_verification_code')
        self.assertContains(self.client.get(self.page), f'href="{resend}"')

        mail.outbox.clear()
        self.assertRedirects(self.client.get(resend), self.page)
        self.assertEqual(len(mail.outbox), 1)
        self.assertRedirects(self.client.get(self.link()), self.url('login'), target_status_code=302)

        self.client.get(resend)
        self.assertEqual(len(mail.outbox), 1)  # verified by now

    def test_invalid_links(self):
        self.signup()
        user = User.objects.get(email=EMAIL)
        good = self.link()
        token = good.split('?')[0].rstrip('/').rsplit('/', 1)[-1]

        # A password reset token doesn't verify the email, nor the other way round
        self.client.get(good.replace(token, default_token_generator.make_token(user)))
        self.assertFalse(self.verified())
        self.assertFalse(default_token_generator.check_token(user, token))

        later = datetime.now() + timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT + 60)
        with patch('webapp.tokens.EmailVerificationTokenGenerator._now', return_value=later):
            self.client.get(good)
        self.assertFalse(self.verified())

        User.objects.filter(pk=user.pk).update(email='new@example.com')
        self.client.get(good)
        self.assertFalse(UserProfile.objects.get(user=user).is_email_verified)
