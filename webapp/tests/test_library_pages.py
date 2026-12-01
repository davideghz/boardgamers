from django.test import TestCase
from django.urls import reverse
from django.utils import translation
from django.utils.translation import pgettext

from webapp.models import Event, EventGame, Game
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


def initiative():
    with translation.override('it'):
        return pgettext('festival', 'Initiative')


def search_form(html):
    start = html.index('role="search"')
    return html[start:html.index('</form>', start)]


class LibraryPagesTest(TestCase):
    """The libraries of an event, a festival and a location on the list pattern: page_header with
    the count, the search field alone, the filters as chips with a menu (filter_menu_chip) and
    «Azzera», empty_state; the games as components/game_card.html, «Giochi» too. A festival's
    library filters by initiative, as its program. «Giochi» has the same header and search."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.festival = cls.data.manifestation
        cls.fair = Event.objects.get(name='Negozio Demo in fiera')  # brings Catan and Dixit
        cls.url = reverse('master-event-games', args=[cls.festival.slug])

    def test_the_list_pattern(self):
        response = self.client.get(self.url)
        html = response.content.decode()
        self.assertIn('rounded-full bg-surface-input px-2.5', html)  # page_header's count
        self.assertNotIn('<select', html)
        self.assertNotIn('type="submit"', search_form(html))  # no «Cerca» button: Enter sends it
        # One initiative with a library: no filter to choose it
        self.assertNotIn('popovertarget="filter-initiative-menu"', html)

    def test_the_festival_library_by_initiative(self):
        other = Event.objects.get(name='Associazione Demo in fiera')
        EventGame.objects.create(event=other, game=Game.objects.create(name='Azul'))
        Event.objects.filter(pk=other.pk).update(enable_public_games=True, catalog_mode=Event.CATALOG_SELECTED)
        everything = self.client.get(self.url)
        self.assertEqual({entry.game.name for entry in everything.context['entries']}, {'Catan', 'Dixit', 'Azul'})
        self.assertContains(everything, 'popovertarget="filter-initiative-menu"')  # two now
        response = self.client.get(self.url, {'initiative': self.fair.pk})
        self.assertEqual({entry.game.name for entry in response.context['entries']}, {'Catan', 'Dixit'})
        menu = response.content.decode()
        self.assertIn(f'<span class="sr-only">{initiative()}: </span>{self.fair.name}', menu)
        self.assertIn(italian('Clear all'), menu)

    def test_nothing_found_says_so(self):
        response = self.client.get(self.url, {'q': 'nothing like this'})
        self.assertContains(response, italian('No games found.'))
        self.assertContains(response, f'href="{self.url}"')  # «Azzera» in the empty state

    def test_one_game_card_everywhere(self):
        games = self.client.get(reverse('game-list'))
        self.assertTemplateUsed(games, 'components/game_card.html')
        self.assertTemplateUsed(self.client.get(self.url), 'components/game_card.html')

    def test_the_location_library(self):
        location = self.data.negozio
        response = self.client.get(reverse('location-games', args=[location.slug]))
        html = response.content.decode()
        self.assertIn('rounded-full bg-surface-input px-2.5', html)
        self.assertNotIn('type="submit"', search_form(html))
        self.assertIn(reverse('location-detail', args=[location.slug]), html)

    def test_the_games_page(self):
        """«Giochi» as the other lists: page_header with the count, the search field alone,
        empty_state with «Azzera» when the search finds nothing."""
        url = reverse('game-list')
        html = self.client.get(url).content.decode()
        self.assertIn('rounded-full bg-surface-input px-2.5', html)
        self.assertNotIn('type="submit"', search_form(html))
        response = self.client.get(url, {'q': 'nothing like this'})
        self.assertContains(response, italian('No games match your search.'))
        self.assertContains(response, f'href="{url}"')

    def test_the_games_page_counts_in_words(self):
        """«1 tavolo», «2 tavoli», «1 giocatore»: real plurals, in Italian."""
        html = self.client.get(reverse('game-list')).content.decode()
        self.assertNotRegex(html, r'\d\s+gamers')
        self.assertRegex(html, r'\b1 tavolo\b|\b0 tavoli\b')
        self.assertNotRegex(html, r'\b1 tavoli\b')
        self.assertNotRegex(html, r'\b1 giocatori\b')
