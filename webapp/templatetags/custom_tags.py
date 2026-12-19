from collections import namedtuple
import mistune
import nh3

from django import template
from django.urls import translate_url, reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.utils.translation import get_language, gettext_lazy as _, ngettext, pgettext_lazy
import unicodedata
from urllib.parse import urlencode

register = template.Library()

_ALLOWED_TAGS = {"p", "strong", "em", "ul", "ol", "li", "br"}


@register.filter
def km(value):
    """Convert a GeoDjango Distance (or plain meters float) to a formatted km string."""
    try:
        meters = value.m  # GeoDjango Distance object
    except AttributeError:
        meters = float(value)
    return f"{meters / 1000:.1f}".replace(".", ",")


@register.filter
def complexity(weight):
    """A game's BoardGameGeek weight as the level of the library's filter: rendered, its label
    («Complessità media»); `value` and `short_label` («Media») for a «Complessità» title."""
    from webapp.services.game_filters import complexity_level
    return complexity_level(weight)


@register.filter
def render_markdown(value):
    if not value:
        return ""
    html = mistune.html(value)
    clean = nh3.clean(html, tags=_ALLOWED_TAGS)
    return mark_safe(clean)


_JSONLD_ESCAPES = {ord('<'): '\\u003c', ord('>'): '\\u003e', ord('&'): '\\u0026'}


@register.filter
def jsonld(value):
    """JSON already serialized for a <script type="application/ld+json">: escapes <, > and &
    so that user text (a title, a description) can't close the tag."""
    return mark_safe(str(value).translate(_JSONLD_ESCAPES))


@register.filter
def render_guide(value):
    """A guide's body (Guide.body), written in the admin: render_markdown's tags plus headings and links."""
    if not value:
        return ""
    html = mistune.html(value)
    return mark_safe(nh3.clean(html, tags=_ALLOWED_TAGS | {"h2", "h3", "a"}, attributes={"a": {"href"}}))



@register.inclusion_tag("partials/_back_link.html")
def back_link(url_name, *args, label="", query=None):
    """Link back to the page that logically contains the current one."""
    return {"url": reverse(url_name, args=args, query=query), "label": label}


@register.inclusion_tag("tags/location_card.html", takes_context=True)
def location_card(context, location):
    followed_ids = context.get('followed_location_ids', set())
    return {
        'location': location,
        'is_followed': location.id in followed_ids,
        'affiliations': getattr(location, 'public_affiliations', ()),
    }


# ── Cards and rows of tables, events and festivals: the same contents, two layouts ──

