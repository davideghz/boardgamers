import csv
from datetime import date, datetime
import hashlib
from io import StringIO
import json
import re

from django.core import signing
from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator
from django.db import transaction
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_lazy
from phonenumber_field.phonenumber import to_python as parse_phone_number

from webapp.models import Location, Member, Membership, UserProfile, validate_fiscal_code

MAX_CSV_RECORDS = 1000  # keeps preview and atomic save well within the Heroku timeout
# Small enough that the signed, compressed CSV fits in the confirm form (DATA_UPLOAD_MAX_MEMORY_SIZE)
MAX_CSV_SIZE_BYTES = 1024 * 1024
# The CSV goes back to the confirm step signed in the form, never stored on our side: an
# abandoned preview leaves no personal data behind.
IMPORT_PAYLOAD_SALT = 'members-csv-import'
IMPORT_PAYLOAD_MAX_AGE = 60 * 60
# Only the digests of the payloads already applied stay in the session: a second submit is refused
SESSION_APPLIED_IMPORTS_KEY = 'members_csv_applied'
MAX_APPLIED_IMPORTS_KEPT = 20

#: Same columns and order as DownloadMembersCSVView, so an export re-imports cleanly.
CSV_TEMPLATE_FIELDS = (
    ('first_name', gettext_lazy('First Name')),
    ('last_name', gettext_lazy('Last Name')),
    ('fiscal_code', gettext_lazy('Fiscal Code')),
    ('id_document_number', gettext_lazy('Identity document number')),
    ('email', gettext_lazy('Email')),
    ('phone_number', gettext_lazy('Phone')),
    ('birth_date', gettext_lazy('Date of Birth')),
    ('birth_place', gettext_lazy('Place of Birth')),
    ('nationality', gettext_lazy('Nationality')),
    ('address', gettext_lazy('Address')),
    ('zip_code', gettext_lazy('ZIP Code')),
    ('city', gettext_lazy('City')),
    ('province', gettext_lazy('Province')),
    ('username', gettext_lazy('Username')),
    ('membership_status', gettext_lazy('Membership Status')),
    ('start_date', gettext_lazy('Start Date')),
    ('end_date', gettext_lazy('End Date')),
    ('signed_document', gettext_lazy('Signed document received')),
)
CSV_TEMPLATE_HEADERS = tuple(label for _field, label in CSV_TEMPLATE_FIELDS)
FIELD_LABELS = dict(CSV_TEMPLATE_FIELDS)

#: Canonical column names (after _normalize_header) mapped to internal keys.
COLUMN_ALIASES = {
    'first name': 'first_name',
    'nome': 'first_name',
    'last name': 'last_name',
    'cognome': 'last_name',
    'fiscal code': 'fiscal_code',
    'codice fiscale': 'fiscal_code',
    'cf': 'fiscal_code',
    'identity document number': 'id_document_number',
    "numero documento d'identità": 'id_document_number',
    'numero documento di identità': 'id_document_number',
    'numero documento': 'id_document_number',
    'documento': 'id_document_number',
    'email': 'email',
    'e-mail': 'email',
    'phone': 'phone_number',
    'phone number': 'phone_number',
    'telefono': 'phone_number',
    'cellulare': 'phone_number',
    'date of birth': 'birth_date',
    'data di nascita': 'birth_date',
    'data nascita': 'birth_date',
    'place of birth': 'birth_place',
    'luogo di nascita': 'birth_place',
    'luogo nascita': 'birth_place',
    'nationality': 'nationality',
    'nazionalità': 'nationality',
    'address': 'address',
    'indirizzo': 'address',
    'zip code': 'zip_code',
    'cap': 'zip_code',
    'city': 'city',
    'città': 'city',
    'province': 'province',
    'provincia': 'province',
    'username': 'username',
    'membership status': 'membership_status',
    "stato dell'adesione": 'membership_status',
    'stato adesione': 'membership_status',
    'stato iscrizione': 'membership_status',
    'start date': 'start_date',
    'data di inizio': 'start_date',
    'data inizio': 'start_date',
    'end date': 'end_date',
    'data di fine': 'end_date',
    'data fine': 'end_date',
    'signed document received': 'signed_document',
    'modulo firmato ricevuto': 'signed_document',
    'documento firmato ricevuto': 'signed_document',
    'documento firmato': 'signed_document',
}

STATUS_ALIASES = {
    'active': Membership.ACTIVE,
    'attivo': Membership.ACTIVE,
    'attiva': Membership.ACTIVE,
    'expired': Membership.EXPIRED,
    'scaduto': Membership.EXPIRED,
    'scaduta': Membership.EXPIRED,
    'pending': Membership.PENDING,
    'in attesa': Membership.PENDING,
    'rejected': Membership.REJECTED,
    'rifiutato': Membership.REJECTED,
    'rifiutata': Membership.REJECTED,
}

