from django.test import TestCase
from django.urls import URLPattern, get_resolver, reverse
from django.utils import timezone, translation
from django.utils.translation import pgettext

from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian


def page_names(prefix):
    """The URL names of the management pages under `prefix` that take only the slug."""
    names = []
    for pattern in get_resolver().url_patterns:
        if isinstance(pattern, URLPattern) and pattern.name and pattern.name.startswith(prefix):
            if list(pattern.pattern.regex.groupindex) == ['slug']:
                names.append(pattern.name)
    return names


class LocationManagePanelTest(TestCase):
    """G1: the location's panel by task, with what waits on top."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def setUp(self):
        self.client.force_login(self.data.manager.user)
        self.circolo = self.data.circolo
        self.response = self.client.get(reverse('location-manage', args=[self.circolo.slug]))

    def test_every_management_page_is_reachable(self):
        slug = self.circolo.slug
        excluded = {'location-manage', 'location-manage-areas-reorder', 'location-manage-stations-reorder'}
        names = set(page_names('location-manage')) - excluded
        names |= {'location-membership-documents', 'location-venue-layout-requests'}
        for name in sorted(names):
            with self.subTest(name):
                self.assertContains(self.response, f'href="{reverse(name, args=[slug])}"')

    def test_groups_and_what_waits(self):
        for group in ('Details and visibility', 'Spaces', 'People', 'Library', 'Integrations'):
            self.assertContains(self.response, italian(group))
        # The member's pending renewal of the seed and the festival's invitation are waiting here
        self.assertEqual([item.key for item in self.response.context['todo']],
                         ['membership_requests', 'festival_invitations'])
        self.assertContains(self.response, italian('Waiting for you'))


class EventManagePanelTest(TestCase):
    """G2: the event's panel with the same groups, the program within reach, and the hosting
    location's spaces marked as such."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def panel(self):
        self.client.force_login(self.data.manager.user)
        return self.client.get(reverse('event-manage', args=[self.data.event.slug]))

    def test_every_management_page_is_reachable(self):
        response, slug = self.panel(), self.data.event.slug
        posted = {'event-manage', 'event-manage-publish', 'event-manage-unpublish', 'event-manage-areas-reorder',
                  'event-manage-categories-reorder', 'event-manage-games-toggle', 'event-manage-game-add',
                  'event-manage-game-tag-add', 'event-manage-game-tags-reorder', 'event-manage-stations-reorder'}
        # The managers and sponsors belong to the organizing location when there is one
        by_location = {'event-manage-managers', 'event-manage-locations'}
        for name in sorted(set(page_names('event-manage')) - posted - by_location) + ['event-program']:
            with self.subTest(name):
                self.assertContains(response, f'href="{reverse(name, args=[slug])}"')
        for group in ('Details and publication', 'Dates and program', 'Spaces', 'Participants and staff'):
            self.assertContains(response, italian(group))

    def test_the_hosting_locations_spaces_say_whose_they_are(self):
        event = self.data.event
        type(event).objects.filter(pk=event.pk).update(layout_mode='venue')
        response = self.panel()
        managed_by = italian('Managed by %(name)s') % {'name': event.venue_location.name}
        self.assertContains(response, managed_by, count=2)
        self.assertContains(response, f'href="{reverse("location-manage-areas", args=[event.venue_location.slug])}"')

    def test_header_as_the_festival_panel(self):
        response = self.panel()
        self.assertContains(response, f'{italian("Manage event")}\n')
        self.assertContains(response, f'<p class="mt-1 text-sm text-content-muted">{self.data.event.name}</p>', html=True)

    def test_the_state_agrees_with_the_type(self):
        """«Evento» is masculine, «Serata giochi» feminine: «Pubblicato», «Pubblicata», on the panel
        and, once cancelled, on its public page."""
        self.client.force_login(self.data.manager.user)
        with translation.override('it'):
            masculine, feminine = pgettext('status', 'Published'), pgettext('feminine status', 'Published')
            cancelled = pgettext('feminine status', 'Cancelled')
            cancelled_on = pgettext('feminine status', 'Cancelled on %(date)s. Only its managers see it.')
        self.assertContains(self.panel(), masculine)
        night = self.data.night
        self.assertContains(self.client.get(reverse('event-manage', args=[night.slug])), feminine)
        type(night).objects.filter(pk=night.pk).update(status='cancelled', cancelled_at=timezone.now())
        response = self.client.get(reverse('event-manage', args=[night.slug]))
        self.assertContains(response, cancelled_on.split(' %(date)s')[0])
        self.assertContains(self.client.get(night.get_absolute_url()), cancelled)

    def test_festival_invitations_wait_on_top(self):
        self.client.force_login(self.data.manager.user)
        invited = self.data.invited_event
        response = self.client.get(reverse('event-manage', args=[invited.slug]))
        self.assertEqual(response.context['festival_invitation_count'], 1)
        html = response.content.decode()
        festival_url = reverse('event-manage-festival', args=[invited.slug])
        todo = html.index(f'href="{festival_url}"')
        self.assertLess(todo, html.index('id="publication-title"'))  # before the publication
        # where it leads: the invitations, answered there
        self.assertContains(self.client.get(festival_url), 'id="event-festival-requests-heading"')
        self.assertNotIn('id="event-festival-requests-heading"', html)
        self.assertNotContains(self.panel(), italian('Festival invitation'))  # nothing waits there


