# Notification System

## Overview

There are two layers of notifications:

- **In-app notifications** — stored in the `Notification` model, displayed in `/account/notifications/` and counted in the header badge.
- **Email notifications** — driven by the same `Notification` records via management commands, and in a few cases sent immediately on signal.

The two layers share the same database records. The `sent` field on `Notification` is the flag that batch email commands use to know what still needs to be delivered.

---

## In-app notifications

### Model fields

| Field | Purpose |
|---|---|
| `recipient` | Target user (FK → UserProfile) |
| `notification_type` | Category (see below) |
| `table` / `location` | Optional context links |
| `message` | Optional free-text body |
| `is_read` | Marked `True` when the user visits `/account/notifications/` |
| `sent` | Marked `True` after an email has been sent for this record |
| `sent_at` | Timestamp of email delivery |

### Notification types

| Type | Trigger | Recipients |
|---|---|---|
| `new_table` | Table created | Followers of the location; also its owner and managers (not the author) when the location has stations and the table has none |
| `new_player` | User joins a table | Other players at the table |
| `new_comment` | Comment posted | All players at the table |
| `leaderboard_editable` | Leaderboard opens for editing | All players at the table |
| `leaderboard_updated` | A player's position is saved | All players at the table |
| `leaderboard_closed` | Leaderboard locks | All players at the table |
| `table_closed` | Table transitions to CLOSED | All players at the table |
| `table_deleted` | Table is deleted | All players at the table |
| `event_cancelled` | An event's managers cancel it, from its panel or the admin's «Annulla» action (`services/cancellation.py`; the admin's status field can't set or lift «Annullato») | Who attends a day still to come or plays at one of its tables still to come, linking to the event; for an initiative, also the festival's managers, its owner among them (with `festival` set: `Notification.is_initiative_cancelled`, «Iniziativa annullata», linking to the festival's initiatives). Never to who cancels; who is both hears it once, as a manager |
| `festival_cancelled` | A festival's owner cancels it | Who attends one of its days still to come (links to the festival); the managers of each initiative it unlinks (with `event` set) |
| `new_event` | An event is published (`EventPublishView`); a festival is published, or a published location's initiative joins a published festival (`services/festivals._link_locked`) | The followers of the event's organizer, venue and sponsor locations; for a festival (`event` empty), the followers of the locations taking part. Once per person and event or festival, never to who published it (`services/new_events.py`) |
| `festival_link` | An invitation or a request between a festival and an event, or its acceptance (`services/festivals.notify_link_request`) | The managers of the side that has to answer, or that asked; `message` says which (`invitation`, `request`, `invitation_accepted`, `request_accepted`), `Notification.title` and `festival_link_url` read it |
| `membership_request` | A user submits a membership request (`RequestMembershipView`, `services/memberships.notify_membership_request`) | Creator and managers of the location (linking to the member's detail page); always sent in-app, by email and by push |
| `membership_approved` / `membership_rejected` | A manager approves or rejects a pending membership (`ApproveMembershipView`, `services/memberships.notify_membership_decision`) | The member's linked account (linking to the location page if approved, else My memberships); always sent in-app, by email and by push |

Most types are created by Django signals in `webapp/signals.py`; `tables_added` by `services/tables.py`, the two cancellations by `services/cancellation.py`, `new_event` by `services/new_events.py`, `festival_link` by `services/festivals.py`. `event` and `festival` link a notification to an event or a festival; `Notification.link_path` is where it leads, the same in the list, the email and the push.

The cancellations always reach their people, in the app, by email and by push: no preference turns them off.

### User preferences

Each user can turn off the email and the push of some types. The flags live on `UserProfile`:

| Flag | Controls |
|---|---|
| `notification_new_table`, `push_notification_new_table` | `new_table` and `tables_added` |
| `notification_new_player`, `push_notification_new_player` | `new_player` |
| `notification_new_comments` | The digest of `new_comment` |
| `notification_new_event`, `push_notification_new_event` | `new_event` |
| `notification_festival_links` | The email of `festival_link` (shown only to who manages a location or a festival) |
| `notification_leaderboard_reminder`, `notification_leaderboard_update` | Nothing: no sender reads them, and the page doesn't show them |

They are edited at `/account/notifications/edit`, one switch per topic and channel, each saved at once
(`UserNotificationPreferencesForm.sections`, `components/switch_field.html` with `grouped`).

---

## Email notifications

### Immediate emails (synchronous, on signal)

A handful of emails are sent inline at signal time, without going through the batch queue:

| Event | Function (in `webapp/emails.py`) |
|---|---|
| New user registration | `send_user_email_verification_code()` |
| Table deleted | `send_email_notification_deleted_table()` |
| Admin contact form | `send_admin_contact_message()` |
| Festival invitations and requests | `send_notification_festival_link()` (if `notification_festival_links`) |
| Membership requests and decisions | `send_notification_membership_request()`, `send_notification_membership_decision()` |

These call Django's `send_mail` directly and block the request.

### Events and festivals: at once or in bulk

`new_event`, `event_cancelled` and `festival_cancelled` share one email
(`emails/email_notification_event*.html`, every sentence that changes being a value written in the
recipient's language by `services/notification_emails.email_values`). On commit of the
notifications just created, `deliver` mails them at once with `send_mail` when they are at most
`settings.EMAIL_BULK_THRESHOLD` (10) recipients who want the email; above it, or when a send fails,
they stay `sent=False` and `send_queued_notifications` sends them in bulk through SES
(`EventNotification_<language>`), at most 10 minutes later.

### Batch emails (asynchronous, via management commands)

The other emails are sent by two management commands that should be run on a cron schedule. Both work by querying in-app `Notification` records that have `sent=False` and delivering the email, then flipping `sent=True`.

There is no task queue (Celery, RQ, etc.) — scheduling is external.

---

## Batch command: `send_queued_notifications`

**File**: `webapp/management/commands/send_queued_notifications.py`

**What it sends**: one email per `new_table`, `tables_added`, `new_event`, `event_cancelled` and `festival_cancelled` notification that has `sent=False`.

**How**: uses **boto3 directly** to call SES v2 `send_bulk_email()`. This is a true AWS SES bulk send — all recipients in a batch share the same SES template, with per-recipient placeholder variables (`ReplacementTemplateData`). There is one template per language (`NewTableNotification_it`, `NewTableNotification_en`, …): the recipients are grouped by `preferred_language` and each group gets its own. Batches are capped at 50 destinations per API call (AWS limit).

**Filtering**:
- `sent=False`, `is_read=False` (who already read it in the app gets no email)
- the type's preference: `notification_new_table` for `new_table` and `tables_added`, `notification_new_event` for `new_event`, none for the cancellations (if off, the record is still marked sent without sending)
- `recipient.user.email` must be non-empty

**Template variables per recipient** (user text escaped for the HTML part, and also sent unchanged as `<name>_text` for the subject and the text part, see `_html_and_text`):
- `NewTableNotification`: `name`, `title`, `game`, `date`, `time`, `location_name`, `description`, `button_href`, `assign_station_href` (link to edit the table, set only for the location owner/managers when, at send time, the location has stations and the table has none; staff and stations are read once per batch).
- `TablesAddedNotification`: `name`, `title`, `game`, `organizer_name`, `sessions`, `dates`, `time`, `location_name`, `button_href`.
- `EventNotification`: `name`, `subject`, `intro`, `title`, `when`, `place`, `cta`, `button_href`, all written in the recipient's language by `services/notification_emails.email_values` (the template only holds the fixed words).

After changing a template or its translations, run `setup_ses_template`.

**After sending**: sets `sent=True`, `sent_at=now()` on all processed records in a single `UPDATE`.

**Production only**: the command exits early if the AWS settings (`AWS_SES_REGION_NAME`, `AWS_SES_ACCESS_KEY_ID`, `AWS_SES_SECRET_ACCESS_KEY`) are not configured.

---

## Batch command: `send_comment_digests`

**File**: `webapp/management/commands/send_comment_digests.py`

**What it sends**: one digest email per user for all their unread `new_comment` notifications.

**How**: calls `send_send_comment_digests_new_messages()` from `webapp/emails.py`, which renders a standard HTML email template and sends it via `django-ses` (the same path as all other Django `send_mail` calls). There is **no SES bulk API** here — each user gets an individual `send_mail` call.

**Filtering**:
- `sent=False`
- `is_read=False` — comments the user has already read in-app are excluded
- `notification_type='new_comment'`
- `recipient.notification_new_comments=True`
- `recipient.user.email` must be non-empty

**Grouping**: notifications are grouped by `(recipient → table)`. The resulting email lists each table separately with its unread comment count and a direct link.

**After sending**: marks each processed `Notification` record individually as `sent=True`, `sent_at=now()`.

---

## Comparison at a glance

| | `send_queued_notifications` | `send_comment_digests` |
|---|---|---|
| Notification type | `new_table`, `tables_added`, `new_event`, `event_cancelled`, `festival_cancelled` | `new_comment` |
| Also filters `is_read=False` | Yes | Yes |
| Email delivery | boto3 → SES bulk API (50/call) | `send_mail` via django-ses (one per user) |
| Template | AWS SES stored template, one per language | Django HTML template |
| Grouping | One email per notification | One digest per user (all tables) |
| Production only | Yes (requires AWS settings) | No |

---

## Supporting commands

| Command | Purpose |
|---|---|
| `setup_ses_template` | Creates or updates the SES templates, one per language: `NewTableNotification`, `TablesAddedNotification`, `EventNotification`. Run it in production after changing them, and before the first send of a new one |
| `manage_notifications` | Utility: mark all as sent/read, or delete all |
| `cleanup_old_notifications` | Deletes notifications older than N days (default: 30) |

---

## Key files

| File | Role |
|---|---|
| `webapp/models.py` | `Notification` model, `NotificationType` choices, `UserProfile` preference flags |
| `webapp/signals.py` | Creates `Notification` records on every relevant event |
| `webapp/services/new_events.py` | Creates `new_event` for the followers |
| `webapp/services/notification_emails.py` | The events' and festivals' emails: their values, `deliver` (at once up to `EMAIL_BULK_THRESHOLD`), the SES template names |
| `webapp/emails.py` | Email sending functions |
| `webapp/management/commands/send_queued_notifications.py` | SES bulk batch, one template per language |
| `webapp/management/commands/send_push_notifications.py` | Push notifications, with the push preferences (`PREFERENCES`) |
| `webapp/management/commands/send_comment_digests.py` | Digest batch for `new_comment` |
| `webapp/management/commands/setup_ses_template.py` | AWS SES template setup |
| `webapp/context_processors.py` | `unread_notifications_count` for the header badge |
| `webapp/templates/accounts/account_notifications.html` | In-app notifications UI |
| `webapp/templates/accounts/account_notifications_preferences.html` | The preferences page |
| `webapp/templates/emails/` | HTML email templates |
| `boardGames/production_settings.py` | AWS SES credentials and region |
