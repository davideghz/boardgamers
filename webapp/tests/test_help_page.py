from importlib import import_module

from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from webapp.factories import UserProfileFactory
from webapp.models import FAQ, Guide, HelpTopic, Location
from webapp.services.ui_personas import PERSONAS, seed_ui_personas
from webapp.tests.test_location_table_access import italian

TABLE_FAQS = import_module('webapp.migrations.0145_faq_categories_to_topics').TABLE_FAQS


class HelpTopicsMigrationTest(TestCase):
    """0145: the FAQ categories became topics; «Eventi» and «Tavoli» come first, with their content."""

    def test_events_and_tables_first_with_their_guides_and_faq(self):
        self.assertEqual(list(HelpTopic.objects.values_list('slug', flat=True)[:2]), ['events', 'tables'])
        events = HelpTopic.objects.get(slug='events')
        self.assertEqual(list(events.guides.values_list('slug', flat=True)),
                         ['first-event', 'recurring-events', 'bigger-event'])
        self.assertEqual(events.faqs.count(), 6)
        self.assertEqual(list(FAQ.objects.filter(topic__slug='tables').values_list('question_it', flat=True)),
                         [faq['question_it'] for faq in TABLE_FAQS])


class HelpPageTest(TestCase):
    """«Aiuto»: a section per topic with its overview page, its guides and its FAQ."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.events = HelpTopic.objects.get(slug='events')
        cls.hidden = FAQ.objects.create(topic=cls.events, question='Domanda spenta?', answer='No', is_active=False)
        cls.draft = Guide.objects.create(slug='draft-guide', title='Bozza', body='Testo', topic=cls.events)
        cls.loose_guide = Guide.objects.create(slug='loose-guide', title='Senza argomento', body='Testo',
                                               is_published=True)
        cls.loose_faq = FAQ.objects.create(question='Domanda senza argomento?', answer='Sì')

    def setUp(self):
        self.response = self.client.get(reverse('guide-index'))

    def test_each_topic_opens_with_its_overview_then_its_guides_and_faq(self):
        content = self.response.content.decode()
        for slug, overview in (('events', 'organize-events'), ('tables', 'organize-tables')):
            with self.subTest(slug):
                section = content[content.index(f'id="{slug}"'):]
                self.assertLess(section.index(reverse(overview)), section.index(italian('Frequently asked questions')))
        self.assertLess(content.index('id="events"'), content.index('id="tables"'))
        self.assertContains(self.response, Guide.objects.get(slug='recurring-events').get_absolute_url())
        self.assertContains(self.response, 'Chi può creare un evento?')
        self.assertContains(self.response, TABLE_FAQS[0]['question_it'])

    def test_drafts_and_inactive_questions_stay_out(self):
        self.assertNotContains(self.response, self.draft.get_absolute_url())
        self.assertNotContains(self.response, self.hidden.question)

    def test_what_has_no_topic_closes_the_page(self):
        content = self.response.content.decode()
        self.assertContains(self.response, 'id="other"')
        self.assertGreater(content.index(self.loose_guide.get_absolute_url()), content.index('id="tables"'))
        self.assertContains(self.response, self.loose_faq.question)

    def test_the_faq_structured_data_and_the_way_to_write_to_us(self):
        self.assertContains(self.response, '"@type": "FAQPage"')
        self.assertContains(self.response, reverse('contacts'))
        self.assertEqual(self.response.context['meta'].title, italian('Help'))

    def test_a_guide_leads_back_to_its_topic(self):
        response = self.client.get(Guide.objects.get(slug='first-event').get_absolute_url())
        self.assertContains(response, 'href="%s#events"' % reverse('guide-index'))
        response = self.client.get(self.loose_guide.get_absolute_url())
        self.assertContains(response, 'href="%s"' % reverse('guide-index'))

    def test_the_menu_entry_for_everyone_current_on_its_pages(self):
        help_link = 'href="%s" data-label="%s" aria-current="page"' % (reverse('guide-index'), italian('Help'))
        for persona in (None, *PERSONAS):
            with self.subTest(persona):
                self.client.logout()
                if persona:
                    self.client.force_login(self.data.profile(persona).user)
                self.assertContains(self.client.get(reverse('home')), 'href="%s"' % reverse('guide-index'))
                self.assertNotContains(self.client.get(reverse('home')), help_link)
                for url in (reverse('guide-index'), reverse('organize-tables'),
                            Guide.objects.get(slug='first-event').get_absolute_url()):
                    self.assertContains(self.client.get(url), help_link)


class AboutAndFooterTest(TestCase):
    """About shows no FAQ, all on the Help page, which its last call and the footer lead to."""

    def test_about_has_no_faq_and_leads_to_help(self):
        topic = HelpTopic.objects.create(slug='getting-started', name='Per iniziare', order=3)
        FAQ.objects.create(topic=topic, question='Cos’è Board-Gamers.com?', answer='Una piattaforma')
        help_link = 'href="%s"' % reverse('guide-index')
        for user in (None, UserProfileFactory().user):
            self.client.logout()
            if user:
                self.client.force_login(user)
            response = self.client.get(reverse('about'))
            self.assertNotContains(response, 'Cos’è Board-Gamers.com?')
            self.assertNotContains(response, '"@type": "FAQPage"')
            html = response.content.decode()
            final_call = html[html.index(escape(italian('Ready to get started?') if user is None
                                                else italian('Have questions?'))):html.index('<footer')]
            self.assertIn(help_link, final_call)
            self.assertIn(italian('Go to Help'), final_call)
            self.assertEqual(reverse('signup') in response.content.decode(), user is None)

    def test_footer_order(self):
        html = self.client.get(reverse('home')).content.decode()
        footer = html[html.index('<footer'):html.index('</footer>')]
        positions = [footer.index('href="%s"' % reverse(name))
                     for name in ('about', 'guide-index', 'contacts', 'press', 'privacy', 'terms')]
        self.assertEqual(positions, sorted(positions))


class OrganizeTablesPageTest(TestCase):
    """«Apri un tavolo», the tables' overview: its call depends on who looks, its FAQ are the tables'."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def get(self, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(reverse('organize-tables'))

    def test_visitors_sign_up_or_log_in_and_create_nothing(self):
        response = self.get()
        self.assertContains(response, reverse('signup'))
        self.assertContains(response, reverse('login') + '?next=' + reverse('organize-tables'))
        self.assertNotContains(response, reverse('table-new'))

    def test_who_may_create_tables_creates_one_the_others_are_told_who_does(self):
        who_creates = escape(italian("Tables are created at a location: by anyone with an account, or by its "
                                     "members or managers, as each location chooses."))
        # «+ Crea» always offers a table (its chooser says why not): the page's own call is checked here
        for persona in PERSONAS:
            with self.subTest(persona):
                response = self.get(persona)
                self.assertTrue(response.context['page']['cta']['can_create'])
                self.assertContains(response, 'href="%s"' % reverse('table-new'))
                self.assertNotContains(response, who_creates)
                self.assertNotContains(response, reverse('signup'))
        Location.objects.update(table_creation_permission=Location.PERM_MANAGERS_ONLY)
        response = self.get('newcomer')
        self.assertFalse(response.context['page']['cta']['can_create'])
        self.assertContains(response, who_creates)
        self.assertTrue(self.get('manager').context['page']['cta']['can_create'])

    def test_the_tables_faq_not_the_events(self):
        response = self.get()
        self.assertContains(response, TABLE_FAQS[0]['question_it'])
        self.assertNotContains(response, 'Chi può creare un evento?')
        self.assertNotContains(response, Guide.objects.get(slug='first-event').get_absolute_url())
        self.assertNotContains(response, italian('Coming soon'))

    def test_who_runs_no_location_is_not_asked_to_add_one_here(self):
        response = self.get('newcomer')
        self.assertFalse(response.context['page']['add_location_last'])
        self.assertContains(response, escape(italian("Ready for your first table?")))
