import re
from importlib import import_module
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from webapp.management.commands.seed_faqs import CATEGORIES

WEBAPP = Path(settings.BASE_DIR) / 'webapp'
EM_DASH = re.compile('—|&mdash;|&#8212;|&#x2014;', re.IGNORECASE)
# What the browser never shows: Django, HTML, CSS and JS comments
COMMENTS = re.compile(r'\{#.*?#\}|\{% comment.*?endcomment %\}|<!--.*?-->|/\*.*?\*/|^\s*//[^\n]*', re.DOTALL | re.MULTILINE)


class NoEmDashTests(SimpleTestCase):
    """The texts of the site have no em dashes (docs/ui-glossary.md, «Punctuation»)."""

    def test_translations(self):
        catalog = (WEBAPP / 'locale/it/LC_MESSAGES/django.po').read_text()
        found = [line for line in catalog.splitlines() if EM_DASH.search(line) and not line.startswith('#')]
        self.assertEqual(found, [])

    def test_templates(self):
        templates = (WEBAPP / 'templates').rglob('*.html')
        found = [str(path) for path in templates if EM_DASH.search(COMMENTS.sub('', path.read_text()))]
        self.assertEqual(found, [])

    def test_seeded_faqs(self):
        texts = [value for category in CATEGORIES for faq in category['faqs']
                 for value in faq.values() if isinstance(value, str)]
        self.assertEqual([text for text in texts if EM_DASH.search(text)], [])


class ReviewFaqTextsMigrationTests(SimpleTestCase):
    review = staticmethod(import_module('webapp.migrations.0150_review_faq_texts').review)

    def test_rewrites_the_seeded_text(self):
        self.assertEqual(self.review('There is no single global leaderboard — each club manages its own.'),
                         'There is no single global leaderboard: each club manages its own.')

    def test_leaves_a_text_edited_from_the_admin(self):
        self.assertEqual(self.review('Una risposta scritta dai gestori.'), 'Una risposta scritta dai gestori.')
