from datetime import timedelta
from urllib.parse import urlencode

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.html import escape

from webapp.models import Event, LocationGame, LocationGameLoan, LocationGameTag, Membership
from webapp.services.manager_todo import OVERDUE_LOANS, manager_todo
from webapp.services.ui_personas import CLUB_GAMES, seed_ui_personas
from webapp.tests.test_location_table_access import italian

AT_HOME, ON_LOAN = CLUB_GAMES[:2]  # seed_ui_personas: Agricola at the member's home, Brass on loan


class LibraryManageTest(TestCase):
    """A library's management pages, a location's and an event's, built from the components: the
    page header with the count and «Aggiungi gioco», whether visitors see it and the library's other
    pages (settings, tags, imports and exports), the games as one row
    (partials/_library_manage_row.html) searched on the server and paged, «In prestito» among them
    with «In ritardo» as status_badge, empty_state; a game's page with page_header, the shared picker
    and actions, its past loans, its removal in the danger zone with confirm_dialog. One tile of the
    panel leads to it, «Gestisci» on the public page too. Only the managers get in."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.circolo = cls.data.circolo
        cls.manage_url = reverse('location-manage-games', args=[cls.circolo.slug])
        cls.event_url = reverse('event-manage-games', args=[cls.data.library_event.slug])

    def setUp(self):
        self.client.force_login(self.data.manager.user)

    def names(self, response):
        return [lg.game.name for lg in response.context['location_games']]

    def test_only_the_managers_get_in(self):
        for persona in ('newcomer', 'player', 'member', 'organizer'):
            with self.subTest(persona=persona):
                self.client.force_login(self.data.profile(persona).user)
                self.assertEqual(self.client.get(self.manage_url).status_code, 403)

    def test_the_list_is_made_of_components(self):
        for url in (self.manage_url, self.event_url):
            with self.subTest(url=url):
                response = self.client.get(url)
                html = response.content.decode()
                self.assertIn('rounded-full bg-surface-input px-2.5', html)  # page_header's count
                self.assertTemplateUsed(response, 'partials/_library_tools.html')
                self.assertTemplateUsed(response, 'partials/_library_manage_row.html')
                self.assertNotIn('id="tags-list"', html)  # the tags have their own page
                self.assertNotIn('id="game-search"', html)  # no more filtering in the browser

    def test_each_game_says_whose_and_where_it_is(self):
        html = self.client.get(self.manage_url).content.decode()
        self.assertIn(italian("At member's home"), html)
        self.assertIn(italian('On loan'), html)
        self.assertIn('Demo Socio', html)  # the owner of the game at home

    def test_search_by_game_owner_or_tag_on_the_server(self):
        tag = LocationGameTag.objects.create(location=self.circolo, name='Pesante')
        LocationGame.objects.get(location=self.circolo, game__name='Concordia').tags.add(tag)
        self.assertEqual(self.names(self.client.get(self.manage_url, {'q': 'wing'})), ['Wingspan'])
        self.assertEqual(self.names(self.client.get(self.manage_url, {'q': 'socio'})), [AT_HOME])
        self.assertEqual(self.names(self.client.get(self.manage_url, {'q': 'pesante'})), ['Concordia'])
        response = self.client.get(self.manage_url, {'q': 'nothing like this'})
        self.assertContains(response, italian('No games found.'))
        self.assertContains(response, f'href="{self.manage_url}"')  # «Azzera»

    def test_the_library_leads_to_its_other_pages(self):
        response = self.client.get(self.manage_url)
        for name in ('location-manage-games-settings', 'location-manage-game-tags', 'location-manage-games-transfer'):
            self.assertContains(response, f'href="{reverse(name, args=[self.circolo.slug])}"', count=1)
        self.assertNotContains(response, 'popovertarget="page-more"')  # no «Altro ▾» any more
        # Each comes back to it
        for name in ('location-manage-games-settings', 'location-manage-game-tags', 'location-manage-games-transfer'):
            with self.subTest(name=name):
                page = self.client.get(reverse(name, args=[self.circolo.slug]))
                self.assertContains(page, f'href="{self.manage_url}"')

    def test_the_imports_and_the_exports_have_their_page(self):
        response = self.client.get(reverse('location-manage-games-transfer', args=[self.circolo.slug]))
        for name in ('location-games-bgg-import', 'location-games-csv-import', 'location-games-csv',
                     'location-game-loans-csv'):
            self.assertContains(response, f'href="{reverse(name, args=[self.circolo.slug])}"', count=1)
        export = self.client.get(reverse('location-game-loans-csv', args=[self.circolo.slug]))
        self.assertTrue(export.content.startswith(b'\xef\xbb\xbf'))
        self.assertIn(ON_LOAN, export.content.decode())
        self.client.force_login(self.data.member.user)
        self.assertEqual(self.client.get(reverse('location-manage-games-transfer', args=[self.circolo.slug])).status_code, 403)
        self.assertEqual(self.client.get(reverse('location-game-loans-csv', args=[self.circolo.slug])).status_code, 403)

    def test_the_games_on_loan_are_a_filter(self):
        response = self.client.get(self.manage_url, {'status': 'on_loan'})
        self.assertEqual(self.names(response), [ON_LOAN])
        loan = response.context['location_games'][0].loan
        self.assertContains(response, f'action="{reverse("location-game-loan-return", args=[self.circolo.slug, loan.uuid])}"')
        # The return comes back to the same list
        response = self.client.post(reverse('location-game-loan-return', args=[self.circolo.slug, loan.uuid]),
                                    {'next': f'{self.manage_url}?status=on_loan'})
        self.assertRedirects(response, f'{self.manage_url}?status=on_loan')
        self.assertEqual(self.names(self.client.get(self.manage_url, {'status': 'on_loan'})), [])
        # Never elsewhere
        loan = LocationGameLoan.objects.create(location=self.circolo, location_game=loan.location_game,
                                               member=loan.member, due_date=timezone.localdate())
        response = self.client.post(reverse('location-game-loan-return', args=[self.circolo.slug, loan.uuid]),
                                    {'next': 'https://example.com/'})
        self.assertRedirects(response, self.manage_url)
        # The old page of the loans leads here
        self.assertRedirects(self.client.get(reverse('location-manage-game-loans', args=[self.circolo.slug])),
                             f'{self.manage_url}?status=on_loan')

    def test_without_loans_no_filter_for_them(self):
        LocationGameLoan.objects.filter(location=self.circolo).update(returned_at=timezone.now())
        self.circolo.enable_game_loans = False
        self.circolo.save(update_fields=['enable_game_loans'])
        self.assertNotIn('on_loan', self.client.get(self.manage_url).context['statuses'])

    def test_the_settings_save_the_visibility_and_the_loans(self):
        url = reverse('location-manage-games-settings', args=[self.circolo.slug])
        response = self.client.get(url)
        self.assertTemplateUsed(response, 'components/switch_field.html')
        for name in ('enable_public_games', 'enable_game_loans', 'game_loan_days', 'enable_member_game_loans'):
            self.assertContains(response, f'name="{name}"')
        self.assertTrue(self.client.post(url, {'game_loan_days': 0}).context['form'].errors)
        response = self.client.post(url, {'enable_game_loans': 'on', 'game_loan_days': 10})
        self.assertRedirects(response, self.manage_url)
        self.circolo.refresh_from_db()
        self.assertFalse(self.circolo.enable_public_games)
        self.assertTrue(self.circolo.enable_game_loans)
        self.assertEqual(self.circolo.game_loan_days, 10)
        self.client.force_login(self.data.member.user)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_loans_need_the_membership_requests(self):
        # The Negozio takes no membership requests: no loans, and its page says why
        negozio = self.data.negozio
        url = reverse('location-manage-games-settings', args=[negozio.slug])
        response = self.client.get(url)
        for name in ('enable_game_loans', 'enable_member_game_loans', 'show_game_loan_borrower'):
            self.assertTrue(response.context['form'].fields[name].disabled, name)
        self.assertContains(response, italian(
            'Loans go to members: to enable them, activate membership requests for your location.'))
        self.assertContains(response, f'href="{reverse("location-manage-members", args=[negozio.slug])}"')
        data = {'enable_game_loans': 'on', 'enable_member_game_loans': 'on', 'show_game_loan_borrower': 'on',
                'game_loan_days': 7}
        self.assertRedirects(self.client.post(url, data), reverse('location-manage-games', args=[negozio.slug]))
        negozio.refresh_from_db()
        self.assertEqual((negozio.enable_game_loans, negozio.enable_member_game_loans,
                          negozio.show_game_loan_borrower), (False, False, False))
        # The Circolo takes them: its loans can be turned on and off
        response = self.client.get(reverse('location-manage-games-settings', args=[self.circolo.slug]))
        self.assertFalse(response.context['form'].fields['enable_game_loans'].disabled)
        self.assertNotContains(response, italian(
            'Loans go to members: to enable them, activate membership requests for your location.'))

    def test_recording_a_loan_without_members_says_why(self):
        game = self.circolo.location_games.filter(
            owner_member=None, physical_location=LocationGame.AT_ASSOCIATION, loans=None).first()
        url = reverse('location-game-loan-create', args=[self.circolo.slug, game.uuid])
        message = italian('No members with a valid membership')
        response = self.client.get(url)
        self.assertNotContains(response, message)
        self.assertContains(response, 'name="due_date"')
        Membership.objects.filter(member__location=self.circolo).update(status=Membership.REJECTED)
        response = self.client.get(url)
        self.assertContains(response, message)
        self.assertContains(response, f'href="{reverse("location-manage-members", args=[self.circolo.slug])}"')
        self.assertNotContains(response, 'name="due_date"')

    def test_the_members_loans_and_the_borrower_follow_the_loans(self):
        url = reverse('location-manage-games-settings', args=[self.circolo.slug])
        self.client.post(url, {'enable_member_game_loans': 'on', 'show_game_loan_borrower': 'on', 'game_loan_days': 7})
        self.circolo.refresh_from_db()
        self.assertEqual((self.circolo.enable_game_loans, self.circolo.enable_member_game_loans,
                          self.circolo.show_game_loan_borrower), (False, False, False))
        self.client.post(url, {'enable_game_loans': 'on', 'enable_member_game_loans': 'on',
                               'show_game_loan_borrower': 'on', 'game_loan_days': 7})
        self.circolo.refresh_from_db()
        self.assertEqual((self.circolo.enable_game_loans, self.circolo.enable_member_game_loans,
                          self.circolo.show_game_loan_borrower), (True, True, True))

    def test_the_search_matches_the_whole_query(self):
        # A word of it alone no longer matches an owner: «Socio» is in «Demo Socio»
        self.assertEqual(self.names(self.client.get(self.manage_url, {'q': 'Socio Wingspan'})), [])
        self.assertEqual(self.names(self.client.get(self.manage_url, {'q': 'demo socio'})), [AT_HOME])

    def test_a_games_page_goes_back_to_the_same_place_of_the_list(self):
        title = LocationGame.objects.get(location=self.circolo, game__name='Wingspan')
        detail_url = reverse('location-game-detail', args=[self.circolo.slug, title.uuid])
        self.assertContains(self.client.get(self.manage_url, {'q': 'wing'}), f'href="{detail_url}?q=wing"')
        response = self.client.get(detail_url, {'q': 'wing', 'page': '1'})
        self.assertContains(response, f'href="{self.manage_url}?q=wing&amp;page=1"')  # back and «Annulla»
        self.assertContains(response, f'action="{detail_url}?q=wing&amp;page=1"')
        delete_url = reverse('location-delete-game', args=[self.circolo.slug, title.uuid])
        self.assertRedirects(self.client.post(f'{delete_url}?q=wing&page=1'), f'{self.manage_url}?q=wing&page=1')
        entry = self.data.library_event.games.order_by('pk').first()
        event_list = reverse('event-manage-games', args=[self.data.library_event.slug])
        entry_url = reverse('event-manage-game-detail', args=[self.data.library_event.slug, entry.uuid])
        self.assertContains(self.client.get(event_list, {'q': entry.game.name}),
                            f'href="{entry_url}?{urlencode({"q": entry.game.name})}"')
        self.assertContains(self.client.get(entry_url, {'page': '2'}), f'href="{event_list}?page=2"')

    def test_the_picker_keeps_the_chosen_game_after_an_error(self):
        game = LocationGame.objects.get(location=self.circolo, game__name='Wingspan').game
        response = self.client.post(reverse('location-add-game', args=[self.circolo.slug]),
                                    {'game': game.pk, 'ownership': 'nonsense'})
        self.assertEqual(response.context['form'].selected_game, game)

    def test_the_event_state_says_why_it_is_hidden(self):
        event = self.data.library_event  # the Negozio's, on its library
        event.enable_public_games, event.catalog_mode = True, Event.CATALOG_LOCATION
        event.save(update_fields=['enable_public_games', 'catalog_mode'])
        organizer = event.organizer_location
        organizer.enable_public_games = False
        organizer.save(update_fields=['enable_public_games'])
        response = self.client.get(self.event_url)
        self.assertContains(response, escape(italian('The event catalog stays hidden while the organizing location library is private.')))
        html = response.content.decode()
        with translation.override('it'):
            self.assertIn(translation.pgettext('library', 'Private'), html[html.index('<h1'):html.index('</h1>')])

    def test_the_state_is_a_badge_by_the_title(self):
        with translation.override('it'):
            public, private = translation.pgettext('library', 'Public'), translation.pgettext('library', 'Private')
        badge = 'rounded-full px-2 py-0.5 text-[11px]'
        html = self.client.get(self.manage_url).content.decode()
        h1 = html[html.index('<h1'):html.index('</h1>')]
        self.assertIn(public, h1)
        self.assertIn(badge, h1)
        self.assertContains(self.client.get(self.manage_url), f'href="{reverse("location-games", args=[self.circolo.slug])}"')
        self.circolo.enable_public_games = False
        self.circolo.save(update_fields=['enable_public_games'])
        html = self.client.get(self.manage_url).content.decode()
        self.assertIn(private, html[html.index('<h1'):html.index('</h1>')])
        self.assertIn(italian('Preview'), html)  # the managers see the private page too
        # Changed in the settings only: no form on the list for it
        self.assertNotIn('name="enabled"', html)

    def test_the_most_used_tools_come_first(self):
        for url, settings, public in (
                (self.manage_url, reverse('location-manage-games-settings', args=[self.circolo.slug]),
                 reverse('location-games', args=[self.circolo.slug])),
                (self.event_url, reverse('event-manage-games-settings', args=[self.data.library_event.slug]),
                 reverse('event-games', args=[self.data.library_event.slug]))):
            with self.subTest(url=url):
                links = [tool['url'] for tool in self.client.get(url).context['tools']]
                self.assertEqual((links[0], links[-1]), (settings, public))

    def test_the_tags_have_their_page(self):
        url = reverse('location-manage-game-tags', args=[self.circolo.slug])
        self.assertContains(self.client.get(url), 'id="tags-list"')
        response = self.client.post(reverse('location-game-tag-add', args=[self.circolo.slug]), {'name': 'Pesante'})
        self.assertRedirects(response, url)
        self.assertTrue(self.circolo.game_tags.filter(name='Pesante').exists())

    def test_the_panel_says_what_the_library_holds(self):
        response = self.client.get(reverse('location-manage', args=[self.circolo.slug]))
        self.assertEqual(response.context['library_games'], len(CLUB_GAMES))
        self.assertEqual(response.context['open_loans'], 1)
        # One tile, the library's
        self.assertContains(response, f'href="{self.manage_url}"', count=1)
        for name in ('location-manage-game-tags', 'location-manage-games-settings'):
            self.assertNotContains(response, f'href="{reverse(name, args=[self.circolo.slug])}"')
        with translation.override('it'):
            self.assertContains(response, translation.pgettext('library', 'Public'))

    def test_the_event_library_has_the_same_pages(self):
        event = self.data.library_event
        settings_url = reverse('event-manage-games-settings', args=[event.slug])
        self.assertContains(self.client.get(self.event_url), f'href="{settings_url}"')
        response = self.client.get(settings_url)
        self.assertContains(response, 'name="enable_public_games"')
        self.assertContains(response, 'name="catalog_mode"')  # a location organizes it
        self.assertContains(self.client.get(reverse('event-manage-game-tags', args=[event.slug])), 'id="tags-list"')
        self.assertRedirects(self.client.post(settings_url, {}), self.event_url)
        panel = self.client.get(reverse('event-manage', args=[event.slug]))
        self.assertContains(panel, f'href="{self.event_url}"')
        self.assertNotContains(panel, f'href="{settings_url}"')

    def test_the_catalog_is_chosen_in_the_library_settings_only(self):
        event = self.data.library_event  # the Negozio's
        self.assertNotContains(self.client.get(reverse('event-manage-data', args=[event.slug])), 'name="catalog_mode"')
        url = reverse('event-manage-games-settings', args=[event.slug])
        self.client.post(url, {'catalog_mode': Event.CATALOG_SELECTED})
        event.refresh_from_db()
        self.assertEqual(event.catalog_mode, Event.CATALOG_SELECTED)
        self.assertFalse(event.enable_public_games)

    def test_a_games_page_removes_it_through_a_confirm_dialog(self):
        title = LocationGame.objects.get(location=self.circolo, game__name='Wingspan')
        response = self.client.get(reverse('location-game-detail', args=[self.circolo.slug, title.uuid]))
        delete_url = reverse('location-delete-game', args=[self.circolo.slug, title.uuid])
        self.assertContains(response, '<dialog id="delete-dialog"')
        self.assertContains(response, f'action="{delete_url}"')
        self.assertContains(response, "document.getElementById('delete-dialog').showModal()")
        self.assertTemplateUsed(response, 'partials/_danger_zone.html')
        self.assertTemplateUsed(response, 'partials/_library_game_picker.html')
        entry = self.data.library_event.games.order_by('pk').first()
        response = self.client.get(reverse('event-manage-game-detail', args=[self.data.library_event.slug, entry.uuid]))
        self.assertContains(response, '<dialog id="delete-dialog"')
        self.assertContains(response, 'name="add_another"', count=0)  # only when adding one

    def test_the_public_page_leads_its_managers_here(self):
        public_url = reverse('location-games', args=[self.circolo.slug])
        self.circolo.enable_public_games = False
        self.circolo.save(update_fields=['enable_public_games'])
        response = self.client.get(public_url)  # private, still theirs to see
        self.assertTemplateUsed(response, 'components/action_bar.html')
        self.assertContains(response, f'href="{self.manage_url}"')
        self.assertContains(response, italian('The library is not visible to the public.'))
        self.assertEqual(self.client.get(public_url, {'as': 'visitor'}).status_code, 404)
        self.circolo.enable_public_games = True
        self.circolo.save(update_fields=['enable_public_games'])
        self.assertNotContains(self.client.get(public_url, {'as': 'visitor'}), f'href="{self.manage_url}"')
        # The location's page has «Vedi tutti» under its games, and no management link by them
        detail = self.client.get(reverse('location-detail', args=[self.circolo.slug])).content.decode()
        section = detail[detail.index('id="location-library"'):]
        section = section[:section.index('</section>')]
        self.assertLess(section.index('</ul>'), section.index(reverse('location-games', args=[self.circolo.slug])))
        self.assertNotIn(self.manage_url, section)
        self.client.force_login(self.data.member.user)
        self.assertNotContains(self.client.get(public_url), f'href="{self.manage_url}"')
        event = self.data.library_event
        self.client.force_login(self.data.manager.user)
        self.assertContains(self.client.get(reverse('event-games', args=[event.slug])), f'href="{self.event_url}"')

    def test_a_games_page_lists_its_past_loans(self):
        loan = LocationGameLoan.objects.get(location=self.circolo, returned_at__isnull=True)
        self.client.post(reverse('location-game-loan-return', args=[self.circolo.slug, loan.uuid]))
        response = self.client.get(reverse('location-game-detail', args=[self.circolo.slug, loan.location_game.uuid]))
        self.assertEqual(response.context['past_loans'], [loan])
        self.assertContains(response, italian('Past loans'))

    def test_the_overdue_loans_say_so(self):
        LocationGameLoan.objects.filter(location=self.circolo).update(due_date=timezone.localdate() - timedelta(days=1))
        response = self.client.get(self.manage_url, {'status': 'on_loan'})
        self.assertContains(response, 'bg-danger-soft text-danger')  # status_badge "overdue"
        # They wait for the managers, on the panel and at home
        overdue = [item for item in manager_todo({self.circolo.pk}) if item.key == OVERDUE_LOANS]
        self.assertEqual([(item.count, item.url) for item in overdue], [(1, reverse(
            'location-manage-games', args=[self.circolo.slug], query={'status': 'on_loan'}))])
        panel = self.client.get(reverse('location-manage', args=[self.circolo.slug]))
        self.assertContains(panel, overdue[0].url)


#: The library's templates, which take the site's buttons, tokens and icons
LIBRARY_TEMPLATES = (
    'components/game_card.html', 'locations/location_manage_games.html', 'locations/location_manage_game_detail.html',
    'locations/location_manage_games_transfer.html', 'locations/location_game_loan_checkout.html',
    'locations/_manage_game_details.html', 'locations/_manage_game_return.html',
    'locations/location_game_withdrawal.html', 'locations/location_game_restore.html',
    'events/event_manage_games.html', 'events/event_manage_game_detail.html',
    'partials/_library_settings_form.html', 'partials/_library_tools.html', 'partials/_game_tags_panel.html',
    'locations/location_manage_library_settings.html', 'locations/location_manage_game_tags.html',
    'events/event_manage_library_settings.html', 'events/event_manage_game_tags.html', 'components/more_menu.html',
)


class LibraryTemplatesTest(TestCase):
    """No button written by hand (bg-elevated), no raw colour, no inline SVG of their own."""

    def test_tokens_and_icons(self):
        for name in LIBRARY_TEMPLATES:
            with self.subTest(template=name):
                source = open(f'webapp/templates/{name}').read()
                for raw in ('bg-elevated', 'slate-', 'gray-', '<svg'):
                    self.assertNotIn(raw, source)
