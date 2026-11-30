from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from webapp.models import LocationNetwork, Network, Sponsor
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_cover_uploads import cover_upload


class ImageFieldTest(TestCase):
    """Every image a page edits goes through the same input (partials/_cover_field.html,
    forms.image_input): the preview, «Remove current image» when one is saved, the picker; covers
    are cropped. Removing it empties the field."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def setUp(self):
        media = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=media, MEDIA_URL='/media/', STORAGES={
            **settings.STORAGES, 'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'}}))
        self.enterContext(translation.override('en'))

    def login(self, persona):
        self.client.force_login(self.data.profile(persona).user)

    def assert_removable(self, url, name, *, cropped):
        html = self.client.get(url).content.decode()
        self.assertIn(f'name="{name}-clear"', html)
        self.assertIn('data-cover-clear', html)
        self.assertEqual('data-crop-max-side' in html, cropped)

    def test_the_festival_cover_can_be_removed(self):
        festival = self.data.manifestation
        festival.cover.save('festival.png', cover_upload())
        self.login('organizer')
        url = reverse('master-event-manage-data', args=[festival.slug])
        self.assert_removable(url, 'cover', cropped=True)
        form = self.client.get(url).context['form']
        data = {key: value for key, value in form.initial.items() if value is not None and key != 'cover'}
        data.update({'venue_mode': 'manual', 'cover-clear': 'on'})
        self.client.post(url, data)
        festival.refresh_from_db()
        self.assertFalse(festival.cover)

    def test_every_cover_and_logo(self):
        self.login('manager')
        location, event = self.data.negozio, self.data.event
        location.cover.save('shop.png', cover_upload())
        event.cover.save('event.png', cover_upload())
        sponsor = Sponsor.objects.create(name='Sponsor')
        sponsor.logo.save('logo.png', cover_upload())
        self.data.manifestation.managers.add(self.data.manager)
        self.data.manifestation.sponsors.add(sponsor)
        affiliation = LocationNetwork.objects.create(location=self.data.circolo,
                                                     network=Network.objects.create(name='Rete'))
        affiliation.custom_logo.save('logo.png', cover_upload())
        cases = [
            (reverse('location-manage-data', args=[location.slug]), 'cover', True),
            (reverse('event-manage-data', args=[event.slug]), 'cover', True),
            (reverse('master-sponsor-edit', args=[self.data.manifestation.slug, sponsor.pk]), 'logo', False),
        ]
        for url, name, cropped in cases:
            with self.subTest(url):
                self.assert_removable(url, name, cropped=cropped)
        networks = reverse('location-edit-network', args=[self.data.circolo.slug, affiliation.pk])
        self.assert_removable(networks, 'custom_logo', cropped=False)
