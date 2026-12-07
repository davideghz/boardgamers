from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.models import LocationGame, LocationGameLoan, LocationGameTag
from webapp.services.ui_personas import CLUB_GAMES, seed_ui_personas
from webapp.tests.test_location_table_access import italian

AT_HOME, ON_LOAN = CLUB_GAMES[:2]  # seed_ui_personas: Agricola at the member's home, Brass on loan


class LibraryManageTest(TestCase):
    """A library's management pages, a location's and an event's, built from the components: the
    page header with the count and «Aggiungi gioco», «Ludoteca pubblica» as switch_field, the games
    as one row (partials/_library_manage_row.html) searched on the server and paged, empty_state;
    a game's page with page_header, the shared picker and actions, its removal in the danger zone
    with confirm_dialog; the loans with «In ritardo» as status_badge. Only the managers get in."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.circolo = cls.data.circolo
        cls.manage_url = reverse('location-manage-games', args=[cls.circolo.slug])
        cls.event_url = reverse('event-manage-games', args=[cls.data.library_event.slug])

    def setUp(self):
        self.client.force_login(self.data.manager.user)

    def names(self, response):
        return [lg.game.name for lg in response.context['location_games']]

    def test_only_the_managers_get_in(self):
        for persona in ('newcomer', 'player', 'member', 'organizer'):
            with self.subTest(persona=persona):
                self.client.force_login(self.data.profile(persona).user)
                self.assertEqual(self.client.get(self.manage_url).status_code, 403)

    def test_the_list_is_made_of_components(self):
        for url in (self.manage_url, self.event_url):
            with self.subTest(url=url):
                response = self.client.get(url)
                html = response.content.decode()
                self.assertIn('rounded-full bg-surface-input px-2.5', html)  # page_header's count
                self.assertTemplateUsed(response, 'components/switch_field.html')
                self.assertTemplateUsed(response, 'partials/_library_manage_row.html')
                self.assertNotIn('id="game-search"', html)  # no more filtering in the browser

    def test_each_game_says_whose_and_where_it_is(self):
        html = self.client.get(self.manage_url).content.decode()
        self.assertIn(italian("At member's home"), html)
        self.assertIn(italian('On loan'), html)
        self.assertIn('Demo Socio', html)  # the owner of the game at home

    def test_search_by_game_owner_or_tag_on_the_server(self):
        tag = LocationGameTag.objects.create(location=self.circolo, name='Pesante')
        LocationGame.objects.get(location=self.circolo, game__name='Concordia').tags.add(tag)
        self.assertEqual(self.names(self.client.get(self.manage_url, {'q': 'wing'})), ['Wingspan'])
        self.assertEqual(self.names(self.client.get(self.manage_url, {'q': 'socio'})), [AT_HOME])
        self.assertEqual(self.names(self.client.get(self.manage_url, {'q': 'pesante'})), ['Concordia'])
        response = self.client.get(self.manage_url, {'q': 'nothing like this'})
        self.assertContains(response, italian('No games found.'))
        self.assertContains(response, f'href="{self.manage_url}"')  # «Azzera»

    def test_the_public_switch_still_sends_enabled(self):
        html = self.client.get(self.manage_url).content.decode()
        self.assertIn('name="enabled"', html)
        self.assertIn('onchange="this.submit()"', html)
        self.client.post(reverse('location-toggle-public-games', args=[self.circolo.slug]), {})
        self.circolo.refresh_from_db()
        self.assertFalse(self.circolo.enable_public_games)

    def test_a_games_page_removes_it_through_a_confirm_dialog(self):
        title = LocationGame.objects.get(location=self.circolo, game__name='Wingspan')
        response = self.client.get(reverse('location-game-detail', args=[self.circolo.slug, title.uuid]))
        delete_url = reverse('location-delete-game', args=[self.circolo.slug, title.uuid])
        self.assertContains(response, '<dialog id="delete-dialog"')
        self.assertContains(response, f'action="{delete_url}"')
        self.assertContains(response, "document.getElementById('delete-dialog').showModal()")
        self.assertTemplateUsed(response, 'partials/_danger_zone.html')
        self.assertTemplateUsed(response, 'partials/_library_game_picker.html')
        entry = self.data.library_event.games.order_by('pk').first()
        response = self.client.get(reverse('event-manage-game-detail', args=[self.data.library_event.slug, entry.uuid]))
        self.assertContains(response, '<dialog id="delete-dialog"')
        self.assertContains(response, 'name="add_another"', count=0)  # only when adding one

    def test_the_overdue_loans_say_so(self):
        LocationGameLoan.objects.filter(location=self.circolo).update(due_date=timezone.localdate() - timedelta(days=1))
        response = self.client.get(reverse('location-manage-game-loans', args=[self.circolo.slug]))
        self.assertContains(response, 'bg-danger-soft text-danger')  # status_badge "overdue"
        self.assertTemplateUsed(response, 'components/switch_field.html')  # the settings' switches


#: The library's templates, which take the site's buttons, tokens and icons
LIBRARY_TEMPLATES = (
    'components/game_card.html', 'locations/location_manage_games.html', 'locations/location_manage_game_detail.html',
    'locations/location_manage_game_loans.html', 'locations/location_game_loan_checkout.html',
    'locations/location_game_withdrawal.html', 'locations/location_game_restore.html',
    'events/event_manage_games.html', 'events/event_manage_game_detail.html',
)


class LibraryTemplatesTest(TestCase):
    """No button written by hand (bg-elevated), no raw colour, no inline SVG of their own."""

    def test_tokens_and_icons(self):
        for name in LIBRARY_TEMPLATES:
            with self.subTest(template=name):
                source = open(f'webapp/templates/{name}').read()
                for raw in ('bg-elevated', 'slate-', 'gray-', '<svg'):
                    self.assertNotIn(raw, source)
