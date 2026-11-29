import re

from django.test import TestCase
from django.urls import reverse

from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class NavigationTest(TestCase):
    """One navigation partial for the sidebar and the mobile drawer (E1)."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def get(self, url, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(url)

    def menus(self, response):
        html = response.content.decode()
        label = f'aria-label="{italian("Main menu")}"'
        return [html[start:html.index('</nav>', start)] for start in [m.start() for m in re.finditer(re.escape(label), html)]]

    def test_the_same_menu_in_the_sidebar_and_the_drawer(self):
        menus = self.menus(self.get(reverse('home'), 'member'))
        self.assertEqual(len(menus), 2)
        self.assertEqual(menus[0], menus[1])

    def test_entries(self):
        menu = self.menus(self.get(reverse('home'), 'member'))[0]
        for url in (reverse('home'), reverse('account-activities'), reverse('appointment-search'),
                    reverse('master-event-list'), reverse('locations-index'), reverse('game-list'), reverse('about')):
            self.assertIn(f'href="{url}"', menu)
        # Festivals come right after Activities
        self.assertLess(menu.index(f'href="{reverse("appointment-search")}"'),
                        menu.index(f'href="{reverse("master-event-list")}"'))
        self.assertLess(menu.index(f'href="{reverse("master-event-list")}"'),
                        menu.index(f'href="{reverse("locations-index")}"'))
        # Kinds of activity and creation leave the menu (E3 presets, F1 "+ Create")
        for url in (reverse('event-index'), reverse('table-index'),
                    reverse('location-create'), reverse('account-tables')):
            self.assertNotIn(f'href="{url}"', menu)

    def test_main_button_by_profile(self):
        find = f'id="sidebar-cta" href="{reverse("appointment-search")}"'
        create = 'popovertarget="sidebar-cta-menu" id="sidebar-cta"'
        for persona, expected in ((None, find), ('newcomer', find), ('player', create), ('member', create),
                                  ('manager', create)):
            with self.subTest(persona or 'anonymous'):
                response = self.get(reverse('about'), persona)
                self.assertContains(response, expected)
                # "+ Create" for who is signed in: the main button, or the entry under "Find a place
                # to play"; visitors can create nothing without signing in, so they don't get it
                count = 1 if persona else 0
                self.assertContains(response, 'popovertarget="sidebar-cta-menu"', count=count)
                self.assertContains(response, 'popovertarget="drawer-cta-menu"', count=count)

    def create_entries(self, persona):
        html = self.get(reverse('about'), persona).content.decode()
        start = html.index('id="sidebar-cta-menu"')
        menu = html[start:html.index('</div>', start)]
        return [url for url in (reverse('table-new'), reverse('event-create'),
                                reverse('master-event-create'), reverse('location-create')) if url in menu]

    def test_create_menu_entries_by_profile(self):
        table = reverse('table-new')
        cases = {
            'newcomer': [table, reverse('master-event-create'), reverse('location-create')],
            # the club lets its members create events
            'member': [table, reverse('event-create'), reverse('master-event-create'), reverse('location-create')],
            'manager': [table, reverse('event-create'), reverse('master-event-create')],
        }
        for persona, expected in cases.items():
            with self.subTest(persona or 'anonymous'):
                self.assertEqual(self.create_entries(persona), expected)
        anonymous = self.get(reverse('about')).content.decode()
        self.assertNotIn('id="sidebar-cta-menu"', anonymous)
        self.assertNotIn(f'href="{reverse("location-create")}"', anonymous)

    def test_the_location_bar_creates_here(self):
        circolo = self.data.circolo
        response = self.get(reverse('location-detail', args=[circolo.slug]), 'manager')
        # «+ Crea qui», the page's main action: side column and phone bar
        self.assertContains(response, 'popovertarget="location-create-side"')
        self.assertContains(response, 'popovertarget="location-create-bar"')
        self.assertContains(response, reverse('location-table-create', args=[circolo.slug]))
        self.assertContains(response, reverse('location-event-create', args=[circolo.slug]))

    def test_current_page(self):
        cases = {
            reverse('appointment-search'): reverse('appointment-search'),
            reverse('location-detail', args=[self.data.circolo.slug]): reverse('locations-index'),
            reverse('home'): reverse('home'),
        }
        for url, current in cases.items():
            with self.subTest(url):
                menu = self.menus(self.get(url, 'member'))[0]
                self.assertEqual(re.findall(r'href="([^"]+)" data-label="[^"]*" aria-current="page"', menu), [current])

    def test_the_closed_drawer_is_out_of_the_tab_order(self):
        response = self.get(reverse('home'))
        self.assertContains(response, '<div id="mobile-drawer" inert')
        self.assertContains(response, 'aria-controls="mobile-drawer" aria-expanded="false"')
