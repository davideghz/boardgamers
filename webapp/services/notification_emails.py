"""The emails of the notifications about events and festivals (docs/notifications.md).

One template serves them all (`emails/email_notification_event*.html`): every sentence that changes
is a value, written in the recipient's language. It leaves in one of two ways:

- `deliver`, on commit of the notifications just created: up to `settings.EMAIL_BULK_THRESHOLD`
  recipients get it at once through `send_mail`;
- above it, or when that fails, `send_queued_notifications` sends them in bulk through AWS SES with
  the template of each language that `setup_ses_template` uploads (`ses_template_name`).
"""
import logging

from django.conf import settings
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from webapp.models import Notification, NotificationType

logger = logging.getLogger(__name__)

#: The template of these emails, here and on SES (`EventNotification_<language>`)
EVENT_TEMPLATE = 'event'
EVENT_SES_TEMPLATE = 'EventNotification'

#: The type of each email and the UserProfile flag that turns it off; None: always sent
PREFERENCES = {
    NotificationType.NEW_EVENT: 'notification_new_event',
    NotificationType.EVENT_CANCELLED: None,
    NotificationType.FESTIVAL_CANCELLED: None,
}
TYPES = tuple(PREFERENCES)

#: The values the template reads, all of them user text but the link
VALUES = ('name', 'subject', 'intro', 'title', 'when', 'place', 'cta')


def ses_template_name(name, language):
    return f'{name}_{language}'


def language_of(profile):
    """The recipient's language among the site's, else the default one."""
    codes = {code for code, _name in settings.LANGUAGES}
    return profile.preferred_language if profile.preferred_language in codes else settings.LANGUAGE_CODE


def wants_email(notification):
    profile = notification.recipient
    preference = PREFERENCES[notification.notification_type]
    return bool(profile.user.email) and (preference is None or getattr(profile, preference))


def pending():
    """The notifications still to mail, for `deliver` and the bulk command."""
    return Notification.objects.filter(
        sent=False, is_read=False, notification_type__in=TYPES,
    ).select_related(
        'recipient__user', 'event__organizer_location', 'event__venue_location', 'event__festival',
        'festival__venue_location',
    ).prefetch_related('event__dates', 'festival__dates')


def email_values(notification):
    """What the email says, in the active language, and where its button leads."""
    event, festival = notification.event, notification.festival
    item = event or festival
    kind = notification.notification_type
    if kind == NotificationType.NEW_EVENT and event:
        subject = _('New event: %(name)s') % {'name': event.name}
        intro = _('A location you follow has published an event.')
    elif kind == NotificationType.NEW_EVENT:
        subject = _('New festival: %(name)s') % {'name': festival.name}
        intro = _('A location you follow takes part in a festival.')
    elif notification.is_initiative_cancelled:  # EVENT_CANCELLED, to its festival's managers
        subject = _('Initiative cancelled: %(name)s') % {'name': event.name}
        intro = _('An initiative of your festival %(festival)s has been cancelled by its organizers.') % {
            'festival': festival.name}
    elif kind == NotificationType.EVENT_CANCELLED:
        subject = _('Event cancelled: %(name)s') % {'name': event.name}
        intro = _('An event you attend or play at has been cancelled.')
    elif event:  # FESTIVAL_CANCELLED, to the managers of one of its initiatives
        subject = _('Festival cancelled: %(name)s') % {'name': festival.name}
        intro = _('This festival has been cancelled: your initiative %(event)s is no longer part of it and '
                  'stays an event of your location.') % {'event': event.name}
        item = festival
    else:
        subject = _('Festival cancelled: %(name)s') % {'name': festival.name}
        intro = _('A festival you attend has been cancelled.')
    is_event = item is event
    return {
        'name': notification.recipient.nickname,
        'subject': subject,
        'intro': intro,
        'title': item.name,
        'when': item.schedule_label,
        'place': item.place_label if is_event else item.venue_label,
        'cta': (_('See the initiatives') if notification.is_initiative_cancelled
                else _('See the event') if is_event else _('See the festival')),
        'button_href': settings.DOMAIN_URL + notification.link_path,
    }


def render_email(notification):
    """Subject, text and HTML of the email, in the recipient's language."""
    with translation.override(language_of(notification.recipient)):
        values = email_values(notification)
        text = render_to_string(f'emails/email_notification_{EVENT_TEMPLATE}.html', values)
        html = render_to_string(f'emails/email_notification_{EVENT_TEMPLATE}_html.html', values)
    return values['subject'], text, html


def deliver(notification_ids):
    """Mail the notifications just created: at once when they are few, else leave them to the bulk
    command. Who doesn't want the email, or has no address, is done with."""
    notifications = list(pending().filter(pk__in=notification_ids))
    wanted = [n for n in notifications if wants_email(n)]
    mark_sent([n.pk for n in notifications if n not in wanted])
    if len(wanted) > settings.EMAIL_BULK_THRESHOLD:
        return
    for notification in wanted:
        subject, text, html = render_email(notification)
        try:
            send_mail(subject, text, settings.DEFAULT_FROM_EMAIL, [notification.recipient.user.email],
                      html_message=html)
        except Exception:
            # Still unsent: the bulk command tries again.
            logger.exception('Could not mail notification %s', notification.pk)
        else:
            mark_sent([notification.pk])


def mark_sent(notification_ids):
    if notification_ids:
        Notification.objects.filter(pk__in=notification_ids).update(sent=True, sent_at=timezone.now())
