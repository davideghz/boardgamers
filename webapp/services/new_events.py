"""«Nuovo evento»: who follows a location hears about the events it organizes, hosts or sponsors and
the festivals it takes part in, once each (docs/notifications.md). The email and the push follow the
user's preferences (`notification_new_event`, `push_notification_new_event`)."""
from django.db import transaction

from webapp.models import LocationFollower, Notification, NotificationType
from webapp.services.notification_emails import deliver


def notify_new_event(event, by):
    """The event was just published by `by`: tell the followers of its locations, and of its
    organizer the festival it belongs to, if it is a public one."""
    location_ids = {event.organizer_location_id, event.venue_location_id,
                    *event.sponsor_locations.values_list('pk', flat=True)}
    already = Notification.objects.filter(notification_type=NotificationType.NEW_EVENT, event=event)
    _notify(location_ids, by, already, event=event, message=event.name,
            location_id=event.organizer_location_id or event.venue_location_id)
    if event.master_event_id and event.master_event.is_published:
        notify_new_festival(event.master_event, by, location_ids=[event.organizer_location_id])


def notify_new_festival(master, by, location_ids=None):
    """The festival was just published, or a location's initiative joined it once published: tell
    the followers of those locations (all its collaborators by default)."""
    if location_ids is None:
        from webapp.services.master_events import collaborators  # local import: avoid import cycles
        location_ids = collaborators(master).values_list('pk', flat=True)
    already = Notification.objects.filter(notification_type=NotificationType.NEW_EVENT, master_event=master,
                                          event__isnull=True)
    _notify(location_ids, by, already, master_event=master, message=master.name)


def _notify(location_ids, by, already, *, message, event=None, master_event=None, location_id=None):
    recipients = set(LocationFollower.objects.filter(location_id__in=set(location_ids) - {None})
                     .values_list('user_profile_id', flat=True))
    recipients -= set(already.values_list('recipient_id', flat=True)) | {by.pk}
    created = Notification.objects.bulk_create(
        Notification(recipient_id=recipient_id, notification_type=NotificationType.NEW_EVENT, message=message,
                     event=event, master_event=master_event, location_id=location_id)
        for recipient_id in sorted(recipients))
    ids = [notification.pk for notification in created]
    transaction.on_commit(lambda: deliver(ids))
