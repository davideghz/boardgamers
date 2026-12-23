"""Demo data with one user for each audience of the UI.

Used by the ``seed_ui_personas`` command, to look at the pages as each audience, and by
``test_ui_smoke``, which renders the main pages for each of them.

Audiences: the anonymous visitor (no user), the newcomer with no ties, the active player
(tables, events and a festival day), the member of two associations, the manager of the
three locations, the organizer of a festival, who manages no location, and the site
administrator (staff and superuser, with no ties either).
"""
from dataclasses import dataclass
from datetime import time, timedelta
from io import BytesIO

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from webapp.models import (
    Event, EventDate, EventGame, EventGameTag, EventParticipant, EventTableCategory, Game, Location, LocationFollower,
    LocationGame, LocationGameLoan, LocationGameTag, LocationManager, LocationNetwork, Festival, FestivalDate,
    FestivalDateParticipant, FestivalLinkRequest, Member, Membership, MembershipDocument, Network, PhysicalTable,
    PlayArea, Player, Sponsor, Table, UserProfile,
)

# Shared by every demo user: the data only exists on DEBUG databases.
PASSWORD = 'boardgamers-demo'
EMAIL_DOMAIN = 'ui-demo.example.com'
PERSONAS = ('newcomer', 'player', 'member', 'staff', 'manager', 'organizer', 'admin')

LOCATION_NAMES = ('Negozio Demo', 'Circolo Demo', 'Associazione Demo')
FESTIVAL_NAME = 'Manifestazione Demo'
# National networks: the shop in one, the two associations in the other.
NETWORK_NAMES = ('Federazione Demo', 'Rete Ludica Demo')

MILAN = (45.4642, 9.19)
# The shop's game library, and the games an event picks for itself (a custom library)
SHOP_GAMES = ('Carcassonne', 'Azul', 'Ticket to Ride')
EVENT_GAMES = ('Catan', 'Dixit', '7 Wonders')
#: The Circolo's game library, more games than its page shows (EVENT_PAGE_GAMES): the first is at a
#: member's home, the second on loan to the member, the others on site and lendable.
CLUB_GAMES = ('Agricola', 'Brass', 'Codenames', 'Concordia', 'Splendor', 'Terraforming Mars', 'Wingspan')
#: What BoardGameGeek says of the demo's games, so the libraries have something to filter by:
#: (players, playtime in minutes, weight, mode); a game left out has none, as one added by hand.
GAME_DETAILS = {
    'Carcassonne': ((2, 5), (30, 45), '1.90', 'ffa'), 'Azul': ((2, 4), (30, 45), '1.76', 'ffa'),
    'Ticket to Ride': ((2, 5), (30, 60), '1.83', 'ffa'), 'Catan': ((3, 4), (60, 120), '2.29', 'ffa'),
    'Dixit': ((3, 6), (30, 30), '1.20', 'ffa'), '7 Wonders': ((2, 7), (30, 30), '2.32', 'ffa'),
    'Agricola': ((1, 5), (30, 150), '3.64', 'ffa'), 'Brass': ((2, 4), (60, 120), '3.87', 'ffa'),
    'Codenames': ((2, 8), (15, 15), '1.27', 'teams'), 'Concordia': ((2, 5), (100, 100), '2.98', 'ffa'),
    'Splendor': ((2, 4), (30, 30), '1.79', 'ffa'), 'Terraforming Mars': ((1, 5), (120, 120), '3.26', 'ffa'),
}
#: The Circolo's library tags: (name, shown on the public library, its games)
CLUB_TAGS = (('Per famiglie', True, ('Codenames', 'Splendor')), ('Strategici', True, ('Brass', 'Terraforming Mars')),
             ('Da controllare', False, ('Splendor',)))
