from datetime import date, time, timedelta
from decimal import Decimal

from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import LocationFactory, SuperUserProfileFactory, UserProfileFactory
from webapp.models import Event, EventDate, Festival, FestivalDate, FestivalLinkRequest
from webapp.services.manager_todo import FESTIVAL_INVITATIONS, manager_todo
from webapp.services.festivals import ACCEPT, decide_link_request, linkable_festivals, request_or_link, set_festival
from webapp.services.profile_merge import merge_accounts
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


class FestivalLinkingTest(TestCase):
    """Bidirectional consent, search pickers, manager todo and guided initiative creation."""

    @classmethod
    def setUpTestData(cls):
        cls.festival_mgr, cls.club_mgr, cls.outsider = [UserProfileFactory() for _ in range(3)]
        cls.club = LocationFactory(creator=cls.club_mgr, name='Club Nord', city='Milano')
        cls.festival = Festival.objects.create(
            name='Play Expo',
            description='Tre giorni di gioco',
            venue_name='Fiera Nord',
            address='Via Fiera 10',
            city='Milano',
            latitude=Decimal('45.46420000'),
            longitude=Decimal('9.19000000'),
            status=Event.PUBLISHED,
        )
        cls.festival.managers.add(cls.festival_mgr)
        cls.day1 = date(2030, 6, 1)
        cls.day2 = date(2030, 6, 2)
        cls.mdate1 = FestivalDate.objects.create(
            festival=cls.festival, date=cls.day1, opening_time=time(9, 30), closing_time=time(19, 0),
        )
        cls.mdate2 = FestivalDate.objects.create(
            festival=cls.festival, date=cls.day2, opening_time=time(10, 0), closing_time=time(18, 0),
        )
        cls.event = Event.objects.create(
            name='Area GdR Club Nord',
            organizer_location=cls.club,
            venue_location=cls.club,
            status=Event.PUBLISHED,
        )
        EventDate.objects.create(event=cls.event, date=cls.day1)

    def test_set_festival_blocks_unilateral_linking(self):
        with self.assertRaises(PermissionDenied):
            set_festival(self.event, self.festival, self.festival_mgr.user)
        self.event.refresh_from_db()
        self.assertIsNone(self.event.festival_id)

    def test_invitation_flow_from_festival_and_accept_from_location_page(self):
        # Festival manager sends an invitation.
        self.client.force_login(self.festival_mgr.user)
        link_url = reverse('festival-link', args=[self.festival.slug])
        self.client.post(link_url, {'event': self.event.pk})
        inv = FestivalLinkRequest.objects.get(
            festival=self.festival, event=self.event, initiated_by=FestivalLinkRequest.FESTIVAL,
        )
        self.assertIsNone(Event.objects.get(pk=self.event.pk).festival_id)

        # Duplicate invitation is a safe no-op.
        self.client.post(link_url, {'event': self.event.pk})
        self.assertEqual(FestivalLinkRequest.objects.count(), 1)

        # Shows up in manager_todo for the organizing location and on the invitations page.
        todo = {item.key: item for item in manager_todo({self.club.pk})}
        self.assertEqual(todo[FESTIVAL_INVITATIONS].count, 1)
        invitations_url = reverse('location-festival-invitations', args=[self.club.slug])
        self.assertEqual(todo[FESTIVAL_INVITATIONS].url, invitations_url)

        # Outsider cannot view or decide.
        self.client.force_login(self.outsider.user)
        self.assertEqual(self.client.get(invitations_url).status_code, 403)
        decision_url = reverse('location-festival-invitation-decision', args=[self.club.slug, inv.pk])
        self.assertEqual(self.client.post(decision_url, {'action': 'accept'}).status_code, 403)

        # Club manager sees the invitation on both pages and accepts it.
        self.client.force_login(self.club_mgr.user)
        self.assertContains(self.client.get(invitations_url), self.festival.name)
        self.assertContains(self.client.get(reverse('event-manage-festival', args=[self.event.slug])), self.festival.name)
        # Accepted, on to the event now in the festival.
        self.assertRedirects(self.client.post(decision_url, {'action': 'accept'}),
                             reverse('event-manage-festival', args=[self.event.slug]))

        self.event.refresh_from_db()
        self.assertEqual(self.event.festival_id, self.festival.pk)
        self.assertFalse(FestivalLinkRequest.objects.exists())
        self.assertNotIn(FESTIVAL_INVITATIONS, {item.key for item in manager_todo({self.club.pk})})

    def test_invitation_withdraw_and_decline(self):
        self.client.force_login(self.festival_mgr.user)
        self.client.post(reverse('festival-link', args=[self.festival.slug]), {'event': self.event.pk})
        inv = FestivalLinkRequest.objects.get()
        # Festival manager withdraws.
        self.client.post(
            reverse('festival-link-request-decision', args=[self.festival.slug, inv.pk]),
            {'action': 'withdraw'},
        )
        self.assertFalse(FestivalLinkRequest.objects.exists())

        # Invite again, then club manager declines from event manage.
        self.client.post(reverse('festival-link', args=[self.festival.slug]), {'event': self.event.pk})
        inv = FestivalLinkRequest.objects.get()
        self.client.force_login(self.club_mgr.user)
        self.client.post(
            reverse('event-festival-request-decision', args=[self.event.slug, inv.pk]),
            {'action': 'decline'},
        )
        self.assertFalse(FestivalLinkRequest.objects.exists())
        self.event.refresh_from_db()
        self.assertIsNone(self.event.festival_id)

    def test_event_request_flow_works_for_draft_events_and_clears_other_requests(self):
        draft = Event.objects.create(name='Bozza in fiera', organizer_location=self.club, status=Event.DRAFT)
        EventDate.objects.create(event=draft, date=self.day1)

        # Club manager requests to join the festival.
        self.client.force_login(self.club_mgr.user)
        request_url = reverse('event-festival-request', args=[draft.slug])
        self.assertRedirects(
            self.client.post(request_url, {'festival': self.festival.pk}),
            reverse('event-manage-festival', args=[draft.slug]),
        )
        req = FestivalLinkRequest.objects.get(
            festival=self.festival, event=draft, initiated_by=FestivalLinkRequest.EVENT,
        )

        # Festival manager sees the todo_card on manage_index and the request on manage_events.
        self.client.force_login(self.festival_mgr.user)
        manage_index = self.client.get(reverse('festival-manage', args=[self.festival.slug]))
        self.assertEqual(manage_index.context['incoming_request_count'], 1)
        manage_events = self.client.get(reverse('festival-manage-events', args=[self.festival.slug]))
        self.assertContains(manage_events, draft.name)

        # Festival manager accepts -> draft event is now linked (still hidden publicly until published).
        self.client.post(
            reverse('festival-link-request-decision', args=[self.festival.slug, req.pk]),
            {'action': 'accept'},
        )
        draft.refresh_from_db()
        self.assertEqual(draft.festival_id, self.festival.pk)
        self.assertFalse(FestivalLinkRequest.objects.exists())
        self.assertNotContains(self.client.get(reverse('festival-initiatives', args=[self.festival.slug])), draft.name)

    def test_cross_handshake_links_immediately(self):
        # Festival invites event.
        self.client.force_login(self.festival_mgr.user)
        self.client.post(reverse('festival-link', args=[self.festival.slug]), {'event': self.event.pk})
        self.assertTrue(FestivalLinkRequest.objects.exists())
        # Club manager requests the same festival -> resolves immediately into a link.
        self.client.force_login(self.club_mgr.user)
        self.client.post(reverse('event-festival-request', args=[self.event.slug]), {'festival': self.festival.pk})
        self.event.refresh_from_db()
        self.assertEqual(self.event.festival_id, self.festival.pk)
        self.assertFalse(FestivalLinkRequest.objects.exists())

    def test_search_pickers_enforce_permissions_and_filter_results(self):
        linkable_url = reverse('festival-linkable-search', args=[self.festival.slug])
        festival_search_url = reverse('event-linkable-festival-search', args=[self.event.slug])

        # Anonymous / unauthorized gets 403.
        self.assertEqual(self.client.get(linkable_url, {'suggested': '1'}).status_code, 403)
        self.assertEqual(self.client.get(festival_search_url, {'suggested': '1'}).status_code, 403)
        self.client.force_login(self.outsider.user)
        self.assertEqual(self.client.get(festival_search_url, {'suggested': '1'}).status_code, 403)
        self.client.force_login(self.club_mgr.user)
        self.assertEqual(self.client.get(linkable_url, {'suggested': '1'}).status_code, 403)

        # The event's manager finds the festivals with all its days first; the others to come
        # follow and can't be picked, saying which days they lack; those over not at all.
        elsewhere = Festival.objects.create(name='Play Altrove', status=Event.PUBLISHED)
        FestivalDate.objects.create(festival=elsewhere, date=self.day2)
        over = Festival.objects.create(name='Play Passato', status=Event.PUBLISHED)
        FestivalDate.objects.create(festival=over, date=date(2020, 6, 1))
        others_draft = Festival.objects.create(name='Play Bozza', status=Event.DRAFT)
        FestivalDate.objects.create(festival=others_draft, date=self.day1)
        results = self.client.get(festival_search_url, {'q': 'Play'}).json()['results']
        self.assertEqual([item['id'] for item in results], [self.festival.pk, elsewhere.pk])
        self.assertNotIn('disabled', results[0])
        self.assertTrue(results[1]['disabled'])
        self.assertEqual(results[1]['note'], italian('Days not in the calendar: %(dates)s') % {'dates': '1 giu'})
        suggested = self.client.get(festival_search_url, {'suggested': '1'}).json()['results']
        self.assertEqual([item['id'] for item in suggested], [self.festival.pk, elsewhere.pk])
        self.assertEqual(suggested[0]['subtitle'], f'Fiera Nord · {self.festival.schedule_label}')
        # It can't be asked anyway
        self.client.post(reverse('event-festival-request', args=[self.event.slug]), {'festival': elsewhere.pk})
        self.assertFalse(FestivalLinkRequest.objects.filter(festival=elsewhere).exists())
        self.assertRegex(self.festival.schedule_label, r'^1 \w+ – 2 \w+ 2030$')

        # Festival manager searches linkable events by name or location.
        self.client.force_login(self.festival_mgr.user)
        results = self.client.get(linkable_url, {'q': 'Club Nord'}).json()['results']
        self.assertEqual([item['id'] for item in results], [self.event.pk])
        self.assertNotIn('disabled', results[0])
        # One with a day outside the calendar comes last and can't be picked; one over is no suggestion
        outside = Event.objects.create(name='Club Nord Estate', organizer_location=self.club, status=Event.PUBLISHED)
        EventDate.objects.create(event=outside, date=date(2030, 7, 1))
        past = Event.objects.create(name='Club Nord Ieri', organizer_location=self.club, status=Event.PUBLISHED)
        EventDate.objects.create(event=past, date=date(2020, 7, 1))
        results = self.client.get(linkable_url, {'q': 'Club Nord'}).json()['results']
        self.assertEqual([item['id'] for item in results], [self.event.pk, outside.pk, past.pk])
        self.assertTrue(results[1]['disabled'])
        self.assertIn('note', results[1])
        suggested = self.client.get(linkable_url, {'suggested': '1'}).json()['results']
        self.assertEqual([item['id'] for item in suggested], [self.event.pk, outside.pk])
        outside.delete()
        past.delete()

        # Once invited, the event is excluded from linkable suggestions.
        self.client.post(reverse('festival-link', args=[self.festival.slug]), {'event': self.event.pk})
        results = self.client.get(linkable_url, {'q': 'Club Nord'}).json()['results']
        self.assertEqual(results, [])

    def test_create_initiative_copies_venue_and_dates_and_requests_link(self):
        url = reverse('festival-create-initiative', args=[self.festival.slug])
        # Outsider without managed locations gets 403.
        self.client.force_login(self.outsider.user)
        self.assertEqual(self.client.get(url).status_code, 403)

        # Club manager creates an initiative for Play Expo.
        self.client.force_login(self.club_mgr.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['single_location'], self.club)

        post = self.client.post(url, {
            'name': 'Stand Club Nord',
            'description': 'Tavoli dimostrativi per tutto il weekend',
            'dates': [self.mdate1.pk, self.mdate2.pk],
        })
        created = Event.objects.get(name='Stand Club Nord')
        self.assertRedirects(post, reverse('event-manage', args=[created.slug]))
        self.assertEqual(created.organizer_location, self.club)
        self.assertEqual(created.status, Event.DRAFT)
        self.assertEqual(created.layout_mode, Event.LayoutMode.EVENT)
        self.assertEqual(created.catalog_mode, '')
        self.assertIsNone(created.venue_location)
        self.assertEqual(created.venue_name, 'Fiera Nord')
        self.assertEqual(created.address, 'Via Fiera 10')
        self.assertEqual(created.city, 'Milano')
        self.assertAlmostEqual(created.point.y, 45.4642, places=4)
        self.assertAlmostEqual(created.point.x, 9.19, places=4)
        self.assertEqual(
            list(created.dates.values_list('date', 'opening_time', 'closing_time')),
            [(self.day1, time(9, 30), time(19, 0)), (self.day2, time(10, 0), time(18, 0))],
        )
        # Different organizers -> pending request created, not linked yet.
        self.assertIsNone(created.festival_id)
        self.assertTrue(FestivalLinkRequest.objects.filter(
            festival=self.festival, event=created, initiated_by=FestivalLinkRequest.EVENT,
        ).exists())

    def test_create_initiative_says_which_days_have_no_hours(self):
        url = reverse('festival-create-initiative', args=[self.festival.slug])
        self.client.force_login(self.club_mgr.user)
        response = self.client.get(url)
        self.assertFalse(response.context['days_without_hours'])
        self.assertNotContains(response, italian('Hours to be set'))
        # A festival published before its hours were required
        FestivalDate.objects.filter(pk=self.mdate2.pk).update(closing_time=None)
        response = self.client.get(url)
        self.assertTrue(response.context['days_without_hours'])
        self.assertContains(response, italian('Hours to be set'), count=1)
        self.assertContains(response, '09:30–19:00')

    def test_create_initiative_links_immediately_when_user_manages_both_and_copies_registered_venue(self):
        host_venue = LocationFactory(name='Palazzetto Ludico')
        own_club = LocationFactory(creator=self.festival_mgr, name='Club Organizzatore')
        festival = Festival.objects.create(
            name='Festival Interno', description='Weekend', venue_location=host_venue, status=Event.PUBLISHED,
        )
        festival.managers.add(self.festival_mgr)
        day = FestivalDate.objects.create(festival=festival, date=self.day1)

        self.client.force_login(self.festival_mgr.user)
        url = reverse('festival-create-initiative', args=[festival.slug])
        self.client.post(url, {
            'organizer_location': own_club.pk,
            'name': 'Area Principale',
            'description': 'Giochi per tutti',
            'dates': [day.pk],
        })
        created = Event.objects.get(name='Area Principale')
        self.assertEqual(created.festival, festival)
        self.assertEqual(created.venue_location, host_venue)
        self.assertFalse(FestivalLinkRequest.objects.filter(event=created).exists())

    def test_wrong_answers_are_refused(self):
        self.client.force_login(self.festival_mgr.user)
        self.client.post(reverse('festival-link', args=[self.festival.slug]), {'event': self.event.pk})
        invitation = FestivalLinkRequest.objects.get()
        # The festival cannot accept its own invitation, nor the event's managers withdraw it.
        decision = reverse('festival-link-request-decision', args=[self.festival.slug, invitation.pk])
        self.assertEqual(self.client.post(decision, {'action': 'accept'}).status_code, 400)
        self.client.force_login(self.club_mgr.user)
        decision = reverse('event-festival-request-decision', args=[self.event.slug, invitation.pk])
        self.assertEqual(self.client.post(decision, {'action': 'withdraw'}).status_code, 400)
        self.assertEqual(self.client.post(decision, {'action': 'bogus'}).status_code, 400)
        with self.assertRaises(PermissionDenied):
            decide_link_request(invitation, self.outsider.user, ACCEPT, side=FestivalLinkRequest.EVENT)
        self.assertTrue(FestivalLinkRequest.objects.exists())

    def test_an_event_out_of_play_cannot_be_linked_by_accepting(self):
        """Cancelled or blocked from the admin's list (no cancel_event: the requests stay), the
        event is linked by neither answer: the invitation it got, the request it sent."""
        answers = ((FestivalLinkRequest.FESTIVAL, self.club_mgr, FestivalLinkRequest.EVENT),
                   (FestivalLinkRequest.EVENT, self.festival_mgr, FestivalLinkRequest.FESTIVAL))
        for status in (Event.CANCELLED, Event.BLOCKED):
            for initiated_by, answerer, side in answers:
                with self.subTest(status=status, initiated_by=initiated_by):
                    Event.objects.filter(pk=self.event.pk).update(status=status, festival=None)
                    link_request = FestivalLinkRequest.objects.create(
                        festival=self.festival, event=self.event, initiated_by=initiated_by)
                    with self.assertRaises(ValidationError):
                        decide_link_request(link_request, answerer.user, ACCEPT, side=side)
                    self.event.refresh_from_db()
                    self.assertIsNone(self.event.festival_id)
                    FestivalLinkRequest.objects.all().delete()

    def test_a_cancelled_festival_is_linked_by_nobody(self):
        """Not even by who manages both sides, as a superuser does (one an admin blocked stays open
        to its managers, test_create_initiative_for_a_blocked_festival_does_not_fail)."""
        admin = SuperUserProfileFactory()
        for status in (Event.CANCELLED,):
            with self.subTest(status=status):
                Festival.objects.filter(pk=self.festival.pk).update(status=status)
                Event.objects.filter(pk=self.event.pk).update(festival=None)
                FestivalLinkRequest.objects.all().delete()
                invitation = FestivalLinkRequest.objects.create(
                    festival=self.festival, event=self.event, initiated_by=FestivalLinkRequest.FESTIVAL)
                with self.assertRaises(ValidationError):
                    decide_link_request(invitation, admin.user, ACCEPT, side=FestivalLinkRequest.EVENT)
                invitation.delete()
                for initiated_by in (FestivalLinkRequest.FESTIVAL, FestivalLinkRequest.EVENT):
                    with self.assertRaises(ValidationError):
                        request_or_link(self.event, self.festival, admin.user, initiated_by=initiated_by)
                self.event.refresh_from_db()
                self.assertIsNone(self.event.festival_id)

    def test_invitations_nobody_can_accept_leave_the_lists(self):
        self.client.force_login(self.festival_mgr.user)
        self.client.post(reverse('festival-link', args=[self.festival.slug]), {'event': self.event.pk})
        invitations_url = reverse('location-festival-invitations', args=[self.club.slug])
        self.client.force_login(self.club_mgr.user)
        self.assertContains(self.client.get(invitations_url), self.festival.name)
        # Hidden by an admin: no more a to-do, nor on the pages
        Festival.objects.filter(pk=self.festival.pk).update(status=Event.BLOCKED)
        self.assertNotIn(FESTIVAL_INVITATIONS, {item.key for item in manager_todo({self.club.pk})})
        self.assertNotContains(self.client.get(invitations_url), self.festival.name)
        self.assertNotContains(self.client.get(reverse('event-manage-festival', args=[self.event.slug])), self.festival.name)
        # Over: neither, once its days are past
        Festival.objects.filter(pk=self.festival.pk).update(status=Event.PUBLISHED)
        later = date(2030, 6, 3)
        self.assertEqual(FestivalLinkRequest.objects.awaiting_answer(today=later).count(), 0)
        self.assertEqual(FestivalLinkRequest.objects.awaiting_answer().count(), 1)

    def test_link_to_a_festival_is_offered_with_a_festival_to_come(self):
        panel_url = reverse('event-manage', args=[self.event.slug])
        manage_url = reverse('event-manage-festival', args=[self.event.slug])
        request_url = reverse('event-festival-request', args=[self.event.slug])
        self.client.force_login(self.club_mgr.user)
        # The panel has only the way there, whatever the festivals to come
        panel = self.client.get(panel_url)
        self.assertContains(panel, f'href="{manage_url}"')
        self.assertNotContains(panel, request_url)
        self.assertContains(self.client.get(manage_url), request_url)
        self.assertEqual(list(linkable_festivals(self.club_mgr.user, self.event)), [self.festival])
        # A day the festival does not have: still listed, so its managers know it is there, but
        # nothing to ask, and asking anyway is refused
        EventDate.objects.create(event=self.event, date=date(2030, 7, 1))
        self.assertContains(self.client.get(manage_url), request_url)
        self.assertEqual(list(linkable_festivals(self.club_mgr.user, self.event)), [])
        self.assertEqual(self.client.post(request_url, {'festival': self.festival.pk}).status_code, 404)
        # No festival to come: nothing to ask, and the page says so
        FestivalDate.objects.filter(pk=self.mdate1.pk).update(date=date(2020, 6, 1))
        FestivalDate.objects.filter(pk=self.mdate2.pk).update(date=date(2020, 6, 2))
        response = self.client.get(manage_url)
        self.assertNotContains(response, request_url)
        self.assertContains(response, italian('No festival to come right now.'))
        self.assertContains(self.client.get(panel_url), f'href="{manage_url}"')
        # An event with no organizing location has none: neither the entry nor the page
        legacy = Event.objects.create(name='Legacy', status=Event.PUBLISHED, creator=self.club_mgr)
        self.assertNotContains(self.client.get(reverse('event-manage', args=[legacy.slug])),
                               reverse('event-manage-festival', args=[legacy.slug]))
        self.assertEqual(self.client.get(reverse('event-manage-festival', args=[legacy.slug])).status_code, 404)

    def test_counterparts_are_mailed(self):
        self.club_mgr.user.email = 'club@example.com'
        self.club_mgr.user.save(update_fields=['email'])
        self.festival_mgr.user.email = 'festival@example.com'
        self.festival_mgr.user.save(update_fields=['email'])
        self.client.force_login(self.festival_mgr.user)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('festival-link', args=[self.festival.slug]), {'event': self.event.pk})
        self.assertEqual([message.to for message in mail.outbox], [['club@example.com']])
        self.assertIn(self.festival.name, mail.outbox[0].subject)
        self.assertIn(reverse('event-manage-festival', args=[self.event.slug]), mail.outbox[0].body)

        invitation = FestivalLinkRequest.objects.get()
        self.client.force_login(self.club_mgr.user)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('event-festival-request-decision', args=[self.event.slug, invitation.pk]),
                             {'action': 'accept'})
        self.assertEqual(mail.outbox[1].to, ['festival@example.com'])
        self.assertIn(self.event.name, mail.outbox[1].body)

    def test_festival_managers_preview_a_draft_asking_to_join(self):
        draft = Event.objects.create(name='Bozza in fiera', organizer_location=self.club, status=Event.DRAFT)
        EventDate.objects.create(event=draft, date=self.day1)
        self.client.force_login(self.festival_mgr.user)
        self.assertEqual(self.client.get(draft.get_absolute_url()).status_code, 404)
        FestivalLinkRequest.objects.create(festival=self.festival, event=draft,
                                              initiated_by=FestivalLinkRequest.EVENT, created_by=self.club_mgr)
        self.assertEqual(self.client.get(draft.get_absolute_url()).status_code, 200)
        self.assertContains(self.client.get(reverse('festival-manage-events', args=[self.festival.slug])),
                            draft.get_absolute_url())
        self.client.force_login(self.outsider.user)
        self.assertEqual(self.client.get(draft.get_absolute_url()).status_code, 404)

    def test_create_initiative_offers_only_the_days_to_come(self):
        today = timezone.localdate()
        festival = Festival.objects.create(name='Festival in corso', status=Event.PUBLISHED, city='Milano')
        past = FestivalDate.objects.create(festival=festival, date=today - timedelta(days=1))
        next_day = FestivalDate.objects.create(festival=festival, date=today + timedelta(days=1))
        url = reverse('festival-create-initiative', args=[festival.slug])
        self.client.force_login(self.club_mgr.user)
        response = self.client.get(url)
        self.assertEqual(list(response.context['form'].fields['dates'].queryset), [next_day])
        response = self.client.post(url, {'name': 'Tardi', 'description': 'x', 'dates': [past.pk]})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Event.objects.filter(name='Tardi').exists())

    def test_create_initiative_for_a_blocked_festival_does_not_fail(self):
        own_club = LocationFactory(creator=self.festival_mgr, name='Club Organizzatore')
        Festival.objects.filter(pk=self.festival.pk).update(status=Event.BLOCKED)
        url = reverse('festival-create-initiative', args=[self.festival.slug])
        self.client.force_login(self.festival_mgr.user)
        response = self.client.post(url, {'organizer_location': own_club.pk, 'name': 'Area bloccata',
                                          'description': 'x', 'dates': [self.mdate1.pk]})
        created = Event.objects.get(name='Area bloccata')
        self.assertRedirects(response, reverse('event-manage', args=[created.slug]))
        self.assertEqual(created.festival_id, self.festival.pk)

    def test_an_initiative_a_cancelled_festival_cannot_take_is_not_kept(self):
        """The form says why, and neither the event nor its days remain (a savepoint, not a 500)."""
        own_club = LocationFactory(creator=self.festival_mgr, name='Club Organizzatore')
        Festival.objects.filter(pk=self.festival.pk).update(status=Event.CANCELLED)
        self.client.force_login(self.festival_mgr.user)
        response = self.client.post(reverse('festival-create-initiative', args=[self.festival.slug]), {
            'organizer_location': own_club.pk, 'name': 'Area annullata', 'description': 'x',
            'dates': [self.mdate1.pk]})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, italian('This festival is not open for requests.'))
        self.assertFalse(Event.objects.filter(name='Area annullata').exists())
        self.assertFalse(EventDate.objects.filter(event__name='Area annullata').exists())

    def test_profile_merge_transfers_link_request_creator(self):
        keeper = UserProfileFactory()
        duplicate = UserProfileFactory()
        keeper.user.set_password('local-merge-password')
        keeper.user.save(update_fields=['password'])
        req = FestivalLinkRequest.objects.create(
            festival=self.festival, event=self.event,
            initiated_by=FestivalLinkRequest.EVENT, created_by=duplicate,
        )
        merge_accounts(keeper.pk, duplicate.pk)
        req.refresh_from_db()
        self.assertEqual(req.created_by, keeper)