def appointment_summary(kind, item, *, day=None, time=None, concluded=False, status=None, count=None,
                        participation=None, organizer=False, alert=None, within_event=False, show_event=True, location=None, viewer=None,
                        banner=False):
    """Shared presentation for activity cards and list rows. Use the matched day in search.
    PROPOSAL: lists keep «Past» quiet, as their «Past» tab already says it; `banner` (a page's, reached
    from anywhere) says it."""
    availability, full = None, False
    count_label = None
    today = timezone.localdate()
    range_label, event_count, spot = '', None, []
    members_only = False
    if kind == 'table':
        day, time = item.date, item.time
        title = item.display_title  # the title is optional: else the game, else «Game TBD»
        status = status or item.status
        if item.location_id:
            place = [item.location.name]
            if item.location.city and item.location.city.casefold() not in item.location.name.casefold():
                place.append(item.location.city)
        else:
            place = [item.event.venue_label] if item.event_id and not within_event else []
        spot = [area.name for area in (item.play_area, item.physical_table) if area]
        # A table named after its game says it once
        game = str(item.game) if item.game_id else ''
        caption = '' if item.title_is_game else game
        if not game and item.title:
            caption = str(_('Game TBD'))
        if location and item.location_id == location.pk:
            place = [str(_('On site'))]
        detail = [caption, item.category.name if item.category_id else '',
                  item.event.name if item.event_id and (show_event or not within_event) else '']
        players = item.total_players
        count = f"{players}/{'∞' if item.unlimited_seats else item.max_players}"
        if item.is_session_active and not concluded and day and day >= today:
            free = item.max_players - players
            full = not item.unlimited_seats and free <= 0
            if item.unlimited_seats:
                availability = _('Unlimited seats')
            elif full:
                availability = _('Table is full')
            else:
                availability = ngettext('%(counter)s seat free of %(max)s', '%(counter)s seats free of %(max)s',
                                        free) % {'counter': free, 'max': item.max_players}
        elif day and day < today:  # PROPOSAL: closed or not, a table of a day gone by is past
            status = 'past'
        count_label = _('players')
    else:
        title = item.name
        # Not published yet (a draft) or blocked: the state says so before the date does
        if not status and item.status != 'published':
            status = item.status
        status = status or ('past' if concluded else None)
        place = [item.place_label if kind == 'event' else item.venue_label]  # the organizer, and the venue when another
        if kind == 'event':
            # Its festival, once public: a draft one is not disclosed
            festival = item.festival if item.festival_id else None
            detail = [festival.name if festival and festival.status == 'published' else '']
            if location:
                if item.venue_location_id == location.pk:
                    place = [str(_('On site'))]
                    if item.organizer_location_id and item.organizer_location_id != location.pk:
                        place.append(str(_('Hosted for %(name)s')) % {'name': item.organizer_location.name})
                elif item.organizer_location_id == location.pk:
                    place = [str(_('Off site')), item.venue_label] if item.venue_label else []
                else:
                    place = [item.place_label, str(_('Sponsored event'))]
            city = item.venue.city
            if city and not (location and item.venue_location_id == location.pk) and not any(
                    city.casefold() in part.casefold() for part in place if part):
                place.append(city)
        else:
            detail = [item.venue.city if item.venue else '']
            range_label, event_count = item.schedule_label, getattr(item, 'initiative_count', None)
        if kind != 'event' or item.status != 'published' or day is None or not item.show_participants:
            count = None  # a festival gathers several events; nobody attends a draft; or not shown
        if count is not None:
            count_label = ngettext('person expected', 'people expected', count)
    status_label, status_tone = STATUS_BADGES.get(status, (status, 'neutral')) if status else (None, None)
    if kind != 'table' and is_feminine(item) and status in FEMININE_STATES:
        status_label = FEMININE_STATES[status]  # «Serata giochi», «Fiera»: «Annullata», «Passata»
    if viewer and not concluded and day and day >= today and not within_event:
        if kind == 'table' and item.pk in viewer.upcoming_table_ids:
            participation = 'table'
        elif kind == 'event':
            attending = getattr(item, 'viewer_attending', None)
            if attending is None:
                attending = item.pk in viewer.upcoming_participations.event_ids
            if attending:
                participation = 'event'
        elif kind == 'festival' and item.pk in viewer.attended_festival_ids:
            participation = 'event'
        if not participation:
            if kind == 'table' and item.location_id:
                members_only = viewer.table_join_access(item.location).needs_membership
            elif kind in ('table', 'event'):
                event = item if kind == 'event' else item.event
                if event and event.organizer_location_id and (kind == 'table' or event.participation_enabled):
                    members_only = viewer.event_join_access(event.organizer_location).needs_membership
    if alert:
        note = alert
    elif participation:
        note = (_("You're attending") if participation == 'event' else _("You're in"), 'success')
    elif status_label and status not in QUIET_STATES and (banner or status != 'past'):
        note = (status_label, status_tone)
    elif members_only:
        note = (_('Members only'), 'neutral')
    else:
        note = (_('You organize'), 'neutral') if organizer else (None, None)
    # PROPOSAL: three tiers of artwork, by the image there is. 1, a banner of its own (an event's or a
    # festival's cover, a table's custom cover): the protagonist, shown whole. 2, an image to recognize
    # it by (a table's game box, the organizer's logo an event falls back to): small, whole, on its
    # blurred copy. 3, none: the brand colour and the type's icon, never a stand-in picture.
    cover = getattr(item, 'custom_cover' if kind == 'table' else 'cover')
    own = cover.url if cover else None
    identity = None
    if not own and kind == 'table' and item.game_id and item.game.image:
        identity = item.game.image.url
    elif not own and kind == 'event' and item.organizer_location_id and item.organizer_location.cover:
        identity = item.organizer_location.cover.url
    tier = 1 if own else 2 if identity else 3
    return {
        'kind': kind, 'type_label': TYPE_BADGES[kind] if kind == 'table' else item.get_type_display(), 'title': title, 'url': item.get_absolute_url(),
        'day': day, 'time': time, 'other_year': bool(day) and day.year != today.year,
        'status': status, 'status_label': status_label, 'status_tone': status_tone,
        'note_label': note[0], 'note_tone': note[1],
        'detail': ' · '.join(part for part in detail if part), 'place': ' · '.join(part for part in place + spot if part),
        'venue': ' · '.join(part for part in place if part), 'spot': ' · '.join(part for part in spot if part),
        'count': count, 'count_label': count_label, 'participation': participation,
        'tier': tier, 'image_url': own or identity, 'box': tier == 2, 'box_tilt': kind == 'table',
        'availability': availability, 'full': full,
        'range': range_label, 'event_count': event_count,
    }


