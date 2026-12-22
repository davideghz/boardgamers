"""Duplicating a location's event on new dates (services.duplication).

A copy is a draft that takes the event's details, settings, sponsors, table staff, categories, own
spaces and own game library, on days at the same distance from each chosen date; never its
participants, tables, festival or the approval of another location's spaces. Drafts notify nobody.
"""

import datetime
import re

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from webapp.factories import GameFactory, LocationFactory, UserProfileFactory
from webapp.models import (
    Event, EventDate, EventGame, EventGameTag, EventParticipant, EventTableCategory, Festival, Location, LocationFollower,
    Notification, PhysicalTable, PlayArea, Table,
)
from webapp.services.duplication import MAX_DUPLICATES, duplicate_event, duplicate_event_draft
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


def future(days):
    return timezone.localdate() + datetime.timedelta(days=days)


def make_event(location, **kwargs):
    kwargs.setdefault('venue_location', location)
    kwargs.setdefault('layout_mode', Event.LayoutMode.VENUE)
    kwargs.setdefault('catalog_mode', Event.CATALOG_LOCATION)
    return Event.objects.create(
        name=kwargs.pop('name', 'Serata giochi'), description='Si gioca', organizer_location=location,
        creator=location.creator, status=kwargs.pop('status', Event.PUBLISHED), **kwargs)


