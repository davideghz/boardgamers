from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from webapp.factories import LocationFactory
from webapp.models import Banner, FAQ, Guide, HelpTopic, Location
from webapp.services.ui_personas import seed_ui_personas
from webapp.templatetags.custom_tags import render_guide
from webapp.tests.test_location_table_access import italian

PERSONAS = ['manager', 'member', 'player', 'newcomer', 'organizer', 'admin']


class OrganizeEventsPageTest(TestCase):
    """«Organizza eventi», the page the managers' banner leads to: its call depends on who looks."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def get(self, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(reverse('organize-events'))

    def test_visitors_sign_up_or_log_in_and_create_nothing(self):
        response = self.get()
        self.assertContains(response, reverse('signup'))
        self.assertContains(response, reverse('login') + '?next=' + reverse('organize-events'))
        self.assertNotContains(response, reverse('event-create'))
        self.assertNotContains(response, reverse('location-create'))

    def test_who_may_create_events_creates_one_the_others_are_told_who_does(self):
        who_creates = escape(italian("Events are created by who runs a location, and by its members when the "
                                     "managers allow it."))
        for persona in PERSONAS:
            user = self.data.profile(persona).user
            may_create = user.is_superuser or Location.event_creation_locations(user).exists()
            with self.subTest(persona, may_create=may_create):
                response = self.get(persona)
                self.assertNotContains(response, reverse('signup'))
                if may_create:
                    self.assertContains(response, reverse('event-create'))
                    self.assertNotContains(response, who_creates)
                else:
                    self.assertNotContains(response, reverse('event-create'))
                    self.assertContains(response, who_creates)
        self.assertContains(self.get('manager'), reverse('event-create'))
        self.assertNotContains(self.get('player'), reverse('event-create'))

    def test_who_has_no_location_is_invited_to_add_one(self):
        self.assertContains(self.get('newcomer'), reverse('location-create'))
        self.assertNotContains(self.get('manager'), reverse('location-create'))

    def test_the_guides_are_listed(self):
        guide = Guide.objects.get(slug='first-event')
        response = self.get()
        self.assertContains(response, guide.get_absolute_url())
        guide.is_published = False
        guide.save()
        self.assertNotContains(self.get(), guide.get_absolute_url())


class GuidePagesTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.guide = Guide.objects.get(slug='first-event')  # 0136_seed_events_launch
        cls.draft = Guide.objects.create(slug='draft-guide', title='Bozza', body='## Titolo\n\nTesto', order=2)

    def test_index_lists_the_published_guides(self):
        response = self.client.get(reverse('guide-index'))
        self.assertContains(response, self.guide.get_absolute_url())
        self.assertNotContains(response, self.draft.get_absolute_url())

    def test_a_guide_renders_its_headings(self):
        response = self.client.get(self.guide.get_absolute_url())
        self.assertContains(response, '<h2>Prima di cominciare</h2>', html=True)
        self.assertEqual(response.context['meta'].title, self.guide.title)

    def test_a_draft_only_for_admins(self):
        url = self.draft.get_absolute_url()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.data.profile('manager').user)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.data.profile('admin').user)
        self.assertContains(self.client.get(url), italian('Draft'))

    def test_an_admin_finds_and_edits_the_guides(self):
        changelist = reverse('admin:webapp_guide_changelist')
        change = reverse('admin:webapp_guide_change', args=[self.guide.pk])
        self.client.force_login(self.data.profile('admin').user)
        # Listed on the admin's home: its groups are written by hand (admin_site.py)
        self.assertContains(self.client.get(reverse('admin:index')), 'href="%s"' % changelist)
        self.assertContains(self.client.get(changelist), change)
        response = self.client.post(change, {
            'slug': self.guide.slug, 'topic': self.guide.topic_id, 'title_it': 'Titolo', 'title_en': 'Title', 'summary_it': '', 'summary_en': '',
            'body_it': 'Testo nuovo', 'body_en': 'New text', 'order': 1, 'is_published': 'on',
        })
        self.assertRedirects(response, changelist)
        self.assertContains(self.client.get(self.guide.get_absolute_url()), 'Testo nuovo')

    def test_render_guide_keeps_headings_and_links_only(self):
        html = render_guide('## Passi\n\n[Gestione](/locations/) <script>alert(1)</script> '
                            '<a href="/x" onclick="x()">x</a>')
        self.assertIn('<h2>Passi</h2>', html)
        self.assertIn('href="/locations/"', html)
        self.assertNotIn('<script', html)
        self.assertNotIn('onclick', html)


class EventsLaunchLinksTest(TestCase):
    """Where a manager already works, the way to «Organizza eventi»; and the banner, seeded off."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.location = LocationFactory(creator=cls.data.profile('manager'))

    def setUp(self):
        self.client.force_login(self.data.profile('manager').user)

    def test_no_upcoming_events_leads_to_how_it_works(self):
        url = reverse('location-manage-events', kwargs={'slug': self.location.slug})
        self.assertContains(self.client.get(url), reverse('organize-events'))
        self.assertNotContains(self.client.get(url + '?show=past'), reverse('organize-events'))

    def test_the_create_form_leads_to_how_it_works(self):
        url = reverse('location-event-create', kwargs={'slug': self.location.slug})
        self.assertContains(self.client.get(url), reverse('organize-events'))

    def test_the_banner_waits_to_be_turned_on(self):
        banner = Banner.objects.get(key='events-launch')
        self.assertFalse(banner.is_active)
        self.assertEqual(banner.audience, Banner.Audience.MANAGERS)
        self.assertEqual(banner.action_url, reverse('organize-events'))