#: The shop's rooms and their tables (stations), which its events use: (area, stations)
SHOP_LAYOUT = (('Sala grande', ('Tavolo 1', 'Tavolo 2')), ('Saletta', ('Tavolo 3',)))
#: Evento Demo's categories, and its tables besides «Tavolo dell'evento», so its program has areas
#: and categories to filter by and stations as the grid's columns: (title, time, station, category, game)
EVENT_CATEGORIES = ('Per iniziare', 'Torneo')
EVENT_TABLES = (('Primi passi con Azul', time(15, 0), 'Tavolo 2', 'Per iniziare', 'Azul'),
                ('Torneo di Carcassonne', time(17, 30), 'Tavolo 1', 'Torneo', 'Carcassonne'),
                ('Ticket to Ride in saletta', time(17, 30), 'Tavolo 3', None, 'Ticket to Ride'))

#: The images the seed draws (seed_ui_personas(images=True), the command does it): a logo for each
#: network and a cover for the shop and the Circolo. The Associazione keeps none, so its events show
#: the cards and the page of an event whose location has no image; the shop's, those with one. At the
#: fair the shop's initiative has a cover of its own, the Associazione's none: an initiative's page
#: with and without its image under the festival's band.
NETWORK_LOGO_COLORS = {'Federazione Demo': '#1f6f5c', 'Rete Ludica Demo': '#8a5cc2'}
LOCATION_COVER_COLORS = {'Negozio Demo': '#c2572f', 'Circolo Demo': '#3b6fb6'}
# The festival's sponsors, with the colour of their drawn logo
SPONSOR_LOGO_COLORS = {'Editore Demo': '#b3407a', 'Caffè Demo': '#8a6a0c'}
EVENT_COVER_COLORS = {'Negozio Demo in fiera': '#2f7d6d'}


@dataclass
class UiPersonas:
    newcomer: UserProfile
    player: UserProfile
    member: UserProfile
    # Active member and library staff at the Circolo; activities and info staff at the Negozio.
    staff: UserProfile
    manager: UserProfile
    # Manages the festival only: no location, membership or table.
    organizer: UserProfile
    # Staff and superuser: the Django admin, approves festivals, may manage any event or table.
    admin: UserProfile
    # Game shop open to everyone, managed through Location.managers.
    negozio: Location
    # Association that runs its nights with tables: only members create and join them.
    circolo: Location
    # Association that runs its nights as events, without opening tables: members
    # propose events and join them, only the manager opens tables.
    associazione: Location
    festival: Festival
    # The three usual events, all one day at the organizer's own place, with the defaults of a new
    # location's event (its play areas and stations): open_day without bookable tables, event with
    # them and the shop's game library, library_event with them and a library of its own.
    event: Event
    library_event: Event
    # Weekly association night, without tables.
    night: Event
    # The most common event: one afternoon at the shop, open to everyone, without bookable tables.
    open_day: Event
    # Proposed by the member, waiting for the manager.
    draft_event: Event
    tables: dict
    # Waiting for an answer about the festival, one each way: invited by the festival (the manager
    # answers for the Circolo) and asked by the Negozio for a draft of its own (the organizer answers).
    invited_event: Event = None
    proposed_event: Event = None

    def profile(self, persona):
        return getattr(self, persona)


def email_for(persona):
    return f'{persona}@{EMAIL_DOMAIN}'


def exists():
    return User.objects.filter(username__in=[email_for(p) for p in PERSONAS]).exists()


@transaction.atomic
def delete_ui_personas():
    """Delete the demo data, found through the demo users (slugs come from the names).

    Players go first, so deleting the tables notifies nobody.
    """
    profiles = UserProfile.objects.filter(user__username__in=[email_for(p) for p in PERSONAS])
    Player.objects.filter(table__author__in=profiles).delete()
    Table.objects.filter(author__in=profiles).delete()
    Event.objects.filter(creator__in=profiles).delete()
    Festival.objects.filter(managers__in=profiles, name=FESTIVAL_NAME).delete()
    Sponsor.objects.filter(name__in=SPONSOR_LOGO_COLORS, festivals__isnull=True).delete()
    Location.objects.filter(
        Q(creator__in=profiles) | Q(managers__in=profiles), name__in=LOCATION_NAMES).delete()
    Network.objects.filter(name__in=NETWORK_NAMES, affiliations__isnull=True).delete()
    User.objects.filter(pk__in=profiles.values('user_id')).delete()


