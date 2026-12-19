from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import translation
from django.utils.translation import pgettext

from webapp.models import Event, Game, LocationGame
from webapp.services.game_filters import complexity_level
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


def names(response):
    return {entry.game.name for entry in response.context['entries']}


def chips(response):
    return {spec['param']: [value for value, _label in spec['options']] for spec in response.context['game_filters']}


class LibraryFiltersTest(TestCase):
    """The library pages (a location's, an event's, a festival's) filter by the games' own data,
    as filter_menu_chip: players, playtime, mode and complexity. Each offers only the values some
    game of the library has, none with a single value; the search and the game's page keep them."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.circolo = cls.data.circolo  # GAME_DETAILS for all but Wingspan
        cls.url = reverse('location-games', args=[cls.circolo.slug])

    def setUp(self):
        self.client.force_login(self.data.member.user)  # an active member: the library is theirs

    def test_by_players(self):
        response = self.client.get(self.url, {'players': '1'})
        self.assertEqual(names(response), {'Agricola', 'Terraforming Mars'})
        self.assertEqual(names(self.client.get(self.url, {'players': '8+'})), {'Codenames'})
        # Every count from 1 to 8+ has a game here
        self.assertEqual(chips(response)['players'], ['1', '2', '3', '4', '5', '6', '7', '8+'])

    def test_by_playtime(self):
        self.assertEqual(names(self.client.get(self.url, {'duration': '30'})), {'Codenames', 'Splendor'})
        self.assertEqual(names(self.client.get(self.url, {'duration': '120'})),
                         {'Brass', 'Codenames', 'Concordia', 'Splendor', 'Terraforming Mars'})
        self.assertEqual(names(self.client.get(self.url, {'duration': 'long'})), {'Agricola'})

    def test_by_mode_and_complexity(self):
        self.assertEqual(names(self.client.get(self.url, {'mode': 'teams'})), {'Codenames'})
        response = self.client.get(self.url, {'complexity': 'heavy'})
        self.assertEqual(names(response), {'Agricola', 'Brass'})
        self.assertEqual(chips(response)['complexity'], ['light', 'medium', 'heavy'])
        # No cooperative game in this library: not among the values
        self.assertEqual(chips(response)['mode'], ['ffa', 'teams'])

    def test_together_and_with_a_game_without_data(self):
        response = self.client.get(self.url, {'players': '2', 'complexity': 'light', 'q': 's'})
        self.assertEqual(names(response), {'Codenames', 'Splendor'})
        # Wingspan has no data: in the library, never in a filtered list
        self.assertIn('Wingspan', names(self.client.get(self.url)))
        self.assertNotIn('Wingspan', names(self.client.get(self.url, {'players': '2'})))

    def test_zero_from_boardgamegeek_is_no_value(self):
        """BoardGameGeek gives 0 for what it does not know: not a game of up to 30 minutes."""
        game = Game.objects.create(name='Unknown', description='', min_players=0, max_players=0,
                                   min_playtime=0, max_playtime=0)
        LocationGame.objects.create(location=self.circolo, game=game)
        self.assertNotIn('Unknown', names(self.client.get(self.url, {'duration': '30'})))
        self.assertNotIn('Unknown', names(self.client.get(self.url, {'players': '1'})))
        # A minimum it knows still counts when the maximum is 0
        game.min_playtime, game.max_playtime = 150, 0
        game.save()
        self.assertIn('Unknown', names(self.client.get(self.url, {'duration': 'long'})))

    def test_the_chips_and_the_way_back(self):
        response = self.client.get(self.url, {'players': '4', 'duration': '60'})
        html = response.content.decode()
        self.assertIn('popovertarget="filter-players-menu"', html)
        self.assertIn(f'<span class="sr-only">{italian("Players")}: </span>4 giocatori', html)
        self.assertIn(italian('Clear all'), html)
        # The search keeps them
        self.assertIn('<input type="hidden" name="players" value="4">', html)
        self.assertIn('<input type="hidden" name="duration" value="60">', html)
        # A game's page leads back to the same list
        splendor = Game.objects.get(name='Splendor')
        game_url = reverse('game-detail', args=[splendor.slug])
        self.assertIn(f'{game_url}?from_location={self.circolo.slug}&amp;players=4&amp;duration=60', html)
        back = self.client.get(game_url, {'from_location': self.circolo.slug, 'players': '4', 'duration': '60'})
        self.assertContains(back, f'{self.url}?players=4&amp;duration=60')

    def test_a_value_it_does_not_know_is_ignored(self):
        response = self.client.get(self.url, {'players': '99', 'mode': 'solo'})
        self.assertEqual(len(response.context['entries']), 7)
        self.assertFalse(response.context['has_filters'])

    def test_a_filter_with_one_value_is_not_shown(self):
        """The shop's library: Carcassonne, Azul, Ticket to Ride, all competitive."""
        response = self.client.get(reverse('location-games', args=[self.data.negozio.slug]))
        self.assertNotIn('mode', chips(response))
        self.assertNotContains(response, 'popovertarget="filter-mode-menu"')
        self.assertIn('players', chips(response))

    def test_the_event_and_festival_libraries(self):
        event = Event.objects.get(name='Negozio Demo in fiera')  # Catan and Dixit
        response = self.client.get(reverse('event-games', args=[event.slug]), {'players': '6'})
        self.assertEqual(names(response), {'Dixit'})
        festival = self.client.get(reverse('festival-games', args=[self.data.festival.slug]), {'duration': '30'})
        self.assertEqual(names(festival), {'Dixit'})

    def test_a_table_and_a_game_name_the_complexity_as_the_filter(self):
        """A table's «Sul gioco» and a game's page say its complexity with the library filter's levels."""
        self.assertEqual([complexity_level(Decimal(weight)).value for weight in ('1.20', '2.49', '2.50', '3.49', '3.50')],
                         ['light', 'light', 'medium', 'medium', 'heavy'])
        table = self.data.tables['upcoming']
        table.game = Game.objects.get(name='Brass')  # 3.87
        table.game.description = 'Industria nel Lancashire.'
        table.game.save()
        table.save()
        self.client.logout()
        response = self.client.get(reverse('table-detail', args=[table.slug]))
        self.assertContains(response, italian('High complexity'))
        self.assertNotContains(response, '3.87')
        game_page = self.client.get(reverse('game-detail', args=[table.game.slug]))
        with translation.override('it'):
            self.assertContains(game_page, f'text-danger">{pgettext("complexity", "High")}</p>', html=False)