def _card_attendance(context, event, day):
    """The people expected on the event card's day. Pages listing several cards pass
    `day_attendance` (services.event_attendance.day_attendance) for all of them; without it, the
    card asks alone."""
    if day is None:
        return None
    from webapp.services.event_attendance import day_attendance
    counts = context.get('day_attendance')
    if counts is None:
        counts = day_attendance([event])
    return counts.get((event.pk, day.date), 0)


def _card(summary):
    return {'s': summary}


@register.simple_tag
def festival_summary(festival):
    """PROPOSAL: a festival's summary for its overview's banner (kicker, note), as its card has it, with
    «Past» said as banners say it."""
    day = festival.display_day()
    return appointment_summary('festival', festival, day=day.date if day else None,
                               time=day.opening_time if day else None, concluded=festival.is_concluded(), banner=True)


@register.simple_tag
def festival_art(festival):
    """PROPOSAL: a festival's artwork tier where there is no summary (its pages' banner and band): 1 with
    a cover of its own, else 3, as appointment_summary has it."""
    url = festival.cover.url if festival.cover else None
    return {'kind': 'festival', 'tier': 1 if url else 3, 'image_url': url, 'box': False, 'box_tilt': False}


@register.inclusion_tag("tags/activity_card.html", takes_context=True)
def table_card(context, table):
    # Pages that pass `joined_table_ids` (the viewer's upcoming tables) mark the ones they're in
    joined = table.pk in context.get('joined_table_ids', ())
    summary = appointment_summary('table', table, participation='table' if joined else None,
                                  location=context.get('location'), viewer=context.get('viewer'))
    return _card(summary)


@register.inclusion_tag("tags/activity_card.html", takes_context=True)
def event_card(context, event, today=None):
    """An event's card: its next day (else the last) with that day's opening time, and the people
    expected that day."""
    day = event.display_day(today)
    summary = appointment_summary(
        'event', event, day=day.date if day else None, time=day.opening_time if day else None,
        concluded=event.is_concluded(today), count=_card_attendance(context, event, day),
        location=context.get('location'), viewer=context.get('viewer'))
    return _card(summary)


@register.inclusion_tag("tags/activity_card.html", takes_context=True)
def festival_card(context, festival, today=None):
    """A festival's card, the activity card (PROPOSAL) with the festival's violet: its span of days, where, its public initiatives (annotate
    `initiative_count`) and, for who attends (`attended_festival_ids` from the page), «You're
    attending». No count of people: it gathers several events. Prefetch its `dates`."""
    day = festival.display_day(today)
    attending = festival.pk in context.get('attended_festival_ids', ())
    return _card(appointment_summary(
        'festival', festival, day=day.date if day else None, time=day.opening_time if day else None,
        concluded=festival.is_concluded(today), participation='event' if attending else None))


@register.inclusion_tag("tags/event_grid_cell.html")
def event_grid_cell(table, back=''):
    return {'table': table, 'back': back}


@register.simple_tag(takes_context=True)
def query_transform(context, **kwargs):
    """Return the current querystring (without leading '?') with the given
    params overridden. A param passed as '' or None is removed. Any other
    current params are preserved, which keeps independent filters composable."""
    request = context.get('request')
    if request is None:
        return ''
    params = request.GET.copy()
    for key, value in kwargs.items():
        if value in ('', None):
            params.pop(key, None)
        else:
            params[key] = value
    return params.urlencode()


@register.simple_tag(takes_context=True)
def alternate_url(context, lang_code):
    request = context["request"]
    current_url = request.build_absolute_uri()
    return translate_url(current_url, lang_code)


@register.simple_tag(takes_context=True)
def canonical_url(context):
    """Restituisce l'URL canonico nella lingua corrente."""
    request = context["request"]
    return request.build_absolute_uri()


@register.simple_tag(takes_context=True)
def social_auth_url(context, backend):
    """
    Genera l'URL per l'autenticazione social con la lingua corrente salvata nello state.
    Questo permette di preservare la lingua dell'utente durante il flusso OAuth
    senza dover configurare redirect URI multipli in Google Console.
    
    Usage: {% social_auth_url 'google-oauth2' %}
    """
    from django.utils.translation import get_language, override
    
    current_lang = get_language()
    
    # Forza la generazione di un URL non localizzato
    # usando override(None) per disattivare temporaneamente i18n
    with override(None):
        base_url = reverse('social:begin', args=[backend])
    
    # Aggiungi la lingua come parametro 'lang'
    # La custom view auth_with_language lo salverà nella sessione
    params = {'lang': current_lang}
    
    return f"{base_url}?{urlencode(params)}"


