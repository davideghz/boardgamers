"""Reads of a game library, an event's and a location's, shared by their pages and library pages.

The event page gets a lot of traffic: the featured games are capped, game
descriptions (long BGG texts) are never loaded, and everything per-game comes
from one query per relation, whatever the number of games.
"""

from dataclasses import dataclass, field
from datetime import date

from django.db.models import Count, Exists, Min, OuterRef, Prefetch, Q
from django.urls import reverse
from django.utils import timezone

from webapp.models import (
    Event, EventGame, Game, Location, LocationGame, LocationGameLoan, LocationGameTag, LocationPerm, Table,
)
from webapp.services.game_loans import (
    availability, can_view_game_library, is_active_member, open_loans_of, with_game_loan_status,
)

#: Games shown on the event page, the rest are one click away in the library.
FEATURED_GAMES_LIMIT = 12
#: The games of an event's own library on its page, the featured first: a strip on phones,
#: one or two rows from tablets; «Vedi tutti» has the rest.
EVENT_PAGE_GAMES = 6


def library_queryset(event):
    """The event's games, by name (pk as tie-breaker keeps pagination stable)."""
    return (
        EventGame.objects
        .filter(event=event)
        .select_related('game')
        .defer('game__description')
        .prefetch_related(
            'tags',
            Prefetch('sponsor_locations', queryset=Location.objects.only('id', 'name').order_by('name')),
        )
        .order_by('game__name', 'pk')
    )


def catalog_game_sources(events):
    """Select the inventory and event selections that make up these catalogs."""
    archived = LocationGame.objects.filter(
        location_id=OuterRef('event__organizer_location_id'), game_id=OuterRef('game_id'), is_archived=True,
    )
    scheduled = Table.objects.filter(event_id=OuterRef('event_id'), game_id=OuterRef('game_id'))
    # Library-mode events keep a withdrawn title only when one of their tables plays it.
    selections = EventGame.objects.filter(event__in=events).exclude(
        Event.location_catalog_condition('event__') & Q(Exists(archived)) & ~Q(Exists(scheduled)),
    )
    inventory = LocationGame.objects.filter(
        is_archived=False, location__organized_events__in=events.filter(Event.location_catalog_condition()),
    )
    return selections, inventory


def games_from_catalog_sources(selections, inventory):
    return Game.objects.filter(
        Exists(selections.filter(game_id=OuterRef('pk'))) | Exists(inventory.filter(game_id=OuterRef('pk'))),
    ).defer('description').order_by('name', 'pk')


def effective_catalog(event):
    """The games of the event's catalog, by name."""
    return games_from_catalog_sources(*catalog_game_sources(Event.objects.filter(pk=event.pk)))


@dataclass
class CatalogEntry:
    """A game as a library shows it: an event's, a festival's or a location's."""
    game: Game
    #: Its title in the location's library: the organizing location's, when the event uses it.
    location_game: LocationGame | None = None
    #: Where it is, in one word (game_loans.availability); None when on site.
    availability: str | None = None
    #: The page where an active member borrows it, when they may.
    borrow_url: str | None = None
    #: The viewer's own open loan of it (game_loans.open_loans_of).
    own_loan: LocationGameLoan | None = None
    tags: list = field(default_factory=list)
    sponsor_locations: list = field(default_factory=list)
    first_table_date: date | None = None
    #: Its tables still to be played (full ones included, closed or past ones not).
    table_count: int = 0

    @property
    def game_id(self):
        return self.game.pk


def catalog_entries(event, games):
    """The entries to show for `games`, a page of the event's catalog."""
    games = list(games)
    if not games:
        return []
    selections = {entry.game_id: entry for entry in library_queryset(event).filter(game__in=games)}
    titles = {}
    if event.uses_location_library:
        titles = {title.game_id: title for title in with_game_loan_status(LocationGame.objects.filter(
            location_id=event.organizer_location_id, is_archived=False, game__in=games))}
    entries = []
    elsewhere = not event.is_at_organizer_location
    for game in games:
        title = titles.get(game.pk)
        entry = CatalogEntry(game, title, availability(title, elsewhere=elsewhere) if title else None)
        if game.pk in selections:
            entry.tags = list(selections[game.pk].tags.all())
            entry.sponsor_locations = list(selections[game.pk].sponsor_locations.all())
        entries.append(entry)
    return attach_booking_dates(event, entries)


def attach_booking_dates(event, entries):
    """Set `first_table_date` on each entry: the first day the game has a table
    still to be played, or None. Full tables count, closed or past ones don't.
    Returns `entries` as a list."""
    entries = list(entries)
    if entries:
        tables = {
            game_id: (first_date, count) for game_id, first_date, count in
            Table.objects
            .filter(event=event, game_id__in=[entry.game_id for entry in entries],
                    date__gte=timezone.localdate())
            .exclude(status=Table.CLOSED)
            .order_by()
            .values_list('game_id')
            .annotate(first_date=Min('date'), count=Count('pk'))
        }
        for entry in entries:
            entry.first_table_date, entry.table_count = tables.get(entry.game_id, (None, 0))
    return entries


