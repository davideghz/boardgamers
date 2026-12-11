"""The Telegram Mini App shell.

BotFather points a single Mini App short name at this one URL, so the page
cannot know which location it was opened for until the Telegram JS bridge hands
it the signed `initData`. It therefore renders an empty shell and fetches
everything from the bootstrap endpoint.
"""

from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext as _, pgettext
from django.views.decorators.clickjacking import xframe_options_exempt

# Stand-in the client substitutes with a real slug. The `slug` URL converter
# accepts underscores, so this reverses cleanly.
SLUG_PLACEHOLDER = '__slug__'
ID_PLACEHOLDER = 0


def ui_strings():
    """Every user-facing label in the Mini App.

    Evaluated per request so it follows the active language: the shell renders
    them from whatever Django guessed, and the bootstrap endpoint re-sends them
    in the language the signed initData actually identifies.
    """
    return {
        'loading': _('Loading…'),
        'outside_telegram': _('Open this page from Telegram to see tables and events.'),
        'no_location': _('This link does not specify a location.'),
        'unknown_location': _('Location not found.'),
        'generic_error': _('Something went wrong. Try reopening the app.'),
        'no_activities': _('No upcoming activities here yet.'),
        'seats_free': _('%(count)s seats left'),
        'one_seat_free': _('1 seat left'),
        'no_seats': _('Full'),
        'unlimited': _('Unlimited seats'),
        'joined': _("You're in"),
        'players_title': _('Players'),
        'description_title': _('Description'),
        'links_title': _('Links'),
        'guests_title': _('Bring a guest'),
        'add_guest': _('Add'),
        'remove': _('Remove'),
        'external_players': _('%(count)s players signed up elsewhere'),
        'one_external_player': _('1 player signed up elsewhere'),
        'open_website': _('Open on Board-Gamers'),
        # Events
        'attend': _('Attend'),
        'attending': _("You're attending"),
        'cancel_attendance': _('Cancel participation'),
        'edit_attendance': _('Edit participation'),
        'held': _('You attend with your table: leave it to cancel.'),
        'concluded': _('Event concluded'),
        'days_title': _('When are you coming?'),
        'days_hint': _('Choose one or more days.'),
        'tables_title': _('Tables'),
        'one_table': _('1 table'),
        'tables_count': _('%(count)s tables'),
        'no_tables_event': _('No tables to book'),
        'only_info': _('Information only'),
        'participants': _('%(count)s attending'),
        'one_participant': _('1 attending'),
        'create_table': _('Create a table'),
        'join': pgettext('table', 'Join'),
        'leave': _('Leave'),
        'working': _('One moment…'),
        'connect_title': _('Connect your account to book'),
        'connect_body': _(
            'Link your Telegram account to Board-Gamers and you can join '
            'tables and attend events straight from here.'),
        'connect_action': _('Connect account'),
    }


@xframe_options_exempt
def miniapp(request):
    """Serve the Mini App shell.

    `xframe_options_exempt` is not optional: Telegram Web embeds Mini Apps in an
    iframe, and the project's default X-Frame-Options DENY would render this as
    a blank page on desktop.
    """
    strings = ui_strings()

    return render(request, 'telegram/miniapp.html', {
        'strings': strings,
        'bootstrap_url': reverse('telegram-miniapp-bootstrap'),
        'detail_url': reverse('telegram-miniapp-detail', kwargs={'slug': SLUG_PLACEHOLDER}),
        'join_url': reverse('telegram-miniapp-join', kwargs={'slug': SLUG_PLACEHOLDER}),
        'leave_url': reverse('telegram-miniapp-leave', kwargs={'slug': SLUG_PLACEHOLDER}),
        'event_url': reverse('telegram-miniapp-event', kwargs={'slug': SLUG_PLACEHOLDER}),
        'attend_url': reverse('telegram-miniapp-event-attend', kwargs={'slug': SLUG_PLACEHOLDER}),
        'event_leave_url': reverse('telegram-miniapp-event-leave', kwargs={'slug': SLUG_PLACEHOLDER}),
        'guest_add_url': reverse(
            'telegram-miniapp-guest-add', kwargs={'slug': SLUG_PLACEHOLDER}),
        'guest_remove_url': reverse(
            'telegram-miniapp-guest-remove',
            kwargs={'slug': SLUG_PLACEHOLDER, 'player_id': ID_PLACEHOLDER}),
        'slug_placeholder': SLUG_PLACEHOLDER,
        'id_placeholder': str(ID_PLACEHOLDER),
        # Absolute: this one is opened in the external browser, where the
        # Telegram OAuth flow actually works.
        'connect_url': request.build_absolute_uri(reverse('connect-telegram')),
    })