class OrganizedEventsTest(TestCase):
    """G3: the organized events as result rows, by drafts, upcoming and past."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def events(self, show=None):
        self.client.force_login(self.data.manager.user)
        url = reverse('location-manage-events', args=[self.data.associazione.slug])
        response = self.client.get(url, {'show': show} if show else None)
        self.assertEqual(response.status_code, 200)
        return response, [event.name for event in response.context['events']]

    def test_three_tabs(self):
        response, upcoming = self.events()
        self.assertIn(self.data.night.name, upcoming)
        self.assertNotIn(self.data.draft_event.name, upcoming)
        self.assertNotIn('Serata Demo passata', upcoming)
        self.assertContains(response, f'href="{reverse("location-event-create", args=[self.data.associazione.slug])}"')
        # Rows lead to the event's management
        self.assertContains(response, f'href="{reverse("event-manage", args=[self.data.night.slug])}"')

        response, drafts = self.events('drafts')
        self.assertEqual(drafts, [self.data.draft_event.name])
        self.assertContains(response, italian('Draft'))
        self.assertEqual(self.events('past')[1], ['Serata Demo passata'])

    def test_the_draft_to_do_opens_the_drafts(self):
        self.client.force_login(self.data.manager.user)
        response = self.client.get(reverse('location-manage', args=[self.data.associazione.slug]))
        drafts = reverse('location-manage-events', args=[self.data.associazione.slug], query={'show': 'drafts'})
        self.assertContains(response, f'href="{drafts}"')


class FestivalManagePanelTest(TestCase):
    """G4: the festival's management is a panel of pages, its publication on top as an event's."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_panel_with_its_pages(self):
        festival = self.data.festival
        self.client.force_login(self.data.organizer.user)
        response = self.client.get(reverse('festival-manage', args=[festival.slug]))
        self.assertContains(response, 'Pubblicata')
        self.assertContains(response, reverse('festival-unpublish', args=[festival.slug]))
        for name in ('festival-manage-data', 'festival-manage-dates', 'festival-manage-events',
                     'festival-manage-sponsors', 'festival-manage-managers'):
            with self.subTest(name):
                url = reverse(name, args=[festival.slug])
                self.assertContains(response, f'href="{url}"')
                page = self.client.get(url)
                self.assertEqual(page.status_code, 200)
                # Each page leads back to the panel
                self.assertContains(page, f'href="{reverse("festival-manage", args=[festival.slug])}"')

    def test_a_draft_says_what_is_missing_and_its_managers_publish_it_here(self):
        from webapp.models import Event, Festival

        festival = Festival.objects.create(name='Fiera nuova', status=Event.DRAFT)
        festival.managers.add(self.data.organizer)
        self.client.force_login(self.data.organizer.user)
        response = self.client.get(reverse('festival-manage', args=[festival.slug]))
        self.assertContains(response, italian('Before publishing:'))
        self.assertEqual(len(response.context['missing_publish_requirements']), 3)  # dates, venue, description
        publish = reverse('festival-publish', args=[festival.slug])
        self.assertContains(response, f'action="{publish}"')
        # Not before it is complete: the button waits
        self.assertContains(response, 'disabled')

    def test_managers_are_a_team_with_its_owner_as_a_location_s(self):
        festival = self.data.festival
        page = reverse('festival-manage-managers', args=[festival.slug])
        transfer = reverse('festival-transfer-ownership', args=[festival.slug])
        self.client.force_login(self.data.organizer.user)
        response = self.client.get(page)
        self.assertContains(response, italian('Team'))
        self.assertContains(response, italian('Owner'))
        self.assertContains(response, f'action="{transfer}"')
        # Every manager adds one; only the owner removes, and never the owner
        self.assertRedirects(self.client.post(page, {'manager': self.data.manager.pk}), page)
        remove_manager = reverse('festival-manager-remove', args=[festival.slug, self.data.manager.pk])
        self.assertContains(self.client.get(page), f'action="{remove_manager}"')
        remove_owner = reverse('festival-manager-remove', args=[festival.slug, self.data.organizer.pk])
        self.assertEqual(self.client.post(remove_owner).status_code, 404)
        self.client.force_login(self.data.manager.user)
        response = self.client.get(page)
        self.assertNotContains(response, f'action="{remove_manager}"')
        self.assertNotContains(response, f'action="{transfer}"')
        self.assertEqual(self.client.post(remove_manager).status_code, 403)
        self.assertEqual(self.client.post(transfer, {'new_owner': self.data.manager.pk}).status_code, 403)
        self.client.force_login(self.data.organizer.user)
        self.assertRedirects(self.client.post(remove_manager), page)
        self.assertEqual(list(festival.managers.all()), [self.data.organizer])
        # Nobody else gets in
        self.client.force_login(self.data.member.user)
        self.assertEqual(self.client.get(page).status_code, 403)
        self.assertEqual(self.client.get(reverse('festival-manage-sponsors', args=[festival.slug])).status_code,
                         403)

    def test_the_owner_hands_the_festival_over(self):
        festival = self.data.festival
        transfer = reverse('festival-transfer-ownership', args=[festival.slug])
        self.client.force_login(self.data.organizer.user)
        # Staying a manager
        self.client.post(transfer, {'new_owner': self.data.manager.pk, 'add_as_manager': 'on'})
        festival.refresh_from_db()
        self.assertEqual(festival.creator, self.data.manager)
        self.assertEqual(set(festival.managers.all()), {self.data.organizer, self.data.manager})
        self.assertFalse(festival.is_owner(self.data.organizer.user))
        # And back, leaving it
        self.client.force_login(self.data.manager.user)
        response = self.client.post(transfer, {'new_owner': self.data.organizer.pk})
        festival.refresh_from_db()
        self.assertEqual(festival.creator, self.data.organizer)
        self.assertEqual(list(festival.managers.all()), [self.data.organizer])
        self.assertRedirects(response, festival.get_absolute_url())
