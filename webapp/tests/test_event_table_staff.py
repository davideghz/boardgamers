"""Who creates and runs the tables of an event (`Event.table_creation_access`): its managers, and, as
the event chooses, its table staff, the members of the organizing location or anyone (the default),
each on their own tables only."""
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import LocationFactory, TableFactory, UserProfileFactory
from webapp.models import Event, EventDate, Location, LocationAccess, Membership, Table, UserProfile
from webapp.services.tables import can_manage_roster
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.access_matrix import add_membership
from webapp.tests.test_location_table_access import italian

FOLLOWS = Event.TABLES_AS_LOCATION
MANAGERS, MEMBERS = Location.PERM_MANAGERS_ONLY, Location.PERM_MEMBERS_ONLY
ANYONE = Location.PERM_ANYONE


class EventTableStaffTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.location = LocationFactory(creator=UserProfileFactory(), enable_membership=True)
        cls.manager = UserProfileFactory()
        cls.location.managers.add(cls.manager)
        cls.staff, cls.other_staff, cls.member, cls.pending, cls.outsider = [UserProfileFactory() for _ in range(5)]
        add_membership(cls.location, cls.member, Membership.ACTIVE)
        add_membership(cls.location, cls.pending, Membership.PENDING)
        cls.day = timezone.localdate() + timedelta(days=7)
        cls.event = Event.objects.create(
            name='Fiera', creator=cls.location.creator, status=Event.PUBLISHED,
            organizer_location=cls.location, venue_location=cls.location)
        EventDate.objects.create(event=cls.event, date=cls.day)
        cls.event.allowed_table_creators.add(cls.staff, cls.other_staff)

    def set_permission(self, permission, **fields):
        Event.objects.filter(pk=self.event.pk).update(table_creation_permission=permission, **fields)
        self.event.refresh_from_db()

    def table_by(self, author):
        return TableFactory(location=None, event=self.event, author=author, date=self.day)


class TableCreationAccessTest(EventTableStaffTestCase):
    def test_each_choice_lets_in_its_people(self):
        expected = {
            # The table staff whatever the choice
            MANAGERS: {'staff': None, 'member': LocationAccess.MANAGERS_ONLY},
            MEMBERS: {'staff': None, 'member': None, 'pending': LocationAccess.MEMBERSHIP_PENDING,
                      'outsider': LocationAccess.MEMBERS_ONLY},
            ANYONE: {'staff': None, 'member': None, 'pending': None, 'outsider': None},
        }
        for permission, reasons in expected.items():
            self.set_permission(permission)
            for name, reason in {'manager': None, 'outsider': LocationAccess.MANAGERS_ONLY, **reasons}.items():
                with self.subTest(permission=permission, profile=name):
                    access = self.event.table_creation_access(getattr(self, name))
                    self.assertEqual(access.reason, reason)
                    self.assertEqual(self.event.can_create_table(getattr(self, name)), reason is None)
        self.assertEqual(self.event.table_creation_access(None).reason, LocationAccess.LOGIN)

    def test_a_superuser_always_creates_tables(self):
        admin = UserProfileFactory(user__is_superuser=True)
        for status in (Event.PUBLISHED, Event.DRAFT):
            for permission in (FOLLOWS, MANAGERS, MEMBERS, ANYONE):
                self.set_permission(permission, status=status)
                with self.subTest(status=status, permission=permission):
                    self.assertTrue(self.event.can_create_table(admin))
        self.set_permission(MANAGERS, status=Event.PUBLISHED)
        self.client.force_login(admin.user)
        create_url = reverse('event-table-create', args=[self.event.slug])
        for view in ('event_detail', 'event-program'):  # the page and the program agree
            with self.subTest(view=view):
                self.assertContains(self.client.get(reverse(view, args=[self.event.slug])), create_url)
        self.assertEqual(self.client.get(create_url).status_code, 200)

    def test_only_the_managers_while_the_event_is_a_draft(self):
        for permission in (MEMBERS, ANYONE):
            self.set_permission(permission, status=Event.DRAFT)
            with self.subTest(permission=permission):
                self.assertFalse(self.event.can_create_table(self.staff))
                self.assertFalse(self.event.can_create_table(self.member))
                self.assertFalse(self.event.can_create_table(self.outsider))
                self.assertTrue(self.event.can_create_table(self.manager))

    def test_nobody_in_an_event_without_tables(self):
        for permission in (MANAGERS, MEMBERS, ANYONE, FOLLOWS):
            self.set_permission(permission, table_booking_enabled=False)
            for name in ('manager', 'staff', 'member', 'outsider'):
                with self.subTest(permission=permission, profile=name):
                    self.assertEqual(self.event.table_creation_access(getattr(self, name)).reason,
                                     LocationAccess.NO_TABLES)
        self.client.force_login(self.manager.user)
        self.client.post(reverse('event-table-create', args=[self.event.slug]))
        self.assertFalse(self.event.tables.exists())

    def test_a_new_event_follows_its_location(self):
        event = Event.objects.create(name='Nuovo', organizer_location=self.location, status=Event.PUBLISHED)
        self.assertEqual((event.table_creation_permission, event.table_join_permission), (FOLLOWS, FOLLOWS))
        event.allowed_table_creators.add(self.staff)
        allowed = {ANYONE: {'manager', 'staff', 'member', 'outsider'}, MEMBERS: {'manager', 'staff', 'member'},
                   MANAGERS: {'manager', 'staff'}}
        for permission, names in allowed.items():
            Location.objects.filter(pk=self.location.pk).update(table_creation_permission=permission)
            event = Event.objects.get(pk=event.pk)
            with self.subTest(permission=permission):
                self.assertEqual({name for name in ('manager', 'staff', 'member', 'outsider')
                                  if event.can_create_table(getattr(self, name))}, names)
        # Its own choice wins, also when more open than the location's
        Event.objects.filter(pk=event.pk).update(table_creation_permission=ANYONE)
        self.assertTrue(Event.objects.get(pk=event.pk).can_create_table(self.outsider))

    def test_anyone_stops_at_the_members_where_the_events_are_for_them(self):
        Location.objects.filter(pk=self.location.pk).update(event_join_permission=MEMBERS)
        event = Event.objects.get(pk=self.event.pk)
        for name, reason in {'manager': None, 'staff': None, 'member': None,
                             'pending': LocationAccess.MEMBERSHIP_PENDING,
                             'outsider': LocationAccess.MEMBERS_ONLY}.items():
            with self.subTest(name):
                self.assertEqual(event.table_creation_access(getattr(self, name)).reason, reason)

    def test_a_legacy_event_lets_its_table_staff_in_whatever_the_choice(self):
        legacy = Event.objects.create(name='Legacy', creator=self.manager, status=Event.DRAFT)
        legacy.allowed_table_creators.add(self.staff)
        self.assertTrue(legacy.can_create_table(self.staff))
        self.assertTrue(legacy.can_create_table(self.manager))
        self.assertFalse(legacy.can_create_table(self.member))


