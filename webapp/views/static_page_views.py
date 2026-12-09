import json
from datetime import time as datetime_time, timedelta
from types import SimpleNamespace

from django import forms
from django.contrib import messages
from django.contrib.gis.geoip2 import GeoIP2, GeoIP2Exception
from django.contrib.gis.geos import Point
from django.contrib.gis.db.models.functions import Distance as DbDistance
from django.contrib.gis.measure import Distance

from django.db.models import Count, Prefetch
from django.http import Http404
from django.shortcuts import get_object_or_404, render, redirect
from django.urls import reverse, translate_url
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import get_language_info, gettext, gettext_lazy as _, ngettext

from geoip2.errors import AddressNotFoundError
from meta.views import Meta
import mistune
import nh3

from webapp import emails
from webapp.forms import CustomLoginForm, ContactForm, EventDateForm, LocationPickerWidget
from webapp.messages import MSG_INSERT_ADDRESS_TO_FIND_NEAR_LOCATIONS, MSG_CONTACT_MESSAGE_SENT_SUCCESSFULLY, \
    MSG_CONTACT_MESSAGE_ERROR
from webapp.models import Comment, UserProfile, Game, Table, Location, FAQ, Guide, Player, Event, Festival, \
    Membership, LocationAccess
from webapp.services.appointments import (ACTIVITY_CARDS, FESTIVAL_CARDS, by_day, events_at, festival_cards,
                                          past_events)
from webapp.services.event_attendance import day_attendance
from webapp.services.manager_todo import manager_todo
from webapp.services.my_activities import next_activities
from webapp.services import ui_personas
from webapp.services.viewer import get_viewer
from webapp.templatetags.custom_tags import STATUS_BADGES, TYPE_BADGES
from webapp.views.event_views import upcoming_events_queryset

# for debug page
import environ
environ.Env.read_env()
from django.conf import settings
from django.contrib.auth import login as auth_login, logout as auth_logout
from django.contrib.auth.models import User


def homepage_view(request):
    user_location = None
    user_created_locations = None
    user_created_locations_ids = []

    viewer = get_viewer(request)
    if request.user.is_authenticated:
        user_created_locations = request.user.user_profile.locations.all()
        user_created_locations_ids = viewer.created_location_ids
        profile = request.user.user_profile
        try:
            if profile.latitude and profile.longitude:
                user_location = Point(float(profile.longitude), float(profile.latitude), srid=4326)
        except (TypeError, ValueError):
            pass

    today = timezone.localdate()

    comments_prefetch = Prefetch('comments', queryset=Comment.objects.select_related('author', 'author__user'))
    players_prefetch = Prefetch('player_set', queryset=Player.objects.select_related('user_profile__user', 'guest_profile'))
    games_prefetch = Prefetch('game', queryset=Game.objects.all())

    # Query per i tavoli futuri
    future_tables = Table.objects.select_related('author', 'author__user', 'location', 'play_area', 'physical_table').prefetch_related(
        comments_prefetch, players_prefetch, games_prefetch
    ).filter(date__gte=today, event__isnull=True).order_by('date')

    # Query per i tavoli passati
    past_tables = Table.objects.select_related('author', 'author__user', 'location', 'play_area', 'physical_table').prefetch_related(
        comments_prefetch, players_prefetch, games_prefetch
    ).filter(date__lt=today, event__isnull=True).order_by('-date')[:12]

    # Se la posizione dell'utente è disponibile, ordina i tavoli futuri per distanza e filtra le locations vicine
    if user_location:
        future_tables = future_tables.annotate(distance=DbDistance('location__point', user_location)).order_by('date')
        if user_created_locations is not None:
            user_created_locations = user_created_locations.annotate(distance=DbDistance('point', user_location)).order_by('distance')
        nearby_locations = (Location.objects.annotate(distance=DbDistance('point', user_location))
                            .exclude(id__in=user_created_locations_ids)
                            .order_by('distance'))
        location_message = None  # Nessun messaggio se la posizione è presente
    else:
        # Se la posizione non è disponibile, mostra 10 locations randomiche
        nearby_locations = (Location.objects.annotate(random_order=Count('id'))
                            .exclude(id__in=user_created_locations_ids)
                            .order_by('?'))
        location_message = MSG_INSERT_ADDRESS_TO_FIND_NEAR_LOCATIONS

    followed_future_tables = []
    followed_past_tables = []
    followed_location_ids = viewer.followed_location_ids
    # The user's own locations: followed, run, or joined as a member.
    my_location_ids = viewer.own_location_ids
    if request.user.is_authenticated:
        if my_location_ids:
            followed_future_tables = (
                Table.objects
                .select_related('author', 'author__user', 'location', 'play_area', 'physical_table')
                .prefetch_related(comments_prefetch, players_prefetch, games_prefetch)
                .filter(location__in=my_location_ids, date__gte=today, event__isnull=True)
                .order_by('date')
            )
            followed_past_tables = (
                Table.objects
                .select_related('author', 'author__user', 'location', 'play_area', 'physical_table')
                .prefetch_related(comments_prefetch, players_prefetch, games_prefetch)
                .filter(location__in=my_location_ids, date__lt=today, event__isnull=True)
                .order_by('-date')[:12]
            )

    # Users see their own locations' tables; when those have none, the public ones,
    # so a new account never gets a poorer home page than a visitor.
    shows_my_tables = bool(my_location_ids) and followed_future_tables.exists()
    if shows_my_tables:
        future_tables, past_tables = followed_future_tables, followed_past_tables

    # Events follow the same rule: those organized, hosted or sponsored by the user's
    # locations, else the public ones
    upcoming_events = []
    if my_location_ids:
        upcoming_events = list(upcoming_events_queryset().filter(
            pk__in=events_at(my_location_ids).values('pk'))[:6])
    shows_my_events = bool(upcoming_events)
    if not upcoming_events:
        upcoming_events = upcoming_events_queryset(limit=6)
    # The past ones follow the same rule
    ended_events = past_events(my_location_ids) if my_location_ids else []
    if not ended_events:
        ended_events = past_events()

    upcoming_festivals = list(festival_cards(today)[:FESTIVAL_CARDS])

    context = {
        'future_tables': future_tables,
        'past_tables': past_tables,
        'shows_my_tables': shows_my_tables,
        'has_my_locations': bool(my_location_ids),
        'upcoming_events': upcoming_events,
        'upcoming_appointments': by_day(future_tables[:ACTIVITY_CARDS], upcoming_events, today)[:ACTIVITY_CARDS],
        'past_appointments': by_day(past_tables[:ACTIVITY_CARDS], ended_events, today, past=True)[:ACTIVITY_CARDS],
        'festival_items': [('festival', festival) for festival in upcoming_festivals],
        'shows_my_appointments': shows_my_tables and shows_my_events,
        'upcoming_festivals': upcoming_festivals,
        'attended_festival_ids': viewer.attended_festival_ids,
        # The people expected on the day each event card shows
        'day_attendance': day_attendance([*upcoming_events, *ended_events]),
        'nearby_locations': nearby_locations,
        'location_message': location_message,
        'login_form': CustomLoginForm(),
        'user_created_locations': user_created_locations,
        'followed_location_ids': followed_location_ids,
        'today': today,
        'meta': Meta(
            title=_("Home"),  # as the menu entry: «Home – Board-Gamers.com»
            description=_("Find a place to play board games near you: tables, events and festivals at "
                          "associations, game libraries and shops."),
        )
    }

    # Quick links for logged-in users, each with the user's role (the same list as the locations index)
    quick_locations = viewer.my_locations
    # «Aggiungi la tua associazione» on the home: for who has no location yet, neither run nor joined
    context['invites_to_add_location'] = viewer.has_no_location
    context['quick_locations'] = quick_locations
    if viewer.is_authenticated:
        context.update(_home_modules(viewer))
    return render(request, "staticpages/home.html", context)


