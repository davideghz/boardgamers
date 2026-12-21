from django.test import TestCase
from django.urls import reverse

from webapp.models import Event, LocationGame
from webapp.services.festival_catalog import FestivalCatalog
from webapp.services.ui_personas import EVENT_GAMES, FAIR_TABLES, SPONSOR_LOGO_COLORS, seed_ui_personas
from webapp.tests.test_location_table_access import italian


class FestivalPageTest(TestCase):
    """A festival's overview: «Your festival» (the user's tables and events there),
    «What you can do» (book a table, the library, the initiatives), «Sponsor»; the side column has
    the days, «Dove» and its links. «Iniziative» says what each event brings (tables open to the
    public, a library, or free play). The days are chosen in one panel, an event's too."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.festival = cls.data.festival
        cls.url = cls.festival.get_absolute_url()

    def get(self, persona=None, url=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(url or self.url)

    def section(self, html, section_id):
        start = html.index(f'id="{section_id}"')
        return html[start:html.index('</section>', start)]

    def test_what_each_event_brings(self):
        url = reverse('festival-initiatives', args=[self.festival.slug])
        events = self.section(self.get(url=url).content.decode(), 'festival-events')
        shop, association = events.index('Negozio Demo in fiera'), events.index('Associazione Demo in fiera')
        shop_row = events[shop:events.index('</li>', shop)]
        association_row = events[association:events.index('</li>', association)]
        self.assertIn(italian('Bookable tables'), shop_row)
        self.assertIn(f"{italian('Library')} · 2", shop_row)
        self.assertIn(italian('Free play'), association_row)
        self.assertNotIn(italian('Bookable tables'), association_row)

    def test_about_first_in_a_few_lines(self):
        """«Informazioni» opens the main column, folded to a few lines with «Read more», as a
        location's and an event's (partials/_about.html)."""
        html = self.get('manager').content.decode()
        about = html.index('id="festival-description"')
        self.assertLess(about, html.index('id="festival-mine"'))
        self.assertLess(about, html.index('id="festival-todo"'))
        self.assertIn('line-clamp-3', html[html.rindex('<div', 0, about):about + 200])
        self.assertIn(italian('Read more'), html)
        for page in (self.data.event.get_absolute_url(), reverse('location-detail', args=[self.data.negozio.slug])):
            self.assertTemplateUsed(self.get(url=page), 'partials/_about.html')

    def test_what_you_can_do(self):
        """The festival's other pages, with what they hold: no tables nor library on the overview."""
        response = self.get('newcomer')
        todo = self.section(response.content.decode(), 'festival-todo')
        for name in ('festival-program', 'festival-games', 'festival-initiatives'):
            self.assertIn(f'href="{reverse(name, args=[self.festival.slug])}"', todo)
        self.assertIn(italian('Book a table'), todo)
        self.assertEqual((response.context['open_tables'], response.context['library_total']),
                         (1 + len(FAIR_TABLES), 2))
        self.assertNotContains(response, 'id="event-tables"')
        self.assertNotContains(response, 'id="event-library"')

    def test_your_festival(self):
        """The tables played there and the events chosen; nothing for who has neither. The days
        chosen are ticked in the side column, not said again here."""
        self.assertNotContains(self.get('newcomer'), 'id="festival-mine"')
        player = self.get('player')
        self.assertNotContains(player, 'id="festival-mine"')  # a day chosen, nothing played there
        self.assertNotContains(player, italian("You're coming on"))
        manager = self.get('manager')
        self.assertIn('Tavolo in fiera', self.section(manager.content.decode(), 'festival-mine'))
        # Their tables, not the initiative too: they did not choose its days
        self.assertEqual({kind for kind, _item in manager.context['my_activities']}, {'table'})

    def test_a_locations_library_counts_at_a_festival(self):
        """A club that brings its own library to the fair: its games count for its event."""
        event = Event.objects.get(name='Associazione Demo in fiera')
        Event.objects.filter(pk=event.pk).update(catalog_mode=Event.CATALOG_LOCATION, enable_public_games=True)
        LocationGame.objects.create(location=event.organizer_location, game=self.data.tables['library'].game)
        self.assertEqual(FestivalCatalog(self.festival).games_per_event()[event.pk], 1)

    def test_sponsors_and_links(self):
        html = self.get().content.decode()
        sponsors = self.section(html, 'festival-sponsors')
        for name in SPONSOR_LOGO_COLORS:
            self.assertIn(name, sponsors)
        self.assertIn('rel="sponsored noopener"', sponsors)
        for url in (self.festival.website, self.festival.facebook_url, self.festival.instagram_url):
            self.assertIn(f'href="{url}"', html)

    def test_sponsors_are_rows_leading_to_their_site_or_location(self):
        """As location rows: a website opens in a new tab, marked as sponsored; a location's sponsor
        without one leads to its page; with neither it is no link."""
        Sponsor = self.festival.sponsors.model
        circolo = Sponsor.objects.create(name='Circolo sponsor', location=self.data.circolo)
        plain = Sponsor.objects.create(name='Plain sponsor')
        self.festival.sponsors.add(circolo, plain)
        sponsors = self.section(self.get().content.decode(), 'festival-sponsors')
        self.assertIn('href="https://example.com/editore-demo" rel="sponsored noopener" target="_blank"', sponsors)
        self.assertNotIn('>example.com</p>', sponsors)  # the link says where it goes
        self.assertEqual(sponsors.count('class="h-10 rounded-lg flex-shrink-0 w-16 '), 4)  # room for logos
        circolo_url = reverse('location-detail', args=[self.data.circolo.slug])
        self.assertIn(f'href="{circolo_url}" class=', sponsors)
        self.assertIn(f'>{self.data.circolo.city}</p>', sponsors)
        self.assertEqual(sponsors.count('rel="sponsored'), len(SPONSOR_LOGO_COLORS))
        plain_row = sponsors[sponsors.rindex('<li', 0, sponsors.index('Plain sponsor')):]
        self.assertNotIn('<a ', plain_row[:plain_row.index('</li>')])

    def dialog(self, html):
        start = html.index('<dialog id="attend-days"')
        return html[start:html.index('</dialog>', start)]

    def test_take_part_by_persona(self):
        visitor = self.get()
        self.assertContains(visitor, italian('Log in to attend'))
        self.assertContains(visitor, '%23attend-days')  # back from the login, the panel opens
        self.assertNotContains(visitor, '<dialog id="attend-days"')
        newcomer = self.get('newcomer').content.decode()
        self.assertIn("getElementById('attend-days')", newcomer)  # «Partecipa», in the banner
        panel = self.dialog(newcomer)
        self.assertEqual(panel.count('name="days"'), 2)
        self.assertNotIn(' checked>', panel)
        self.assertIn('name="csrfmiddlewaretoken"', panel)
        self.assertIn(italian('Attend'), panel)
        # The player picked the first day: it is ticked, and they update it
        player = self.get('player').content.decode()
        self.assertIn(italian('Edit participation'), player)
        panel = self.dialog(player)
        self.assertEqual(panel.count(' checked>'), 1)
        self.assertIn(italian('Update dates'), panel)

    def test_the_banner_on_every_page(self):
        """Whole on the overview, a band on the program, the library and the initiatives."""
        self.assertFalse(self.get().context['hero_compact'])
        for name in ('festival-program', 'festival-games', 'festival-initiatives'):
            with self.subTest(name):
                response = self.get(url=reverse(name, args=[self.festival.slug]))
                self.assertTrue(response.context['hero_compact'])
                self.assertContains(response, 'bg-festival-gradient')  # no cover: the festivals' violet
                self.assertContains(response, self.festival.name)

    def test_the_figures_are_for_the_managers(self):
        figure = italian('Expected daily attendances')
        self.assertNotContains(self.get('organizer'), figure)
        self.assertContains(self.get('organizer', reverse('festival-manage', args=[self.festival.slug])), figure)

    def test_its_managers_set_the_links(self):
        self.client.force_login(self.data.organizer.user)
        url = reverse('festival-manage-data', args=[self.festival.slug])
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
        cls.festival = cls.data.festival
        cls.program = reverse('festival-program', args=[cls.festival.slug])

    def titles(self, response):
        return [table.title for day in response.context['agenda_days'] for slot in day['slots']
                for table in slot['tables']]

    def test_the_event_programs_page(self):
        """Before the festival, all days, as an event's program; then one day at a time."""
        first, second = (day.date for day in self.festival.dates.order_by('date'))
        response = self.client.get(self.program)
        self.assertTrue(response.context['all_days'])
        by_day = [['Tavolo in fiera'] + [title for title, day, *_ in FAIR_TABLES if day == 0],
                  [title for title, day, *_ in FAIR_TABLES if day == 1]]
        titles = self.titles(response)  # the first day's, then the second's
        self.assertCountEqual(titles[:len(by_day[0])], by_day[0])
        self.assertCountEqual(titles[len(by_day[0]):], by_day[1])
        self.assertCountEqual(self.titles(self.client.get(self.program, {'date': second.isoformat()})), by_day[1])
        self.assertTemplateUsed(response, 'events/_program.html')

    def test_the_grid_has_a_column_per_initiative(self):
        Event.objects.filter(name='Associazione Demo in fiera').update(table_booking_enabled=True)
        first = self.festival.dates.order_by('date').first().date
        response = self.client.get(self.program, {'view': 'grid', 'date': first.isoformat()})
        columns = response.context['grid']['columns']
        # Each initiative, and the location running it under its name
        self.assertCountEqual([(column['label'], column['sub']) for column in columns],
                              [('Negozio Demo in fiera', 'Negozio Demo'), ('Associazione Demo in fiera', 'Associazione Demo')])
        self.assertContains(response, '?from=festival-program')

    def test_all_days_offers_the_grid_of_the_first_day(self):
        first = self.festival.dates.order_by('date').first().date
        response = self.client.get(self.program)
        self.assertTrue(response.context['all_days'])
        self.assertContains(response, f'?date={first.isoformat()}&amp;view=grid')

    def test_the_rows_of_the_activities(self):
        """Its agenda: the compact rows of My activities, each leading back to the program; the
        time is in each row's date block, so no slot headers."""
        response = self.client.get(self.program)
        html = response.content.decode()
        self.assertEqual(html.count('?from=festival-program"'), 1 + len(FAIR_TABLES))
        self.assertNotIn('sm:border-l-2', html)  # the old slot column

    def test_the_festival_page_leads_to_it(self):
        html = self.client.get(self.festival.get_absolute_url()).content.decode()
        self.assertIn(f'href="{self.program}"', html)

    def test_a_table_leads_back_to_the_festival(self):
        table = self.data.tables['fair']
        url = reverse('event_table_detail', args=[table.event.slug, table.slug])
        back = f'href="{self.festival.get_absolute_url()}"'
        self.assertContains(self.client.get(url, {'from': 'festival'}), back)
        self.assertContains(self.client.get(url, {'from': 'festival-program'}), f'href="{self.program}"')
        self.assertNotContains(self.client.get(url), back)  # opened from the event: back to it
        # Joining keeps the way back
        self.client.force_login(self.data.newcomer.user)
        response = self.client.post(reverse('join_table', args=[table.slug]) + '?from=festival', follow=True)
        self.assertEqual(response.redirect_chain[-1][0], f'{url}?from=festival')
        self.assertContains(response, back)