def featured_games(event):
    """The games to show on the event page: those with a tag flagged for it."""
    flagged = EventGame.objects.filter(
        event=event, game_id=OuterRef('pk'), tags__show_on_event_page=True)
    return catalog_entries(event, effective_catalog(event).filter(Exists(flagged))[:FEATURED_GAMES_LIMIT])


def library_preview(event, limit=EVENT_PAGE_GAMES):
    """The first games of an event's own library for its page, those featured first, then by
    name; and how many games the library has. Returns (entries, total)."""
    flagged = EventGame.objects.filter(event=event, game_id=OuterRef('pk'), tags__show_on_event_page=True)
    games = effective_catalog(event)
    preview = games.annotate(featured=Exists(flagged)).order_by('-featured', 'name', 'pk')[:limit]
    return catalog_entries(event, preview), games.count()


def location_library(location):
    """The games of a location's library, by name (pk as tie-breaker keeps pagination stable)."""
    return Game.objects.filter(
        location_games__location=location, location_games__is_archived=False,
    ).defer('description').order_by('name', 'pk')


def location_entries(location, games, *, include_dates=False, include_borrower=False, can_borrow=False,
                     profile=None):
    """The entries to show for `games`, a page of the location's library: where each is and, for
    its active members, the loan's dates (`include_dates`), who has it (`include_borrower`) and
    the way to borrow it (`can_borrow`); its public tags. The games `profile` has on loan say so,
    even once the membership expired."""
    games = list(games)
    titles = {title.game_id: title for title in with_game_loan_status(
        LocationGame.objects.filter(location=location, is_archived=False, game__in=games).prefetch_related(
            Prefetch('tags', queryset=LocationGameTag.objects.filter(is_public=True), to_attr='public_tags')),
        include_dates=include_dates, include_borrower=include_borrower,
    )}
    own_loans = {}
    if profile and any(title.is_on_loan for title in titles.values()):
        own_loans = {loan.location_game_id: loan for loan in open_loans_of(profile, location=location)}
    entries = []
    for game in games:
        title = titles[game.pk]
        borrow_url = None
        if can_borrow and title.is_lendable and not title.is_on_loan:
            borrow_url = reverse('location-game-loan-borrow', args=[location.slug, title.uuid])
        entries.append(CatalogEntry(game, title, availability(title), borrow_url, own_loans.get(title.pk),
                                    tags=title.public_tags))
    return entries


def location_library_preview(location, limit=EVENT_PAGE_GAMES):
    """The first games of a location's library for its page, by name, and how many it has:
    (entries, total). One query, and the count only when there are more than those shown."""
    titles = location.location_games.filter(is_archived=False)
    first = list(with_game_loan_status(
        titles.select_related('game').defer('game__description').order_by('game__name', 'pk')[:limit]))
    total = len(first) if len(first) < limit else titles.count()
    return [CatalogEntry(title.game, title, availability(title)) for title in first], total


def picker_game_payload(game):
    """Fields `_bgg_game_modal.html` passes back when a game is picked (players, playtime, cover)."""
    return {
        'id': game.id,
        'name': game.name,
        'year_published': game.year_published,
        'min_players': game.min_players,
        'max_players': game.max_players,
        'min_playtime': game.min_playtime,
        'max_playtime': game.max_playtime,
        'is_expansion': game.is_expansion,
        'cover_url': game.image.url if game.image and hasattr(game.image, 'url') else '',
    }


def location_picker_games(location, user):
    """A location's library for `_bgg_game_modal.html`, when the user may view it."""
    profile = user.user_profile if user and user.is_authenticated else None
    can_see = bool(
        (user and user.is_superuser)
        or (profile and (
            location.has_permission(profile, LocationPerm.LIBRARY)
            or location.has_permission(profile, LocationPerm.ACTIVITIES)
        ))
        or can_view_game_library(location, is_member=is_active_member(location, profile))
    )
    if not can_see:
        return []
    return [picker_game_payload(g) for g in location_library(location)]


def event_picker_games(event, user):
    """An event's catalog for `_bgg_game_modal.html`, when the user may view it."""
    profile = user.user_profile if user and user.is_authenticated else None
    can_see = bool(
        (user and user.is_superuser)
        or (profile and event.is_manager(profile))
        or event.catalog_is_public
    )
    if not can_see:
        return []
    return [picker_game_payload(g) for g in effective_catalog(event)]