class OwnTablesTest(EventTableStaffTestCase):
    def setUp(self):
        self.set_permission(MANAGERS)
        self.own, self.others = self.table_by(self.staff), self.table_by(self.other_staff)

    def test_the_staff_runs_its_own_tables_and_the_managers_all_of_them(self):
        self.assertTrue(can_manage_roster(self.staff, self.own))
        self.assertFalse(can_manage_roster(self.staff, self.others))
        self.assertTrue(can_manage_roster(self.manager, self.others))

    def test_who_leaves_the_staff_keeps_running_their_tables(self):
        self.event.allowed_table_creators.remove(self.staff)
        self.assertFalse(self.event.can_create_table(self.staff))
        self.assertTrue(can_manage_roster(self.staff, self.own))
        self.assertEqual(self.edit(self.staff, self.own).status_code, 200)
        self.assertFalse(can_manage_roster(self.staff, self.others))
        self.assertTrue(can_manage_roster(self.manager, self.own))

    def test_an_author_keeps_their_table_when_the_location_changes_its_permissions(self):
        self.set_permission(FOLLOWS)
        Location.objects.filter(pk=self.location.pk).update(table_creation_permission=ANYONE)
        table = self.table_by(self.outsider)
        Location.objects.filter(pk=self.location.pk).update(table_creation_permission=MANAGERS)
        table = Table.objects.get(pk=table.pk)
        self.assertFalse(table.event.can_create_table(self.outsider))
        self.assertTrue(can_manage_roster(self.outsider, table))

    def test_a_member_runs_the_tables_they_opened(self):
        self.set_permission(MEMBERS)
        table = self.table_by(self.member)
        self.assertTrue(can_manage_roster(self.member, table))
        Membership.objects.filter(member__user_profile=self.member).update(status=Membership.PENDING)
        self.assertFalse(self.event.can_create_table(self.member))
        self.assertTrue(can_manage_roster(self.member, table))

    def edit(self, profile, table):
        self.client.force_login(profile.user)
        return self.client.get(reverse('event-table-update', args=[self.event.slug, table.slug]))

    def test_the_edit_page_follows_the_same_rule(self):
        self.assertEqual(self.edit(self.staff, self.own).status_code, 200)
        self.assertRedirects(self.edit(self.staff, self.others),
                             reverse('event_table_detail', args=[self.event.slug, self.others.slug]))
        self.assertEqual(self.edit(self.manager, self.others).status_code, 200)

    def detail(self, profile, table):
        self.client.force_login(profile.user)
        return self.client.get(reverse('event_table_detail', args=[self.event.slug, table.slug]))

    def test_the_table_page_offers_edit_and_phones_to_who_runs_it(self):
        edit_url = reverse('event-table-update', args=[self.event.slug, self.own.slug])
        response = self.detail(self.staff, self.own)
        self.assertContains(response, edit_url)
        self.assertTrue(response.context['can_view_player_phones'])
        response = self.detail(self.staff, self.others)
        self.assertNotContains(response, reverse('event-table-update', args=[self.event.slug, self.others.slug]))
        self.assertFalse(response.context['can_view_player_phones'])
        self.assertTrue(self.detail(self.manager, self.own).context['can_view_player_phones'])

    def test_the_staff_creates_a_table(self):
        self.client.force_login(self.staff.user)
        url = reverse('event-table-create', args=[self.event.slug])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {
            'title': 'Demo', 'description': '', 'date': self.day.isoformat(), 'time': '21:00',
            'min_players': 2, 'max_players': 4, 'event': self.event.pk,
            'links-TOTAL_FORMS': 0, 'links-INITIAL_FORMS': 0,
        })
        table = Table.objects.get(event=self.event, title='Demo')
        self.assertEqual(table.author, self.staff)
        self.client.force_login(self.member.user)
        self.assertRedirects(self.client.get(url), reverse('event_detail', args=[self.event.slug]))

    def test_anyone_creates_a_table_once_their_email_is_verified(self):
        self.set_permission(ANYONE)
        self.client.force_login(self.outsider.user)
        url = reverse('event-table-create', args=[self.event.slug])
        self.assertEqual(self.client.get(url).status_code, 200)
        UserProfile.objects.filter(pk=self.outsider.pk).update(is_email_verified=False)
        self.assertRedirects(self.client.get(url), reverse('event_detail', args=[self.event.slug]))
        self.client.logout()
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")