class FestivalEventPageTest(TestCase):
    """An event of a festival belongs to it: on top the festival's band and bar, as on the festival's
    other pages; then the event's own head first in the main column, with its organizer, its name
    and its own cover only (events/_initiative_head.html)."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.festival = cls.data.festival
        cls.event = Event.objects.get(name='Negozio Demo in fiera')

    def hero(self, html):
        start = html.index('<section class="mb-4">')
        return html[start:html.index('</section>', start)]

    def head(self, html):
        start = html.index('lg:col-span-2 space-y-8">')
        return html[start:html.index('</section>', start)]

    def test_the_festivals_band_and_its_bar(self):
        html = self.client.get(self.event.get_absolute_url()).content.decode()
        band = self.hero(html)
        self.assertIn('bg-festival-gradient', band)
        self.assertNotIn(f'src="{self.festival.cover_url}"', band)
        self.assertIn(self.festival.name, band)
        self.assertNotIn(self.event.name, band)
        self.assertNotIn('class="hero-cover', html)  # no second banner

    def test_the_events_head_in_the_page(self):
        html = self.client.get(self.event.get_absolute_url()).content.decode()
        head = self.head(html)
        self.assertIn(f'leading-tight text-white md:text-4xl">{self.event.name}</h1>', head)  # on its band
        self.assertIn(reverse('location-detail', args=[self.event.organizer_location.slug]), head)
        # Without a cover of its own, no image: not its organizer's fallback, nor the festival's
        self.assertNotIn('<img', head)
        self.assertIn(italian('Organized by'), html)

    def test_an_event_on_its_own_keeps_its_hero(self):
        event = self.data.event
        html = self.client.get(event.get_absolute_url()).content.decode()
        hero = self.hero(html)
        self.assertIn(reverse('location-detail', args=[event.organizer_location.slug]), hero)
        self.assertNotIn(self.festival.get_absolute_url(), html)

    def test_the_festival_page_has_the_same_hero(self):
        html = self.client.get(self.festival.get_absolute_url()).content.decode()
        self.assertIn('bg-festival-gradient', self.hero(html))
        self.assertNotIn('border-l-festival', self.hero(html))  # the violet edge marks cards and rows
        self.assertNotIn('<img', self.hero(html))
        self.festival.cover = 'festival-covers/test.jpg'
        type(self.festival).objects.filter(pk=self.festival.pk).update(cover=self.festival.cover.name)
        hero = self.hero(self.client.get(self.festival.get_absolute_url()).content.decode())
        self.assertIn(f'src="{self.festival.cover.url}"', hero)
        self.assertIn('object-contain', hero)


class FestivalNavTest(TestCase):
    """The festival's bar, the same on its pages and on its events, the current one marked:
    «Overview», «Initiatives», «Program» when some tables are open to the public, «Library» when
    some events have a public one (festivals/_festival_nav.html)."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.festival = cls.data.festival
        cls.event = Event.objects.get(name='Negozio Demo in fiera')

    def bar(self, url):
        html = self.client.get(url).content.decode()
        start = html.index(f'aria-label="{self.festival.name}"')
        return html[start:html.index('</nav>', start)]

    def current(self, bar):
        import re
        return re.findall(r'aria-current="page">([^<]+)<', bar)

    def test_on_every_page_with_the_current_one(self):
        pages = {
            self.festival.get_absolute_url(): italian('Overview'),
            self.event.get_absolute_url(): italian('Initiatives'),
            reverse('festival-initiatives', args=[self.festival.slug]): italian('Initiatives'),
            reverse('festival-program', args=[self.festival.slug]): italian('Program'),
            reverse('festival-games', args=[self.festival.slug]): italian('Library'),
        }
        for url, current in pages.items():
            with self.subTest(url):
                bar = self.bar(url)
                self.assertEqual(self.current(bar), [current])
                for target in (reverse('festival-program', args=[self.festival.slug]),
                               reverse('festival-games', args=[self.festival.slug])):
                    self.assertIn(f'href="{target}"', bar)

    def test_only_what_the_festival_has(self):
        shop = self.event
        Event.objects.filter(pk=shop.pk).update(table_booking_enabled=False, enable_public_games=False)
        bar = self.bar(self.festival.get_absolute_url())
        self.assertNotIn(reverse('festival-program', args=[self.festival.slug]), bar)
        self.assertNotIn(reverse('festival-games', args=[self.festival.slug]), bar)

    def test_not_on_an_event_on_its_own(self):
        html = self.client.get(self.data.event.get_absolute_url()).content.decode()
        self.assertNotIn(f'aria-label="{self.festival.name}"', html)


