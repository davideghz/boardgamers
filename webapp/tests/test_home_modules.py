import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import ngettext, override, pgettext

from webapp.models import Event, EventDate, EventParticipantDate, Location, LocationFollower, Table
from webapp.services.appointments import ACTIVITY_CARDS, by_day
from webapp.services.manager_todo import (
    DRAFT_EVENTS, EVENTS_WITHOUT_TABLES, FESTIVAL_INVITATIONS, LAYOUT_REQUESTS, MEMBERSHIP_REQUESTS, manager_todo,
)
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

MODULES = ['home-todo', 'home-loans', 'home-next', 'home-my-locations', 'home-start']


class HomeModulesTest(TestCase):
    """The signed-in home: which modules each persona gets, in which order."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def get(self, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(reverse('home'))

    def modules(self, response):
        html = response.content.decode()
        found = [(html.index(f'id="{module}"'), module) for module in MODULES if f'id="{module}"' in html]
        return [module for _position, module in sorted(found)]

    def test_modules_per_persona(self):
        expected = {
            'manager': ['home-todo', 'home-next', 'home-my-locations'],
            'staff': ['home-todo', 'home-next', 'home-my-locations'],
            'member': ['home-loans', 'home-next', 'home-my-locations'],
            'player': ['home-next', 'home-my-locations'],
            'newcomer': ['home-start'],
            'organizer': ['home-next'],  # the festival they run
        }
        for persona, modules in expected.items():
            with self.subTest(persona):
                self.assertEqual(self.modules(self.get(persona)), modules)

    def test_visitors_keep_the_presentation(self):
        response = self.get()
        self.assertEqual(self.modules(response), [])
        self.assertContains(response, italian('Bring your club here'))

    def test_manager_to_do(self):
        keys = [(item.key, item.location.name, item.count) for item in self.get('manager').context['todo_items']]
        # Every event with tables has one; the association's evenings and its day
        # at the festival run without tables on purpose, so they are not listed. The festival's
        # invitation waits for the Circolo; the shop's draft workshop waits to be published.
        self.assertEqual(keys, [
            (MEMBERSHIP_REQUESTS, 'Circolo Demo', 1), (FESTIVAL_INVITATIONS, 'Circolo Demo', 1),
            (DRAFT_EVENTS, 'Associazione Demo', 1), (DRAFT_EVENTS, 'Negozio Demo', 1),
        ])
        # One with none yet, when only the managers create them, is
        Table.objects.filter(event__name='Negozio Demo in fiera').delete()
        Event.objects.filter(name='Negozio Demo in fiera').update(
            table_creation_permission=Location.PERM_MANAGERS_ONLY)
        keys = [(item.key, item.location.name, item.count) for item in self.get('manager').context['todo_items']]
        self.assertIn((EVENTS_WITHOUT_TABLES, 'Negozio Demo', 1), keys)

    def test_staff_to_do_and_my_locations_are_scoped(self):
        response = self.get('staff')
        keys = [(item.key, item.location.name, item.count) for item in response.context['todo_items']]
        # Only Negozio Demo's draft event (activities scope); not Circolo's membership requests or festival invite
        self.assertEqual(keys, [(DRAFT_EVENTS, 'Negozio Demo', 1)])
        roles = dict((location.name, role) for location, role in response.context['quick_locations'])
        self.assertEqual(roles, {'Circolo Demo': 'staff', 'Negozio Demo': 'staff'})
        with override('it'):
            staff_label = pgettext('location role', 'Staff')
        self.assertContains(response, staff_label)

    def test_next_activities_are_the_users_with_their_state(self):
        response = self.get('member')
        titles = [activity.title if kind == 'table' else activity.name
                  for kind, activity in response.context['next_activities']]
        # The event they proposed too, a draft for the location's managers: theirs without registering
        self.assertEqual(sorted(titles), ['Proposta del socio', 'Serata Demo', 'Tavolo per soci'])
        self.assertContains(response, italian('Your next activities'))

    def test_my_locations_show_a_pending_membership(self):
        roles = dict((location.name, role) for location, role in self.get('player').context['quick_locations'])
        self.assertEqual(roles['Circolo Demo'], 'pending')
        self.assertEqual(roles['Negozio Demo'], 'follower')

    def test_my_locations_name_the_tie_with_the_glossary_words(self):
        """The tie is the note by the name, with the words of the roles, the same in the account."""
        with override('it'):
            owner, manager = pgettext('location role', 'Owner'), pgettext('location role', 'Manager')
        self.assertContains(self.get('player'), italian('Membership pending'))
        self.assertContains(self.get('player'), italian('Followed'))
        home = self.get('manager')
        self.assertContains(home, owner)
        self.assertContains(home, manager)
        self.assertNotContains(home, 'Creata da te')
        account = self.client.get(reverse('account-locations'))
        self.assertContains(account, owner)
        self.assertContains(account, manager)
        self.assertContains(account, reverse('location-manage', args=[self.data.negozio.slug]))

    def test_getting_started_follows_the_data_and_goes_away(self):
        response = self.get('newcomer')
        steps = {key: done for key, done, _url in response.context['getting_started']}
        self.assertEqual(steps, {'city': True, 'follow': False, 'join': False})
        # Any activity counts, so the step names them all and leads to the whole search
        self.assertContains(response, italian('Join your first activity'))
        urls = {key: url for key, _done, url in response.context['getting_started']}
        self.assertEqual(urls['join'], reverse('appointment-search'))

        newcomer = self.data.newcomer
        newcomer.followed_locations.create(location=self.data.negozio)
        self.data.tables['upcoming'].players.add(newcomer)
        self.assertIsNone(self.get('newcomer').context['getting_started'])


class NextActivitiesTest(TestCase):
    """"Your next activities" on the home are the first rows of My activities."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def home(self, persona):
        self.client.force_login(self.data.profile(persona).user)
        return self.client.get(reverse('home')).context

    def test_the_first_three_of_my_activities_per_persona(self):
        for persona in ('newcomer', 'player', 'member', 'manager', 'organizer'):
            with self.subTest(persona):
                home = self.home(persona)
                mine = self.client.get(reverse('account-activities')).context['items']
                self.assertEqual(home['next_activities'], mine[:3])
                self.assertEqual(home['more_activities'], len(mine) > 3)

    def test_an_event_shows_the_first_day_the_user_chose(self):
        night = self.data.night
        first, second = night.sorted_dates[:2]
        EventParticipantDate.objects.filter(participant__user_profile=self.data.member, event_date=first).delete()
        row = next(item for _kind, item in self.home('member')['next_activities'] if item == night)
        self.assertEqual(row.matching_date, second.date)

    def next_section(self, persona):
        self.client.force_login(self.data.profile(persona).user)
        html = self.client.get(reverse('home')).content.decode()
        start = html.index('aria-labelledby="home-next"')
        return html[start:html.index('</section>', start)]

    def test_compact_rows_say_only_what_is_worth_knowing(self):
        section = self.next_section('member')
        self.assertIn('Tavolo per soci', section)
        self.assertNotIn('<img', section)  # no covers
        # Being in the list goes without saying, and so does the usual state
        self.assertNotIn(italian("You're in"), section)
        self.assertNotIn(italian("You're attending"), section)
        with override('it'):
            open_label, ongoing_label = pgettext('status', 'Open'), pgettext('status', 'Ongoing')
        self.assertNotIn(f'>{open_label}<', section)
        self.assertNotIn(italian('You organize'), section)
        # Another state is shown
        Table.objects.filter(pk=self.data.tables['members'].pk).update(status=Table.ONGOING)
        self.assertIn(ongoing_label, self.next_section('member'))

    def test_who_runs_and_does_not_attend_organizes(self):
        section = self.next_section('organizer')  # the festival they run
        self.assertIn(italian('You organize'), section)

    def test_a_table_named_after_its_game_says_it_once(self):
        table = self.data.tables['members']
        table.game = self.data.tables['fair'].game
        table.title = str(table.game)
        table.save()
        self.assertEqual(self.next_section('member').count(table.title), 1)

    def test_a_table_created_and_left_stays_with_its_author(self):
        table = self.data.tables['members']
        table.player_set.filter(user_profile=self.data.member).delete()
        self.assertIn(('table', table), self.home('member')['next_activities'])


class ManagerTodoTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_events_without_tables_count_only_when_they_have_tables_the_managers_create(self):
        location = self.data.associazione
        night = self.data.night

        def without_tables():
            return next((item.count for item in manager_todo({location.pk}) if item.key == EVENTS_WITHOUT_TABLES), 0)

        before = without_tables()  # the evenings have no tables
        night.table_booking_enabled = True
        night.save(update_fields=['table_booking_enabled'])
        # As the location: at the Associazione only the managers create tables
        for permission, reminded in ((Location.PERM_ANYONE, 0), (Location.PERM_MEMBERS_ONLY, 0),
                                     (Event.TABLES_AS_LOCATION, 1), (Location.PERM_MANAGERS_ONLY, 1)):
            Event.objects.filter(pk=night.pk).update(table_creation_permission=permission)
            with self.subTest(permission=permission):
                self.assertEqual(without_tables(), before + reminded)

        Table.objects.create(title='Tavolo', event=night, date=night.dates.first().date, time=datetime.time(21))
        self.assertEqual(without_tables(), before)

    def test_layout_requests_and_links(self):
        venue = self.data.negozio
        event = Event.objects.create(
            name='Richiesta', creator=self.data.manager, status=Event.DRAFT,
            organizer_location=self.data.associazione, venue_location=venue,
            venue_layout_requested_from=venue)
        EventDate.objects.create(event=event, date=timezone.localdate() + datetime.timedelta(days=5))
        items = {item.key: item for item in manager_todo({venue.pk})}
        self.assertEqual(items[LAYOUT_REQUESTS].count, 1)
        self.assertEqual(items[LAYOUT_REQUESTS].url, reverse('location-venue-layout-requests', args=[venue.slug]))

    def test_nothing_to_do_without_locations(self):
        self.assertEqual(manager_todo(set()), [])


