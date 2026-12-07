from django.contrib.auth.models import AnonymousUser, User
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory, TestCase, override_settings
from social_core.exceptions import AuthCanceled, AuthSessionError
from social_django.utils import load_backend, load_strategy

from webapp.middleware import SocialAuthErrorMiddleware
from webapp.tests.test_location_table_access import italian


@override_settings(SOCIAL_AUTH_LOGIN_ERROR_URL='/accounts/login/', LANGUAGE_CODE='it')
class SocialAuthErrorMiddlewareTest(TestCase):
    def request(self, user):
        request = RequestFactory().get('/complete/google-oauth2/')
        SessionMiddleware(lambda r: None).process_request(request)
        request._messages = FallbackStorage(request)
        request.user = user
        request.social_strategy = load_strategy(request)
        request.backend = load_backend(request.social_strategy, 'google-oauth2', redirect_uri=None)
        return request

    def handle(self, request, exception):
        return SocialAuthErrorMiddleware(lambda r: None).process_exception(request, exception)

    def test_a_repeated_callback_of_a_signed_in_user_goes_on_silently(self):
        request = self.request(User.objects.create_user('someone@example.com'))
        response = self.handle(request, AuthSessionError(request.backend, 'state', code='session_context_missing'))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, '/')
        self.assertEqual(list(get_messages(request)), [])

    def test_a_lost_session_before_signing_in_says_what_to_do(self):
        request = self.request(AnonymousUser())
        response = self.handle(request, AuthSessionError(request.backend, 'state', code='session_context_missing'))

        self.assertEqual(response.url, '/accounts/login/')
        self.assertEqual([str(m) for m in get_messages(request)],
                         [italian('The login took too long or was opened in another tab. Please try again.')])

    def test_other_errors_get_a_translated_message(self):
        request = self.request(AnonymousUser())
        self.handle(request, AuthCanceled(request.backend))

        self.assertEqual([str(m) for m in get_messages(request)], [italian('Login failed. Please try again.')])