def _home_modules(viewer):
    """The signed-in home's own modules, from the request's Viewer: what waits for a manager,
    the next activities, and the first steps of a new account."""
    # The first rows of My activities, from the same query
    activities, more_activities = next_activities(viewer.user, 3)

    profile = viewer.profile
    steps = [
        ('city', bool(profile.city or profile.address), reverse('user-profile-edit')),
        ('follow', bool(viewer.own_location_ids), reverse('locations-index')),
        ('join', viewer.has_activity, reverse('appointment-search')),
    ]
    # Who runs a location or a festival has their own work: no first steps for them
    show_steps = (not viewer.managed_location_ids and not viewer.manages_festivals
                  and not all(done for _key, done, _url in steps))
    return {
        'todo_items': manager_todo(viewer.managed_location_ids),
        'next_activities': activities,
        'more_activities': more_activities,
        'getting_started': steps if show_steps else None,
    }


def privacy(request, template_name="staticpages/privacy.html"):
    return render(request, template_name, {
        'meta': Meta(
            title=_("Privacy Policy"),
            description=_("Read our privacy policy: how we collect, use and protect your personal data."),
        )
    })


def terms(request, template_name="staticpages/terms.html"):
    return render(request, template_name, {
        'meta': Meta(
            title=_("Terms of Service"),
            description=_("Read our terms of service: rules, responsibilities and platform usage conditions."),
        )
    })


def contacts(request):
    # Pre-popola il form se l'utente è autenticato
    initial_data = {}
    if request.user.is_authenticated:
        initial_data = {
            'name': request.user.first_name or request.user.username,
            'email': request.user.email,
        }

    if request.method == 'POST':
        form = ContactForm(request.POST, initial=initial_data)
        if form.is_valid():
            emails.send_admin_contact_message(form.cleaned_data)
            messages.success(request, MSG_CONTACT_MESSAGE_SENT_SUCCESSFULLY)
            return redirect('contacts')
        else:
            messages.error(request, MSG_CONTACT_MESSAGE_ERROR, extra_tags='danger')
    else:
        # "?topic=result-mode&game=<slug>": report a wrong suggested leaderboard
        # mode for a game. The message is built here, never taken from the URL.
        if request.GET.get('topic') == 'result-mode':
            game = Game.objects.filter(slug=request.GET.get('game', '')).first()
            if game:
                initial_data['message'] = gettext(
                    'Hi! The suggested mode for the game "%(game)s" should be: '
                ) % {'game': game.name}
        form = ContactForm(initial=initial_data)

    return render(request, 'staticpages/contacts.html', {
        'form': form,
        'meta': Meta(
            title=_("Contacts"),
            description=_("Contact the boardgamers team: reports, suggestions or questions about the platform."),
        )
    })


def site_stats():
    """The figures of the About and the press pages. «Attività»: the public tables and the
    published events."""
    return {
        'locations': Location.objects.count(),
        'activities': Table.objects.public().count() + Event.objects.filter(status=Event.PUBLISHED).count(),
        'players': UserProfile.objects.count(),
    }


def about(request):
    faqs = FAQ.objects.filter(is_active=True).select_related('category').order_by('category__order', 'order')
    about_stats = site_stats()

    faq_jsonld = None
    if faqs:
        faq_jsonld = json.dumps({
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": faq.question,
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": nh3.clean(mistune.html(faq.answer), tags=set()),
                    }
                }
                for faq in faqs
            ]
        }, ensure_ascii=False)

    return render(request, 'staticpages/about.html', {
        'faqs': faqs,
        'faq_jsonld': faq_jsonld,
        'about_stats': about_stats,
        'meta': Meta(
            title=_("About – For Clubs & Associations"),
            description=_("Discover why board game clubs and associations choose Board-Gamers.com: free forever, open source, member management, tables, rankings and more."),
        )
    })


