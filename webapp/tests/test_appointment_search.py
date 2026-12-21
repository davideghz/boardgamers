from datetime import date, time, timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from webapp.factories import GameFactory, LocationFactory, UserProfileFactory
from webapp.models import Event, EventDate, Festival, FestivalDate, Table
from webapp.tests.test_location_table_access import italian


class AppointmentSearchTest(TestCase):
    def setUp(self):
        self.club = LocationFactory(name='Magno Gato')
        self.venue = LocationFactory(name='Fiera di Vicenza')
        self.first = timezone.localdate() + timedelta(days=3)
        self.last = self.first + timedelta(days=2)
        self.festival = Festival.objects.create(name='Festival', venue_location=self.venue, status=Event.PUBLISHED)
        self.event = Event.objects.create(name='Ludoteca', organizer_location=self.club, venue_location=self.venue,
                                          festival=self.festival, status=Event.PUBLISHED)
        for day in (self.first, self.last):
            FestivalDate.objects.create(festival=self.festival, date=day, opening_time=time(9))
            EventDate.objects.create(event=self.event, date=day, opening_time=time(10))
        self.table = Table.objects.create(
            title='Finale', event=self.event, date=self.last, time=time(11), game=GameFactory(name='Azul'),
        )
        self.url = reverse('appointment-search')

    def results(self, params=None):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        return response.context['items']

    def test_at_keeps_sponsored_events_without_duplicating_or_changing_venue(self):
        sponsor = LocationFactory()
        self.event.sponsor_locations.add(sponsor, self.club)
        self.assertEqual(self.results({'at': sponsor.slug}), [('event', self.event)])
        self.assertEqual(self.results({'at': self.club.slug}), [('event', self.event)])
        self.assertEqual(self.results({'location': sponsor.slug}), [])
        self.assertEqual(self.results({'organizer': sponsor.slug}), [])

    def test_day_layout_uses_the_matching_day_once_per_group(self):
        response = self.client.get(self.url, {'layout': 'day', 'location': self.venue.slug})
        self.assertContains(response, '<h2 class="pt-3 text-base font-bold text-content">', count=2)
        self.assertContains(response, '10:00')
        self.assertContains(response, '11:00')
        self.assertContains(response, 'name="layout" value="day"')
        self.assertNotContains(response, 'min-w-[48px]')

    def test_distinguishes_organizer_from_venue_and_preserves_provenance(self):
        params = {'q': 'Festival', 'location': self.venue.slug, 'organizer': self.club.slug}
        self.assertEqual(self.results(params), [
            ('festival', self.festival), ('event', self.event), ('table', self.table),
        ])
        self.assertEqual(self.results({**params, 'location': self.club.slug}), [])
        self.assertContains(self.client.get(self.url, params), self.table.get_absolute_url())
        self.assertEqual(self.results({**params, 'type': 'festivals'}), [('festival', self.festival)])

    def test_filters_actual_days_and_hides_drafts_and_disabled_program(self):
        items = dict((kind, item) for kind, item in self.results())
        self.assertEqual([items['festival'].matching_date, items['event'].matching_date,
                          items['table'].date], [self.first, self.first, self.last])
        self.event.table_booking_enabled = False
        self.event.save()
        self.assertNotIn(('table', self.table), self.results())
        self.event.status = Event.DRAFT
        self.event.save()
        self.assertEqual(self.results(), [('festival', self.festival)])

    def test_combined_results_page(self):
        for i in range(16):
            Table.objects.create(title=f'Serata {i}', location=self.club, date=self.last, time=time(23))
        first_page = self.client.get(self.url, {'location': self.club.slug, 'page': 1})
        second_page = self.client.get(self.url, {'location': self.club.slug, 'page': 2})
        self.assertTrue(first_page.context['is_paginated'])
        self.assertEqual(len(second_page.context['items']), 1)
        self.assertTrue(set(first_page.context['items']).isdisjoint(second_page.context['items']))
        self.assertContains(first_page, f'location={self.club.slug}&amp;page=2')
        self.assertEqual(len(self.results({'page': 2})), 4)

    def test_registered_venue_and_organizer_apply_to_the_right_results(self):
        standalone = Table.objects.create(title='Serata soci', location=self.club, date=self.last, time=time(12))
        self.assertEqual(self.results({'location': self.club.slug}), [('table', standalone)])
        self.assertNotIn(('table', standalone), self.results({'organizer': self.club.slug}))
        self.assertIn(('table', self.table), self.results({'location': self.venue.slug}))
        self.assertEqual(self.results({'q': 'azul'}), [('table', self.table)])

    def test_festival_organizer_filter_matches_only_its_event_days(self):
        self.event.dates.filter(date=self.first).delete()
        filters = {'type': 'festivals', 'organizer': self.club.slug}
        (kind, festival), = self.results(filters)
        self.assertEqual((kind, festival, festival.matching_date), ('festival', self.festival, self.last))

    def test_public_child_does_not_disclose_its_draft_festival(self):
        self.festival.status = Event.DRAFT
        self.festival.save(update_fields=['status'])
        self.assertEqual(self.results({'q': self.festival.name}), [])
        response = self.client.get(self.url)
        self.assertContains(response, self.event.name)
        self.assertContains(response, self.table.title)
        self.assertNotContains(response, self.festival.name)

    def test_past_uses_most_recent_actual_day_and_old_periods_mean_upcoming(self):
        saturday = date(2020, 11, 28)
        friday = saturday - timedelta(days=1)
        sunday = saturday + timedelta(days=1)
        for day in (friday, saturday, sunday):
            FestivalDate.objects.create(festival=self.festival, date=day, opening_time=time(8))
            EventDate.objects.create(event=self.event, date=day, opening_time=time(8))
        with patch('webapp.views.appointment_search.timezone.localdate', return_value=sunday):
            past, = self.results({'type': 'events', 'when': 'past'})
            # Today, This weekend and the date range are gone: their old links list the upcoming
            for when in ('today', 'weekend', 'range'):
                upcoming, = self.results({'type': 'events', 'when': when, 'date_from': 'x'})
                self.assertEqual(upcoming[1].matching_date, sunday)
        self.assertEqual(past[1].matching_date, saturday)

    def test_tabs_reset_page_and_keep_filters(self):
        response = self.client.get(self.url, {'type': 'events', 'q': 'Ludoteca', 'page': 2})
        self.assertContains(response, f'href="{self.url}?q=Ludoteca"')
        self.assertContains(response, f'href="{reverse("table-index")}?q=Ludoteca"')
        response = self.client.get(self.url, {'type': 'events'})
        self.assertContains(response, f'href="{self.url}"')

    def test_search_pickers_restore_both_url_filters_and_preserve_them_in_links(self):
        for i in range(15):
            Table.objects.create(title=f'Tavolo {i}', event=self.event, date=self.last, time=time(12))
        filters = {'location': self.venue.slug, 'organizer': self.club.slug}
        response = self.client.get(self.url, filters)
        self.assertContains(response, f'name="location" value="{self.venue.slug}"')
        self.assertContains(response, f'name="organizer" value="{self.club.slug}"')
        self.assertContains(response, 'data-value-key="slug"', count=2)
        self.assertNotContains(response, '<select name="location"')
        self.assertNotContains(response, '<select name="organizer"')
        query = f'location={self.venue.slug}&amp;organizer={self.club.slug}'
        self.assertContains(response, f'href="{reverse("event-index")}?{query}"')
        self.assertContains(response, f'href="?{query}&amp;page=2"')

    def test_location_picker_search_limits_suggestions_to_each_public_role(self):
        draft = LocationFactory(city='Casale Demo')
        Event.objects.create(name='Proposta', organizer_location=draft, venue_location=draft)
        for location in (self.club, self.venue):
            location.city = draft.city
            location.save(update_fields=['city'])

        url = reverse('location-search')
        for scope, expected in (
            ('venue', {self.venue.slug}),
            ('organizer', {self.club.slug}),
            ('', {self.venue.slug, self.club.slug, draft.slug}),
        ):
            with self.subTest(scope=scope):
                response = self.client.get(url, {'scope': scope, 'q': 'Casale'})
                self.assertEqual({item['slug'] for item in response.json()['results']}, expected)

    def test_tables_of_unmapped_events_do_not_show_an_empty_organizer(self):
        legacy = Event.objects.create(name='Legacy event', status=Event.PUBLISHED)
        EventDate.objects.create(event=legacy, date=self.last)
        Table.objects.create(title='Legacy table', event=legacy, date=self.last)
        with override('en'):
            response = self.client.get(self.url, {'type': 'tables', 'q': 'Legacy'}, HTTP_ACCEPT_LANGUAGE='en')
        self.assertContains(response, 'Legacy table')
        self.assertNotContains(response, 'Organizing location · <')
        self.assertNotContains(response, 'Associazione organizzatrice · <')

    def test_null_characters_in_the_filters_are_rejected(self):
        for name in ('q', 'location', 'organizer'):
            with self.subTest(name=name):
                response = self.client.get(self.url, {name: 'a\x00'})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['search_error'])
        response = self.client.get(reverse('location-search'), {'q': 'Magno\x00'})
        self.assertEqual([item['slug'] for item in response.json()['results']], [self.club.slug])

    def test_search_filters_are_translated_in_italian(self):
        with override('it'):
            response = self.client.get(reverse('appointment-search'), HTTP_ACCEPT_LANGUAGE='it')
        self.assertContains(response, 'Tipo di risultato')
        self.assertContains(response, 'In programma')
        self.assertContains(response, 'Associazione organizzatrice')
        self.assertContains(response, 'data-title="Cerca un&#x27;associazione organizzatrice"')

    def test_home_links_to_filtered_search_and_previews_only_upcoming_public_festivals(self):
        draft = Festival.objects.create(name='Hidden exhibition')
        past = Festival.objects.create(name='Past exhibition', status=Event.PUBLISHED)
        FestivalDate.objects.create(festival=draft, date=self.first)
        FestivalDate.objects.create(festival=past, date=timezone.localdate() - timedelta(days=1))

        response = self.client.get(reverse('home'))
        # In the sidebar and in the drawer: "Find a place to play" and "Activities"; then the hero's
        # "Find a place to play" and the "See all" of the home's "Activities" (with the address of
        # its upcoming tab in data-upcoming-href)
        self.assertContains(response, f'href="{self.url}"', count=7)
        # "See all" of the home's "Activities" leads to the search, not to the tables or events index
        self.assertContains(response, f'href="{reverse("festival-list")}"')
        self.assertContains(response, self.festival.get_absolute_url())
        self.assertNotContains(response, draft.name)
        self.assertNotContains(response, past.name)

    def test_location_activities_link_to_the_search_at_the_location(self):
        for location in (self.club, self.venue):
            with self.subTest(location.name):
                response = self.client.get(reverse('location-detail', args=[location.slug]))
                self.assertContains(response, f'href="{self.url}?at={location.slug}"')
                self.assertContains(response, f'data-past-href="{self.url}?when=past&amp;at={location.slug}"')

    def test_one_list_pattern(self):
        """E2, like My activities: type and period as segments, the keywords, the filters as
        chips that show their own state, result rows. No filters dialog."""
        params = {'type': 'events', 'q': 'Ludoteca', 'location': self.venue.slug, 'when': 'past'}
        response = self.client.get(self.url, params)
        self.assertEqual(response.context['paginator'].count, 0)
        self.assertNotContains(response, 'id="search-filters"')
        self.assertNotContains(response, italian('Apply filters'))
        self.assertContains(response, f'href="?type=events&amp;q=Ludoteca&amp;location={self.venue.slug}"')  # Upcoming
        # The venue chip is on, with the venue's name; the organizer chip is off
        self.assertContains(response, f'<span data-picker-title class="max-w-[12rem] truncate">{self.venue.name}</span>')
        self.assertContains(response, 'data-submit-on-select="1"', count=2)
        self.assertEqual(response.context['reset_url'], '?type=events&when=past')  # keeps type and period
        self.assertContains(response, italian('Clear all'))

        response = self.client.get(self.url, {'type': 'events'})
        self.assertEqual(response.context['paginator'].count, 1)
        self.assertContains(response, self.event.get_absolute_url())
        self.assertNotContains(response, italian('Clear all'))

    def test_past_results_are_marked(self):
        evening = Event.objects.create(name='Serata passata', organizer_location=self.club, status=Event.PUBLISHED)
        EventDate.objects.create(event=evening, date=timezone.localdate() - timedelta(days=2), opening_time=time(20))
        response = self.client.get(self.url, {'type': 'events', 'when': 'past'})
        self.assertTrue(response.context['past'])
        self.assertEqual(response.context['items'], [('event', evening)])
        self.assertContains(response, evening.get_absolute_url())


