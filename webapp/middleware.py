from django.db import DatabaseError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.urls import Resolver404, resolve
from django.utils.http import escape_leading_slashes
from django.utils.translation import get_language, gettext
from django.conf import settings
from meta.views import Meta
from social_core.exceptions import AuthSessionError
from social_django.middleware import SocialAuthExceptionMiddleware


class MaintenanceModeMiddleware:
    """
    With settings.MAINTENANCE_MODE on, answer every request with a 503 and the maintenance page,
    so nobody uses the site while a long deploy migrates the database.

    Superusers go through, to check the site before switching it back on, and so do the login
    pages (the site's, the admin's, social auth) they need to get in. Pages that go through set
    request.maintenance_mode, which base_webapp.html shows. Static files stay open for the
    maintenance page itself.
    """

    LOGIN_URL_NAMES = {'login', 'custom_social_login'}  # 'login' is the admin's too
    LOGIN_NAMESPACES = {'social'}
    RETRY_AFTER = '600'

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not settings.MAINTENANCE_MODE or request.path.startswith(settings.STATIC_URL):
            return self.get_response(request)
        if self._is_login(request.path_info) or self._is_superuser(request):
            request.maintenance_mode = True
            return self.get_response(request)

        if request.path.startswith('/api/'):
            response = JsonResponse({'detail': gettext('Board Gamers is down for maintenance.')}, status=503)
        else:
            # Rendered without the context processors: they query the database being migrated.
            context = {'request': request, 'meta': Meta(title=gettext('Down for maintenance'))}
            response = HttpResponse(render_to_string('maintenance.html', context), status=503)
        response['Retry-After'] = self.RETRY_AFTER
        response['Cache-Control'] = 'no-store'
        return response

    def _is_superuser(self, request):
        try:
            return request.user.is_superuser
        except DatabaseError:
            # The database is busy with the migrations: keep the maintenance page up.
            return False

    def _is_login(self, path):
        try:
            match = resolve(path)
        except Resolver404:
            return False
        return match.url_name in self.LOGIN_URL_NAMES or match.namespace in self.LOGIN_NAMESPACES


class UserLanguageRedirectMiddleware:
    """
    Middleware to redirect users to their preferred language version of the site.

    Priority order:
    1. For authenticated users: UserProfile.preferred_language (DB)
    2. For non-authenticated users: Language cookie

    If a user is authenticated and has a preferred_language set in their profile,
    and they're not already on a URL with that language prefix, redirect them.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Skip for non-GET requests, AJAX, API calls, admin, static files, etc.
        # /telegram/ is skipped too: the Mini App takes its language from
        # initData, and Telegram delivers initData in the URL fragment — not
        # worth risking it across a redirect.
        if (request.method != 'GET' or
            request.headers.get('X-Requested-With') == 'XMLHttpRequest' or
            request.path.startswith('/api/') or
            request.path.startswith('/admin/') or
            request.path.startswith('/static/') or
            request.path.startswith('/media/') or
            request.path.startswith('/__debug__/') or
            request.path.startswith('/telegram/') or  # Telegram Mini App
            request.path.startswith('/i18n/') or
            request.path.startswith('/login/') or  # Social auth URLs
            request.path.startswith('/complete/') or  # Social auth callback URLs
            request.path.startswith('/disconnect/')):  # Social auth disconnect URLs
            return self.get_response(request)

        preferred_lang = None

        # Priority 1: Check if user is authenticated and has a preferred language in DB
        if request.user.is_authenticated:
            try:
                preferred_lang = request.user.user_profile.preferred_language
            except AttributeError:
                # User doesn't have user_profile
                pass

        # Priority 2: If no DB preference (or not authenticated), check cookie
        if not preferred_lang:
            preferred_lang = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME)
        if preferred_lang not in dict(settings.LANGUAGES):
            preferred_lang = None

        # If we have a preferred language, check if we need to redirect
        if preferred_lang:
            current_lang = get_language()

            # If preferred language differs from current language
            if preferred_lang != current_lang:
                # Get the path without language prefix
                path = request.path

                # Remove current language prefix if present
                for lang_code, _ in settings.LANGUAGES:
                    if path.startswith(f'/{lang_code}/'):
                        path = path[len(f'/{lang_code}'):]
                        break

                # Build new URL with preferred language
                if preferred_lang == settings.LANGUAGE_CODE:
                    # Default language - no prefix needed
                    new_path = path
                else:
                    # Non-default language - add prefix
                    new_path = f'/{preferred_lang}{path}'

                # Only redirect if the path actually changed
                if new_path != request.path:
                    # Stripping the prefix from /en//host would leave //host, another site
                    new_path = escape_leading_slashes(new_path)
                    if query_string := request.META.get('QUERY_STRING'):
                        new_path = f'{new_path}?{query_string}'
                    return redirect(new_path)

        return self.get_response(request)


class SocialAuthErrorMiddleware(SocialAuthExceptionMiddleware):
    """
    SocialAuthExceptionMiddleware (production only) with errors a user can act on.

    A login callback that reaches us twice (a reload, a phone restoring the tab) succeeds the first
    time and finds no OAuth state the second, since the login replaced the session: the user is
    signed in, so we send them on instead of showing «The authentication session is unavailable».
    The messages of social_core are English only: ours are translated.
    """

    def process_exception(self, request, exception):
        if isinstance(exception, AuthSessionError) and request.user.is_authenticated:
            if self.raise_exception(request, exception):
                return None
            return redirect(settings.LOGIN_REDIRECT_URL)
        return super().process_exception(request, exception)

    def get_message(self, request, exception):
        if isinstance(exception, AuthSessionError):
            return gettext('The login took too long or was opened in another tab. Please try again.')
        return gettext('Login failed. Please try again.')