class DuplicateEventServiceTest(TestCase):
    def setUp(self):
        self.manager = UserProfileFactory()
        self.location = LocationFactory(creator=self.manager)
        self.source = make_event(
            self.location, type=Event.Type.GAME_NIGHT, cover='event-covers/cover.jpg', leaderboard_enabled=False,
            show_participants=False, comments_enabled=True, custom_button_title='Biglietti', custom_button_url='https://example.com',
            table_creation_permission=Location.PERM_MANAGERS_ONLY)
        EventDate.objects.create(event=self.source, date=future(-10), opening_time=datetime.time(20),
                                 closing_time=datetime.time(23, 30))

    def duplicate(self, dates, source=None):
        source = source or self.source
        return duplicate_event(source, duplicate_event_draft(source), dates, by=self.manager)

    def test_copies_are_drafts_with_the_details_and_settings(self):
        copies = self.duplicate([future(14), future(7)])

        self.assertEqual([copy.sorted_dates[0].date for copy in copies], [future(7), future(14)])
        for copy in copies:
            self.assertNotEqual(copy.slug, self.source.slug)
            self.assertEqual(copy.status, Event.DRAFT)
            self.assertEqual((copy.name, copy.type, copy.description), (self.source.name, Event.Type.GAME_NIGHT, 'Si gioca'))
            self.assertEqual((copy.organizer_location, copy.venue_location), (self.location, self.location))
            self.assertEqual(copy.layout_mode, Event.LayoutMode.VENUE)
            self.assertEqual(copy.catalog_mode, Event.CATALOG_LOCATION)
            self.assertEqual(copy.cover.name, 'event-covers/cover.jpg')
            self.assertFalse(copy.leaderboard_enabled)
            self.assertFalse(copy.show_participants)
            self.assertTrue(copy.comments_enabled)  # the setting, not the comments
            self.assertEqual(copy.custom_button_title, 'Biglietti')
            self.assertEqual(copy.table_creation_permission, Location.PERM_MANAGERS_ONLY)
            self.assertEqual(copy.creator, self.manager)
            day = copy.dates.get()
            self.assertEqual((day.opening_time, day.closing_time), (datetime.time(20), datetime.time(23, 30)))

    def test_each_date_is_the_first_of_the_same_days(self):
        EventDate.objects.create(event=self.source, date=future(-8), opening_time=datetime.time(10))

        copy = self.duplicate([future(30)])[0]

        self.assertEqual(list(copy.dates.values_list('date', 'opening_time')),
                         [(future(30), datetime.time(20)), (future(32), datetime.time(10))])

    def test_an_undated_event_takes_the_chosen_day(self):
        Event.objects.filter(pk=self.source.pk).update(status=Event.DRAFT)
        self.source.dates.all().delete()

        copy = self.duplicate([future(7)])[0]

        self.assertEqual(list(copy.dates.values_list('date', 'opening_time')), [(future(7), None)])

    def test_sponsors_staff_categories_spaces_and_library_are_copied(self):
        sponsor, staff = LocationFactory(creator=UserProfileFactory()), UserProfileFactory()
        self.source.sponsor_locations.add(sponsor)
        self.source.allowed_table_creators.add(staff)
        EventTableCategory.objects.create(event=self.source, name='Giochi di ruolo', order=2)
        self.source.layout_mode = Event.LayoutMode.EVENT
        self.source.save()
        hall = PlayArea.objects.create(event=self.source, name='Sala', order=1)
        PhysicalTable.objects.create(event=self.source, play_area=hall, name='Tavolo 1', is_visible=False)
        PhysicalTable.objects.create(event=self.source, name='Banco')
        tag = EventGameTag.objects.create(event=self.source, name='Novità', show_on_event_page=True)
        game = EventGame.objects.create(event=self.source, game=GameFactory())
        game.tags.add(tag)
        game.sponsor_locations.add(sponsor)

        first, second = self.duplicate([future(7), future(14)])

        for copy in (first, second):
            self.assertEqual(list(copy.sponsor_locations.all()), [sponsor])
            self.assertEqual(list(copy.allowed_table_creators.all()), [staff])
            self.assertEqual(list(copy.table_categories.values_list('name', 'order')), [('Giochi di ruolo', 2)])
            self.assertEqual(copy.layout_mode, Event.LayoutMode.EVENT)
            area = copy.play_areas.get()
            self.assertEqual((area.name, area.order), ('Sala', 1))
            self.assertEqual(set(copy.physical_tables.values_list('name', 'play_area', 'is_visible')),
                             {('Tavolo 1', area.pk, False), ('Banco', None, True)})
            copied_game = copy.games.get()
            self.assertEqual(copied_game.game_id, game.game_id)
            self.assertNotEqual(copied_game.uuid, game.uuid)
            self.assertEqual([(t.event_id, t.name) for t in copied_game.tags.all()], [(copy.pk, 'Novità')])
            self.assertEqual(list(copied_game.sponsor_locations.all()), [sponsor])
        # The source keeps its own
        self.assertEqual(self.source.play_areas.count(), 1)
        self.assertEqual(list(game.tags.all()), [tag])

    def test_participants_tables_festival_and_followers_are_left_out(self):
        festival = Festival.objects.create(name='Fiera', creator=self.manager)
        Event.objects.filter(pk=self.source.pk).update(festival=festival)
        self.source.refresh_from_db()
        EventParticipant.objects.create(event=self.source, user_profile=UserProfileFactory())
        Table.objects.create(title='Tavolo', event=self.source, date=future(-10), time=datetime.time(21))
        LocationFollower.objects.create(user_profile=UserProfileFactory(), location=self.location)
        Notification.objects.all().delete()

        copy = self.duplicate([future(7)])[0]

        self.assertIsNone(copy.festival)
        self.assertFalse(copy.participants.exists())
        self.assertFalse(copy.tables.exists())
        self.assertFalse(Notification.objects.exists())

    def test_the_spaces_of_another_location_are_asked_again(self):
        venue = LocationFactory(creator=UserProfileFactory())
        source = make_event(self.location, venue_location=venue, venue_layout_requested_from=venue,
                            venue_layout_approved=True)

        copy = self.duplicate([future(7)], source=source)[0]

        self.assertEqual(copy.venue_location, venue)
        self.assertEqual(copy.layout_mode, Event.LayoutMode.EVENT)
        self.assertIsNone(copy.venue_layout_requested_from)
        self.assertFalse(copy.venue_layout_approved)

    def test_the_cover_is_read_again_under_a_lock(self):
        draft = duplicate_event_draft(self.source)
        Event.objects.filter(pk=self.source.pk).update(cover='event-covers/new.jpg')

        with CaptureQueriesContext(connection) as queries:
            copies = duplicate_event(self.source, draft, [future(7), future(14)], by=self.manager)

        self.assertEqual({copy.cover.name for copy in copies}, {'event-covers/new.jpg'})
        self.assertTrue(any('FOR UPDATE' in query['sql'] for query in queries))

    def test_a_cover_removed_from_the_draft_is_not_restored(self):
        draft = duplicate_event_draft(self.source)
        draft.cover = ''

        self.assertFalse(duplicate_event(self.source, draft, [future(7)], by=self.manager)[0].cover)


