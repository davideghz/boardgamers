from unittest import mock

from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from webapp.factories import SuperUserFactory, UserProfileFactory


def italian(text):
    with translation.override('it'):
        return translation.gettext(text)


def translated(response, text):
    # The page's language is the user's, not the test's.
    with translation.override(response.wsgi_request.LANGUAGE_CODE):
        return translation.gettext(text)


@override_settings(MAINTENANCE_MODE=True)
class MaintenanceModeTest(TestCase):
    """With MAINTENANCE_MODE on everybody gets the 503 page, except superusers and the login
    pages they need to get in."""

    def setUp(self):
        translation.activate('en')
        self.addCleanup(translation.deactivate)

    def test_visitors_get_the_maintenance_page(self):
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response['Retry-After'], '600')
        self.assertEqual(response['Cache-Control'], 'no-store')
        self.assertContains(response, "We'll be right back", status_code=503)
        self.assertContains(response, "<title>Down for maintenance", status_code=503)

    def test_users_get_the_maintenance_page(self):
        self.client.force_login(UserProfileFactory().user)
        self.assertEqual(self.client.get(reverse('home')).status_code, 503)
        self.assertEqual(self.client.post(reverse('home')).status_code, 503)

    def test_page_is_translated(self):
        response = self.client.get('/')
        self.assertContains(response, 'lang="it"', status_code=503)
        self.assertNotContains(response, "We'll be right back", status_code=503)

    def test_api_answers_json(self):
        response = self.client.get('/api/tables/by-location/some-location/')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {'detail': italian('Board Gamers is down for maintenance.')})

    def test_superusers_use_the_site_with_a_notice(self):
        self.client.force_login(UserProfileFactory(user=SuperUserFactory()).user)
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, translated(response, "Maintenance mode is on."))

    def test_login_pages_stay_open(self):
        for url in (reverse('login'), reverse('admin:login')):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)

    def test_static_files_stay_open(self):
        response = self.client.get('/static/images/logo/board-gamers-mark.svg')
        self.assertNotEqual(response.status_code, 503)

    def test_database_error_keeps_the_maintenance_page(self):
        self.client.force_login(UserProfileFactory(user=SuperUserFactory()).user)
        with mock.patch('django.contrib.auth.get_user', side_effect=DatabaseError):
            self.assertEqual(self.client.get(reverse('home')).status_code, 503)


class MaintenanceModeOffTest(TestCase):
    def test_site_works_without_notice(self):
        translation.activate('en')
        self.addCleanup(translation.deactivate)
        self.client.force_login(UserProfileFactory(user=SuperUserFactory()).user)
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, translated(response, "Maintenance mode is on."))
