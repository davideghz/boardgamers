"""Rules for joining and leaving a table, and for bringing guests to it.

These live here rather than in the views because the same rules are enforced
from two entry points — the website and the Telegram Mini App API — and five
security checks silently drifting apart is exactly the failure mode to avoid.

Division of labour: the caller resolves objects (`get_object_or_404`) and
renders the outcome; this module owns the rules and the side effects (Player
rows and the system comments that feed the table timeline).
"""

import datetime
from collections import namedtuple

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from webapp.messages import MSG_VERIFY_EMAIL_BEFORE_PROCEEDING
from webapp.models import (
    Comment, CommentType, GameOutcome, Location, LocationPerm, Member, Membership, Notification, NotificationType,
    Player, ResultMode, Table, TableLink,
)
from webapp.services.duplication import inherited_image


class TableActionError(Exception):
    """A table action refused by the rules.

    `code` is for machine consumers (the JSON API), `message` for humans, and
    `level` maps to django.contrib.messages levels so the web views keep
    rendering warnings as warnings and errors as errors.
    """

    def __init__(self, code, message, level='error'):
        super().__init__(message)
        self.code = code
        self.message = message
        self.level = level


# Non-blocking notices produced by an action that still succeeded.
TableActionWarning = namedtuple('TableActionWarning', 'code message')

JoinResult = namedtuple('JoinResult', 'player warnings')


# ── Permissions ───────────────────────────────────────────────────────────────

def is_table_host(profile, table):
    """The activities managers/staff of the table's location, or of its event."""
    if profile is None:
        return False
    if table.location_id:
        return table.location.has_permission(profile, LocationPerm.ACTIVITIES)
    if table.event_id:
        return table.event.is_manager(profile)
    return False


def can_comment(profile, table, is_host=None):
    """Players, the table's author and the location or event managers may comment.

    `is_host` is an `is_table_host` result the caller already has, to skip its query.
    """
    if profile is None:
        return False
    if table.author_id == profile.id:
        return True
    if is_host is None:
        is_host = is_table_host(profile, table)
    return is_host or table.players.filter(pk=profile.pk).exists()


def can_comment_event(profile, event, is_manager=None):
    """An event's participants, its author and its managers may comment on its page, as a table's
    players do on the table's.

    `is_manager` is an `event.is_manager` result the caller already has, to skip its query.
    """
    if profile is None:
        return False
    if event.creator_id == profile.id:
        return True
    if is_manager is None:
        is_manager = event.is_manager(profile)
    return is_manager or event.participants.filter(user_profile=profile).exists()


def can_moderate_comments(profile, table=None, event=None, is_manager=None):
    """Who may delete anyone's comments on a table's page or an event's: superusers; on a table its
    author and the managers of its location or event; on an event its managers.

    `is_manager` is an `is_table_host` (table) or `event.is_manager` (event) result the caller
    already has, to skip its query.
    """
    if profile is None:
        return False
    if profile.user.is_superuser:
        return True
    if table is not None:
        if table.author_id == profile.id:
            return True
        return is_table_host(profile, table) if is_manager is None else is_manager
    return event.is_manager(profile) if is_manager is None else is_manager


def can_delete_comment(profile, comment, can_moderate=None):
    """A user comment may be deleted by its author and by who moderates the page it is on; the
    system ones (who joined or left a table) stay.

    `can_moderate` is a `can_moderate_comments` result the caller already has for the page.
    """
    if profile is None or comment.comment_type != CommentType.USER:
        return False
    if comment.author_id == profile.id:
        return True
    if can_moderate is None:
        can_moderate = can_moderate_comments(profile, table=comment.table, event=comment.event)
    return can_moderate


COMMENT_BADGE_ORGANIZER = 'organizer'
COMMENT_BADGE_MANAGER = 'manager'


def comment_badges(table, comments):
    """Badge of each comment author who organizes the table or manages its location or event.

    Returns {author id: badge}. One query at most, only when some author may be a manager.
    """
    host = table.location if table.location_id else table.event if table.event_id else None
    if table.event_id and table.event.organizer_location_id:
        host = table.event.organizer_location
    return _comment_badges(comments, table.author_id, host)


