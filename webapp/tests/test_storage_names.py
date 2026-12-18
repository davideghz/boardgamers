"""Uploads ask S3 whether a name is taken only when the name may not be unique."""

from unittest.mock import patch

from django.test import SimpleTestCase

from webapp.models import Event
from webapp.storage_backends import PublicMediaStorage


class PublicMediaStorageNameTest(SimpleTestCase):
    def available_name(self, name, taken=False):
        storage = PublicMediaStorage(bucket_name='test')
        with patch.object(PublicMediaStorage, 'exists', side_effect=[taken, False]) as exists:
            return storage.get_available_name(name, max_length=100), exists.called

    def test_a_managed_image_is_uploaded_without_asking(self):
        name = Event._meta.get_field('cover').generate_filename(Event(), 'cover.jpg')
        self.assertEqual(self.available_name(name), (name, False))

    def test_another_name_is_still_checked(self):
        name, asked = self.available_name('docs/cover.jpg', taken=True)
        self.assertTrue(asked)
        self.assertNotEqual(name, 'docs/cover.jpg')
