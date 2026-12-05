# IMPORTANT
# Create a new file named local_settings.py and override settings

from .settings import *

print('dentro local_settings.py')

# Absolute URLs (default covers, links in emails) follow SITE_DOMAIN, like the meta tags: a dev
# server on another port sets it in its environment, e.g. SITE_DOMAIN=127.0.0.1:8139.
DOMAIN = SITE_DOMAIN
DOMAIN_URL = DOMAIN_PROTOCOL + "://" + DOMAIN

USE_S3 = env.bool('USE_S3', default=False)
if not USE_S3:
    MEDIA_ROOT = os.path.join(BASE_DIR, 'media')
    MEDIA_URL = '/media/'
    STORAGES = {
        **STORAGES,
        # Files missing from media/ (a restored dump's) are read from MEDIA_FALLBACK_URL, if set
        'default': {
            'BACKEND': 'webapp.storage_backends.LocalMediaStorage',
            'OPTIONS': {'fallback_url': env('MEDIA_FALLBACK_URL', default='')},
        },
        # Outside MEDIA_ROOT, so runserver never serves it.
        'private': {
            'BACKEND': 'django.core.files.storage.FileSystemStorage',
            'OPTIONS': {'location': os.path.join(BASE_DIR, 'private_media')},
        },
    }

# Geospatial libraries
GDAL_LIBRARY_PATH = os.getenv(
    "GDAL_LIBRARY_PATH",
    "/Applications/Postgres.app/Contents/Versions/16/lib/libgdal.dylib"
)

GEOS_LIBRARY_PATH = os.getenv(
    "GEOS_LIBRARY_PATH",
    os.path.join('/opt/homebrew/opt/geos/lib', 'libgeos_c.dylib')
)

# Django Toolbar
INTERNAL_IPS = ('127.0.0.1',)
INSTALLED_APPS.append('debug_toolbar')
MIDDLEWARE.append('debug_toolbar.middleware.DebugToolbarMiddleware',)
