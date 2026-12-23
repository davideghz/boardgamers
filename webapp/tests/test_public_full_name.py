from datetime import date, timedelta

from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from webapp.factories import UserProfileFactory
from webapp.forms import AddTablePlayerForm
from webapp.models import Member, Membership, Player, UserProfile
from webapp.services.tables import set_member_names, viewer_member_location_ids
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
        # Shown by default: here only the player shows it
        UserProfile.objects.exclude(pk=cls.player.pk).update(show_full_name=False)
        cls.table = cls.personas.tables['upcoming']  # the player plays it, with the manager

    def test_profile_helpers(self):
        player = UserProfile.objects.get(pk=self.player.pk)
        self.assertEqual(player.public_full_name, 'demo_giocatore Demo')
        self.assertEqual(UserProfile.objects.get(pk=self.member.pk).public_full_name, '')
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
    """At a location with members in its registry (any membership, or none), the add-player picker
    offers «search only among the members», on by default; the search then keeps only them."""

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

    def test_search_keeps_the_members_whatever_their_membership(self):
        # The player's membership at the Circolo is pending: a member all the same
        titles = [r['title'] for r in self.search('member', self.members_table, q='demo_').json()['results']]
        self.assertEqual(titles, ['demo_giocatore', 'demo_socio', 'demo_staff'])
        everyone = [r['title'] for r in self.client.get(reverse('user-search'), {'q': 'demo_'}).json()['results']]
        self.assertIn('demo_gestore', everyone)

    def test_a_member_without_membership_is_enough(self):
        self.assertFalse(AddTablePlayerForm(table=self.shop_table).fields['player'].widget.filter_param)
        Member.objects.create(location=self.shop_table.location, user_profile=self.personas.profile('newcomer'),
                              first_name='Demo', last_name='Nuovo')
        self.assertTrue(AddTablePlayerForm(table=self.shop_table).fields['player'].widget.filter_param)
        titles = [r['title'] for r in self.search('manager', self.shop_table, q='demo_').json()['results']]
        self.assertEqual(titles, ['demo_nuovo'])

    def test_who_cannot_manage_the_players_is_refused(self):
        self.assertEqual(self.search('player', self.members_table, q='demo_').status_code, 403)
        self.assertEqual(self.search('member', self.shop_table, q='demo_').status_code, 403)


