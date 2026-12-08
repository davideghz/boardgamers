import re

from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.urls import reverse

from webapp.factories import UserProfileFactory
from webapp.models import Event
from webapp.services.ui_personas import seed_ui_personas

FORM = re.compile(r'<form\b[^>]*>.*?</form>', re.S)
ACTION = re.compile(r'action="([^"]*)"')
TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class TeamFormsCsrfTest(TestCase):
    """The team pages render their forms through `{% include … only %}`, which leaves out
    `csrf_token`: the include must pass it, or every POST ends in «Verifica CSRF fallita». The test
    client skips the CSRF check, so the pages are checked for the token in their forms, and one
    form is sent with the check on."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def forms(self, url, persona, client=None):
        """The page's POST forms by their action, as `persona` (a persona's name, or a user)."""
        client = client or self.client
        client.force_login(self.data.profile(persona).user if isinstance(persona, str) else persona)
        response = client.get(url)
        self.assertEqual(response.status_code, 200)
        forms = {}
        for form in FORM.findall(response.content.decode()):
            tag = form.split('>', 1)[0]
            if 'method="post"' in tag:
                action = ACTION.search(tag)
                forms[action.group(1) if action else ''] = form  # '': to the page itself
        return forms

    def assert_tokens(self, url, persona, *actions):
        forms = self.forms(url, persona)
        for action in actions:
            self.assertIn(action, forms)
        for action, form in forms.items():
            self.assertRegex(form, TOKEN, f'{url}: {action}')

    def test_location_managers(self):
        slug = self.data.negozio.slug
        self.data.negozio.managers.add(self.data.member)
        self.data.negozio.creator = self.data.manager
        self.data.negozio.save(update_fields=['creator'])
        self.assert_tokens(
            reverse('location-manage-managers', args=[slug]), 'manager',
            reverse('location-add-manager', args=[slug]),
            reverse('location-remove-manager', args=[slug, self.data.member.pk]),
            reverse('location-transfer-ownership', args=[slug]))

    def test_event_managers_and_table_staff(self):
        # The managers' page is for the events without an organizing location only
        event = Event.objects.create(name='Con', slug='con', creator=self.data.manager, status=Event.PUBLISHED)
        self.assert_tokens(reverse('event-manage-managers', args=[event.slug]), 'manager',
                           reverse('event-manage-managers', args=[event.slug]))
        self.assert_tokens(reverse('event-manage-table-creators', args=[event.slug]), 'manager',
                           reverse('event-manage-table-creators', args=[event.slug]))

    def test_festival_managers(self):
        slug = self.data.festival.slug
        self.assert_tokens(reverse('festival-manage-managers', args=[slug]), 'organizer',
                           reverse('festival-manage-managers', args=[slug]),
                           reverse('festival-transfer-ownership', args=[slug]))

    def test_festival_publish_for_the_staff(self):
        # «Pubblica» is for the staff who approve festivals without managing this one
        festival = self.data.festival
        festival.status = Event.DRAFT
        festival.save(update_fields=['status'])
        staff = UserProfileFactory().user
        staff.is_staff = True
        staff.save(update_fields=['is_staff'])
        staff.user_permissions.add(Permission.objects.get(codename='change_festival'))
        self.assert_tokens(reverse('festival-detail', args=[festival.slug]), staff,
                           reverse('festival-publish', args=[festival.slug]))

    def test_library_pages(self):
        # The state box (partials/_library_head.html) and the settings form, a location's and an event's
        slug, event_slug = self.data.circolo.slug, self.data.library_event.slug
        self.assert_tokens(reverse('location-manage-games', args=[slug]), 'manager',
                           reverse('location-manage-games-visibility', args=[slug]))
        self.assert_tokens(reverse('location-manage-games-settings', args=[slug]), 'manager', '')
        self.assert_tokens(reverse('event-manage-games', args=[event_slug]), 'manager',
                           reverse('event-manage-games-visibility', args=[event_slug]))
        self.assert_tokens(reverse('event-manage-games-settings', args=[event_slug]), 'manager', '')

    def test_making_a_library_private_passes_the_csrf_check(self):
        location = self.data.circolo
        url = reverse('location-manage-games-visibility', args=[location.slug])
        client = Client(enforce_csrf_checks=True)
        form = self.forms(reverse('location-manage-games', args=[location.slug]), 'manager', client)[url]

        response = client.post(url, {'csrfmiddlewaretoken': TOKEN.search(form).group(1)})

        self.assertEqual(response.status_code, 302)
        location.refresh_from_db()
        self.assertFalse(location.enable_public_games)

    def test_adding_a_manager_passes_the_csrf_check(self):
        location = self.data.circolo
        newcomer = UserProfileFactory()
        add_url = reverse('location-add-manager', args=[location.slug])
        client = Client(enforce_csrf_checks=True)
        form = self.forms(reverse('location-manage-managers', args=[location.slug]), 'manager', client)[add_url]

        response = client.post(add_url, {'csrfmiddlewaretoken': TOKEN.search(form).group(1), 'manager': newcomer.pk})

        self.assertEqual(response.status_code, 302)
        self.assertTrue(location.managers.filter(pk=newcomer.pk).exists())