class HomeDiscoverCardsTest(TestCase):
    """The home lists its tables and events together in "Activities", by day; every card
    (tables, events, festivals) has the table card's layout."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def section(self, html, heading):
        start = html.index(f'>{heading}</h2>')
        return html[start:html.index('</section>', start)]

    def get(self, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(reverse('home'))

    def test_tables_and_events_together_by_day(self):
        for persona in (None, 'newcomer', 'player', 'member', 'manager', 'organizer', 'admin'):
            with self.subTest(persona):
                context = self.get(persona).context
                items = context['upcoming_appointments']
                today = timezone.localdate()
                # The first ACTIVITY_CARDS of the tables and the events, together
                every = by_day(list(context['future_tables']), context['upcoming_events'], today)
                self.assertEqual([(kind, item.pk) for kind, item in items],
                                 [(kind, item.pk) for kind, item in every[:ACTIVITY_CARDS]])
                days = [item.date if kind == 'table' else min(d.date for d in item.dates.all() if d.date >= today)
                        for kind, item in items]
                self.assertEqual(days, sorted(days))

    def test_past_tables_and_events_together_most_recent_first(self):
        for persona in (None, 'newcomer', 'player', 'member', 'manager'):
            with self.subTest(persona):
                context = self.get(persona).context
                items = context['past_appointments']
                self.assertEqual({item.pk for kind, item in items if kind == 'table'},
                                 {table.pk for table in context['past_tables']})
                events = [item.name for kind, item in items if kind == 'event']
                # The demo's only past event, at the Associazione: the member's own, everyone's fallback
                self.assertEqual(events, ['Serata Demo passata'])
                days = [item.date if kind == 'table' else max(d.date for d in item.dates.all())
                        for kind, item in items]
                self.assertEqual(days, sorted(days, reverse=True))

    def test_past_events_of_the_users_locations_come_first(self):
        Event.objects.filter(name='Serata Demo passata').update(status=Event.DRAFT)
        old = Event.objects.create(name='Vecchio evento', status=Event.PUBLISHED, organizer_location=self.data.negozio)
        EventDate.objects.create(event=old, date=timezone.localdate() - datetime.timedelta(days=40))
        names = lambda persona: [item.name for kind, item in self.get(persona).context['past_appointments']
                                 if kind == 'event']
        self.assertEqual(names('player'), ['Vecchio evento'])  # follows the Negozio
        self.assertEqual(names('member'), ['Vecchio evento'])  # nothing past at Circolo and Associazione: all
        self.assertNotIn('Serata Demo passata', names('member'))  # not published any more

    def test_one_section_instead_of_tables_and_events(self):
        html = self.get('player').content.decode()
        with override('it'):
            joint, tables, events = pgettext('navigation', 'Activities'), italian('Tables'), italian('Events')
        section = self.section(html, joint)
        self.assertIn(self.data.tables['upcoming'].title, section)
        self.assertIn('Evento Demo', section)
        self.assertNotIn(f'>{tables}</h2>', html)
        self.assertNotIn(f'>{events}</h2>', html)

    def test_festivals_as_their_pages_band(self):
        """Festivals stand out: under «Attività», as the band their pages open with, twice as wide."""
        festival = self.data.festival
        initiatives = festival.events.filter(status=Event.PUBLISHED).count()
        with override('it'):
            joint, festivals = pgettext('navigation', 'Activities'), italian('Festivals')
            days, attending = festival.schedule_label, italian("You're attending")
            expected = [ngettext('person expected', 'people expected', n) for n in (1, 2)]
        html = self.get('player').content.decode()
        self.assertGreater(html.index(f'>{festivals}</h2>'), html.index(f'>{joint}</h2>'))
        section = self.section(html, festivals)
        self.assertIn('md:grid-cols-2 md:overflow-visible', section)  # two per row, not three
        self.assertIn(f'href="{festival.get_absolute_url()}" class="group block h-full rounded-2xl', section)
        self.assertIn('hero-band-cover', section)
        self.assertIn(f'src="{festival.cover_url}"', section)
        self.assertIn(days, section)
        self.assertIn(f'{initiatives} iniziative', section)
        self.assertIn(attending, section)  # the player chose a day of it
        self.assertNotIn('min-w-[48px]', section)  # its days, not a date block
        for words in expected:
            self.assertNotIn(words, section)
        self.assertNotIn(attending, self.section(self.get().content.decode(), festivals))

    def test_tables_and_events_have_the_activity_card(self):
        html = self.get().content.decode()
        with override('it'):
            joint = self.section(html, pgettext('navigation', 'Activities'))
        card = 'class="group relative flex h-full w-full flex-col overflow-hidden rounded-xl border border-divider'
        date_badge = 'class="flex min-w-[48px] flex-shrink-0 flex-col items-center justify-center rounded-md bg-surface-input'
        count = len(self.get().context['upcoming_appointments'])
        # «In programma» and «Passati» are both in the section
        self.assertGreaterEqual(joint.count(card), count)
        self.assertEqual(joint.count(date_badge), joint.count(card))  # the same date block on both kinds
        self.assertIn('md:grid-cols-[repeat(auto-fill,minmax(15rem,1fr))]', joint)  # columns by its own width

    def test_cards_count_the_people_expected_that_day(self):
        from webapp.services.event_attendance import attendance_by_day, day_attendance

        events = list(Event.objects.filter(status=Event.PUBLISHED).prefetch_related('dates'))
        counts = day_attendance(events)
        for event in events:
            days = attendance_by_day([event], public=True)
            for day in event.dates.all():
                with self.subTest(event=event.name, day=day.date):
                    self.assertEqual(counts.get((event.pk, day.date), 0), len(days[day.date]))
        self.assertTrue(any(counts.values()))

    def test_the_card_shows_the_count_of_its_day(self):
        from django.template import Context, Template
        from webapp.services.event_attendance import day_attendance

        event = self.data.event
        day = min(d for d in event.dates.all() if d.date >= timezone.localdate())
        count = day_attendance([event])[(event.pk, day.date)]
        self.assertGreater(count, 0)
        html = Template('{% load custom_tags %}{% event_card event %}').render(Context({'event': event}))
        self.assertRegex(html, rf'</svg>\s*{count}\s*<span class="sr-only">')
        # Given by the page for all its cards, the count is not asked again
        with self.assertNumQueries(0):
            Template('{% load custom_tags %}{% event_card event %}').render(
                Context({'event': event, 'day_attendance': {(event.pk, day.date): 7}}))


class HomeEventsTest(TestCase):
    """Events follow the tables' rule: those of the user's locations (organizing, hosting or
    sponsoring), else all the upcoming ones."""

    ALL = ['Associazione Demo in fiera', 'Evento Demo', 'Giornata Demo con ludoteca', 'Negozio Demo in fiera',
           'Pomeriggio Demo', 'Serata Demo']

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def events(self, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return sorted(event.name for event in self.client.get(reverse('home')).context['upcoming_events'])

    def test_events_per_persona(self):
        expected = {
            None: self.ALL,
            'newcomer': self.ALL,
            'organizer': self.ALL,
            'player': ['Evento Demo', 'Giornata Demo con ludoteca', 'Negozio Demo in fiera', 'Pomeriggio Demo'],
            'member': ['Associazione Demo in fiera', 'Circolo Demo in fiera', 'Serata Demo'],
            'manager': self.ALL,
        }
        for persona, names in expected.items():
            with self.subTest(persona):
                self.assertEqual(self.events(persona), names)

    def test_locations_without_events_fall_back_to_all(self):
        # The Circolo has its day at the festival: a new location has nothing yet
        quiet = Location.objects.create(name='Ludoteca Tranquilla', creator=self.data.manager)
        LocationFollower.objects.create(user_profile=self.data.newcomer, location=quiet)
        self.assertEqual(self.events('newcomer'), self.ALL)

    def test_a_sponsored_event_counts(self):
        self.data.night.sponsor_locations.add(self.data.negozio)
        self.assertEqual(self.events('player'), ['Evento Demo', 'Giornata Demo con ludoteca', 'Negozio Demo in fiera',
                                                 'Pomeriggio Demo', 'Serata Demo'])


class MyLocationsEverywhereTest(TestCase):
    """"Your locations" is one list, with the role, on the home and on the locations index."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_the_same_locations_and_roles_on_both_pages(self):
        expected = {
            'manager': [('Associazione Demo', 'creator'), ('Circolo Demo', 'creator'), ('Negozio Demo', 'manager')],
            'member': [('Associazione Demo', 'member'), ('Circolo Demo', 'member')],
            'player': [('Circolo Demo', 'pending'), ('Negozio Demo', 'follower')],
            'newcomer': [],
        }
        for persona, locations in expected.items():
            with self.subTest(persona):
                self.client.force_login(self.data.profile(persona).user)
                home = self.client.get(reverse('home')).context['quick_locations']
                index = self.client.get(reverse('locations-index'))
                mine = [(location.name, role) for location, role in index.context['my_locations']]
                self.assertEqual(mine, locations)
                self.assertEqual([(location.name, role) for location, role in home], locations)
                for name, _role in locations:  # the shortcut, and still in the directory below
                    self.assertIn(name, [location.name for location in index.context['nearby_locations']])
                if locations:
                    self.assertContains(index, 'id="home-my-locations"')


class HomeTitleTest(TestCase):
    def test_the_home_is_called_as_its_menu_entry(self):
        self.assertContains(self.client.get(reverse('home')), f'<title>{italian("Home")} – Board-Gamers.com</title>')

    def test_the_description_says_where_to_play(self):
        description = italian('Find a place to play board games near you: tables, events and festivals at '
                              'associations, game libraries and shops.')
        self.assertTrue(description.startswith('Trova dove giocare'))
        self.assertContains(self.client.get(reverse('home')), f'content="{description}"')