# Logo files offered for download on the press page, all in static/images/logo/.
PRESS_LOGOS = [
    {'title': _("Horizontal logo"), 'note': _("The main logo, for headers, articles and websites."),
     'preview': 'board-gamers-logo.svg', 'dark': False,
     'files': [('SVG', 'board-gamers-logo.svg')]},
    {'title': _("Horizontal logo, dark backgrounds"), 'note': _("Same size as the light version: the two are interchangeable."),
     'preview': 'board-gamers-logo-dark.svg', 'dark': True,
     'files': [('SVG', 'board-gamers-logo-dark.svg')]},
    {'title': _("Square logo"), 'note': _("For posters, flyers and partner pages."),
     'preview': 'board-gamers-logo-square.svg', 'dark': False,
     'files': [('SVG', 'board-gamers-logo-square.svg')]},
    {'title': _("Square logo, dark backgrounds"), 'note': _("Same size as the light version: the two are interchangeable."),
     'preview': 'board-gamers-logo-square-dark.svg', 'dark': True,
     'files': [('SVG', 'board-gamers-logo-square-dark.svg')]},
    {'title': _("Avatar"), 'note': _("For profile pictures: it stays whole when cropped to a circle."),
     'preview': 'board-gamers-avatar.svg', 'dark': False,
     'files': [('SVG', 'board-gamers-avatar.svg'), ('PNG', 'board-gamers-avatar-512.png')]},
    {'title': _("Avatar, dark background"), 'note': _("For profile pictures: it stays whole when cropped to a circle."),
     'preview': 'board-gamers-avatar-dark.svg', 'dark': True,
     'files': [('SVG', 'board-gamers-avatar-dark.svg'), ('PNG', 'board-gamers-avatar-dark-512.png')]},
    {'title': _("Symbol"), 'note': _("The die alone, for when the name is already next to it."),
     'preview': 'board-gamers-dice.svg', 'dark': False,
     'files': [('SVG', 'board-gamers-dice.svg')]},
    {'title': _("Symbol, small sizes"), 'note': _("Simplified die, for sizes under 40 pixels."),
     'preview': 'board-gamers-mark.svg', 'dark': False,
     'files': [('SVG', 'board-gamers-mark.svg')]},
]

PRESS_COLORS = [
    (_("Navy"), '#171F3A', _("Text and outline of the logo")),
    (_("Die"), '#E6EFEE', _("Faces of the die")),
    (_("Blue"), '#2563EB', _("Links and buttons on the website")),
    (_("Night"), '#0B1120', _("Background of the dark theme")),
]


def press(request):
    return render(request, 'staticpages/press.html', {
        'logos': PRESS_LOGOS,
        'colors': PRESS_COLORS,
        'stats': site_stats(),
        'meta': Meta(
            title=_("Press kit"),
            description=_("Logos, colors and information for writing about Board-Gamers.com."),
        ),
    })


# The «Organize events» page: what an evening at the location gets (icon, tone of its box, title, text),
# the first event's steps and what the same event can grow into.
ORGANIZE_EVENTS_FEATURES = [
    ('users', 'bg-primary/15 text-link', _("Who is coming"),
     _("Players attend with one tap: you see how many they are and who, day by day.")),
    ('share', 'bg-success-soft text-success', _("A page to share"),
     _("Every event has its own page, with date, place and description, ready for your group chat and social media.")),
    ('bell', 'bg-warning-soft text-warning', _("Your followers hear about it"),
     _("Once it is published, whoever follows your location gets a notification, and the event shows up on "
       "your page and in the search.")),
    ('building', 'bg-primary/15 text-link', _("Your tables and games are already there"),
     _("The event takes place at your location, with its tables and its game library: nothing else to set up.")),
    ('envelope', 'bg-success-soft text-success', _("Everyone stays informed"),
     _("If you cancel the event, the people attending are notified. You can restore it at any time.")),
    ('copy', 'bg-warning-soft text-warning', _("Recurring evenings"),
     _("Duplicate an event on new dates: every week or every month, without starting over.")),
]
ORGANIZE_EVENTS_STEPS = [
    (_("Create it"), _("From your location's page, Create here → Event: a name, the type and the day are enough. "
                       "It starts as a draft.")),
    (_("Publish it"), _("When it is ready, Publish event: it shows up on your page and your followers are notified.")),
    (_("Share it"), _("Send its link to your group and see who attends, in the event's management.")),
]
ORGANIZE_EVENTS_MORE = [
    _("More days, with their program"),
    _("Tables open to the public, by play area and station"),
    _("An event library, with only the games you bring"),
    _("Table staff: volunteers and demonstrators who open the tables"),
    _("Events proposed by your members, published by the managers"),
    _("Linking the event to a festival you take part in"),
]


def organize_events(request):
    """What a location gets from its events, for who runs one (the managers' banner leads here): the
    first evening at the location first, then what an event can grow into, and the guides."""
    return render(request, 'staticpages/organize_events.html', {
        'features': ORGANIZE_EVENTS_FEATURES,
        'steps': ORGANIZE_EVENTS_STEPS,
        'more': ORGANIZE_EVENTS_MORE,
        'guides': Guide.objects.filter(is_published=True),
        'meta': Meta(
            title=_("Organize events"),
            description=_("Game nights at your location with their participants, up to events over several "
                          "days: how events work on Board-Gamers.com."),
        ),
    })


def guide_index(request):
    return render(request, 'guides/guide_index.html', {
        'guides': Guide.objects.filter(is_published=True),
        'meta': Meta(title=_("Guides"), description=_("How to run your location on Board-Gamers.com, step by step.")),
    })