class MemberNamesOnTablesTest(TestCase):
    """On a table of a location, its active members see the profile's name of the other active
    members, also when it isn't shown to everyone; the member registry's only for an account
    without first and last name. Nobody else ever sees the registry's."""

    @classmethod
    def setUpTestData(cls):
        cls.personas = seed_ui_personas()
        cls.player = cls.personas.profile('player')
        cls.table = cls.personas.tables['members']  # at the Circolo, run and played by the member
        circolo = cls.table.location
        # The player's request at the Circolo approved, and the player at the table
        Membership.objects.filter(member__location=circolo, member__user_profile=cls.player).update(
            status=Membership.ACTIVE, start_date=date.today() - timedelta(days=1),
            end_date=date.today() + timedelta(days=30))
        Player.objects.create(table=cls.table, user_profile=cls.player)
        # Signed up by email, without a name: a member of the Circolo in the registry as «Demo Staff»
        Player.objects.create(table=cls.table, user_profile=cls.personas.profile('staff'))
        # Shown by default: here only the player shows it, and the staff who has none
        UserProfile.objects.exclude(
            pk__in=[cls.player.pk, cls.personas.profile('staff').pk]).update(show_full_name=False)
        # The newcomer, a member of the Associazione only
        newcomer = cls.personas.profile('newcomer')
        member = Member.objects.create(location=cls.personas.associazione, user_profile=newcomer,
                                       first_name='Demo', last_name='Nuovo')
        Membership.objects.create(member=member, status=Membership.ACTIVE,
                                  start_date=date.today() - timedelta(days=1),
                                  end_date=date.today() + timedelta(days=30))

    def page(self, persona, name='table-detail'):
        self.client.force_login(self.personas.profile(persona).user)
        response = self.client.get(reverse(name, args=[self.table.slug]))
        self.assertEqual(response.status_code, 200, persona)
        return response.content.decode()

    def players(self):
        return list(Player.objects.filter(table=self.table).select_related('user_profile__user'))

    def test_members_see_the_profile_name_and_the_registry_one_as_a_fallback(self):
        for persona in ('member', 'player', 'staff'):
            html = self.page(persona)
            self.assertIn('demo_giocatore Demo', html, persona)
            self.assertIn('demo_socio Demo', html, persona)  # not shown to everyone
            self.assertIn('Demo Staff', html, persona)  # no name on the account
            self.assertNotIn('Demo Giocatore', html, persona)
            self.assertNotIn('Demo Socio', html, persona)

    def test_others_see_only_the_public_name(self):
        # The manager runs the Circolo without being a member; the newcomer is a member elsewhere
        for persona in ('manager', 'newcomer'):
            html = self.page(persona)
            self.assertIn('demo_giocatore Demo', html, persona)
            for hidden in ('demo_socio Demo', 'Demo Giocatore', 'Demo Socio', 'Demo Staff'):
                self.assertNotIn(hidden, html, persona)

    def test_a_first_name_alone_is_no_name(self):
        User.objects.filter(pk=self.personas.profile('staff').user_id).update(first_name='Beppe')
        self.assertIn('Demo Staff', self.page('member'))

    def test_a_player_no_longer_a_member_shows_only_the_public_name(self):
        Membership.objects.filter(member__user_profile__in=[
            self.personas.profile('staff'), self.personas.profile('member')]).update(
            end_date=date.today() - timedelta(days=1))
        html = self.page('player')
        self.assertNotIn('Demo Staff', html)
        self.assertNotIn('demo_socio Demo', html)

    def test_players_page(self):
        html = self.page('member', 'table-players')
        self.assertIn('demo_giocatore Demo', html)
        self.assertIn('Demo Staff', html)
        self.assertNotIn('Demo Giocatore', html)

    def test_one_query_and_only_for_members(self):
        players = self.players()
        with self.assertNumQueries(0):
            set_member_names([(self.table, players)], viewer_member_location_ids(None))
            set_member_names([(self.table, players)], {self.personas.associazione.pk})
        self.assertEqual({p.shown_full_name for p in players}, {'', 'demo_giocatore Demo'})
        member_ids = viewer_member_location_ids(self.personas.profile('member'))
        with self.assertNumQueries(1):
            set_member_names([(self.table, players)], member_ids)
        self.assertEqual({p.user_profile.nickname: p.display_name for p in players}, {
            'demo_socio': 'demo_socio (demo_socio Demo)',
            'demo_giocatore': 'demo_giocatore (demo_giocatore Demo)',
            'demo_staff': 'demo_staff (Demo Staff)'})

    def test_every_table_of_the_same_location(self):
        """The Mini App lists several tables of a location at once."""
        first, second = self.players(), self.players()
        set_member_names([(self.table, first), (self.table, second)], {self.table.location_id})
        for players in (first, second):
            self.assertIn('Demo Staff', {p.shown_full_name for p in players})


class ShowFullNameDefaultTest(TestCase):
    """«Show first and last name» is on for new users; show_full_names turns it on for everyone."""

    def test_on_by_default(self):
        self.assertTrue(UserProfileFactory().show_full_name)

    def test_command(self):
        hidden = UserProfileFactory(show_full_name=False)
        shown = UserProfileFactory()
        out = StringIO()
        call_command('show_full_names', '--dry-run', stdout=out)
        self.assertIn('1 user(s) would', out.getvalue())
        hidden.refresh_from_db()
        self.assertFalse(hidden.show_full_name)

        call_command('show_full_names', stdout=StringIO())
        hidden.refresh_from_db()
        shown.refresh_from_db()
        self.assertTrue(hidden.show_full_name)
        self.assertTrue(shown.show_full_name)
