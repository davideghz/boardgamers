"""Cancelling an event or a festival, and restoring it (CancellableModel).

A cancelled one leaves the lists, the search, the program and the bookings, as a draft does, since
they all look for published ones; its tables, participants and days stay, so restoring it (back to
draft, to be published again) loses nothing. One cancelled after it was published keeps its page,
which says so to whoever opens the link. Its people hear it once each, in the app, by email and by
push, whatever their preferences: who attends a day still to come and who plays at a table still to
come. A festival's initiatives belong to their locations: cancelling it unlinks them, and their
managers hear it; cancelling one of them, the festival's managers hear it. Who cancels is not told.
"""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _, ngettext

from webapp.models import (
    Event, EventParticipant, Festival, FestivalDateParticipant, LocationPerm, Notification, NotificationType, Player,
)
from webapp.services.festivals import set_festival
from webapp.services.notification_emails import deliver

CANCELLABLE = (Event.DRAFT, Event.PUBLISHED)


def event_cancel_blocker(event):
    """Why the event can't be cancelled, or None."""
    if event.status == Event.BLOCKED:
        return _('An admin blocked this event.')
    if event.status not in CANCELLABLE:
        return _('This event is already cancelled.')
    if event.is_concluded():
        return _('This event has already taken place.')
    return None


def festival_cancel_blocker(festival):
    """Why the festival can't be cancelled, or None."""
    if festival.status == Event.BLOCKED:
        return _('An admin hid this festival.')
    if festival.status not in CANCELLABLE:
        return _('This festival is already cancelled.')
    if festival.is_concluded():
        return _('This festival has already taken place.')
    return None


def can_cancel_event(user, event):
    """Its managers, as for publishing it; a superuser too."""
    return user.is_authenticated and (user.is_superuser or event.is_manager(user.user_profile))


def can_cancel_festival(user, festival):
    """Only its owner, as for handing it over: the managers it added can't drop it."""
    return festival.is_owner(user)


def event_audience(event, today=None):
    """Who hears that the event is cancelled: who attends a day still to come (any registration on a
    legacy event, which has no days) and who plays at one of its tables still to come."""
    if not event.is_published:
        return set()
    today = today or timezone.localdate()
    participants = EventParticipant.objects.filter(event=event)
    if event.organizer_location_id:
        participants = participants.filter(selected_dates__event_date__date__gte=today)
    players = Player.objects.filter(table__event=event, table__date__gte=today, user_profile__isnull=False)
    return (set(participants.values_list('user_profile_id', flat=True))
            | set(players.values_list('user_profile_id', flat=True)))


def festival_audience(festival, today=None):
    """Who hears that the festival is cancelled: who attends one of its days still to come."""
    if not festival.is_published:
        return set()
    today = today or timezone.localdate()
    return set(FestivalDateParticipant.objects.filter(
        festival_date__festival=festival, festival_date__date__gte=today,
    ).values_list('user_profile_id', flat=True))


def _initiative_managers(event):
    location = event.organizer_location
    return {profile.pk for profile in location.managers_with_permission(LocationPerm.ACTIVITIES)}


def _festival_managers(event, user):
    """Who hears that one of the festival's initiatives is cancelled: its managers, its owner
    among them, but who cancels it."""
    festival = event.festival
    if festival is None:
        return set()
    return {festival.creator_id, *festival.managers.values_list('pk', flat=True)} - {None, user.user_profile.pk}


def _cancel(item, user):
    item.status_before_cancellation = item.status
    item.status = item.CANCELLED
    item.cancelled_at = timezone.now()
    item.cancelled_by = user.user_profile
    item.save(update_fields=['status', 'status_before_cancellation', 'cancelled_at', 'cancelled_by', 'updated_at'])


def _restore(item):
    item.status = Event.DRAFT
    item.status_before_cancellation = ''
    item.cancelled_at = item.cancelled_by = None
    item.save(update_fields=['status', 'status_before_cancellation', 'cancelled_at', 'cancelled_by', 'updated_at'])


def _notify(recipient_ids, notification_type, *, message, event=None, festival=None, location=None):
    # The name is the message: language-neutral, as the type's label is translated where it is shown
    created = Notification.objects.bulk_create(
        Notification(recipient_id=recipient_id, notification_type=notification_type, message=message,
                     event=event, festival=festival, location=location)
        for recipient_id in sorted(recipient_ids))
    ids = [notification.pk for notification in created]
    transaction.on_commit(lambda: deliver(ids))