# ── Components ────────────────────────────────────────────────────────────────
# One look per element, shared by every page; /dev/ui/ shows them all (DEBUG only).

@register.inclusion_tag("components/button.html")
def button(label, url=None, variant="primary", size="md", type="submit", icon=None, full=False,
           disabled=False, extra_class="", target=None, dialog=None, tone=None, label_id=None, name=None, value=None,
           popover=None, busy_label=None):
    return {"label": label, "label_id": label_id, "url": url, "variant": variant, "size": size, "type": type, "icon": icon,
            "full": full, "disabled": disabled, "extra_class": extra_class, "target": target,
            "dialog": dialog, "tone": tone, "name": name, "value": value, "popover": popover,
            "busy_label": busy_label}


@register.inclusion_tag("components/icon.html")
def icon(name, css_class="w-4 h-4"):
    return {"name": name, "class": css_class}


@register.inclusion_tag("components/badge.html")
def badge(label, tone="neutral"):
    return {"label": label, "tone": tone}


# State words follow docs/ui-glossary.md; a state is always filled, a type always outlined.
STATUS_BADGES = {
    "draft": (pgettext_lazy("status", "Draft"), "warning"),
    "published": (pgettext_lazy("status", "Published"), "success"),
    "upcoming": (pgettext_lazy("status", "Upcoming"), "info"),
    "open": (pgettext_lazy("status", "Open"), "success"),
    "ongoing": (pgettext_lazy("status", "Ongoing"), "info"),
    "full": (pgettext_lazy("status", "Full"), "warning"),
    "closed": (pgettext_lazy("status", "Closed"), "neutral"),
    "past": (pgettext_lazy("status", "Past"), "neutral"),
    "pending": (pgettext_lazy("status", "Pending"), "warning"),
    "active": (pgettext_lazy("status", "Active"), "success"),
    "rejected": (pgettext_lazy("status", "Rejected"), "danger"),
    "cancelled": (pgettext_lazy("status", "Cancelled"), "danger"),
    "expired": (pgettext_lazy("status", "Expired"), "neutral"),
    "blocked": (pgettext_lazy("status", "Blocked"), "danger"),
    "overdue": (pgettext_lazy("status", "Overdue"), "danger"),
    # A library's, a setting that lasts: by the title of its page (page_header's `status`)
    "public": (pgettext_lazy("library", "Public"), "success"),
    "private": (pgettext_lazy("library", "Private"), "neutral"),
}
#: The states said of an event or a festival whose type is feminine in Italian (Event.FEMININE_TYPES)
FEMININE_STATES = {
    "published": pgettext_lazy("feminine status", "Published"),
    "past": pgettext_lazy("feminine status", "Past"),
    "cancelled": pgettext_lazy("feminine status", "Cancelled"),
    "blocked": pgettext_lazy("feminine status", "Blocked"),
}
#: The states cards and rows leave unsaid, being the usual ones of what is still to come
QUIET_STATES = {'open', 'published', 'upcoming'}
TYPE_BADGES = {
    "table": pgettext_lazy("appointment type", "Table"),
    "event": pgettext_lazy("appointment type", "Event"),
    "festival": pgettext_lazy("appointment type", "Festival"),
}
ROLE_BADGES = {
    "creator": (pgettext_lazy("location role", "Owner"), "info"),
    "manager": (pgettext_lazy("location role", "Manager"), "info"),
    "member": (pgettext_lazy("location role", "Member"), "success"),
    "organizer": (pgettext_lazy("location role", "Organizer"), "outline"),
}
#: The viewer's tie to a location (viewer.my_locations), as the note of its row: the roles' words,
#: a membership waiting for an answer, a follow
LOCATION_TIES = {
    **ROLE_BADGES,
    "pending": (_("Membership pending"), "warning"),
    "follower": (_("Followed"), "neutral"),
}


@register.filter(name='feminine')
def is_feminine(item):
    """Whether the word of an event's or a festival's type is feminine in Italian (FEMININE_TYPES)."""
    return item.type in item.FEMININE_TYPES


@register.simple_tag
def state_word(item, status):
    """`status` as said of an event or a festival: «Pubblicato», «Pubblicata» for a feminine type."""
    if is_feminine(item) and status in FEMININE_STATES:
        return FEMININE_STATES[status]
    return STATUS_BADGES.get(status, (status,))[0]


