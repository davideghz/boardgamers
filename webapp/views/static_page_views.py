import json
from datetime import date, time
from types import SimpleNamespace

from django.contrib import messages
from django.contrib.gis.geoip2 import GeoIP2, GeoIP2Exception
from django.contrib.gis.geos import Point
from django.contrib.gis.db.models.functions import Distance as DbDistance
from django.contrib.gis.measure import Distance

from django.db.models import Count, Max, OuterRef, Prefetch, Q
from django.http import Http404
from django.shortcuts import render, redirect
from django.urls import reverse, translate_url
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import get_language_info, gettext, gettext_lazy as _

from geoip2.errors import AddressNotFoundError
from meta.views import Meta
import mistune
import nh3

from webapp import emails
from webapp.forms import CustomLoginForm, ContactForm, LocationPickerWidget
from webapp.messages import MSG_INSERT_ADDRESS_TO_FIND_NEAR_LOCATIONS, MSG_CONTACT_MESSAGE_SENT_SUCCESSFULLY, \
    MSG_CONTACT_MESSAGE_ERROR
from webapp.models import Comment, UserProfile, Game, Table, Location, FAQ, Player, Event, MasterEvent, MasterEventDate, \
    Membership, LocationAccess
from webapp.services.appointments import with_matching_day
from webapp.services.event_attendance import day_attendance
from webapp.services.manager_todo import manager_todo
from webapp.services.my_activities import next_activities
from webapp.services import ui_personas
from webapp.services.viewer import get_viewer
from webapp.templatetags.custom_tags import STATUS_BADGES
from webapp.views.event_views import upcoming_events_queryset

# for debug page
import environ
environ.Env.read_env()
from django.conf import settings
from django.contrib.auth import login as auth_login, logout as auth_logout
from django.contrib.auth.models import User


#: The home shows its tables and events together, in "Tables and events". The two separate
#: sections are still in the template (staticpages/home/_discover.html): True shows them again
#: instead of the joint one.
HOME_SPLIT_TABLES_AND_EVENTS = False


def _by_day(tables, events, today, *, past=False):
    """Tables and events in one list of (kind, item), by day and time: an upcoming event by its
    next day from today, a past one by its last day, with that day's opening time. Past ones come
    from the most recent."""
    def event_day(event):
        dates = event.sorted_dates
        day = dates[-1] if past and dates else next((d for d in dates if d.date >= today), None)
        return (day.date, day.opening_time or time.min) if day else (date.max, time.max)

    items = [((table.date, table.time or time.min), 'table', table) for table in tables]
    items += [(event_day(event), 'event', event) for event in events]
    items.sort(key=lambda item: item[0], reverse=past)
    return [(kind, item) for _key, kind, item in items]


