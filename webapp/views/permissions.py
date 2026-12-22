from django.core.exceptions import PermissionDenied
from django.utils.translation import gettext as _


def is_email_verified(user):
    return user.user_profile.is_email_verified


def require_location_permission(request, location, perm, message=None):
    """Raise PermissionDenied if the authenticated user lacks `perm` on `location`."""
    if not location.has_permission(request.user.user_profile, perm):
        raise PermissionDenied(message or _("You don't have permission to manage this location."))
