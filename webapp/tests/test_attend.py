import re
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import pgettext

from webapp.models import Event, EventParticipant, MasterEventDateParticipant
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

ATTEND = italian('Attend')


def attend_buttons(html):
    return len(re.findall(rf'{ATTEND}\s*</(?:button|a)>', html))


class AttendTest(TestCase):
    """«Partecipa» on an event's and a festival's page (services/attend.py), the same for both: in
    the banner at every width, in the side column too from lg up; one day attends at once, more days open the
    panel. Once in, the banner says «Stai partecipando» and, on phones, has «Modifica partecipazione» (more
    days) or «Annulla partecipazione» (one day), which the side column has on desktop. «Condividi» is
    in the side column, always. The side column ticks the days chosen; nothing ticked in the panel
    cancels. «Participation» off, an event's or a festival's: no «Partecipa»."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.event = cls.data.event  # one day; the player attends it
        cls.night = cls.data.night  # three evenings, members only; the member attends two
        cls.festival = cls.data.manifestation  # two days; the player comes on the first

    def page(self, item, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(item.get_absolute_url()).content.decode()

    def side(self, html):
        start = html.index('<div class="lg:col-span-1">')
        return html[start:]

    def banner(self, html):
        start = html.index('<section class="mb-4">')
        return html[start:html.index('</section>', start)]

    def test_one_day_not_in(self):
        html = self.page(self.event, 'newcomer')
        banner = self.banner(html)
        self.assertIn(f'action="{reverse("event-join", args=[self.event.slug])}"', banner)
        self.assertIn(f'name="days" value="{self.event.dates.get().pk}"', banner)
        # The banner's at every width, the side column's from lg up
        self.assertEqual(attend_buttons(html), 2)
        self.assertEqual(attend_buttons(banner), 1)
        self.assertNotIn('class="lg:hidden"', banner)
        side = self.side(html)
        self.assertEqual(attend_buttons(side), 1)
        self.assertIn('class="hidden lg:block"', side)
        self.assertNotIn('id="attend-days"', html)

    def test_one_day_in(self):
        html = self.page(self.event, 'player')
        banner = self.banner(html)
        self.assertIn(italian("You're attending"), banner)
        self.assertIn("getElementById('attend-leave')", banner)
        self.assertIn('lg:hidden', banner)
        side = self.side(html)
        self.assertIn(italian('Cancel participation'), side)
        self.assertNotIn('bg-success-soft font-bold text-success', side)  # no second «Stai partecipando»
        leave = html[html.index('<dialog id="attend-leave"'):]
        self.assertIn(f'action="{reverse("event-leave", args=[self.event.slug])}"', leave)
        self.assertEqual(attend_buttons(html), 0)

    def test_more_days_in(self):
        html = self.page(self.night, 'member')
        self.assertIn("getElementById('attend-days')", self.banner(html))
        side = self.side(html)
        self.assertIn(italian('Edit participation'), side)
        self.assertEqual(side.count('<span class="sr-only">'), 2)  # the two evenings chosen, ticked
        panel = html[html.index('<dialog id="attend-days"'):]
        self.assertIn(f'data-cancel="{italian("Cancel participation")}"', panel)
        self.assertNotIn('<dialog id="attend-leave"', html)

    def test_more_days_not_in(self):
        html = self.page(self.festival, 'newcomer')
        banner = self.banner(html)
        self.assertIn("getElementById('attend-days')", banner)
        self.assertEqual(attend_buttons(banner), 1)
        panel = html[html.index('<dialog id="attend-days"'):]
        self.assertIn('data-cancel=""', panel)
        self.assertIn(' disabled', panel[:panel.index('</dialog>')])

    def test_members_only(self):
        html = self.page(self.night, 'newcomer')
        self.assertIn(italian('Reserved for members of %(name)s') % {'name': self.night.organizer_location.name},
                      self.banner(html))
        self.assertNotIn('id="attend-days"', html)

    def test_visitor_logs_in_and_comes_back_to_the_panel(self):
        html = self.page(self.festival)
        self.assertIn(f'next={self.festival.get_absolute_url().replace("/", "%2F")}%23attend-days', self.banner(html))
        html = self.page(self.event)
        self.assertIn(f'next={self.event.get_absolute_url().replace("/", "%2F")}"', self.banner(html))

    def test_nothing_ticked_cancels(self):
        member = self.data.profile('member')
        self.client.force_login(member.user)
        self.client.post(reverse('event-join', args=[self.night.slug]))
        self.assertFalse(EventParticipant.objects.filter(event=self.night, user_profile=member).exists())

        player = self.data.profile('player')
        self.client.force_login(player.user)
        self.client.post(reverse('master-event-register', args=[self.festival.slug]))
        self.assertFalse(MasterEventDateParticipant.objects.filter(user_profile=player).exists())

    def test_festival_joined_once(self):
        self.client.force_login(self.data.profile('newcomer').user)
        day = self.festival.dates.first()
        self.client.post(reverse('master-event-register', args=[self.festival.slug]), {'days': [day.pk]})
        html = self.client.get(self.festival.get_absolute_url()).content.decode()
        self.assertIn('id="joined-dialog"', html)
        self.assertIn(italian("You're attending"), self.banner(html))
        self.assertNotIn('id="joined-dialog"', self.client.get(self.festival.get_absolute_url()).content.decode())

    def test_share_in_the_side_column_always(self):
        share = 'onclick="bgShare(this)"'
        for item, persona in ((self.event, None), (self.event, 'player'), (self.festival, 'newcomer'),
                              (Event.objects.get(name='Serata Demo passata'), 'member')):
            with self.subTest(item=item.name, persona=persona):
                html = self.page(item, persona)
                self.assertIn(share, self.side(html))
                self.assertEqual(html.count(share), 1)  # not in the action bar too
                self.assertNotIn('data-action-bar', html)
        # Managers keep Edit and Manage there
        html = self.page(self.event, 'manager')
        self.assertIn('data-action-bar', html)
        self.assertEqual(html.count('onclick="bgShare(this)"'), 1)

    def test_contacts(self):
        Event.objects.filter(pk=self.event.pk).update(phone='+390212345678', email='info@example.com')
        side = self.side(self.page(self.event))
        contacts = side[side.index(italian('Contacts')):]
        self.assertIn('mailto:info@example.com', contacts)
        self.assertIn('tel:+390212345678', contacts)

    def test_the_festival_map_gets_its_coordinates_with_a_dot(self):
        html = self.side(self.page(self.festival))
        self.assertRegex(html, r'center: \{lat: 45\.\d+, lng: 9\.\d+\}')  # Milan, not «45,46…»

    def test_festival_contacts(self):
        side = self.side(self.page(self.festival))
        contacts = side[side.index(italian('Contacts')):]
        self.assertIn(f'mailto:{self.festival.email}', contacts)
        self.assertIn('tel:+390200000000', contacts)
        type(self.festival).objects.filter(pk=self.festival.pk).update(phone=None, email='')
        side = self.side(self.page(self.festival))
        self.assertNotIn('mailto:', side)
        self.assertNotIn('tel:', side)
        self.client.force_login(self.data.profile('organizer').user)
        page = self.client.get(reverse('master-event-manage-data', args=[self.festival.slug]))
        # The organizers' contacts, once: not again among the venue's fields
        self.assertContains(page, 'name="phone"', count=1)
        self.assertContains(page, 'name="email"', count=1)
        page = self.client.get(reverse('master-event-create'))
        self.assertContains(page, 'name="phone"', count=1)
        self.assertContains(page, 'name="email"', count=1)
        self.assertContains(page, 'js-intl-tel-input')

    def test_festival_participation_off(self):
        type(self.festival).objects.filter(pk=self.festival.pk).update(participation_enabled=False)
        html = self.page(self.festival, 'newcomer')
        self.assertEqual(attend_buttons(html), 0)
        self.assertNotIn('id="attend-days"', html)
        response = self.client.post(reverse('master-event-register', args=[self.festival.slug]),
                                    {'days': [self.festival.dates.first().pk]})
        self.assertEqual(response.status_code, 403)
        self.client.force_login(self.data.profile('organizer').user)
        page = self.client.get(reverse('master-event-manage-data', args=[self.festival.slug]))
        self.assertContains(page, 'name="participation_enabled"')

    def test_participation_off(self):
        Event.objects.filter(pk=self.event.pk).update(participation_enabled=False)
        self.assertEqual(attend_buttons(self.page(self.event, 'newcomer')), 0)
        self.assertNotIn(italian('Log in to attend'), self.page(self.event))
        self.client.force_login(self.data.profile('newcomer').user)
        response = self.client.post(reverse('event-join', args=[self.event.slug]))
        self.assertEqual(response.status_code, 403)
        # Tables open to the public stay bookable, and those who booked still attend
        self.assertTrue(self.event.table_booking_enabled)

    def test_concluded(self):
        past = Event.objects.get(name='Serata Demo passata')
        self.assertIn(italian('Event concluded'), self.side(self.page(past, 'member')))
        for shift, day in enumerate(self.festival.dates.order_by('-date')):
            type(day).objects.filter(pk=day.pk).update(date=timezone.localdate() - timedelta(days=60 + shift))
        self.assertIn(italian('Festival concluded'), self.side(self.page(self.festival, 'player')))

    def test_the_festival_side_column_is_an_events(self):
        side = self.side(self.page(self.festival, 'player'))
        for heading in (italian('Dates'), italian('Links')):
            self.assertIn(heading, side)
        with translation.override('it'):
            self.assertIn(pgettext('event venue', 'Where'), side)
        self.assertNotIn(italian('expected attendee'), side)  # the people expected are in the panel
        html = self.page(self.festival, 'player')
        self.assertNotIn(italian("You're coming on"), html)

    def test_set_in_the_data_form(self):
        self.client.force_login(self.data.profile('manager').user)
        page = self.client.get(reverse('event-manage-data', args=[self.event.slug]))
        self.assertContains(page, 'name="participation_enabled"')
        # The organizers' contacts, once, whatever the venue (the event is at its location)
        self.assertContains(page, 'name="phone"', count=1)
        self.assertContains(page, 'name="email"', count=1)
        data = {**page.context['form'].initial, 'venue_mode': 'registered', 'venue_location': self.event.venue_location_id,
                'email': 'info@negozio.example.com'}
        data = {key: value for key, value in data.items() if value is not None and key != 'cover'}
        self.client.post(reverse('event-manage-data', args=[self.event.slug]), data)
        self.event.refresh_from_db()
        self.assertEqual(self.event.email, 'info@negozio.example.com')
