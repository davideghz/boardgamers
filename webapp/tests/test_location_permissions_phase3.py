import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import GameFactory, LocationFactory, UserProfileFactory
from webapp.models import (
    Comment, CommentType, Event, Festival, FestivalDate, Location, LocationGame, LocationGameLoan, LocationManager,
    LocationPerm, Member, Membership, Player, Table,
)
from webapp.services import game_loans
from webapp.services.event_games import location_picker_games
from webapp.services.tables import can_manage_roster, can_moderate_comments, comment_badges, is_table_host
from webapp.tests.test_location_table_access import add_membership


class LocationStaffEndpointMatrixTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        today = timezone.localdate()
        cls.owner = UserProfileFactory(nickname='owner')
        cls.full_mgr = UserProfileFactory(nickname='full_mgr')
        cls.members_staff = UserProfileFactory(nickname='members_staff')
        cls.library_staff = UserProfileFactory(nickname='library_staff')
        cls.activities_staff = UserProfileFactory(nickname='activities_staff')
        cls.info_staff = UserProfileFactory(nickname='info_staff')
        cls.active_member = UserProfileFactory(nickname='active_member')
        cls.outsider = UserProfileFactory(nickname='outsider')

        cls.location = LocationFactory(
            creator=cls.owner, enable_membership=True, enable_game_loans=True, enable_public_games=True,
        )
        LocationManager.objects.create(location=cls.location, user_profile=cls.full_mgr, is_full_manager=True)
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.members_staff, is_full_manager=False, can_manage_members=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.library_staff, is_full_manager=False, can_manage_library=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.activities_staff, is_full_manager=False, can_manage_activities=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.info_staff, is_full_manager=False, can_manage_info=True,
        )
        cls.membership = add_membership(
            cls.location, cls.active_member, Membership.ACTIVE,
            start_date=today - datetime.timedelta(days=10), end_date=today + datetime.timedelta(days=100),
        )

        cls.loc_game = LocationGame.objects.create(location=cls.location, game=GameFactory(name='Azul'))
        cls.other_game = LocationGame.objects.create(location=cls.location, game=GameFactory(name='Brass'))
        cls.loan = LocationGameLoan.objects.create(
            location=cls.location, location_game=cls.other_game, member=cls.membership.member,
            loaned_by=cls.owner, loaned_at=timezone.now(), due_date=today + datetime.timedelta(days=7),
        )
        cls.table = Table.objects.create(
            title='Tavolo Test', author=cls.active_member, location=cls.location,
            date=today + datetime.timedelta(days=3), time=datetime.time(21, 0),
        )
        Player.objects.create(table=cls.table, user_profile=cls.active_member)

        cls.festival = Festival.objects.create(
            name='Fiera Matrice', status=Event.PUBLISHED, creator=cls.owner,
            venue_name='Fiera', address='Via Fiera 1', city='Milano',
        )
        cls.festival.managers.add(cls.owner)
        FestivalDate.objects.create(festival=cls.festival, date=today + datetime.timedelta(days=15))

        cls.roles = {
            'owner': cls.owner,
            'full_mgr': cls.full_mgr,
            'members_staff': cls.members_staff,
            'library_staff': cls.library_staff,
            'activities_staff': cls.activities_staff,
            'info_staff': cls.info_staff,
            'active_member': cls.active_member,
            'outsider': cls.outsider,
        }

    def _assert_get_matrix(self, url, allowed_roles):
        for name, profile in self.roles.items():
            with self.subTest(url=url, role=name):
                self.client.force_login(profile.user)
                response = self.client.get(url)
                if name in allowed_roles:
                    self.assertEqual(response.status_code, 200)
                else:
                    self.assertEqual(response.status_code, 403)

    def test_manage_index_open_to_any_staff_and_denied_to_non_staff(self):
        url = reverse('location-manage', args=[self.location.slug])
        self._assert_get_matrix(
            url, {'owner', 'full_mgr', 'members_staff', 'library_staff', 'activities_staff', 'info_staff'},
        )
        self.client.force_login(self.library_staff.user)
        response = self.client.get(url)
        self.assertTrue(response.context['can_library'])
        self.assertFalse(response.context['can_admin'])
        self.assertFalse(response.context['can_members'])
        self.assertFalse(response.context['can_activities'])
        self.assertFalse(response.context['can_info'])

    def test_admin_endpoints_restricted_to_owner_and_full_manager(self):
        slug = self.location.slug
        for name in ('location-manage-permissions', 'location-manage-managers'):
            self._assert_get_matrix(reverse(name, args=[slug]), {'owner', 'full_mgr'})

    def test_members_endpoints_restricted_to_members_scope(self):
        slug = self.location.slug
        allowed = {'owner', 'full_mgr', 'members_staff'}
        for name in (
            'location-manage-members',
            'location-manage-members-settings',
            'location-members-csv',
            'location-manage-members-transfer',
            'location-members-csv-template',
            'location-members-csv-import',
            'location-manage-members-invites',
            'location-manage-members-duplicates',
            'location-membership-documents',
            'location-membership-document-new',
        ):
            self._assert_get_matrix(reverse(name, args=[slug]), allowed)

    def test_merging_and_deleting_a_member_need_the_members_scope(self):
        slug = self.location.slug
        kept = Member.objects.create(location=self.location, first_name='Ada', last_name='Rossi')
        self._assert_get_matrix(
            reverse('location-merge-member', args=[slug, kept.uuid]), {'owner', 'full_mgr', 'members_staff'})
        for name, profile in self.roles.items():
            with self.subTest(role=name):
                member = Member.objects.create(location=self.location, first_name='Da', last_name='Eliminare')
                self.client.force_login(profile.user)
                response = self.client.post(reverse('location-delete-member', args=[slug, member.uuid]))
                allowed = name in {'owner', 'full_mgr', 'members_staff'}
                self.assertEqual(response.status_code, 302 if allowed else 403)
                self.assertEqual(Member.objects.filter(pk=member.pk).exists(), not allowed)

    def test_library_endpoints_restricted_to_library_scope(self):
        slug = self.location.slug
        allowed = {'owner', 'full_mgr', 'library_staff'}
        for name in (
            'location-manage-games',
            'location-manage-games-settings',
            'location-manage-game-tags',
            'location-manage-games-transfer',
            'location-games-csv',
            'location-game-loans-csv',
            'location-add-game',
        ):
            self._assert_get_matrix(reverse(name, args=[slug]), allowed)
        self._assert_get_matrix(
            reverse('location-game-loan-create', args=[slug, self.loc_game.uuid]), allowed,
        )

    def test_private_library_and_picker_visibility(self):
        self.location.enable_public_games = False
        self.location.save(update_fields=['enable_public_games'])
        url = reverse('location-games', args=[self.location.slug])

        for name, profile in self.roles.items():
            with self.subTest(role=name):
                self.client.force_login(profile.user)
                response = self.client.get(url)
                if name in {'owner', 'full_mgr', 'library_staff', 'active_member'}:
                    self.assertEqual(response.status_code, 200)
                    expected_manage = name in {'owner', 'full_mgr', 'library_staff'}
                    self.assertEqual(bool(response.context['library_manage_url']), expected_manage)
                else:
                    self.assertEqual(response.status_code, 404)

        # Picker games: library staff and activities staff can pick from private library; info/members staff cannot
        self.assertTrue(location_picker_games(self.location, self.library_staff.user))
        self.assertTrue(location_picker_games(self.location, self.activities_staff.user))
        self.assertFalse(location_picker_games(self.location, self.info_staff.user))
        self.assertFalse(location_picker_games(self.location, self.members_staff.user))

    def test_activities_endpoints_restricted_to_activities_scope(self):
        slug = self.location.slug
        allowed = {'owner', 'full_mgr', 'activities_staff'}
        for name in (
            'location-manage-events',
            'location-manage-areas',
            'location-manage-stations',
            'location-manage-station-assignment',
            'location-venue-layout-requests',
            'location-festival-invitations',
            'location-manage-table-summary',
        ):
            self._assert_get_matrix(reverse(name, args=[slug]), allowed)

        # Propose festival initiative
        init_url = reverse('festival-create-initiative', args=[self.festival.slug])
        self._assert_get_matrix(init_url, allowed)

    def test_info_endpoints_restricted_to_info_scope(self):
        slug = self.location.slug
        allowed = {'owner', 'full_mgr', 'info_staff'}
        for name in (
            'location-manage-data',
            'location-manage-networks',
            'location-manage-telegram',
            'location-manage-widget',
        ):
            self._assert_get_matrix(reverse(name, args=[slug]), allowed)

        # Telegram setup token API (POST)
        token_url = reverse('telegram-generate-token', args=[slug])
        for name, profile in self.roles.items():
            with self.subTest(endpoint='telegram-generate-token', role=name):
                self.client.force_login(profile.user)
                response = self.client.post(token_url)
                self.assertEqual(response.status_code, 200 if name in allowed else 403)

    def test_table_host_roster_and_comment_moderation_restricted_to_activities_scope(self):
        for name, profile in self.roles.items():
            if name == 'active_member':
                continue  # author of the table
            expected = name in {'owner', 'full_mgr', 'activities_staff'}
            with self.subTest(role=name):
                self.assertEqual(is_table_host(profile, self.table), expected)
                self.assertEqual(can_manage_roster(profile, self.table), expected)
                self.assertEqual(can_moderate_comments(profile, table=self.table), expected)

        # Comment badges on table only mark activities staff / managers (not library-only staff)
        c_act = Comment.objects.create(
            table=self.table, author=self.activities_staff, content='ok', comment_type=CommentType.USER,
        )
        c_lib = Comment.objects.create(
            table=self.table, author=self.library_staff, content='hi', comment_type=CommentType.USER,
        )
        badges = comment_badges(self.table, [c_act, c_lib])
        self.assertEqual(badges.get(self.activities_staff.pk), 'manager')
        self.assertNotIn(self.library_staff.pk, badges)

    def test_game_loan_service_and_return_view_require_library_scope(self):
        return_url = reverse('location-game-loan-return', args=[self.location.slug, self.loan.uuid])
        for name in ('members_staff', 'activities_staff', 'info_staff', 'outsider'):
            self.client.force_login(self.roles[name].user)
            self.assertEqual(self.client.post(return_url).status_code, 403)

        self.client.force_login(self.library_staff.user)
        response = self.client.post(return_url)
        self.assertEqual(response.status_code, 302)
        self.loan.refresh_from_db()
        self.assertIsNotNone(self.loan.returned_at)

        # Creating a loan via service works for library_staff, denied for activities_staff
        with self.assertRaises(Exception):
            game_loans.create_game_loan(
                self.location, self.loc_game, self.activities_staff, member=self.membership.member,
            )
        loan = game_loans.create_game_loan(
            self.location, self.loc_game, self.library_staff, member=self.membership.member,
        )
        self.assertEqual(loan.loaned_by_id, self.library_staff.pk)


class MemberSearchPrivacyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = UserProfileFactory()
        cls.full_mgr = UserProfileFactory()
        cls.members_staff = UserProfileFactory()
        cls.library_staff = UserProfileFactory()
        cls.activities_staff = UserProfileFactory()
        cls.info_staff = UserProfileFactory()
        cls.linked_user = UserProfileFactory(nickname='giocatore_noto')

        cls.location = LocationFactory(creator=cls.owner, enable_membership=True)
        LocationManager.objects.create(location=cls.location, user_profile=cls.full_mgr, is_full_manager=True)
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.members_staff, is_full_manager=False, can_manage_members=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.library_staff, is_full_manager=False, can_manage_library=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.activities_staff, is_full_manager=False, can_manage_activities=True,
        )
        LocationManager.objects.create(
            location=cls.location, user_profile=cls.info_staff, is_full_manager=False, can_manage_info=True,
        )

        today = timezone.localdate()
        # Unlinked active member with private email
        cls.unlinked = Member.objects.create(
            location=cls.location, first_name='Luca', last_name='Bianchi', email='luca.secret@example.com',
        )
        Membership.objects.create(
            member=cls.unlinked, status=Membership.ACTIVE,
            start_date=today - datetime.timedelta(days=10), end_date=today + datetime.timedelta(days=100),
        )
        # Linked active member
        add_membership(
            cls.location, cls.linked_user, Membership.ACTIVE,
            start_date=today - datetime.timedelta(days=10), end_date=today + datetime.timedelta(days=100),
        )

    def test_library_staff_searches_members_without_seeing_email(self):
        url = reverse('member-search', args=[self.location.slug])

        # Library-only staff: 200 OK, unlinked member email is scrubbed
        self.client.force_login(self.library_staff.user)
        res = self.client.get(url, {'q': 'Luca', 'active': '1'})
        self.assertEqual(res.status_code, 200)
        results = res.json()['results']
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['title'], 'Luca Bianchi')
        self.assertEqual(results[0]['subtitle'], '')

        # Linked member still shows nickname to library staff
        res_linked = self.client.get(url, {'q': 'giocatore_noto', 'active': '1'})
        self.assertEqual(res_linked.json()['results'][0]['subtitle'], 'giocatore_noto')

        # Members staff and full manager still see email on unlinked members
        for profile in (self.owner, self.full_mgr, self.members_staff):
            self.client.force_login(profile.user)
            res = self.client.get(url, {'q': 'Luca'})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()['results'][0]['subtitle'], 'luca.secret@example.com')

        # Unrelated staff get 403
        for profile in (self.activities_staff, self.info_staff):
            self.client.force_login(profile.user)
            self.assertEqual(self.client.get(url, {'q': 'Luca'}).status_code, 403)


