from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

from django.db import IntegrityError, connection, connections, transaction
from django.db.models.deletion import RestrictedError
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import GameFactory, LocationFactory, SuperUserProfileFactory, UserProfileFactory
from webapp.models import LocationGame, LocationGameLoan, Member, Membership
from webapp.services.game_loans import GameLoanError, create_game_loan, reopen_game_loan, return_game_loan
from webapp.services.games import merge_games


def make_member(location, profile=None, *, start=None, end=None, status=Membership.ACTIVE):
    today = timezone.localdate()
    member = Member.objects.create(
        location=location, user_profile=profile, first_name='Name', last_name='From registry',
    )
    Membership.objects.create(
        member=member, status=status,
        start_date=start or today - timedelta(days=7), end_date=end or today + timedelta(days=30),
    )
    return member


class LocationGameLoanTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = UserProfileFactory()
        cls.borrower = UserProfileFactory(nickname='loan-borrower')
        cls.viewer = UserProfileFactory()
        cls.location = LocationFactory(creator=cls.manager, enable_game_loans=True)
        cls.game = LocationGame.objects.create(location=cls.location, game=GameFactory())
        cls.member = make_member(cls.location, cls.borrower)
        cls.other_location = LocationFactory(creator=cls.manager, enable_game_loans=True)
        cls.other_member = make_member(cls.other_location, cls.viewer)

    def url(self, name, **kwargs):
        return reverse(name, kwargs={'slug': self.location.slug, **kwargs})

    def game_url(self, name):
        return self.url(name, game_uuid=self.game.uuid)

    def create_loan(self, member=None):
        return create_game_loan(self.location, self.game, self.manager, member=member or self.member)

    def enable_self_service(self):
        self.location.enable_member_game_loans = True
        self.location.save(update_fields=['enable_member_game_loans'])

    def test_manager_checkout_for_member_without_account(self):
        member = make_member(self.location)
        staff = UserProfileFactory()
        self.location.managers.add(staff)
        self.client.force_login(staff.user)
        url = self.game_url('location-game-loan-create')
        today = timezone.localdate()
        response = self.client.get(url)
        self.assertEqual(response.context['form']['due_date'].value(), today + timedelta(days=7))
        self.assertContains(response, '?active=1')
        due_date = today + timedelta(days=10)
        self.assertRedirects(self.client.post(url, {'member': member.pk, 'due_date': due_date}),
                             self.game_url('location-game-detail'))
        loan = LocationGameLoan.objects.get()
        self.assertEqual((loan.member, loan.loaned_by, loan.due_date), (member, staff, due_date))

    def test_checkout_rejects_foreign_member_and_past_due_date(self):
        self.client.force_login(self.manager.user)
        url = self.game_url('location-game-loan-create')
        today = timezone.localdate()
        response = self.client.post(url, {'member': self.other_member.pk, 'due_date': today})
        self.assertTrue(response.context['form']['member'].errors)
        response = self.client.post(url, {'member': self.member.pk, 'due_date': today - timedelta(days=1)})
        self.assertTrue(response.context['form'].non_field_errors())
        self.assertFalse(LocationGameLoan.objects.exists())

    def test_member_picker_filters_for_valid_memberships(self):
        expired = make_member(self.location, end=timezone.localdate() - timedelta(days=1))
        url = self.url('member-search')
        self.client.force_login(self.borrower.user)
        self.assertEqual(self.client.get(url, {'q': 'registry', 'active': 1}).status_code, 403)
        self.client.force_login(self.manager.user)
        result = self.client.get(url, {'q': 'registry', 'active': 1}).json()['results']
        self.assertEqual([member['id'] for member in result], [self.member.pk])
        result = self.client.get(url, {'q': 'registry'}).json()['results']
        self.assertCountEqual([member['id'] for member in result], [self.member.pk, expired.pk])

    def test_catalogue_only_exposes_details_to_active_members(self):
        self.create_loan()
        self.location.show_game_loan_borrower = True
        self.location.save(update_fields=['show_game_loan_borrower'])
        url = self.url('location-games')
        for viewer in (None, self.viewer):
            with self.subTest(viewer=viewer):
                if viewer:
                    self.client.force_login(viewer.user)
                response = self.client.get(url)
                entry = response.context['entries'][0].location_game
                self.assertTrue(entry.is_on_loan)
                self.assertFalse(hasattr(entry, 'loan_due_date'))
                self.assertFalse(hasattr(entry, 'borrower_nickname'))
                self.assertNotContains(response, 'loan-borrower')
        self.client.force_login(self.borrower.user)
        response = self.client.get(url)
        self.assertEqual(response.context['entries'][0].location_game.borrower_nickname, 'loan-borrower')
        self.assertNotContains(response, self.member.full_name)
        self.assertEqual(response.context['entries'][0].location_game.loan_due_date, timezone.localdate() + timedelta(days=7))
        self.assertIn('no-store', response.headers['Cache-Control'])

    def test_private_catalogue_shows_dates_to_members_without_sharing_nickname(self):
        self.create_loan()
        self.location.enable_public_games = False
        self.location.save(update_fields=['enable_public_games'])
        url = self.url('location-games')
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.viewer.user)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.borrower.user)
        response = self.client.get(url)
        self.assertContains(self.client.get(self.url('location-detail')), url)
        self.assertTrue(response.context['entries'][0].location_game.loan_due_date)
        self.assertFalse(hasattr(response.context['entries'][0].location_game, 'borrower_nickname'))

    def test_self_service_uses_signed_in_member_and_configured_duration(self):
        self.enable_self_service()
        self.location.game_loan_days = 14
        self.location.save(update_fields=['game_loan_days'])
        self.client.force_login(self.borrower.user)
        url = self.game_url('location-game-loan-borrow')
        self.assertContains(self.client.get(self.url('location-games')), url)
        due_date = timezone.localdate() + timedelta(days=14)
        self.assertEqual(self.client.get(url).context['due_date'], due_date)
        self.assertFalse(LocationGameLoan.objects.exists())
        self.assertRedirects(self.client.post(url, {'member': self.other_member.pk, 'due_date': '2037-01-01'}),
                             reverse('account-loans'))
        loan = LocationGameLoan.objects.get()
        self.assertEqual((loan.member, loan.loaned_by, loan.due_date), (self.member, self.borrower, due_date))
        self.client.post(url)
        self.assertEqual(LocationGameLoan.objects.count(), 1)

    def test_self_service_requires_active_membership_and_both_settings(self):
        url = self.game_url('location-game-loan-borrow')
        self.client.force_login(self.borrower.user)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.enable_self_service()
        self.client.force_login(self.viewer.user)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.borrower.user)
        membership = self.member.memberships.get()
        today = timezone.localdate()
        for update in ({'end_date': today - timedelta(days=1)}, {'start_date': today + timedelta(days=1)},
                       {'status': Membership.PENDING}):
            with self.subTest(update=update):
                self.member.memberships.update(**{
                    'start_date': membership.start_date, 'end_date': membership.end_date,
                    'status': membership.status, **update,
                })
                self.assertEqual(self.client.post(url).status_code, 403)
        self.member.memberships.update(status=Membership.ACTIVE)
        self.location.enable_game_loans = False
        self.location.save(update_fields=['enable_game_loans'])
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertFalse(LocationGameLoan.objects.exists())

    def test_only_site_owned_games_kept_on_site_can_be_borrowed(self):
        self.enable_self_service()
        self.client.force_login(self.borrower.user)
        url = self.game_url('location-game-loan-borrow')
        for ownership, physical_location in ((LocationGame.OWNED_BY_MEMBER, LocationGame.AT_ASSOCIATION),
                                             (LocationGame.OWNED_BY_LOCATION, LocationGame.AT_HOME)):
            with self.subTest(ownership=ownership, physical_location=physical_location):
                LocationGame.objects.filter(pk=self.game.pk).update(
                    ownership=ownership, physical_location=physical_location,
                )
                self.assertNotContains(self.client.get(self.url('location-games')), url)
                self.client.post(url)
                self.assertFalse(LocationGameLoan.objects.exists())

    def test_return_is_manager_only_and_idempotent_even_after_disabling_loans(self):
        loan = self.create_loan()
        self.location.enable_game_loans = False
        self.location.save(update_fields=['enable_game_loans'])
        url = self.url('location-game-loan-return', loan_uuid=loan.uuid)
        self.client.force_login(self.borrower.user)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.manager.user)
        wrong_location_url = reverse('location-game-loan-return', args=[self.other_location.slug, loan.uuid])
        self.assertEqual(self.client.post(wrong_location_url).status_code, 404)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertRedirects(self.client.post(url), self.url('location-manage-games'))
        loan.refresh_from_db()
        self.assertEqual(loan.returned_by, self.manager)
        self.assertIsNotNone(loan.returned_at)
        returned_at = loan.returned_at
        self.client.post(url)
        loan.refresh_from_db()
        self.assertEqual(loan.returned_at, returned_at)
        self.assertFalse(self.client.get(self.url('location-games')).context['entries'][0].location_game.is_on_loan)
        # The return is in the game's past loans
        response = self.client.get(self.url('location-game-detail', game_uuid=self.game.uuid))
        self.assertEqual(response.context['past_loans'], [loan])

    def return_url(self, loan):
        return self.url('location-game-loan-return', loan_uuid=loan.uuid)

    def test_members_return_their_own_loans_where_they_record_them(self):
        loan = self.create_loan()  # recorded by the manager: theirs to return all the same
        self.client.force_login(self.borrower.user)
        self.assertEqual(self.client.post(self.return_url(loan)).status_code, 403)
        self.enable_self_service()
        self.client.force_login(self.viewer.user)
        self.assertEqual(self.client.post(self.return_url(loan)).status_code, 403)
        # The membership expired meanwhile: the game still has to come back
        self.member.memberships.update(end_date=timezone.localdate() - timedelta(days=1))
        self.client.force_login(self.borrower.user)
        self.assertRedirects(self.client.post(self.return_url(loan)), reverse('account-loans'))
        loan.refresh_from_db()
        self.assertEqual(loan.returned_by, self.borrower)
        self.assertTrue(loan.is_returned_by_member)

    def test_return_leads_back_only_within_the_site(self):
        self.enable_self_service()
        self.client.force_login(self.borrower.user)
        loan = self.create_loan()
        self.assertRedirects(self.client.post(self.return_url(loan), {'next': 'https://evil.example/'}), reverse('account-loans'))
        self.assertRedirects(self.client.post(self.return_url(loan), {'next': self.url('location-games')}),
                             self.url('location-games'))

    def test_library_tells_the_borrower_the_game_is_theirs(self):
        loan = self.create_loan()
        library = self.url('location-games')
        self.client.force_login(self.borrower.user)
        response = self.client.get(library)
        self.assertEqual(response.context['entries'][0].own_loan, loan)
        self.assertEqual(response.context['borrow_hint'], 'staff')
        self.assertNotContains(response, self.return_url(loan))
        self.enable_self_service()
        response = self.client.get(library)
        self.assertContains(response, self.return_url(loan))
        self.assertIsNone(response.context['borrow_hint'])
        # Also with an expired membership, which hides the loan's details of the others
        self.member.memberships.update(end_date=timezone.localdate() - timedelta(days=1))
        self.assertContains(self.client.get(library), self.return_url(loan))
        self.client.force_login(self.viewer.user)
        response = self.client.get(library)
        self.assertIsNone(response.context['entries'][0].own_loan)
        self.assertNotContains(response, self.return_url(loan))

    def test_my_loans_lists_every_location_by_due_date(self):
        self.enable_self_service()
        first = self.create_loan()
        other_game = LocationGame.objects.create(location=self.other_location, game=GameFactory())
        overdue = create_game_loan(self.other_location, other_game, self.manager,
                                   member=make_member(self.other_location, self.borrower))
        overdue.due_date = timezone.localdate() - timedelta(days=1)
        overdue.save()
        url = reverse('account-loans')
        self.client.force_login(self.borrower.user)
        response = self.client.get(url)
        self.assertEqual(response.context['loans'], [overdue, first])
        # Each follows its own location's setting
        self.assertEqual([loan.can_return for loan in response.context['loans']], [False, True])
        self.assertEqual(self.client.get(reverse('home')).context['own_loans'], [overdue, first])
        return_game_loan(self.location, first, self.borrower)
        self.assertEqual(self.client.get(url).context['loans'], [overdue])
        self.assertEqual(list(self.client.get(url, {'status': 'returned'}).context['loans']), [first])
        self.client.force_login(self.viewer.user)
        self.assertEqual(self.client.get(url).context['loans'], [])

    def test_reopening_a_return(self):
        self.enable_self_service()
        loan = self.create_loan()
        return_game_loan(self.location, loan, self.borrower)
        url = self.url('location-game-loan-reopen', loan_uuid=loan.uuid)
        self.client.force_login(self.borrower.user)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.manager.user)
        page = self.game_url('location-game-detail')
        self.assertContains(self.client.get(page), url)
        self.assertRedirects(self.client.post(url), page)
        loan.refresh_from_db()
        self.assertEqual((loan.returned_at, loan.returned_by), (None, None))
        self.assertNotContains(self.client.get(page), url)

    def test_only_the_last_loan_of_an_available_game_can_be_reopened(self):
        loan = self.create_loan()
        return_game_loan(self.location, loan, self.manager)
        LocationGame.objects.filter(pk=self.game.pk).update(is_archived=True)
        with self.assertRaises(GameLoanError):
            reopen_game_loan(self.location, loan, self.manager)
        LocationGame.objects.filter(pk=self.game.pk).update(is_archived=False)
        again = self.create_loan()
        with self.assertRaises(GameLoanError):
            reopen_game_loan(self.location, loan, self.manager)
        return_game_loan(self.location, again, self.manager)
        with self.assertRaises(GameLoanError):
            reopen_game_loan(self.location, loan, self.manager)
        # Its member left the registry: nobody to give it back to
        LocationGameLoan.objects.filter(pk=again.pk).update(member=None)
        with self.assertRaises(GameLoanError):
            reopen_game_loan(self.location, again, self.manager)

    def test_overdue_loan_keeps_game_unavailable(self):
        loan = self.create_loan()
        LocationGameLoan.objects.filter(pk=loan.pk).update(due_date=timezone.localdate() - timedelta(days=1))
        self.client.force_login(self.manager.user)
        response = self.client.get(self.url('location-manage-games'), {'status': 'on_loan'})
        self.assertTrue(response.context['location_games'][0].loan.is_overdue)
        with self.assertRaises(GameLoanError):
            self.create_loan()
        with self.assertRaises(IntegrityError), transaction.atomic():
            LocationGameLoan.objects.create(
                location=self.location, location_game=self.game, member=self.member, due_date=timezone.localdate(),
            )

    def test_settings_require_manager_and_validate_duration(self):
        url = self.url('location-manage-games-settings')
        data = {'enable_game_loans': 'on', 'enable_member_game_loans': 'on', 'game_loan_days': 0}
        self.client.force_login(self.borrower.user)
        self.assertEqual(self.client.post(url, data).status_code, 403)
        self.client.force_login(self.manager.user)
        self.assertTrue(self.client.post(url, data).context['form']['game_loan_days'].errors)
        data['game_loan_days'] = 12
        self.assertRedirects(self.client.post(url, data), self.url('location-manage-games'))
        self.location.refresh_from_db()
        self.assertTrue(self.location.enable_member_game_loans)
        self.assertEqual(self.location.game_loan_days, 12)

    def test_without_membership_requests_loans_can_only_be_turned_off(self):
        # Loans on from before the rule, without membership requests: they stay until turned off
        url = self.url('location-manage-games-settings')
        self.client.force_login(self.manager.user)
        self.assertFalse(self.client.get(url).context['form'].fields['enable_game_loans'].disabled)
        self.client.post(url, {'game_loan_days': 7})
        self.location.refresh_from_db()
        self.assertFalse(self.location.enable_game_loans)
        self.assertTrue(self.client.get(url).context['form'].fields['enable_game_loans'].disabled)
        self.client.post(url, {'enable_game_loans': 'on', 'game_loan_days': 7})
        self.location.refresh_from_db()
        self.assertFalse(self.location.enable_game_loans)

    def test_borrow_requires_csrf(self):
        self.enable_self_service()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.borrower.user)
        self.assertEqual(client.post(self.game_url('location-game-loan-borrow')).status_code, 403)
        self.assertFalse(LocationGameLoan.objects.exists())

    def test_delete_and_merge_cannot_discard_loan_history(self):
        loan = self.create_loan()
        self.client.force_login(self.manager.user)
        self.client.post(self.url('location-game-loan-return', loan_uuid=loan.uuid))
        self.assertRedirects(self.client.post(self.game_url('location-delete-game')),
                             self.game_url('location-game-detail'))
        keeper = GameFactory()
        LocationGame.objects.create(location=self.location, game=keeper)
        with self.assertRaises(RestrictedError):
            merge_games(keeper, self.game.game, {})
        self.assertTrue(LocationGameLoan.objects.filter(pk=loan.pk, location_game=self.game).exists())

    def test_archive_requires_return_and_can_be_reversed(self):
        self.enable_self_service()
        loan = self.create_loan()
        archive_url = self.game_url('location-game-archive')
        withdrawal = {'action': 'archive', 'withdrawn_on': timezone.localdate().isoformat(),
                      'withdrawal_reason': LocationGame.WithdrawalReason.SOLD}
        self.client.force_login(self.borrower.user)
        self.assertEqual(self.client.post(archive_url, withdrawal).status_code, 403)
        self.client.force_login(self.manager.user)
        self.client.post(archive_url, withdrawal)
        self.game.refresh_from_db()
        self.assertFalse(self.game.is_archived)

        return_game_loan(self.location, loan, self.manager)
        detail_url = self.game_url('location-game-detail')
        self.assertContains(self.client.get(detail_url), archive_url)
        self.assertRedirects(self.client.post(archive_url, withdrawal), detail_url)
        self.assertNotContains(self.client.get(self.url('location-games')), self.game.game.name)
        self.assertContains(self.client.get(self.url('location-manage-games'), {'status': 'archived'}), self.game.game.name)
        self.assertTrue(self.game.loans.filter(pk=loan.pk).exists())

        self.client.force_login(self.borrower.user)
        borrow_url = self.game_url('location-game-loan-borrow')
        self.client.post(borrow_url)
        self.assertEqual(self.game.loans.count(), 1)
        self.client.force_login(self.manager.user)
        confirmation = self.client.get(archive_url, {'action': 'restore'})
        self.assertRedirects(self.client.post(archive_url, {
            'action': 'restore', 'confirmed': 'yes', 'withdrawal_version': confirmation.context['withdrawal_version'],
        }), detail_url)
        self.client.force_login(self.borrower.user)
        self.assertContains(self.client.get(self.url('location-games')), borrow_url)

    def test_deleting_member_after_return_anonymizes_their_history(self):
        self.enable_self_service()
        loan = create_game_loan(self.location, self.game, self.borrower)
        with self.assertRaises(RestrictedError):
            self.member.delete()
        return_game_loan(self.location, loan, self.manager)
        self.member.delete()

        loan.refresh_from_db()
        self.assertIsNone(loan.member_id)
        self.assertIsNone(loan.loaned_by_id)
        self.assertEqual(loan.returned_by, self.manager)
        self.client.force_login(self.manager.user)
        response = self.client.get(self.url('location-game-detail', game_uuid=self.game.uuid))
        self.assertEqual(response.context['past_loans'], [loan])
        self.assertContains(response, 'Socio non disponibile')
        # The history still downloads, without the name
        export = self.client.get(self.url('location-game-loans-csv'))
        self.assertEqual(export.status_code, 200)
        self.assertIn(self.game.game.name, export.content.decode())

    def test_deleting_location_cascades_even_with_an_open_loan(self):
        loan = self.create_loan()
        self.location.delete()
        self.assertFalse(LocationGameLoan.objects.filter(pk=loan.pk).exists())

    def test_deleting_location_creator_cascades_returned_loans(self):
        loan = self.create_loan()
        return_game_loan(self.location, loan, self.manager)
        self.manager.user.delete()
        self.assertFalse(LocationGameLoan.objects.filter(pk=loan.pk).exists())

    def test_admin_can_edit_entries_with_open_or_returned_loans(self):
        admin_profile = SuperUserProfileFactory()
        self.client.force_login(admin_profile.user)
        for returned in (False, True):
            with self.subTest(returned=returned):
                game = LocationGame.objects.create(location=self.location, game=GameFactory())
                loan = create_game_loan(self.location, game, self.manager, member=self.member)
                if returned:
                    return_game_loan(self.location, loan, self.manager)
                replacement = GameFactory()
                url = reverse('admin:webapp_locationgame_change', args=[game.pk])
                data = {
                    'location': self.other_location.pk, 'game': replacement.pk,
                    'ownership': LocationGame.OWNED_BY_MEMBER, 'owner_member': self.other_member.pk,
                    'physical_location': LocationGame.AT_HOME, 'is_archived': 'on',
                    'withdrawn_on': timezone.localdate().isoformat(),
                    'withdrawal_reason': LocationGame.WithdrawalReason.LOST, 'withdrawal_note': 'Admin correction',
                    '_save': 'Save',
                }
                self.assertEqual(self.client.post(url, data).status_code, 302)
                game.refresh_from_db()
                self.assertEqual(game.location_id, self.other_location.pk)
                self.assertEqual(game.game_id, replacement.pk)
                self.assertEqual(game.ownership, LocationGame.OWNED_BY_MEMBER)
                self.assertEqual(game.owner_member_id, self.other_member.pk)
                self.assertEqual(game.physical_location, LocationGame.AT_HOME)
                self.assertTrue(game.is_archived)
                self.assertEqual(game.withdrawn_on, timezone.localdate())
                self.assertEqual(game.withdrawal_reason, LocationGame.WithdrawalReason.LOST)
                self.assertEqual(game.withdrawal_note, 'Admin correction')
                self.assertTrue(game.loans.filter(pk=loan.pk).exists())


