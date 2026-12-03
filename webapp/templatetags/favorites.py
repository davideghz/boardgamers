from django import template
from django.template.loader import render_to_string
from django.utils.html import format_html
from django.utils.translation import gettext

from webapp.models import FavoriteUser

register = template.Library()


@register.simple_tag(takes_context=True)
def favorite_star(context, profile_id):
    """Show the viewer's favorite marker using profile IDs, never nicknames."""
    request = context.get('request')
    if not profile_id or request is None or not request.user.is_authenticated:
        return ''
    if not hasattr(request, 'favorite_profile_ids'):
        request.favorite_profile_ids = set(
            FavoriteUser.objects.filter(owner__user=request.user)
            .values_list('favorite_id', flat=True)
        )
    if profile_id in request.favorite_profile_ids:
        icon = render_to_string('partials/_favorite_star.html', {
            'filled': True,
            'label': gettext('In your favorites'),
        })
        return format_html('<span class="inline-flex align-text-bottom text-amber-700">{}</span>', icon)
    return ''
