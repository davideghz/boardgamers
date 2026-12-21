"""
Member matching, account claiming (Phase 1 & 3b), signed email invitations (Phase 3c),
and membership lifecycle notifications (in-app, email, push).
"""
from datetime import timedelta
import hashlib
import hmac
import logging

from django.conf import settings
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.db import transaction
from django.db.models import Count, Exists, OuterRef
from django.urls import reverse
from django.utils import timezone

from webapp.models import (
    LocationFollower, Member, MemberClaimDismissal, Notification, NotificationType,
)

logger = logging.getLogger(__name__)

MEMBER_INVITE_SALT = 'member-invite'
MEMBER_INVITE_MAX_AGE = 30 * 24 * 3600  # 30 days
MEMBER_INVITE_COOLDOWN_DAYS = 7
MAX_INVITES_PER_LOCATION_PER_DAY = 50
MAX_INVITES_PER_BATCH = 25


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


# ── Phase 3c: Signed email invitations to unlinked members ───────────────────

def _invite_email_hash(email):
    normalized = (email or '').strip().lower()
    if not normalized:
        return ''
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:16]


def make_member_invite_token(member):
    """
    Create a signed token bound to both the member's UUID and a hash of their current email
    (so the email address itself never appears in the URL, logs, or canonical tags).
    If a manager later corrects the member's email, any previous link automatically stops working.
    """
    payload = f"{member.uuid}.{_invite_email_hash(member.email)}"
    return TimestampSigner(salt=MEMBER_INVITE_SALT).sign(payload)


def resolve_member_invite(location, token):
    """
    Validate a signed member invite token for `location`.
    Returns the matching Member (with `location` and `user_profile` loaded) or None.
    """
    if not token:
        return None
    try:
        raw = TimestampSigner(salt=MEMBER_INVITE_SALT).unsign(token, max_age=MEMBER_INVITE_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    if '.' not in raw:
        return None
    member_uuid, invited_email_hash = raw.split('.', 1)
    if not invited_email_hash:
        return None
    member = (
        Member.objects
        .select_related('location', 'user_profile')
        .filter(uuid=member_uuid, location=location)
        .first()
    )
    if member is None:
        return None
    current_hash = _invite_email_hash(member.email)
    if not current_hash or not hmac.compare_digest(current_hash, invited_email_hash):
        return None
    return member


def remaining_daily_invite_quota(location, *, now=None):
    """How many invite emails `location` can still send in the rolling 24-hour window."""
    now = now or timezone.now()
    since = now - timedelta(days=1)
    sent_recently = Member.objects.filter(location=location, invite_sent_at__gte=since).count()
    return max(0, MAX_INVITES_PER_LOCATION_PER_DAY - sent_recently)


def can_send_invite(member, *, now=None):
    """Return (allowed, reason) for sending an invitation email to `member`."""
    now = now or timezone.now()
    if member.user_profile_id is not None:
        return False, 'already_linked'
    if not (member.email or '').strip():
        return False, 'no_email'
    if member.invite_sent_at and (now - member.invite_sent_at) < timedelta(days=MEMBER_INVITE_COOLDOWN_DAYS):
        return False, 'cooldown'
    return True, ''


def unlinked_members_with_email(location):
    """Unlinked members of `location` who have an email address, oldest/never-invited first."""
    return (
        Member.objects
        .filter(location=location, user_profile__isnull=True)
        .exclude(email='')
        .order_by('invite_sent_at', 'last_name', 'first_name', 'pk')
    )


def send_member_invites(location, members, *, sender_language=None):
    """
    Send signed invite emails to the given `members` of `location`, enforcing:
    - unlinked + non-empty email + per-member cooldown (7 days)
    - per-location rolling 24h cap (`MAX_INVITES_PER_LOCATION_PER_DAY`)
    - per-request batch cap (`MAX_INVITES_PER_BATCH`) to stay well inside Heroku timeouts.
    """
    from webapp.emails import send_member_invite

    now = timezone.now()
    remaining_quota = remaining_daily_invite_quota(location, now=now)
    remaining_batch = MAX_INVITES_PER_BATCH
    summary = {
        'sent': 0,
        'skipped_linked': 0,
        'skipped_no_email': 0,
        'skipped_cooldown': 0,
        'skipped_quota': 0,
        'skipped_batch': 0,
        'failed': 0,
    }

    for member in members:
        if member.location_id != location.pk:
            continue
        allowed, reason = can_send_invite(member, now=now)
        if not allowed:
            if reason == 'already_linked':
                summary['skipped_linked'] += 1
            elif reason == 'no_email':
                summary['skipped_no_email'] += 1
            elif reason == 'cooldown':
                summary['skipped_cooldown'] += 1
            continue
        if remaining_quota <= 0:
            summary['skipped_quota'] += 1
            continue
        if remaining_batch <= 0:
            summary['skipped_batch'] += 1
            continue

        token = make_member_invite_token(member)
        invite_path = reverse('location-accept-member-invite', kwargs={'slug': location.slug, 'token': token})
        invite_url = settings.DOMAIN_URL + invite_path
        try:
            send_member_invite(member, invite_url, language=sender_language)
        except Exception:
            logger.exception('Could not send member invite to member %s', member.pk)
            summary['failed'] += 1
            continue

        member.invite_sent_at = timezone.now()
        member.save(update_fields=['invite_sent_at', 'updated_at'])
        remaining_quota -= 1
        remaining_batch -= 1
        summary['sent'] += 1

    return summary


@transaction.atomic
def accept_member_invite(user_profile, location, token):
    """
    Link `user_profile` to the Member referenced by `token` (even if `user_profile` uses
    a different email address) and auto-follow the location.
    Returns one of: 'linked', 'already_linked_to_me', 'already_linked_other',
    'user_already_member', 'invalid'.
    """
    member = resolve_member_invite(location, token)
    if member is None:
        return 'invalid', None

    locked = Member.objects.select_for_update().select_related('location').filter(pk=member.pk).first()
    if locked is None or (locked.email or '').strip().lower() != (member.email or '').strip().lower():
        return 'invalid', None
    if locked.user_profile_id == user_profile.pk:
        return 'already_linked_to_me', locked
    if locked.user_profile_id is not None:
        return 'already_linked_other', locked
    if Member.objects.filter(location_id=locked.location_id, user_profile=user_profile).exists():
        return 'user_already_member', locked

    locked.user_profile = user_profile
    locked.save(update_fields=['user_profile', 'updated_at'])
    MemberClaimDismissal.objects.filter(member=locked).delete()
    LocationFollower.objects.get_or_create(user_profile=user_profile, location=locked.location)
    return 'linked', locked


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
