from django.test import TestCase
from django.urls import reverse
from django.utils.formats import date_format
from django.utils.translation import override

from webapp.models import EventParticipant
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class EventAttendanceTest(TestCase):
    """Attending an event from its page. With one day there is nothing to choose: «Attend», then
    only the cancellation. With more days, the days to choose and «Update dates», nothing ticked
    to cancel. The page lists who
    comes, the same people as the count. The days are chosen in a panel, the festival's too
    (components/attend_days_dialog.html)."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def page(self, event, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(event.get_absolute_url())

    def test_one_day_attend_then_only_cancel(self):
        open_day = self.data.open_day
        before = self.page(open_day, 'newcomer')
        self.assertContains(before, italian('Attend'))
        self.assertNotContains(before, 'type="checkbox" name="days"')

        self.client.post(reverse('event-join', args=[open_day.slug]), {'days': open_day.dates.get().pk})
        participant = EventParticipant.objects.get(event=open_day, user_profile=self.data.newcomer)
        self.assertEqual(list(participant.selected_dates.values_list('event_date__date', flat=True)),
                         [open_day.dates.get().date])

        after = self.page(open_day, 'newcomer')
        self.assertContains(after, italian('Cancel participation'))
        self.assertNotContains(after, italian('Update dates'))
        self.assertNotContains(after, italian('Edit participation'))
        self.assertNotContains(after, f'action="{reverse("event-join", args=[open_day.slug])}"')

    def test_more_days_still_choose_them(self):
        night = self.data.night  # three evenings, the member attends two
        response = self.page(night, 'member')
        self.assertContains(response, 'type="checkbox" name="days"')
        self.assertContains(response, italian('Update dates'))
        self.assertContains(response, italian('Edit participation'))
        html = response.content.decode()
        panel = html[html.index('<dialog id="attend-days"'):]
        panel = panel[:panel.index('</dialog>')]
        self.assertEqual(panel.count(' checked>'), 2)  # the two evenings the member chose
        self.assertIn('name="csrfmiddlewaretoken"', panel)
        # Nothing ticked cancels: the button says so
        self.assertIn(f'data-cancel="{italian("Cancel participation")}"', panel)

    def test_the_page_lists_who_comes(self):
        event = self.data.event  # the player attends it
        response = self.page(event)
        participants = response.context['participants']
        self.assertEqual(len(participants), response.context['participant_count'])
        self.assertIn('demo_giocatore', [person.name for person in participants])
        html = response.content.decode()
        section = html[html.index('id="event-participants"'):]
        self.assertIn(reverse('user-profile-detail', args=[self.data.player.slug]), section)
        self.assertIn('href="#event-participants"', html)  # the count leads to the list
        # One day: no days by the names
        self.assertFalse(response.context['multiple_days'])

    def test_more_days_show_each_persons_days(self):
        night = self.data.night
        response = self.page(night)
        member = next(p for p in response.context['participants'] if p.name == 'demo_socio')
        self.assertEqual(len(member.days), 2)
        with override('it'):
            first = date_format(member.days[0], 'D j')
        html = response.content.decode()
        self.assertIn(first, html[html.index('id="event-participants"'):])

    def test_nobody_yet_no_section(self):
        response = self.page(self.data.open_day)
        self.assertEqual(response.context['participants'], [])
        self.assertNotContains(response, 'id="event-participants"')