def _profile(persona, nickname, *, admin=False, named=True):
    """`named` False: signed up by email, which asks for no first and last name."""
    user = User.objects.create_user(
        username=email_for(persona), email=email_for(persona), password=PASSWORD,
        first_name=nickname if named else '', last_name='Demo' if named else '', is_staff=admin, is_superuser=admin)
    lat, lng = MILAN
    # Verified and without mail notifications: the demo must not send emails.
    return UserProfile.objects.create(
        user=user, nickname=nickname, is_email_verified=True, address='Milano', city='Milano',
        latitude=str(lat), longitude=str(lng),
        notification_new_table=False, notification_new_player=False, notification_new_comments=False,
        notification_new_event=False, notification_festival_links=False,
    )


#: Filler for the demo descriptions: long enough for the pages to fold them («Read more»)
LOREM = (
    'Lorem ipsum dolor sit amet, consectetur adipiscing elit. Sed do eiusmod tempor incididunt ut labore '
    'et dolore magna aliqua. Ut enim ad minim veniam, quis nostrud exercitation ullamco laboris nisi ut '
    'aliquip ex ea commodo consequat.\n\n'
    'Duis aute irure dolor in reprehenderit in voluptate velit esse cillum dolore eu fugiat nulla pariatur. '
    'Excepteur sint occaecat cupidatat non proident, sunt in culpa qui officia deserunt mollit anim id est '
    'laborum.\n\n'
    '- Curabitur pretium tincidunt lacus.\n'
    '- Nulla gravida orci a odio.\n'
    '- Nullam varius, turpis et commodo pharetra.'
)


def demo_description(intro):
    """A demo description: one line saying what it is, then the filler."""
    return f'{intro}\n\n{LOREM}'


def _location(name, creator, **fields):
    lat, lng = MILAN
    return Location.objects.create(
        name=name, creator=creator, address='Via Demo 1', city='Milano',
        latitude=str(lat), longitude=str(lng), point=Point(lng, lat, srid=4326),
        description=demo_description(f'{name}: dati dimostrativi creati da seed_ui_personas.'), **fields)


def _member(location, profile, last_name, status, approved_by=None, today=None):
    member = Member.objects.create(
        location=location, user_profile=profile, first_name='Demo', last_name=last_name,
        email=profile.user.email)
    period = {}
    if status == Membership.ACTIVE:
        period = {'start_date': today - timedelta(days=60), 'end_date': today + timedelta(days=300)}
    return Membership.objects.create(member=member, status=status, approved_by=approved_by, **period)


#: Opening and closing time of each kind of demo day, as the cards and the programs show them
EVENING_HOURS = (time(21, 0), time(23, 30))
AFTERNOON_HOURS = (time(15, 0), time(23, 0))
FAIR_HOURS = (time(10, 0), time(19, 0))
OPEN_DAY_HOURS = (time(16, 0), time(19, 30))


def _event(name, organizer, creator, dates, status=Event.PUBLISHED, hours=EVENING_HOURS, **fields):
    event = Event.objects.create(
        name=name, status=status, creator=creator, organizer_location=organizer,
        description=demo_description(f'{name}: dati dimostrativi creati da seed_ui_personas.'), **fields)
    opening, closing = hours
    for day in dates:
        EventDate.objects.create(event=event, date=day, opening_time=opening, closing_time=closing)
    return event


def _games(names):
    """The demo's games, reused when a database already has them, with their GAME_DETAILS."""
    return [Game.objects.filter(name=name).order_by('pk').first() or Game.objects.create(
        name=name, description='', **_game_details(name)) for name in names]


