from django.test import TestCase
from django.urls import reverse

from webapp.models import Location
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

FIELDS = ('table_creation_permission', 'table_join_permission', 'event_creation_permission', 'event_join_permission')


class LocationPermissionsPageTest(TestCase):
    """Who may create and join a location's tables and events, on the components: page_header, each
    choice saying who it lets in («Soci e gestori»: the managers always pass), error_summary, the
    primary button. Without membership requests the members' choice is off, for tables and events,
    with the way to open them; the current one stays."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def url(self, location):
        return reverse('location-manage-permissions', args=[location.slug])

    def page(self, location):
        self.client.force_login(self.data.profile('manager').user)
        return self.client.get(self.url(location))

    def post(self, location, **values):
        data = {name: getattr(location, name) for name in FIELDS}
        return self.client.post(self.url(location), {**data, **values})

    def test_the_components_and_the_words(self):
        response = self.page(self.data.circolo)
        self.assertEqual(response.context['meta'].title, f"{italian('Permissions')} – {self.data.circolo.name}")
        self.assertContains(response, italian('Members and managers'))
        self.assertContains(response, italian('Members with an active membership, and the managers.'))
        self.assertContains(response, italian('Members propose an event: it stays a draft until a manager publishes it.'))
        self.assertContains(response, 'bg-primary text-primary-foreground')  # components/button.html
        main = response.content.decode().split('<main', 1)[1]
        self.assertNotIn('amber', main)  # semantic colours: the warning is bg-warning-soft
        self.assertContains(response, 'has-[:checked]:border-primary')  # the card follows the radio

    def test_the_same_order_everywhere(self):
        form = self.page(self.data.circolo).context['form']
        order = [Location.PERM_ANYONE, Location.PERM_MEMBERS_ONLY, Location.PERM_MANAGERS_ONLY]
        for name in FIELDS:
            with self.subTest(name):
                values = [option['value'] for option in form.options(name)]
                self.assertEqual(values, [value for value in order if value in values])
        self.assertEqual([option['value'] for option in form.options('event_creation_permission')],
                         [Location.PERM_MEMBERS_ONLY, Location.PERM_MANAGERS_ONLY])

    def test_members_need_membership_requests(self):
        shop = self.data.negozio  # takes no membership requests, everything open
        self.assertFalse(shop.enable_membership)
        html = self.page(shop).content.decode()
        self.assertIn('bg-warning-soft', html)
        self.assertEqual(html.count(f'value="{Location.PERM_MEMBERS_ONLY}" disabled'), 4)  # tables and events
        self.assertEqual(html.count(italian('Needs membership requests.')), 4)
        response = self.post(shop, event_join_permission=Location.PERM_MEMBERS_ONLY)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="error-summary"')
        shop.refresh_from_db()
        self.assertEqual(shop.event_join_permission, Location.PERM_ANYONE)

    def test_a_members_choice_already_made_stays(self):
        shop = self.data.negozio
        Location.objects.filter(pk=shop.pk).update(table_join_permission=Location.PERM_MEMBERS_ONLY)
        shop.refresh_from_db()
        html = self.page(shop).content.decode()
        self.assertIn(f'value="{Location.PERM_MEMBERS_ONLY}" checked', html)
        self.post(shop, table_creation_permission=Location.PERM_MANAGERS_ONLY)
        shop.refresh_from_db()
        self.assertEqual((shop.table_join_permission, shop.table_creation_permission),
                         (Location.PERM_MEMBERS_ONLY, Location.PERM_MANAGERS_ONLY))

    def test_with_membership_requests_the_members_choice_saves(self):
        club = self.data.circolo
        self.page(club)
        self.post(club, event_join_permission=Location.PERM_MEMBERS_ONLY)
        club.refresh_from_db()
        self.assertEqual(club.event_join_permission, Location.PERM_MEMBERS_ONLY)

    def test_only_its_managers(self):
        self.client.force_login(self.data.profile('member').user)
        self.assertEqual(self.client.get(self.url(self.data.circolo)).status_code, 403)