@register.inclusion_tag("components/badge.html")
def status_badge(status):
    label, tone = STATUS_BADGES.get(status, (status, "neutral"))
    return {"label": label, "tone": tone}


@register.inclusion_tag("components/badge.html")
def type_badge(kind):
    return {"label": TYPE_BADGES.get(kind, kind), "tone": "outline"}


@register.inclusion_tag("components/role_badge.html")
def role_badge(role):
    label, tone = ROLE_BADGES.get(role, (role, "neutral"))
    return {"label": label, "tone": tone}


@register.inclusion_tag("components/note.html")
def note(label, tone="neutral"):
    return {"label": label, "tone": tone}


@register.inclusion_tag("components/note.html")
def location_tie(role):
    label, tone = LOCATION_TIES.get(role, (role, "neutral"))
    return {"label": label, "tone": tone}


@register.inclusion_tag("components/page_header.html")
def page_header(title, count=None, subtitle=None, action_label=None, action_url=None, action_icon="plus",
                back_url=None, back_label="", status=None):
    return {"title": title, "count": count, "subtitle": subtitle, "action_label": action_label,
            "action_url": action_url, "action_icon": action_icon, "back_url": back_url, "back_label": back_label,
            "status": status}


@register.inclusion_tag("components/see_all.html")
def see_all(url, aria_label="", feminine=False, tabs="", past_url=""):
    """«Vedi tutti →», from a section's first items to the page with all of them, always under the
    section, after its items. `feminine` says «Vedi tutte» (activities, festivals, locations);
    `aria_label` names what, where sections sit side by side. `tabs`, the prefix of an «In
    programma» / «Passati» toggle, leads it to `past_url` on «Passati» (showTab in base_webapp.html)."""
    label = pgettext_lazy("feminine", "See all") if feminine else _("See all")
    return {"url": url, "label": label, "aria_label": aria_label, "tabs": tabs, "past_url": past_url}


#: From how many values a filter's menu gets a field to look them up (filter_menu_chip)
FILTER_MENU_LOOKUP = 8


@register.inclusion_tag("components/filter_menu_chip.html", takes_context=True)
def filter_menu_chip(context, param, label, options, all_label, icon=None, heading=None, selected_label=None,
                     drop=''):
    """A list's filter with more values (components/filter_menu_chip.html): the GET parameter
    `param`, `options` as (value, label). Each entry keeps the other parameters and drops the page,
    and the parameters in `drop` (comma separated: those that depend on this one).
    `selected_label` names a current value that is not among the options.

    Nothing with a single value, unless one is chosen (it must be removable); with more than
    FILTER_MENU_LOOKUP a field on top of the menu looks them up as one types."""
    request = context['request']
    current = request.GET.get(param, '')
    options = list(options)
    if len(options) < 2 and not current:
        return {'hidden': True}

    def url(value):
        query = request.GET.copy()
        for name in ['page', *filter(None, drop.split(','))]:
            query.pop(name, None)
        if value:
            query[param] = value
        else:
            query.pop(param, None)
        return f'?{query.urlencode()}' if query else request.path

    def key(name):  # what the lookup matches: lower case, no accents, as the field's words
        return ''.join(c for c in unicodedata.normalize('NFD', str(name)) if not unicodedata.combining(c)).lower()

    items = [{'label': name, 'key': key(name), 'url': url(str(value)), 'selected': str(value) == current}
             for value, name in options]
    selected = next((item['label'] for item in items if item['selected']), None)
    return {'menu_id': f'filter-{param}-menu', 'label': label, 'icon': icon, 'heading': heading,
            'all_label': all_label, 'all_url': url(''), 'options': items,
            'lookup': len(items) > FILTER_MENU_LOOKUP,
            'selected_label': selected or (selected_label if current else None)}


@register.inclusion_tag("components/empty_state.html")
def empty_state(message, detail=None, action_label=None, action_url=None, action_icon="plus", icon=None,
                access=None, location=None):
    return {"message": message, "detail": detail, "action_label": action_label, "action_url": action_url,
            "action_icon": action_icon, "icon": icon, "access": access, "location": location}


@register.inclusion_tag("components/manage_tile.html")
def manage_tile(url, title, description=None, icon=None, count=None):
    return {"url": url, "title": title, "description": description, "icon": icon, "count": count}


@register.inclusion_tag("components/todo_card.html")
def todo_card(url, title, count, description=None, tone="warning"):
    return {"url": url, "title": title, "count": count, "description": description, "tone": tone}