class TeamManagementParityTests(TestCase):
    def setUp(self):
        self.owner = UserProfileFactory(nickname='owner')
        self.full_mgr = UserProfileFactory(nickname='full_mgr')
        self.staff_user = UserProfileFactory(nickname='staff_user')
        self.candidate = UserProfileFactory(nickname='candidate')
        self.location = LocationFactory(creator=self.owner)
        LocationManager.objects.create(location=self.location, user_profile=self.full_mgr, is_full_manager=True)
        LocationManager.objects.create(
            location=self.location, user_profile=self.staff_user,
            is_full_manager=False, can_manage_library=True,
        )

    def test_full_manager_and_owner_can_add_edit_and_remove_staff_and_managers(self):
        add_url = reverse('location-add-manager', args=[self.location.slug])
        edit_url = reverse('location-edit-manager', args=[self.location.slug, self.candidate.pk])
        remove_url = reverse('location-remove-manager', args=[self.location.slug, self.candidate.pk])

        # Staff cannot add, edit or remove
        self.client.force_login(self.staff_user.user)
        self.assertEqual(self.client.post(add_url, {'manager': self.candidate.pk}).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse('location-edit-manager', args=[self.location.slug, self.full_mgr.pk]),
                {'role': 'staff', 'can_manage_info': 'on'},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse('location-remove-manager', args=[self.location.slug, self.full_mgr.pk]),
            ).status_code,
            403,
        )

        # Full manager adds candidate as staff with library + info
        self.client.force_login(self.full_mgr.user)
        # Reject staff with zero areas
        self.client.post(add_url, {'manager': self.candidate.pk, 'role': 'staff'})
        self.assertFalse(LocationManager.objects.filter(location=self.location, user_profile=self.candidate).exists())

        self.client.post(add_url, {
            'manager': self.candidate.pk, 'role': 'staff', 'can_manage_library': 'on', 'can_manage_info': 'on',
        })
        role = LocationManager.objects.get(location=self.location, user_profile=self.candidate)
        self.assertFalse(role.is_full_manager)
        self.assertEqual(role.scopes, frozenset({LocationPerm.LIBRARY, LocationPerm.INFO}))

        # Full manager promotes candidate to full manager via edit view
        self.client.post(edit_url, {'role': 'full'})
        role.refresh_from_db()
        self.assertTrue(role.is_full_manager)
        self.assertFalse(role.can_manage_library)

        # Full manager demotes candidate to members-only staff
        self.client.post(edit_url, {'role': 'staff', 'can_manage_members': 'on'})
        role.refresh_from_db()
        self.assertFalse(role.is_full_manager)
        self.assertEqual(role.scopes, frozenset({LocationPerm.MEMBERS}))

        # Full manager removes candidate
        self.client.post(remove_url)
        self.assertFalse(LocationManager.objects.filter(location=self.location, user_profile=self.candidate).exists())

        # Full manager cannot remove or edit owner, nor transfer ownership
        self.client.post(reverse('location-remove-manager', args=[self.location.slug, self.owner.pk]))
        self.location.refresh_from_db()
        self.assertEqual(self.location.creator_id, self.owner.pk)
        self.assertEqual(
            self.client.post(
                reverse('location-transfer-ownership', args=[self.location.slug]),
                {'new_owner': self.full_mgr.pk},
            ).status_code,
            403,
        )