@transaction.atomic
def cancel_event(event, user):
    """Cancel the event and tell its people, and its festival's managers when it is an initiative;
    returns how many were told. One who is both hears it once, as a manager."""
    event = Event.objects.select_for_update().get(pk=event.pk)
    if not can_cancel_event(user, event):
        raise PermissionDenied
    if blocker := event_cancel_blocker(event):
        raise ValidationError(blocker)
    # Read before the status changes: the days held by the tables go with it (signals.py)
    festival_managers = _festival_managers(event, user)
    audience = event_audience(event) - {user.user_profile.pk} - festival_managers
    event.festival_link_requests.all().delete()
    _cancel(event, user)
    _notify(audience, NotificationType.EVENT_CANCELLED, message=event.name, event=event,
            location=event.organizer_location)
    _notify(festival_managers, NotificationType.EVENT_CANCELLED, message=event.name, event=event,
            festival=event.festival, location=event.organizer_location)
    return len(audience | festival_managers)


@transaction.atomic
def restore_event(event, user):
    """Bring a cancelled event back as a draft, to be published again."""
    event = Event.objects.select_for_update().get(pk=event.pk)
    if not can_cancel_event(user, event):
        raise PermissionDenied
    if not event.is_cancelled:
        raise ValidationError(_('This event is not cancelled.'))
    _restore(event)
    return event


@transaction.atomic
def cancel_festival(festival, user):
    """Cancel the festival, unlink its initiatives and tell their managers and its people; returns
    how many were told."""
    festival = Festival.objects.select_for_update().get(pk=festival.pk)
    if not can_cancel_festival(user, festival):
        raise PermissionDenied
    if blocker := festival_cancel_blocker(festival):
        raise ValidationError(blocker)
    me = user.user_profile.pk
    audience = festival_audience(festival) - {me}
    initiatives = list(festival.events.select_related('organizer_location'))
    festival.link_requests.all().delete()
    for event in initiatives:
        set_festival(event, festival, user, unlink=True)
    _cancel(festival, user)
    _notify(audience, NotificationType.FESTIVAL_CANCELLED, message=festival.name, festival=festival)
    told = set(audience)
    for event in initiatives:
        managers = _initiative_managers(event) - {me}
        _notify(managers, NotificationType.FESTIVAL_CANCELLED, message=festival.name, festival=festival,
                event=event, location=event.organizer_location)
        told |= managers
    return len(told)


@transaction.atomic
def restore_festival(festival, user):
    """Bring a cancelled festival back as a draft; its former initiatives ask to join again."""
    festival = Festival.objects.select_for_update().get(pk=festival.pk)
    if not can_cancel_festival(user, festival):
        raise PermissionDenied
    if not festival.is_cancelled:
        raise ValidationError(_('This festival is not cancelled.'))
    _restore(festival)
    return festival


def event_cancel_summary(event, user):
    """What cancelling does, for its confirmation page: `user` is not told."""
    lines = []
    festival_managers = _festival_managers(event, user)
    told = len(event_audience(event) - {user.user_profile.pk} - festival_managers)
    if told:
        lines.append(ngettext(
            '%(n)s person attending or playing at a table still to come will be notified.',
            '%(n)s people attending or playing at a table still to come will be notified.', told) % {'n': told})
    if festival_managers:
        lines.append(_('The managers of the festival %(name)s will be notified.') % {'name': event.festival.name})
    if event.is_published:
        lines.append(_('Whoever opens its link will see that it was cancelled.'))
    lines.append(_('It disappears from the lists and the search, and its tables can no longer be booked.'))
    lines.append(_('You can restore it as a draft and publish it again.'))
    return lines


def festival_cancel_summary(festival, user):
    """What cancelling does, for its confirmation page: `user` is not told."""
    lines = []
    told = len(festival_audience(festival) - {user.user_profile.pk})
    if told:
        lines.append(ngettext('%(n)s person attending a day still to come will be notified.',
                              '%(n)s people attending a day still to come will be notified.', told) % {'n': told})
    initiative_count = festival.events.count()
    if initiative_count:
        lines.append(ngettext(
            '%(n)s initiative will be unlinked: it stays an event of its location, whose managers will be notified.',
            '%(n)s initiatives will be unlinked: they stay events of their locations, whose managers will be '
            'notified.', initiative_count) % {'n': initiative_count})
    if festival.is_published:
        lines.append(_('Whoever opens its link will see that it was cancelled.'))
    lines.append(_('You can restore it as a draft and publish it again; the initiatives will have to ask '
                   'to join again.'))
    return lines

