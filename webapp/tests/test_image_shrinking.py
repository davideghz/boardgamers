import datetime
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest import mock

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from webapp.factories import LocationFactory, TableFactory, UserProfileFactory
from webapp.services.appointments import ACTIVITY_CARDS
from webapp.services.images import AVATAR_MAX_SIDE, COVER_MAX_SIDE, shrink_image_bytes


def png_bytes(size, mode='RGBA', color=(200, 30, 30, 0)):
    out = BytesIO()
    Image.new(mode, size, color).save(out, 'PNG')
    return out.getvalue()


def noisy_png_bytes(size):
    """PNG incomprimibile, così è anche "pesante" in byte."""
    import os
    img = Image.frombytes('RGB', size, os.urandom(size[0] * size[1] * 3))
    out = BytesIO()
    img.save(out, 'PNG')
    return out.getvalue()


class ShrinkImageBytesTest(TestCase):
    def test_large_image_becomes_jpeg_within_max_side(self):
        result = shrink_image_bytes(noisy_png_bytes((2400, 1200)), COVER_MAX_SIDE)
        img = Image.open(BytesIO(result))
        self.assertEqual(img.format, 'JPEG')
        self.assertEqual(img.size, (COVER_MAX_SIDE, COVER_MAX_SIDE // 2))

    def test_transparency_is_preserved_when_resizing(self):
        result = shrink_image_bytes(png_bytes((2000, 2000)), 100)
        with Image.open(BytesIO(result)) as img:
            self.assertEqual(img.format, 'PNG')
            self.assertEqual(img.mode, 'RGBA')
            self.assertEqual(img.getpixel((50, 50))[3], 0)

    def test_small_light_image_is_left_alone(self):
        self.assertIsNone(shrink_image_bytes(png_bytes((300, 300), 'RGB', (1, 2, 3)), COVER_MAX_SIDE))

    def test_non_image_is_left_alone(self):
        self.assertIsNone(shrink_image_bytes(b'not an image', COVER_MAX_SIDE))


class RestrictedOpenFormatsTest(TestCase):
    def image_bytes(self, fmt):
        out = BytesIO()
        Image.new('RGB', (40, 30), (10, 20, 30)).save(out, fmt)
        return out.getvalue()

    def test_unused_formats_are_rejected_on_upload(self):
        upload = SimpleUploadedFile('cover.tif', self.image_bytes('TIFF'), 'image/tiff')
        field = forms.ImageField()
        with self.assertRaises(ValidationError):
            field.clean(upload)

    def test_allowed_formats_still_open(self):
        for fmt in ('JPEG', 'PNG', 'WEBP', 'GIF'):
            with self.subTest(fmt=fmt):
                upload = SimpleUploadedFile(f'cover.{fmt.lower()}', self.image_bytes(fmt))
                self.assertEqual(forms.ImageField().clean(upload).image.format, fmt)


class ShrinkOnUploadTest(TestCase):
    def setUp(self):
        media_root = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=media_root, STORAGES={
            **settings.STORAGES,
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
        }))
        self.user_profile = UserProfileFactory()

    def test_new_upload_is_shrunk_before_storage(self):
        self.user_profile.avatar = SimpleUploadedFile('me.png', noisy_png_bytes((1000, 800)), 'image/png')
        self.user_profile.save()

        avatar = self.user_profile.avatar
        self.assertRegex(avatar.name, r'^avatars/me_[0-9a-f]{32}\.jpg$')
        with avatar.open('rb') as content, Image.open(content) as img:
            self.assertEqual(img.format, 'JPEG')
            self.assertEqual(max(img.size), AVATAR_MAX_SIDE)

    def test_saving_without_new_upload_does_not_touch_storage(self):
        with mock.patch('webapp.fields.shrink_content_file') as shrink:
            self.user_profile.avatar = 'avatars/me.png'
            self.user_profile.save()
            self.user_profile.nickname = 'renamed'
            self.user_profile.save()
        shrink.assert_not_called()
        self.assertFalse(self.user_profile.avatar.storage.exists('avatars/me.png'))


class LocationPastTablesLimitTest(TestCase):
    def test_only_latest_twelve_past_tables_are_rendered(self):
        UserProfileFactory()
        location = LocationFactory()
        today = timezone.localdate()
        for days in range(1, 16):
            TableFactory(location=location, date=today - datetime.timedelta(days=days))

        response = self.client.get(reverse('location-detail', args=[location.slug]))

        past = [item for kind, item in response.context['past_appointments'] if kind == 'table']
        self.assertEqual(len(past), ACTIVITY_CARDS)  # the most recent; the search has the rest
        self.assertEqual(response.context['past_tables_count'], 15)
        self.assertEqual(past[0].date, today - datetime.timedelta(days=1))
