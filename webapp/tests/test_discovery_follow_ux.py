from django.contrib.auth.signals import user_logged_in
from django.contrib.messages import get_messages
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from webapp.models import LocationFollower
from webapp.services.follow_intent import complete_follow_intent
from webapp.services.ui_personas import PASSWORD, PERSONAS, email_for, seed_ui_personas
from webapp.tests.test_location_table_access import italian


class HomeBalancedHeroTest(TestCase):
    """Anonymous Home puts player/member discovery first and keeps club creation in its own panel."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_visitor_hero_prioritizes_discovery_and_separates_club_cta(self):
        response = self.client.get(reverse('home'))
        html = response.content.decode()
        play_cta = f'href="{reverse("appointment-search")}"'
        clubs_cta = f'href="{reverse("locations-index")}"'
        bring_cta = italian('Bring your club here')

        self.assertContains(response, italian('Find a place to play'))
        self.assertContains(response, italian('Find your club'))
        self.assertContains(response, italian('Run an association?'))
        self.assertContains(response, bring_cta)
        # Discovery CTAs appear ahead of the club-creation invitation
        main = html.split('<main', 1)[1]
        self.assertLess(main.index(play_cta), main.index(bring_cta))
        self.assertLess(main.index(clubs_cta), main.index(bring_cta))

    def test_signed_in_personas_do_not_see_anonymous_hero(self):
        for persona in PERSONAS:
            with self.subTest(persona=persona):
                self.client.force_login(self.data.profile(persona).user)
                response = self.client.get(reverse('home'))
                self.assertNotContains(response, italian('Find your club'))
                self.assertNotContains(response, italian('Run an association?'))


class LocationHeaderFollowAndCopyTest(TestCase):
    """Header follow indicator and already-a-member copy per persona."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def get(self, location, persona=None):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)
        return self.client.get(reverse('location-detail', args=[location.slug]))

    def test_following_chip_visibility_per_persona(self):
        # Anonymous never renders the chip
        anon = self.get(self.data.negozio)
        self.assertNotContains(anon, 'id="location-following-chip"')

        # Newcomer does not follow Negozio -> chip and bottom box stay hidden via both attribute and Tailwind class
        newcomer = self.get(self.data.negozio, 'newcomer')
        self.assertContains(newcomer, 'id="location-following-chip" href="#location-follow" hidden')
        self.assertRegex(newcomer.content.decode(), r'id="location-following-chip"[^>]*class="hidden\b')
        self.assertRegex(newcomer.content.decode(), r'id="location-follow" hidden\s+class="hidden\b')

        # Player follows Negozio -> chip and bottom box visible, top follow box hidden via both attribute and class
        player = self.get(self.data.negozio, 'player')
        self.assertContains(player, 'id="location-following-chip" href="#location-follow"')
        self.assertNotContains(player, 'id="location-following-chip" href="#location-follow" hidden')
        self.assertRegex(player.content.decode(), r'id="location-follow-top" hidden\s+class="hidden\b')
        self.assertContains(player, italian('Followed'))

    def test_already_member_in_person_hint_shown_only_for_non_members_on_membership_locations(self):
        hint = italian('Already a member in person? Send a request to link your account.')
        # Circolo has enable_membership=True
        self.assertContains(self.get(self.data.circolo), hint)
        self.assertContains(self.get(self.data.circolo, 'newcomer'), hint)
        self.assertNotContains(self.get(self.data.circolo, 'member'), hint)
        self.assertNotContains(self.get(self.data.circolo, 'player'), hint)  # pending membership
        self.assertNotContains(self.get(self.data.circolo, 'manager'), hint)
        # Negozio has enable_membership=False
        self.assertNotContains(self.get(self.data.negozio, 'newcomer'), hint)