@register.inclusion_tag("components/participation_status.html")
def participation_status(kind="table", leave_dialog=None, compact=False, change_dialog=None, actions_class="",
                         full=False, on_dark=False):
    return {"kind": kind, "compact": compact, "change_dialog": change_dialog, "actions_class": actions_class,
            "full": full, "action_dialog": change_dialog or leave_dialog,
            "action_variant": "on_dark" if on_dark else "secondary", "action_tone": "link" if change_dialog else "danger"}


@register.inclusion_tag("components/confirm_dialog.html", takes_context=True)
def confirm_dialog(context, dialog_id, title, action_url, confirm_label, message=None, danger=True):
    return {"dialog_id": dialog_id, "title": title, "action_url": action_url, "confirm_label": confirm_label,
            "message": message, "danger": danger, "csrf_token": context.get("csrf_token")}


@register.simple_tag(takes_context=True)
def location_relation(context, location):
    """The viewer's relation to `location`: manager, member, pending, follower, visitor or
    anonymous (see services/viewer.py). Usage: {% location_relation location as rel %}."""
    return context['viewer'].relation(location)


@register.inclusion_tag("components/joined_dialog.html")
def joined_dialog(share_title, message, share_label=None):
    return {"share_title": share_title, "message": message, "share_label": share_label}


@register.filter
def in_set(value, values):
    """True when `value` is in the collection `values` (e.g. a table among the viewer's)."""
    return value in (values or ())


@register.filter
def in_list(value, names):
    """True when `value` is one of the comma-separated `names` (e.g. the current URL name
    against the pages a menu entry stands for)."""
    return value in [name.strip() for name in names.split(',')]


@register.inclusion_tag("components/appointment_row.html", takes_context=True)
def appointment_row(context, kind, item, past=False, status=None, mine=False, url=None, compact=False, edit=True,
                    joined=False, overlaps=False, conflict=False, back='', within_event=False, show_event=False,
                    post_actions=(), caption='', day=None):
    """A table, event or festival (kind 'table', 'event', 'festival') in a list: the
    body of its card (appointment_summary), with optional artwork on the right.

    An event is dated by the day the list matched (`matching_date`, `matching_time`), and `past`
    lists mark it «Passato» as its card does once it is over.

    `mine` (the user's own lists: My activities, the home's next activities): being in it goes
    without saying, so no «You're in»; «You organize» when the user neither plays nor attends
    (the `playing` / `attending` annotations); the tables the user created, and the events of the
    locations they manage, offer edit and duplicate.
    `compact`: no cover, the date block on the row's left edge. `edit=False` leaves out edit and
    duplicate (the home's next activities).
    `url` replaces the item's page (e.g. its management page). Lists of many rows count for all of
    them first (services.appointments.with_row_counts).

    An event's tables (its «Tavoli», its program, a festival's): `within_event` leaves out the
    venue, and the event unless `show_event` (a festival's lists say whose table it is); `joined` says «You're in», `overlaps` that
    it clashes with another of the viewer's, `conflict` that its station is taken twice; `back`
    ('festival-program') makes the table's page lead back there.

    `post_actions` (management lists: answering a request, unlinking) are buttons under the row, each
    a form of its own (`PostAction`), with a `caption` on their left; `day` dates the row when the
    list matched none."""
    organizer, actions = False, []
    if mine:
        overlaps = overlaps or getattr(item, 'overlapping', False)
        organizer = not getattr(item, 'playing' if kind == 'table' else 'attending', False)
        user = context.get('user')
        if edit and kind == 'table' and not item.event_id and user and item.author_id == getattr(
                getattr(user, 'user_profile', None), 'id', None):
            if item.status != item.CLOSED and item.location_id:
                actions.append((_('Edit'), reverse('location-table-update', args=[item.location.slug, item.slug]),
                                'pencil'))
            actions.append((_('Duplicate table'), reverse('table-duplicate', args=[item.slug]), 'copy'))
        # A location's event, for its managers (services.duplication.can_duplicate_event), without a query per row
        viewer = context.get('viewer')
        if edit and kind == 'event' and viewer and item.organizer_location_id in viewer.managed_location_ids:
            actions.append((_('Edit'), reverse('event-manage-data', args=[item.slug]), 'pencil'))
            if item.status != 'blocked':
                actions.append((_('Duplicate event'), reverse('event-duplicate', args=[item.slug]), 'copy'))
    day, count = getattr(item, 'matching_date', None) or day, None
    if kind == 'event' and day and item.status == 'published':
        count = getattr(item, 'row_attendance', None)
        if count is None:
            from webapp.services.event_attendance import day_attendance
            count = day_attendance([item]).get((item.pk, day), 0)
    alert = ((_('Conflict'), 'danger') if conflict else (_('Overlaps'), 'warning') if overlaps else None)
    summary = appointment_summary(kind, item, day=day, time=getattr(item, 'matching_time', None), concluded=past,
                                  status=status, count=count, organizer=organizer, alert=alert,
                                  participation='table' if joined else None, within_event=within_event,
                                  show_event=show_event, viewer=context.get('viewer') if not mine else None)
    url = url or summary['url'] + (f'?from={back}' if back else '')
    return {'by_date': context.get('by_date', False), 's': summary, 'url': url, 'actions': actions, 'compact': compact, 'post_actions': post_actions,
            'caption': caption, 'csrf_token': context.get('csrf_token')}


