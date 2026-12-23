"""
Member matching, account claiming (Phase 1 & 3b), signed email invitations (Phase 3c),
and membership lifecycle notifications (in-app, email, push).
"""
from datetime import timedelta
import hashlib
import hmac
import logging
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.db import transaction
from django.db.models import Count, Exists, OuterRef
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from webapp.models import (
    LocationFollower, LocationGame, LocationGameLoan, LocationPerm, Member, MemberClaimDismissal,
    Membership, Notification, NotificationType, SignedMembershipDocument,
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


# ── The registry's name in the profile, only when its owner says so ──────────

def member_to_name_after(user_profile, location=None):
    """
    The linked Member whose name `user_profile` is asked to use in their profile too: an active
    member (at `location`, if given) with first and last name, for an account without both. None
    when there is nothing to ask, or the user already said no.
    """
    if user_profile is None or user_profile.member_name_declined or user_profile.has_full_name:
        return None
    members = (Member.objects.filter(pk__in=Membership.active_for(user_profile).values('member_id'))
               .exclude(first_name='').exclude(last_name='').select_related('location'))
    if location is not None:
        members = members.filter(location=location)
    return members.order_by('-updated_at').first()


def use_member_name(user_profile, member):
    """
    Copy the registry's first and last name into the account. Only on the user's own request: the
    registry's name belongs to the location, while the profile's is public by default.
    """
    user = user_profile.user
    user.first_name, user.last_name = member.first_name, member.last_name
    user.save(update_fields=['first_name', 'last_name'])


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
    """Creator, full managers and members-area staff of `location` with their User loaded."""
    return location.managers_with_permission(LocationPerm.MEMBERS, exclude_id=exclude_id)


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


# ── Member deletion, merge & registry duplicate detection ────────────────────

_DUP_WHITESPACE_RE = re.compile(r'\s+')


def _norm_member_text(value):
    return _DUP_WHITESPACE_RE.sub(' ', (value or '').strip()).casefold()


def member_deletion_summary(member):
    """Counts of records attached to `member` and whether it can be safely deleted."""
    open_loans = member.game_loans.filter(returned_at__isnull=True).count()
    return {
        'open_loans': open_loans,
        'can_delete': open_loans == 0,
        'memberships': member.memberships.count(),
        'signed_documents': member.signed_documents.count(),
        'owned_games': member.owned_games.count(),
        'linked_nickname': member.user_profile.nickname if member.user_profile_id else '',
    }


def member_merge_preview(keeper, duplicate):
    """
    Build field comparison and transfer counts for merging `duplicate` into `keeper`.
    Returns:
      - `account_conflict`: True when both members link to different accounts
      - `conflicts`: list of field dicts where both have distinct non-empty values
      - `auto_filled`: list of field dicts where `duplicate` fills an empty field on `keeper`
      - `transfers`: counts of related records moving from `duplicate` to `keeper`
      - `adopted_profile`: UserProfile transferred from `duplicate` when `keeper` is unlinked
    """
    account_conflict = bool(
        keeper.user_profile_id
        and duplicate.user_profile_id
        and keeper.user_profile_id != duplicate.user_profile_id
    )
    adopted_profile = duplicate.user_profile if (not keeper.user_profile_id and duplicate.user_profile_id) else None

    conflicts = []
    auto_filled = []
    for field_name in Member.PERSONAL_DATA_FIELDS:
        field_obj = Member._meta.get_field(field_name)
        k_val = getattr(keeper, field_name)
        d_val = getattr(duplicate, field_name)
        k_str = str(k_val or '').strip()
        d_str = str(d_val or '').strip()
        if k_str and d_str and k_str.casefold() != d_str.casefold():
            conflicts.append({
                'name': field_name,
                'label': field_obj.verbose_name,
                'keeper_value': k_val,
                'duplicate_value': d_val,
            })
        elif not k_str and d_str:
            auto_filled.append({
                'name': field_name,
                'label': field_obj.verbose_name,
                'value': d_val,
            })

    transfers = {
        'memberships': duplicate.memberships.count(),
        'signed_documents': duplicate.signed_documents.count(),
        'game_loans': duplicate.game_loans.count(),
        'owned_games': duplicate.owned_games.count(),
    }
    return {
        'account_conflict': account_conflict,
        'adopted_profile': adopted_profile,
        'conflicts': conflicts,
        'auto_filled': auto_filled,
        'transfers': transfers,
    }


@transaction.atomic
def merge_members(
    keeper_id,
    duplicate_id,
    *,
    location=None,
    field_sources=None,
    allow_distinct_profiles=False,
):
    """
    Atomically merge `duplicate_id` into `keeper_id` within the same location.
    - Preserves any single linked UserProfile (even if it lived on `duplicate`); refuses when
      both link to different accounts unless `allow_distinct_profiles=True` (used by profile_merge).
    - Reassigns memberships (deduplicating identical periods), signed documents, owned games,
      game loans, and notifications, then removes `duplicate` before saving adopted unique fields.
    """
    if keeper_id == duplicate_id:
        raise ValidationError(_("Select two different members to merge."))

    locked = {
        m.pk: m
        for m in Member.objects.select_for_update().filter(pk__in=(keeper_id, duplicate_id)).order_by('pk')
    }
    if len(locked) != 2:
        raise ValidationError(_("Select two different members that still exist."))
    keeper, duplicate = locked[keeper_id], locked[duplicate_id]

    if keeper.location_id != duplicate.location_id:
        raise ValidationError(_("Only members of the same location can be merged."))
    if location is not None and keeper.location_id != location.pk:
        raise ValidationError(_("Only members of this location can be merged."))

    if (
        not allow_distinct_profiles
        and keeper.user_profile_id
        and duplicate.user_profile_id
        and keeper.user_profile_id != duplicate.user_profile_id
    ):
        raise ValidationError(
            _("Both members are linked to different accounts. Unlink one of them before merging.")
        )

    sources = field_sources or {}
    updates = {}
    for field_name in Member.PERSONAL_DATA_FIELDS:
        k_val = getattr(keeper, field_name)
        d_val = getattr(duplicate, field_name)
        choice = sources.get(field_name)
        if choice == 'duplicate' and d_val:
            updates[field_name] = d_val
        elif not k_val and d_val:
            updates[field_name] = d_val

    adopted_profile_id = None
    if not keeper.user_profile_id and duplicate.user_profile_id:
        adopted_profile_id = duplicate.user_profile_id

    # `invite_sent_at` stays behind: the duplicate's invite link dies with it, so a new one can be sent.

    # Transfer memberships while deduplicating identical (status, start_date, end_date) periods.
    keeper_periods = {
        (ms.status, ms.start_date, ms.end_date): ms
        for ms in Membership.objects.select_for_update().filter(member=keeper)
    }
    for ms in Membership.objects.select_for_update().filter(member=duplicate).order_by('pk'):
        key = (ms.status, ms.start_date, ms.end_date)
        existing = keeper_periods.get(key)
        if existing is not None:
            ms_changed = []
            if ms.signed_document and not existing.signed_document:
                existing.signed_document = True
                ms_changed.append('signed_document')
            if ms.notes and not existing.notes:
                existing.notes = ms.notes
                ms_changed.append('notes')
            if ms_changed:
                existing.save(update_fields=[*ms_changed, 'updated_at'])
            # Or they would lose their membership, and be asked for again
            SignedMembershipDocument.objects.filter(membership=ms).update(membership=existing)
            ms.delete()
        else:
            ms.member = keeper
            ms.save(update_fields=['member', 'updated_at'])
            keeper_periods[key] = ms

    SignedMembershipDocument.objects.filter(member=duplicate).update(member=keeper)
    LocationGame.objects.filter(owner_member=duplicate).update(owner_member=keeper)
    LocationGameLoan.objects.filter(member=duplicate).update(member=keeper)
    Notification.objects.filter(member=duplicate).update(member=keeper)
    MemberClaimDismissal.objects.filter(member=duplicate).delete()

    # Delete duplicate first so unique constraints on (location, user_profile) and
    # (location, fiscal_code) are released before saving adopted values onto keeper.
    duplicate.delete()

    if adopted_profile_id is not None:
        keeper.user_profile_id = adopted_profile_id
        updates['user_profile'] = adopted_profile_id
    for field_name, val in updates.items():
        if field_name != 'user_profile':
            setattr(keeper, field_name, val)

    if updates:
        keeper.save()

    if keeper.user_profile_id:
        MemberClaimDismissal.objects.filter(member=keeper).delete()

    return keeper


def find_possible_duplicate_member_groups(location):
    """
    Detect clusters of existing members in `location` that may be duplicates:
    - same normalized (first_name, last_name) (or swapped), excluding conflicting CF or birth date
    - same non-empty email (Member.email or verified User.email), excluding conflicting CF
    Returns a list of dicts: {'members': [...], 'reasons': ['same_name', 'same_email']}.
    """
    members = list(
        location.members
        .select_related('user_profile__user')
        .prefetch_related('memberships')
        .order_by('last_name', 'first_name', 'pk')
    )
    if len(members) < 2:
        return []

    parent = {m.pk: m.pk for m in members}
    group_reasons = {}  # root_pk -> set of reason codes

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b, reason):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
            group_reasons[ra] = group_reasons.get(ra, set()) | group_reasons.get(rb, set()) | {reason}
            group_reasons.pop(rb, None)
        else:
            group_reasons.setdefault(ra, set()).add(reason)

    by_name = {}
    by_email = {}
    for m in members:
        first = _norm_member_text(m.first_name)
        last = _norm_member_text(m.last_name)
        if first and last:
            canonical = tuple(sorted((first, last)))
            by_name.setdefault(canonical, []).append(m)
        emails = set()
        if m.email:
            emails.add(m.email.strip().casefold())
        if m.user_profile_id and m.user_profile.is_email_verified and m.user_profile.user.email:
            emails.add(m.user_profile.user.email.strip().casefold())
        for em in emails:
            by_email.setdefault(em, []).append(m)

    for bucket in by_name.values():
        if len(bucket) < 2:
            continue
        for i in range(len(bucket)):
            for j in range(i + 1, len(bucket)):
                a, b = bucket[i], bucket[j]
                if a.fiscal_code and b.fiscal_code and a.fiscal_code.upper() != b.fiscal_code.upper():
                    continue
                if a.birth_date and b.birth_date and a.birth_date != b.birth_date:
                    continue
                union(a.pk, b.pk, 'same_name')

    for bucket in by_email.values():
        if len(bucket) < 2:
            continue
        for i in range(len(bucket)):
            for j in range(i + 1, len(bucket)):
                a, b = bucket[i], bucket[j]
                if a.fiscal_code and b.fiscal_code and a.fiscal_code.upper() != b.fiscal_code.upper():
                    continue
                union(a.pk, b.pk, 'same_email')

    clusters = {}
    for m in members:
        root = find(m.pk)
        clusters.setdefault(root, []).append(m)

    groups = []
    for root, cluster in clusters.items():
        if len(cluster) >= 2:
            reasons = sorted(group_reasons.get(root, set()))
            # Prefer a linked or active member first as the suggested primary card
            cluster.sort(key=lambda m: (0 if m.user_profile_id else 1, 0 if m.active_membership else 1, m.pk))
            groups.append({
                'members': cluster,
                'primary': cluster[0],
                'others': cluster[1:],
                'reasons': reasons,
            })
    return groups
