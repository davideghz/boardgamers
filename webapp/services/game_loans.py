from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Subquery
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from webapp.models import Location, LocationGame, LocationGameLoan, LocationPerm, Membership, UserProfile


class GameLoanError(Exception):
    pass


def active_members(location, on_date=None):
    on_date = on_date or timezone.localdate()
    memberships = Membership.objects.filter(
        member_id=OuterRef('pk'), status=Membership.ACTIVE,
        start_date__lte=on_date, end_date__gte=on_date,
    )
    return location.members.filter(Exists(memberships))


def member_profiles(location):
    """The accounts of the location's members in the registry, whatever their membership
    (active, pending, expired or none)."""
    return UserProfile.objects.filter(pk__in=location.members.filter(
        user_profile__isnull=False).values('user_profile'))


def is_active_member(location, profile):
    return bool(profile and active_members(location).filter(user_profile=profile).exists())


def open_game_loans(**filters):
    return LocationGameLoan.objects.filter(returned_at__isnull=True, **filters)


def allows_member_loans(location):
    """Whether the members record their own pickups and returns, a setting of the library: off,
    who manages it records them."""
    return location.enable_game_loans and location.enable_member_game_loans


def loans_of(profile):
    """The games this account borrowed as a member, from every location, whatever the membership is
    now: an expired one doesn't bring the game back."""
    return LocationGameLoan.objects.filter(member__user_profile=profile, member__location_id=F('location_id'))


def open_loans_of(profile, **filters):
    """Those still to be returned, the first due first, each saying whether the account may record
    its return (`can_return`)."""
    loans = list(loans_of(profile).filter(returned_at__isnull=True, **filters)
                 .select_related('location', 'location_game__game', 'member')
                 .defer('location_game__game__description').order_by('due_date', 'location_game__game__name', 'pk'))
    for loan in loans:
        loan.can_return = can_return_loan(loan, profile)
    return loans


def can_return_loan(loan, profile):
    """Who manages the library records any return; a member their own, where the members do it."""
    own = (loan.member is not None and loan.member.user_profile_id == profile.pk
           and loan.member.location_id == loan.location_id)
    return (own and allows_member_loans(loan.location)) or loan.location.has_permission(profile, LocationPerm.LIBRARY)


def can_view_game_library(location, *, is_member):
    return location.enable_public_games or (
        is_member and (location.enable_game_loans or open_game_loans(location=location).exists())
    )


def with_game_loan_status(games, *, include_dates=False, include_borrower=False):
    open_loan = open_game_loans(location_game_id=OuterRef('pk'), location_id=OuterRef('location_id')).order_by()
    games = games.annotate(is_on_loan=Exists(open_loan))
    if include_dates:
        games = games.annotate(
            loaned_at=Subquery(open_loan.values('loaned_at')[:1]),
            loan_due_date=Subquery(open_loan.values('due_date')[:1]),
        )
    if include_borrower:
        borrower = open_loan.filter(member__location_id=OuterRef('location_id'))
        games = games.annotate(
            borrower_nickname=Subquery(borrower.values('member__user_profile__nickname')[:1]),
            borrower_profile_id=Subquery(borrower.values('member__user_profile_id')[:1]),
        )
    return games


def availability(location_game, *, elsewhere=False):
    """Where a game of a location's library is, in one word: the same on the location's library
    and on its events' (`elsewhere` for an event held at another venue). None for the usual case,
    on site. `location_game` comes from with_game_loan_status."""
    if getattr(location_game, 'is_on_loan', False):
        return _('On loan')
    if elsewhere:
        return _('To be brought')
    if location_game.physical_location == LocationGame.AT_HOME:
        return _("At member's home")
    return None


def default_loan_due_date(location, on_date=None):
    return (on_date or timezone.localdate()) + timedelta(days=location.game_loan_days)


def get_borrowing_member(location, profile, on_date=None, *, lock=False):
    if not profile or not allows_member_loans(location):
        raise PermissionDenied
    members = active_members(location, on_date).filter(user_profile=profile)
    if lock:
        members = members.select_for_update()
    members = list(members.order_by('pk')[:2])
    if not members:
        raise PermissionDenied
    if len(members) > 1:
        raise GameLoanError(_('Ask a manager to record this loan. Your account is linked to more than one active member record.'))
    return members[0]


def check_game_loan_availability(location, location_game):
    if not location.enable_game_loans:
        raise GameLoanError(_('Game loans are disabled for this location.'))
    if location_game.is_archived:
        raise GameLoanError(_('This game has been withdrawn from the library.'))
    if not location_game.is_lendable:
        raise GameLoanError(_('Only games owned by the location and kept on site can be borrowed.'))
    if open_game_loans(location_game=location_game).exists():
        raise GameLoanError(_('This game is already on loan.'))


@transaction.atomic
def create_game_loan(location, location_game, actor, *, member=None, due_date=None):
    # Read the current settings and lock the library entry before checking availability.
    location = Location.objects.select_for_update().get(pk=location.pk)
    loaned_at = timezone.now()
    today = timezone.localdate(loaned_at)
    if member is None:
        member = get_borrowing_member(location, actor, today, lock=True)
        due_date = None
    elif not location.has_permission(actor, LocationPerm.LIBRARY):
        raise PermissionDenied
    elif not active_members(location, today).select_for_update().filter(pk=member.pk).exists():
        raise GameLoanError(_('Select a member with a valid membership for this location.'))

    try:
        location_game = LocationGame.objects.select_for_update().get(pk=location_game.pk, location=location)
    except LocationGame.DoesNotExist as exc:
        raise GameLoanError(_('This game is no longer in the library.')) from exc
    check_game_loan_availability(location, location_game)

    due_date = due_date or default_loan_due_date(location, today)
    if due_date < today:
        raise GameLoanError(_('The due date cannot be before the loan date.'))
    return LocationGameLoan.objects.create(
        location=location, location_game=location_game, member=member,
        loaned_at=loaned_at, due_date=due_date, loaned_by=actor,
    )


@transaction.atomic
def return_game_loan(location, loan, actor):
    loan = LocationGameLoan.objects.select_for_update(of=('self',)).select_related('location', 'member').get(
        pk=loan.pk, location=location)
    if not can_return_loan(loan, actor):
        raise PermissionDenied
    if loan.returned_at is not None:
        return False
    loan.returned_at = timezone.now()
    loan.returned_by = actor
    loan.save(update_fields=['returned_at', 'returned_by', 'updated_at'])
    return True


@transaction.atomic
def reopen_game_loan(location, loan, actor):
    """Undo a return recorded by mistake, or of a game that never came back: only the game's last
    loan, while nobody else has it."""
    if not location.has_permission(actor, LocationPerm.LIBRARY):
        raise PermissionDenied
    # As create_game_loan: the library entry is locked first, so that nobody borrows it meanwhile
    location_game = LocationGame.objects.select_for_update().get(pk=loan.location_game_id, location=location)
    loan = LocationGameLoan.objects.select_for_update().get(pk=loan.pk, location=location)
    if loan.returned_at is None:
        return False
    if loan.member_id is None:
        raise GameLoanError(_('This loan cannot be reopened: its member is no longer in the registry.'))
    if not location_game.is_lendable:
        raise GameLoanError(_('Only games owned by the location and kept on site can be borrowed.'))
    if location_game.loans.first() != loan:
        raise GameLoanError(_('This loan cannot be reopened: the game has been loaned again since.'))
    loan.returned_at = loan.returned_by = None
    loan.save(update_fields=['returned_at', 'returned_by', 'updated_at'])
    return True
