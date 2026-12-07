import re

from django.test import TestCase
from django.urls import reverse
from django.utils.translation import override, pgettext

from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class LocationMainActionTest(TestCase):
    """A location's page has one place to create, by role: «+ Crea qui» (table and event) for who
    may create both, else the one thing they may create, in the side column and the phone's bar.
    The managers' box and «Attività» create nothing; «+ Crea» of the site also creates here."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def page(self, location, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(reverse('location-detail', args=[location.slug])).content.decode()

    def side(self, html):
        start = html.index('<aside')
        return html[start:html.index('</aside>', start)]

    def activities(self, html):
        start = html.index('id="location-activities-title"')
        return html[start:html.index('</section>', start)]

    def test_managers_create_here_in_one_place(self):
        html = self.page(self.data.associazione, 'manager')
        with override('it'):
            create_here = pgettext('create menu', 'Create here')
        self.assertIn(create_here, self.side(html))
        self.assertIn('popovertarget="location-create-bar"', html)
        self.assertNotIn('location-create-menu', html)  # nothing to create in the managers' box
        self.assertNotIn(reverse('location-event-create', args=[self.data.associazione.slug]), self.activities(html))
        # The calendar, where the Associazione books its spaces, as «Crea un tavolo qui» does
        self.assertIn(reverse('location-calendar', args=[self.data.associazione.slug]), self.side(html))

    def test_one_thing_to_create(self):
        cases = {
            # members create tables at the Circolo, and propose events at the Associazione
            (self.data.circolo, 'member'): italian('Create table here'),
            (self.data.associazione, 'member'): italian('Propose an event'),
            (self.data.negozio, 'newcomer'): italian('Create table here'),
        }
        for (location, persona), action in cases.items():
            with self.subTest(location=location.name, persona=persona):
                html = self.page(location, persona)
                self.assertIn(action, self.side(html))
                self.assertNotIn('popovertarget="location-create-side"', html)

    def test_nothing_to_create(self):
        for location, persona in ((self.data.negozio, None), (self.data.associazione, 'newcomer'),
                                  (self.data.circolo, 'player')):
            with self.subTest(location=location.name, persona=persona):
                side = self.side(self.page(location, persona))
                for action in ('Create table here', 'Propose an event'):
                    self.assertNotIn(italian(action), side)

    def test_become_a_member_once_per_screen(self):
        """The Associazione's «Attività» says events are for members without its own link: the
        membership action is the side column's (desktop) or the header's (phone)."""
        html = self.page(self.data.associazione, 'newcomer')
        request = reverse('location-request-membership', args=[self.data.associazione.slug])
        self.assertNotIn(request, self.activities(html))
        self.assertIn(italian('Only members can propose events here.'), self.activities(html))
        self.assertIn(request, self.side(html))

    def test_the_sites_create_menu_creates_here_too(self):
        html = self.page(self.data.associazione, 'member')
        menu = html[html.index('id="sidebar-cta-menu"'):]
        menu = menu[:menu.index('</div>')]
        self.assertIn(reverse('location-event-create', args=[self.data.associazione.slug]), menu)
        self.assertNotIn(f'href="{reverse("event-create")}"', menu)