class ManageTableCreationTest(EventTableStaffTestCase):
    def url(self, event=None):
        return reverse('event-manage-table-creators', args=[(event or self.event).slug])

    def test_the_managers_choose_and_fill_the_table_staff(self):
        self.client.force_login(self.manager.user)
        for creation, join in ((MANAGERS, MEMBERS), (MEMBERS, ANYONE), (ANYONE, FOLLOWS), (FOLLOWS, FOLLOWS)):
            with self.subTest(creation=creation, join=join):
                self.client.post(self.url(), {'table_creation_permission': creation, 'table_join_permission': join})
                self.event.refresh_from_db()
                self.assertEqual((self.event.table_creation_permission, self.event.table_join_permission),
                                 (creation, join))
                # The staff has its place whatever the choice
                self.assertContains(self.client.get(self.url()), italian('Add to the table staff'))

        self.client.post(self.url(), {'table_creator': self.member.pk})
        self.assertTrue(self.event.allowed_table_creators.filter(pk=self.member.pk).exists())
        self.client.post(reverse('event-manage-table-creator-remove', args=[self.event.slug, self.member.pk]))
        self.assertFalse(self.event.allowed_table_creators.filter(pk=self.member.pk).exists())

    def test_members_need_membership_requests(self):
        Location.objects.filter(pk=self.location.pk).update(enable_membership=False)
        self.set_permission(MANAGERS)
        self.client.force_login(self.manager.user)
        for name in ('table_creation_permission', 'table_join_permission'):
            response = self.client.post(self.url(), {
                'table_creation_permission': MANAGERS, 'table_join_permission': FOLLOWS, name: MEMBERS})
            self.assertIn(name, response.context['permission_form'].errors)
        self.event.refresh_from_db()
        self.assertEqual(self.event.table_creation_permission, MANAGERS)

    def test_the_table_staff_does_not_manage_it(self):
        self.client.force_login(self.staff.user)
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.assertEqual(self.client.post(self.url(), {'table_creation_permission': MEMBERS}).status_code, 403)

    def test_a_legacy_event_has_its_staff_without_the_choice(self):
        legacy = Event.objects.create(name='Legacy', creator=self.manager)
        self.client.force_login(self.manager.user)
        response = self.client.get(self.url(legacy))
        self.assertContains(response, italian('Add to the table staff'))
        self.assertNotContains(response, 'name="table_creation_permission"')


class TableStaffPersonasTest(TestCase):
    """«Evento Demo» lets its table staff in: the member creates tables there, the player does not."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_who_is_offered_to_create_a_table_on_the_event_page(self):
        event = self.data.event
        create_url = reverse('event-table-create', args=[event.slug])
        for persona, offered in (('manager', True), ('member', True), ('player', False), ('newcomer', False)):
            with self.subTest(persona):
                self.client.force_login(self.data.profile(persona).user)
                response = self.client.get(reverse('event_detail', args=[event.slug]))
                (self.assertContains if offered else self.assertNotContains)(response, create_url)

    def test_an_event_with_the_default_offers_it_to_whoever_signed_in(self):
        event = self.data.library_event
        create_url = reverse('event-table-create', args=[event.slug])
        for persona in ('manager', 'member', 'player', 'newcomer'):
            with self.subTest(persona):
                self.client.force_login(self.data.profile(persona).user)
                self.assertContains(self.client.get(reverse('event_detail', args=[event.slug])), create_url)
        self.client.logout()
        self.assertNotContains(self.client.get(reverse('event_detail', args=[event.slug])), create_url)

    def test_the_management_panel_says_who_creates_tables(self):
        self.client.force_login(self.data.manager.user)
        response = self.client.get(reverse('event-manage', args=[self.data.event.slug]))
        self.assertContains(response, reverse('event-manage-table-creators', args=[self.data.event.slug]))
        self.assertContains(response, f"{italian('Owners and managers only')} · 1")  # its table staff
