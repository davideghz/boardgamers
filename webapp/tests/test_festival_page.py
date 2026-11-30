from django.test import TestCase
from django.urls import reverse

from webapp.models import Event, LocationGame
from webapp.services.master_catalog import MasterCatalog
from webapp.services.ui_personas import EVENT_GAMES, SPONSOR_LOGO_COLORS, seed_ui_personas
from webapp.tests.test_location_table_access import italian


class FestivalPageTest(TestCase):
    """A festival's page, as an event's: «Eventi» says what each brings (tables open to the public,
    a library, or free play), «Tavoli» one day at a time, «Ludoteca» from all its events, «Sponsor»;
    the side column has «Partecipa», «Dove» and its links."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.master = cls.data.manifestation
        cls.url = cls.master.get_absolute_url()

    def get(self, persona=None, url=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(url or self.url)

    def section(self, html, section_id):
        start = html.index(f'id="{section_id}"')
        return html[start:html.index('</section>', start)]

    def test_what_each_event_brings(self):
        events = self.section(self.get().content.decode(), 'master-event-events')
        shop, association = events.index('Negozio Demo in fiera'), events.index('Associazione Demo in fiera')
        shop_row = events[shop:events.index('</li>', shop)]
        association_row = events[association:events.index('</li>', association)]
        self.assertIn(italian('Bookable tables'), shop_row)
        self.assertIn(f"{italian('Library')} · 2", shop_row)
        self.assertIn(italian('Free play'), association_row)
        self.assertNotIn(italian('Bookable tables'), association_row)

    def test_the_tables_open_to_the_public(self):
        response = self.get('newcomer')
        self.assertIn('Tavolo in fiera', self.section(response.content.decode(), 'event-tables'))  # the event page's section
        self.assertEqual(response.context['tables_day'], self.master.start_date)

    def test_the_library_of_all_its_events(self):
        response = self.get()
        library = self.section(response.content.decode(), 'event-library')  # the event page's section
        self.assertEqual(response.context['library_total'], 2)
        for name in EVENT_GAMES[:2]:
            self.assertIn(name, library)
        self.assertIn('Negozio Demo', library)
        self.assertIn(f'href="{reverse("master-event-games", args=[self.master.slug])}"', library)

    def test_a_locations_library_counts_at_a_festival(self):
        """A club that brings its own library to the fair: its games count for its event."""
        event = Event.objects.get(name='Associazione Demo in fiera')
        Event.objects.filter(pk=event.pk).update(catalog_mode=Event.CATALOG_LOCATION, enable_public_games=True)
        LocationGame.objects.create(location=event.organizer_location, game=self.data.tables['library'].game)
        self.assertEqual(MasterCatalog(self.master).games_per_event()[event.pk], 1)

    def test_sponsors_and_links(self):
        html = self.get().content.decode()
        sponsors = self.section(html, 'master-event-sponsors')
        for name in SPONSOR_LOGO_COLORS:
            self.assertIn(name, sponsors)
        self.assertIn('rel="sponsored noopener"', sponsors)
        for url in (self.master.website, self.master.facebook_url, self.master.instagram_url):
            self.assertIn(f'href="{url}"', html)

    def test_take_part_by_persona(self):
        self.assertContains(self.get(), italian('Log in to attend'))
        newcomer = self.get('newcomer').content.decode()
        attend = self.section(newcomer, 'master-event-attendance')
        self.assertIn(italian('Join'), attend)
        # The player picked the first day: they update it
        self.assertIn(italian('Update dates'), self.section(self.get('player').content.decode(), 'master-event-attendance'))

    def test_the_figures_are_for_the_managers(self):
        figure = italian('Expected daily attendances')
        self.assertNotContains(self.get('organizer'), figure)
        self.assertContains(self.get('organizer', reverse('master-event-manage', args=[self.master.slug])), figure)

    def test_its_managers_set_the_links(self):
        self.client.force_login(self.data.organizer.user)
        url = reverse('master-event-manage-data', args=[self.master.slug])
        form = self.client.get(url).context['form']
        for name in ('website', 'facebook_url', 'instagram_url'):
            self.assertIn(name, form.fields)
        data = {**form.initial, 'facebook_url': 'https://example.com/not-facebook'}
        data = {key: value for key, value in data.items() if value is not None and key != 'cover'}
        response = self.client.post(url, data)
        self.assertIn('facebook_url', response.context['form'].errors)


class FestivalProgramTest(TestCase):
    """The festival's program: all its public tables, one day at a time, as an agenda or a grid
    with one column per event; a table opened from the festival leads back to it."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.master = cls.data.manifestation
        cls.program = reverse('master-event-program', args=[cls.master.slug])

    def titles(self, response):
        return [table.title for day in response.context['agenda_days'] for slot in day['slots']
                for table in slot['tables']]

    def test_the_event_programs_page(self):
        """Before the festival, all days, as an event's program; then one day at a time."""
        first, second = (day.date for day in self.master.dates.order_by('date'))
        response = self.client.get(self.program)
        self.assertTrue(response.context['all_days'])
        self.assertEqual(self.titles(response),
                         ['Tavolo in fiera', 'Partita a Dixit', 'Torneo di Catan', 'Dixit del pomeriggio'])
        self.assertEqual(self.titles(self.client.get(self.program, {'date': second.isoformat()})),
                         ['Torneo di Catan', 'Dixit del pomeriggio'])
        self.assertTemplateUsed(response, 'events/_program.html')

    def test_the_grid_has_a_column_per_event(self):
        first = self.master.dates.order_by('date').first().date
        response = self.client.get(self.program, {'view': 'grid', 'date': first.isoformat()})
        self.assertEqual([column['label'] for column in response.context['grid']['columns']], ['Negozio Demo'])
        self.assertContains(response, '?from=festival-program')

    def test_the_festival_page_leads_to_it(self):
        html = self.client.get(self.master.get_absolute_url()).content.decode()
        self.assertIn(f'href="{self.program}"', html)
        self.assertIn('?from=festival"', html)

    def test_a_table_leads_back_to_the_festival(self):
        table = self.data.tables['fair']
        url = reverse('event_table_detail', args=[table.event.slug, table.slug])
        back = f'href="{self.master.get_absolute_url()}"'
        self.assertContains(self.client.get(url, {'from': 'festival'}), back)
        self.assertContains(self.client.get(url, {'from': 'festival-program'}), f'href="{self.program}"')
        self.assertNotContains(self.client.get(url), back)  # opened from the event: back to it
        # Joining keeps the way back
        self.client.force_login(self.data.newcomer.user)
        response = self.client.post(reverse('join_table', args=[table.slug]) + '?from=festival', follow=True)
        self.assertEqual(response.redirect_chain[-1][0], f'{url}?from=festival')
        self.assertContains(response, back)


