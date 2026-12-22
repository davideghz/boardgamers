import datetime
import json

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from social_django.models import UserSocialAuth

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import Event, EventDate, EventParticipant, Location, Member, Membership, Player, UserProfile
from webapp.services.telegram import miniapp_link
from webapp.services.ui_personas import email_for, seed_ui_personas
from webapp.tests.test_telegram_miniapp import BOT_TOKEN, build_init_data
from webapp.tests.test_telegram_miniapp_bootstrap import make_table

TELEGRAM_ID = 42


@override_settings(TELEGRAM_BOT_TOKEN=BOT_TOKEN, TELEGRAM_BOT_USERNAME='board_gamers_bot',
                   TELEGRAM_MINIAPP_SHORT_NAME='join')
class MiniAppEventTest(TestCase):
    def setUp(self):
        self.profile = UserProfileFactory()
        self.location = LocationFactory(creator=UserProfileFactory())
        UserSocialAuth.objects.create(user=self.profile.user, provider='telegram', uid=str(TELEGRAM_ID))

    def make_event(self, *days_ahead, **kwargs):
        event = Event.objects.create(**{
            'name': 'Game Night', 'organizer_location': self.location, 'status': Event.PUBLISHED, **kwargs})
        for days in days_ahead or (7,):
            EventDate.objects.create(
                event=event, date=timezone.localdate() + datetime.timedelta(days=days),
                opening_time=datetime.time(21, 0), closing_time=datetime.time(23, 30))
        return event

    def headers(self, start_param=None):
        return {'X-Telegram-Init-Data': build_init_data(
            telegram_id=TELEGRAM_ID, start_param=start_param or self.location.slug)}

    def bootstrap(self, start_param=None):
        return self.client.get(reverse('telegram-miniapp-bootstrap'), headers=self.headers(start_param)).json()

    def listed(self):
        return self.bootstrap()['events']

    def detail(self, event):
        return self.client.get(reverse('telegram-miniapp-event', args=[event.slug]), headers=self.headers())

    def post(self, name, event, payload=None):
        return self.client.post(
            reverse(name, args=[event.slug]), data=json.dumps(payload or {}),
            content_type='application/json', headers=self.headers())

    def attend(self, event, *days):
        return self.post('telegram-miniapp-event-attend', event, {'days': [day.pk for day in days]})

    def leave(self, event):
        return self.post('telegram-miniapp-event-leave', event)

    def unlink(self):
        UserSocialAuth.objects.all().delete()

    # ── The list ──────────────────────────────────────────────────────────

    def test_the_locations_events_are_listed(self):
        elsewhere = LocationFactory(creator=UserProfileFactory())
        self.make_event(name='Organizzato')
        self.make_event(name='Ospitato', organizer_location=elsewhere, venue_location=self.location)
        self.make_event(name='Altrove', organizer_location=elsewhere)
        self.make_event(name='Bozza', status=Event.DRAFT)
        self.make_event(-3, name='Passato')

        self.assertEqual({e['name'] for e in self.listed()}, {'Organizzato', 'Ospitato'})

    def test_an_event_is_on_its_next_day(self):
        self.make_event(-1, 3, 4)

        event, = self.listed()

        self.assertEqual(event['date'], (timezone.localdate() + datetime.timedelta(days=3)).isoformat())
        self.assertEqual((event['time_label'], event['end_time_label']), ('21:00', '23:30'))

    def test_hours_may_be_missing(self):
        event = self.make_event()
        event.dates.update(opening_time=None, closing_time=None)

        listed, = self.listed()

        self.assertEqual((listed['time_label'], listed['end_time_label']), ('', ''))

    def test_its_tables_and_free_seats_are_counted(self):
        event = self.make_event()
        make_table(event=event, author=self.profile, max_players=4)
        make_table(event=event, author=self.profile, max_players=2, external_players=3)

        listed, = self.listed()

        self.assertEqual((listed['tables_count'], listed['seats_available']), (2, 4))

    def test_seats_are_not_counted_with_an_unlimited_table(self):
        event = self.make_event()
        make_table(event=event, author=self.profile, max_players=4)
        make_table(event=event, author=self.profile, unlimited_seats=True)

        self.assertIsNone(self.listed()[0]['seats_available'])

    def test_participants_are_told_only_where_the_event_shows_them(self):
        event = self.make_event()
        self.attend(event, *event.dates.all())
        self.assertEqual(self.listed()[0]['participants_count'], 1)

        Event.objects.filter(pk=event.pk).update(show_participants=False)

        self.assertEqual(self.listed()[0]['participants_count'], 0)
        self.assertEqual(self.detail(event).json()['event']['participants_count'], 0)

    def test_listing_more_tables_costs_no_more_queries(self):
        event = self.make_event()
        make_table(event=event, author=self.profile)
        with self.assertNumQueries(self.count_queries()):
            self.bootstrap()
        for _ in range(3):
            make_table(event=event, author=self.profile)
        with self.assertNumQueries(self.queries):
            self.bootstrap()

    def count_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as queries:
            self.bootstrap()
        self.queries = len(queries)
        return self.queries

    # ── What «Partecipa» offers ───────────────────────────────────────────

    def action(self, **kwargs):
        return self.listed()[0]['action']

    def test_one_day_is_joined_and_left_from_the_card(self):
        event = self.make_event()
        self.assertEqual(self.action(), 'attend')

        self.attend(event, *event.dates.all())

        self.assertEqual(self.action(), 'leave')
        self.assertTrue(self.listed()[0]['is_attending'])

    def test_more_days_are_chosen_on_its_page(self):
        event = self.make_event(3, 4)
        self.assertEqual(self.action(), 'choose')

        first, _second = event.dates.order_by('date')
        body = self.attend(event, first).json()['event']

        self.assertEqual(body['action'], 'choose')
        self.assertEqual([day['selected'] for day in body['days']], [True, False])

    def test_a_seat_at_its_table_is_attending_with_nothing_to_cancel(self):
        event = self.make_event()
        table = make_table(event=event, author=UserProfileFactory())
        response = self.client.post(
            reverse('telegram-miniapp-join', args=[table.slug]), headers=self.headers())
        self.assertEqual(response.status_code, 200)

        listed, = self.listed()
        self.assertEqual((listed['action'], listed['is_attending']), ('held', True))

        body = self.leave(event).json()
        self.assertEqual([w['code'] for w in body['warnings']], ['held'])
        self.assertTrue(body['event']['is_attending'])

    def test_tables_for_the_members_offer_no_seat_to_the_others(self):
        """The event is open to anyone, its tables are not: each says so, where it is listed and on its
        page; the same for the location's own tables."""
        event = self.make_event(table_join_permission=Location.PERM_MEMBERS_ONLY)
        table = make_table(event=event, author=UserProfileFactory())
        own = make_table(location=self.location, author=UserProfileFactory())

        def notes(table):
            page = self.client.get(reverse('telegram-miniapp-detail', args=[table.slug]), headers=self.headers())
            listed = self.detail(event).json()['event'] if table.event_id else self.bootstrap()
            return [listed['tables'][0]['members_note'], page.json()['table']['members_note']]

        self.assertEqual(self.action(), 'attend')
        self.assertTrue(all(self.location.name in note for note in notes(table)))
        self.assertEqual(notes(own), ['', ''])
        refused = self.client.post(reverse('telegram-miniapp-join', args=[table.slug]), headers=self.headers())
        self.assertEqual(refused.json()['error'], 'members_only')

        Location.objects.filter(pk=self.location.pk).update(table_join_permission=Location.PERM_MEMBERS_ONLY)
        self.assertTrue(all(self.location.name in note for note in notes(own)))

        # The table staff joins, member or not; a member does everywhere
        event.allowed_table_creators.add(self.profile)
        self.assertEqual(notes(table), ['', ''])
        event.allowed_table_creators.clear()
        member = Member.objects.create(
            location=self.location, user_profile=self.profile, first_name='A', last_name='B')
        Membership.objects.create(member=member, status=Membership.ACTIVE)
        self.assertEqual(notes(table) + notes(own), [''] * 4)

    def test_members_only(self):
        self.location.event_join_permission = Location.PERM_MEMBERS_ONLY
        self.location.save()
        event = self.make_event()
        listed, = self.listed()
        self.assertEqual(listed['action'], 'members')
        self.assertIn(self.location.name, listed['members_note'])
        self.assertEqual(self.attend(event, *event.dates.all()).json()['error'], 'members_only')
        self.assertFalse(event.participants.exists())

        member = Member.objects.create(
            location=self.location, user_profile=self.profile, first_name='A', last_name='B')
        Membership.objects.create(member=member, status=Membership.ACTIVE)

        self.assertEqual(self.action(), 'attend')
        self.assertEqual(self.attend(event, *event.dates.all()).status_code, 200)

    def test_an_event_that_only_informs_offers_nothing(self):
        event = self.make_event(participation_enabled=False)

        self.assertIsNone(self.action())
        self.assertEqual(self.attend(event, *event.dates.all()).json()['error'], 'participation_off')

    def test_without_an_account_it_is_read_only(self):
        event = self.make_event()
        self.unlink()

        self.assertIsNone(self.action())
        self.assertEqual(self.detail(event).status_code, 200)
        response = self.attend(event, *event.dates.all())
        self.assertEqual((response.status_code, response.json()['error']), (403, 'not_linked'))

    def test_an_event_without_an_organizer_has_no_days(self):
        event = self.make_event(organizer_location=None, venue_location=self.location)
        self.assertEqual(self.action(), 'attend')

        self.assertEqual(self.attend(event).status_code, 200)
        self.assertEqual(self.action(), 'leave')
        self.assertEqual(self.leave(event).status_code, 200)
        self.assertFalse(event.participants.exists())

    # ── Attending ─────────────────────────────────────────────────────────

    def test_attend_and_leave(self):
        event = self.make_event()

        body = self.attend(event, *event.dates.all()).json()
        self.assertTrue(body['event']['is_attending'])
        self.assertEqual(body['event']['participants_count'], 1)

        body = self.leave(event).json()
        self.assertFalse(body['event']['is_attending'])
        self.assertFalse(EventParticipant.objects.filter(event=event).exists())

    def test_an_unverified_email_is_refused(self):
        event = self.make_event()
        self.profile.is_email_verified = False
        self.profile.save()

        response = self.attend(event, *event.dates.all())

        self.assertEqual((response.status_code, response.json()['error']), (409, 'email_not_verified'))
        self.assertTrue(response.json()['detail'])

    def test_wrong_days_are_refused(self):
        event = self.make_event(3, 4)
        other = self.make_event(name='Altro')

        self.assertEqual(self.attend(event).json()['error'], 'invalid_days')
        self.assertEqual(self.attend(event, *other.dates.all()).json()['error'], 'invalid_days')
        for payload in ({'days': 'x'}, [1]):
            response = self.client.post(
                reverse('telegram-miniapp-event-attend', args=[event.slug]), data=json.dumps(payload),
                content_type='application/json', headers=self.headers())
            self.assertEqual(response.status_code, 400)

    def test_attending_without_days_never_cancels(self):
        """On the site unticking every day leaves; here leaving has an endpoint of its own."""
        for days in ((3,), (3, 4)):
            with self.subTest(days=days):
                event = self.make_event(*days, name=f'Evento {days}')
                self.attend(event, *event.dates.all())

                response = self.attend(event)

                self.assertEqual((response.status_code, response.json()['error']), (409, 'invalid_days'))
                self.assertTrue(response.json()['detail'])
                self.assertTrue(event.participants.filter(user_profile=self.profile).exists())

    def test_a_concluded_event(self):
        event = self.make_event(-3)

        body = self.detail(event).json()['event']
        self.assertTrue(body['is_concluded'])
        self.assertIsNone(body['action'])
        self.assertEqual(self.attend(event, *event.dates.all()).json()['error'], 'event_concluded')

    def test_unpublished_and_unknown_events_are_unreachable(self):
        event = self.make_event(status=Event.DRAFT, creator=self.profile)

        self.assertEqual(self.detail(event).status_code, 404)
        self.assertEqual(self.attend(event).status_code, 404)

    def test_init_data_is_required(self):
        event = self.make_event()

        self.assertEqual(
            self.client.get(reverse('telegram-miniapp-event', args=[event.slug])).status_code, 401)
        self.assertEqual(
            self.client.post(reverse('telegram-miniapp-event-attend', args=[event.slug])).status_code, 401)

    # ── Its page ──────────────────────────────────────────────────────────

    def test_its_page_lists_its_tables_by_date(self):
        event = self.make_event(3, 4, description='**Ciao** <script>x</script>')
        make_table(event=event, author=self.profile, title='Dopo', days_ahead=4)
        mine = make_table(event=event, author=self.profile, title='Prima', days_ahead=3)
        Player.objects.create(table=mine, user_profile=self.profile)

        body = self.detail(event).json()['event']

        self.assertEqual([(t['title'], t['is_joined']) for t in body['tables']], [('Prima', True), ('Dopo', False)])
        self.assertIn('<strong>Ciao</strong>', body['description_html'])
        self.assertNotIn('<script>', body['description_html'])
        self.assertEqual([bool(day['locked_by']) for day in body['days']], [True, False])

    def test_tables_that_cannot_be_booked_are_not_there(self):
        event = self.make_event(table_booking_enabled=False)
        table = make_table(event=event, author=self.profile)

        self.assertEqual(self.detail(event).json()['event']['tables'], [])
        response = self.client.get(reverse('telegram-miniapp-detail', args=[table.slug]), headers=self.headers())
        self.assertEqual(response.status_code, 404)

    # ── Links to an event ─────────────────────────────────────────────────

    def test_a_link_to_an_event_names_it(self):
        event = self.make_event()
        link = miniapp_link(self.location, event)
        self.assertTrue(link.endswith(f'?startapp={self.location.slug}__{event.slug}'))

        body = self.bootstrap(link.partition('startapp=')[2])

        self.assertEqual(body['location']['slug'], self.location.slug)
        self.assertEqual(body['open_event'], event.slug)

    def test_a_link_to_the_location_opens_no_event(self):
        self.assertEqual(self.bootstrap()['open_event'], '')


@override_settings(TELEGRAM_BOT_TOKEN=BOT_TOKEN)
class MiniAppEventPersonasTest(TestCase):
    """What «Partecipa» offers each persona at the Associazione's members-only evenings."""

    @classmethod
    def setUpTestData(cls):
        seed_ui_personas()

    def test_members_only_evenings(self):
        event = Event.objects.get(slug='serata-demo')
        for persona, action in (('member', 'choose'), ('manager', 'choose'), ('newcomer', 'members'), (None, 'members')):
            with self.subTest(persona=persona):
                UserSocialAuth.objects.all().delete()
                if persona:
                    user = UserProfile.objects.get(user__username=email_for(persona)).user
                    UserSocialAuth.objects.create(user=user, provider='telegram', uid=str(TELEGRAM_ID))
                response = self.client.get(
                    reverse('telegram-miniapp-event', args=[event.slug]),
                    headers={'X-Telegram-Init-Data': build_init_data(telegram_id=TELEGRAM_ID)})
                self.assertEqual(response.json()['event']['action'], action)
