"""
6-digit email verification OTP codes (stored hashed in PostgreSQL),
resend cooldowns, and lightweight signup rate limiting.
"""
import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from webapp.models import EmailVerificationCode

OTP_TTL = timedelta(minutes=15)
RESEND_COOLDOWN = timedelta(seconds=60)
MAX_OTP_ATTEMPTS = 5

SIGNUP_RATE_LIMIT = 10
SIGNUP_RATE_WINDOW = 3600  # 1 hour

OTP_HMAC_SALT = 'webapp.email_verification.otp'


def _hash_code(user_profile_id, email, code):
    key = f"{OTP_HMAC_SALT}:{settings.SECRET_KEY}".encode('utf-8')
    msg = f"{user_profile_id}:{email.strip().lower()}:{code}".encode('utf-8')
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def cooldown_remaining(user_profile, *, now=None):
    """Seconds left before a new verification code can be sent, or 0."""
    now = now or timezone.now()
    existing = EmailVerificationCode.objects.filter(user_profile=user_profile).first()
    if existing is None:
        return 0
    elapsed = now - existing.sent_at
    if elapsed >= RESEND_COOLDOWN:
        return 0
    return max(1, int((RESEND_COOLDOWN - elapsed).total_seconds()))


@transaction.atomic
def issue_verification_code(user_profile, *, force=False, now=None):
    """
    Create or rotate the 6-digit verification code for `user_profile`.
    Returns `(code, 0)` on success, or `(None, remaining_seconds)` when blocked
    by the 60s resend cooldown (unless `force=True`).
    """
    now = now or timezone.now()
    email = (user_profile.user.email or '').strip()
    if not email:
        return None, 0

    existing = EmailVerificationCode.objects.select_for_update().filter(user_profile=user_profile).first()
    if existing is not None and not force:
        elapsed = now - existing.sent_at
        if elapsed < RESEND_COOLDOWN:
            remaining = max(1, int((RESEND_COOLDOWN - elapsed).total_seconds()))
            return None, remaining

    code = f'{secrets.randbelow(1_000_000):06d}'
    code_hash = _hash_code(user_profile.pk, email, code)
    EmailVerificationCode.objects.update_or_create(
        user_profile=user_profile,
        defaults={
            'email': email,
            'code_hash': code_hash,
            'expires_at': now + OTP_TTL,
            'sent_at': now,
            'attempts': 0,
        },
    )
    return code, 0


@transaction.atomic
def verify_code(user_profile, raw_code, *, now=None):
    """
    Verify a 6-digit OTP submitted by `user_profile`.
    Returns one of: 'ok', 'invalid', 'expired', 'too_many_attempts'.
    """
    now = now or timezone.now()
    cleaned = ''.join(ch for ch in (raw_code or '') if ch.isdigit())
    record = EmailVerificationCode.objects.select_for_update().filter(user_profile=user_profile).first()
    if record is None:
        return 'expired'

    current_email = (user_profile.user.email or '').strip().lower()
    if record.email.strip().lower() != current_email or now > record.expires_at:
        record.delete()
        return 'expired'

    if record.attempts >= MAX_OTP_ATTEMPTS:
        record.delete()
        return 'too_many_attempts'

    expected = _hash_code(user_profile.pk, current_email, cleaned)
    if len(cleaned) == 6 and hmac.compare_digest(record.code_hash, expected):
        user_profile.is_email_verified = True
        user_profile.save(update_fields=['is_email_verified'])
        record.delete()
        return 'ok'

    record.attempts += 1
    if record.attempts >= MAX_OTP_ATTEMPTS:
        record.delete()
        return 'too_many_attempts'
    record.save(update_fields=['attempts'])
    return 'invalid'


def clear_verification_code(user_profile):
    """Remove any pending OTP code (e.g. when verified via email link)."""
    EmailVerificationCode.objects.filter(user_profile=user_profile).delete()


def _client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '') or 'unknown'


def check_signup_rate_limit(request):
    """
    Lightweight per-IP signup throttle backed by Django's cache.
    Returns True if allowed, False if the IP exceeded SIGNUP_RATE_LIMIT attempts in the last hour.
    """
    key = f'bg:signup-rate:{_client_ip(request)}'
    try:
        count = cache.get(key, 0)
        if count >= SIGNUP_RATE_LIMIT:
            return False
        cache.set(key, count + 1, SIGNUP_RATE_WINDOW)
    except Exception:
        return True
    return True
