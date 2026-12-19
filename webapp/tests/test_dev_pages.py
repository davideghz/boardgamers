from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_ui_smoke import WITH_DEBUG
from webapp.views.dev_views import PAGES, urlpatterns


class DevPagesTest(TestCase):
    """/dev/ and its pages: DEBUG only, out of the search engines, linked from nowhere else."""

    @classmethod
    def setUpTestData(cls):
        seed_ui_personas()
        with translation.override(settings.LANGUAGE_CODE):
            cls.urls = [reverse(pattern.name) for pattern in urlpatterns]

    @override_settings(DEBUG=False)
    def test_closed_without_debug(self):
        for url in self.urls:
            with self.subTest(url):
                self.assertEqual(self.client.get(url).status_code, 404)

    @WITH_DEBUG
    def test_kept_out_of_the_search_engines(self):
        for url in self.urls:
            with self.subTest(url):
                response = self.client.get(url)
                self.assertIn(response.status_code, (200, 302))
                self.assertEqual(response['X-Robots-Tag'], 'noindex, nofollow')
        self.assertNotIn('X-Robots-Tag', self.client.get(reverse('about')))

    @WITH_DEBUG
    def test_the_index_links_every_page(self):
        response = self.client.get(reverse('dev-index'))
        for _route, _view, name, title, _description in PAGES:
            with self.subTest(name):
                self.assertContains(response, f'href="{reverse(name)}"')
                self.assertContains(response, title)

    @WITH_DEBUG
    def test_activity_comparison_is_a_standalone_preview(self):
        response = self.client.get(reverse('dev-activity-comparison'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/html; charset=utf-8')
        page = b''.join(response.streaming_content).decode()
        for stamp in ('8915632', '67b1c28', 'Gloomhaven', 'Venerdì in asso', 'Vicenza Comics', 'data:image/jpeg;base64,'):
            self.assertIn(stamp, page)
        self.assertNotIn('file:///', page)
        self.assertNotIn('<script src=', page)

    @WITH_DEBUG
    def test_not_linked_from_the_site(self):
        for name in ('home', 'login', 'about', 'django.contrib.sitemaps.views.sitemap'):
            with self.subTest(name):
                self.assertNotContains(self.client.get(reverse(name)), '/dev/')

    @WITH_DEBUG
    def test_ui_gallery_renders_onboarding_components(self):
        response = self.client.get(reverse('dev-ui'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'member-claim-00000000-0000-0000-0000-000000000001-light')
        self.assertContains(response, 'member-claim-00000000-0000-0000-0000-000000000001-dark')
        self.assertContains(response, 'push-soft-prompt-light')
        self.assertContains(response, 'push-soft-prompt-dark')
