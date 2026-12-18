import os
from urllib.parse import urljoin

from django.conf import settings
from django.core.files.storage import FileSystemStorage, storages
from django.core.signals import setting_changed
from django.dispatch import receiver
from django.utils.encoding import filepath_to_uri
from django.utils.functional import LazyObject, empty
from storages.backends.s3boto3 import S3Boto3Storage
from storages.utils import clean_name

from webapp.fields import UNIQUE_SUFFIX


class PublicMediaStorage(S3Boto3Storage):
    location = settings.PUBLIC_MEDIA_LOCATION
    file_overwrite = False
    default_acl = 'public-read'

    def get_available_name(self, name, max_length=None):
        """A ManagedImageField's name is already unique: don't ask S3 if it is taken at every upload."""
        root = os.path.splitext(name)[0]
        if UNIQUE_SUFFIX.search(root) and (max_length is None or len(name) <= max_length):
            return clean_name(name)
        return super().get_available_name(name, max_length)


class LocalMediaStorage(FileSystemStorage):
    """Local development: uploads stay in MEDIA_ROOT. A file a restored dump refers to but that is not
    there is read from `fallback_url`, a bucket's public media URL; nothing is ever written to it."""

    def __init__(self, *args, fallback_url='', **kwargs):
        super().__init__(*args, **kwargs)
        # urljoin would drop the last folder of a URL without its final slash
        self.fallback_url = fallback_url and fallback_url.rstrip('/') + '/'

    def url(self, name):
        if self.fallback_url and name and not self.exists(name):
            return urljoin(self.fallback_url, filepath_to_uri(name))
        return super().url(name)


class PrivateMediaStorage(S3Boto3Storage):
    """
    Files that hold personal data. Never linked directly: views stream them
    after checking who is asking, so there are no public or signed URLs.
    """
    bucket_name = settings.AWS_PRIVATE_STORAGE_BUCKET_NAME
    location = 'private'
    file_overwrite = False
    # New buckets have ACLs disabled (Object Ownership: bucket owner enforced):
    # send no ACL at all, privacy comes from Block Public Access.
    default_acl = None
    querystring_auth = True
    custom_domain = None
    object_parameters = {'CacheControl': 'private, no-store'}


class _PrivateStorage(LazyObject):
    def _setup(self):
        self._wrapped = storages['private']


#: Resolved on first use, and again whenever a test overrides STORAGES.
private_storage = _PrivateStorage()


def get_private_storage():
    """FileField `storage` callable: migrations store the reference, not the backend."""
    return private_storage


@receiver(setting_changed)
def _reset_private_storage(*, setting, **kwargs):
    if setting == 'STORAGES':
        private_storage._wrapped = empty
