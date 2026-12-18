from types import SimpleNamespace

from django.template import Context, Template
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from webapp.models import LocationAccess, Membership
from webapp.views.static_page_views import ui_gallery


def render(snippet, **context):
    with translation.override('it'):
        return Template('{% load custom_tags %}' + snippet).render(Context(context))


class ButtonTest(TestCase):
    def test_a_url_makes_a_link_otherwise_a_button(self):
        link = render('{% button "Vai" url="/x/" %}')
        self.assertIn('<a href="/x/"', link)
        self.assertIn('bg-primary', link)

        button = render('{% button "Invia" %}')
        self.assertIn('<button type="submit"', button)

    def test_variants_sizes_and_corners(self):
        html = render('{% button "Elimina" variant="danger" size="sm" type="button" disabled=True %}')
        self.assertIn('bg-danger-fill', html)
        self.assertIn('px-3 py-1.5 text-xs', html)
        self.assertIn('rounded-full', html)
        self.assertIn('type="button" disabled', html)
        self.assertIn('border-divider', render('{% button "Annulla" variant="secondary" %}'))

    def test_icon(self):
        self.assertIn('<svg', render('{% button "Nuovo" url="/x/" icon="plus" %}'))

    def test_busy_label(self):
        html = render('{% button "Crea evento" icon="check" busy_label="Creazione in corso…" %}')
        self.assertIn('data-busy-submit', html)
        self.assertIn('animate-spin', html)
        self.assertIn('Creazione in corso…', html)
        self.assertNotIn('data-busy', render('{% button "Crea evento" %}'))

    def test_a_new_tab_a_dialog_and_the_tones(self):
        self.assertIn('<a href="/cal/" target="_blank" rel="noopener noreferrer"',
                      render('{% button "Calendario" url="/cal/" target="_blank" %}'))
        leave = render('{% button "Lascia" variant="secondary" tone="danger" dialog="leave" %}')
        self.assertIn('<button type="button" onclick="document.getElementById(\'leave\').showModal()"', leave)
        self.assertIn('text-danger', leave)
        self.assertNotIn('text-content-soft', leave)
        self.assertIn('text-link', render('{% button "Modifica" variant="secondary" tone="link" dialog="d" %}'))
        self.assertIn('border-white/30', render('{% button "Modifica" variant="on_dark" dialog="d" %}'))


class BadgeTest(TestCase):
    def test_states_are_filled_and_translated(self):
        html = render('{% status_badge "draft" %}')
        self.assertIn('Bozza', html)
        self.assertIn('bg-warning-soft', html)
        self.assertIn('Passato', render('{% status_badge "past" %}'))

    def test_types_are_outlined(self):
        html = render('{% type_badge "event" %}')
        self.assertIn('Evento', html)
        self.assertIn('border border-divider', html)

    def test_roles(self):
        self.assertIn('Titolare', render('{% role_badge "creator" %}'))
        self.assertIn('Socio', render('{% role_badge "member" %}'))

    def test_the_viewers_tie_is_a_note_not_a_pill(self):
        html = render('{% location_tie "creator" %}')
        self.assertIn('Titolare', html)
        self.assertIn('text-link', html)
        self.assertNotIn('rounded-full px-2', html)
        self.assertIn('Adesione in attesa', render('{% location_tie "pending" %}'))
        self.assertIn('Seguita', render('{% location_tie "follower" %}'))
        self.assertIn('text-success', render('{% note "Sei iscritto" "success" %}'))

    def test_unknown_values_fall_back_to_a_neutral_label(self):
        self.assertIn('boh', render('{% status_badge "boh" %}'))


class PageHeaderTest(TestCase):
    def test_title_count_action_and_back_link(self):
        html = render('{% page_header "Eventi" count=3 action_label="Nuovo" action_url="/new/" back_url="/b/" back_label="Gestione" %}')
        self.assertIn('Eventi', html)
        self.assertIn('>3</span>', html)
        self.assertIn('href="/new/"', html)
        self.assertIn('href="/b/"', html)

    def test_a_zero_count_is_shown_none_is_not(self):
        self.assertIn('>0</span>', render('{% page_header "Eventi" count=0 %}'))
        self.assertNotIn('rounded-full bg-surface-input', render('{% page_header "Eventi" %}'))