def _game_details(name):
    if name not in GAME_DETAILS:
        return {}
    (min_players, max_players), (min_playtime, max_playtime), weight, mode = GAME_DETAILS[name]
    return {'min_players': min_players, 'max_players': max_players, 'min_playtime': min_playtime,
            'max_playtime': max_playtime, 'weight': weight, 'default_result_mode': mode}


def _game_libraries(shop, event):
    """The shop's game library (SHOP_GAMES), and the event's own selection (EVENT_GAMES), one of them
    featured on the event page."""
    for game in _games(SHOP_GAMES):
        LocationGame.objects.create(location=shop, game=game)
    featured = EventGameTag.objects.create(event=event, name='In evidenza', show_on_event_page=True)
    for n, game in enumerate(_games(EVENT_GAMES)):
        event_game = EventGame.objects.create(event=event, game=game)
        if n == 0:
            event_game.tags.add(featured)


def _club_library(circolo, member, manager, today):
    """The Circolo's library (CLUB_GAMES), with loans open to its members: one game at a member's
    home, one on loan to `member` (a Member), the others on site. Its tags (CLUB_TAGS): two shown on
    the public library, one the managers' only."""
    tags = {name: LocationGameTag.objects.create(location=circolo, name=name, is_public=is_public, order=n)
            for n, (name, is_public, _tagged) in enumerate(CLUB_TAGS)}
    for n, game in enumerate(_games(CLUB_GAMES)):
        title = LocationGame.objects.create(
            location=circolo, game=game,
            **({'ownership': LocationGame.OWNED_BY_MEMBER, 'owner_member': member,
                'physical_location': LocationGame.AT_HOME} if n == 0 else {}))
        title.tags.add(*(tags[name] for name, _public, tagged in CLUB_TAGS if game.name in tagged))
        if n == 1:
            LocationGameLoan.objects.create(
                location=circolo, location_game=title, member=member, loaned_by=manager,
                loaned_at=timezone.now() - timedelta(days=3), due_date=today + timedelta(days=11))


def _layout(layout, **owner):
    """Play areas and stations, `layout` ((area, stations)), of a location or an event (`owner`), by
    the station's name."""
    stations = {}
    for order, (area_name, names) in enumerate(layout):
        area = PlayArea.objects.create(name=area_name, order=order, **owner)
        for name in names:
            stations[name] = PhysicalTable.objects.create(play_area=area, name=name, order=len(stations), **owner)
    return stations


def _categories(event, names):
    return {name: EventTableCategory.objects.create(event=event, name=name, order=order)
            for order, name in enumerate(names)}


def _event_tables(event, author, stations):
    """Evento Demo's categories and its tables (EVENT_TABLES), each at one of the shop's stations."""
    categories = _categories(event, EVENT_CATEGORIES)
    games = {game.name: game for game in _games(SHOP_GAMES)}
    for title, at, station, category, game in EVENT_TABLES:
        table = Table.objects.create(title=title, author=author, event=event, game=games[game],
                                     date=event.dates.get().date, time=at, physical_table=stations[station],
                                     category=categories.get(category))
        Player.objects.create(table=table, user_profile=author)


#: The shop's stand at the festival, its own spaces at the fair: (area, stations)
FAIR_LAYOUT = (('Padiglione A', ('Stand A1', 'Stand A2')), ('Padiglione B', ('Stand B1',)))
FAIR_CATEGORIES = ('Per famiglie', 'Torneo', 'Dimostrazione')
#: Where «Tavolo in fiera» goes: (station, category)
FAIR_FIRST_TABLE = ('Stand A1', 'Per famiglie')
#: More tables of the shop at the festival, on both days, in both pavilions and each category, one
#: with neither station nor category («Nessuna postazione» in the grid):
#: (title, day index, time, game index, station, category)
FAIR_TABLES = (
    ('Catan per principianti', 0, time(11, 0), 0, 'Stand A2', 'Per famiglie'),
    ('Partita a Dixit', 0, time(15, 0), 1, 'Stand A2', 'Per famiglie'),
    ('Torneo di Dixit', 0, time(15, 0), 1, 'Stand B1', 'Torneo'),
    ('Torneo di Catan', 1, time(10, 30), 0, 'Stand B1', 'Torneo'),
    ('Catan a squadre', 1, time(10, 30), 0, 'Stand A1', None),
    ('Dixit in prova', 1, time(13, 0), 1, None, 'Dimostrazione'),
    ('Dixit del pomeriggio', 1, time(16, 0), 1, 'Stand A1', None),
)


