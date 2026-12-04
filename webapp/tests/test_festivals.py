from datetime import date, time

from django.contrib.auth.models import Permission
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.test import TestCase
from django.urls import reverse

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import Event, Festival, FestivalDate
from webapp.services.profile_merge import merge_accounts


class FestivalTest(TestCase):
    def test_venue_picker_switches_modes_and_restores_manual_errors(self):
        manager = UserProfileFactory()
        venue = LocationFactory()
        self.client.force_login(manager.user)
        create = reverse('festival-create')
        response = self.client.get(create)
        self.assertContains(response, 'data-venue-fields="manual" hidden disabled')
        self.assertNotContains(response, '<select name="venue_location"')

        data = {'name': 'Fiera', 'description': 'Weekend', 'venue_mode': 'manual',
                'venue_location': venue.pk, 'venue_name': 'Sala Civica', 'address': 'Via Roma 1'}
        response = self.client.post(create, {**data, 'latitude': 'invalid'})
        self.assertIn('latitude', response.context['form'].errors)
        self.assertContains(response, 'data-venue-fields="registered" hidden disabled')
        self.assertContains(response, 'value="Sala Civica"')
        self.assertFalse(Festival.objects.exists())

        self.client.post(create, {**data, 'latitude': '45.54', 'longitude': '11.52'})
        festival = Festival.objects.get()
        self.assertIsNone(festival.venue_location)
        self.assertEqual(festival.venue_name, 'Sala Civica')

        edit = reverse('festival-manage-data', args=[festival.slug])
        self.client.post(edit, {**data, 'venue_mode': 'registered', 'latitude': 'invalid'})
        festival.refresh_from_db()
        self.assertEqual(festival.venue_location, venue)
        self.assertEqual(festival.venue_name, '')
        self.assertIsNone(festival.latitude)
        self.assertContains(self.client.get(edit), 'data-venue-fields="manual" hidden disabled')

    def test_managers_publish_their_draft_once_it_is_complete(self):
        manager, stranger, admin = [UserProfileFactory() for _ in range(3)]
        admin.user.is_staff = admin.user.is_superuser = True
        admin.user.save()
        venue = LocationFactory()
        self.client.force_login(manager.user)
        self.client.post(reverse('festival-create'), {'name': 'Fiera', 'description': 'Weekend',
                                                         'venue_location': venue.pk, 'status': 'published'})
        festival = Festival.objects.get()
        self.assertFalse(festival.is_published)
        self.assertTrue(festival.can_manage(manager.user))
        # Who creates it owns it
        self.assertEqual(festival.creator, manager)
        self.assertTrue(festival.is_owner(manager.user))
        manage = reverse('festival-manage-data', args=[festival.slug])
        panel = reverse('festival-manage', args=[festival.slug])
        publish = reverse('festival-publish', args=[festival.slug])
        unpublish = reverse('festival-unpublish', args=[festival.slug])
        calendar = reverse('festival-calendar', args=[festival.slug])
        self.assertContains(self.client.get(manage), 'Weekend')
        # The panel says what is missing and the page leads there
        response = self.client.get(panel)
        self.assertContains(response, publish)
        self.assertEqual(len(response.context['missing_publish_requirements']), 1)  # no dates yet
        self.assertContains(self.client.get(festival.get_absolute_url()), panel)
        self.client.post(publish)
        festival.refresh_from_db()
        self.assertFalse(festival.is_published)
        self.client.force_login(stranger.user)
        self.assertNotContains(self.client.get(reverse('festival-list')), festival.name)
        self.assertEqual(self.client.get(festival.get_absolute_url()).status_code, 404)
        self.assertEqual(self.client.post(calendar, {'date': date(2030, 5, 3)}).status_code, 403)
        self.assertEqual(self.client.post(publish).status_code, 403)
        self.client.force_login(manager.user)
        # A date without its hours is not enough: the initiatives copy them
        self.client.post(calendar, {'date': date(2030, 5, 3)})
        self.client.post(publish)
        festival.refresh_from_db()
        self.assertFalse(festival.is_published)
        self.assertEqual(len(self.client.get(panel).context['missing_publish_requirements']), 1)
        self.client.post(calendar, {'date': date(2030, 5, 3), 'opening_time': '10:00', 'closing_time': '19:00'})
        with self.settings(ADMIN_PERSONAL_EMAIL='admin@example.com'):
            self.assertRedirects(self.client.post(publish), panel)
        festival.refresh_from_db()
        self.assertTrue(festival.is_published)
        self.assertEqual(festival.approved_by, manager.user)
        # The admin hears about it, to block an abusive one
        self.assertEqual(mail.outbox[-1].to, ['admin@example.com'])
        self.assertIn('Fiera', mail.outbox[-1].subject)
        self.assertContains(self.client.get(panel), unpublish)
        # Published, its dates keep their hours, as an event's
        response = self.client.post(calendar, {'date': date(2030, 5, 3), 'opening_time': '', 'closing_time': ''})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        self.assertFalse(festival.dates.filter(opening_time__isnull=True).exists())
        self.client.logout()
        self.assertContains(self.client.get(festival.get_absolute_url()), 'Fiera')
        # Back to draft by its managers, and published again
        self.client.force_login(manager.user)
        self.client.post(unpublish)
        festival.refresh_from_db()
        self.assertEqual(festival.status, Event.DRAFT)
        self.client.post(publish)
        festival.refresh_from_db()
        self.assertTrue(festival.is_published)
        # A festival an admin hid stays hidden: its managers can neither publish it nor unhide it
        festival.withdraw(admin.user, Event.BLOCKED)
        self.client.post(publish)
        self.client.post(unpublish)
        festival.refresh_from_db()
        self.assertEqual(festival.status, Event.BLOCKED)
        festival.withdraw(admin.user, Event.DRAFT)
        self.client.post(publish)
        self.client.logout()
        self.assertContains(self.client.get(festival.get_absolute_url()), 'Fiera')
        self.assertContains(self.client.get(reverse('festival-list')), 'Fiera')

    def test_names_of_other_pages_are_not_used_as_slug(self):
        festival = Festival.objects.create(name='New', status=Event.PUBLISHED)
        self.assertNotEqual(festival.slug, 'new')
        self.assertContains(self.client.get(festival.get_absolute_url()), 'New')

    def test_hero_names_the_city_once_whatever_its_case_in_the_address(self):
        festival = Festival.objects.create(
            name='Fiera', status=Event.PUBLISHED, venue_name='Padiglione', address='viale fiera 1, milano', city='Milano',
        )
        FestivalDate.objects.create(festival=festival, date=date(2030, 5, 3))
        response = self.client.get(festival.get_absolute_url())
        self.assertContains(response, 'Padiglione · viale fiera 1, milano</span>', html=False)
        self.assertNotContains(response, 'milano, Milano')

    def test_staff_permission_controls_draft_review_and_approval(self):
        festival = Festival.objects.create(
            name='Festival da approvare', description='Due giornate', venue_location=LocationFactory(),
        )
        FestivalDate.objects.create(festival=festival, date=date(2030, 5, 3), opening_time=time(10),
                                    closing_time=time(19))
        reviewer = UserProfileFactory(user__is_staff=True).user
        self.client.force_login(reviewer)
        index = reverse('festival-list')
        approve = reverse('festival-publish', args=[festival.slug])
        self.assertNotContains(self.client.get(index), festival.name)
        self.assertEqual(self.client.get(festival.get_absolute_url()).status_code, 404)
        self.assertEqual(self.client.post(approve).status_code, 403)

        reviewer.user_permissions.add(Permission.objects.get(
            content_type__app_label='webapp', codename='change_festival',
        ))
        self.assertContains(self.client.get(index), festival.name)
        self.assertContains(self.client.get(festival.get_absolute_url()), approve)
        self.assertEqual(self.client.get(reverse('festival-manage', args=[festival.slug])).status_code, 403)
        self.assertEqual(self.client.post(approve).status_code, 302)
        festival.refresh_from_db()
        self.assertEqual(festival.approved_by, reviewer)

    def test_admin_action_requires_a_complete_venue_and_records_approval(self):
        admin = UserProfileFactory(user__is_staff=True, user__is_superuser=True).user
        festival = Festival.objects.create(name='Festa', description='Giochi', venue_name='Sala civica')
        FestivalDate.objects.create(festival=festival, date=date(2030, 5, 3), opening_time=time(10),
                                    closing_time=time(19))
        self.client.force_login(admin)
        action = {'action': 'approve_publication', '_selected_action': [festival.pk]}
        index = reverse('admin:webapp_festival_changelist')
        self.assertEqual(self.client.post(index, action).status_code, 302)
        festival.refresh_from_db()
        self.assertFalse(festival.is_published)
        festival.address = 'Via Roma'
        festival.latitude, festival.longitude = 45, 11
        festival.save()
        self.assertEqual(self.client.post(index, action).status_code, 302)
        festival.refresh_from_db()
        self.assertTrue(festival.is_published)
        self.assertEqual(festival.approved_by, admin)
        self.assertIsNotNone(festival.approved_at)

    def test_admin_can_hide_a_published_festival_until_a_new_approval(self):
        admin = UserProfileFactory(user__is_staff=True, user__is_superuser=True).user
        festival = Festival.objects.create(name='Festa', description='Giochi', venue_location=LocationFactory())
        FestivalDate.objects.create(festival=festival, date=date(2030, 5, 3), opening_time=time(10),
                                    closing_time=time(19))
        index = reverse('admin:webapp_festival_changelist')

        def run(action):
            self.client.force_login(admin)
            self.client.post(index, {'action': action, '_selected_action': [festival.pk]})
            self.client.logout()
            festival.refresh_from_db()

        for action, status in (('back_to_draft', Event.DRAFT), ('block', Event.BLOCKED)):
            with self.subTest(action=action):
                run('approve_publication')
                self.assertTrue(festival.is_published)
                self.assertContains(self.client.get(festival.get_absolute_url()), 'Festa')
                run(action)
                self.assertEqual(festival.status, status)
                self.assertIsNone(festival.approved_by)
                self.assertIsNone(festival.approved_at)
                self.assertEqual(self.client.get(festival.get_absolute_url()).status_code, 404)
                self.assertNotContains(self.client.get(reverse('festival-list')), 'Festa')
        run('approve_publication')
        self.assertEqual(festival.status, Event.BLOCKED)
        run('back_to_draft')
        run('approve_publication')
        self.assertTrue(festival.is_published)

        reviewer = UserProfileFactory(user__is_staff=True).user
        with self.assertRaises(PermissionDenied):
            festival.withdraw(reviewer, Event.BLOCKED)

    def test_edit_hours_and_guard_the_last_public_day(self):
        manager = UserProfileFactory()
        admin = UserProfileFactory(user__is_staff=True, user__is_superuser=True).user
        festival = Festival.objects.create(name='Festa', description='Giochi', venue_location=LocationFactory())
        festival.managers.add(manager)
        day = FestivalDate.objects.create(festival=festival, date=date(2030, 5, 3), opening_time=time(9),
                                         closing_time=time(19))
        festival.publish(admin)
        self.client.force_login(manager.user)
        edit = reverse('festival-manage-dates', args=[festival.slug])
        calendar = reverse('festival-calendar', args=[festival.slug])
        # Each date with its hours to change in place (components/dates_manager.html)
        response = self.client.get(edit)
        self.assertContains(response, 'value="09:00"')
        self.assertContains(response, f'name="remove" value="{day.pk}"')
        self.client.post(calendar, {'date': day.date, 'opening_time': '10:30', 'closing_time': '17:00'})
        day.refresh_from_db()
        self.assertEqual((day.opening_time, day.closing_time), (time(10, 30), time(17)))
        self.assertEqual(festival.dates.count(), 1)
        self.client.post(calendar, {'remove': day.pk})
        self.assertTrue(festival.dates.filter(pk=day.pk).exists())
        with self.assertRaises(ValidationError), transaction.atomic():
            festival.dates.all().delete()

    def test_profile_merge_transfers_festival_management(self):
        keeper, duplicate = UserProfileFactory(), UserProfileFactory()
        keeper.user.set_password('local-merge-password')
        keeper.user.save(update_fields=['password'])
        festival = Festival.objects.create(name='Festa', creator=duplicate)
        festival.managers.add(duplicate)
        merge_accounts(keeper.pk, duplicate.pk)
        self.assertEqual(list(festival.managers.all()), [keeper])
        festival.refresh_from_db()
        self.assertEqual(festival.creator, keeper)
