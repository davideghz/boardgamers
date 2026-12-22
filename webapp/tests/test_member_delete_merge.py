from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from webapp.factories import GameFactory, LocationFactory, UserProfileFactory
from webapp.models import (
    LocationGame, LocationGameLoan, Member, MemberClaimDismissal, Membership, MembershipDocument,
    Notification, NotificationType, SignedMembershipDocument, UserProfile,
)
from webapp.services import member_documents, memberships as memberships_service
from webapp.services.ui_personas import PERSONAS, seed_ui_personas


# The signed PDFs never leave the test, wherever the settings keep them
TEST_STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'private': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


@override_settings(STORAGES=TEST_STORAGES)
class MemberDeleteAndMergeTest(TestCase):
    def setUp(self):
        translation.activate('it')
        self.addCleanup(translation.deactivate)
        self.manager = UserProfileFactory(preferred_language='it', is_email_verified=True)
        self.location = LocationFactory(creator=self.manager, enable_membership=True)
        self.client.force_login(self.manager.user)

    def test_delete_member_removes_record_preserves_user_account_and_anonymizes_returned_loan(self):
        profile = UserProfileFactory(nickname='mario_acc', is_email_verified=True)
        member = Member.objects.create(
            location=self.location,
            user_profile=profile,
            first_name='Mario',
            last_name='Rossi',
            email='mario@example.com',
        )
        Membership.objects.create(
            member=member,
            status=Membership.ACTIVE,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            approved_by=self.manager,
        )
        game = GameFactory()
        owned = LocationGame.objects.create(
            location=self.location, game=game, ownership=LocationGame.OWNED_BY_MEMBER, owner_member=member,
        )
        club_game = LocationGame.objects.create(location=self.location, game=GameFactory())
        returned_loan = LocationGameLoan.objects.create(
            location=self.location,
            location_game=club_game,
            member=member,
            loaned_at=timezone.now() - timedelta(days=5),
            due_date=date(2026, 1, 10),
            returned_at=timezone.now(),
        )

        detail_url = reverse('location-member-detail', kwargs={
            'slug': self.location.slug, 'member_uuid': member.uuid,
        })
        delete_url = reverse('location-delete-member', kwargs={
            'slug': self.location.slug, 'member_uuid': member.uuid,
        })
        detail = self.client.get(detail_url)
        self.assertContains(detail, delete_url)
        self.assertContains(detail, 'delete-member-dialog')

        resp = self.client.post(delete_url)
        self.assertRedirects(resp, reverse('location-manage-members', kwargs={'slug': self.location.slug}))
        self.assertFalse(Member.objects.filter(pk=member.pk).exists())
        # Linked Board-Gamers account is preserved
        self.assertTrue(UserProfile.objects.filter(pk=profile.pk).exists())
        owned.refresh_from_db()
        self.assertIsNone(owned.owner_member_id)
        returned_loan.refresh_from_db()
        self.assertIsNone(returned_loan.member_id)

    def test_delete_member_deletes_the_signed_pdfs_too(self):
        member = Member.objects.create(location=self.location, first_name='Mario', last_name='Rossi')
        signed = SignedMembershipDocument.objects.create(
            member=member, document_name='Statuto', signed_at=timezone.now(),
            pdf=ContentFile(b'%PDF-1.4 test', name='statuto.pdf'),
        )
        storage, name = signed.pdf.storage, signed.pdf.name
        self.assertTrue(storage.exists(name))

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('location-delete-member', kwargs={
                'slug': self.location.slug, 'member_uuid': member.uuid,
            }))
        self.assertFalse(Member.objects.filter(pk=member.pk).exists())
        self.assertFalse(storage.exists(name))

    def test_delete_member_is_blocked_while_open_game_loan_exists(self):
        member = Member.objects.create(location=self.location, first_name='Luca', last_name='Prestito')
        club_game = LocationGame.objects.create(location=self.location, game=GameFactory())
        LocationGameLoan.objects.create(
            location=self.location,
            location_game=club_game,
            member=member,
            due_date=date(2026, 12, 31),
        )

        detail_url = reverse('location-member-detail', kwargs={
            'slug': self.location.slug, 'member_uuid': member.uuid,
        })
        delete_url = reverse('location-delete-member', kwargs={
            'slug': self.location.slug, 'member_uuid': member.uuid,
        })
        detail = self.client.get(detail_url)
        self.assertNotContains(detail, delete_url)

        resp = self.client.post(delete_url)
        self.assertRedirects(resp, detail_url)
        self.assertTrue(Member.objects.filter(pk=member.pk).exists())

    def test_merge_members_preserves_account_resolves_conflicts_deduplicates_memberships_and_transfers_all_relations(self):
        profile = UserProfileFactory(nickname='giulia_g', is_email_verified=True)
        profile.user.email = 'giulia@gmail.com'
        profile.user.save(update_fields=['email'])

        # Keeper has no account and no CF yet; duplicate has the Google account, CF, city, signed doc, loan, game
        keeper = Member.objects.create(
            location=self.location,
            first_name='Giulia',
            last_name='Bianchi',
            email='giulia@azienda.it',
            phone_number='+393331112233',
        )
        duplicate = Member.objects.create(
            location=self.location,
            user_profile=profile,
            first_name='Giulia',
            last_name='Bianchi',
            fiscal_code='BNCGLI92C55F205X',
            email='giulia@gmail.com',
            city='Bologna',
        )
        # Same membership period on both (duplicate has signed_document=True) + an extra historical period on duplicate
        keeper_ms = Membership.objects.create(
            member=keeper,
            status=Membership.ACTIVE,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            signed_document=False,
            approved_by=self.manager,
        )
        Membership.objects.create(
            member=duplicate,
            status=Membership.ACTIVE,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            signed_document=True,
            notes='Modulo firmato in sede',
            approved_by=self.manager,
        )
        hist_ms = Membership.objects.create(
            member=duplicate,
            status=Membership.EXPIRED,
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            approved_by=self.manager,
        )
        signed_doc = SignedMembershipDocument.objects.create(
            member=duplicate,
            document_name='Statuto',
            signed_at=timezone.now(),
            pdf=ContentFile(b'%PDF-1.4 test', name='statuto.pdf'),
        )
        owned_game = LocationGame.objects.create(
            location=self.location, game=GameFactory(), ownership=LocationGame.OWNED_BY_MEMBER, owner_member=duplicate,
        )
        loan_game = LocationGame.objects.create(location=self.location, game=GameFactory())
        loan = LocationGameLoan.objects.create(
            location=self.location, location_game=loan_game, member=duplicate, due_date=date(2026, 12, 31),
        )
        notif = Notification.objects.create(
            recipient=self.manager,
            notification_type=NotificationType.MEMBERSHIP_REQUEST,
            location=self.location,
            member=duplicate,
        )
        MemberClaimDismissal.objects.create(user_profile=profile, member=keeper)

        merge_url = reverse('location-merge-member', kwargs={
            'slug': self.location.slug, 'member_uuid': keeper.uuid,
        })
        get_resp = self.client.get(f'{merge_url}?with={duplicate.uuid}')
        self.assertEqual(get_resp.status_code, 200)
        self.assertFalse(get_resp.context['preview']['account_conflict'])
        self.assertEqual([c['name'] for c in get_resp.context['preview']['conflicts']], ['email'])

        # Manager chooses duplicate's email ('giulia@gmail.com')
        post_resp = self.client.post(merge_url, {
            'duplicate_uuid': str(duplicate.uuid),
            'field_email': 'duplicate',
        })
        self.assertRedirects(post_resp, reverse('location-member-detail', kwargs={
            'slug': self.location.slug, 'member_uuid': keeper.uuid,
        }))

        self.assertFalse(Member.objects.filter(pk=duplicate.pk).exists())
        keeper.refresh_from_db()
        self.assertEqual(keeper.user_profile_id, profile.pk)
        self.assertEqual(keeper.fiscal_code, 'BNCGLI92C55F205X')
        self.assertEqual(keeper.email, 'giulia@gmail.com')
        self.assertEqual(str(keeper.phone_number), '+393331112233')
        self.assertEqual(keeper.city, 'Bologna')

        # Memberships deduplicated (2026 upgraded with signed_document + notes, 2025 transferred)
        self.assertEqual(keeper.memberships.count(), 2)
        keeper_ms.refresh_from_db()
        self.assertTrue(keeper_ms.signed_document)
        self.assertEqual(keeper_ms.notes, 'Modulo firmato in sede')
        hist_ms.refresh_from_db()
        self.assertEqual(hist_ms.member_id, keeper.pk)

        signed_doc.refresh_from_db()
        self.assertEqual(signed_doc.member_id, keeper.pk)
        owned_game.refresh_from_db()
        self.assertEqual(owned_game.owner_member_id, keeper.pk)
        loan.refresh_from_db()
        self.assertEqual(loan.member_id, keeper.pk)
        notif.refresh_from_db()
        self.assertEqual(notif.member_id, keeper.pk)
        self.assertFalse(MemberClaimDismissal.objects.filter(member=keeper).exists())

    def test_merge_does_not_block_a_new_invite_after_one_sent_to_the_duplicate(self):
        keeper = Member.objects.create(
            location=self.location, first_name='Mario', last_name='Rossi', email='mario@example.com')
        duplicate = Member.objects.create(
            location=self.location, first_name='Mario', last_name='Rossi', email='mario.r@example.com',
            invite_sent_at=timezone.now())
        token = memberships_service.make_member_invite_token(duplicate)

        merged = memberships_service.merge_members(keeper.pk, duplicate.pk)

        self.assertIsNone(memberships_service.resolve_member_invite(self.location, token))
        self.assertTrue(memberships_service.can_send_invite(merged)[0])

    def test_merge_keeps_a_pending_request_ahead_of_an_expired_period_recorded_later(self):
        keeper, duplicate = (
            Member.objects.create(location=self.location, first_name='Mario', last_name='Rossi') for _ in range(2))
        request = Membership.objects.create(member=keeper, status=Membership.PENDING)
        Membership.objects.filter(pk=request.pk).update(created_at=timezone.now() - timedelta(days=1))
        Membership.objects.create(
            member=duplicate, status=Membership.EXPIRED, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))

        merged = memberships_service.merge_members(keeper.pk, duplicate.pk)

        self.assertEqual(merged.current_membership, request)
        url = reverse('location-manage-members', kwargs={'slug': self.location.slug})
        for status, shown in (('', [merged]), ('pending', [merged]), ('expired', [])):
            with self.subTest(status=status):
                resp = self.client.get(url, {'status': status})
                self.assertEqual(resp.context['pending_count'], 1)
                self.assertEqual(list(resp.context['members']), shown)
                if shown:
                    self.assertContains(resp, f'data-member-uuid="{merged.uuid}"')

    def test_merge_keeps_a_document_signed_for_an_identical_membership(self):
        document = MembershipDocument.objects.create(
            location=self.location, name='Statuto', kind=MembershipDocument.ONLINE, is_active=True)
        keeper, duplicate = (
            Member.objects.create(location=self.location, first_name='Mario', last_name='Rossi') for _ in range(2))
        kept, extra = (
            Membership.objects.create(
                member=member, status=Membership.ACTIVE, start_date=date(2026, 1, 1), end_date=date(2026, 12, 31))
            for member in (keeper, duplicate))
        signed = SignedMembershipDocument.objects.create(
            member=duplicate, membership=extra, document=document, document_name='Statuto', signed_at=timezone.now(),
            pdf=ContentFile(b'%PDF-1.4 test', name='statuto.pdf'),
        )

        memberships_service.merge_members(keeper.pk, duplicate.pk)

        signed.refresh_from_db()
        self.assertEqual((signed.member_id, signed.membership_id), (keeper.pk, kept.pk))
        self.assertFalse(member_documents.pending_online_documents(kept).exists())

    def test_merge_refuses_two_members_linked_to_different_accounts_or_foreign_location(self):
        p1 = UserProfileFactory(nickname='acc_one')
        p2 = UserProfileFactory(nickname='acc_two')
        m1 = Member.objects.create(location=self.location, user_profile=p1, first_name='Marco', last_name='Blu')
        m2 = Member.objects.create(location=self.location, user_profile=p2, first_name='Marco', last_name='Blu')

        merge_url = reverse('location-merge-member', kwargs={
            'slug': self.location.slug, 'member_uuid': m1.uuid,
        })
        resp = self.client.post(merge_url, {'duplicate_uuid': str(m2.uuid)})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context['preview']['account_conflict'])
        self.assertTrue(Member.objects.filter(pk=m1.pk).exists())
        self.assertTrue(Member.objects.filter(pk=m2.pk).exists())

        # Cross-location member cannot be merged
        other_loc = LocationFactory(creator=self.manager)
        foreign = Member.objects.create(location=other_loc, first_name='Marco', last_name='Blu')
        with self.assertRaises(ValidationError):
            memberships_service.merge_members(m1.pk, foreign.pk, location=self.location)

    def test_find_possible_duplicate_groups_and_registry_banner(self):
        google = UserProfileFactory(nickname='anna_g', is_email_verified=True)
        google.user.email = 'anna@gmail.com'
        google.user.save(update_fields=['email'])
        m_a1 = Member.objects.create(location=self.location, user_profile=google, first_name='Anna', last_name='Verdi')
        m_a2 = Member.objects.create(
            location=self.location, first_name='Anna', last_name='Verdi', email='anna@azienda.it',
        )
        # Family members sharing email but distinct fiscal codes -> NOT flagged
        Member.objects.create(
            location=self.location, first_name='Figlio', last_name='Parenti',
            fiscal_code='PRNFGL10A01F205A', email='fam@example.com',
        )
        Member.objects.create(
            location=self.location, first_name='Figlia', last_name='Parenti',
            fiscal_code='PRNFGL12B42F205B', email='fam@example.com',
        )
        # Homonyms with distinct birth dates -> NOT flagged
        Member.objects.create(
            location=self.location, first_name='Carlo', last_name='Neri', birth_date=date(1980, 1, 1),
        )
        Member.objects.create(
            location=self.location, first_name='Carlo', last_name='Neri', birth_date=date(1995, 5, 5),
        )

        groups = memberships_service.find_possible_duplicate_member_groups(self.location)
        self.assertEqual(len(groups), 1)
        self.assertEqual([m.pk for m in groups[0]['members']], [m_a1.pk, m_a2.pk])
        self.assertIn('same_name', groups[0]['reasons'])

        # Banner appears on member list and links to duplicates page
        list_resp = self.client.get(reverse('location-manage-members', kwargs={'slug': self.location.slug}))
        dups_url = reverse('location-manage-members-duplicates', kwargs={'slug': self.location.slug})
        self.assertContains(list_resp, dups_url)

        dups_resp = self.client.get(dups_url)
        self.assertEqual(dups_resp.status_code, 200)
        self.assertContains(dups_resp, f'?with={m_a2.uuid}')

    def test_the_linked_account_email_is_never_shown_to_the_manager(self):
        profile = UserProfileFactory(nickname='anna_g')
        profile.user.email = 'private@example.com'
        profile.user.save(update_fields=['email'])
        Member.objects.create(location=self.location, user_profile=profile, first_name='Anna', last_name='Verdi')
        other = Member.objects.create(location=self.location, first_name='Anna', last_name='Verdi')

        for url in (
            reverse('location-manage-members-duplicates', kwargs={'slug': self.location.slug}),
            reverse('location-merge-member', kwargs={'slug': self.location.slug, 'member_uuid': other.uuid}),
        ):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertContains(resp, 'anna_g')
                self.assertNotContains(resp, 'private@example.com')


class MemberDeleteMergePermissionsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.m1 = Member.objects.create(location=cls.data.circolo, first_name='Dup', last_name='Uno')
        cls.m2 = Member.objects.create(location=cls.data.circolo, first_name='Dup', last_name='Due')

    def test_only_location_managers_can_access_duplicates_merge_and_delete(self):
        slug = self.data.circolo.slug
        dups_url = reverse('location-manage-members-duplicates', kwargs={'slug': slug})
        merge_url = reverse('location-merge-member', kwargs={'slug': slug, 'member_uuid': self.m1.uuid})
        delete_url = reverse('location-delete-member', kwargs={'slug': slug, 'member_uuid': self.m2.uuid})

        # Anonymous -> login redirect
        for url, method in ((dups_url, 'get'), (merge_url, 'get'), (merge_url, 'post'), (delete_url, 'post')):
            resp = getattr(self.client, method)(url)
            self.assertEqual(resp.status_code, 302)
            self.assertIn(reverse('login'), resp['Location'])

        # Non-manager personas -> 403
        for persona in PERSONAS:
            if persona == 'manager':
                continue
            self.client.force_login(self.data.profile(persona).user)
            with self.subTest(persona=persona):
                self.assertEqual(self.client.get(dups_url).status_code, 403)
                self.assertEqual(self.client.get(merge_url).status_code, 403)
                self.assertEqual(self.client.post(merge_url, {'duplicate_uuid': str(self.m2.uuid)}).status_code, 403)
                self.assertEqual(self.client.post(delete_url).status_code, 403)

        # Manager -> allowed
        self.client.force_login(self.data.profile('manager').user)
        self.assertEqual(self.client.get(dups_url).status_code, 200)
        self.assertEqual(self.client.get(merge_url).status_code, 200)
