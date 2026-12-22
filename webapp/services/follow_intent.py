"""
Complete a visitor's "Log in to follow" intent safely on authentication.

A bare GET /locations/<slug>/?follow=1 must NEVER mutate state (CSRF risk), so an
already-authenticated visitor who visits it directly just gets the Follow button highlighted.
When an anonymous visitor explicitly logs in, signs up, or completes OAuth with
`next=/locations/<slug>/?follow=1`, the authenticated `user_logged_in` signal completes
the follow right away (0 extra clicks) and arms the contextual push soft-prompt.
"""
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from django.contrib import messages
from django.urls import Resolver404, resolve
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _

from webapp.models import Location, LocationFollower


def _is_safe_next(request, next_url):
    if not next_url or not request:
        return False
    try:
        host = request.get_host()
    except Exception:
        return False
    return url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={host},
        require_https=request.is_secure(),
    )


def extract_follow_location_slug(next_url):
    """Return the location slug if `next_url` is a location-detail URL with `?follow=1`, else None."""
    if not next_url:
        return None
    parsed = urlsplit(next_url)
    if parse_qs(parsed.query).get('follow') != ['1']:
        return None
    try:
        match = resolve(parsed.path)
    except Resolver404:
        return None
    if match.url_name != 'location-detail':
        return None
    return match.kwargs.get('slug')


def get_follow_intent_location(request, next_url=None):
    """Return the Location targeted by a safe `?next=.../?follow=1`, or None."""
    candidate = next_url
    if candidate is None and request is not None:
        candidate = request.POST.get('next') or request.GET.get('next') or ''
    if not _is_safe_next(request, candidate):
        return None
    slug = extract_follow_location_slug(candidate)
    if not slug:
        return None
    return Location.objects.filter(slug=slug).first()


def strip_follow_query(next_url):
    """Remove `follow` from `next_url`'s query string so the post-login URL stays clean."""
    if not next_url:
        return ''
    parsed = urlsplit(next_url)
    params = parse_qs(parsed.query, keep_blank_values=True)
    if 'follow' not in params:
        return next_url
    params.pop('follow', None)
    clean_query = urlencode(params, doseq=True)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, clean_query, parsed.fragment))


def complete_follow_intent(request, user):
    """
    If `request` carries a safe `?follow=1` next URL (from login, signup or OAuth session),
    follow that location for `user` immediately and arm the contextual push soft-prompt.
    """
    if request is None or user is None or not hasattr(user, 'user_profile'):
        return None

    candidates = [
        request.POST.get('next') if hasattr(request, 'POST') else '',
        request.GET.get('next') if hasattr(request, 'GET') else '',
        request.session.get('next') if hasattr(request, 'session') else '',
    ]
    next_url = next((c for c in candidates if c), '')
    location = get_follow_intent_location(request, next_url=next_url)
    if location is None:
        return None

    _follow, created = LocationFollower.objects.get_or_create(
        user_profile=user.user_profile,
        location=location,
    )
    if created:
        if hasattr(request, 'session'):
            request.session['prompt_push'] = True
        messages.add_message(
            request,
            messages.SUCCESS,
            _("You are now following %(name)s.") % {'name': location.name},
            fail_silently=True,
        )
    return location