class FestivalEventPageTest(TestCase):
    """An event of a festival belongs to it: the way back to the festival, the festival's banner and
    name on top of the hero; its organizer only in the side column («Organizzato da»)."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.master = cls.data.manifestation
        cls.event = Event.objects.get(name='Negozio Demo in fiera')

    def hero(self, html):
        start = html.index('<section class="mb-4">')
        return html[start:html.index('</section>', start)]

    def test_the_festivals_banner_and_the_way_back(self):
        html = self.client.get(self.event.get_absolute_url()).content.decode()
        self.assertIn(f'href="{self.master.get_absolute_url()}"', html[:html.index('<section class="mb-4">')])
        hero = self.hero(html)
        self.assertIn(f'src="{self.master.cover_url}"', hero)
        self.assertIn(self.master.name, hero)
        self.assertNotIn(reverse('location-detail', args=[self.event.organizer_location.slug]), hero)
        self.assertIn(italian('Organized by'), html)

    def test_an_event_on_its_own_keeps_its_hero(self):
        event = self.data.event
        html = self.client.get(event.get_absolute_url()).content.decode()
        hero = self.hero(html)
        self.assertIn(reverse('location-detail', args=[event.organizer_location.slug]), hero)
        self.assertNotIn(self.master.get_absolute_url(), html)

    def test_the_festival_page_has_the_same_hero(self):
        html = self.client.get(self.master.get_absolute_url()).content.decode()
        self.assertIn('hero-cover', self.hero(html))
        # Its cover fades in as an event's: the rule is the site's, not one page's
        self.assertIn('.hero-cover {', html)
