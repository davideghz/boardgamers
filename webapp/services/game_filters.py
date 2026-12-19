"""A library's filters on the games' own data (from BoardGameGeek): how many play, how long it
takes, how one plays it and how complex it is. Shared by the library pages, an event's, a
festival's and a location's (views.event_views.library_context)."""

from typing import NamedTuple

from django.db.models import Count, Q, Value
from django.db.models.functions import Coalesce, NullIf
from django.utils.translation import gettext as _, ngettext, pgettext

from webapp.models import ResultMode

#: From 1 to this many players, the last one meaning "or more".
MAX_PLAYER_OPTION = 8
#: The weights where the complexity's levels start (complexity_level).
LIGHT_WEIGHT, HEAVY_WEIGHT = 2.5, 3.5
#: The filters' GET parameters, in the order of the chips.
FILTER_PARAMS = ('players', 'duration', 'mode', 'complexity')
#: The library's GET parameters a game's page keeps for the way back to the same list.
LIBRARY_QUERY_PARAMS = ('q', 'tag', *FILTER_PARAMS, 'page')


def _filter_specs():
    """Each filter: its GET parameter, the chip's label and icon, «all», and its values as
    (value, label, condition on the games annotated by `_annotated`), in the menu's order.
    Built for each request, in its language."""
    players = [(str(count), ngettext('%(count)s player', '%(count)s players', count) % {'count': count},
                Q(fewest_players__lte=count, most_players__gte=count))
               for count in range(1, MAX_PLAYER_OPTION)]
    players.append((f'{MAX_PLAYER_OPTION}+', _('%(count)s+ players') % {'count': MAX_PLAYER_OPTION},
                    Q(most_players__gte=MAX_PLAYER_OPTION)))
    return [
        {
            'param': 'players', 'label': _('Players'), 'icon': 'users', 'all_label': pgettext('library filter', 'All'),
            'options': players,
        },
        {
            'param': 'duration', 'label': _('Playtime'), 'icon': 'clock', 'all_label': _('All'),
            'options': [
                ('30', _('Up to 30 min'), Q(playtime__lte=30)),
                ('60', _('Up to 1 hour'), Q(playtime__lte=60)),
                ('120', _('Up to 2 hours'), Q(playtime__lte=120)),
                ('long', _('Over 2 hours'), Q(playtime__gt=120)),
            ],
        },
        {
            'param': 'mode', 'label': pgettext('game', 'Mode'), 'icon': 'puzzle', 'all_label': _('All'),
            'options': [
                (ResultMode.FFA.value, pgettext('game mode', 'Competitive'), Q(default_result_mode=ResultMode.FFA)),
                (ResultMode.COOP.value, pgettext('game mode', 'Cooperative'), Q(default_result_mode=ResultMode.COOP)),
                (ResultMode.TEAMS.value, pgettext('game mode', 'Team-based'), Q(default_result_mode=ResultMode.TEAMS)),
            ],
        },
        {
            'param': 'complexity', 'label': _('Complexity'), 'icon': 'scale', 'all_label': _('All'),
            'options': [(level.value, level.label, condition) for level, condition in _complexity_levels()],
        },
    ]


class ComplexityLevel(NamedTuple):
    """A level of the games' complexity: the filter's value, its label («Complessità media») and
    the word under a «Complessità» title («Media»). Rendered, its label."""
    value: str
    label: str
    short_label: str

    def __str__(self):
        return self.label


def _complexity_levels():
    """The complexity's levels from BoardGameGeek's weight (1 to 5), each with its games' condition."""
    return [
        (ComplexityLevel('light', _('Low complexity'), pgettext('complexity', 'Low')), Q(weight__lt=LIGHT_WEIGHT)),
        (ComplexityLevel('medium', _('Medium complexity'), pgettext('complexity', 'Medium')),
         Q(weight__gte=LIGHT_WEIGHT, weight__lt=HEAVY_WEIGHT)),
        (ComplexityLevel('heavy', _('High complexity'), pgettext('complexity', 'High')), Q(weight__gte=HEAVY_WEIGHT)),
    ]


def complexity_level(weight):
    """The level of a game's `weight`, as the library's filter has it."""
    index = 0 if weight < LIGHT_WEIGHT else 1 if weight < HEAVY_WEIGHT else 2
    return _complexity_levels()[index][0]


def _annotated(games):
    """A game without a maximum plays with its minimum, and the other way round. BoardGameGeek
    gives 0 for what it does not know (services.bgg keeps it): no value, as a missing one."""
    def known(field):
        return NullIf(field, Value(0))

    return games.alias(
        fewest_players=Coalesce(known('min_players'), known('max_players')),
        most_players=Coalesce(known('max_players'), known('min_players')),
        playtime=Coalesce(known('max_playtime'), known('min_playtime')),
    )


def game_filters(games, params):
    """The filters of a library of `games` and the games they leave, from the GET `params`.

    Returns (filters, games): each filter with the values some game of the library has, as
    filter_menu_chip takes them, and `selected`, the valid value chosen; a filter with fewer
    than two values is left out unless one is chosen. One query counts them all."""
    specs = _filter_specs()
    games = _annotated(games)
    conditions = [condition for spec in specs for _value, _label, condition in spec['options']]
    result = games.aggregate(**{
        f'option_{index}': Count('pk', filter=condition) for index, condition in enumerate(conditions)
    })
    counts = iter(result[f'option_{index}'] for index in range(len(conditions)))
    filters = []
    for spec in specs:
        chosen = params.get(spec['param'], '')
        selected = next(((value, condition) for value, _label, condition in spec['options'] if value == chosen), None)
        if selected:
            games = games.filter(selected[1])
        options = [(value, label) for (value, label, _condition), count in zip(spec['options'], counts)
                   if count or value == chosen]
        if len(options) > 1 or selected:
            filters.append({**{key: spec[key] for key in ('param', 'label', 'icon', 'all_label')},
                            'options': options, 'selected': selected and selected[0]})
    return filters, games