#: A button under a row that posts `name=value` to `url`, after the `confirm` question when given.
#: variant: primary · secondary · danger, as `button`.
PostAction = namedtuple('PostAction', 'label url name value variant confirm confirm_label',
                        defaults=('secondary', '', ''))


@register.inclusion_tag("components/appointment_row.html", takes_context=True)
def link_request_row(context, link_request, side, location=None):
    """A pending link between a festival and an event as seen from `side` (FestivalLinkRequest.FESTIVAL:
    the festival's managers, who see the event; EVENT: the event's, who see the festival), with the
    answers that side may give: accept and decline what it received, withdraw what it sent. With
    `location`, the answers go through that location's page of festival invitations."""
    from webapp.models import FestivalLinkRequest
    from webapp.services.festivals import ACCEPT, DECLINE, WITHDRAW
    for_festival = side == FestivalLinkRequest.FESTIVAL
    item = link_request.event if for_festival else link_request.festival
    received = link_request.initiated_by != side
    if for_festival:
        url = reverse('festival-link-request-decision', args=[link_request.festival.slug, link_request.pk])
    elif location is not None:
        url = reverse('location-festival-invitation-decision', args=[location.slug, link_request.pk])
    else:
        url = reverse('event-festival-request-decision', args=[link_request.event.slug, link_request.pk])
    sender = link_request.created_by.nickname if link_request.created_by_id else ''
    if received:
        post_actions = [
            PostAction(_('Accept'), url, 'action', ACCEPT, 'primary'),
            PostAction(_('Decline'), url, 'action', DECLINE, 'secondary',
                       _('Decline this invitation?') if not for_festival else _('Decline this request?'), _('Decline')),
        ]
        caption = (_('Invited by %(name)s') if not for_festival else _('Requested by %(name)s')) % {'name': sender} \
            if sender else ''
    else:
        post_actions = [PostAction(
            _('Withdraw'), url, 'action', WITHDRAW, 'secondary',
            _('Withdraw this request?') if not for_festival else _('Withdraw this invitation?'), _('Withdraw'))]
        caption = _('Waiting for an answer')
    if location is not None:
        # The location's page lists the invitations of all its events: say which
        caption = ' · '.join(part for part in (link_request.event.name, str(caption)) if part)
    return appointment_row(context, 'event' if for_festival else 'festival', item,
                           status=None if received else 'pending', post_actions=post_actions, caption=caption,
                           day=_row_day(item))


@register.inclusion_tag("components/appointment_row.html", takes_context=True)
def linked_event_row(context, event, festival):
    """An event linked to a festival, in the festival's panel, with «Unlink»."""
    url = reverse('festival-link', args=[festival.slug])
    unlink = PostAction(_('Unlink event'), url, 'remove', event.pk, 'secondary',
                        _('Unlink this event from the festival?'), _('Unlink'))
    return appointment_row(context, 'event', event, post_actions=[unlink], day=_row_day(event))


def _row_day(item):
    day = item.display_day()
    return day.date if day else None