def event_comment_badges(event, comments):
    """`comment_badges` on an event's page: its author organizes it, its location's managers (or
    its own, without one) manage it."""
    return _comment_badges(comments, event.creator_id, event.organizer_location or event)


def _comment_badges(comments, organizer_id, host):
    author_ids = {c.author_id for c in comments if c.comment_type == CommentType.USER and c.author_id}
    host_ids = set()
    if host is not None:
        host_ids.add(host.creator_id)
        others = author_ids - {organizer_id, host.creator_id}
        if others:
            if isinstance(host, Location):
                host_ids.update(
                    host.manager_roles
                    .filter(Location._perm_q(LocationPerm.ACTIVITIES), user_profile_id__in=others)
                    .values_list('user_profile_id', flat=True)
                )
            else:
                host_ids.update(host.managers.filter(id__in=others).values_list('id', flat=True))
    badges = {}
    for author_id in author_ids:
        if author_id == organizer_id:
            badges[author_id] = COMMENT_BADGE_ORGANIZER
        elif author_id in host_ids:
            badges[author_id] = COMMENT_BADGE_MANAGER
    return badges


def table_location_id(table):
    """The location whose members a table's players may be: its own, or its event's organizer."""
    if table.location_id:
        return table.location_id
    return table.event.organizer_location_id if table.event_id else None


def viewer_member_location_ids(profile):
    """The locations where `profile` has a membership covering today (as `Viewer.member_location_ids`)."""
    if profile is None:
        return set()
    return set(Membership.active_for(profile).values_list('member__location_id', flat=True))


def set_member_names(tables_players, member_location_ids):
    """Sets on each player the name their fellow members see (`Player.member_name`), when the player
    is an active member of the table's location and so is the viewer, whose `member_location_ids`
    are given: the profile's first and last name, also when the user doesn't show them to everyone,
    else, for an account without both, the member registry's, which nobody else ever sees.

    `tables_players` are (table, players) pairs, the players as listed by the page; one query
    for all of them, none when the viewer is a member of none of their locations.
    """
    wanted = {}
    for table, players in tables_players:
        location_id = table_location_id(table)
        if location_id in member_location_ids:
            wanted.setdefault(location_id, []).extend(p for p in players if p.user_profile_id)
    if not wanted:
        return
    profile_ids = {p.user_profile_id for players in wanted.values() for p in players}
    today = timezone.localdate()
    active = Membership.objects.filter(
        Q(start_date__isnull=True) | Q(start_date__lte=today),
        Q(end_date__isnull=True) | Q(end_date__gte=today),
        member=OuterRef('pk'), status=Membership.ACTIVE,
    )
    names = {
        (location_id, profile_id): f'{first_name} {last_name}'.strip()
        for location_id, profile_id, first_name, last_name in Member.objects
        .filter(Exists(active), location_id__in=wanted, user_profile_id__in=profile_ids)
        .values_list('location_id', 'user_profile_id', 'first_name', 'last_name')
    }
    for location_id, players in wanted.items():
        for player in players:
            key = (location_id, player.user_profile_id)
            if key in names and player.user_profile.has_full_name:
                player.member_name = player.user_profile.user.get_full_name()
            else:
                player.member_name = names.get(key, '')


def can_manage_roster(profile, table):
    """Who may add or remove *other people* at a table.

    The table's author, superusers, and the staff of whatever hosts the table —
    the location, or the event when it belongs to one (a table has exactly one
    of the two, per the `table_location_xor_event` constraint).

    The author always, also once they may no longer create tables there: a permission that changes
    (an event follows its location's) never takes a table from who runs it.

    Distinct from joining or leaving, which is about one's own seat.
    """
    if profile is None:
        return False
    if table.author_id == profile.id or profile.user.is_superuser:
        return True
    if table.location_id:
        return table.location.has_permission(profile, LocationPerm.ACTIVITIES)
    if table.event_id:
        return table.event.is_manager(profile)
    return False