def _fair_tables(event, author, days, first):
    """The shop's spaces and categories at the festival, with its tables besides `first`, «Tavolo in
    fiera», so its program, and the festival's, have more days, areas and categories."""
    stations = _layout(FAIR_LAYOUT, event=event)
    categories = _categories(event, FAIR_CATEGORIES)
    station, category = FAIR_FIRST_TABLE
    first.physical_table, first.category = stations[station], categories[category]
    first.save(update_fields=['physical_table', 'category'])
    games = [entry.game for entry in event.games.order_by('pk')]
    for title, day, at, game, station, category in FAIR_TABLES:
        table = Table.objects.create(title=title, author=author, event=event, game=games[game],
                                     date=days[day], time=at, physical_table=stations.get(station),
                                     category=categories.get(category))
        Player.objects.create(table=table, user_profile=author)


def _join_event(event, profile, dates):
    """`profile` chooses `dates` at `event` (a seat there may already hold one, services/presence.py)."""
    participant, _created = EventParticipant.objects.get_or_create(event=event, user_profile=profile)
    for event_date in event.dates.filter(date__in=dates):
        participant.selected_dates.update_or_create(event_date=event_date, defaults={'chosen': True})


def _initials(name):
    return ''.join(word[0] for word in name.split()[:2]).upper()


