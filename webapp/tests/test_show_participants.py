from django.test import TestCase
from django.urls import reverse

from webapp.models import Event, MasterEvent
from webapp.services.ui_personas import seed_ui_personas
from webapp.templatetags.custom_tags import appointment_summary
from webapp.tests.test_location_table_access import italian

EXPECTED = 'previst'  # «N presenze previste», «1 presenza prevista»


class ShowParticipantsTest(TestCase):
    """«Show participants», on by default for events and festivals, set in their data form with
    what it does. Off: no list of participants nor «N people attending» on the event page, no count
    on its cards and rows, no people expected on the days to choose; a festival shows no people
    expected. Only the managers see them, in the management panel."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def get(self, url, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(url)

    def hide(self, item):
        type(item).objects.filter(pk=item.pk).update(show_participants=False)
        item.refresh_from_db()

    def test_on_by_default(self):
        self.assertTrue(Event().show_participants)
        self.assertTrue(MasterEvent().show_participants)
        page = self.get(self.data.event.get_absolute_url())
        self.assertContains(page, 'id="event-participants"')

    def test_the_event_page_without_them(self):
        event = self.data.event  # the player attends it
        self.hide(event)
        for persona in (None, 'player', 'manager'):  # its managers too: the panel has them
            with self.subTest(persona):
                page = self.get(event.get_absolute_url(), persona)
                self.assertNotContains(page, 'id="event-participants"')
                self.assertNotContains(page, 'href="#event-participants"')
        # Being in still says so
        self.assertContains(self.get(event.get_absolute_url(), 'player'), italian("You're attending"))

    def test_no_count_on_cards_and_rows(self):
        event = self.data.event
        day = event.dates.get().date
        self.assertEqual(appointment_summary('event', event, day=day, count=3)['count'], 3)
        self.hide(event)
        self.assertIsNone(appointment_summary('event', event, day=day, count=3)['count'])

    def test_no_people_expected_on_the_days_to_choose(self):
        night = self.data.night  # three evenings, the member attends two
        self.hide(night)
        html = self.get(night.get_absolute_url(), 'member').content.decode()
        panel = html[html.index('<dialog id="attend-days"'):]
        panel = panel[:panel.index('</dialog>')]
        self.assertNotIn(EXPECTED, panel)

    def test_a_festival_without_them(self):
        festival = self.data.manifestation
        self.assertContains(self.get(festival.get_absolute_url(), 'newcomer'), EXPECTED)
        self.hide(festival)
        page = self.get(festival.get_absolute_url(), 'newcomer')
        self.assertNotContains(page, EXPECTED)
        self.assertIsNone(page.context['unique_people'])
        # The managers keep their figures in the panel
        panel = self.get(reverse('master-event-manage', args=[festival.slug]), 'organizer')
        self.assertContains(panel, italian('Expected daily attendances'))

    def test_set_in_the_data_forms(self):
        help_event = italian('On: everyone sees how many people attend and, on the event page, who they are. '
                             'Off: only the managers see them, in the management panel.')
        page = self.get(reverse('event-manage-data', args=[self.data.event.slug]), 'manager')
        self.assertContains(page, 'name="show_participants"')
        self.assertContains(page, help_event.replace("'", '&#x27;'))

        festival = self.data.manifestation
        url = reverse('master-event-manage-data', args=[festival.slug])
        page = self.get(url, 'organizer')
        self.assertContains(page, 'name="show_participants"')
        self.assertContains(page, italian('Show participants'))
        data = {key: value for key, value in page.context['form'].initial.items()
                if value is not None and key not in ('cover', 'show_participants')}
        self.client.post(url, {**data, 'venue_mode': 'manual'})
        festival.refresh_from_db()
        self.assertFalse(festival.show_participants)