def guide_detail(request, slug):
    """A published guide; an admin also sees a draft, to read it before publishing it."""
    guides = Guide.objects.all() if request.user.is_superuser else Guide.objects.filter(is_published=True)
    guide = get_object_or_404(guides, slug=slug)
    return render(request, 'guides/guide_detail.html', {
        'guide': guide,
        'meta': Meta(title=guide.title, description=guide.summary),
    })


def select_language(request):
    next_param = request.GET.get("next")  # es. "/tables/..." oppure None

    select_language_path = reverse("select-language")

    # Fallback a home se next non c'è, non è un path interno sicuro, o punta a select-language stesso
    if not next_param or not url_has_allowed_host_and_scheme(
        next_param, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_path = reverse("home")
    elif next_param.startswith(("http://", "https://")):
        next_path = reverse("home")
    else:
        next_path = next_param

    # Evita loop: se next punta a select-language (con qualsiasi query string), usa home
    if next_path.rstrip("/").split("?")[0] == select_language_path.rstrip("/"):
        next_path = reverse("home")

    absolute_next = request.build_absolute_uri(next_path)

    languages = []
    for code, name in settings.LANGUAGES:
        info = get_language_info(code)  # per avere il nome locale, se vuoi
        languages.append({
            "code": code,
            "name": info.get("name_local") or name,   # es. “Italiano”, “English”
            "next": translate_url(absolute_next, code)
        })

    return render(request, "staticpages/select_language.html", {
        "languages": languages,
    })


# Who each demo user is, for the persona switcher
PERSONA_SUMMARIES = {
    'newcomer': 'Signed up, no ties: follows nothing, member of nothing.',
    'player': 'Follows the Negozio, plays two tables, attends an event and a festival day; membership pending at the Circolo.',
    'member': 'Member of Circolo and Associazione; created a members-only table, proposed a draft event.',
    'manager': 'Manages the Negozio, created Circolo and Associazione.',
    'organizer': 'Runs the Manifestazione Demo only.',
    'admin': 'Staff and superuser, with no ties: the Django admin, approves festivals, may manage any event or table.',
}


def home_options(request):
    """TEMP, DEBUG only: «Your next activities» as the home has it (compact appointment_row), next to
    three shapes with images (E, F, G), on the signed-in user's own next activities. Delete with
    dev/home_options.html once one is chosen."""
    from webapp.templatetags.custom_tags import QUIET_STATES, appointment_row

    if not settings.DEBUG:
        raise Http404
    if not request.user.is_authenticated:
        return redirect('dev-personas')
    activities, more = next_activities(request.user, 4)
    entries = []
    for kind, item in activities:
        s = appointment_row({'user': request.user}, kind, item, mine=True)['s']
        if kind == 'table':
            real = item.custom_cover or (item.game_id and item.game.image)
        elif kind == 'event':
            real = item.cover or (item.organizer_location_id and item.organizer_location.cover)
        else:
            real = item.cover
        quiet = s['status'] in QUIET_STATES
        entries.append({
            'kind': kind, 'item': item, 's': s, 'real_image': s['image_url'] if real else None,
            # G: the current row with the compact rows' rules: no «You're in», a state only when it says something
            'g': {**s, 'participation': None, 'status_label': None if quiet else s['status_label']},
        })
    return render(request, 'dev/home_options.html', {
        'entries': entries, 'more_activities': more, 'meta': Meta(title='Home: prossime attività'),
    })


DEMO_CALENDAR_LOCATIONS = [
    'Circolo Ludico Meeple', 'La Tana dei Goblin', 'Ludoteca Dadi & Dintorni', 'Associazione Tavolo Verde',
    'Il Drago Rosso', 'Negozio Carte in Tavola', 'Circolo Arci Pedina', 'Ludica Brianza', 'Gilda dei Giocatori',
]
DEMO_CALENDAR_NAMES = ['Serata giochi', 'Game night', 'Torneo di Carcassonne', 'Serata German', 'Gioco libero',
                       'Serata party game', 'Pomeriggio in ludoteca', 'Serata wargame', 'Prova novità']


def _demo_calendar_entries(start, end):
    """Made-up entries for /dev/calendar/?data=demo, to see a busy calendar: the same each time for
    the same day (a random generator seeded with it), nothing from the database."""
    import random

    entries = []
    for offset in range((end - start).days):
        day = start + timedelta(days=offset)
        rng = random.Random(day.toordinal())
        # Busier on Fridays and weekends, and now and then a crowded day
        count = rng.choice([0, 0, 1, 1, 2] if day.weekday() < 4 else [1, 2, 2, 3, 4])
        if rng.random() < .08:
            count += 3
        times = sorted(rng.sample(['10:00', '15:00', '16:00', '18:30', '20:30', '21:00', '21:30'], min(count, 7)))
        for time in times:
            tables = rng.choice([0, 1, 2, 3, 4, 6, 8, 12])
            entries.append({
                'title': rng.choice(DEMO_CALENDAR_NAMES), 'url': '#', 'start': f'{day}T{time}',
                'extendedProps': {
                    'location': rng.choice(DEMO_CALENDAR_LOCATIONS), 'place': '',
                    'tables': f"{tables} tavol{'o' if tables == 1 else 'i'}" if tables else '',
                },
            })
    return entries


def activity_calendar(request):
    """TEMP, DEBUG only: the events of the home's «Attività» (the viewer's locations, else the public
    ones) in a FullCalendar calendar, one entry per day with the number of its public tables that
    day. The page asks the `?start=&end=` of the range it shows and gets the entries as JSON."""
    from datetime import date as datetime_date
    from django.http import JsonResponse
    from webapp.models import EventDate
    from webapp.templatetags.custom_tags import appointment_summary

    if not settings.DEBUG:
        raise Http404
    if 'start' not in request.GET:
        return render(request, 'dev/calendar.html', {'meta': Meta(title='Calendario eventi')})
    try:
        start = datetime_date.fromisoformat(request.GET['start'][:10])
        end = datetime_date.fromisoformat(request.GET.get('end', '')[:10])
    except ValueError:
        return JsonResponse({'error': 'start and end must be ISO dates'}, status=400)
    if request.GET.get('data') == 'demo':
        return JsonResponse(_demo_calendar_entries(start, end), safe=False)

    today = timezone.localdate()
    my_location_ids = get_viewer(request).own_location_ids
    # As the home: the user's locations when they have upcoming events, else the public ones
    events = Event.objects.filter(status=Event.PUBLISHED)
    if my_location_ids and events.filter(pk__in=events_at(my_location_ids).values('pk'),
                                         dates__date__gte=today).exists():
        events = events.filter(pk__in=events_at(my_location_ids).values('pk'))
    days = list(EventDate.objects.filter(event__in=events, date__gte=start, date__lt=end)
                .select_related('event__organizer_location', 'event__venue_location', 'event__festival'))
    # The tables of each event day, only where they are public (the internal program is not)
    table_counts = {
        (row['event_id'], row['date']): row['n'] for row in
        Table.objects.filter(event__in={day.event_id for day in days}, event__table_booking_enabled=True,
                             date__gte=start, date__lt=end)
        .values('event_id', 'date').annotate(n=Count('id'))
    }

    entries = []
    for day in days:
        s = appointment_summary('event', day.event, day=day.date, time=day.opening_time)
        tables = table_counts.get((day.event_id, day.date), 0)
        entry = {
            'title': s['title'], 'url': s['url'],
            'extendedProps': {
                'place': s['place'],
                # Who runs it: the organizing location, else where it takes place
                'location': day.event.organizer_location.name if day.event.organizer_location_id else s['place'],
                'tables': f"{tables} tavol{'o' if tables == 1 else 'i'}" if tables else '',
            },
        }
        if day.opening_time:
            entry['start'] = f'{day.date}T{day.opening_time:%H:%M}'
            if day.closing_time and day.closing_time > day.opening_time:
                entry['end'] = f'{day.date}T{day.closing_time:%H:%M}'
        else:
            entry.update(start=str(day.date), allDay=True)
        entries.append(entry)
    return JsonResponse(entries, safe=False)


def telegram_app_mockup(request):
    """TEMP, DEBUG only: the Telegram Mini App on demo data, in a plain browser, to try layouts on.
    dev/telegram_app.html is a copy of telegram/miniapp.html whose requests are answered in the
    page from the data below, so it changes nothing of the real app. ?linked=0 shows a Telegram
    user who has not connected an account. Delete with the template once the layout is chosen."""
    from django.utils import formats

    from webapp.views.telegram_app_views import ui_strings

    if not settings.DEBUG:
        raise Http404
    today = timezone.localdate()
    game_cover = settings.STATIC_URL + settings.DEFAULT_GAME_COVER_URL
    me = 'Fede'
    my_guests = [{'id': 901, 'name': 'Chiara (ospite)'}, {'id': 902, 'name': 'Paolo (ospite)'}]

    def day(offset):
        date = today + timedelta(days=offset)
        return {'date': date.isoformat(), 'day_label': formats.date_format(date, 'l j E')}

    def table(slug, offset, start, end, game, players, max_players, title='', joined=False,
              unlimited=False, external=0, description='', links=(), event=''):
        names = ([me] if joined else []) + players
        return {
            'slug': slug, 'event': event, 'title': title or game, 'game': game, 'cover_url': game_cover,
            **day(offset),
            'time_label': start, 'end_time_label': end, 'max_players': max_players,
            'unlimited_seats': unlimited, 'external_players': external, 'is_joined': joined,
            'description_html': description,
            'players': [{'id': 100 + i, 'name': name, 'is_guest': False, 'can_remove': False}
                        for i, name in enumerate(names)],
            'links': [{'label': label, 'url': url} for label, url in links],
            'web_url': '#',
        }

    tables = [
        table('brass-birmingham', 2, '21:00', '00:30', 'Brass: Birmingham', ['Giulia', 'Marco', 'Ale'], 4,
              description='<p>Partita completa, regole già note. Si inizia puntuali!</p>'),
        table('serata-party-game', 2, '21:15', '23:30', 'Codenames', ['Sara', 'Luca', 'Bea', 'Tommy'], 8,
              title='Serata party game', joined=True,
              description='<p>Party game a rotazione: <strong>Codenames</strong>, Just One, Wavelength.</p>'),
        table('ark-nova', 5, '20:45', '00:15', 'Ark Nova', ['Nico', 'Elena', 'Gabriele', 'Marta'], 4),
        table('terraforming-mars-intro', 9, '21:00', '00:00', 'Terraforming Mars', ['Ste'], 5,
              title='Terraforming Mars — partita introduttiva', external=1,
              description='<p>Si spiega da zero, nessuna esperienza richiesta.</p><ul><li>Base + Prelude</li>'
                          '<li>Durata ~3 ore</li></ul>',
              links=[('Regolamento (PDF)', 'https://example.com/regole.pdf')]),
        table('pomeriggio-in-famiglia', 12, '15:30', '18:30', 'Carcassonne', ['Irene', 'Matteo'], 0,
              title='Pomeriggio in famiglia', unlimited=True,
              description='<p>Giochi per bambini dai 6 anni in su, con un animatore.</p>'),
        # The Game Night's tables: listed in its own page, not among the location's
        table('gn-wingspan', 7, '20:45', '22:30', 'Wingspan', ['Laura', 'Pietro'], 5, event='game-night-dicembre'),
        table('gn-cascadia', 7, '20:45', '22:00', 'Cascadia', ['Ale', 'Bea', 'Ste', 'Irene'], 4,
              event='game-night-dicembre'),
        table('gn-the-crew', 7, '21:00', '22:30', 'The Crew', ['Marco'], 5, joined=True, event='game-night-dicembre'),
        table('gn-blood-on-the-clocktower', 7, '22:30', '01:00', 'Blood on the Clocktower',
              ['Sara', 'Luca', 'Tommy', 'Giulia', 'Nico', 'Elena', 'Marta'], 15,
              title='Clocktower: partita a 15', event='game-night-dicembre',
              description='<p>Narratore: Luca. Va bene anche chi non ha mai giocato.</p>'),
    ]

    def event(slug, offset, start, end, name, organizer, participants, attending=False, participation=True,
              description='', tables_of='', variant='', compact=False):
        return {
            # Two versions of one event, to compare: the same tables (tables_of), a label for each
            'tables_of': tables_of or slug, 'variant': variant, 'compact': compact,
            'slug': slug, 'name': name, **day(offset), 'time_label': start, 'end_time_label': end,
            'organizer': organizer, 'participants_count': participants, 'is_attending': attending,
            'participation_enabled': participation, 'cover_url': game_cover,
            'description_html': description, 'web_url': '#',
        }

    events = [
        event('game-night-dicembre', 7, '20:30', '01:00', 'Game Night di dicembre', 'Circolo Ludico Demo', 23,
              variant='Versione A · i tavoli nella pagina dell’evento',
              description='<p>La serata mensile del circolo: tavoli aperti a tutti e giochi della ludoteca. '
                          'Iscriviti a un tavolo o vieni e trovi posto.</p>'),
        event('game-night-dicembre-b', 7, '20:30', '01:00', 'Game Night di dicembre', 'Circolo Ludico Demo', 23,
              tables_of='game-night-dicembre', compact=True,
              variant='Versione B · i primi tavoli nella card',
              description='<p>La serata mensile del circolo: tavoli aperti a tutti e giochi della ludoteca. '
                          'Iscriviti a un tavolo o vieni e trovi posto.</p>'),
        event('torneo-natale-ticket-to-ride', 16, '15:00', '20:00', 'Torneo di Natale — Ticket to Ride',
              'Circolo Ludico Demo', 13, attending=True,
              description='<p>Torneo a eliminazione, 16 posti. I tavoli li assegna l’organizzazione.</p>'),
        # Hosted here, run by another association, which gathers no participants
        event('presentazione-gilda', 10, '18:00', '20:00', 'Presentazione: giochi di ruolo per principianti',
              'Associazione La Gilda', 0, participation=False,
              description='<p>Due ore per provare il gioco di ruolo, con i festival della Gilda.</p>'),
    ]
    # The glossary's words where tables and events sit side by side: one signs up for a table and
    # attends an event (the real app still says «Partecipa» and «Ci sei» for a table)
    labels = {
        'join': 'Iscriviti', 'joined': 'Sei iscritto',
        'attend': 'Partecipa', 'attending': 'Stai partecipando', 'unattend': 'Annulla partecipazione',
        'event_type': 'Evento', 'tables_title': 'Tavoli', 'participants': '%(count)s partecipanti',
        'one_table': '1 tavolo', 'tables_count': '%(count)s tavoli', 'no_tables_event': 'Nessun tavolo prenotabile',
        'only_info': 'Solo informativo', 'see_all_tables': 'Vedi tutti i %(count)s tavoli',
    }
    demo = {
        'linked': request.GET.get('linked') != '0',
        'me': me,
        'my_guests': my_guests,
        'location': {
            'name': 'Circolo Ludico Demo', 'slug': 'circolo-ludico-demo', 'city': 'Bologna',
            'cover_url': settings.STATIC_URL + settings.DEFAULT_LOCATION_COVER_URL, 'web_url': '#',
        },
        'tables': tables,
        'events': events,
    }
    return render(request, 'dev/telegram_app.html', {
        'strings': {**ui_strings(), **labels},
        'demo': demo,
        # The routes the page's own stand-in for fetch() answers
        'bootstrap_url': 'bootstrap',
        'detail_url': 'detail/__slug__',
        'event_url': 'event/__slug__',
        'attend_url': 'attend/__slug__',
        'join_url': 'join/__slug__',
        'leave_url': 'leave/__slug__',
        'guest_add_url': 'guest-add/__slug__',
        'guest_remove_url': 'guest-remove/__slug__/__id__/',
        'slug_placeholder': '__slug__',
        'id_placeholder': '__id__',
        'connect_url': '#',
    })


# The status badges on the dark blue of a banner: the tones of components/badge.html, lightened
PROPOSAL_DARK_TONES = {
    'success': 'bg-emerald-400/15 text-emerald-300 ring-emerald-300/30',
    'info': 'bg-blue-400/15 text-blue-200 ring-blue-300/30',
    'warning': 'bg-amber-400/15 text-amber-300 ring-amber-300/30',
    'danger': 'bg-red-400/15 text-red-300 ring-red-300/30',
    'neutral': 'bg-white/10 text-slate-200 ring-white/15',
}


def _table_proposal_hero(table, game=None):
    """What the proposed banner of `table` shows; with `game`, that game's cover and name in place
    of the table's own, to try the banner on another cover."""
    own_game = game is None
    game = table.game if own_game else game
    if own_game and table.custom_cover:
        cover_url, real_cover = table.custom_cover.url, True
    elif game and game.image:
        cover_url, real_cover = game.image.url, True
    else:
        cover_url, real_cover = settings.STATIC_URL + settings.DEFAULT_GAME_COVER_URL, False
    if table.event_id:
        kicker = (table.event.name, table.event.get_absolute_url(), 'calendar')
    elif table.location_id:
        kicker = (table.location.name, reverse('location-detail', args=[table.location.slug]), 'map-pin')
    else:
        kicker = None
    current = Player.objects.filter(table=table).count() + table.external_players
    label, tone = STATUS_BADGES.get(table.status, (table.status, 'neutral'))
    place = [table.location.name if table.location_id else (table.event.venue_label if table.event_id else ''),
             table.play_area.name if table.play_area_id else '',
             table.physical_table.name if table.physical_table_id else '']
    return {
        'table': table, 'url': table.get_absolute_url(),
        'title': table.title or (str(game) if game else gettext('Game TBD')),
        'game': game, 'game_url': reverse('game-detail', args=[game.slug]) if game else '',
        'cover_url': cover_url, 'real_cover': real_cover,
        'kicker': kicker, 'status_label': label, 'status_tone': tone,
        'status_dark': PROPOSAL_DARK_TONES.get(tone, PROPOSAL_DARK_TONES['neutral']),
        'closed': table.status == Table.CLOSED,
        'category': table.category.name if table.category_id else '',
        'place': ' · '.join(part for part in place if part),
        'current': current, 'max': table.max_players, 'unlimited': table.unlimited_seats,
        'available': max(0, table.max_players - current),
        'percent': min(100, round(current / table.max_players * 100)) if table.max_players else 0,
    }


def table_proposal(request):
    """TEMP, DEBUG only: a table's page with a banner as the event's, on the demo tables. `?table=`
    picks the table, `?cover=` a game whose cover to try on it. Delete with dev/table_proposal.html
    and its two partials once decided."""
    if not settings.DEBUG:
        raise Http404
    tables = list(Table.objects.select_related('game', 'location', 'event', 'category', 'play_area',
                                               'physical_table').order_by('-date', 'time')[:24])
    if not tables:
        raise Http404
    table = next((t for t in tables if t.slug == request.GET.get('table')), None) or \
        next((t for t in tables if t.custom_cover or (t.game_id and t.game.image)), tables[0])
    covers = list(Game.objects.exclude(image='').exclude(image__isnull=True).order_by('name')[:12])
    cover_game = next((g for g in covers if g.slug == request.GET.get('cover')), None)
    return render(request, 'dev/table_proposal.html', {
        'tables': tables, 'covers': covers, 'cover_game': cover_game,
        'h': _table_proposal_hero(table, cover_game),
        'gallery': [_table_proposal_hero(table, game) for game in covers],
        'meta': Meta(title='Proposta: il banner del tavolo'),
    })


def ui_personas_view(request):
    """Sign in as a demo persona with one click, or sign out to look as a visitor. DEBUG only:
    it signs in without a password, and only the users of `seed_ui_personas`."""
    if not settings.DEBUG:
        raise Http404
    if request.method == 'POST':
        persona = request.POST.get('persona')
        if persona == 'visitor':
            auth_logout(request)
        elif persona in ui_personas.PERSONAS:
            user = User.objects.filter(username=ui_personas.email_for(persona)).first()
            if user is None:
                messages.error(request, 'The demo data is missing: run "python manage.py seed_ui_personas".')
                return redirect('dev-personas')
            auth_login(request, user, backend='django.contrib.auth.backends.ModelBackend')
        else:
            raise Http404
        return redirect('home')
    users = {user.username: user for user in User.objects.filter(
        username__in=[ui_personas.email_for(persona) for persona in ui_personas.PERSONAS]
    ).select_related('user_profile')}
    personas = [
        {'key': persona, 'email': ui_personas.email_for(persona), 'summary': PERSONA_SUMMARIES[persona],
         'user': users.get(ui_personas.email_for(persona))}
        for persona in ui_personas.PERSONAS
    ]
    return render(request, 'dev/ui_personas.html', {
        'personas': personas,
        'seeded': bool(users),
        'meta': Meta(title='Demo personas'),
    })


class _SwitchSample(forms.Form):
    light = forms.BooleanField(initial=True, label=_('Show participants'), help_text=_(
        'On: everyone sees how many people attend and, on the event page, who they are. '
        'Off: only the managers see them, in the management panel.'))
    dark = forms.BooleanField(initial=True, label=_('Show participants'), help_text=_(
        'On: everyone sees how many people attend and, on the event page, who they are. '
        'Off: only the managers see them, in the management panel.'))
    # The grouped rows of a list of settings, as the notification preferences: email and push
    light_email = forms.BooleanField(initial=True, label=_('New table'))
    light_push = forms.BooleanField(initial=False, label=_('New table'))
    dark_email = forms.BooleanField(initial=True, label=_('New table'))
    dark_push = forms.BooleanField(initial=False, label=_('New table'))
    light_digest = forms.BooleanField(initial=True, label=_('New comments'))
    dark_digest = forms.BooleanField(initial=True, label=_('New comments'))


def ui_gallery(request):
    """Every UI component, in the light and the dark theme side by side. DEBUG only."""
    if not settings.DEBUG:
        raise Http404
    sample_location = SimpleNamespace(slug='demo', enable_membership=True, name='Circolo Demo', city='Milano',
                                      cover_url=settings.STATIC_URL + settings.DEFAULT_LOCATION_COVER_URL)
    return render(request, 'dev/ui_gallery.html', {
        'sample_location': sample_location,
        'access_samples': [
            ('allowed', LocationAccess()),
            ('members only', LocationAccess(LocationAccess.MEMBERS_ONLY)),
            ('membership pending', LocationAccess(LocationAccess.MEMBERSHIP_PENDING, membership=Membership.PENDING)),
            ('managers only', LocationAccess(LocationAccess.MANAGERS_ONLY)),
        ],
        'statuses': list(STATUS_BADGES),
        # Rows and compact rows (appointment_row) and the cards (activity_card, festival_feature_card),
        # from what appointment_summary gives
        'row_samples': [
            {'kind': 'table', 'url': '#', 'title': 'Serata Terraforming', 'type_label': TYPE_BADGES['table'],
             'detail': 'Terraforming Mars · Serata Demo', 'caption': 'Terraforming Mars', 'card_detail': 'Serata Demo',
             'day': timezone.localdate(), 'time': datetime_time(21, 0),
             'place': 'Circolo Demo · Sala grande · Tavolo 3', 'venue': 'Circolo Demo', 'spot': 'Sala grande · Tavolo 3',
             'count': '4/4', 'count_label': _('players'), 'note_label': STATUS_BADGES['full'][0],
             'note_tone': STATUS_BADGES['full'][1], 'image_url': settings.STATIC_URL + settings.DEFAULT_GAME_COVER_URL},
            {'kind': 'festival', 'url': '#', 'title': 'Manifestazione Demo',
             'type_label': Festival.Type.FAIR.label, 'detail': 'Milano', 'range': '1 – 2 Jan 2027', 'event_count': 2,
             'day': timezone.localdate(), 'time': datetime_time(10, 0), 'place': 'Fiera Demo', 'count': None,
             'note_label': _('You organize'), 'note_tone': 'neutral',
             'image_url': settings.STATIC_URL + settings.DEFAULT_FESTIVAL_COVER_URL},
        ],
        # An event's card: its type and festival on the cover, no game, no play area or station
        'event_card_sample': {
            'kind': 'event', 'url': '#', 'title': 'Pomeriggio Demo', 'type_label': Event.Type.MEETUP.label,
            'detail': 'Manifestazione Demo', 'caption': 'Manifestazione Demo', 'card_detail': '', 'day': timezone.localdate(), 'time': datetime_time(15, 0),
            'place': 'Negozio Demo', 'venue': 'Negozio Demo', 'spot': '', 'count': 12,
            'count_label': ngettext('person expected', 'people expected', 12), 'note_label': _("You're attending"), 'note_tone': 'success',
            'image_url': settings.STATIC_URL + settings.DEFAULT_LOCATION_COVER_URL},
        'icon_names': ['chevron-right', 'chevron-down', 'plus', 'check', 'x-mark', 'bolt', 'clock', 'exclamation',
                       'map-pin', 'calendar', 'lock', 'user-plus', 'users', 'cog', 'building', 'envelope',
                       'puzzle', 'magnifying-glass', 'bars'],
        # A yes/no setting (components/switch_field.html), one per theme so their ids differ
        'switch_sample': _SwitchSample(),
        # A filter with more values (filter_menu_chip) and the games' tiles (components/game_card.html)
        'filter_options': [(1, 'Negozio Demo in fiera'), (2, 'Associazione Demo in fiera')],
        # More than FILTER_MENU_LOOKUP values: the menu looks them up
        'long_filter_options': list(enumerate(('7 Wonders', 'Agricola', 'Azul', 'Brass', 'Carcassonne', 'Catan',
                                               'Dixit', 'Puerto Rico', 'Splendor', 'Ticket to Ride'), 1)),
        'game_samples': [
            SimpleNamespace(slug='catan', name='Catan', cover_url=settings.STATIC_URL + settings.DEFAULT_GAME_COVER_URL,
                            min_players=3, max_players=4, min_playtime=60, max_playtime=90, is_expansion=False),
            SimpleNamespace(slug='catan-seafarers', name='Catan: Seafarers', is_expansion=True,
                            cover_url=settings.STATIC_URL + settings.DEFAULT_GAME_COVER_URL,
                            min_players=3, max_players=4, min_playtime=60, max_playtime=None)],
        # An event's or a festival's dates in its panel (components/dates_manager.html), with attend_days
        'date_sample': EventDateForm(),
        # The days to choose (components/attend_days_dialog.html)
        'attend_days': [
            SimpleNamespace(pk=n, date=timezone.localdate() + timedelta(days=n), selected=n == 1,
                            opening_time=datetime_time(10, 0), closing_time=datetime_time(19, 0), expected=n * 4,
                            update_url='#', remove_url='#')
            for n in (1, 2)],
        # A search picker as a filter chip (Search's venue filter), off; on, it reads the location
        'filter_chip': LocationPickerWidget(button_label=_('Find a venue'), value_key='slug', scope='venue',
                                            chip_label=_('Venue')).render('location', ''),
        'meta': Meta(title='UI components'),
    })


def debug(request, template_name="staticpages/debug.html"):
    env_list = environ.Env()
    DJANGO_SETTINGS_MODULE = env_list('DJANGO_SETTINGS_MODULE')

    g = GeoIP2()

    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        user_ip = x_forwarded_for.split(',')[0]
    else:
        user_ip = request.META.get('REMOTE_ADDR')

    if user_ip == '127.0.0.1':
        user_ip = '93.66.88.167'

    try:
        city = g.city(user_ip)
        user_point = g.geos(user_ip)
    except (AddressNotFoundError, GeoIP2Exception, ValueError):
        city = None
        user_point = Point(9.19, 45.46, srid=4326)

    pozzobonelli = Point(9.1948628, 45.5216581, srid=4326)
    cherso = Point(9.1979062, 45.5206266, srid=4326)

    print('--------- Pozzobonelli > Cherso -----------')
    print(pozzobonelli.distance(cherso)*111.139)

    tables = (Table.objects.filter(location__point__distance_lt=(user_point, Distance(m=55000)))
              .annotate(distance=DbDistance('location__point', user_point))
              .order_by('distance'))

    return render(request, template_name, {
        'DJANGO_SETTINGS_MODULE': DJANGO_SETTINGS_MODULE,
        'AWS_STORAGE_BUCKET_NAME': settings.AWS_STORAGE_BUCKET_NAME,
        'AWS_S3_CUSTOM_DOMAIN': settings.AWS_S3_CUSTOM_DOMAIN,
        'user_ip': user_ip,
        'city': city,
        'user_point': user_point,
        'tables': tables,
    })


def test_widget(request, template_name="staticpages/test_widget.html"):
    return render(request, template_name, {})


def test_telegram_login(request, template_name="staticpages/test_telegram_login.html"):
    return render(request, template_name, {})