class EmptyStateTest(TestCase):
    location = SimpleNamespace(slug='circolo', enable_membership=True)

    def test_plain_action(self):
        html = render('{% empty_state "Niente qui." action_label="Crea" action_url="/new/" %}')
        self.assertIn('Niente qui.', html)
        self.assertIn('href="/new/"', html)

    def test_a_refusal_becomes_the_way_forward(self):
        members_only = render('{% empty_state "Niente" access=access location=location action_url="/new/" %}',
                              access=LocationAccess(LocationAccess.MEMBERS_ONLY), location=self.location)
        self.assertIn(reverse('location-request-membership', args=['circolo']), members_only)
        self.assertNotIn('/new/', members_only)

        pending = render('{% empty_state "Niente" access=access location=location %}',
                         access=LocationAccess(LocationAccess.MEMBERSHIP_PENDING, membership=Membership.PENDING),
                         location=self.location)
        self.assertIn('in attesa', pending)

        allowed = render('{% empty_state "Niente" access=access location=location action_label="Crea" action_url="/new/" %}',
                         access=LocationAccess(), location=self.location)
        self.assertIn('href="/new/"', allowed)


class RowsAndTilesTest(TestCase):
    def test_location_row_says_the_city_wherever_it_leads(self):
        location = SimpleNamespace(slug='circolo', name='Circolo', city='Milano', address='Via Roma 1',
                                   cover_url='/c.webp')
        row = '{% include "components/location_row.html" with location=location role=role url=url plain=plain only %}'
        html = render(row, location=location)
        self.assertIn('href="/locations/circolo/"', html)
        self.assertIn('>Milano</p>', html)
        self.assertNotIn('Via Roma', html)
        self.assertNotIn('bg-current', html)  # no tie without a role
        self.assertIn('href="/new/"', render(row, location=location, url='/new/'))
        self.assertNotIn('href=', render(row, location=location, plain=True))
        self.assertIn('>3 tavoli</span>', render(
            '{% include "components/location_row.html" with location=location aside="3 tavoli" only %}', location=location))
        removable = render('{% include "components/location_row.html" with location=location remove_url="/rm/" only %}',
                           location=location)
        self.assertIn('class="js-remove', removable)
        self.assertIn('data-remove-url="/rm/"', removable)
        owner = render(row, location=location, role='creator')
        self.assertIn('Titolare', owner)
        self.assertIn('href="/locations/circolo/manage/"', owner)

    def test_manage_tile_and_todo_card(self):
        tile = render('{% manage_tile "/m/" "Postazioni" description="4 configurate" icon="bolt" count=4 %}')
        self.assertIn('Postazioni', tile)
        self.assertIn('>4</span>', tile)
        todo = render('{% todo_card "/r/" "Richieste di adesione" 2 %}')
        self.assertIn('href="/r/"', todo)
        self.assertIn('>2</span>', todo)


class ParticipationAndDialogTest(TestCase):
    def test_participation_status(self):
        self.assertIn('Sei iscritto', render('{% participation_status %}'))
        html = render('{% participation_status "event" leave_dialog="leave" %}')
        self.assertIn("getElementById('leave').showModal()", html)

    def test_confirm_dialog_posts_with_the_csrf_token(self):
        html = render('{% confirm_dialog "leave" "Vuoi uscire?" "/leave/" "Esci" %}', csrf_token='tok')
        self.assertIn('<dialog id="leave"', html)
        self.assertIn('action="/leave/"', html)
        self.assertIn('value="tok"', html)
        self.assertIn('formmethod="dialog"', html)
        self.assertIn('bg-danger-fill', html)


class UiGalleryTest(TestCase):
    def test_only_in_debug(self):
        self.assertEqual(self.client.get(reverse('dev-ui')).status_code, 404)

        # Called directly: through the client, DEBUG=True would also bring in the debug toolbar,
        # whose URLs the test settings don't load.
        request = RequestFactory().get(reverse('dev-ui'))
        request.user = AnonymousUser()
        request.session = {}
        with override_settings(DEBUG=True):
            response = ui_gallery(request)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'class="dark', response.content)
        self.assertIn(b'class="js-search-picker inline-flex"', response.content)  # the filter chip
        self.assertIn(b'Terraforming Mars', response.content)  # the rows, with the cover and compact (appointment_row)
        self.assertIn(b'border-l-4 border-l-festival', response.content)  # a festival's row
        self.assertIn(b'line-clamp-1 text-sm font-bold leading-snug text-content md:line-clamp-2', response.content)  # the activity card: one line on phones, two from tablets
        self.assertIn(b'hero-band-cover', response.content)  # the festival's card
        self.assertIn(b'name="light"', response.content)  # switch_field
        self.assertIn(b'name="dark_push"', response.content)  # switch_field, grouped: a switch per column
        self.assertIn(b'>Sempre</p>', response.content)  # and a row that can't be turned off
        self.assertIn(b'<dialog id="demo-attend-dark"', response.content)  # attend_days_dialog
        self.assertIn(b'popovertarget="filter-demo-dark-menu"', response.content)  # filter_menu_chip
        self.assertIn(b'data-menu-lookup', response.content)  # a long one looks its values up
        self.assertIn(b'id="dates-add-title"', response.content)  # dates_manager
        self.assertIn(b'Catan: Seafarers', response.content)  # game_card
        self.assertIn(b'href="/locations/demo/manage/"', response.content)  # location_row