def leaderboard_turned_off(table):
    """An event table whose event has switched the leaderboard off: no section, no editing, no notifications."""
    return bool(table.event_id) and not table.event.leaderboard_enabled


def leaderboard_available(table):
    """Whether a table has a leaderboard to fill in: a game and an effective mode other than "none".

    Drives the leaderboard notifications. A "none" table still shows its section
    (with "enable the leaderboard" for whoever may change the mode), and tables
    that already have results always show them (see the table detail view).
    """
    return (bool(table.game_id) and table.effective_result_mode != ResultMode.NONE
            and not leaderboard_turned_off(table))


def reopen_location_leaderboards(location):
    """After a location lengthened its leaderboard window: reopen the tables back inside it.

    Queryset update, so no notifications fire. Shortening the window is left to
    the update_table_status cron, which locks the tables with the usual notice.
    """
    since = timezone.localdate() - datetime.timedelta(days=Location.LEADERBOARD_EDIT_DAYS_MAX + 1)
    tables = Table.objects.filter(
        location=location, status=Table.CLOSED,
        leaderboard_status=Table.LEADERBOARD_NOT_EDITABLE, date__gte=since,
    )
    reopen = []
    for table in tables:
        table.location = location
        if table.computed_leaderboard_status() == Table.LEADERBOARD_EDITABLE:
            reopen.append(table.pk)
    return Table.objects.filter(pk__in=reopen).update(leaderboard_status=Table.LEADERBOARD_EDITABLE)


def sync_legacy_result(table):
    """After positions are written by a legacy path (old endpoint, admin): keep the new fields in sync.

    Legacy paths only record free-for-all rankings, so a table without a mode that
    has positions becomes "ffa" (queryset update: no table signals). Then outcomes
    are recomputed. Positions and scores are never changed.
    """
    if table.result_mode is None and any(
        Table.is_position_set(p) for p in table.player_set.values_list('position', flat=True)
    ):
        Table.objects.filter(pk=table.pk).update(result_mode=ResultMode.FFA)
        table.result_mode = ResultMode.FFA
    table.recompute_outcomes()


def can_change_result_mode(profile, table):
    """Who may change how a table's result is recorded: author, location/event staff, superusers."""
    return can_manage_roster(profile, table)


def _is_competition_ranking(positions):
    """1, 1, 3, 4… : starts at 1, each value repeats the previous (tie) or equals its rank."""
    ordered = sorted(positions)
    return bool(ordered) and ordered[0] == 1 and all(
        p == ordered[i - 1] or p == i + 1 for i, p in enumerate(ordered) if i > 0
    )


def _int_or_none(value, field):
    if value in (None, ''):
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TableActionError('invalid_' + field, _('Invalid value.'))
    return value


