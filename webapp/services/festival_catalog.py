from collections import defaultdict

from django.db.models import Q
from django.utils import timezone

from webapp.models import Event, Table
from webapp.services.event_games import CatalogEntry, catalog_game_sources, games_from_catalog_sources
from webapp.services.festivals import public_children, public_program


class FestivalCatalog:
    def __init__(self, festival):
        self.festival = festival
        self.events = public_children(festival).with_public_catalog()
        self.selections, self.inventory = catalog_game_sources(self.events)

    def games(self):
        return games_from_catalog_sources(self.selections, self.inventory)

    def games_per_event(self):
        """How many games each event with a public library brings: {event pk: count}, in two
        queries (the games it picked, the titles of its location's library)."""
        counts = defaultdict(set)
        for event_id, game_id in self.selections.values_list('event_id', 'game_id'):
            counts[event_id].add(game_id)
        # Only the events that use their location's library, not every event of those locations
        event_ids = set(self.events.filter(Event.location_catalog_condition()).values_list('pk', flat=True))
        for event_id, game_id in self.inventory.values_list('location__organized_events__pk', 'game_id'):
            if event_id in event_ids:
                counts[event_id].add(game_id)
        return {event_id: len(games) for event_id, games in counts.items()}

    def initiatives(self):
        """Its events with a public library: the library page's filter, as the program's."""
        return list(self.events.order_by('name', 'pk'))

    def games_of_initiative(self, games, event):
        """`games` brought by `event`: the ones it picked or, using its location's, that library's."""
        brought = Q(pk__in=self.selections.filter(event=event).values('game_id'))
        if self.events.filter(Event.location_catalog_condition(), pk=event.pk).exists():
            brought |= Q(pk__in=self.inventory.filter(location_id=event.organizer_location_id).values('game_id'))
        return games.filter(brought)

    def entries(self, games):
        """A page of games as an event's library shows them (CatalogEntry): who brings each one
        (`sponsor_locations`: the locations of its events) and their public tables still to come."""
        games = list(games)
        if not games:
            return []
        game_ids = [game.pk for game in games]
        pairs = set(self.selections.filter(game_id__in=game_ids).values_list('game_id', 'event_id'))
        pairs.update(self.inventory.filter(game_id__in=game_ids).values_list('game_id', 'location__organized_events__pk'))
        events = self.events.in_bulk({event_id for _, event_id in pairs})
        brought_by = defaultdict(set)
        for game_id, event_id in pairs:
            if event_id in events and events[event_id].organizer_location_id:
                brought_by[game_id].add(events[event_id].organizer_location)
        tables = defaultdict(list)
        for table in public_program(self.festival).filter(game_id__in=game_ids, event_id__in=events.keys(),
                                                        date__gte=timezone.localdate()).exclude(status=Table.CLOSED):
            tables[table.game_id].append(table.date)
        return [CatalogEntry(game, sponsor_locations=sorted(brought_by[game.pk], key=lambda location: location.name),
                             first_table_date=min(tables[game.pk], default=None), table_count=len(tables[game.pk]))
                for game in games if brought_by[game.pk]]


def festival_nav(festival):
    """What the festival's bar (festivals/_festival_nav.html) links to: how many initiatives (its
    public events), the program when some of them have tables open to the public, the library when some
    have a public one. A few queries per page."""
    return {
        'event_count': public_children(festival).count(),
        'has_program': public_program(festival).exists(),
        'has_library': FestivalCatalog(festival).games().exists(),
    }
