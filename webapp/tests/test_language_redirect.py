"""The redirect to the user's language (UserLanguageRedirectMiddleware)."""
from urllib.parse import urlsplit

from django.conf import settings
from django.test import TestCase
from django.utils import translation


class LanguageRedirectTest(TestCase):
    def setUp(self):
        # The requests activate English: the tests that follow must find Italian again
        self.enterContext(translation.override(settings.LANGUAGE_CODE))
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'it'

    def test_keeps_the_query_string(self):
        for query in ('', '?next=%2Ftables%2Fx%2F%3Ffrom%3Devent%23dialog&a=1&a=2'):
            with self.subTest(query=query):
                response = self.client.get(f'/en/search/{query}')
                self.assertRedirects(response, f'/search/{query}', fetch_redirect_response=False)

    def test_does_not_lead_to_another_site(self):
        for path in ('/en//evil.example/', '/en///evil.example/'):
            with self.subTest(path=path):
                location = self.client.get(path)['Location']
                self.assertEqual(urlsplit(location).netloc, '')
                self.assertFalse(location.startswith('//'))
