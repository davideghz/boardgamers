from datetime import time, timedelta

from django.db import connection
from django.template import Context, Template
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation

from webapp.models import EventParticipant, EventParticipantDate, Table
from webapp.services.event_attendance import day_attendance
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class AppointmentRowsTest(TestCase):
    """The rows of the lists are dated as an agenda: the date badge on the left with the time
    under the date, the cover on the left edge as tall as the row, and on the right of the place a
    table's players or the people expected on an event's day; festivals have no count, as their
    card."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def setUp(self):
        self.enterContext(translation.override('it'))  # the site's language, whatever ran before

    def get(self, url, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(url)

    def row(self, html, title):
        end = html.index(title)
        start = html.rindex('<li>', 0, end)
        return html[start:html.index('</li>', end)]

    def test_a_table_row(self):
        table = Table.objects.get(title='Tavolo aperto')
        html = self.get(reverse('appointment-search') + '?type=tables').content.decode()
        row = self.row(html, 'Tavolo aperto')
        self.assertIn('text-lg font-extrabold leading-none text-content">{}</span>'.format(table.date.day), row)
        self.assertIn(f'font-bold leading-tight text-content">{table.time:%H:%M}</span>', row)  # in the date block
        self.assertIn(f'src="{table.cover_url}" alt="" class="absolute inset-y-0 left-0', row)
        self.assertIn(f'</svg>\n{table.total_players}/{table.max_players}<span class="sr-only"> {italian("players")}<', row)
        # The type alone over the title: the date is in the badge
        self.assertNotIn(f'{table.time:%H:%M}</p>', row)

    def test_an_event_row_counts_the_people_expected_that_day(self):
        event = self.data.event
        day = event.dates.get()
        participant, _ = EventParticipant.objects.get_or_create(event=event, user_profile=self.data.newcomer)
        EventParticipantDate.objects.get_or_create(participant=participant, event_date=day)
        html = self.get(reverse('appointment-search') + '?type=events').content.decode()
        row = self.row(html, event.name)
        self.assertIn(f'leading-tight text-content">{day.opening_time:%H:%M}</span>', row)
        expected = day_attendance([event])[event.pk, day.date]
        self.assertIn(f'</svg>\n{expected}<span class="sr-only"> persone attese<', row)

    def test_a_festival_row_has_no_count(self):
        html = self.get(reverse('appointment-search') + '?type=master-events').content.decode()
        row = self.row(html, 'Manifestazione Demo')
        self.assertIn('text-lg font-extrabold', row)
        self.assertNotIn('sr-only"> ', row)

    def test_my_activities_and_the_managed_events(self):
        mine = self.get(reverse('account-activities'), 'player').content.decode()
        self.assertIn(italian('players'), mine)
        managed = self.get(reverse('location-manage-events', args=[self.data.negozio.slug]), 'manager')
        self.assertContains(managed, 'text-lg font-extrabold')
        drafts = self.get(reverse('location-manage-events', args=[self.data.associazione.slug]) + '?show=drafts',
                          'manager').content.decode()
        self.assertNotIn('persone attese', drafts)  # nobody attends a draft
        self.assertNotIn('persona attesa', drafts)

    def test_another_year_says_so(self):
        last_year = timezone.localdate().replace(month=1, day=10) - timedelta(days=365)
        Table.objects.create(title='Old table', author=self.data.manager, location=self.data.negozio,
                             date=last_year, time=time(21, 0))
        html = self.get(reverse('appointment-search') + '?type=tables&when=past').content.decode()
        self.assertIn(f'{last_year:%y}</span>', self.row(html, 'Old table'))

    def test_the_counts_do_not_grow_with_the_rows(self):
        url = reverse('appointment-search') + '?type=tables'
        self.get(url)
        with CaptureQueriesContext(connection) as before:
            self.client.get(url)
        day = timezone.localdate() + timedelta(days=2)
        for n in range(5):
            Table.objects.create(title=f'Extra {n}', author=self.data.manager, location=self.data.negozio,
                                 date=day, time=time(18, 0))
        with CaptureQueriesContext(connection) as after:
            self.client.get(url)
        self.assertEqual(len(after), len(before))


class CardsAndRowsTest(TestCase):
    """A card and a row have the same body (components/appointment_body.html): the type line with
    the participation and the state, the date block, and always three lines: title, detail (blank
    when there is none), place with the count."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def setUp(self):
        self.enterContext(translation.override('it'))

    def render(self, source, **context):
        request = RequestFactory().get('/')
        request.user = self.data.newcomer.user
        return Template('{% load custom_tags %}' + source).render(
            Context({'request': request, 'user': request.user, **context}))

    def block(self, html, start, end):
        i = html.index(start)
        return html[i:html.index(end, i) + len(end)]

    def body(self, html):
        """From the type line to the end of the place line: the part card and row share."""
        start = html.index('class="flex h-5 items-center')
        place = html.index('class="flex items-center justify-between gap-2 text-xs', start)
        return html[start:html.index('\n</div>', place)]

    def assert_same(self, card, row, *words):
        self.assertEqual(self.body(card), self.body(row))
        for word in words:
            self.assertIn(word, self.body(card))

    def test_a_table(self):
        table = Table.objects.select_related('location', 'game').get(title='Tavolo aperto')
        card = self.render('{% table_card table %}', table=table)
        row = self.render('{% appointment_row "table" table %}', table=table)
        self.assert_same(card, row, table.title, '>Tavolo<', '>Aperto<')

    def test_an_event(self):
        event = self.data.event
        day = event.dates.get()
        event.matching_date, event.matching_time = day.date, day.opening_time  # as a list gives it
        card = self.render('{% event_card event %}', event=event)
        row = self.render('{% appointment_row "event" event %}', event=event)
        self.assert_same(card, row, event.name, '>Evento<', event.place_label)

    def test_always_three_lines(self):
        event = self.data.event  # no festival: the detail line stays, blank
        event.matching_date, event.matching_time = event.dates.get().date, None
        body = self.body(self.render('{% appointment_row "event" event %}', event=event))
        self.assertIn('text-xs text-content-muted">&nbsp;</p>', body)
        table = Table.objects.get(title='Tavolo aperto')
        body = self.body(self.render('{% appointment_row "table" table %}', table=table))
        self.assertEqual(body.count('<p class="truncate'), 2)  # title and detail, then the place line

    def test_the_participation_is_on_the_type_line(self):
        self.client.force_login(self.data.player.user)
        html = self.client.get(reverse('account-activities')).content.decode()
        line = html[html.index('class="flex h-5 items-center'):]
        line = line[:line.index('mt-1.5 flex items-stretch')]
        self.assertIn(italian("You're in"), line)