@register.inclusion_tag("components/create_menu.html", takes_context=True)
def create_menu(context, menu_id, location=None, primary=False, trigger_id=None, secondary_class="",
                icon_class=None, label=None):
    """The "+ Create" menu (plan F1) with only the entries the viewer may use.

    Site-wide: a table (anonymous users go through the login first; on a location's or an
    event's pages, there), an event where the user
    may create one, a festival when signed in, a location for who doesn't run one yet.
    With `location`: a table and an event at that location, each only if the viewer may (the
    location page's main action, «+ Crea qui»). `label` replaces «Crea» on the button."""
    from urllib.parse import urlencode

    from webapp.services.viewer import get_viewer

    viewer = get_viewer(context['request'])
    items = []
    if location is not None:
        if viewer.table_creation_access(location).allowed:
            # As the page's «Crea un tavolo qui»: the calendar, where the location books its spaces
            table_view = 'location-calendar' if location.enable_calendar else 'location-table-create'
            items.append({'label': pgettext_lazy('create menu', 'Table'), 'hint': _('A game night here'), 'icon': 'bolt',
                          'url': reverse(table_view, args=[location.slug])})
        if viewer.event_creation_access(location).allowed:
            items.append({'label': pgettext_lazy('create menu', 'Event'), 'hint': _('One or more days of play here'), 'icon': 'calendar',
                          'url': reverse('location-event-create', args=[location.slug])})
    else:
        # On a location's or an event's pages the table goes there (table_new_view checks it)
        match = context['request'].resolver_match
        table_query = {}
        page_location = None
        if match and match.url_name in ('location-detail', 'location-calendar'):
            table_query['location'] = match.kwargs.get('slug')
            page_location = context.get('location')
        elif match and match.url_name in ('event_detail', 'event-program'):
            table_query['event'] = match.kwargs.get('slug')
        table_url = reverse('table-new', query=table_query or None)
        if not viewer.is_authenticated:
            table_url = f"{reverse('login')}?{urlencode({'next': table_url})}"
        items.append({'label': pgettext_lazy('create menu', 'Table'), 'hint': _('A game night at a location'), 'icon': 'bolt',
                      'url': table_url})
        # On a location's page the event goes there too, if the viewer may create one there
        if page_location is not None and viewer.event_creation_access(page_location).allowed:
            items.append({'label': pgettext_lazy('create menu', 'Event'), 'hint': _('One or more days of play here'),
                          'icon': 'calendar', 'url': reverse('location-event-create', args=[page_location.slug])})
        elif viewer.can_create_events:
            items.append({'label': pgettext_lazy('create menu', 'Event'), 'hint': _('One or more days of play at a location'),
                          'icon': 'calendar', 'url': reverse('event-create')})
        if viewer.is_authenticated:
            items.append({'label': pgettext_lazy('create menu', 'Festival'), 'hint': _('Gathers the events of several locations'),
                          'icon': 'users', 'url': reverse('festival-create')})
        if not viewer.managed_location_ids:
            items.append({'label': pgettext_lazy('create menu', 'Location'), 'hint': _('A club, a game library or a shop'),
                          'icon': 'map-pin', 'url': reverse('location-create')})
    return {'menu_id': menu_id, 'items': items, 'primary': primary, 'trigger_id': trigger_id,
            'secondary_class': secondary_class, 'icon_class': icon_class, 'label': label}


@register.inclusion_tag("components/action_bar.html")
def action_bar(share_title, edit_url=None, manage_url=None, duplicate_url=None, share=True,
               manage_label=None, manage_icon="cog"):
    """The detail pages' Edit, Manage and More (Duplicate, Share) in one place (plan F3); without
    `share` when the page has it elsewhere (an event's and a festival's side column, a table's
    and a location's by the back link). `manage_label` and `manage_icon` name what Manage leads to."""
    more = [{'label': pgettext_lazy("page actions", "Duplicate"), 'url': duplicate_url, 'icon': 'copy'},
            {'label': _("Share"), 'icon': 'share', 'share_title': share_title}]
    return {'share_title': share_title, 'edit_url': edit_url, 'manage_url': manage_url,
            'manage_label': manage_label, 'manage_icon': manage_icon,
            'duplicate_url': duplicate_url, 'share': share, 'more': more}


@register.inclusion_tag("components/field_errors.html")
def field_errors(field):
    return {'field': field}


@register.inclusion_tag("components/error_summary.html")
def error_summary(*forms, preview=False):
    """Every error of `forms` (forms or formsets), each as (label, message, anchor) with the id of
    its field when it has one. Non-field errors come first, without a label or link. `preview=True`
    (for /dev/ui/) omits the live alert id and auto-focus hook."""
    errors = []
    for form in forms:
        if form is None or form == '':
            continue
        if hasattr(form, 'non_form_errors'):  # a formset
            errors += [(None, str(message), None) for message in form.non_form_errors()]
            members = [member for member in form.forms if member.has_changed() or member.errors]
        else:
            members = [form]
        for member in members:
            errors += [(None, str(message), None) for message in member.non_field_errors()]
            for field in member:
                if field.is_hidden and not field.errors:
                    continue
                label = str(field.label) if field.label else None
                for message in field.errors:
                    errors.append((label, str(message), field.auto_id))
    return {'errors': errors, 'preview': preview}