def save_table_result(profile, table, data):
    """Validate and store a table result sent by the leaderboard editor.

    `data`: {result_mode, game_outcome, coop_score, players: [{id, team, position, score}]}.
    Every player of the table must be listed. Positions are recomputed server side
    for coop and "the game won"; outcomes always come from Table.recompute_outcomes().
    Notifies the other players once if anything changed. Returns the saved table.
    """
    if not can_edit_leaderboard(profile, table):
        raise TableActionError('forbidden', _('You cannot edit this leaderboard.'))

    mode = data.get('result_mode')
    if mode not in ResultMode.values:
        raise TableActionError('invalid_mode', _('Invalid result mode.'))
    if mode != table.effective_result_mode and not can_change_result_mode(profile, table):
        raise TableActionError('mode_forbidden', _('Only the table author and the managers can change the mode.'))

    game_outcome = data.get('game_outcome') or None
    if game_outcome is not None and game_outcome not in GameOutcome.values:
        raise TableActionError('invalid_outcome', _('Invalid outcome.'))
    coop_score = _int_or_none(data.get('coop_score'), 'coop_score')

    players = {p.pk: p for p in table.player_set.all()}
    rows = data.get('players') or []
    try:
        sent = {int(r['id']): r for r in rows}
    except (KeyError, TypeError, ValueError):
        raise TableActionError('invalid_players', _('Invalid players.'))
    if set(sent) != set(players):
        raise TableActionError('players_changed', _('The players of this table have changed: reload the page.'))

    team_of, position_of, score_of = {}, {}, {}
    for pid, row in sent.items():
        team_of[pid] = str(row.get('team') or '').strip()[:10]
        position_of[pid] = _int_or_none(row.get('position'), 'position')
        score = _int_or_none(row.get('score'), 'score')
        score_of[pid] = 0 if score is None else score  # Player.score is not nullable: 0 = not entered

    if mode == ResultMode.NONE:
        game_outcome, coop_score = None, None
        team_of = dict.fromkeys(players, '')
        position_of = dict.fromkeys(players)
    elif mode == ResultMode.COOP:
        if game_outcome is None:
            raise TableActionError('outcome_required', _('Tell us whether you won or lost.'))
        team_of = dict.fromkeys(players, '')
        # A coop win is a gold medal for everyone; a loss gives no position.
        position_of = dict.fromkeys(players, 1 if game_outcome == GameOutcome.WON else None)
    elif mode == ResultMode.FFA:
        coop_score = None
        team_of = dict.fromkeys(players, '')
        if game_outcome == GameOutcome.LOST:
            position_of = dict.fromkeys(players)
        else:
            game_outcome = None
            if None in position_of.values() or not _is_competition_ranking(position_of.values()):
                raise TableActionError('invalid_positions', _('Invalid positions.'))
    else:  # teams
        game_outcome, coop_score = None, None
        if '' in team_of.values():
            raise TableActionError('team_required', _('Assign a team to every player.'))
        team_position = {}
        for pid, team in team_of.items():
            pos = position_of[pid]
            if pos is None or team_position.setdefault(team, pos) != pos:
                raise TableActionError('invalid_positions', _('Invalid positions.'))
        if len(team_position) < 2:
            raise TableActionError('teams_required', _('At least 2 teams are needed.'))
        if not _is_competition_ranking(team_position.values()):
            raise TableActionError('invalid_positions', _('Invalid positions.'))

    def signature():
        return (table.result_mode, table.game_outcome, table.coop_score,
                sorted((p.pk, p.team, p.position, p.score) for p in players.values()))

    with transaction.atomic():
        before = signature()
        for pid, player in players.items():
            # Player.position is not nullable until the cleanup phase: "no position" is still 99.
            position = position_of[pid] if position_of[pid] is not None else Table.UNSET_POSITION
            player.team, player.position, player.score = team_of[pid], position, score_of[pid]
        Player.objects.bulk_update(list(players.values()), ['team', 'position', 'score'])
        table.result_mode, table.game_outcome, table.coop_score = mode, game_outcome, coop_score
        # queryset update: no table signals (status notifications) fire.
        Table.objects.filter(pk=table.pk).update(
            result_mode=mode, game_outcome=game_outcome, coop_score=coop_score)
        table.recompute_outcomes()
        changed = signature() != before

        if changed:
            recipients = table.players.exclude(id=profile.id)
            Notification.objects.bulk_create([
                Notification(recipient=recipient, notification_type=NotificationType.LEADERBOARD_UPDATED,
                             table=table, location=table.location)
                for recipient in recipients
            ])
    return table


def can_edit_leaderboard(profile, table):
    """Who may fill in a table's leaderboard.

    Nobody on an event table whose event turned the leaderboard off. Otherwise
    superusers always, and everyone else only for tables with a game, while the
    leaderboard is editable: the players at the table, plus whoever can manage
    its roster (author, location or event staff). On a "none" table only the
    latter can actually enable it: save_table_result() refuses mode changes
    from the others.
    """
    if profile is None or leaderboard_turned_off(table):
        return False
    if profile.user.is_superuser:
        return True
    if not table.game_id:
        return False
    if table.leaderboard_status != Table.LEADERBOARD_EDITABLE:
        return False
    return (table.player_set.filter(user_profile=profile).exists()
            or can_manage_roster(profile, table))