class ConcurrentGameLoanTest(TransactionTestCase):
    def test_admin_can_move_game_after_concurrent_checkout(self):
        manager = SuperUserProfileFactory()
        location = LocationFactory(creator=manager, enable_game_loans=True)
        destination = LocationFactory()
        game = LocationGame.objects.create(location=location, game=GameFactory())
        member = make_member(location)
        client = Client()
        client.force_login(manager.user)
        url = reverse('admin:webapp_locationgame_change', args=[game.pk])
        lock_requested = Event()

        def observe_lock(execute, sql, params, many, context):
            if 'FOR UPDATE OF "webapp_locationgame"' in sql:
                lock_requested.set()
            return execute(sql, params, many, context)

        def move_game():
            try:
                with connection.execute_wrapper(observe_lock):
                    return client.post(url, {
                        'location': destination.pk,
                        'game': game.game_id,
                        'ownership': LocationGame.OWNED_BY_LOCATION,
                        'physical_location': LocationGame.AT_ASSOCIATION,
                        '_save': 'Save',
                    })
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                loan = create_game_loan(location, game, manager, member=member)
                result = executor.submit(move_game)
                self.assertTrue(lock_requested.wait(timeout=10))
            self.assertEqual(result.result(timeout=10).status_code, 302)

        game.refresh_from_db()
        self.assertEqual(game.location, destination)
        self.assertEqual(loan.location, location)

    def test_manager_and_member_cannot_both_check_out_same_game(self):
        manager = UserProfileFactory()
        borrower = UserProfileFactory()
        location = LocationFactory(creator=manager, enable_game_loans=True, enable_member_game_loans=True)
        game = LocationGame.objects.create(location=location, game=GameFactory())
        make_member(location, borrower)
        staff_borrower = make_member(location)
        start = Barrier(2, timeout=10)

        def checkout(actor, member=None):
            try:
                start.wait()
                create_game_loan(location, game, actor, member=member)
            except GameLoanError:
                return False
            finally:
                connections.close_all()
            return True

        with ThreadPoolExecutor(max_workers=2) as executor:
            manager_result = executor.submit(checkout, manager, staff_borrower)
            member_result = executor.submit(checkout, borrower)
            self.assertCountEqual([manager_result.result(), member_result.result()], [True, False])
        self.assertEqual(LocationGameLoan.objects.count(), 1)
