from datetime import date, time, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import Event, Location, Member, Membership
from webapp.services.images import COVER_MAX_SIDE


class OrganizedEventFlowTest(TestCase):
    def setUp(self):
        self.manager = UserProfileFactory()
        self.club = LocationFactory(name='Magno Gato', creator=self.manager)
        self.fair = LocationFactory(name='Fiera di Vicenza')
        self.day = timezone.localdate() + timedelta(days=3)
        self.create_url = reverse('location-event-create', args=[self.club.slug])
        self.data = {'name': 'Ludoteca in fiera', 'description': 'Tre serate',
                     'venue_location': self.fair.pk, 'date': self.day.isoformat(),
                     'opening_time': '18:00', 'closing_time': '01:00'}

    def create_then_edit_venue(self, **venue):
        """Creating puts the event at the club; another venue is chosen from its management."""
        self.client.post(self.create_url, self.data)
        event = Event.objects.get()
        response = self.client.post(reverse('event-manage-data', args=[event.slug]), {
            'name': event.name, 'description': event.description, 'tables_mode': 'organizers', **venue})
        event.refresh_from_db()
        return event, response

    def test_creation_takes_place_at_the_location_with_its_tables_and_games(self):
        self.client.force_login(self.manager.user)
        page = self.client.get(self.create_url)
        self.assertNotContains(page, 'name="venue_location"')
        self.assertNotContains(page, 'name="venue_mode"')
        self.assertNotContains(page, 'name="catalog_mode"')
        for field in ('name', 'description', 'cover', 'date', 'opening_time', 'closing_time'):
            self.assertContains(page, f'name="{field}"')
        # Contacts belong to an unregistered venue, and creating puts the event at the location
        for field in ('phone', 'email'):
            self.assertNotContains(page, f'name="{field}"')
        # A venue in the submitted data (an old form) is not taken
        self.client.post(self.create_url, self.data)
        event = Event.objects.get()
        self.assertEqual((event.organizer_location, event.venue_location), (self.club, self.club))
        self.assertEqual(event.layout_mode, Event.LayoutMode.VENUE)
        self.assertEqual(event.catalog_mode, Event.CATALOG_LOCATION)
        self.assertTrue(event.uses_location_library)

    def test_from_location_to_published_multiday_event(self):
        self.client.force_login(self.manager.user)
        response = self.client.get(self.create_url)
        self.assertContains(response, 'id_cover-preview')
        self.assertContains(response, 'aspect-ratio="1.7777777777777777"')
        event, _ = self.create_then_edit_venue(venue_mode='registered', venue_location=self.fair.pk)
        self.assertEqual((event.organizer_location, event.venue_location), (self.club, self.fair))
        # The fair's tables need its approval: moving there, the event takes its own layout
        self.assertEqual(event.layout_mode, Event.LayoutMode.EVENT)
        self.assertEqual(event.dates.get().closing_time, time(1))
        manage = self.client.get(reverse('event-manage', args=[event.slug]))
        self.assertContains(manage, reverse('location-detail', args=[self.club.slug]))
        self.assertContains(manage, reverse('location-detail', args=[self.fair.slug]))
        drafts = self.client.get(reverse('location-manage-events', args=[self.club.slug]), {'show': 'drafts'})
        self.assertContains(drafts, event.name)
        self.client.post(reverse('event-manage-dates', args=[event.slug]), {
            'date': self.day + timedelta(days=2), 'opening_time': '10:00', 'closing_time': '18:00'})
        self.client.post(reverse('event-manage-publish', args=[event.slug]))
        event.refresh_from_db()
        self.assertTrue(event.is_published)
        self.assertEqual(event.dates.count(), 2)
        self.client.logout()
        detail = self.client.get(event.get_absolute_url())
        self.assertContains(detail, self.club.name)
        self.assertContains(detail, self.fair.name)
        self.assertContains(self.client.get(reverse('location-detail', args=[self.club.slug])), event.name)
        # The fair hosts it: its «Attività» lists it too, as the home does for its locations
        self.assertContains(self.client.get(reverse('location-detail', args=[self.fair.slug])), event.name)

    def test_member_can_propose_and_cannot_edit_or_publish(self):
        profile = UserProfileFactory()
        Membership.objects.create(member=Member.objects.create(location=self.club, user_profile=profile),
                                  status=Membership.ACTIVE)
        self.client.force_login(profile.user)
        entry = reverse('event-create')
        self.assertNotContains(self.client.get(entry), self.create_url)
        self.assertEqual(self.client.post(entry, self.data).status_code, 405)
        self.assertEqual(self.client.post(self.create_url, self.data).status_code, 403)
        self.assertFalse(Event.objects.exists())
        self.club.event_creation_permission = Location.PERM_MEMBERS_ONLY
        self.club.save(update_fields=['event_creation_permission'])
        self.assertRedirects(self.client.get(entry), self.create_url, fetch_redirect_response=False)
        self.client.post(self.create_url, self.data)
        event = Event.objects.get(creator=profile)
        self.assertEqual(event.status, Event.DRAFT)
        self.assertEqual(self.client.post(reverse('event-manage-publish', args=[event.slug])).status_code, 403)
        self.assertEqual(self.client.get(reverse('event-manage-data', args=[event.slug])).status_code, 403)

    def test_manual_public_venue_requires_coordinates_and_hours(self):
        self.client.force_login(self.manager.user)
        self.data['opening_time'] = ''
        event, _ = self.create_then_edit_venue(venue_mode='manual', venue_name='Sala Civica', address='Via Roma 1')
        self.assertEqual(len(event.missing_publish_requirements()), 2)
        self.assertEqual(self.client.get(reverse('event-manage-data', args=[event.slug])).status_code, 200)
        self.assertEqual(self.client.get(reverse('event-manage-managers', args=[event.slug])).status_code, 404)

    def test_cover_editor_knows_the_maximum_side(self):
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(self.create_url), f'data-crop-max-side="{COVER_MAX_SIDE}"')

    def test_contacts_are_the_organizers_whatever_the_venue(self):
        """Phone and email are the organizers' («Contatti» on the page), not the venue's: among the
        event's fields, outside the venue's, and kept when the venue changes."""
        self.client.force_login(self.manager.user)
        event, _ = self.create_then_edit_venue(
            venue_mode='manual', venue_name='Sala Civica', address='Via Roma 1',
            phone='+39 0444 123456', email='sala@example.com')
        self.assertEqual((str(event.phone), event.email), ('+390444123456', 'sala@example.com'))
        page = self.client.get(reverse('event-manage-data', args=[event.slug])).content.decode()
        venue = page[page.index('data-event-venue'):]
        venue = venue[:venue.index('</fieldset>\n</fieldset>')]
        self.assertNotIn('name="phone"', venue)
        self.assertEqual(page.count('name="phone"'), 1)
        self.assertEqual(page.count('name="email"'), 1)
        # To a registered location: the organizers' contacts stay
        self.client.post(reverse('event-manage-data', args=[event.slug]), {
            'name': event.name, 'description': event.description, 'tables_mode': 'organizers',
            'venue_mode': 'registered', 'venue_location': self.club.pk,
            'phone': '+39 0444 123456', 'email': 'sala@example.com'})
        event.refresh_from_db()
        self.assertEqual((event.venue_location, str(event.phone), event.email),
                         (self.club, '+390444123456', 'sala@example.com'))

    def test_registered_venue_picker_preserves_initial_and_invalid_choices(self):
        self.client.force_login(self.manager.user)
        self.client.post(self.create_url, self.data)
        event = Event.objects.get()
        edit = reverse('event-manage-data', args=[event.slug])
        response = self.client.get(edit)
        self.assertContains(response, 'data-venue-fields="manual" hidden disabled')
        self.assertContains(response, f'name="venue_location" value="{self.club.pk}"')
        self.assertNotContains(response, '<select name="venue_location"')

        details = {'name': event.name, 'description': event.description, 'tables_mode': 'organizers'}
        response = self.client.post(edit, {**details, 'venue_mode': 'registered', 'venue_location': ''})
        self.assertIn('venue_location', response.context['form'].errors)
        self.assertContains(response, 'data-venue-fields="manual" hidden disabled')

        self.client.post(edit, {
            **details, 'venue_mode': 'registered', 'venue_location': self.fair.pk,
            'venue_name': 'Unused name', 'latitude': 'invalid',
        })
        event.refresh_from_db()
        self.assertEqual(event.venue_location, self.fair)
        self.assertEqual(event.venue_name, '')
        self.assertIsNone(event.latitude)

    def test_switching_to_a_manual_venue_selects_the_event_layout(self):
        self.client.force_login(self.manager.user)
        self.client.post(self.create_url, self.data)
        event = Event.objects.get()
        self.assertEqual(event.layout_mode, Event.LayoutMode.VENUE)

        edit = reverse('event-manage-data', args=[event.slug])
        self.client.post(edit, {
            **self.data, 'tables_mode': 'organizers', 'venue_mode': 'manual', 'venue_name': 'Sala Civica',
            'address': 'Via Roma 1', 'latitude': '45.54', 'longitude': '11.52',
        })
        event.refresh_from_db()
        self.assertIsNone(event.venue_location)
        self.assertEqual(event.venue_name, 'Sala Civica')
        self.assertEqual(event.layout_mode, Event.LayoutMode.EVENT)
        self.assertContains(self.client.get(edit), 'data-venue-fields="registered" hidden disabled')

    def test_management_pages_have_a_title(self):
        event = Event.objects.create(name='Fair', organizer_location=self.club)
        event.dates.create(date=date(2030, 5, 3))
        self.client.force_login(self.manager.user)
        for url in (self.create_url, reverse('event-manage', args=[event.slug]),
                    reverse('event-manage-data', args=[event.slug]),
                    reverse('event-table-create', args=[event.slug]),
                    reverse('location-table-create', args=[self.club.slug])):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), '<title>')

    def test_switching_to_a_registered_venue_clears_the_manual_one(self):
        event = Event.objects.create(name='Fair', organizer_location=self.club, venue_name='Sala Civica',
                                     address='Via Roma 1', city='Vicenza', latitude=45.54, longitude=11.52)
        self.assertNotEqual(event.point.coords, (0, 0))
        self.client.force_login(self.manager.user)
        self.client.post(reverse('event-manage-data', args=[event.slug]), {
            **self.data, 'tables_mode': 'organizers', 'venue_mode': 'registered',
            'venue_location': self.fair.pk,
        })
        event.refresh_from_db()
        self.assertEqual(event.venue_location, self.fair)
        self.assertEqual(event.venue_name, '')
        for name in ('address', 'city', 'latitude', 'longitude'):
            self.assertIsNone(getattr(event, name), name)
        self.assertEqual(event.point.coords, (0, 0))

    def test_coordinates_from_a_map_are_rounded(self):
        self.client.force_login(self.manager.user)
        venue = {'venue_mode': 'manual', 'venue_name': 'Sala Civica', 'address': 'Via Roma 1'}
        event, _ = self.create_then_edit_venue(
            **venue, latitude='45.464212345678901', longitude='9.1899999999999995')
        self.assertEqual((event.latitude, event.longitude), ('45.46421235', '9.19000000'))
        edit = reverse('event-manage-data', args=[event.slug])
        for value in ('90.5', 'NaN', 'Infinity', '1e30', 'abc'):
            with self.subTest(value=value):
                response = self.client.post(edit, {
                    'name': event.name, 'description': event.description, **venue, 'latitude': value})
                self.assertIn('latitude', response.context['form'].errors)

    def test_managers_can_create_events_reserved_to_members(self):
        self.club.event_creation_permission = Location.PERM_MEMBERS_ONLY
        self.club.save(update_fields=['event_creation_permission'])
        self.client.force_login(self.manager.user)
        self.assertRedirects(self.client.get(reverse('event-create')), self.create_url, fetch_redirect_response=False)
        self.assertEqual(self.client.get(self.create_url).status_code, 200)

    def test_manual_venue_can_publish_and_remains_complete_on_edit(self):
        self.client.force_login(self.manager.user)
        venue_data = {'venue_mode': 'manual', 'venue_name': 'Sala Civica', 'address': 'Via Roma 1',
                      'city': 'Vicenza', 'latitude': '45.54', 'longitude': '11.52'}
        event, _ = self.create_then_edit_venue(**venue_data)
        self.client.post(reverse('event-manage-publish', args=[event.slug]))
        event.refresh_from_db()
        self.assertTrue(event.is_published)
        self.assertContains(self.client.get(event.get_absolute_url()), 'Sala Civica')
        response = self.client.post(reverse('event-manage-data', args=[event.slug]), {
            'name': event.name, 'description': event.description, **venue_data, 'latitude': '',
        })
        self.assertIn('latitude', response.context['form'].errors)
        event.refresh_from_db()
        self.assertEqual(event.latitude, '45.54')
