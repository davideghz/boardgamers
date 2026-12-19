"""Member uniqueness, unlinked member reuse/claim, and membership ↔ follow linkage."""
import datetime
from importlib import import_module

from django.apps import apps
from django.db import IntegrityError, connection, transaction
from django.test import TestCase
from django.urls import reverse

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import LocationFollower, Member, MemberClaimDismissal, Membership, MembershipDocument
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class MemberUniquenessTest(TestCase):
    def setUp(self):
        self.location = LocationFactory(creator=UserProfileFactory(), enable_membership=True)
        self.profile = UserProfileFactory()

    def test_rejects_duplicate_user_per_location(self):
        Member.objects.create(
            location=self.location, user_profile=self.profile, first_name='Mario', last_name='Rossi',
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Member.objects.create(
                    location=self.location, user_profile=self.profile, first_name='Mario', last_name='Rossi',
                )

    def test_rejects_duplicate_fiscal_code_per_location_but_allows_blanks(self):
        Member.objects.create(
            location=self.location, first_name='Mario', last_name='Rossi', fiscal_code='RSSMRA85M01H501Z',
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Member.objects.create(
                    location=self.location, first_name='Altro', last_name='Rossi', fiscal_code='RSSMRA85M01H501Z',
                )
        # Blank fiscal codes remain allowed for multiple members
        Member.objects.create(location=self.location, first_name='Anna', last_name='Verdi', fiscal_code='')
        Member.objects.create(location=self.location, first_name='Luca', last_name='Bianchi', fiscal_code='')


    def test_manager_gets_a_form_error_for_a_duplicate(self):
        Member.objects.create(
            location=self.location, user_profile=self.profile, first_name='Mario', last_name='Rossi',
            fiscal_code='RSSMRA85M01H501Z',
        )
        other = Member.objects.create(location=self.location, first_name='Anna', last_name='Verdi')
        self.client.force_login(self.location.creator.user)
        urls = [reverse('location-add-member', args=[self.location.slug]),
                reverse('location-member-detail', args=[self.location.slug, other.uuid])]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.post(url, {
                    'first_name': 'Anna', 'last_name': 'Verdi', 'fiscal_code': 'rssmra85m01h501z',
                    'user_profile': self.profile.pk,
                })
                self.assertContains(response, italian('Another member of this location already has this fiscal code.'))
                self.assertContains(
                    response, italian('This user is already linked to another member of this location.'))
        self.assertEqual(Member.objects.filter(location=self.location).count(), 2)

    def test_same_data_is_fine_on_the_member_itself_and_elsewhere(self):
        data = {'first_name': 'Mario', 'last_name': 'Rossi', 'fiscal_code': 'RSSMRA85M01H501Z',
                'user_profile': self.profile.pk}
        self.client.force_login(self.location.creator.user)
        elsewhere = LocationFactory(creator=self.location.creator)
        for location in (self.location, elsewhere):
            self.client.post(reverse('location-add-member', args=[location.slug]), data)
        member = Member.objects.get(location=self.location)
        self.assertEqual(Member.objects.filter(location=elsewhere).count(), 1)
        response = self.client.post(
            reverse('location-member-detail', args=[self.location.slug, member.uuid]), {**data, 'city': 'Roma'})
        self.assertEqual(response.status_code, 302)

    def test_request_with_a_registered_fiscal_code_explains_what_to_do(self):
        Member.objects.create(
            location=self.location, first_name='Mario', last_name='Rossi', email='old@example.com',
            fiscal_code='RSSMRA85M01H501Z',
        )
        self.client.force_login(self.profile.user)
        response = self.client.post(reverse('location-request-membership', args=[self.location.slug]), {
            'first_name': 'Mario', 'last_name': 'Rossi', 'email': self.profile.user.email,
            'fiscal_code': 'RSSMRA85M01H501Z',
        })
        self.assertContains(response, italian(
            'This fiscal code is already registered at this location. If it is yours, contact its managers.'))
        self.assertFalse(Member.objects.filter(user_profile=self.profile).exists())


    def test_member_can_not_take_another_members_fiscal_code(self):
        """Neither from "My details" nor while signing a document that asks for it."""
        Member.objects.create(
            location=self.location, first_name='Mario', last_name='Rossi', fiscal_code='RSSMRA85M01H501Z')
        member = Member.objects.create(
            location=self.location, user_profile=self.profile, first_name='Anna', last_name='Verdi')
        Membership.objects.create(member=member, status=Membership.PENDING)
        document = MembershipDocument.objects.create(
            location=self.location, name='Modulo', kind=MembershipDocument.ONLINE, body='<p>{{fiscal_code}}</p>')
        self.client.force_login(self.profile.user)
        for url in (reverse('account-member-data', args=[member.uuid]),
                    reverse('location-sign-document', args=[self.location.slug, document.uuid])):
            with self.subTest(url=url):
                response = self.client.post(url, {
                    'first_name': 'Anna', 'last_name': 'Verdi', 'fiscal_code': 'RSSMRA85M01H501Z', 'accept': 'on'})
                self.assertIn('fiscal_code', response.context['form'].errors)
                self.assertContains(response, italian(
                    'This fiscal code is already registered at this location. '
                    'If it is yours, contact its managers.'))


class MemberDeduplicationMigrationTest(TestCase):
    def test_merges_duplicates_then_adds_the_constraints(self):
        migration = import_module('webapp.migrations.0143_member_constraints_and_onboarding_models')
        constraints = Member._meta.constraints
        with connection.schema_editor() as editor:
            for constraint in constraints:
                editor.remove_constraint(Member, constraint)

        profile = UserProfileFactory()
        location = LocationFactory(creator=profile)
        same_user = [Member.objects.create(location=location, user_profile=profile, first_name='Mario',
                                           last_name='Rossi', city=city) for city in ('', 'Roma')]
        same_code = [Member.objects.create(location=location, first_name='Anna', last_name='Verdi',
                                           fiscal_code='VRDNNA85M41H501X') for _ in range(2)]
        for member in same_user + same_code:
            Membership.objects.create(member=member, status=Membership.ACTIVE)

        with connection.schema_editor() as editor:
            # The rows above are already committed when the migration runs for real
            editor.execute('SET CONSTRAINTS ALL IMMEDIATE')
            editor.execute('SET CONSTRAINTS ALL DEFERRED')
            migration.deduplicate_members(apps, editor)
            for constraint in constraints:
                editor.add_constraint(Member, constraint)

        self.assertCountEqual(Member.objects.filter(location=location), [same_user[0], same_code[0]])
        self.assertEqual(same_user[0].memberships.count(), 2)
        self.assertEqual(same_code[0].memberships.count(), 2)
        self.assertEqual(Member.objects.get(pk=same_user[0].pk).city, 'Roma')


class MemberClaimFlowTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def setUp(self):
        self.circolo = self.data.circolo
        self.newcomer = self.data.newcomer
        self.circolo_url = reverse('location-detail', args=[self.circolo.slug])

    def _create_unlinked(self, email=None, active=True, location=None):
        loc = location or self.circolo
        member = Member.objects.create(
            location=loc,
            first_name='Nuovo',
            last_name='Socio',
            email=email if email is not None else self.newcomer.user.email,
        )
        if active:
            Membership.objects.create(
                member=member,
                status=Membership.ACTIVE,
                start_date=datetime.date.today() - datetime.timedelta(days=10),
                end_date=datetime.date.today() + datetime.timedelta(days=200),
            )
        return member

    def test_verified_user_sees_claim_banner_and_can_claim_with_auto_follow(self):
        member = self._create_unlinked()
        self.client.force_login(self.newcomer.user)

        # Banner shown on both location page and My memberships
        loc_response = self.client.get(self.circolo_url)
        claim_url = reverse('location-claim-membership', args=[self.circolo.slug, member.uuid])
        self.assertContains(loc_response, claim_url)
        self.assertContains(self.client.get(reverse('account-memberships')), claim_url)

        # Claiming links the Member, auto-follows the location, and triggers the push soft-prompt
        response = self.client.post(claim_url, {'next': self.circolo_url})
        self.assertRedirects(response, self.circolo_url, fetch_redirect_response=False)
        member.refresh_from_db()
        self.assertEqual(member.user_profile, self.newcomer)
        self.assertTrue(LocationFollower.objects.filter(user_profile=self.newcomer, location=self.circolo).exists())
        self.assertTrue(self.client.session.get('prompt_push'))

        # Banner disappears once claimed
        self.assertNotContains(self.client.get(self.circolo_url), claim_url)

    def test_dismissing_hides_claim_banner(self):
        member = self._create_unlinked()
        self.client.force_login(self.newcomer.user)
        dismiss_url = reverse('location-dismiss-member-claim', args=[self.circolo.slug, member.uuid])
        claim_url = reverse('location-claim-membership', args=[self.circolo.slug, member.uuid])

        response = self.client.post(dismiss_url, {'next': self.circolo_url})
        self.assertRedirects(response, self.circolo_url)
        self.assertTrue(MemberClaimDismissal.objects.filter(user_profile=self.newcomer, member=member).exists())
        self.assertNotContains(self.client.get(self.circolo_url), claim_url)
        self.assertNotContains(self.client.get(reverse('account-memberships')), claim_url)

    def test_request_after_dismissing_does_not_touch_that_member(self):
        member = self._create_unlinked(active=False)
        Member.objects.filter(pk=member.pk).update(address='Via Riservata 1')
        self.client.force_login(self.newcomer.user)
        self.client.post(reverse('location-dismiss-member-claim', args=[self.circolo.slug, member.uuid]))

        url = reverse('location-request-membership', args=[self.circolo.slug])
        self.assertNotContains(self.client.get(url), 'Via Riservata 1')
        form = self.client.get(url).context['form']
        self.client.post(url, {
            'first_name': 'Luca', 'last_name': 'Bianchi', 'email': self.newcomer.user.email,
            **{name: form[name].value() or 'x' for name in form.needed_fields - {'first_name', 'last_name', 'email'}},
            'birth_date': '1990-01-01', 'province': 'MI', 'zip_code': '20100',
        })
        self.assertEqual(Member.objects.get(location=self.circolo, user_profile=self.newcomer).first_name, 'Luca')
        member.refresh_from_db()
        self.assertEqual((member.first_name, member.user_profile), ('Nuovo', None))

    def test_no_claim_where_memberships_are_off(self):
        member = self._create_unlinked()
        self.circolo.enable_membership = False
        self.circolo.save()
        self.client.force_login(self.newcomer.user)
        claim_url = reverse('location-claim-membership', args=[self.circolo.slug, member.uuid])
        for url in (self.circolo_url, reverse('account-memberships')):
            self.assertNotContains(self.client.get(url), claim_url)
        self.client.post(claim_url)
        member.refresh_from_db()
        self.assertIsNone(member.user_profile)

    def test_unverified_or_ambiguous_email_never_shows_claim_banner(self):
        # Unverified user sees no banner
        member = self._create_unlinked()
        self.newcomer.is_email_verified = False
        self.newcomer.save(update_fields=['is_email_verified'])
        self.client.force_login(self.newcomer.user)
        claim_url = reverse('location-claim-membership', args=[self.circolo.slug, member.uuid])
        self.assertNotContains(self.client.get(self.circolo_url), claim_url)

        # Two unlinked members sharing the same email (e.g. family) -> no banner even when verified
        self.newcomer.is_email_verified = True
        self.newcomer.save(update_fields=['is_email_verified'])
        self._create_unlinked()
        self.assertNotContains(self.client.get(self.circolo_url), claim_url)

    def test_manager_and_existing_member_never_see_claim_banner(self):
        # Manager at Circolo
        self._create_unlinked(email=self.data.manager.user.email)
        self.client.force_login(self.data.manager.user)
        self.assertIsNone(self.client.get(self.circolo_url).context['claimable_member'])

        # Already active member at Circolo
        self._create_unlinked(email=self.data.member.user.email)
        self.client.force_login(self.data.member.user)
        self.assertIsNone(self.client.get(self.circolo_url).context['claimable_member'])

    def test_request_membership_reuses_unlinked_active_member_without_duplicate(self):
        member = self._create_unlinked(active=True)
        self.client.force_login(self.newcomer.user)
        url = reverse('location-request-membership', args=[self.circolo.slug])

        response = self.client.post(url, {
            'first_name': 'Nuovo', 'last_name': 'Socio',
            'email': self.newcomer.user.email, 'follow_location': 'on',
        })
        self.assertRedirects(response, self.circolo_url)
        # Reused existing Member, did not create a duplicate Member or superfluous PENDING membership
        self.assertEqual(Member.objects.filter(location=self.circolo, email__iexact=self.newcomer.user.email).count(), 1)
        member.refresh_from_db()
        self.assertEqual(member.user_profile, self.newcomer)
        self.assertEqual(member.memberships.count(), 1)
        self.assertEqual(member.memberships.first().status, Membership.ACTIVE)
        self.assertTrue(LocationFollower.objects.filter(user_profile=self.newcomer, location=self.circolo).exists())


class MembershipFollowAndPrefillTest(TestCase):
    def setUp(self):
        self.location = LocationFactory(creator=UserProfileFactory(), enable_membership=True)
        self.profile = UserProfileFactory(nickname='DragoNero92')
        self.profile.user.first_name = ''
        self.profile.user.save(update_fields=['first_name'])
        self.url = reverse('location-request-membership', args=[self.location.slug])
        self.client.force_login(self.profile.user)

    def test_first_name_does_not_prefill_with_nickname(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context['form']['first_name'].value(), '')
        self.assertTrue(response.context['form']['follow_location'].value())

    def test_follow_checkbox_creates_follower_when_checked_and_skips_when_unchecked(self):
        # Checked -> creates LocationFollower
        self.client.post(self.url, {
            'first_name': 'Mario', 'last_name': 'Rossi',
            'email': self.profile.user.email, 'follow_location': 'on',
        })
        self.assertTrue(LocationFollower.objects.filter(user_profile=self.profile, location=self.location).exists())

        # Unchecked for another user -> does not follow
        other = UserProfileFactory()
        self.client.force_login(other.user)
        self.client.post(self.url, {
            'first_name': 'Luigi', 'last_name': 'Verdi',
            'email': other.user.email,
        })
        self.assertFalse(LocationFollower.objects.filter(user_profile=other, location=self.location).exists())

    def test_empty_memberships_copy_is_clean_italian(self):
        response = self.client.get(reverse('account-memberships'))
        self.assertContains(response, italian(
            'Some locations manage memberships on Board Gamers. You have no active memberships right now.'
        ))
        self.assertNotContains(response, 'membership attive')
