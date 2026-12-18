"""Event creation flow across personas: location chooser parity with table_new,
type-first radio layout, date_form error summary integration, collapsible cover,
and festival initiative date error anchoring."""

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from webapp.models import Event, Location
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class EventCreateChooserPersonasTest(TestCase):
    """EventCreateView skips the chooser with 1 location and uses page_header,
    location_row and empty_state otherwise."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_visitor_is_redirected_to_login(self):
        response = self.client.get(reverse('event-create'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response['Location'])

    def test_newcomer_and_player_see_empty_state_with_title(self):
        for persona in ('newcomer', 'player'):
            with self.subTest(persona=persona):
                self.client.force_login(self.data.profile(persona).user)
                response = self.client.get(reverse('event-create'))
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['meta'].title)
                self.assertContains(response, italian('You have no locations where you can create an event.'))
                self.assertContains(response, reverse('location-create'))

    def test_member_with_one_location_redirects_straight_to_form(self):
        self.client.force_login(self.data.profile('member').user)
        creatable = list(Location.event_creation_locations(self.data.profile('member').user))
        self.assertEqual(len(creatable), 1)
        response = self.client.get(reverse('event-create'))
        self.assertRedirects(
            response,
            reverse('location-event-create', args=[creatable[0].slug]),
            fetch_redirect_response=False,
        )

    def test_manager_with_multiple_locations_sees_location_rows(self):
        self.client.force_login(self.data.profile('manager').user)
        response = self.client.get(reverse('event-create'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['meta'].title)
        html = response.content.decode()
        self.assertIn(italian('Choose an organizing location.'), html)
        for loc in (self.data.negozio, self.data.circolo, self.data.associazione):
            self.assertIn(reverse('location-event-create', args=[loc.slug]), html)
            self.assertIn(loc.cover_url, html)


class EventCreateFormStandardsTest(TestCase):
    """location_event_form.html follows the table-form standards and Modern Web Guidance:
    location_row context, type-first radio pills, date_form right below, native <details> cover,
    complete error_summary covering both form and date_form, and busy submit button."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_create_form_layout_order_and_components(self):
        self.client.force_login(self.data.profile('manager').user)
        url = reverse('location-event-create', args=[self.data.negozio.slug])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        # Organizing location shown with location_row; venue JS not loaded on create
        self.assertIn(self.data.negozio.cover_url, html)
        self.assertNotIn('js/event_venue.js', html)
        self.assertIn('data-busy-label', html)

        # Field order: Type radios -> Optional Name -> Date & time -> Description -> Collapsed <details> cover
        pos_type = html.index('id="id_type"')
        pos_name = html.index('id="id_name"')
        pos_date = html.index('id="id_date"')
        pos_desc = html.index('id="id_description"')
        pos_cover_details = html.index('<details class="group">')
        pos_cover = html.index('id="id_cover"')
        self.assertLess(pos_type, pos_name)
        self.assertLess(pos_name, pos_date)
        self.assertLess(pos_date, pos_desc)
        self.assertLess(pos_desc, pos_cover_details)
        self.assertLess(pos_cover_details, pos_cover)

        # All 4 event types exposed as native radio inputs
        for value in Event.Type.values:
            self.assertIn(f'type="radio"', html)
            self.assertIn(f'value="{value}"', html)
        # Name has accessible help text linked by Django's aria-describedby
        self.assertIn('id="id_name_helptext"', html)
        self.assertIn('aria-describedby="id_name_helptext"', html)

    def test_date_form_error_appears_in_error_summary(self):
        """Missing date alone must render error_summary linking #id_date."""
        self.client.force_login(self.data.profile('manager').user)
        url = reverse('location-event-create', args=[self.data.negozio.slug])
        response = self.client.post(url, {'type': Event.Type.GAME_NIGHT, 'name': '', 'date': ''})
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('id="error-summary"', html)
        self.assertIn('href="#id_date"', html)
        self.assertIn('id="id_date_error"', html)
        self.assertIn('aria-invalid="true"', html)

    def test_both_form_and_date_form_errors_appear_together(self):
        """Validating form and date_form must not short-circuit on the first invalid form."""
        self.client.force_login(self.data.profile('manager').user)
        url = reverse('location-event-create', args=[self.data.negozio.slug])
        response = self.client.post(url, {'type': 'invalid-type', 'date': ''})
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('href="#id_type"', html)
        self.assertIn('href="#id_date"', html)
        self.assertIn('id="id_type_error"', html)
        self.assertIn('id="id_date_error"', html)

    def test_cover_details_opens_when_cover_has_error(self):
        self.client.force_login(self.data.profile('manager').user)
        url = reverse('location-event-create', args=[self.data.negozio.slug])
        bad_file = SimpleUploadedFile('bad.txt', b'not an image', content_type='text/plain')
        response = self.client.post(url, {'type': Event.Type.EVENT, 'date': '2030-05-01', 'cover': bad_file})
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('<details class="group" open>', html)
        self.assertIn('href="#id_cover"', html)
        self.assertIn('id="id_cover_error"', html)

    def test_edit_form_keeps_cover_open_and_loads_venue_js(self):
        self.client.force_login(self.data.profile('manager').user)
        url = reverse('event-manage-data', args=[self.data.event.slug])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertNotIn('<details class="group">', html)
        self.assertIn('js/event_venue.js', html)


class FestivalInitiativeFormStandardsTest(TestCase):
    """create_initiative.html aligns with the event form standards and anchors form.dates errors."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_initiative_form_order_and_dates_error_anchor(self):
        self.client.force_login(self.data.profile('manager').user)
        url = reverse('festival-create-initiative', args=[self.data.festival.slug])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        self.assertLess(html.index('id="id_type"'), html.index('id="id_name"'))
        self.assertLess(html.index('id="id_name"'), html.index('id="id_dates"'))
        self.assertLess(html.index('id="id_dates"'), html.index('id="id_description"'))
        self.assertIn('<details class="group">', html)
        self.assertIn('data-busy-label', html)

        # Submitting without any dates selected surfaces an anchored error in error_summary
        invalid = self.client.post(url, {
            'organizer_location': self.data.negozio.pk,
            'type': Event.Type.EVENT,
        })
        self.assertEqual(invalid.status_code, 200)
        err_html = invalid.content.decode()
        self.assertIn('id="error-summary"', err_html)
        self.assertIn('href="#id_dates"', err_html)
        self.assertIn('id="id_dates"', err_html)
        self.assertIn('aria-describedby="id_dates_error"', err_html)
        self.assertIn('id="id_dates_error"', err_html)