class PresetListsTest(TestCase):
    """E3: /tables/, /events/ and /festivals/ are the search with the type preset."""

    setUp = AppointmentSearchTest.setUp

    def get(self, name, params=None):
        response = self.client.get(reverse(name), params)
        self.assertEqual(response.status_code, 200)  # no redirect: links and SEO stay
        return response

    def test_the_three_old_urls_render_the_search(self):
        for name, search_type, kind, item in (
            ('table-index', 'tables', 'table', self.table),
            ('event-index', 'events', 'event', self.event),
            ('festival-list', 'festivals', 'festival', self.festival),
        ):
            with self.subTest(name):
                response = self.get(name, {'type': 'all'})  # the preset wins
                self.assertEqual(response.context['search_type'], search_type)
                self.assertEqual(response.context['items'], [(kind, item)])
                self.assertContains(response, f'action="{reverse(name)}"')
                self.assertNotContains(response, 'name="type"')
                self.assertRegex(response.content.decode(), rf'href="{reverse(name)}"\s+aria-current="page"')

    def test_old_parameters_are_translated(self):
        past = Table.objects.create(title='Vecchio', location=self.club, date=timezone.localdate() - timedelta(days=4))
        for params in ({'tab': 'past'}, {'past': '1'}):
            with self.subTest(params):
                response = self.get('table-index', {**params, 'location': self.club.slug})
                self.assertEqual(response.context['when'], 'past')
                self.assertEqual(response.context['items'], [('table', past)])

    def test_at_matches_venue_or_organizer(self):
        other = LocationFactory(name='Altro club')
        elsewhere = Event.objects.create(name='Trasferta', organizer_location=other, venue_location=self.club,
                                         status=Event.PUBLISHED)
        EventDate.objects.create(event=elsewhere, date=self.first)
        standalone = Table.objects.create(title='Serata', location=self.club, date=self.first, time=time(21))

        response = self.get('event-index', {'at': self.club.slug})
        self.assertEqual({item for _, item in response.context['items']}, {self.event, elsewhere})
        self.assertContains(response, f'<input type="hidden" name="at" value="{self.club.slug}">')
        self.assertContains(response, italian('At: %(name)s') % {'name': self.club.name})  # its chip
        self.assertContains(response, 'href="?"')  # removes it

        tables = {item for _, item in self.get('table-index', {'at': self.club.slug}).context['items']}
        self.assertEqual(tables, {self.table, standalone})  # the event's table: organized here
        festivals = self.get('festival-list', {'at': self.club.slug}).context['items']
        self.assertEqual(festivals, [('festival', self.festival)])  # the event is part of it
        self.assertEqual(self.get('festival-list', {'at': other.slug}).context['items'], [])

    def test_festival_drafts_for_their_managers_and_the_approvers(self):
        draft = Festival.objects.create(name='Bozza di fiera')
        manager = UserProfileFactory()
        draft.managers.add(manager)
        self.assertNotContains(self.get('festival-list'), draft.name)

        self.client.force_login(UserProfileFactory().user)
        self.assertEqual(self.get('festival-list').context['drafts'], [])

        self.client.force_login(manager.user)
        response = self.get('festival-list')
        self.assertEqual(response.context['drafts'], [('festival', draft)])
        self.assertContains(response, draft.get_absolute_url())
        # Creating goes through «+ Crea», not through the lists of festivals and events
        main = response.content.decode().split('<main', 1)[1]
        self.assertNotIn(f'href="{reverse("festival-create")}"', main)
        main = self.get('event-index').content.decode().split('<main', 1)[1]
        self.assertNotIn(f'href="{reverse("event-create")}"', main)