class FestivalPartnersAndProgramTest(TestCase):
    """«In collaborazione con»: the locations running the festival's published initiatives, as the
    cards of the locations list. The program filters by initiative, the location under its name."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.festival = cls.data.festival

    def test_the_locations_of_its_initiatives(self):
        html = self.client.get(self.festival.get_absolute_url()).content.decode()
        start = html.index('id="festival-collaborators"')
        section = html[start:html.index('</section>', start)]
        self.assertIn(italian('In partnership with'), section)
        for location in (self.data.negozio, self.data.associazione):
            self.assertIn(reverse('location-detail', args=[location.slug]), section)
            self.assertIn(f'>{location.city}</p>', section)  # as location rows
        self.assertNotIn(reverse('location-detail', args=[self.data.circolo.slug]), section)
        # A draft initiative does not bring its location
        Event.objects.filter(festival=self.festival, organizer_location=self.data.associazione).update(
            status=Event.DRAFT)
        html = self.client.get(self.festival.get_absolute_url()).content.decode()
        self.assertNotIn(reverse('location-detail', args=[self.data.associazione.slug]),
                         html[html.index('id="festival-collaborators"'):])

    def test_the_program_by_initiative(self):
        response = self.client.get(reverse('festival-program', args=[self.festival.slug]))
        self.assertEqual([name for _pk, name in response.context['event_options']], ['Negozio Demo in fiera'])
        self.assertNotContains(response, 'popovertarget="filter-event-menu"')  # one initiative: no filter
        # The only one is the one chosen: its own program, with its areas and categories
        self.assertEqual([name for _pk, name in response.context['area_options']], ['Padiglione A', 'Padiglione B'])
        self.assertContains(response, 'popovertarget="filter-category-menu"')
        self.assertEqual(response.context['active_filter_count'], 0)

    def test_more_initiatives_show_them_all_until_one_is_chosen(self):
        Event.objects.filter(name='Associazione Demo in fiera').update(table_booking_enabled=True)
        response = self.client.get(reverse('festival-program', args=[self.festival.slug]))
        self.assertContains(response, 'popovertarget="filter-event-menu"')
        self.assertEqual(response.context['area_options'], [])
        self.assertTrue(response.context['program_shows_event'])

    def test_the_initiative_chosen_shows_as_its_own_program(self):
        """Its areas, its categories and its stations as the grid's columns, as on its program;
        its tables still lead back to the festival's."""
        fair = Event.objects.get(name='Negozio Demo in fiera')
        program = reverse('festival-program', args=[self.festival.slug])
        second = self.festival.dates.order_by('date').last().date
        response = self.client.get(program, {'event': fair.pk, 'date': second.isoformat(), 'view': 'grid'})
        self.assertEqual([name for _pk, name in response.context['area_options']], ['Padiglione A', 'Padiglione B'])
        self.assertEqual([name for _pk, name in response.context['category_options']],
                         ['Per famiglie', 'Torneo', 'Dimostrazione'])
        self.assertEqual([column['label'] for column in response.context['grid']['columns']],
                         ['Stand A1', 'Stand A2', 'Stand B1', italian('No station')])
        self.assertEqual(response.context['active_filter_count'], 1)
        self.assertFalse(response.context['program_shows_event'])
        self.assertContains(response, '?from=festival-program')
        # Another initiative drops the areas and categories of this one
        area = fair.play_areas.first()
        html = self.client.get(program, {'event': fair.pk, 'area': area.pk, 'date': second.isoformat()}).content.decode()
        menu = html[html.index('id="filter-event-menu"'):]
        menu = menu[:menu.index('id="filter-area-menu"')]
        self.assertIn(f'href="?date={second.isoformat()}"', menu)  # «Tutte»
        self.assertNotIn('area=', menu)

    def test_an_initiatives_program_keeps_the_festivals_band(self):
        fair = Event.objects.get(name='Negozio Demo in fiera')
        response = self.client.get(reverse('event-program', args=[fair.slug]))
        self.assertEqual(response.context['festival'], self.festival)
        self.assertContains(response, f'aria-label="{self.festival.name}"')  # the festival's bar
        self.assertContains(response, reverse('festival-program', args=[self.festival.slug]))
        response = self.client.get(reverse('event-program', args=[self.data.event.slug]))
        self.assertIsNone(response.context.get('festival'))