class FestivalLinkingPersonasTest(TestCase):
    """Verify visibility of «Propose an initiative» across UI personas (ui-change)."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.initiatives_url = reverse('festival-initiatives', args=[cls.data.festival.slug])
        cls.create_url = reverse('festival-create-initiative', args=[cls.data.festival.slug])

    def test_pending_links_by_persona(self):
        data = self.data
        invited, proposed = data.invited_event, data.proposed_event
        invitations_url = reverse('location-festival-invitations', args=[data.circolo.slug])
        manage_events = reverse('festival-manage-events', args=[data.festival.slug])
        # The manager answers for the Circolo: its to-do on the home, the page, the event's panel
        self.client.force_login(data.manager.user)
        self.assertContains(self.client.get(reverse('home')), invitations_url)
        self.assertContains(self.client.get(invitations_url), data.festival.name)
        self.assertContains(self.client.get(reverse('event-manage-festival', args=[invited.slug])),
                            reverse('event-festival-request-decision', args=[invited.slug, invited.festival_link_requests.get().pk]))
        # and waits for the organizer on the Negozio's draft
        self.assertEqual(self.client.get(manage_events).status_code, 403)
        # The organizer answers the Negozio and waits for the Circolo
        self.client.force_login(data.organizer.user)
        index = self.client.get(reverse('festival-manage', args=[data.festival.slug]))
        self.assertEqual(index.context['incoming_request_count'], 1)
        response = self.client.get(manage_events)
        self.assertContains(response, proposed.name)
        self.assertContains(response, invited.name)
        self.assertEqual(self.client.get(invitations_url).status_code, 403)
        # Nobody else sees them
        for persona in ('newcomer', 'player', 'member'):
            self.client.force_login(data.profile(persona).user)
            self.assertEqual(self.client.get(invitations_url).status_code, 403, persona)
            self.assertEqual(self.client.get(manage_events).status_code, 403, persona)

    def test_propose_initiative_visibility_by_persona(self):
        # Visitor, newcomer, player, member, organizer (no managed location) never see the CTA.
        for persona in (None, 'newcomer', 'player', 'member', 'organizer'):
            self.client.logout()
            if persona:
                self.client.force_login(self.data.profile(persona).user)
            response = self.client.get(self.initiatives_url)
            self.assertNotContains(response, self.create_url, msg_prefix=f'persona={persona}')

        # Location manager and admin see the CTA and can open the form.
        for persona in ('manager', 'admin'):
            self.client.force_login(self.data.profile(persona).user)
            response = self.client.get(self.initiatives_url)
            self.assertContains(response, self.create_url, msg_prefix=f'persona={persona}')
            self.assertEqual(self.client.get(self.create_url).status_code, 200)
