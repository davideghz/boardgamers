from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase

from webapp.storage_backends import LocalMediaStorage


class LocalMediaStorageTest(SimpleTestCase):
    def test_a_file_missing_locally_is_read_from_the_fallback_bucket(self):
        with TemporaryDirectory() as directory:
            (Path(directory) / 'event-covers').mkdir()
            (Path(directory) / 'event-covers' / 'local.jpg').write_bytes(b'image')
            storage = LocalMediaStorage(location=directory, base_url='/media/',
                                        fallback_url='https://bucket.example.com/media')
            self.assertEqual(storage.url('event-covers/local.jpg'), '/media/event-covers/local.jpg')
            self.assertEqual(storage.url('event-covers/from dump.jpg'),
                             'https://bucket.example.com/media/event-covers/from%20dump.jpg')
            # Without a fallback, as by default: the local URL, a 404 if the file is missing
            self.assertEqual(LocalMediaStorage(location=directory, base_url='/media/').url('event-covers/x.jpg'),
                             '/media/event-covers/x.jpg')