class InlineFollowAndPostLoginIntentTest(TestCase):
    """Inline AJAX follow/unfollow and automatic follow completion after login/signup/OAuth."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_inline_json_follow_and_unfollow_with_idempotent_actions(self):
        self.client.force_login(self.data.newcomer.user)
        url = reverse('follow-location', args=[self.data.negozio.slug])
        before = self.data.negozio.followers.count()

        # Follow via fetch/JSON
        resp = self.client.post(url, {'action': 'follow'}, HTTP_ACCEPT='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['following'])
        self.assertEqual(data['followers_count'], before + 1)
        self.assertTrue(data['prompt_push'])
        self.assertIn(self.data.negozio.name, data['message'])
        # Does not pollute session prompt_push or Django flash messages
        self.assertFalse(self.client.session.get('prompt_push'))
        self.assertEqual(list(get_messages(resp.wsgi_request)), [])
        self.assertTrue(LocationFollower.objects.filter(
            user_profile=self.data.newcomer, location=self.data.negozio,
        ).exists())

        # Repeating action=follow is idempotent and does not re-trigger push prompt
        again = self.client.post(url, {'action': 'follow'}, HTTP_ACCEPT='application/json')
        self.assertEqual(again.status_code, 200)
        self.assertTrue(again.json()['following'])
        self.assertFalse(again.json()['prompt_push'])

        # Unfollow via fetch/JSON
        unfollow = self.client.post(url, {'action': 'unfollow'}, HTTP_ACCEPT='application/json')
        self.assertEqual(unfollow.status_code, 200)
        self.assertFalse(unfollow.json()['following'])
        self.assertEqual(unfollow.json()['followers_count'], before)
        self.assertFalse(unfollow.json()['prompt_push'])
        self.assertFalse(LocationFollower.objects.filter(
            user_profile=self.data.newcomer, location=self.data.negozio,
        ).exists())

    def test_login_from_follow_link_completes_follow_without_second_click(self):
        loc_url = reverse('location-detail', args=[self.data.negozio.slug])
        next_follow = f'{loc_url}?follow=1'
        login_url = reverse('login', query={'next': next_follow})

        # Login page explains the follow intent clearly
        get_login = self.client.get(login_url)
        self.assertContains(get_login, self.data.negozio.name)

        # Signup page also explains the follow intent when switching from login
        signup_url = reverse('signup', query={'next': next_follow})
        self.assertContains(self.client.get(signup_url), self.data.negozio.name)

        # Submitting login completes the follow, arms push prompt, and redirects to clean URL
        post_login = self.client.post(login_url, {
            'username': email_for('newcomer'),
            'password': PASSWORD,
            'next': next_follow,
        })
        self.assertTrue(self.client.session.get('prompt_push'))
        self.assertRedirects(post_login, loc_url)
        self.assertTrue(LocationFollower.objects.filter(
            user_profile=self.data.newcomer, location=self.data.negozio,
        ).exists())

    def test_oauth_session_next_completes_follow_on_user_logged_in(self):
        loc_url = reverse('location-detail', args=[self.data.circolo.slug])
        request = RequestFactory().get('/complete/google-oauth2/')
        request.session = {'next': f'{loc_url}?follow=1'}
        user_logged_in.send(sender=type(self.data.newcomer.user), request=request, user=self.data.newcomer.user)

        self.assertTrue(LocationFollower.objects.filter(
            user_profile=self.data.newcomer, location=self.data.circolo,
        ).exists())
        self.assertTrue(request.session.get('prompt_push'))

    def test_direct_get_follow_query_never_mutates_and_external_next_is_ignored(self):
        self.client.force_login(self.data.newcomer.user)
        loc_url = reverse('location-detail', args=[self.data.negozio.slug])
        self.client.get(f'{loc_url}?follow=1')
        self.assertFalse(LocationFollower.objects.filter(
            user_profile=self.data.newcomer, location=self.data.negozio,
        ).exists())

        # Untrusted external next URL is rejected
        bad_request = RequestFactory().get('/accounts/login/', {'next': f'https://evil.example{loc_url}?follow=1'})
        bad_request.session = {}
        self.assertIsNone(complete_follow_intent(bad_request, self.data.newcomer.user))
        self.assertFalse(LocationFollower.objects.filter(
            user_profile=self.data.newcomer, location=self.data.negozio,
        ).exists())
