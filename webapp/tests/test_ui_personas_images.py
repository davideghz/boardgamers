from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import TestCase, override_settings

from webapp.models import Event, Network
from webapp.services.ui_personas import seed_ui_personas


class DemoImagesTest(TestCase):
    """The command's seed draws a logo for each network and a cover for the Negozio and the Circolo;
    the Associazione keeps none, so the demo has events with and without their location's image. At
    the fair the shop's initiative has a cover of its own, the Associazione's none."""

    @classmethod
    def setUpClass(cls):
        # The media in a temporary folder before super() runs setUpTestData: the images are drawn once
        media_root = cls.enterClassContext(TemporaryDirectory())
        cls.enterClassContext(override_settings(MEDIA_ROOT=media_root, MEDIA_URL='/media/', STORAGES={
            **settings.STORAGES, 'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'}}))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas(images=True)

    def test_logos_and_covers(self):
        for network in Network.objects.filter(name__in=('Federazione Demo', 'Rete Ludica Demo')):
            with self.subTest(network.name):
                self.assertTrue(network.logo)
                self.assertTrue(network.logo.name.endswith('.png'))
        self.assertTrue(self.data.negozio.cover)
        self.assertTrue(self.data.circolo.cover)
        self.assertFalse(self.data.associazione.cover)

    def test_events_with_and_without_their_locations_image(self):
        with_image = self.data.event  # at the Negozio
        without = self.data.night  # at the Associazione
        self.assertEqual(with_image.cover_url, self.data.negozio.cover.url)
        self.assertEqual(without.cover_url, settings.STATIC_URL + settings.DEFAULT_LOCATION_COVER_URL)
        # Without a cover of its own, the banner is a band: on the organizer's image when it has
        # one (its identity, whole and small), else on the brand's colour
        for event, image in ((with_image, self.data.negozio.cover.url), (without, None)):
            html = self.client.get(event.get_absolute_url()).content.decode()
            hero = html.split('<section class="mb-4">', 1)[1].split('</section>', 1)[0]
            self.assertIn(event.name, hero)
            self.assertNotIn('id="hero-art"', hero)  # no banner of its own to enlarge
            if image:
                self.assertEqual(hero.count(f'src="{image}"'), 2)  # its blurred copy and itself
            else:
                self.assertNotIn('<img', hero)
                self.assertIn('bg-brand-gradient', hero)

    def test_an_initiative_with_and_without_its_own_image(self):
        """Under the festival's band an initiative shows its own cover on top, never the festival's."""
        with_image = Event.objects.get(name='Negozio Demo in fiera')
        without = Event.objects.get(name='Associazione Demo in fiera')
        self.assertTrue(with_image.cover)
        self.assertFalse(without.cover)
        self.assertContains(self.client.get(with_image.get_absolute_url()),
                            f'<img src="{with_image.cover.url}" alt="" class="pointer-events-none absolute inset-0 h-full w-full object-contain')
        page = self.client.get(without.get_absolute_url())
        self.assertNotContains(page, 'id="hero-art"')
        self.assertNotContains(page, f'src="{self.data.festival.cover_url}"')


class DemoWithoutImagesTest(TestCase):
    def test_the_tests_seed_draws_no_image(self):
        """Without `images`, as the other tests seed it, nothing is written to the media."""
        data = seed_ui_personas()
        self.assertFalse(data.negozio.cover)
        self.assertFalse(Network.objects.get(name='Federazione Demo').logo)
