from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from webapp.models import Event, LocationGame, LocationGameTag
from webapp.services.ui_personas import CLUB_GAMES, CLUB_TAGS, seed_ui_personas
from webapp.tests.test_location_table_access import italian

AT_HOME, ON_LOAN = CLUB_GAMES[:2]  # seed_ui_personas: Agricola at a member's home, Brass on loan


class LocationLibraryTest(TestCase):
    """A location's library as an event's: its page is the library's list (events/_library.html,
    library_context) with the games as game_card, saying where each is with the same word as on its
    events (game_loans.availability); the location's page has «Ludoteca» as an event's
    (events/_event_library.html). The Circolo has CLUB_GAMES, with loans open to its members: the
    member borrows, the others learn why they can't, the manager records the loans elsewhere."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.circolo = cls.data.circolo
        cls.library_url = reverse('location-games', args=[cls.circolo.slug])
        cls.page_url = reverse('location-detail', args=[cls.circolo.slug])

    def get(self, url, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(url)

    def entries(self, response):
        return {entry.game.name: entry for entry in response.context['entries']}

    def test_the_library_page_is_the_events_one(self):
        response = self.get(self.library_url)
        self.assertTemplateUsed(response, 'events/_library.html')
        self.assertTemplateUsed(response, 'components/game_card.html')
        self.assertEqual(set(self.entries(response)), set(CLUB_GAMES))

    def test_where_each_game_is(self):
        entries = self.entries(self.get(self.library_url))
        self.assertEqual(str(entries[AT_HOME].availability), italian("At member's home"))
        self.assertEqual(str(entries[ON_LOAN].availability), italian('On loan'))
        # On site is the usual case: no word
        self.assertEqual({entries[name].availability for name in CLUB_GAMES[2:]}, {None})

    def test_public_tags_filter_and_label_the_games(self):
        public = {name: tagged for name, is_public, tagged in CLUB_TAGS if is_public}
        internal = [name for name, is_public, _tagged in CLUB_TAGS if not is_public]
        tags = {tag.name: tag for tag in LocationGameTag.objects.filter(location=self.circolo)}
        # The visitor, the member and the manager all see the public tags only
        for persona in (None, 'member', 'manager'):
            with self.subTest(persona=persona):
                response = self.get(self.library_url, persona)
                self.assertEqual([name for _pk, name in response.context['tag_options']], list(public))
                entries = self.entries(response)
                for name, tagged in public.items():
                    for game in tagged:
                        self.assertIn(name, [tag.name for tag in entries[game].tags])
                for name in internal:
                    self.assertNotContains(response, name)
        for name, tagged in public.items():
            response = self.get(f'{self.library_url}?tag={tags[name].pk}')
            self.assertEqual(set(self.entries(response)), set(tagged))
        # An internal tag can't be guessed in the URL: no filter, the whole library
        response = self.get(f'{self.library_url}?tag={tags[internal[0]].pk}')
        self.assertEqual(set(self.entries(response)), set(CLUB_GAMES))
        self.assertFalse(response.context['has_filters'])

    def test_the_same_word_on_its_events(self):
        event = Event.objects.create(
            name='Serata al Circolo', status=Event.PUBLISHED, organizer_location=self.circolo,
            venue_location=self.circolo, catalog_mode=Event.CATALOG_LOCATION, enable_public_games=True,
            creator=self.data.manager)
        location_words = {name: entry.availability for name, entry in self.entries(self.get(self.library_url)).items()}
        response = self.get(reverse('event-games', args=[event.slug]))
        self.assertEqual({name: entry.availability for name, entry in self.entries(response).items()},
                         location_words)

    def test_who_may_borrow(self):
        lendable = LocationGame.objects.filter(location=self.circolo, game__name__in=CLUB_GAMES[2:])
        borrow_urls = [reverse('location-game-loan-borrow', args=[self.circolo.slug, title.uuid])
                       for title in lendable]
        members_only = italian('Only members with an active membership can borrow the games.')
        sign_in = italian('Members can borrow the games kept at the association.')
        for persona, hint in ((None, sign_in), ('newcomer', members_only), ('player', members_only),
                              ('member', None), ('manager', None)):
            with self.subTest(persona=persona):
                response = self.get(self.library_url, persona)
                html = response.content.decode()
                for url in borrow_urls:
                    self.assertEqual(f'href="{url}"' in html, persona == 'member')
                for text in (sign_in, members_only):
                    self.assertEqual(escape(text) in html, text == hint)
                # The loan's dates only for the active members
                on_loan = self.entries(response)[ON_LOAN].location_game
                self.assertEqual(hasattr(on_loan, 'loan_due_date'), persona == 'member')

    def test_the_location_page_shows_its_first_games(self):
        for persona in (None, 'member', 'manager'):
            with self.subTest(persona=persona):
                response = self.get(self.page_url, persona)
                self.assertContains(response, 'id="location-library"')
                self.assertEqual(len(response.context['library_games']), 6)
                self.assertEqual(response.context['library_total'], len(CLUB_GAMES))
                self.assertContains(response, f'href="{self.library_url}"')  # «Vedi tutti»

    def test_its_managers_learn_why_there_is_none(self):
        manage_url = reverse('location-manage-games', args=[self.circolo.slug])
        self.circolo.enable_public_games = False
        self.circolo.save(update_fields=['enable_public_games'])
        # Private: the members still see it, with the loans open to them
        self.assertContains(self.get(self.page_url, 'member'), 'id="location-library"')
        visitor = self.get(self.page_url)
        self.assertNotContains(visitor, 'id="location-library"')
        self.assertNotContains(visitor, manage_url)
        manager = self.get(self.page_url, 'manager')
        self.assertEqual(manager.context['library_hint'], 'private')
        self.assertContains(manager, manage_url)
        # The Associazione has no games yet
        associazione = self.data.associazione
        manager = self.get(reverse('location-detail', args=[associazione.slug]), 'manager')
        self.assertEqual(manager.context['library_hint'], 'empty')
        self.assertContains(manager, reverse('location-manage-games', args=[associazione.slug]))
        self.assertIsNone(self.get(reverse('location-detail', args=[associazione.slug])).context['library_hint'])
