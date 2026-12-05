import json
from datetime import date, time, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core import mail
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext

from webapp.factories import GameFactory, LocationFactory, UserProfileFactory
from webapp.models import (
    Banner, Event, EventGame, EventParticipant, EventParticipantDate, Festival, FestivalDateParticipant,
    Notification, Player, Sponsor, Table,
)
from webapp.services.event_attendance import attendance_by_day, select_event_days
from webapp.services.image_files import image_is_referenced
from webapp.services.profile_merge import merge_accounts


class MappingCommandMixin:
    def run_mapping(self, *flags, rows=None):
        output = StringIO()
        with TemporaryDirectory() as directory:
            mapping = Path(directory) / 'mapping.json'
            mapping.write_text(json.dumps({'events': rows if rows is not None else [self.row()]}), encoding='utf-8')
            call_command('map_legacy_events', str(mapping), *flags, stdout=output)
        return output.getvalue()


class LegacyEventMappingTest(MappingCommandMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = UserProfileFactory()
        cls.organizer = LocationFactory(creator=cls.owner)
        cls.venue = LocationFactory()
        cls.sponsor_location = LocationFactory(name='Legacy sponsor', website='https://example.org/publisher')
        cls.event = Event.objects.create(name='Historic Tournament', status=Event.PUBLISHED, creator=cls.owner,
                                         enable_public_games=True, address='Historic address', city='Vicenza')
        # Slugs already stored in incoming links may differ from the current title.
        Event.objects.filter(pk=cls.event.pk).update(slug='original-tournament-url')
        cls.event.refresh_from_db()
        cls.event.sponsor_locations.add(cls.sponsor_location)
        cls.day = date(2024, 6, 7)
        cls.date = cls.event.dates.create(date=cls.day, opening_time=time(9), closing_time=time(18))
        cls.table = Table.objects.create(event=cls.event, date=cls.day, title='Original session')
        cls.booking = Player.objects.create(table=cls.table, user_profile=cls.owner)
        cls.participant, _ = EventParticipant.objects.get_or_create(event=cls.event, user_profile=cls.owner)
        cls.undated = EventParticipant.objects.create(event=cls.event, user_profile=UserProfileFactory())
        cls.game = EventGame.objects.create(event=cls.event, game=GameFactory(name='Historical game'))
        cls.game.sponsor_locations.add(cls.sponsor_location)
        cls.festival = Festival.objects.create(name='Historic Festival', description='Historical programme',
                                                venue_location=cls.venue)
        cls.festival.dates.create(date=cls.day, opening_time=time(9), closing_time=time(18))
        cls.admin = UserProfileFactory(user__is_staff=True, user__is_superuser=True).user

    def row(self, event=None, **overrides):
        event = event or self.event
        mapping = {
            'organizer_location_id': self.organizer.pk, 'venue_location_id': self.venue.pk,
            'classification': 'festival_child', 'festival_slug': self.festival.slug, **overrides,
        }
        return {'event_id': event.pk, 'slug': event.slug, 'mapping': mapping}

    def test_dry_run_and_reapplication_preserve_history(self):
        self.festival.publish(self.admin)
        url = self.event.get_absolute_url()
        table_url = self.table.get_absolute_url()
        self.assertContains(self.client.get(url), self.event.name)
        self.assertIn('Dry run: 1 assignment', self.run_mapping('--require-complete'))
        self.event.refresh_from_db()
        self.assertIsNone(self.event.organizer_location_id)
        with self.assertRaisesMessage(CommandError, '1 event(s) still need an organizer'):
            call_command('audit_legacy_events', '--check-ready', stdout=StringIO())
        self.assertFalse(self.festival.sponsors.exists())
        self.assertFalse(EventParticipantDate.objects.exists())
        self.assertIn('Applied: 1 assignment', self.run_mapping('--apply', '--require-complete'))
        ready = StringIO()
        call_command('audit_legacy_events', '--check-ready', stdout=ready)
        self.assertEqual(ready.getvalue().strip(), 'All events have an organizer.')
        self.assertIn('0 assignment(s), 1 already assigned', self.run_mapping('--apply', '--require-complete'))

        self.event.refresh_from_db()
        self.assertEqual(self.event.get_absolute_url(), url)
        self.assertEqual(self.event.status, Event.PUBLISHED)
        self.assertEqual(self.event.festival, self.festival)
        self.assertEqual(self.event.venue_location, self.venue)
        self.assertEqual(self.event.organizer_location, self.organizer)
        self.assertEqual(self.event.address, 'Historic address')
        self.assertEqual(self.event.catalog_mode, Event.CATALOG_SELECTED)
        self.assertEqual(list(self.event.dates.all()), [self.date])
        self.assertEqual(self.event.tables.get().get_absolute_url(), table_url)
        self.assertEqual(self.event.tables.get().player_set.get(), self.booking)
        self.assertEqual(self.event.games.get(), self.game)
        self.assertEqual(self.game.sponsor_locations.get(), self.sponsor_location)
        self.assertEqual(self.festival.sponsors.get().location, self.sponsor_location)
        self.assertEqual(Sponsor.objects.filter(location=self.sponsor_location).count(), 1)
        self.assertTrue(self.event.participants.filter(pk=self.undated.pk).exists())
        self.assertFalse(self.undated.selected_dates.exists())
        self.assertFalse(self.participant.selected_dates.get(event_date=self.date).chosen)
        # The reconstructed day holds the festival's too (services/presence.py)
        self.assertFalse(FestivalDateParticipant.objects.get(user_profile=self.owner).chosen)
        self.assertContains(self.client.get(url), self.festival.get_absolute_url())
        self.assertContains(self.client.get(table_url), 'Original session')
        self.client.force_login(self.owner.user)
        roster = self.client.get(reverse('event-manage-participants', args=[self.event.slug]))
        self.assertContains(roster, gettext('From a booking'))
        self.assertContains(roster, gettext('No dates selected'))
        self.assertEqual(attendance_by_day([self.event])[self.day], {('profile', self.owner.pk)})
        self.booking.delete()
        self.assertFalse(attendance_by_day([self.event]))
        # Their day was held by the booking (services/presence.py): it goes with it, and so does a
        # registration with nothing else; the undated one stays.
        self.assertFalse(self.event.participants.filter(pk=self.participant.pk).exists())
        self.assertEqual(self.client.get(url).context['participant_count'], 1)

    def test_output_lists_who_loses_access_to_the_event(self):
        self.festival.publish(self.admin)
        creator, manager, table_creator, staff = [UserProfileFactory() for _ in range(4)]
        self.event.creator = creator
        self.event.save(update_fields=['creator'])
        self.organizer.managers.add(staff)
        self.event.managers.add(manager, staff, self.owner, self.admin.user_profile)
        self.event.allowed_table_creators.add(table_creator, manager, staff)
        expected = [
            f'    Can no longer manage the event: {creator.nickname} (#{creator.pk}), {manager.nickname} (#{manager.pk})',
            f'    Can no longer create tables: {table_creator.nickname} (#{table_creator.pk})',
        ]
        for flags in ((), ('--apply',)):
            with self.subTest(flags=flags):
                lines = self.run_mapping(*flags).splitlines()
                self.assertEqual([line for line in lines if 'Can no longer' in line], expected)

    def test_validation_rejects_unapproved_calendar_or_partial_batch(self):
        with self.assertRaisesMessage(CommandError, 'admin-approved'):
            self.run_mapping('--apply')
        self.festival.publish(self.admin)
        broken = Event.objects.create(name='Unexpected session')
        table = Table.objects.create(event=broken, date=self.day, title='Outside the calendar')
        row = self.row(broken, classification='standalone', festival_slug=None)
        with self.assertRaisesMessage(CommandError, f'Tables outside the event calendar: #{table.pk}'):
            self.run_mapping('--apply', rows=[self.row(), row])
        self.assertIn(f'Events missing from the mapping: [{broken.pk}]', self.run_mapping())
        with self.assertRaisesMessage(CommandError, 'Events missing from the mapping'):
            self.run_mapping('--apply', '--require-complete')
        self.event.refresh_from_db()
        self.assertIsNone(self.event.organizer_location_id)
        self.assertFalse(self.festival.sponsors.exists())
        self.assertFalse(self.participant.selected_dates.exists())

    def test_mapping_a_standalone_event_and_rejecting_different_assignments(self):
        row = self.row(classification='standalone', festival_slug=None)
        del row['mapping']['venue_location_id']
        self.run_mapping('--apply', rows=[row])
        self.event.refresh_from_db()
        self.assertIsNone(self.event.festival_id)
        self.assertEqual(self.event.organizer_location, self.organizer)
        self.assertEqual(self.event.address, 'Historic address')
        self.assertTrue(self.event.is_published)
        self.assertFalse(Sponsor.objects.exists())
        changed = self.row(classification='standalone', festival_slug=None, organizer_location_id=self.venue.pk)
        with self.assertRaisesMessage(CommandError, 'already been assigned with different values'):
            self.run_mapping('--apply', rows=[changed])

    def test_mapping_checks_slug_and_child_dates(self):
        with self.assertRaisesMessage(CommandError, 'slug changed since the audit'):
            self.run_mapping('--apply', rows=[{**self.row(), 'slug': 'changed'}])
        late = self.day + timedelta(days=2)
        self.event.dates.create(date=late)
        self.festival.publish(self.admin)
        with self.assertRaisesMessage(CommandError, f'Days outside the festival calendar: {late.isoformat()}'):
            self.run_mapping('--apply')
        self.event.refresh_from_db()
        self.assertIsNone(self.event.festival_id)

    def test_explicit_dates_win_and_old_sponsor_links_are_reused(self):
        self.festival.publish(self.admin)
        other = Event.objects.create(name='Another historic event')
        other.dates.create(date=self.day)
        other.sponsor_locations.add(self.sponsor_location)
        selection = EventParticipantDate.objects.create(participant=self.participant, event_date=self.date)
        existing_sponsor = Sponsor.objects.create(location=self.sponsor_location, name='Existing sponsor')
        self.run_mapping('--apply', rows=[self.row(), self.row(other)])
        selection.refresh_from_db()
        self.assertTrue(selection.chosen)
        self.assertEqual(self.festival.sponsors.get(), existing_sponsor)
        self.assertEqual(Sponsor.objects.filter(location=self.sponsor_location).count(), 1)

    def test_selecting_a_reconstructed_day_makes_it_explicit(self):
        today = timezone.localdate()
        future = Event.objects.create(name='Previously scheduled', organizer_location=self.organizer)
        first = future.dates.create(date=today + timedelta(days=1))
        second = future.dates.create(date=today + timedelta(days=2))
        participant = EventParticipant.objects.create(event=future, user_profile=self.owner)
        old = EventParticipantDate.objects.create(participant=participant, event_date=first, chosen=False)
        self.client.force_login(self.owner.user)
        self.assertNotIn(first.pk, self.client.get(future.get_absolute_url()).context['selected_days'])
        select_event_days(future, self.owner, [second.pk])
        self.assertTrue(participant.selected_dates.filter(pk=old.pk, chosen=False).exists())
        select_event_days(future, self.owner, [first.pk])
        old.refresh_from_db()
        self.assertTrue(old.chosen)
        self.assertFalse(participant.selected_dates.filter(event_date=second).exists())

    def test_merging_profiles_keeps_inferred_evidence_and_prefers_an_explicit_choice(self):
        self.owner.user.set_password('local-merge-password')
        self.owner.user.save(update_fields=['password'])
        duplicate = UserProfileFactory()
        incoming = EventParticipant.objects.create(event=self.event, user_profile=duplicate)
        second = self.event.dates.create(date=self.day + timedelta(days=2))
        EventParticipantDate.objects.create(participant=self.participant, event_date=self.date, chosen=False)
        EventParticipantDate.objects.create(participant=incoming, event_date=self.date)
        EventParticipantDate.objects.create(participant=incoming, event_date=second, chosen=False)
        merge_accounts(self.owner.pk, duplicate.pk)
        self.assertTrue(self.participant.selected_dates.get(event_date=self.date).chosen)
        self.assertFalse(self.participant.selected_dates.get(event_date=second).chosen)


class NewFestivalMappingTest(MappingCommandMixin, TestCase):
    """new_festival: the festival equivalent to a legacy event, which becomes its first initiative."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = UserProfileFactory()
        cls.manager = UserProfileFactory()
        cls.organizer = LocationFactory(creator=cls.owner)
        cls.sponsor_location = LocationFactory(name='Fair sponsor')
        cls.admin = UserProfileFactory(user__is_staff=True, user__is_superuser=True).user
        cls.event = Event.objects.create(
            name='Comics & Games', status=Event.PUBLISHED, creator=cls.owner, description='The fair of the city',
            address='Via della Fiera 1', city='Vicenza', latitude='45.5455', longitude='11.5354',
            phone='+390444123456', email='info@example.org', custom_button_url='https://example.org/fair',
            participation_enabled=False, show_participants=False)
        Event.objects.filter(pk=cls.event.pk).update(cover='event-covers/fair.jpg')
        cls.event.refresh_from_db()
        cls.event.managers.add(cls.manager)
        cls.event.sponsor_locations.add(cls.sponsor_location)
        cls.day = date(2024, 9, 14)
        cls.event.dates.create(date=cls.day, opening_time=time(10), closing_time=time(19))
        cls.event.dates.create(date=cls.day + timedelta(days=1), opening_time=time(10), closing_time=time(18))
        table = Table.objects.create(event=cls.event, date=cls.day, title='Demo table')
        Player.objects.create(table=table, user_profile=cls.manager)
        EventParticipant.objects.get_or_create(event=cls.event, user_profile=cls.manager)

    def row(self, event=None, **overrides):
        event = event or self.event
        mapping = {'organizer_location_id': self.organizer.pk, 'classification': 'new_festival',
                   'venue_name': 'Fiera di Vicenza', 'festival_type': 'fair', **overrides}
        return {'event_id': event.pk, 'slug': event.slug, 'mapping': mapping}

    def approve(self):
        return '--approved-by', self.admin.username

    def test_the_festival_takes_the_event_identity_and_the_event_becomes_its_initiative(self):
        url = self.event.get_absolute_url()
        self.assertIn(f'new fair {self.event.slug} (published)', self.run_mapping(*self.approve()))
        self.assertFalse(Festival.objects.exists())
        with self.captureOnCommitCallbacks(execute=True):
            output = self.run_mapping('--apply', *self.approve())
        self.assertIn('Applied: 1 assignment', output)
        self.assertIn(f'Can no longer manage the event: {self.manager.nickname} (#{self.manager.pk}) '
                      '(they keep managing the festival)', output)

        festival = Festival.objects.get()
        self.event.refresh_from_db()
        self.assertEqual(festival.slug, self.event.slug)
        self.assertEqual((festival.name, festival.description, festival.type),
                         ('Comics & Games', 'The fair of the city', Festival.Type.FAIR))
        self.assertEqual(festival.cover.name, 'event-covers/fair.jpg')
        self.assertEqual((festival.venue_name, festival.address, festival.city),
                         ('Fiera di Vicenza', 'Via della Fiera 1', 'Vicenza'))
        self.assertEqual((str(festival.latitude), str(festival.longitude)), ('45.54550000', '11.53540000'))
        self.assertEqual((str(festival.phone), festival.email, festival.website),
                         ('+390444123456', 'info@example.org', 'https://example.org/fair'))
        self.assertFalse(festival.participation_enabled or festival.show_participants)
        self.assertEqual(list(festival.dates.values_list('date', 'opening_time', 'closing_time')), [
            (self.day, time(10), time(19)), (self.day + timedelta(days=1), time(10), time(18))])
        self.assertEqual((festival.status, festival.approved_by), (Event.PUBLISHED, self.admin))
        self.assertEqual(festival.creator, self.owner)
        self.assertEqual(set(festival.managers.all()), {self.owner, self.manager})
        self.assertEqual(festival.sponsors.get().location, self.sponsor_location)
        self.assertEqual((self.event.festival, self.event.organizer_location), (festival, self.organizer))
        self.assertEqual(self.event.venue_name, 'Fiera di Vicenza')
        self.assertEqual(self.event.get_absolute_url(), url)
        presence = FestivalDateParticipant.objects.get(user_profile=self.manager, festival_date__date=self.day)
        self.assertFalse(presence.chosen)
        # Written directly: nobody is told about a past event
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(mail.outbox, [])
        self.assertContains(self.client.get(festival.get_absolute_url()), 'Comics &amp; Games')
        self.assertContains(self.client.get(url), festival.get_absolute_url())
        # One file, two covers: it stays while either refers to it
        Event.objects.filter(pk=self.event.pk).update(cover='')
        self.assertTrue(image_is_referenced(festival.cover.storage, 'event-covers/fair.jpg', using='default'))
        self.assertIn('0 assignment(s), 1 already assigned', self.run_mapping('--apply', *self.approve()))
        self.assertEqual(Festival.objects.count(), 1)

    def test_other_events_join_a_festival_created_in_the_same_report(self):
        child = Event.objects.create(name='Night tournament', status=Event.PUBLISHED, creator=self.owner)
        child.dates.create(date=self.day)
        child_row = {'event_id': child.pk, 'slug': child.slug, 'mapping': {
            'organizer_location_id': self.organizer.pk, 'classification': 'festival_child',
            'festival_slug': 'vicenza-comics'}}
        rows = [child_row, self.row(festival_slug='vicenza-comics')]
        self.run_mapping('--apply', *self.approve(), rows=rows)
        festival = Festival.objects.get(slug='vicenza-comics')
        self.assertEqual(set(festival.events.all()), {self.event, child})
        late = {**child_row, 'event_id': Event.objects.create(name='Late', status=Event.PUBLISHED).pk}
        late['slug'] = Event.objects.get(pk=late['event_id']).slug
        Event.objects.get(pk=late['event_id']).dates.create(date=self.day + timedelta(days=5))
        with self.assertRaisesMessage(CommandError, 'Days outside the festival calendar'):
            self.run_mapping('--apply', rows=[late])

    def test_a_published_festival_needs_what_publishing_needs_and_an_approver(self):
        row = self.row()
        del row['mapping']['venue_name']
        self.event.dates.update(opening_time=None)
        with self.assertRaisesMessage(CommandError, 'needs opening and closing times for each date; a venue'):
            self.run_mapping('--apply', *self.approve(), rows=[row])
        self.event.dates.update(opening_time=time(10))
        with self.assertRaisesMessage(CommandError, '--approved-by'):
            self.run_mapping('--apply')
        with self.assertRaisesMessage(CommandError, '--approved-by'):
            self.run_mapping('--apply', '--approved-by', self.owner.user.username)
        with self.assertRaisesMessage(CommandError, 'festival_type must be one of'):
            self.run_mapping(rows=[self.row(festival_type='party')])
        with self.assertRaisesMessage(CommandError, 'only go with new_festival'):
            self.run_mapping(rows=[self.row(classification='standalone', site_banner=True)])
        self.assertFalse(Festival.objects.exists())
        self.event.refresh_from_db()
        self.assertIsNone(self.event.organizer_location_id)
        # A draft makes a draft festival: no approver, nothing required
        Event.objects.filter(pk=self.event.pk).update(status=Event.DRAFT, description='')
        self.run_mapping('--apply', rows=[row])
        festival = Festival.objects.get()
        self.assertEqual((festival.status, festival.approved_at), (Event.DRAFT, None))

    def test_the_organizers_of_its_initiatives_are_partners_not_sponsors(self):
        partner = LocationFactory(name='Partner club')
        self.event.sponsor_locations.add(self.organizer, partner)
        child = Event.objects.create(name='Night tournament', status=Event.PUBLISHED, creator=self.owner)
        child.dates.create(date=self.day)
        child.sponsor_locations.add(self.organizer)
        child_row = {'event_id': child.pk, 'slug': child.slug, 'mapping': {
            'organizer_location_id': partner.pk, 'classification': 'festival_child',
            'festival_slug': self.event.slug}}
        self.run_mapping('--apply', *self.approve(), rows=[self.row(), child_row])
        festival = Festival.objects.get()
        self.assertEqual([sponsor.location for sponsor in festival.sponsors.all()], [self.sponsor_location])
        page = self.client.get(festival.get_absolute_url())
        self.assertEqual(set(page.context['collaborators']), {self.organizer, partner})

    def test_contacts_the_festival_does_not_accept_are_left_out(self):
        too_long = 'https://example.org/' + 'a' * 200
        Event.objects.filter(pk=self.event.pk).update(phone='+392000000000', custom_button_url=too_long)
        output = self.run_mapping('--apply', *self.approve())
        self.assertIn('Not valid, so not copied to the festival: phone, website', output)
        festival = Festival.objects.get()
        self.assertEqual((festival.phone, festival.email, festival.website), (None, 'info@example.org', ''))

    def test_an_existing_festival_is_joined_not_created_again(self):
        Festival.objects.create(name='Taken', slug=self.event.slug)
        with self.assertRaisesMessage(CommandError, 'map the event as its festival_child'):
            self.run_mapping(*self.approve())

    def test_a_site_banner_waits_inactive_until_the_last_day(self):
        with self.assertRaisesMessage(CommandError, 'its site banner would never be shown'):
            self.run_mapping(*self.approve(), rows=[self.row(site_banner=True)])
        first = timezone.localdate() + timedelta(days=30)
        self.event.tables.all().delete()
        self.event.dates.all().delete()
        self.event.dates.create(date=first, opening_time=time(10), closing_time=time(19))
        self.event.dates.create(date=first + timedelta(days=1), opening_time=time(10), closing_time=time(18))
        output = self.run_mapping('--apply', *self.approve(), rows=[self.row(site_banner=True)])
        key = f'festival-{self.event.slug}'
        self.assertIn(f'Site banner {key}, inactive until an admin enables it', output)
        banner = Banner.objects.get(key=key)
        festival = Festival.objects.get()
        self.assertFalse(banner.is_active)
        self.assertEqual((banner.title_it, banner.title_en), ('Comics & Games', 'Comics & Games'))
        self.assertTrue(banner.message_it.endswith(' · Vicenza') and banner.message_en.endswith(' · Vicenza'))
        self.assertEqual(banner.action_url, festival.get_absolute_url())
        self.assertEqual((banner.action_label_it, banner.action_label_en),
                         ('Vedi la manifestazione', 'See the festival'))
        self.assertEqual(banner.cover.name, festival.cover.name)
        self.assertEqual(timezone.localtime(banner.ends_at).date(), first + timedelta(days=2))
        with self.assertRaisesMessage(CommandError, 'already exists'):
            Festival.objects.all().delete()
            Event.objects.filter(pk=self.event.pk).update(organizer_location=None, festival=None)
            self.run_mapping(*self.approve(), rows=[self.row(site_banner=True)])
