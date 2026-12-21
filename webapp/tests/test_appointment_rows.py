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
        self.assertNotIn('<img', row)
        free = table.max_players - table.total_players
        self.assertIn(f'{free} posti liberi su {table.max_players}', row)  # one phrase for the seats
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
        self.assertIn(f'{expected} persone attese', row)

    def test_a_festival_row_has_no_count(self):
        html = self.get(reverse('appointment-search') + '?type=festivals').content.decode()
        row = self.row(html, 'Manifestazione Demo')
        self.assertIn('text-lg font-extrabold', row)
        self.assertNotIn('sr-only"> ', row)

    def test_my_activities_and_the_managed_events(self):
        mine = self.get(reverse('account-activities'), 'player').content.decode()
        self.assertIn('text-lg font-extrabold', mine)  # the search's rows, dated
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
    """A row and a compact row have the same body (components/appointment_body.html): the date block
    and always the same lines: the title with a note worth knowing (the viewer's participation, a state
    that is not the usual one, «You organize»), the type and the detail, the place with the count.
    The cards say the same words, from the same appointment_summary, in their own places."""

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

    def body(self, html):
        """A row's body: the date block and its lines."""
        start = html.index('class="flex h-full items-stretch gap-3"')
        return html[start:html.index('</a>', start)]

    def assert_both_say(self, card, row, *words):
        for word in words:
            self.assertIn(word, card)
            self.assertIn(word, self.body(row))

    def test_table_artwork_is_whole_on_its_blurred_copy(self):
        """A table's own cover is a banner, whole in the frame; a game's box is its identity, small
        and tilted. Both over their blurred copy, never cut by text."""
        for custom, whole in (('', 'rotate-2'), ('table-covers/portrait.jpg', 'object-contain')):
            with self.subTest(custom=custom):
                table = Table.objects.select_related('game').get(title='Primi passi con Azul')
                table.game.image = 'games/box.jpg'
                table.custom_cover = custom
                card = self.render('{% table_card table %}', table=table)
                self.assertEqual(card.count(f'src="{(table.custom_cover or table.game.image).url}"'), 2)
                self.assertIn('blur-xl', card)
                self.assertIn(whole, card)
                self.assertIn(table.title, card)
                self.assertIn(table.physical_table.name, card)

    def test_a_table(self):
        table = Table.objects.select_related('location', 'game', 'category', 'event').get(title='Primi passi con Azul')
        card = self.render('{% table_card table %}', table=table)
        row = self.render('{% appointment_row "table" table %}', table=table)
        self.assert_both_say(card, row, table.title, 'tracking-wide">Tavolo</span>', table.category.name,
                             table.physical_table.name,
                             f'{table.max_players - table.total_players} posti liberi su {table.max_players}')
        self.assert_both_say(card, row, f'</span> · {table.game} · {table.category.name} · {table.event.name}')
        # The card: the place, then the play area and the station on a line of their own
        spot = ' · '.join(a.name for a in (table.play_area, table.physical_table) if a)
        self.assertIn(f'<span class="truncate">{spot}</span>', card)
        self.assertEqual(card.count('<span class="truncate">'), 3)  # the place, the spot, the seats
        self.assertEqual(card.count(table.physical_table.name), 1)

    def test_both_layouts_respect_hidden_attendance_and_dedicated_artwork(self):
        event = self.data.event
        event.matching_date = event.dates.get().date
        event.row_attendance = 71
        event.show_participants = False
        for template in ('{% event_card event %}', '{% appointment_row "event" event %}'):
            event.cover = None
            html = self.render(template, event=event, day_attendance={(event.pk, event.matching_date): 71})
            self.assertNotIn('<img', html)
            self.assertNotIn('persone attese', html)
            event.cover = 'event-covers/poster.jpg'
            html = self.render(template, event=event)
            self.assertIn('object-contain', html)
            self.assertIn(event.own_cover_url, html)

    def test_full_and_unlimited_tables_do_not_advertise_seats_in_the_archive(self):
        table = Table.objects.get(title='Tavolo aperto')
        table.external_players = table.max_players
        template = '{% appointment_row "table" table %}'
        self.assertIn(italian('Table is full'), self.render(template, table=table))
        table.unlimited_seats = True
        self.assertIn(italian('Unlimited seats'), self.render(template, table=table))
        table.date = timezone.localdate() - timedelta(days=1)
        self.assertNotIn(italian('Unlimited seats'), self.render(template, table=table))

    def test_an_event_card_has_no_game_nor_spot(self):
        event = self.data.event
        event.matching_date = event.dates.get().date
        card = self.render('{% event_card event %}', event=event)
        self.assertIn('tracking-wide">Evento</span></p>', card)
        self.assertEqual(card.count('<span class="truncate">'), 2)  # the place and the people, no spot

    def test_an_event(self):
        event = self.data.event
        day = event.dates.get()
        event.matching_date, event.matching_time = day.date, day.opening_time  # as a list gives it
        card = self.render('{% event_card event %}', event=event)
        row = self.render('{% appointment_row "event" event %}', event=event)
        self.assert_both_say(card, row, event.name, 'tracking-wide">Evento</span>', event.place_label,
                             f'{day.opening_time:%H:%M}')

    def test_a_festival_is_marked_with_its_violet_in_rows(self):
        festival = self.data.festival
        festival.matching_date, festival.matching_time = festival.start_date, None
        row = self.render('{% appointment_row "festival" festival %}', festival=festival)
        self.assertIn('border-l-4 border-l-festival', row)
        self.assertIn('tracking-wide text-festival">Fiera</span>', row)  # its type, Festival.type
        festival.status = 'cancelled'  # «Annullata», its gender in Italian
        self.assertIn('Annullata', self.render('{% appointment_row "festival" festival %}', festival=festival))
        event_row = self.render('{% appointment_row "event" event %}', event=self.data.event)
        self.assertNotIn('border-l-festival', event_row)
        self.assertNotIn('tracking-wide text-festival', event_row)

    def test_always_three_lines(self):
        event = self.data.event  # no festival: the type alone on the detail line
        event.matching_date, event.matching_time = event.dates.get().date, None
        body = self.body(self.render('{% appointment_row "event" event %}', event=event))
        self.assertIn('tracking-wide">Evento</span></p>', body)
        table = Table.objects.get(title='Tavolo aperto')
        body = self.body(self.render('{% appointment_row "table" table %}', table=table))
        self.assertEqual(body.count('<p class'), 3)  # title, detail and seats, around the place line

    def test_the_usual_state_goes_unsaid(self):
        table = Table.objects.get(title='Tavolo aperto')
        self.assertNotIn('>Aperto<', self.body(self.render('{% appointment_row "table" table %}', table=table)))
        Table.objects.filter(pk=table.pk).update(status=Table.ONGOING)
        table.refresh_from_db()
        self.assertIn('In corso', self.body(self.render('{% appointment_row "table" table %}', table=table)))

    def test_being_in_is_said_where_the_list_is_not_yours(self):
        self.client.force_login(self.data.player.user)
        mine = self.client.get(reverse('account-activities')).content.decode()
        self.assertNotIn(italian("You're in"), mine)
        self.assertNotIn('<img', mine[mine.index('<main'):mine.index('</main>')])  # compact: no covers
        page = self.client.get(reverse('location-detail', args=[self.data.negozio.slug])).content.decode()
        cards = page[page.index('id="location-activities-title"'):]
        self.assertIn(italian("You're in"), cards)  # the location's «Attività» cards

    def test_a_table_without_a_title(self):
        table = Table.objects.get(title='Tavolo in fiera')
        Table.objects.filter(pk=table.pk).update(title='')
        table.refresh_from_db()
        body = self.body(self.render('{% appointment_row "table" table %}', table=table))
        self.assertIn(f'text-content">{table.game}</p>', body)  # the game names it, once
        self.assertEqual(body.count(str(table.game)), 1)
        Table.objects.filter(pk=table.pk).update(game=None)
        table.refresh_from_db()
        self.assertIn(italian('Game TBD'), self.body(self.render('{% appointment_row "table" table %}', table=table)))