class DuplicateEventViewTest(TestCase):
    def setUp(self):
        self.manager = UserProfileFactory()
        self.location = LocationFactory(creator=self.manager)
        self.source = make_event(self.location)
        EventDate.objects.create(event=self.source, date=future(-3), opening_time=datetime.time(20),
                                 closing_time=datetime.time(23))
        self.url = reverse('event-duplicate', args=[self.source.slug])

    def post(self, dates, **extra):
        return self.client.post(self.url, {
            'name': self.source.name, 'type': self.source.type, 'description': self.source.description,
            'dates': [d.isoformat() for d in dates], **extra})

    def copies(self):
        return Event.objects.exclude(pk=self.source.pk)

    def test_the_manager_sees_dates_and_the_summary(self):
        self.client.force_login(self.manager.user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="repeat-start"')
        self.assertContains(response, 'id="details-summary"')
        self.assertContains(response, 'id="duplicate-submit-label"')
        self.assertEqual(response.context['repeat_start'], future(4).isoformat())

    def test_the_rule_fields_never_stop_the_page_from_being_sent(self):
        """A date half typed in «Aggiungi una data», or an occurrence count out of range, made the
        browser refuse to send the page without a word: the rule's fields belong to no form, and
        the rule is posted from hidden fields the script keeps."""
        self.client.force_login(self.manager.user)
        html = self.client.get(self.url).content.decode()

        for field_id in ('repeat-start', 'repeat-count', 'extra-date'):
            tag = re.search(rf'<input\b[^>]*\bid="{field_id}"[^>]*>', html)[0]
            self.assertIn('form="duplicate-dates-rule"', tag)
            self.assertNotIn('name=', tag)
        self.assertNotIn('id="duplicate-dates-rule"', html)
        self.assertIn('name="repeat_start" id="repeat-start-value"', html)
        self.assertIn('name="repeat_count" id="repeat-count-value"', html)
        self.assertIn('id="extra-date-error"', html)

        # After an error the page comes back with the rule that was sent
        response = self.post([], repeat_start=future(9).isoformat(), repeat_freq='weekly', repeat_count='3')
        self.assertEqual((response.context['repeat_start'], response.context['repeat_freq'],
                          response.context['repeat_count']), (future(9).isoformat(), 'weekly', '3'))

    def test_others_and_legacy_events_are_refused(self):
        self.client.force_login(UserProfileFactory().user)
        self.assertEqual(self.client.get(self.url).status_code, 403)

        legacy = Event.objects.create(name='Con', creator=self.manager)
        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get(reverse('event-duplicate', args=[legacy.slug])).status_code, 403)

    def test_a_blocked_event_is_refused(self):
        """Its copies would be drafts the managers could publish, around the admin's block."""
        Event.objects.filter(pk=self.source.pk).update(status=Event.BLOCKED)
        self.client.force_login(self.manager.user)

        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post([future(7)]).status_code, 403)
        self.assertNotContains(self.client.get(reverse('event_detail', args=[self.source.slug])), self.url)
        self.assertFalse(self.copies().exists())

    def test_post_creates_one_draft_per_date(self):
        self.client.force_login(self.manager.user)

        response = self.post([future(7), future(14)], name='Serata giochi bis', edit_details='1')

        copies = self.copies().order_by('dates__date')
        self.assertEqual([copy.sorted_dates[0].date for copy in copies], [future(7), future(14)])
        self.assertEqual({(copy.name, copy.status) for copy in copies}, {('Serata giochi bis', Event.DRAFT)})
        self.assertRedirects(response, reverse('event-manage', args=[copies[0].slug]))

    def test_invalid_dates_are_refused(self):
        self.client.force_login(self.manager.user)
        for dates in ([], [future(-1)], [future(i) for i in range(1, MAX_DUPLICATES + 2)]):
            response = self.post(dates)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['form'].errors.get('dates'))
            self.assertFalse(response.context['details_unlocked'])
        self.assertFalse(self.copies().exists())

    def test_an_error_in_the_details_opens_them(self):
        self.client.force_login(self.manager.user)

        response = self.post([future(7)], type='unknown')  # the name is optional: its type's word names it

        self.assertTrue(response.context['details_unlocked'])
        self.assertNotContains(response, 'id="details-summary"')
        self.assertFalse(self.copies().exists())


class DuplicateEventPersonasTest(TestCase):
    """Who is offered «Duplica» for an event: the managers of its location, on its page and in My
    activities; nobody else, and the page refuses them."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def get(self, persona, url):
        self.client.force_login(self.data.profile(persona).user)
        return self.client.get(url)

    def test_the_manager_may_duplicate(self):
        event = self.data.event
        duplicate = reverse('event-duplicate', args=[event.slug])
        self.assertContains(self.get('manager', reverse('event_detail', args=[event.slug])), f'href="{duplicate}"')
        # My activities lists the afternoon (the event itself is there through its tables)
        activities = self.get('manager', reverse('account-activities'))
        self.assertContains(activities, f'href="{reverse("event-duplicate", args=[self.data.open_day.slug])}"')
        self.assertContains(activities, italian('Duplicate event'))
        page = self.get('manager', duplicate)
        self.assertContains(page, italian('Duplicate event'))
        self.assertContains(page, italian('The copies keep the event\'s hours.'))

    def test_the_others_may_not(self):
        event = self.data.event
        duplicate = reverse('event-duplicate', args=[event.slug])
        for persona in ('member', 'player', 'organizer'):
            with self.subTest(persona):
                self.assertNotContains(self.get(persona, reverse('event_detail', args=[event.slug])), duplicate)
                self.assertNotRegex(self.get(persona, reverse('account-activities')).content.decode(), r'/events/[^"]+/duplicate/')
                self.assertEqual(self.get(persona, duplicate).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(duplicate).status_code, 302)
