from django import template
from django.template.loader import render_to_string
from django.utils.html import format_html
from django.utils.translation import gettext

from webapp.services.viewer import get_viewer

register = template.Library()


@register.simple_tag(takes_context=True)
def favorite_star(context, profile_id):
    """Show the viewer's favorite marker using profile IDs, never nicknames.

    Write it right after the name, with no space: the marker brings its own leading
    space, so lists like "Alice, Bob" stay without a stray space before the comma.
    """
    # The context's own request: an {% include ... only %} drops the `request` variable, not this.
    request = getattr(context, 'request', None)
    if not profile_id or request is None:
        return ''
    if profile_id in get_viewer(request).favorite_profile_ids:
        icon = render_to_string('partials/_favorite_star.html', {
            'filled': True,
            'label': gettext('In your favorites'),
        })
        return format_html(' <span class="inline-flex align-text-bottom text-warning">{}</span>', icon)
    return ''
