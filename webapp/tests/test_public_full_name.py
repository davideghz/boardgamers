from django.test import TestCase
from django.urls import reverse

from webapp.forms import AddTablePlayerForm
from webapp.models import Player, UserProfile
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class PublicFullNameTest(TestCase):
    """Who chose to show first and last name (`show_full_name`) has them next to the nickname on
    every table, and in the user search; the others keep the nickname alone."""

    @classmethod
    def setUpTestData(cls):
        cls.personas = seed_ui_personas()
        cls.player = cls.personas.profile('player')
        cls.member = cls.personas.profile('member')
        UserProfile.objects.filter(pk=cls.player.pk).update(show_full_name=True)
        cls.table = cls.personas.tables['upcoming']  # the player plays it, with the manager

    def test_profile_helpers(self):
        player = UserProfile.objects.get(pk=self.player.pk)
        self.assertEqual(player.public_full_name, 'demo_giocatore Demo')
        self.assertEqual(player.name_with_full_name, 'demo_giocatore (demo_giocatore Demo)')
        self.assertEqual(self.member.public_full_name, '')
        self.assertEqual(self.member.name_with_full_name, 'demo_socio')
        player_at_table = Player.objects.get(table=self.table, user_profile=self.player)
        self.assertEqual(player_at_table.display_name, 'demo_giocatore (demo_giocatore Demo)')

    def test_table_participants_show_the_public_full_name(self):
        for persona in (None, 'newcomer', 'manager'):
            if persona:
                self.client.force_login(self.personas.profile(persona).user)
            html = self.client.get(reverse('table-detail', args=[self.table.slug])).content.decode()
            self.assertIn('demo_giocatore Demo', html, persona)
            self.assertNotIn('demo_gestore Demo', html, persona)

    def test_players_page_shows_the_public_full_name(self):
        self.client.force_login(self.personas.profile('manager').user)
        html = self.client.get(reverse('table-players', args=[self.table.slug])).content.decode()
        self.assertIn('demo_giocatore Demo', html)
        self.assertNotIn('demo_gestore Demo', html)

    def test_user_search_subtitle(self):
        self.client.force_login(self.personas.profile('manager').user)
        results = self.client.get(reverse('user-search'), {'q': 'demo_'}).json()['results']
        subtitles = {r['title']: r['subtitle'] for r in results}
        self.assertEqual(subtitles['demo_giocatore'], 'demo_giocatore Demo')
        self.assertEqual(subtitles['demo_socio'], '')

    def test_profile_form_label(self):
        self.client.force_login(self.player.user)
        html = self.client.get(reverse('user-profile-edit')).content.decode()
        self.assertIn(italian('Show first and last name'), html)


class MembersOnlyUserSearchTest(TestCase):
    """At a location with active members, the add-player picker offers «search only among the
    members», on by default; the search then keeps only the location's active members."""

    @classmethod
    def setUpTestData(cls):
        cls.personas = seed_ui_personas()
        cls.members_table = cls.personas.tables['members']  # at the Circolo, run by the member
        cls.shop_table = cls.personas.tables['upcoming']  # at the Negozio, without members

    def search(self, persona, table, **params):
        self.client.force_login(self.personas.profile(persona).user)
        return self.client.get(reverse('user-search'), {'members_of_table': table.slug, **params})

    def test_filter_offered_only_where_the_location_has_members(self):
        widget = AddTablePlayerForm(table=self.members_table).fields['player'].widget
        self.assertEqual(widget.filter_param, f'members_of_table={self.members_table.slug}')
        html = widget.render('player', None)
        self.assertIn('data-filter-param', html)
        self.assertIn('data-filter-label', html)
        self.assertFalse(AddTablePlayerForm(table=self.shop_table).fields['player'].widget.filter_param)

    def test_players_page_carries_the_filter(self):
        self.client.force_login(self.personas.profile('member').user)
        html = self.client.get(reverse('table-players', args=[self.members_table.slug])).content.decode()
        self.assertIn(f'data-filter-param="members_of_table={self.members_table.slug}"', html)

    def test_search_keeps_only_active_members(self):
        # The player's membership at the Circolo is pending: left out
        titles = [r['title'] for r in self.search('member', self.members_table, q='demo_').json()['results']]
        self.assertEqual(titles, ['demo_socio'])
        everyone = [r['title'] for r in self.client.get(reverse('user-search'), {'q': 'demo_'}).json()['results']]
        self.assertIn('demo_giocatore', everyone)

    def test_who_cannot_manage_the_players_is_refused(self):
        self.assertEqual(self.search('player', self.members_table, q='demo_').status_code, 403)
        self.assertEqual(self.search('member', self.shop_table, q='demo_').status_code, 403)