class FilterMenuChipTest(TestCase):
    """filter_menu_chip: nothing with a single value unless it is the chosen one; a field to look
    the values up past FILTER_MENU_LOOKUP, matching without accents."""

    def render(self, options, query=''):
        request = RequestFactory().get('/list/' + query)
        return Template('{% load custom_tags %}{% filter_menu_chip "game" "Game" options "All" %}').render(
            Context({'request': request, 'options': options}))

    def test_a_single_value_is_no_filter(self):
        self.assertNotIn('popovertarget', self.render([(1, 'Catan')]))
        self.assertIn('popovertarget', self.render([(1, 'Catan')], '?game=1'))  # chosen: removable
        self.assertIn('popovertarget', self.render([(1, 'Catan'), (2, 'Dixit')]))

    def test_long_menus_look_their_values_up(self):
        from webapp.templatetags.custom_tags import FILTER_MENU_LOOKUP
        few = [(n, f'Game {n}') for n in range(FILTER_MENU_LOOKUP)]
        self.assertNotIn('data-menu-lookup', self.render(few))
        many = few + [(99, 'Città')]
        html = self.render(many)
        self.assertIn('data-menu-lookup', html)
        self.assertIn('data-menu-option="citta"', html)
        self.assertIn('data-menu-none hidden', html)


class SeeAllTest(TestCase):
    def test_always_under_the_section(self):
        html = render('{% see_all "/tavoli/" aria_label="Vedi tutti i tavoli" %}')
        self.assertIn('<div class="mt-3">', html)
        self.assertIn('href="/tavoli/" aria-label="Vedi tutti i tavoli"', html)
        self.assertIn('Vedi tutti →', html)

    def test_feminine_and_the_toggles_past_tab(self):
        html = render('{% see_all "/cerca/" feminine=True tabs="home-" past_url="/cerca/?when=past" %}')
        self.assertIn('Vedi tutte →', html)
        self.assertIn('data-tab-link="home-" data-upcoming-href="/cerca/" data-past-href="/cerca/?when=past"', html)


class JoinActionsTest(TestCase):
    def render(self, **table):
        table = SimpleNamespace(**{'is_session_active': True, 'unlimited_seats': False, 'slug': 'catan', **table})
        context = {'table': table, 'table_join': SimpleNamespace(needs_membership=False), 'is_player': False,
                   'available_seats': 0, 'user': SimpleNamespace(is_authenticated=True),
                   'request': RequestFactory().get('/')}
        with translation.override('it'):
            return Template('{% include "tables/_join_actions.html" %}').render(Context(context))

    def test_full_closed_and_open_through_the_button_component(self):
        full = self.render()
        self.assertIn('Tavolo completo', full)
        self.assertIn('type="submit" disabled', full)
        self.assertIn('bg-primary text-primary-foreground', full)
        closed = self.render(is_session_active=False)
        self.assertIn('type="button" disabled', closed)
        self.assertIn('border border-divider', closed)
        self.assertIn('<button type="submit"\n', self.render(unlimited_seats=True))  # no disabled


class SwitchFieldTest(TestCase):
    def test_shows_its_errors_by_the_switch(self):
        from django import forms

        class Consent(forms.Form):
            agree = forms.BooleanField(label='Accetto', error_messages={'required': 'Serve il consenso.'})

        field = Consent({})['agree']
        html = render('{% include "components/switch_field.html" with field=field %}', field=field)
        self.assertIn('Serve il consenso.', html)
        self.assertIn('aria-invalid="true"', html)
        self.assertIn(f'aria-describedby="{field.id_for_label}_helptext {field.auto_id}_error"', html)


class ErrorSummaryTest(TestCase):
    def test_underlines_only_the_label_and_renders_in_dev_ui(self):
        from django import forms
        from webapp.forms import TailwindForm

        class Sample(TailwindForm):
            max_players = forms.IntegerField(label='Massimo giocatori')

            def clean_max_players(self):
                raise forms.ValidationError('Troppo basso.')

        form = Sample({'max_players': '2'})
        self.assertFalse(form.is_valid())
        html = render('{% error_summary form %}', form=form)
        self.assertIn('id="error-summary" tabindex="-1" role="alert"', html)
        self.assertIn('focus:outline-none', html)
        self.assertNotIn('focus-visible:ring-focus"\n', html)
        self.assertIn('>Massimo giocatori</span>: Troppo basso.', html)

        with override_settings(DEBUG=True):
            req = RequestFactory().get('/dev/ui/')
            req.user = AnonymousUser()
            gallery = ui_gallery(req).content.decode()
            self.assertIn('error_summary · field_errors', gallery)
            self.assertNotIn('id="error-summary"', gallery)  # preview does not hijack focus on /dev/ui/