def _past_events(location_ids=None, limit=6):
    """Published events whose days are all past, the most recent first; those of `location_ids`
    (organizing, hosting or sponsoring) when given."""
    events = Event.objects.filter(status=Event.PUBLISHED)
    if location_ids is not None:
        events = events.filter(pk__in=Event.objects.filter(
            Q(organizer_location__in=location_ids) | Q(venue_location__in=location_ids)
            | Q(sponsor_locations__in=location_ids)).values('pk'))
    return list(
        events.annotate(last_date=Max('dates__date'))
        .filter(last_date__lt=timezone.localdate())
        .select_related('organizer_location', 'venue_location')  # read by every event card
        .prefetch_related('dates')
        .order_by('-last_date', 'name')[:limit])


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
    ).filter(date__gte=today, location__show_tables_in_homepage=True, event__isnull=True).order_by('date')

    # Query per i tavoli passati
    past_tables = Table.objects.select_related('author', 'author__user', 'location', 'play_area', 'physical_table').prefetch_related(
        comments_prefetch, players_prefetch, games_prefetch
    ).filter(date__lt=today, location__show_tables_in_homepage=True, event__isnull=True).order_by('-date')[:12]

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
        at_my_locations = Event.objects.filter(
            Q(organizer_location__in=my_location_ids) | Q(venue_location__in=my_location_ids)
            | Q(sponsor_locations__in=my_location_ids))
        upcoming_events = list(upcoming_events_queryset().filter(pk__in=at_my_locations.values('pk'))[:6])
    shows_my_events = bool(upcoming_events)
    if not upcoming_events:
        upcoming_events = upcoming_events_queryset(limit=6)
    # The past ones follow the same rule
    past_events = _past_events(my_location_ids) if my_location_ids else []
    if not past_events:
        past_events = _past_events()

    upcoming_manifestations = list(with_matching_day(
        MasterEvent.objects.filter(status=Event.PUBLISHED).select_related('venue_location').prefetch_related('dates'),
        MasterEventDate.objects.filter(master_event_id=OuterRef('pk'), date__gte=today),
        newest_first=False,
    ).order_by('matching_date', 'name', 'pk')[:6])

    context = {
        'future_tables': future_tables,
        'past_tables': past_tables,
        'shows_my_tables': shows_my_tables,
        'has_my_locations': bool(my_location_ids),
        'upcoming_events': upcoming_events,
        'split_tables_and_events': HOME_SPLIT_TABLES_AND_EVENTS,
        'upcoming_appointments': _by_day(future_tables, upcoming_events, today),
        'past_appointments': _by_day(past_tables, past_events, today, past=True),
        'shows_my_appointments': shows_my_tables and shows_my_events,
        'upcoming_manifestations': upcoming_manifestations,
        # The people expected on the day each event card shows
        'day_attendance': day_attendance([*upcoming_events, *past_events]),
        'nearby_locations': nearby_locations,
        'location_message': location_message,
        'login_form': CustomLoginForm(),
        'user_created_locations': user_created_locations,
        'followed_location_ids': followed_location_ids,
        'today': today,
        'meta': Meta(
            title=_("Find Board Game Tables Near You"),
            description=_("Discover board game tables near you, create new games and meet other players."),
        )
    }

    # Quick links for logged-in users, each with the user's role (the same list as the locations index)
    quick_locations = viewer.my_locations
    context['manages_locations'] = bool(viewer.managed_location_ids)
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
        ('join', viewer.has_activity, reverse('appointment-search') + '?type=tables'),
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


def about(request):
    faqs = FAQ.objects.filter(is_active=True).select_related('category').order_by('category__order', 'order')
    about_stats = {
        'locations': Location.objects.count(),
        'tables': Table.objects.public().count(),
        'players': UserProfile.objects.count(),
    }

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
        'stats': {
            'locations': Location.objects.count(),
            'tables': Table.objects.public().count(),
            'players': UserProfile.objects.count(),
        },
        'meta': Meta(
            title=_("Press kit"),
            description=_("Logos, colors and information for writing about Board-Gamers.com."),
        ),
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


def ui_gallery(request):
    """Every UI component, in the light and the dark theme side by side. DEBUG only."""
    if not settings.DEBUG:
        raise Http404
    sample_location = SimpleNamespace(slug='demo', enable_membership=True)
    return render(request, 'dev/ui_gallery.html', {
        'sample_location': sample_location,
        'access_samples': [
            ('allowed', LocationAccess()),
            ('members only', LocationAccess(LocationAccess.MEMBERS_ONLY)),
            ('membership pending', LocationAccess(LocationAccess.MEMBERSHIP_PENDING, membership=Membership.PENDING)),
            ('managers only', LocationAccess(LocationAccess.MANAGERS_ONLY)),
        ],
        'statuses': list(STATUS_BADGES),
        'sample_table_meta': ['Circolo Demo', 'Organized by demo_socio'],
        'sample_event_meta': ['Fiera Demo'],
        'icon_names': ['chevron-right', 'chevron-down', 'plus', 'check', 'bolt', 'clock', 'exclamation', 'map-pin',
                       'calendar', 'lock', 'user-plus', 'users', 'cog'],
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

