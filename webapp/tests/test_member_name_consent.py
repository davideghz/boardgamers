"""The member registry's name reaches the profile only when its owner says so: the checkbox of the
membership request and the banner for who is already a member of an association."""
from datetime import date, timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from webapp.models import Member, Membership
from webapp.services.memberships import member_to_name_after
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

QUESTION = 'Use this name in your profile too?'


class MemberNameBannerTest(TestCase):
    """The staff persona signed up without a name, and the Circolo registered them as «Demo Staff»."""

    @classmethod
    def setUpTestData(cls):
        cls.personas = seed_ui_personas()
        cls.staff = cls.personas.profile('staff')
        cls.member = Member.objects.get(user_profile=cls.staff)
        cls.location = cls.member.location
        cls.pages = (reverse('account-memberships'), reverse('location-detail', args=[cls.location.slug]))

    def answer(self, name, member=None, **data):
        member = member or self.member
        return self.client.post(reverse(name, args=[member.location.slug, member.uuid]), data)

    def assertAsked(self, persona, asked):
        self.client.force_login(self.personas.profile(persona).user)
        for url in self.pages:
            with self.subTest(persona=persona, url=url):
                self.assertEqual(italian(QUESTION) in self.client.get(url).content.decode(), asked)

    def test_asked_only_to_a_member_without_a_name(self):
        self.assertAsked('staff', True)
        for persona in ('newcomer', 'player', 'member', 'manager', 'organizer', 'admin'):
            self.assertAsked(persona, False)
        self.client.logout()
        self.assertNotContains(self.client.get(self.pages[1]), italian(QUESTION))

    def test_not_asked_on_the_pages_of_other_locations_nor_as_a_visitor(self):
        self.client.force_login(self.staff.user)
        other = reverse('location-detail', args=[self.personas.negozio.slug])
        self.assertNotContains(self.client.get(other), italian(QUESTION))
        self.assertNotContains(self.client.get(self.pages[1], {'as': 'visitor'}), italian(QUESTION))

    def test_says_who_would_see_it(self):
        self.client.force_login(self.staff.user)
        self.assertContains(self.client.get(self.pages[0]), 'Nel profilo lo vedrebbero tutti.')
        self.staff.show_full_name = False
        self.staff.save()
        self.assertContains(self.client.get(self.pages[0]), 'anche i soci delle altre tue associazioni')

    def test_the_name_is_escaped(self):
        Member.objects.filter(pk=self.member.pk).update(last_name='<script>x</script>')
        self.client.force_login(self.staff.user)
        self.assertNotContains(self.client.get(self.pages[0]), '<script>x')

    def test_yes_copies_the_name(self):
        self.client.force_login(self.staff.user)
        response = self.answer('location-use-member-name', next=self.pages[0])
        self.assertRedirects(response, self.pages[0])
        self.staff.user.refresh_from_db()
        self.assertEqual(self.staff.user.get_full_name(), 'Demo Staff')
        self.assertAsked('staff', False)

    def test_yes_never_replaces_a_name_written_meanwhile(self):
        User.objects.filter(pk=self.staff.user_id).update(first_name='Beppe', last_name='Rossi')
        self.client.force_login(self.staff.user)
        self.answer('location-use-member-name')
        self.staff.user.refresh_from_db()
        self.assertEqual(self.staff.user.get_full_name(), 'Beppe Rossi')

    def test_no_is_remembered_and_copies_nothing(self):
        self.client.force_login(self.staff.user)
        self.assertRedirects(self.answer('location-decline-member-name'), self.pages[1])
        self.staff.user.refresh_from_db()
        self.assertEqual(self.staff.user.get_full_name(), '')
        self.assertAsked('staff', False)

    def test_only_on_ones_own_record(self):
        self.client.force_login(self.personas.profile('newcomer').user)
        for name in ('location-use-member-name', 'location-decline-member-name'):
            self.assertEqual(self.answer(name).status_code, 404)

    def test_only_with_an_active_membership(self):
        Membership.objects.filter(member=self.member).update(end_date=date.today() - timedelta(days=1))
        self.assertIsNone(member_to_name_after(self.staff))
        Membership.objects.filter(member=self.member).update(status=Membership.PENDING, end_date=None)
        self.assertIsNone(member_to_name_after(self.staff))


class MembershipRequestNameTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.personas = seed_ui_personas()
        cls.newcomer = cls.personas.profile('newcomer')
        cls.url = reverse('location-request-membership', args=[cls.personas.circolo.slug])

    def setUp(self):
        self.client.force_login(self.newcomer.user)

    def without_name(self):
        User.objects.filter(pk=self.newcomer.user_id).update(first_name='', last_name='')

    def request_membership(self, **data):
        self.client.post(self.url, {'first_name': 'Mario', 'last_name': 'Rossi', 'email': 'mario@example.com', **data})
        self.assertTrue(Membership.objects.filter(member__user_profile=self.newcomer).exists())
        self.newcomer.user.refresh_from_db()
        return self.newcomer.user.get_full_name()

    def test_offered_unticked_to_who_has_no_name(self):
        self.assertNotContains(self.client.get(self.url), 'use_name_in_profile')
        self.without_name()
        response = self.client.get(self.url)
        self.assertContains(response, 'use_name_in_profile')
        self.assertFalse(response.context['form']['use_name_in_profile'].value())

    def test_copied_only_when_ticked(self):
        self.without_name()
        self.assertEqual(self.request_membership(), '')

    def test_ticked(self):
        self.without_name()
        self.assertEqual(self.request_membership(use_name_in_profile='on'), 'Mario Rossi')

    def test_a_name_already_there_is_never_replaced(self):
        self.assertEqual(self.request_membership(use_name_in_profile='on'), 'demo_nuovo Demo')
