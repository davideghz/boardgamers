"""
Member matching, account claiming (Phase 1 & 3b of docs/members-import-plan.md),
and membership lifecycle notifications (in-app, email, push).
"""
import logging

from django.db import transaction
from django.db.models import Count, Exists, OuterRef

from webapp.models import (
    LocationFollower, Member, MemberClaimDismissal, Notification, NotificationType,
)

logger = logging.getLogger(__name__)


def _verified_email(user_profile):
    """Return the user's stripped email only when verified, else ''."""
    if not user_profile or not user_profile.is_email_verified:
        return ''
    return (user_profile.user.email or '').strip()


def find_unlinked_member_by_email(location, user_profile):
    """
    Find the single unlinked Member of `location` matching `user_profile`'s
    verified email (case-insensitive). Returns None when unverified, blank,
    ambiguous (2+ unlinked members share the same email, e.g. a family address),
    or when the user already said that member is not them.
    """
    email = _verified_email(user_profile)
    if not email:
        return None
    matches = list(
        Member.objects.filter(location=location, user_profile__isnull=True, email__iexact=email)[:2]
    )
    if len(matches) != 1 or MemberClaimDismissal.objects.filter(
            user_profile=user_profile, member=matches[0]).exists():
        return None
    return matches[0]


def claimable_members(user_profile, location=None):
    """
    Unlinked Member rows that `user_profile` can claim with one click:
    - the location has memberships turned on (`enable_membership`)
    - user_profile has a verified email
    - user_profile does not already have a Member at that location
    - the email matches exactly one unlinked Member at that location
    - the user has not dismissed the claim for that Member
    """
    email = _verified_email(user_profile)
    if not email:
        return []

    if location is not None:
        if not location.enable_membership:
            return []
        dismissed = Exists(MemberClaimDismissal.objects.filter(
            user_profile=user_profile, member_id=OuterRef('pk'),
        ))
        already_member = Exists(Member.objects.filter(
            location=location, user_profile=user_profile,
        ))
        matches = list(
            Member.objects.filter(location=location, user_profile__isnull=True, email__iexact=email)
            .select_related('location')
            .annotate(_dismissed=dismissed, _already_member=already_member)[:2]
        )
        if len(matches) == 1 and not matches[0]._dismissed and not matches[0]._already_member:
            return matches
        return []

    qs = Member.objects.filter(
        user_profile__isnull=True, email__iexact=email, location__enable_membership=True,
    ).select_related('location')

    # Exclude locations where the user already has a linked Member record
    already_member_locations = set(
        Member.objects.filter(user_profile=user_profile).values_list('location_id', flat=True)
    )
    # Exclude locations where 2+ unlinked members share the same email
    ambiguous_locations = set(
        qs.values('location_id').annotate(n=Count('pk')).filter(n__gt=1).values_list('location_id', flat=True)
    )
    dismissed_member_ids = set(
        MemberClaimDismissal.objects.filter(user_profile=user_profile).values_list('member_id', flat=True)
    )

    excluded_locations = already_member_locations | ambiguous_locations
    if excluded_locations:
        qs = qs.exclude(location_id__in=excluded_locations)
    if dismissed_member_ids:
        qs = qs.exclude(pk__in=dismissed_member_ids)
    return list(qs.order_by('location__name', 'pk'))


@transaction.atomic
def claim_member(user_profile, member):
    """
    Link an unlinked Member record to `user_profile` and follow the location.
    Returns True if linked, False if the claim is no longer valid.
    """
    email = _verified_email(user_profile)
    if not email:
        return False

    locked = Member.objects.select_for_update().select_related('location').filter(pk=member.pk).first()
    if locked is None or locked.user_profile_id is not None or not locked.location.enable_membership:
        return False
    if locked.email.strip().lower() != email.lower():
        return False
    if Member.objects.filter(location_id=locked.location_id, user_profile=user_profile).exists():
        return False
    # Guard against ambiguity at commit time
    if Member.objects.filter(
        location_id=locked.location_id, user_profile__isnull=True, email__iexact=email
    ).exclude(pk=locked.pk).exists():
        return False

    locked.user_profile = user_profile
    locked.save(update_fields=['user_profile'])
    MemberClaimDismissal.objects.filter(member=locked).delete()
    LocationFollower.objects.get_or_create(user_profile=user_profile, location=locked.location)
    return True


def dismiss_member_claim(user_profile, member):
    """Remember that `user_profile` declined claiming `member`."""
    MemberClaimDismissal.objects.get_or_create(user_profile=user_profile, member=member)


def _location_managers(location, *, exclude_id=None):
    """Creator and managers of `location` with their User loaded."""
    recipients = {profile.pk: profile for profile in location.managers.select_related('user')}
    if location.creator_id:
        # Ensure `user` is loaded on creator
        creator = location.creator
        if creator.pk not in recipients:
            recipients[creator.pk] = creator
    if exclude_id is not None:
        recipients.pop(exclude_id, None)
    return list(recipients.values())


def notify_membership_request(membership):
    """
    Notify the location's managers (in-app, email, push) that a user requested
    membership.
    """
    from webapp.emails import send_notification_membership_request

    member = membership.member
    location = member.location
    recipients = _location_managers(location, exclude_id=member.user_profile_id)
    if not recipients:
        return

    Notification.objects.bulk_create([
        Notification(
            recipient=profile,
            notification_type=NotificationType.MEMBERSHIP_REQUEST,
            location=location,
            member=member,
            message=member.full_name,
            sent=True,
        )
        for profile in recipients
    ])
    for profile in recipients:
        try:
            send_notification_membership_request(profile, membership)
        except Exception:
            logger.exception('Could not notify manager %s of membership request %s', profile.pk, membership.pk)


def notify_membership_decision(membership, *, approved):
    """
    Notify the member's linked account (in-app, email, push) when their pending
    membership request is approved or rejected.
    """
    from webapp.emails import send_notification_membership_decision

    member = membership.member
    user_profile = member.user_profile
    if user_profile is None:
        return

    location = member.location
    ntype = NotificationType.MEMBERSHIP_APPROVED if approved else NotificationType.MEMBERSHIP_REJECTED
    Notification.objects.create(
        recipient=user_profile,
        notification_type=ntype,
        location=location,
        member=member,
        sent=True,
    )
    try:
        send_notification_membership_decision(user_profile, membership, approved=approved)
    except Exception:
        logger.exception('Could not notify member %s of membership decision %s', user_profile.pk, membership.pk)
