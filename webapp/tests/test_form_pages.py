from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from webapp.models import Event
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class FormPagesTest(TestCase):
    """The event and festival forms look alike: the page header with its back link, no card around
    the form, «Annulla» back where one came from and the primary button that saves."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def page(self, url, persona):
        self.client.force_login(self.data.profile(persona).user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def assert_form_page(self, html, title, back_url, submit):
        self.assertIn(f'>{escape(italian(title))}', html)
        self.assertIn(f'href="{back_url}"', html)  # the back link and «Annulla»
        start = html.rindex(f'href="{back_url}"')
        actions = html[start:html.index('</form>', start)]
        self.assertIn(italian('Cancel'), actions)
        self.assertIn('bg-primary', actions)
        self.assertIn(escape(italian(submit)), actions)
        self.assertNotIn('bg-elevated', actions)

    def test_location_event_create_and_data(self):
        negozio = self.data.negozio
        html = self.page(reverse('location-event-create', args=[negozio.slug]), 'manager')
        self.assert_form_page(html, 'Create location event', reverse('location-manage-events', args=[negozio.slug]),
                              'Create event')
        event = self.data.event
        html = self.page(reverse('event-manage-data', args=[event.slug]), 'manager')
        self.assert_form_page(html, 'General info', reverse('event-manage', args=[event.slug]), 'Save changes')

    def test_event_without_organizing_location(self):
        legacy = Event.objects.create(name='Storico', status=Event.PUBLISHED)
        legacy.managers.add(self.data.manager)
        html = self.page(reverse('event-manage-data', args=[legacy.slug]), 'manager')
        self.assert_form_page(html, 'General info', reverse('event-manage', args=[legacy.slug]), 'Save changes')

    def test_festival_create_and_data(self):
        html = self.page(reverse('festival-create'), 'organizer')
        self.assert_form_page(html, 'Create festival', reverse('festival-list'), 'Create festival')
        festival = self.data.manifestation
        html = self.page(reverse('festival-manage-data', args=[festival.slug]), 'organizer')
        self.assert_form_page(html, 'Festival info', reverse('festival-manage', args=[festival.slug]), 'Save changes')
        self.assertNotIn('bg-surface p-4 sm:p-5', html)  # no card around the form

    def test_festival_initiative(self):
        festival = self.data.manifestation
        html = self.page(reverse('festival-create-initiative', args=[festival.slug]), 'manager')
        self.assert_form_page(html, 'Propose an initiative', reverse('festival-initiatives', args=[festival.slug]),
                              'Propose initiative')