def _may_join_restricted_location(profile, table):
    if table.event_id and table.event.organizer_location_id:
        return table.event.table_join_access(profile).allowed
    return not table.location or table.location.table_join_access(profile).allowed


def _has_overlapping_table(profile, table):
    others = Table.objects.filter(
        event_id=table.event_id, date=table.date, players=profile,
    ).exclude(id=table.id)
    return any(table.overlaps_with(o) for o in others)


# ── Actions ───────────────────────────────────────────────────────────────────

def join_table(profile, table):
    """Add `profile` to `table`. Returns a JoinResult; raises TableActionError."""
    if not profile.is_email_verified:
        raise TableActionError('email_not_verified', MSG_VERIFY_EMAIL_BEFORE_PROCEEDING)

    if not table.is_session_active:
        raise TableActionError('table_closed', _('The table is closed. You cannot join.'))

    if not _may_join_restricted_location(profile, table):
        raise TableActionError('members_only', _('This table is reserved for members.'))

    # Already at the table? (avoids hitting the unique constraint with a 500)
    if Player.objects.filter(table=table, user_profile=profile).exists():
        raise TableActionError(
            'already_joined', _('You are already at this table.'), level='warning')

    # Capacity check — guards against direct POSTs bypassing the disabled button
    if not table.unlimited_seats and table.seats_available <= 0:
        raise TableActionError('table_full', _('The table is full.'))

    # The exists() check above is racy (double click, two tabs): let the unique
    # constraint decide and report the loser as "already joined" instead of a 500.
    try:
        with transaction.atomic():
            player = Player.objects.create(user_profile=profile, table=table)
    except IntegrityError:
        raise TableActionError(
            'already_joined', _('You are already at this table.'), level='warning')
    Comment.objects.create(
        table=table,
        content=f"PLAYER_IN:{profile.nickname}",
        comment_type=CommentType.SYSTEM,
    )

    warnings = []
    if table.event_id and _has_overlapping_table(profile, table):
        warnings.append(TableActionWarning('overlapping_table', _(
            "Heads up: you're also signed up for another table at an overlapping time.")))

    return JoinResult(player=player, warnings=warnings)


def leave_table(profile, table):
    """Remove `profile` from `table`, along with the guests they brought."""
    if not table.is_session_active:
        raise TableActionError('table_closed', _('The table is closed. You cannot leave.'))

    player = Player.objects.filter(user_profile=profile, table=table).first()
    if not player:
        raise TableActionError('not_at_table', _('You are not at this table.'))

    # Cascade-remove guests owned by this user at this table
    guest_players = Player.objects.filter(
        table=table, guest_profile__owner=profile
    ).select_related('guest_profile')
    for gp in guest_players:
        Comment.objects.create(
            table=table,
            content=f"GUEST_REMOVED:{gp.guest_profile.name}",
            comment_type=CommentType.SYSTEM,
        )
    guest_players.delete()

    # System comment before deleting the player, so the timeline keeps the name
    Comment.objects.create(
        table=table,
        content=f"PLAYER_OUT:{profile.nickname}",
        comment_type=CommentType.SYSTEM,
    )
    player.delete()


def add_guest(profile, table, guest):
    """Seat `guest` (owned by `profile`) at `table`. Returns the Player row."""
    if not table.is_session_active:
        raise TableActionError('table_closed', _("The table is closed."))

    if not (can_manage_roster(profile, table)
            or Player.objects.filter(table=table, user_profile=profile).exists()):
        raise TableActionError('not_at_table', _("Only table players and roster managers can add guests."))

    if Player.objects.filter(table=table, guest_profile=guest).exists():
        raise TableActionError(
            'guest_already_added', _("This guest is already at the table."), level='warning')

    # NB: unlike join_table this ignores `unlimited_seats`, so guests are refused
    # once an unlimited table passes max_players. Behaviour kept from the
    # original view — it looks like an oversight, but changing it is a decision.
    if table.seats_available <= 0:
        raise TableActionError('table_full', _("The table is full."))

    player = Player.objects.create(table=table, guest_profile=guest)
    Comment.objects.create(
        table=table,
        content=f"GUEST_ADDED:{guest.name}",
        comment_type=CommentType.SYSTEM,
    )
    return player