def _demo_png(name, color, size, *, logo=False):
    """A flat PNG in the site's style: the name's initials on a color (a logo: a badge and the name
    beside it, on a transparent background)."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = size
    image = Image.new('RGBA', size, (0, 0, 0, 0) if logo else color)
    draw = ImageDraw.Draw(image)
    if logo:
        badge = height
        draw.rounded_rectangle((0, 0, badge - 1, badge - 1), radius=badge // 5, fill=color)
        draw.text((badge / 2, badge / 2), _initials(name), fill='white', anchor='mm',
                  font=ImageFont.load_default(size=badge * 2 // 5))
        draw.text((badge + height // 6, height / 2), name, fill=color, anchor='lm',
                  font=ImageFont.load_default(size=height // 4))
    else:
        # A few big game pieces, then the initials
        for i, (x, y) in enumerate(((0.18, 0.22), (0.82, 0.3), (0.25, 0.8), (0.78, 0.78))):
            r = width * (0.09 + 0.03 * (i % 2))
            draw.ellipse((x * width - r, y * height - r, x * width + r, y * height + r), fill=(255, 255, 255, 40))
        draw.text((width / 2, height / 2), _initials(name), fill='white', anchor='mm',
                  font=ImageFont.load_default(size=height // 3))
        draw.text((width / 2, height * 0.72), name, fill=(255, 255, 255, 220), anchor='mm',
                  font=ImageFont.load_default(size=height // 14))
    output = BytesIO()
    image.save(output, format='PNG')
    return ContentFile(output.getvalue())


def add_demo_images(locations, networks, sponsors=(), events=()):
    """Draw the network and sponsor logos and the covers of LOCATION_COVER_COLORS and
    EVENT_COVER_COLORS, for the given objects."""
    for event in events:
        if event.name in EVENT_COVER_COLORS and not event.cover:
            event.cover.save(f'{event.slug}.png', _demo_png(event.name, EVENT_COVER_COLORS[event.name], (1280, 720)))
    for sponsor in sponsors:
        if sponsor.name in SPONSOR_LOGO_COLORS and not sponsor.logo:
            sponsor.logo.save(f'sponsor-{sponsor.pk}.png',
                              _demo_png(sponsor.name, SPONSOR_LOGO_COLORS[sponsor.name], (640, 160), logo=True))
    for network in networks:
        if network.name in NETWORK_LOGO_COLORS and not network.logo:
            network.logo.save(f'{network.slug or "network"}.png',
                              _demo_png(network.name, NETWORK_LOGO_COLORS[network.name], (640, 160), logo=True))
    for location in locations:
        if location.name in LOCATION_COVER_COLORS and not location.cover:
            location.cover.save(f'{location.slug}.png',
                                _demo_png(location.name, LOCATION_COVER_COLORS[location.name], (800, 800)))


@transaction.atomic
def seed_ui_personas(images=False):
    """The demo data; `images` also draws its logos and covers (the command; tests leave them out,
    or give them a temporary MEDIA_ROOT)."""
    today = timezone.localdate()
    newcomer = _profile('newcomer', 'demo_nuovo')
    player = _profile('player', 'demo_giocatore')
    member = _profile('member', 'demo_socio')
    staff = _profile('staff', 'demo_staff', named=False)
    manager = _profile('manager', 'demo_gestore')
    organizer = _profile('organizer', 'demo_organizzatore')
    admin = _profile('admin', 'demo_amministratore', admin=True)

    negozio_name, circolo_name, associazione_name = LOCATION_NAMES
    negozio = _location(negozio_name, creator=None)
    negozio.managers.add(manager)
    LocationManager.objects.create(
        location=negozio, user_profile=staff,
        is_full_manager=False, can_manage_activities=True, can_manage_info=True,
    )
    stations = _layout(SHOP_LAYOUT, location=negozio)
    circolo = _location(
        circolo_name, creator=manager, enable_membership=True, enable_game_loans=True, enable_member_game_loans=True,
        table_creation_permission=Location.PERM_MEMBERS_ONLY,
        table_join_permission=Location.PERM_MEMBERS_ONLY,
    )
    LocationManager.objects.create(
        location=circolo, user_profile=staff,
        is_full_manager=False, can_manage_library=True,
    )
    associazione = _location(
        associazione_name, creator=manager, enable_membership=True, enable_calendar=True,
        table_creation_permission=Location.PERM_MANAGERS_ONLY,
        event_creation_permission=Location.PERM_MEMBERS_ONLY,
        event_join_permission=Location.PERM_MEMBERS_ONLY,
    )

    # Asking to join the association leads to signing this online.
    MembershipDocument.objects.create(
        location=associazione, name='Modulo di adesione', kind=MembershipDocument.ONLINE,
        body='<h2>Domanda di adesione</h2><p>Io {{first_name}} {{last_name}}, codice fiscale {{fiscal_code}}, '
             'nato/a a {{birth_place}} il {{birth_date}}, residente in {{address}}, {{zip_code}} {{city}} '
             '({{province}}), {{minor}}, chiedo di aderire a {{location_name}}.</p>'
             '<p>Acconsento alla pubblicazione delle mie foto. {{yes_no}}</p><p>{{date}} {{signature}}</p>')

    standard = {'layout_mode': Event.LayoutMode.VENUE}  # the location's own play areas and stations
    # At the shop with bookable tables, and the shop's game library, public on the event page. Its
    # table staff (the member, as a volunteer) creates tables too, and runs their own. Its page has
    # comments, the other events don't (off by default)
    event = _event('Evento Demo', negozio, manager, [today + timedelta(days=14)], venue_location=negozio,
                   hours=AFTERNOON_HOURS, catalog_mode=Event.CATALOG_LOCATION, enable_public_games=True,
                   table_creation_permission=Location.PERM_MANAGERS_ONLY, comments_enabled=True, **standard)
    event.allowed_table_creators.add(member)
    # At the shop with bookable tables, and a library of its own: the games picked for the day
    library_event = _event('Giornata Demo con ludoteca', negozio, manager, [today + timedelta(days=20)],
                           venue_location=negozio, hours=AFTERNOON_HOURS, catalog_mode=Event.CATALOG_SELECTED,
                           enable_public_games=True, **standard)
    _game_libraries(negozio, library_event)
    nights = [today + timedelta(days=days) for days in (2, 9, 16)]
    # The association's weekly evenings run without tables: no table booking. Game nights, a type
    # whose word is feminine («Serata giochi · Passata»)
    night = _event('Serata Demo', associazione, manager, nights, venue_location=associazione,
                   table_booking_enabled=False, type=Event.Type.GAME_NIGHT)
    _event('Serata Demo passata', associazione, manager, [today - timedelta(days=12)],
           venue_location=associazione, table_booking_enabled=False, type=Event.Type.GAME_NIGHT)
    # One afternoon at the shop, open to everyone, where people just come and play: no bookable tables
    # With the defaults of a new location's event: the shop's tables and game library
    open_day = _event('Pomeriggio Demo', negozio, manager, [today + timedelta(days=6)], venue_location=negozio,
                      hours=OPEN_DAY_HOURS, table_booking_enabled=False, catalog_mode=Event.CATALOG_LOCATION,
                      type=Event.Type.MEETUP, **standard)
    draft_event = _event('Proposta del socio', associazione, member, [today + timedelta(days=23)],
                         status=Event.DRAFT, venue_location=associazione)

    # A two-day festival in a venue that is not a location, run by the organizer, with
    # an event of the shop and one of the association.
    festival_days = [today + timedelta(days=days) for days in (30, 31)]
    lat, lng = MILAN
    venue = {'venue_name': 'Fiera Demo', 'address': 'Viale Fiera 1', 'city': 'Milano'}
    festival = Festival.objects.create(
        name=FESTIVAL_NAME, status=Event.PUBLISHED, latitude=lat, longitude=lng, type=Festival.Type.FAIR,
        description=demo_description('Manifestazione dei dati dimostrativi.'),
        website='https://example.com/manifestazione-demo',
        facebook_url='https://www.facebook.com/manifestazionedemo',
        instagram_url='https://www.instagram.com/manifestazionedemo',
        phone='+390200000000', email='info@manifestazione-demo.example.com', creator=organizer, **venue)
    sponsors = [Sponsor.objects.create(name=name, website=f'https://example.com/{slug}')
                for name, slug in zip(SPONSOR_LOGO_COLORS, ('editore-demo', 'caffe-demo'))]
    festival.sponsors.add(*sponsors)
    festival.managers.add(organizer)
    for day in festival_days:
        FestivalDate.objects.create(festival=festival, date=day,
                                       opening_time=FAIR_HOURS[0], closing_time=FAIR_HOURS[1])
    FestivalDateParticipant.objects.create(
        festival_date=festival.dates.first(), user_profile=player)
    # The two kinds side by side: the shop with tables open to the public and the games it brings,
    # the association with neither (people just come and play)
    fair = {'festival': festival, 'hours': FAIR_HOURS, 'latitude': str(lat), 'longitude': str(lng), **venue}
    shop_at_fair = _event('Negozio Demo in fiera', negozio, manager, festival_days,
                          catalog_mode=Event.CATALOG_SELECTED, enable_public_games=True, **fair)
    for game in _games(EVENT_GAMES[:2]):
        EventGame.objects.create(event=shop_at_fair, game=game)
    _event('Associazione Demo in fiera', associazione, manager, festival_days, table_booking_enabled=False,
           **fair)
    at_fair = {key: value for key, value in fair.items() if key != 'festival'}
    # On the festival's second day: the home's six upcoming events stay the usual ones
    invited_event = _event('Circolo Demo in fiera', circolo, manager, festival_days[1:],
                           table_booking_enabled=False, **at_fair)
    FestivalLinkRequest.objects.create(festival=festival, event=invited_event,
                                          initiated_by=FestivalLinkRequest.FESTIVAL, created_by=organizer)
    proposed_event = _event('Laboratorio Demo in fiera', negozio, manager, festival_days[:1],
                            status=Event.DRAFT, table_booking_enabled=False, **at_fair)
    FestivalLinkRequest.objects.create(festival=festival, event=proposed_event,
                                          initiated_by=FestivalLinkRequest.EVENT, created_by=manager)

    # Tables first: following a location before would notify its new tables.
    tables = {
        'upcoming': Table.objects.create(
            title='Tavolo aperto', author=manager, location=negozio,
            date=today + timedelta(days=3), time=time(21, 0)),
        'past': Table.objects.create(
            title='Tavolo passato', author=manager, location=negozio,
            date=today - timedelta(days=7), time=time(21, 0)),
        'members': Table.objects.create(
            title='Tavolo per soci', author=member, location=circolo,
            date=today + timedelta(days=5), time=time(21, 0)),
        'event': Table.objects.create(
            title="Tavolo dell'evento", author=manager,
            event=event, date=event.dates.get().date, time=time(15, 0), physical_table=stations['Tavolo 1']),
        # At the festival, with one of the games the shop brings
        'fair': Table.objects.create(
            title='Tavolo in fiera', author=manager, event=shop_at_fair,
            game=shop_at_fair.games.order_by('pk').first().game,
            date=festival_days[0], time=time(11, 0)),
        # With one of the games the event picked for itself
        'library': Table.objects.create(
            title='Tavolo della ludoteca', author=manager, event=library_event,
            game=library_event.games.order_by('pk').first().game,
            date=library_event.dates.get().date, time=time(15, 30)),
    }
    for key in ('library', 'fair'):
        Player.objects.create(table=tables[key], user_profile=manager)
    _fair_tables(shop_at_fair, manager, festival_days, tables['fair'])
    _event_tables(event, manager, stations)
    for key, author in (('upcoming', manager), ('past', manager), ('members', member), ('event', manager)):
        Player.objects.create(table=tables[key], user_profile=author)
    for key in ('upcoming', 'past', 'event'):
        Player.objects.create(table=tables[key], user_profile=player)
    _join_event(event, player, [event.dates.get().date])
    _join_event(night, member, nights[:2])

    federazione, rete = (Network.objects.get_or_create(name=name)[0] for name in NETWORK_NAMES)
    if images:
        add_demo_images((negozio, circolo, associazione), (federazione, rete), sponsors, (shop_at_fair,))
    LocationNetwork.objects.create(location=negozio, network=federazione)
    for location in (circolo, associazione):
        LocationNetwork.objects.create(location=location, network=rete)

    LocationFollower.objects.create(user_profile=player, location=negozio)
    LocationFollower.objects.create(user_profile=member, location=circolo)
    LocationFollower.objects.create(user_profile=member, location=associazione)

    club_member = _member(circolo, member, 'Socio', Membership.ACTIVE, approved_by=manager, today=today).member
    _club_library(circolo, club_member, manager, today)
    _member(circolo, staff, 'Staff', Membership.ACTIVE, approved_by=manager, today=today)
    _member(associazione, member, 'Socio', Membership.ACTIVE, approved_by=manager, today=today)
    # Waiting for the manager: what an association's to-do list shows.
    _member(circolo, player, 'Giocatore', Membership.PENDING)

    return UiPersonas(
        newcomer=newcomer, player=player, member=member, staff=staff, manager=manager, organizer=organizer, admin=admin,
        negozio=negozio, circolo=circolo, associazione=associazione, festival=festival,
        event=event, library_event=library_event, night=night, open_day=open_day, draft_event=draft_event, tables=tables,
        invited_event=invited_event, proposed_event=proposed_event,
    )