IMPORTABLE_STATUSES = (Membership.ACTIVE, Membership.EXPIRED)

BOOL_TRUE_VALUES = {'yes', 'y', 'sì', 'si', 's', 'true', '1', 'x'}
BOOL_FALSE_VALUES = {'no', 'n', 'false', '0'}

DATE_FORMATS = ('%Y-%m-%d', '%Y/%m/%d', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y')
_TRAILING_TIME_RE = re.compile(
    r'(?:[ T]+)(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$'
)

FIELD_MAX_LENGTHS = {
    'first_name': 100,
    'last_name': 100,
    'fiscal_code': 16,
    'id_document_number': 50,
    'email': 254,
    'birth_place': 100,
    'nationality': 100,
    'address': 200,
    'zip_code': 10,
    'city': 100,
    'province': 2,
}

MEMBER_UPDATABLE_FIELDS = (
    'first_name', 'last_name', 'fiscal_code', 'id_document_number', 'email', 'phone_number',
    'birth_date', 'birth_place', 'nationality', 'address', 'zip_code', 'city', 'province',
)

_WHITESPACE_RE = re.compile(r'\s+')
_EMAIL_VALIDATOR = EmailValidator()


def _normalize_header(text):
    cleaned = text.replace('\u2019', "'").replace('\u2018', "'").strip()
    return _WHITESPACE_RE.sub(' ', cleaned).casefold()


def _format_error(line):
    return ValidationError(
        gettext_lazy("The CSV could not be read. Check the format near line %(line)s."),
        params={'line': line},
    )


def _read_header(text):
    """Detect delimiter (',' or ';') and map header columns to internal field keys."""
    parse_errors = []
    for delimiter in (',', ';'):
        rows = csv.reader(StringIO(text, newline=''), delimiter=delimiter, strict=True)
        try:
            header = next((row for row in rows if any(cell.strip() for cell in row)), [])
        except csv.Error:
            parse_errors.append(rows.line_num)
            continue
        column_map = {}
        recognized = []
        ignored = []
        duplicate_field = None
        for index, raw_name in enumerate(header):
            norm = _normalize_header(raw_name)
            if not norm:
                continue
            field_key = COLUMN_ALIASES.get(norm)
            if field_key is None:
                ignored.append(raw_name.strip())
                continue
            if field_key in column_map:
                duplicate_field = raw_name.strip()
                break
            column_map[field_key] = index
            recognized.append({'field': field_key, 'header': raw_name.strip()})
        if duplicate_field is not None:
            raise ValidationError(
                gettext_lazy("The CSV contains duplicate columns for «%(column)s»."),
                params={'column': duplicate_field},
            )
        if 'first_name' in column_map and 'last_name' in column_map:
            return rows, column_map, recognized, ignored

    if len(parse_errors) == 2:
        raise _format_error(parse_errors[0])
    raise ValidationError(
        gettext_lazy("The CSV must contain columns for First Name (Nome) and Last Name (Cognome).")
    )


def read_members_csv(text):
    """Parse a members CSV into raw row dicts, enforcing delimiter detection and row limits."""
    rows_iter, column_map, recognized_columns, ignored_columns = _read_header(text)
    parsed_rows = []
    try:
        while True:
            line_num = rows_iter.line_num + 1
            raw_row = next(rows_iter, None)
            if raw_row is None:
                break
            if not any(cell.strip() for cell in raw_row):
                continue
            if len(parsed_rows) >= MAX_CSV_RECORDS:
                raise ValidationError(
                    gettext_lazy("The CSV has more than %(max)s rows. Split it into smaller files."),
                    params={'max': MAX_CSV_RECORDS},
                )
            values = {
                key: raw_row[col_idx].strip() if col_idx < len(raw_row) else ''
                for key, col_idx in column_map.items()
            }
            parsed_rows.append({'line': line_num, 'raw': values})
    except csv.Error as error:
        raise _format_error(rows_iter.line_num) from error

    return {
        'rows': parsed_rows,
        'recognized_columns': recognized_columns,
        'ignored_columns': ignored_columns,
    }


def _parse_date(raw_value):
    cleaned = _TRAILING_TIME_RE.sub('', raw_value.strip())
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _validate_row(raw, today):
    """Validate and normalize one CSV row. Returns (data, membership, username, errors)."""
    errors = []
    data = {}

    first_name = raw.get('first_name', '').strip()
    last_name = raw.get('last_name', '').strip()
    if not first_name:
        errors.append(_("First name is required."))
    elif len(first_name) > FIELD_MAX_LENGTHS['first_name']:
        errors.append(_("First name is too long (max 100 characters)."))
    if not last_name:
        errors.append(_("Last name is required."))
    elif len(last_name) > FIELD_MAX_LENGTHS['last_name']:
        errors.append(_("Last name is too long (max 100 characters)."))
    data['first_name'] = first_name
    data['last_name'] = last_name

    fiscal_code = raw.get('fiscal_code', '').strip().upper()
    if fiscal_code:
        try:
            validate_fiscal_code(fiscal_code)
        except ValidationError:
            errors.append(_("Invalid fiscal code «%(value)s».") % {'value': fiscal_code})
    data['fiscal_code'] = fiscal_code

    email = raw.get('email', '').strip()
    if email:
        if len(email) > FIELD_MAX_LENGTHS['email']:
            errors.append(_("Email is too long."))
        else:
            try:
                _EMAIL_VALIDATOR(email)
            except ValidationError:
                errors.append(_("Invalid email «%(value)s».") % {'value': email})
    data['email'] = email

    phone_raw = raw.get('phone_number', '').strip()
    if phone_raw:
        phone = parse_phone_number(phone_raw, region='IT')
        if phone is None or not phone.is_valid():
            errors.append(_("Invalid phone number «%(value)s».") % {'value': phone_raw})
            data['phone_number'] = ''
        else:
            data['phone_number'] = phone.as_e164
    else:
        data['phone_number'] = ''

    birth_raw = raw.get('birth_date', '').strip()
    if birth_raw:
        parsed_birth = _parse_date(birth_raw)
        if parsed_birth is None:
            errors.append(_("Invalid date of birth «%(value)s».") % {'value': birth_raw})
            data['birth_date'] = ''
        else:
            data['birth_date'] = parsed_birth.isoformat()
    else:
        data['birth_date'] = ''

    province = raw.get('province', '').strip().upper()
    if province and len(province) > FIELD_MAX_LENGTHS['province']:
        errors.append(_("Province must be at most 2 letters («%(value)s»).") % {'value': province})
    data['province'] = province

    for key in ('id_document_number', 'birth_place', 'nationality', 'address', 'zip_code', 'city'):
        val = raw.get(key, '').strip()
        max_len = FIELD_MAX_LENGTHS[key]
        if len(val) > max_len:
            errors.append(_("Value for %(field)s is too long (max %(max)s characters).") % {
                'field': key, 'max': max_len,
            })
        data[key] = val

    username = raw.get('username', '').strip()[:150]

    # Membership fields
    status_raw = raw.get('membership_status', '').strip()
    status = ''
    if status_raw:
        status = STATUS_ALIASES.get(status_raw.casefold(), '')
        if not status:
            errors.append(_("Unknown membership status «%(value)s».") % {'value': status_raw})
        elif status not in IMPORTABLE_STATUSES:
            # Pending or rejected periods were never approved: nobody to record as approved_by
            errors.append(_("Only active or expired memberships can be imported («%(value)s»).")
                          % {'value': status_raw})
            status = ''

    start_raw = raw.get('start_date', '').strip()
    start_date = None
    if start_raw:
        start_date = _parse_date(start_raw)
        if start_date is None:
            errors.append(_("Invalid start date «%(value)s».") % {'value': start_raw})

    end_raw = raw.get('end_date', '').strip()
    end_date = None
    if end_raw:
        end_date = _parse_date(end_raw)
        if end_date is None:
            errors.append(_("Invalid end date «%(value)s».") % {'value': end_raw})

    signed_raw = raw.get('signed_document', '').strip()
    signed_document = None
    if signed_raw:
        folded = signed_raw.casefold()
        if folded in BOOL_TRUE_VALUES:
            signed_document = True
        elif folded in BOOL_FALSE_VALUES:
            signed_document = False
        else:
            errors.append(_("Invalid value for signed document «%(value)s».") % {'value': signed_raw})

    if start_date and end_date and end_date < start_date:
        errors.append(_("End date cannot be earlier than start date."))

    has_row_membership = bool(status or start_date or end_date)
    if has_row_membership:
        if not status:
            if start_date and end_date:
                status = Membership.EXPIRED if end_date < today else Membership.ACTIVE
            else:
                errors.append(_("Provide both start date and end date, or specify a membership status."))
        elif status == Membership.ACTIVE and (start_date is None or end_date is None):
            errors.append(_("Start date and end date are required when membership status is Active."))

    membership = {
        'has_row_membership': has_row_membership,
        'status': status,
        'start_date': start_date.isoformat() if start_date else '',
        'end_date': end_date.isoformat() if end_date else '',
        'signed_document': signed_document,
    }
    return data, membership, username, errors


def _norm_name(value):
    return _WHITESPACE_RE.sub(' ', (value or '').strip()).casefold()


def _name_key(first_name, last_name):
    first = _norm_name(first_name)
    last = _norm_name(last_name)
    if not (first and last):
        return None
    return (first, last)


def _identity_key(first_name, last_name, birth_date_iso):
    if not (first_name and last_name and birth_date_iso):
        return None
    return (_norm_name(first_name), _norm_name(last_name), birth_date_iso)


def _compatible_fiscal_code(member, cf):
    return not (cf and member.fiscal_code and member.fiscal_code.upper() != cf)


def _compatible_birth_date(member, birth_date_iso):
    return not (birth_date_iso and member.birth_date and member.birth_date.isoformat() != birth_date_iso)


def _match_existing_member(
    data, username, by_fiscal_code, by_email, by_account_email, by_account_username, by_identity,
):
    """
    Match a row against existing members in priority order:
    1. fiscal code
    2. member.email
    3. verified email of the linked UserProfile (e.g. Google OAuth accounts)
    4. username column matching the linked UserProfile.nickname, when the name is the same too
    5. normalized (first_name, last_name, birth_date)
    """
    cf = data['fiscal_code']
    if cf:
        matches = by_fiscal_code.get(cf, [])
        if matches:
            return matches, 'fiscal_code'
    email_lower = data['email'].casefold() if data['email'] else ''
    if email_lower:
        matches = [m for m in by_email.get(email_lower, []) if _compatible_fiscal_code(m, cf)]
        if matches:
            return matches, 'email'
        matches = [m for m in by_account_email.get(email_lower, []) if _compatible_fiscal_code(m, cf)]
        if matches:
            return matches, 'account_email'
    if username:
        matches = [
            m for m in by_account_username.get(username.casefold(), [])
            if _compatible_fiscal_code(m, cf)
            and _name_key(m.first_name, m.last_name) == _name_key(data['first_name'], data['last_name'])
        ]
        if matches:
            return matches, 'account_username'
    ident = _identity_key(data['first_name'], data['last_name'], data['birth_date'])
    if ident is not None:
        matches = [m for m in by_identity.get(ident, []) if _compatible_fiscal_code(m, cf)]
        if matches:
            return matches, 'identity'
    return [], None


def _find_possible_duplicate_members(data, by_name):
    """Existing members sharing the same normalized first+last name (or swapped) without conflicting CF/DOB."""
    key = _name_key(data['first_name'], data['last_name'])
    if key is None:
        return []
    keys = [key]
    swapped = (key[1], key[0])
    if swapped != key:
        keys.append(swapped)
    cf = data['fiscal_code']
    birth = data['birth_date']
    found = []
    seen_pks = set()
    for candidate_key in keys:
        for member in by_name.get(candidate_key, []):
            if member.pk in seen_pks:
                continue
            if not _compatible_fiscal_code(member, cf) or not _compatible_birth_date(member, birth):
                continue
            seen_pks.add(member.pk)
            found.append(member)
    return found


def build_members_import_preview(location, parsed):
    """
    Validate all parsed CSV rows, match existing members of `location`, detect
    within-file duplicates, and propose account links (Phase 3a).
    Returns a JSON-serializable dict suitable for both template rendering and session storage.
    """
    today = timezone.localdate()
    parsed_rows = parsed['rows']

    # 1. Load existing members of this location (including linked User email/nickname) in a single query.
    existing_members = list(
        location.members
        .select_related('user_profile__user')
        .prefetch_related('memberships')
        .all()
    )
    by_fiscal_code = {}
    by_email = {}
    by_account_email = {}
    by_account_username = {}
    by_identity = {}
    by_name = {}
    linked_user_profile_ids = set()
    active_member_ids = set()
    for member in existing_members:
        if member.fiscal_code:
            by_fiscal_code.setdefault(member.fiscal_code.upper(), []).append(member)
        if member.email:
            by_email.setdefault(member.email.casefold(), []).append(member)
        if member.user_profile_id:
            linked_user_profile_ids.add(member.user_profile_id)
            profile = member.user_profile
            if profile.is_email_verified and profile.user.email:
                by_account_email.setdefault(profile.user.email.casefold(), []).append(member)
            if profile.nickname:
                by_account_username.setdefault(profile.nickname.casefold(), []).append(member)
        if member.birth_date:
            ident = _identity_key(member.first_name, member.last_name, member.birth_date.isoformat())
            if ident is not None:
                by_identity.setdefault(ident, []).append(member)
        nkey = _name_key(member.first_name, member.last_name)
        if nkey is not None:
            by_name.setdefault(nkey, []).append(member)
        if any(
            ms.status == Membership.ACTIVE and ms.end_date and ms.end_date >= today
            for ms in member.memberships.all()
        ):
            active_member_ids.add(member.pk)

    # 2. First pass: validate each row and collect emails/usernames for batch UserProfile lookup.
    validated = []
    candidate_emails = set()
    candidate_usernames = set()
    for index, raw_entry in enumerate(parsed_rows):
        data, membership, username, errors = _validate_row(raw_entry['raw'], today)
        validated.append({
            'index': index,
            'line': raw_entry['line'],
            'data': data,
            'membership': membership,
            'username': username,
            'errors': errors,
        })
        if not errors:
            if data['email']:
                candidate_emails.add(data['email'].casefold())
            if username:
                candidate_usernames.add(username.casefold())

    # 3. Batch-load eligible UserProfiles (at most 2 queries).
    verified_by_email = {}
    if candidate_emails:
        qs = (
            UserProfile.objects
            .annotate(email_lower=Lower('user__email'))
            .filter(is_email_verified=True, email_lower__in=candidate_emails)
            .select_related('user')
        )
        for profile in qs:
            verified_by_email.setdefault(profile.email_lower, []).append(profile)

    profiles_by_username = {}
    if candidate_usernames:
        qs = (
            UserProfile.objects
            .annotate(nick_lower=Lower('nickname'))
            .filter(nick_lower__in=candidate_usernames)
        )
        for profile in qs:
            profiles_by_username.setdefault(profile.nick_lower, []).append(profile)

    # 4. Second pass: deduplicate within file, match existing members, and propose links.
    seen_fiscal_codes = {}  # cf -> line
    seen_emails = {}        # email_lower -> (line, cf)
    seen_identities = {}    # (first, last, birth) -> (line, cf)
    seen_names = {}         # (first, last) -> list of (line, display_name, email, cf, birth)
    seen_member_ids = {}    # member.pk -> line
    kept_rows_by_line = {}  # line -> row_result (for cross-referencing skipped duplicates)
    reserved_user_profile_ids = set(linked_user_profile_ids)

    preview_rows = []
    counts = {
        'new': 0,
        'update': 0,
        'possible_duplicate': 0,
        'duplicate': 0,
        'error': 0,
        'proposed_links': 0,
        'without_membership': 0,
    }

    for entry in validated:
        data = entry['data']
        membership = entry['membership']
        errors = list(entry['errors'])
        line = entry['line']
        display_name = ' '.join(part for part in (data['first_name'], data['last_name']) if part) or '–'

        row_result = {
            'index': entry['index'],
            'line': line,
            'display_name': display_name,
            'data': data,
            'membership': membership,
            'username': entry['username'],
            'outcome': 'new',
            'errors': errors,
            'duplicate_of_line': None,
            'duplicate_of_name': '',
            'duplicate_reason': '',
            'duplicate_lines': [],
            'matched_member_id': None,
            'matched_member_name': '',
            'matched_member_linked_nickname': '',
            'match_reason': '',
            'possible_duplicates': [],
            'possible_duplicate_lines': [],
            'same_username_only': False,
            'proposed_link': None,
        }

        if errors:
            row_result['outcome'] = 'error'
            counts['error'] += 1
            preview_rows.append(row_result)
            continue

        # Check within-file duplicates.
        dup_line = None
        dup_reason = ''
        cf = data['fiscal_code']
        email_lower = data['email'].casefold() if data['email'] else ''
        ident = _identity_key(data['first_name'], data['last_name'], data['birth_date'])
        if cf and cf in seen_fiscal_codes:
            dup_line = seen_fiscal_codes[cf]
            dup_reason = 'fiscal_code'
        elif email_lower and email_lower in seen_emails:
            prev_line, prev_cf = seen_emails[email_lower]
            if not (cf and prev_cf and cf != prev_cf):
                dup_line = prev_line
                dup_reason = 'email'
        elif ident is not None and ident in seen_identities:
            prev_line, prev_cf = seen_identities[ident]
            if not (cf and prev_cf and cf != prev_cf):
                dup_line = prev_line
                dup_reason = 'identity'

        if dup_line is not None:
            kept = kept_rows_by_line.get(dup_line)
            row_result['outcome'] = 'duplicate'
            row_result['duplicate_of_line'] = dup_line
            row_result['duplicate_of_name'] = kept['display_name'] if kept else ''
            row_result['duplicate_reason'] = dup_reason
            if kept is not None:
                kept['duplicate_lines'].append(line)
            counts['duplicate'] += 1
            preview_rows.append(row_result)
            continue

        # Match against existing location members.
        matches, match_reason = _match_existing_member(
            data, entry['username'], by_fiscal_code, by_email, by_account_email, by_account_username, by_identity,
        )
        if len(matches) > 1:
            row_result['outcome'] = 'error'
            row_result['errors'] = [
                _("More than one existing member matches this row; update it manually.")
            ]
            counts['error'] += 1
            preview_rows.append(row_result)
            continue

        target_member = matches[0] if len(matches) == 1 else None
        if target_member is not None:
            if target_member.pk in seen_member_ids:
                dup_line = seen_member_ids[target_member.pk]
                kept = kept_rows_by_line.get(dup_line)
                row_result['outcome'] = 'duplicate'
                row_result['duplicate_of_line'] = dup_line
                row_result['duplicate_of_name'] = kept['display_name'] if kept else ''
                row_result['duplicate_reason'] = 'existing_member'
                if kept is not None:
                    kept['duplicate_lines'].append(line)
                counts['duplicate'] += 1
                preview_rows.append(row_result)
                continue
            # Ensure updating fiscal_code won't collide with another existing member.
            if cf and cf in by_fiscal_code and any(m.pk != target_member.pk for m in by_fiscal_code[cf]):
                row_result['outcome'] = 'error'
                row_result['errors'] = [
                    _("Fiscal code «%(code)s» already belongs to another member of this location.") % {'code': cf}
                ]
                counts['error'] += 1
                preview_rows.append(row_result)
                continue
            row_result['outcome'] = 'update'
            row_result['matched_member_id'] = target_member.pk
            row_result['matched_member_name'] = target_member.full_name
            row_result['matched_member_linked_nickname'] = (
                target_member.user_profile.nickname if target_member.user_profile_id else ''
            )
            row_result['match_reason'] = match_reason
            seen_member_ids[target_member.pk] = line
            counts['update'] += 1
        else:
            # Flag same first+last name (with different/missing email) as possible duplicates so the manager decides.
            possible_members = _find_possible_duplicate_members(data, by_name)
            # The username of a member with another name is only a hint: the manager decides here too.
            username_members = [
                m for m in by_account_username.get(entry['username'].casefold(), [])
                if m not in possible_members and _compatible_fiscal_code(m, cf)
            ]
            row_result['same_username_only'] = bool(username_members) and not possible_members
            possible_members += username_members
            nkey = _name_key(data['first_name'], data['last_name'])
            file_candidates = []
            if nkey is not None:
                check_keys = [nkey] + ([(nkey[1], nkey[0])] if nkey[1] != nkey[0] else [])
                seen_file_lines = set()
                for ckey in check_keys:
                    for prev_line, prev_name, prev_email, prev_cf, prev_birth in seen_names.get(ckey, []):
                        if prev_line in seen_file_lines:
                            continue
                        if cf and prev_cf and cf != prev_cf:
                            continue
                        if data['birth_date'] and prev_birth and data['birth_date'] != prev_birth:
                            continue
                        seen_file_lines.add(prev_line)
                        file_candidates.append({
                            'line': prev_line,
                            'name': prev_name,
                            'email': prev_email,
                        })

            if possible_members or file_candidates:
                row_result['outcome'] = 'possible_duplicate'
                row_result['possible_duplicates'] = [
                    {
                        'member_id': m.pk,
                        'member_uuid': str(m.uuid),
                        'update_value': f'update:{m.pk}',
                        'name': m.full_name,
                        'email': m.email,  # never the linked account's: the manager may not know it
                        'nickname': m.user_profile.nickname if m.user_profile_id else '',
                        'fiscal_code': m.fiscal_code,
                        'is_active': m.pk in active_member_ids,
                    }
                    for m in possible_members
                ]
                row_result['possible_duplicate_lines'] = file_candidates
                counts['possible_duplicate'] += 1
            else:
                row_result['outcome'] = 'new'
                counts['new'] += 1

        kept_rows_by_line[line] = row_result

        # A possible duplicate may well be skipped: it never discards the rows after it.
        if row_result['outcome'] != 'possible_duplicate':
            if cf:
                seen_fiscal_codes[cf] = line
            if email_lower and email_lower not in seen_emails:
                seen_emails[email_lower] = (line, cf)
            if ident is not None and ident not in seen_identities:
                seen_identities[ident] = (line, cf)
        nkey = _name_key(data['first_name'], data['last_name'])
        if nkey is not None:
            seen_names.setdefault(nkey, []).append((line, display_name, data['email'], cf, data['birth_date']))

        if not membership['has_row_membership']:
            counts['without_membership'] += 1

        # Phase 3a: propose account link when target member has no linked account yet.
        already_linked = target_member is not None and target_member.user_profile_id is not None
        if not already_linked:
            proposed = None
            if email_lower:
                email_matches = verified_by_email.get(email_lower, [])
                if len(email_matches) == 1 and email_matches[0].pk not in reserved_user_profile_ids:
                    proposed = (email_matches[0], 'verified_email')
            if proposed is None and entry['username']:
                nick_matches = profiles_by_username.get(entry['username'].casefold(), [])
                if len(nick_matches) == 1 and nick_matches[0].pk not in reserved_user_profile_ids:
                    proposed = (nick_matches[0], 'username')
            if proposed is not None:
                profile, reason = proposed
                reserved_user_profile_ids.add(profile.pk)
                row_result['proposed_link'] = {
                    'user_profile_id': profile.pk,
                    'nickname': profile.nickname,
                    'reason': reason,
                }
                counts['proposed_links'] += 1

        preview_rows.append(row_result)

    recognized_columns = []
    for col in parsed['recognized_columns']:
        label = str(FIELD_LABELS[col['field']])
        recognized_columns.append({
            'field': col['field'],
            'header': col['header'],
            'label': label,
            'same_label': _normalize_header(col['header']) == _normalize_header(label),
        })

    return {
        'total': len(preview_rows),
        'new_count': counts['new'],
        'update_count': counts['update'],
        'possible_duplicate_count': counts['possible_duplicate'],
        'duplicate_count': counts['duplicate'],
        'error_count': counts['error'],
        'importable_count': counts['new'] + counts['update'],
        'proposed_links_count': counts['proposed_links'],
        'rows_without_membership_count': counts['without_membership'],
        'recognized_columns': recognized_columns,
        'ignored_columns': parsed['ignored_columns'],
        'rows': preview_rows,
    }


def preview_fingerprint(preview):
    """What the manager confirms: each row's outcome, matched/possible members and proposed account."""
    rows = [
        (row['index'], row['outcome'], row['matched_member_id'], row['duplicate_of_line'],
         [cand['member_id'] for cand in row.get('possible_duplicates', [])],
         row['proposed_link']['user_profile_id'] if row['proposed_link'] else None)
        for row in preview['rows']
    ]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def sign_import_payload(location, manager_profile, text, preview):
    """The CSV and the preview's fingerprint, signed for this location and manager."""
    return signing.dumps(
        {'location': location.pk, 'manager': manager_profile.pk, 'csv': text,
         'fingerprint': preview_fingerprint(preview)},
        salt=IMPORT_PAYLOAD_SALT, compress=True,
    )


def load_import_payload(location, manager_profile, payload):
    """The signed payload's dict, or None if forged, expired or meant for another location or manager."""
    try:
        data = signing.loads(payload, salt=IMPORT_PAYLOAD_SALT, max_age=IMPORT_PAYLOAD_MAX_AGE)
    except signing.BadSignature:  # SignatureExpired included
        return None
    if (not isinstance(data, dict) or data.get('location') != location.pk
            or data.get('manager') != manager_profile.pk or not isinstance(data.get('csv'), str)):
        return None
    return data


def payload_digest(payload):
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def _iso_to_date(value):
    return date.fromisoformat(value) if value else None


def apply_members_csv_import(
    location,
    preview,
    *,
    manager_profile,
    approved_link_rows=(),
    possible_duplicate_actions=None,
    default_membership=None,
):
    """
    Apply a previously built preview inside a single atomic transaction.
    `possible_duplicate_actions` maps row index -> 'skip' (default), 'create', or 'update:<member_id>'.
    Re-checks uniqueness constraints against current DB state to stay safe under concurrency.
    """
    approved_set = set(approved_link_rows)
    dup_actions = possible_duplicate_actions or {}
    result = {
        'created': 0,
        'updated': 0,
        'linked': 0,
        'memberships_created': 0,
        'skipped_errors': preview['error_count'],
        'skipped_duplicates': preview['duplicate_count'],
        'skipped_possible_duplicates': 0,
        'skipped_conflicts': 0,
    }

    with transaction.atomic():
        Location.objects.select_for_update(no_key=True).only('pk').get(pk=location.pk)

        existing_members = list(location.members.all())
        existing_by_id = {m.pk: m for m in existing_members}
        used_fiscal_codes = {m.fiscal_code.upper(): m.pk for m in existing_members if m.fiscal_code}
        used_user_profile_ids = {m.user_profile_id for m in existing_members if m.user_profile_id}

        # Validate that approved proposed user profiles still exist.
        candidate_profile_ids = {
            row['proposed_link']['user_profile_id']
            for row in preview['rows']
            if row['outcome'] in ('new', 'update', 'possible_duplicate')
            and row['proposed_link']
            and row['index'] in approved_set
        }
        valid_profile_ids = (
            set(UserProfile.objects.filter(pk__in=candidate_profile_ids).values_list('pk', flat=True))
            if candidate_profile_ids else set()
        )

        # Load existing memberships for matched or manager-selected target members to avoid duplicating periods.
        matched_ids = {
            row['matched_member_id']
            for row in preview['rows']
            if row['outcome'] == 'update' and row['matched_member_id']
        }
        for row in preview['rows']:
            if row['outcome'] == 'possible_duplicate':
                choice = dup_actions.get(row['index'], 'skip')
                if isinstance(choice, str) and choice.startswith('update:'):
                    target_str = choice.split(':', 1)[1]
                    if target_str.isdigit():
                        matched_ids.add(int(target_str))

        existing_memberships = set()
        if matched_ids:
            for member_id, ms_status, ms_start, ms_end in Membership.objects.filter(
                member_id__in=matched_ids
            ).values_list('member_id', 'status', 'start_date', 'end_date'):
                existing_memberships.add((member_id, ms_status, ms_start, ms_end))

        updated_member_ids = set()

        for row in preview['rows']:
            outcome = row['outcome']
            effective_outcome = outcome
            target_member_id = row['matched_member_id']

            if outcome == 'possible_duplicate':
                choice = dup_actions.get(row['index'], 'skip')
                allowed_ids = {cand['member_id'] for cand in row.get('possible_duplicates', [])}
                if choice == 'create':
                    effective_outcome = 'new'
                elif isinstance(choice, str) and choice.startswith('update:'):
                    target_str = choice.split(':', 1)[1]
                    if target_str.isdigit() and int(target_str) in allowed_ids:
                        effective_outcome = 'update'
                        target_member_id = int(target_str)
                    else:
                        result['skipped_possible_duplicates'] += 1
                        continue
                else:
                    result['skipped_possible_duplicates'] += 1
                    continue
            elif outcome not in ('new', 'update'):
                continue

            data = row['data']
            cf = data['fiscal_code']

            # Resolve optional account link (Phase 3a).
            link_profile_id = None
            proposed = row['proposed_link']
            if proposed and row['index'] in approved_set:
                pid = proposed['user_profile_id']
                if pid in valid_profile_ids and pid not in used_user_profile_ids:
                    link_profile_id = pid

            if effective_outcome == 'update':
                member = existing_by_id.get(target_member_id)
                if member is None or member.pk in updated_member_ids:
                    result['skipped_conflicts'] += 1
                    continue
                if cf and cf in used_fiscal_codes and used_fiscal_codes[cf] != member.pk:
                    result['skipped_conflicts'] += 1
                    continue

                old_cf = member.fiscal_code.upper() if member.fiscal_code else ''
                for field_name in MEMBER_UPDATABLE_FIELDS:
                    raw_val = data[field_name]
                    if not raw_val:
                        continue
                    if field_name == 'birth_date':
                        setattr(member, field_name, _iso_to_date(raw_val))
                    else:
                        setattr(member, field_name, raw_val)

                did_link = False
                if member.user_profile_id is None and link_profile_id is not None:
                    member.user_profile_id = link_profile_id
                    used_user_profile_ids.add(link_profile_id)
                    did_link = True

                member.save()
                updated_member_ids.add(member.pk)
                if old_cf and old_cf != member.fiscal_code:
                    used_fiscal_codes.pop(old_cf, None)
                if member.fiscal_code:
                    used_fiscal_codes[member.fiscal_code] = member.pk
                result['updated'] += 1
                if did_link:
                    result['linked'] += 1
            else:
                if cf and cf in used_fiscal_codes:
                    result['skipped_conflicts'] += 1
                    continue
                member_kwargs = {
                    field_name: (_iso_to_date(data[field_name]) if field_name == 'birth_date' else data[field_name])
                    for field_name in MEMBER_UPDATABLE_FIELDS
                    if data[field_name] or field_name in ('first_name', 'last_name')
                }
                member = Member.objects.create(
                    location=location,
                    user_profile_id=link_profile_id,
                    **member_kwargs,
                )
                if member.fiscal_code:
                    used_fiscal_codes[member.fiscal_code] = member.pk
                if link_profile_id is not None:
                    used_user_profile_ids.add(link_profile_id)
                    result['linked'] += 1
                result['created'] += 1

            # Create membership period if specified on row or via default period.
            ms_info = row['membership']
            ms_status = None
            ms_start = None
            ms_end = None
            ms_signed = False
            if ms_info['has_row_membership']:
                ms_status = ms_info['status']
                ms_start = _iso_to_date(ms_info['start_date'])
                ms_end = _iso_to_date(ms_info['end_date'])
                ms_signed = bool(ms_info['signed_document'])
            elif default_membership:
                ms_status = default_membership['status']
                ms_start = default_membership['start_date']
                ms_end = default_membership['end_date']
                ms_signed = (
                    ms_info['signed_document']
                    if ms_info['signed_document'] is not None
                    else bool(default_membership.get('signed_document', False))
                )

            if ms_status:
                period_key = (member.pk, ms_status, ms_start, ms_end)
                if period_key not in existing_memberships:
                    Membership.objects.create(
                        member=member,
                        status=ms_status,
                        start_date=ms_start,
                        end_date=ms_end,
                        signed_document=ms_signed,
                        approved_by=manager_profile,
                    )
                    existing_memberships.add(period_key)
                    result['memberships_created'] += 1

    return result
