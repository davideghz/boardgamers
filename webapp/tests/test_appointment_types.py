from django.template import Context, Template
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import translation

from webapp.forms import FestivalForm, OrganizedEventCreateForm
from webapp.models import Event, Festival
from webapp.services.ui_personas import seed_ui_personas


class AppointmentTypesTest(TestCase):
    """An event's and a festival's type (Event.type, Festival.type) is the word their cards, rows
    and the festival's pages show in place of «Evento» and «Manifestazione»; a feminine type says
    its states in the feminine («Serata giochi · Passata»)."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def setUp(self):
        self.enterContext(translation.override('it'))

    def render(self, source, **context):
        request = RequestFactory().get('/')
        request.user = self.data.newcomer.user
        return Template('{% load custom_tags %}' + source).render(
            Context({'request': request, 'user': request.user, **context}))

    def test_the_defaults(self):
        self.assertEqual(Event().type, Event.Type.EVENT)
        self.assertEqual(Festival().type, Festival.Type.FESTIVAL)
        event = self.data.event  # Evento Demo keeps the default
        self.assertIn('tracking-wide">Evento</span>', self.render('{% event_card event %}', event=event))

    def test_an_events_type_on_its_card_and_row(self):
        night = Event.objects.get(name='Serata Demo')
        self.assertEqual(night.type, Event.Type.GAME_NIGHT)
        card = self.render('{% event_card event %}', event=night)
        row = self.render('{% appointment_row "event" event %}', event=night)
        for html in (card, row):
            self.assertIn('tracking-wide">Serata giochi</span>', html)
            self.assertNotIn('>Evento</span>', html)

    def test_a_feminine_type_says_its_states_in_the_feminine(self):
        past = Event.objects.get(name='Serata Demo passata')
        row = self.render('{% appointment_row "event" event past=True %}', event=past)
        self.assertIn('Passata', row)
        meetup = Event.objects.get(name='Pomeriggio Demo')  # «Ritrovo»: masculine
        self.assertIn('Passato', self.render('{% appointment_row "event" event past=True %}', event=meetup))
        Festival.objects.filter(pk=self.data.festival.pk).update(status='cancelled')
        festival = Festival.objects.get(pk=self.data.festival.pk)
        festival.matching_date = festival.start_date
        self.assertIn('Annullata', self.render('{% appointment_row "festival" festival %}', festival=festival))

    def test_a_festivals_type_on_its_card_and_its_pages(self):
        festival = self.data.festival
        self.assertEqual(festival.type, Festival.Type.FAIR)
        card = self.render('{% festival_card festival %}', festival=festival)
        self.assertIn('uppercase tracking-widest text-violet-300">Fiera</p>', card)
        for name in ('festival-detail', 'festival-initiatives'):
            page = self.client.get(reverse(name, args=[festival.slug])).content.decode()
            # The kicker of its banner, whole (the overview) or as a band (its other pages)
            self.assertRegex(page, r'tracking-widest[^"]*violet-300[^"]*">\s*Fiera\s*</p>')  # the festivals' violet
            self.assertNotRegex(page, r'tracking-widest[^"]*">\s*Manifestazione\s*</p>')

    def test_the_forms_choose_it(self):
        self.assertEqual(list(OrganizedEventCreateForm.Meta.fields[:2]), ['name', 'type'])
        form = FestivalForm()
        self.assertEqual(form.fields['type'].initial, Festival.Type.FESTIVAL)
        self.assertEqual([value for value, _label in form.fields['type'].choices],
                         ['festival', 'fair', 'convention'])

    def test_the_management_pages_show_the_type_controls(self):
        self.client.force_login(self.data.manager.user)
        create_page = self.client.get(reverse('location-event-create', args=[self.data.associazione.slug])).content.decode()
        for value in Event.Type.values:
            self.assertIn(f'value="{value}"', create_page)
        self.assertIn('id="id_type"', create_page)
        night = Event.objects.get(name='Serata Demo')
        page = self.client.get(reverse('event-manage-data', args=[night.slug])).content.decode()
        self.assertIn('id="id_type"', page)
        self.assertRegex(page, r'value="game_night"[^>]*checked')
        initiative_page = self.client.get(
            reverse('festival-create-initiative', args=[self.data.festival.slug]),
        ).content.decode()
        self.assertIn('id="id_type"', initiative_page)
        for value in Event.Type.values:
            self.assertIn(f'value="{value}"', initiative_page)
        self.client.force_login(self.data.organizer.user)
        page = self.client.get(reverse('festival-manage-data', args=[self.data.festival.slug])).content.decode()
        self.assertEqual(page.count('name="type"'), 1)
        self.assertIn('<option value="fair" selected>Fiera</option>', page)
