"""An event's name and description are optional: a name left empty becomes its type's word in the
site's language (EventForm.clean), so every page, search and list reads a name as before."""

from datetime import time, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import Event, EventDate


def future(days):
    return timezone.localdate() + timedelta(days=days)


class OptionalNameTest(TestCase):
    def setUp(self):
        self.manager = UserProfileFactory()
        self.location = LocationFactory(creator=self.manager)
        self.client.force_login(self.manager.user)

    def event(self, name, event_type=Event.Type.GAME_NIGHT):
        event = Event.objects.create(
            name=name, type=event_type, description='Si gioca', organizer_location=self.location,
            venue_location=self.location, layout_mode=Event.LayoutMode.VENUE, creator=self.manager)
        EventDate.objects.create(event=event, date=future(3), opening_time=time(18), closing_time=time(23))
        return event

    def create(self, **data):
        return self.client.post(reverse('location-event-create', args=[self.location.slug]), {
            'name': '', 'type': Event.Type.TOURNAMENT, 'description': '', 'date': future(3).isoformat(),
            'opening_time': '18:00', 'closing_time': '23:00', **data})

    def edit(self, event, **data):
        return self.client.post(reverse('event-manage-data', args=[event.slug]), {
            'name': event.name, 'type': event.type, 'description': event.description, 'venue_mode': 'registered',
            'venue_location': self.location.pk, 'table_booking_enabled': 'on', **data})

    def test_without_a_name_the_type_names_it_in_the_sites_language(self):
        with translation.override('en'):  # created from the English site: the name is still Italian
            self.create()

        event = Event.objects.get()
        self.assertEqual((event.name, event.description), ('Torneo', ''))
        self.assertTrue(event.slug.startswith('torneo'))

    def test_a_name_still_its_types_word_follows_the_type(self):
        event = self.event('Serata giochi')

        self.edit(event, type=Event.Type.MEETUP)

        event.refresh_from_db()
        self.assertEqual((event.name, event.type), ('Ritrovo', Event.Type.MEETUP))

    def test_a_name_typed_by_hand_stays_when_the_type_changes(self):
        named = self.event('Ludonotte')
        self.edit(named, type=Event.Type.MEETUP)
        named.refresh_from_db()
        self.assertEqual(named.name, 'Ludonotte')

        # Even when it is a type's word: «Torneo» was typed for a game night
        typed = self.event('Torneo')
        self.edit(typed, type=Event.Type.MEETUP)
        typed.refresh_from_db()
        self.assertEqual(typed.name, 'Torneo')

    def test_saving_again_keeps_the_address(self):
        self.event('Serata giochi')
        second = self.event('')  # an older event left without a name, from before the form filled it
        self.edit(second)
        second.refresh_from_db()
        slug = second.slug
        self.assertEqual(second.name, 'Serata giochi')

        self.edit(second, description='Si gioca a tutto')

        second.refresh_from_db()
        self.assertEqual(second.slug, slug)

    def test_a_published_event_needs_no_description(self):
        event = self.event('Serata giochi')
        Event.objects.filter(pk=event.pk).update(description='', status=Event.DRAFT)
        event.refresh_from_db()
        self.assertEqual(event.missing_publish_requirements(), [])

        self.client.post(reverse('event-manage-publish', args=[event.slug]))
        event.refresh_from_db()
        self.assertTrue(event.is_published)

        self.edit(event, name='')
        event.refresh_from_db()
        self.assertEqual((event.name, event.description), ('Serata giochi', ''))

    def test_a_copy_follows_its_new_type(self):
        source = self.event('Serata giochi')

        self.client.post(reverse('event-duplicate', args=[source.slug]), {
            'name': source.name, 'type': Event.Type.TOURNAMENT, 'description': source.description,
            'dates': [future(10).isoformat()]})

        copy = Event.objects.exclude(pk=source.pk).get()
        self.assertEqual((copy.name, copy.type), ('Torneo', Event.Type.TOURNAMENT))
        source.refresh_from_db()
        self.assertEqual(source.name, 'Serata giochi')

    def test_the_name_field_says_it_is_optional(self):
        response = self.client.get(reverse('location-event-create', args=[self.location.slug]))

        self.assertFalse(response.context['form'].fields['name'].required)
        self.assertContains(response, 'placeholder="Opzionale: senza nome si usa il tipo"')
