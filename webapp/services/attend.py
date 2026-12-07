"""«Partecipa» on an event's and a festival's page, one state for its banner, its side column and
its dialogs (partials/_attend_action.html, partials/_attend_side.html, partials/_attend_dialogs.html).

The states, in this order: nothing to do (None: a draft, no day left, or its «Participation» off),
'concluded', 'members' (members only and the viewer is not one), 'login', 'joined', 'join'.
"""
from dataclasses import dataclass, field
from urllib.parse import urlencode

from django.urls import reverse

from webapp.models import LocationAccess

DIALOG_ID = 'attend-days'
LEAVE_DIALOG_ID = 'attend-leave'


@dataclass
class Attend:
    kind: str  # 'event' or 'festival'
    state: str | None
    #: The days one may choose, each with `selected`; none for an event without an organizer
    days: list = field(default_factory=list)
    join_url: str = ''
    #: POST cancels the participation: an event's leave view, a festival's registration with no days
    leave_url: str = ''
    login_url: str = ''
    access: LocationAccess | None = None
    location: object = None  # who to become a member of, for 'members'
    #: In only through days a lower level holds (a table, an initiative): nothing to cancel here
    held_only: bool = False

    @property
    def choose(self):
        """More days: they are chosen in the panel, also to change them."""
        return len(self.days) > 1

    @property
    def free_days(self):
        """The days the user may still tick or untick: not held by a table or an initiative."""
        return [day for day in self.days if not getattr(day, 'locked_by', '')]

    @property
    def chosen_free(self):
        """The user chose at least one of the free days: there is something to cancel in the panel."""
        return any(getattr(day, 'selected', False) for day in self.free_days)

    @property
    def one_day(self):
        return self.days[0].pk if len(self.days) == 1 else None

    @property
    def dialog_id(self):
        return DIALOG_ID

    @property
    def leave_dialog_id(self):
        return LEAVE_DIALOG_ID


def with_gaps(days):
    """Sorted days, flagging the ones that don't follow the previous one (`after_gap`)."""
    days = sorted(days, key=lambda day: day.date)
    for previous, current in zip(days, days[1:]):
        current.after_gap = (current.date - previous.date).days > 1
    return days


def _login_url(page, choose):
    return f"{reverse('login')}?{urlencode({'next': page + ('#' + DIALOG_ID if choose else '')})}"


def event_attend(request, event, *, days, is_participant, is_concluded, access, held_only=False):
    """`days`: the dates one may still choose, with `selected`; `access`: event_join_access;
    `held_only`: the user is in only through their seats."""
    attend = Attend('event', None, days=days if event.organizer_location_id else [],
                    join_url=reverse('event-join', args=[event.slug]),
                    leave_url=reverse('event-leave', args=[event.slug]),
                    access=access, location=event.organizer_location, held_only=held_only)
    attend.login_url = _login_url(event.get_absolute_url(), attend.choose)
    if not event.is_published:
        return attend
    if is_concluded:
        attend.state = 'concluded'
    elif not event.participation_enabled or event.organizer_location_id and not days:
        pass
    elif access.needs_membership and not is_participant:
        attend.state = 'members'
    elif not request.user.is_authenticated:
        attend.state = 'login'
    elif is_participant:
        attend.state = 'joined'
    elif access.allowed:
        attend.state = 'join'
    return attend


def festival_attend(request, festival, *, days, has_registration, is_concluded, held_only=False):
    """`days`: the festival's days one may still choose, with `selected`; `held_only`: the user is
    in only through their initiatives."""
    url = reverse('festival-register', args=[festival.slug])
    attend = Attend('festival', None, days=days, join_url=url, leave_url=url, held_only=held_only)
    attend.login_url = _login_url(festival.get_absolute_url(), attend.choose)
    if not festival.is_published:
        return attend
    if is_concluded:
        attend.state = 'concluded'
    elif not festival.participation_enabled or not days:
        pass
    elif not request.user.is_authenticated:
        attend.state = 'login'
    elif has_registration:
        attend.state = 'joined'
    else:
        attend.state = 'join'
    return attend