class EventsGuidesAndFaqTest(TestCase):
    """Phase 2 of the launch (0137_seed_events_guides_faq): two more guides, the «Eventi» FAQ and
    the About page's «Eventi» card."""

    def test_the_three_guides_in_order(self):
        slugs = list(Guide.objects.filter(is_published=True).values_list('slug', flat=True))
        self.assertEqual(slugs, ['first-event', 'recurring-events', 'bigger-event'])
        response = self.client.get(reverse('guide-detail', kwargs={'slug': 'recurring-events'}))
        self.assertContains(response, 'href="%s"' % reverse('guide-detail', kwargs={'slug': 'bigger-event'}))

    def test_about_leads_to_events_and_tables_and_their_faq_is_on_their_pages(self):
        response = self.client.get(reverse('about'))
        self.assertContains(response, reverse('organize-events'))
        self.assertContains(response, reverse('organize-tables'))
        self.assertNotContains(response, 'Chi può creare un evento?')
        self.assertContains(self.client.get(reverse('organize-events')), 'Chi può creare un evento?')
        self.assertContains(self.client.get(reverse('guide-index')), 'Chi può creare un evento?')

    def test_seed_faqs_keeps_one_topic_each_and_distinct_orders(self):
        call_command('seed_faqs', stdout=StringIO())
        call_command('seed_faqs', stdout=StringIO())
        self.assertEqual(HelpTopic.objects.filter(slug='events').count(), 1)
        orders = list(HelpTopic.objects.values_list('slug', 'order'))
        self.assertEqual(len({order for _slug, order in orders}), len(orders), orders)
        self.assertEqual([slug for slug, _order in orders],
                         ['events', 'tables', 'getting-started', 'locations', 'members', 'leaderboards', 'privacy'])
        self.assertEqual(HelpTopic.objects.get(slug='tables').name_it, 'Tavoli')
        self.assertEqual(FAQ.objects.filter(topic__slug='events').count(), 6)
        self.assertEqual(FAQ.objects.filter(topic__slug='tables').count(), 7)
        self.assertEqual(Guide.objects.filter(topic__slug='events').count(), 3)
