from django.test import TestCase
from django.urls import reverse

from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class ActionBarTest(TestCase):
    """F3: on every detail page Edit, Manage and More (Duplicate, Share) sit in one bar, with
    only the actions the viewer may use. An event's and a festival's page have Share in the side
    column instead (test_attend.py), a table's and a location's by the back link: their bar is for the managers only."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def bar(self, url, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        html = self.client.get(url).content.decode()
        start = html.index('data-action-bar')
        self.assertEqual(html.count('data-action-bar'), 1)
        return html[start:html.index('\n</div>', start)]

    def assert_actions(self, url, persona, *, edit=None, manage=None, duplicate=None, share=True):
        bar = self.bar(url, persona)
        self.assertEqual('onclick="bgShare(this)"' in bar, share)  # everyone may share
        for expected in (edit, manage, duplicate):
            if expected:
                self.assertIn(f'href="{expected}"', bar)
        self.assertEqual(bar.count('href="'), len([x for x in (edit, manage, duplicate) if x]))

    def assert_no_bar(self, url, persona):
        """No actions, but everyone may still share (Share is by the back link)."""
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        response = self.client.get(url)
        self.assertNotContains(response, 'data-action-bar')
        self.assertContains(response, 'onclick="bgShare(this)"', count=1)

    def test_location(self):
        circolo = self.data.circolo
        url = reverse('location-detail', args=[circolo.slug])
        self.assert_actions(url, 'manager', edit=reverse('location-manage-data', args=[circolo.slug]),
                            manage=reverse('location-manage', args=[circolo.slug]), share=False)
        # Library-only staff at the Circolo gets Manage without Edit
        self.assert_actions(url, 'staff', manage=reverse('location-manage', args=[circolo.slug]), share=False)
        self.assert_no_bar(url + '?as=visitor', 'staff')
        # Activities + info staff at the Negozio gets both Edit and Manage
        negozio = self.data.negozio
        negozio_url = reverse('location-detail', args=[negozio.slug])
        self.assert_actions(negozio_url, 'staff', edit=reverse('location-manage-data', args=[negozio.slug]),
                            manage=reverse('location-manage', args=[negozio.slug]), share=False)
        self.assert_no_bar(url, 'member')
        self.assert_no_bar(url, None)
        self.assert_no_bar(url + '?as=visitor', 'manager')  # the preview shows what visitors get

    def test_table(self):
        table = self.data.tables['upcoming']
        url = reverse('table-detail', args=[table.slug])
        self.assert_actions(url, 'manager',
                            edit=reverse('location-table-update', args=[table.location.slug, table.slug]),
                            manage=reverse('table-players', args=[table.slug]),
                            duplicate=reverse('table-duplicate', args=[table.slug]), share=False)
        self.assertIn('Duplica', self.bar(url, 'manager'))
        self.assert_no_bar(url, 'player')
        self.assert_no_bar(url, None)

    def test_event_and_its_table(self):
        event, table = self.data.event, self.data.tables['event']
        self.assert_actions(reverse('event_detail', args=[event.slug]), 'manager',
                            edit=reverse('event-manage-data', args=[event.slug]),
                            manage=reverse('event-manage', args=[event.slug]),
                            duplicate=reverse('event-duplicate', args=[event.slug]), share=False)
        self.assert_actions(reverse('event_detail', args=[event.slug]), 'staff',
                            edit=reverse('event-manage-data', args=[event.slug]),
                            manage=reverse('event-manage', args=[event.slug]),
                            duplicate=reverse('event-duplicate', args=[event.slug]), share=False)
        self.assertIn('Duplica', self.bar(reverse('event_detail', args=[event.slug]), 'manager'))
        self.client.force_login(self.data.player.user)
        self.assertNotContains(self.client.get(reverse('event_detail', args=[event.slug])), 'data-action-bar')
        url = reverse('event_table_detail', args=[event.slug, table.slug])
        self.assert_actions(url, 'manager',
                            edit=reverse('event-table-update', args=[event.slug, table.slug]),
                            manage=reverse('table-players', args=[table.slug]), share=False)
        self.assert_no_bar(url, 'member')

    def test_festival(self):
        festival = self.data.festival
        url = reverse('festival-detail', args=[festival.slug])
        self.assert_actions(url, 'organizer', edit=reverse('festival-manage-data', args=[festival.slug]),
                            manage=reverse('festival-manage', args=[festival.slug]), share=False)
        self.client.force_login(self.data.player.user)
        self.assertNotContains(self.client.get(url), 'data-action-bar')