def remove_guest(profile, table, player):
    """Remove a guest Player row. Returns the guest's name."""
    if not (player.guest_profile.owner == profile
            or can_manage_roster(profile, table)):
        raise TableActionError(
            'forbidden', _("You don't have permission to remove this guest."))

    name = player.guest_profile.name
    player.delete()
    Comment.objects.create(
        table=table,
        content=f"GUEST_REMOVED:{name}",
        comment_type=CommentType.SYSTEM,
    )
    return name


# ── Duplication ───────────────────────────────────────────────────────────────

#: Fields a copy takes from its source; date, statuses, results and season
#: start fresh. custom_cover is handled apart (the copies share the S3 file).
DUPLICATED_FIELDS = (
    'title', 'description', 'location_id', 'game_id', 'min_players', 'max_players',
    'unlimited_seats', 'time', 'duration', 'play_area_id', 'physical_table_id',
)


def can_duplicate_table(profile, table):
    """Same people who manage the roster. Event tables are left out: their dates
    and stations belong to the event schedule."""
    return not table.event_id and can_manage_roster(profile, table)


def duplicate_draft(source):
    """An unsaved Table holding what a copy of `source` inherits, for the
    duplicate form to start from and edit."""
    draft = Table(**{field: getattr(source, field) for field in DUPLICATED_FIELDS})
    draft.custom_cover = source.custom_cover.name
    return draft


def duplicate_table(source, draft, dates, links, copy_players, by):
    """Create one copy of `draft` per date and return them, earliest first.

    `links` is a list of (label, url) pairs. With `copy_players` the copies get
    the source's players, guests and external players, and every registered
    player (except `by`) gets a single TABLES_ADDED notification for the whole
    series. Nothing else notifies: the copies skip the "new table" notification
    to the location followers, and Player rows are bulk-created so the per-join
    signals never fire.
    """
    values = {field: getattr(draft, field) for field in DUPLICATED_FIELDS}
    values['external_players'] = source.external_players if copy_players else 0
    players = list(source.player_set.values_list('user_profile_id', 'guest_profile_id')) if copy_players else []

    # Copies of a copy join the original series instead of starting a new one
    series_root_id = source.series_root_id or source.id
    copies = []
    with transaction.atomic():
        cover = inherited_image(source, draft, 'custom_cover')
        for date in sorted(dates):
            table = Table(
                **values, date=date, author=source.author or by, series_root_id=series_root_id,
                # A fresh upload is stored once, by the first copy; the others reuse its file.
                custom_cover=copies[0].custom_cover.name if copies else cover,
            )
            table._skip_follower_notification = True
            table.save()
            copies.append(table)

        TableLink.objects.bulk_create(
            TableLink(table=table, label=label, url=url) for table in copies for label, url in links)
        Player.objects.bulk_create(
            Player(table=table, user_profile_id=user_profile_id, guest_profile_id=guest_profile_id)
            for table in copies for user_profile_id, guest_profile_id in players)

        recipients = {user_profile_id for user_profile_id, _guest in players if user_profile_id} - {by.id}
        # The dates are the message: language-neutral, so the in-app list, the
        # push and the email can all show them as they are.
        message = ', '.join(table.date.strftime('%d/%m/%Y') for table in copies)
        Notification.objects.bulk_create(
            Notification(
                recipient_id=recipient_id, table=copies[0], location_id=values['location_id'],
                notification_type=NotificationType.TABLES_ADDED, message=message,
            )
            for recipient_id in recipients)
    return copies
