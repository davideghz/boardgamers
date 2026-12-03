import logging

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q, Subquery
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _

from webapp.models import (
    Event, Location, MasterEvent, MasterEventDate, MasterEventLinkRequest, Notification, NotificationType, Table,
)
from webapp.services.new_events import notify_new_festival

logger = logging.getLogger(__name__)

#: The decisions on a link request: the side that received it accepts or declines, the sender withdraws
ACCEPT, DECLINE, WITHDRAW = 'accept', 'decline', 'withdraw'


def linkable_events(user, master):
    """The events a manifestation's managers may link or invite."""
    events = Event.objects.filter(organizer_location__isnull=False, master_event__isnull=True)
    if user.is_superuser:
        return events.filter(status__in=[Event.DRAFT, Event.PUBLISHED])
    managed = Event.objects.managed_by(user.user_profile).filter(status__in=[Event.DRAFT, Event.PUBLISHED])
    if not master.is_published:
        return events.filter(pk__in=managed)
    return events.filter(Q(status=Event.PUBLISHED) | Q(pk__in=managed))


def linkable_masters(user, event):
    """The manifestations an event's managers may ask to join (or join at once, managing both): still
    to come, with every day of the event in their calendar."""
    if not event.organizer_location_id or event.master_event_id is not None or event.status not in (
            Event.DRAFT, Event.PUBLISHED):
        return MasterEvent.objects.none()
    if user.is_superuser:
        masters = MasterEvent.objects.filter(status__in=[Event.DRAFT, Event.PUBLISHED])
    else:
        masters = MasterEvent.objects.filter(
            Q(status=Event.PUBLISHED) | Q(status=Event.DRAFT, managers=user.user_profile),
        ).distinct()
    masters = masters.filter(Exists(MasterEventDate.objects.filter(
        master_event_id=OuterRef('pk'), date__gte=timezone.localdate())))
    event_dates = list(event.dates.values_list('date', flat=True))
    if event_dates:
        covered = (MasterEventDate.objects.filter(master_event_id=OuterRef('pk'), date__in=event_dates)
                   .order_by().values('master_event_id').annotate(n=Count('pk')).values('n'))
        masters = masters.annotate(covered_days=Subquery(covered)).filter(covered_days=len(set(event_dates)))
    return masters


def requestable_masters(user, event):
    """linkable_masters, less those the event already asked to join: what its panel offers."""
    return linkable_masters(user, event).exclude(
        link_requests__event=event, link_requests__initiated_by=MasterEventLinkRequest.EVENT,
    )


def _validate_event_dates_in_master(event, master, *, from_event=False):
    missing_dates = list(event.dates.exclude(date__in=master.dates.values('date')).values_list('date', flat=True))
    if missing_dates:
        dates_str = ', '.join(date_format(day) for day in missing_dates)
        if from_event:
            raise ValidationError(_('These event dates are not in the festival calendar: %(dates)s.') % {
                'dates': dates_str,
            })
        raise ValidationError(_('Add these dates to the festival calendar before linking the event: %(dates)s.') % {
            'dates': dates_str,
        })


def _manages(user, event, master):
    """Whether `user` manages the event and the manifestation (superusers manage both)."""
    manages_event = user.is_authenticated and (user.is_superuser or event.is_manager(user.user_profile))
    return master.can_manage(user), manages_event


def _link_locked(event, master, by):
    event.master_event = master
    event.save(update_fields=['master_event', 'updated_at'])
    event.master_link_requests.all().delete()
    if master.is_published and event.is_published:
        notify_new_festival(master, by, location_ids=[event.organizer_location_id])


def _lock(event, master):
    # EventDate.save uses the same lock order.
    return (Event.objects.select_for_update().get(pk=event.pk),
            MasterEvent.objects.select_for_update().get(pk=master.pk))


@transaction.atomic
def set_master(event, master, user, *, unlink=False):
    event, master = _lock(event, master)
    manages_master, manages_event = _manages(user, event, master)
    if unlink:
        # Either the manifestation's managers or the event's managers can unlink.
        if not (manages_master or manages_event):
            raise PermissionDenied
        if event.master_event_id != master.pk:
            raise ValidationError(_('The event is no longer linked to this festival.'))
        event.master_event = None
        event.save(update_fields=['master_event', 'updated_at'])
        return
    # Direct linking without a pending request requires managing both sides (or being a superuser).
    if not (manages_master and manages_event):
        raise PermissionDenied
    if not linkable_events(user, master).filter(pk=event.pk).exists():
        raise ValidationError(_('The event is no longer available to link.'))
    _validate_event_dates_in_master(event, master)
    _link_locked(event, master, user.user_profile)


@transaction.atomic
def request_or_link(event, master, user, *, initiated_by):
    """Link immediately when `user` manages both sides (or an opposite request already waits);
    otherwise record a pending invitation or request for the other side to accept, and tell them.
    Returns 'linked', 'requested' or 'already_requested'."""
    if initiated_by not in (MasterEventLinkRequest.MASTER, MasterEventLinkRequest.EVENT):
        raise ValueError(f'Unknown initiator: {initiated_by}')
    event, master = _lock(event, master)
    manages_master, manages_event = _manages(user, event, master)
    from_event = initiated_by == MasterEventLinkRequest.EVENT
    if not (manages_event if from_event else manages_master):
        raise PermissionDenied
    if not event.organizer_location_id:
        raise ValidationError(_('A linked event needs an organizing location.'))
    if event.master_event_id is not None:
        raise ValidationError(_('This event is already linked to a festival.'))
    if from_event:
        if event.status not in (Event.DRAFT, Event.PUBLISHED):
            raise ValidationError(_('The event is no longer available to link.'))
        if not master.is_published and not manages_master:
            raise ValidationError(_('This festival is not open for requests.'))
    elif not linkable_events(user, master).filter(pk=event.pk).exists():
        raise ValidationError(_('The event is no longer available to link.'))
    _validate_event_dates_in_master(event, master, from_event=from_event)

    existing = MasterEventLinkRequest.objects.select_for_update().filter(master_event=master, event=event).first()
    if (manages_master and manages_event) or (existing and existing.initiated_by != initiated_by):
        _link_locked(event, master, user.user_profile)
        if existing:
            _notify_on_commit(existing, accepted=True)
        return 'linked'
    if existing:
        return 'already_requested'
    link_request = MasterEventLinkRequest(master_event=master, event=event, initiated_by=initiated_by,
                                          created_by=user.user_profile)
    if not _still_to_come(event, master):
        raise ValidationError(_('An invitation or a request needs the event and the festival still to come.'))
    link_request.save()
    _notify_on_commit(link_request)
    return 'requested'


def _still_to_come(event, master):
    today = timezone.localdate()
    return (event.dates.filter(date__gte=today).exists()
            and MasterEventDate.objects.filter(master_event=master, date__gte=today).exists())


@transaction.atomic
def decide_link_request(link_request, user, action, *, side):
    """Answer a pending link request for `side` (the manifestation's managers, MASTER, or the event's,
    EVENT): accept or decline what the other side sent, withdraw what this side sent. Returns the
    message for the user; ValueError for an action that does not fit."""
    event, master = _lock(link_request.event, link_request.master_event)
    link_request = MasterEventLinkRequest.objects.select_for_update().filter(pk=link_request.pk).first()
    if link_request is None:
        raise ValidationError(_('This request is no longer pending.'))
    manages_master, manages_event = _manages(user, event, master)
    if not (manages_master if side == MasterEventLinkRequest.MASTER else manages_event):
        raise PermissionDenied
    received = link_request.initiated_by != side
    if action == ACCEPT and received:
        if not event.organizer_location_id or event.status == Event.BLOCKED:
            raise ValidationError(_('The event is no longer available to link.'))
        if not master.is_published and not (manages_master and manages_event):
            raise ValidationError(_('This festival is not published yet.'))
        _validate_event_dates_in_master(event, master, from_event=side == MasterEventLinkRequest.EVENT)
        _link_locked(event, master, user.user_profile)
        _notify_on_commit(link_request, accepted=True)
        return _('Event linked to the festival.')
    if action == DECLINE and received:
        link_request.delete()
        return _('Invitation declined.') if side == MasterEventLinkRequest.EVENT else _('Request declined.')
    if action == WITHDRAW and not received:
        link_request.delete()
        return _('Request withdrawn.') if side == MasterEventLinkRequest.EVENT else _('Invitation withdrawn.')
    raise ValueError(f'{action} does not fit a request sent by {link_request.initiated_by}')


def _notify_on_commit(link_request, *, accepted=False):
    """Tell the side that has to answer (or, `accepted`, the side that asked) once the change is saved."""
    transaction.on_commit(lambda: notify_link_request(link_request, accepted=accepted))


def notify_link_request(link_request, *, accepted=False):
    from webapp.emails import send_notification_master_link
    to_event_side = (link_request.initiated_by == MasterEventLinkRequest.MASTER) != accepted
    if to_event_side:
        location = link_request.event.organizer_location
        recipients = {profile.pk: profile for profile in location.managers.select_related('user')}
        if location.creator_id:
            recipients[location.creator_id] = location.creator
    else:
        recipients = {profile.pk: profile for profile in link_request.master_event.managers.select_related('user')}
    if link_request.created_by_id and not accepted:
        recipients.pop(link_request.created_by_id, None)
    if to_event_side:
        kind = Notification.LINK_REQUEST_ACCEPTED if accepted else Notification.LINK_INVITATION
    else:
        kind = Notification.LINK_INVITATION_ACCEPTED if accepted else Notification.LINK_REQUEST
    # In the app always; by email (sent at once: a few managers) when they want it
    Notification.objects.bulk_create(
        Notification(recipient=profile, notification_type=NotificationType.FESTIVAL_LINK, message=kind,
                     event=link_request.event, master_event=link_request.master_event,
                     location=link_request.event.organizer_location, sent=True)
        for profile in recipients.values())
    for profile in recipients.values():
        if not profile.notification_festival_links:
            continue
        try:
            send_notification_master_link(profile, link_request, accepted=accepted, to_event_side=to_event_side)
        except Exception:
            # The request is saved: a mail hiccup must not turn it into an error page.
            logger.exception('Could not notify %s of link request %s', profile.pk, link_request.pk)


def copy_venue_from_master(event, master):
    """Copy the manifestation's venue fields onto an event before saving it."""
    event.venue_location = master.venue_location
    if master.venue_location_id:
        event.venue_name = ''
        event.address = None
        event.city = None
        event.latitude = None
        event.longitude = None
    else:
        event.venue_name = master.venue_name or ''
        event.address = master.address or None
        event.city = master.city or None
        event.latitude = str(master.latitude) if master.latitude is not None else None
        event.longitude = str(master.longitude) if master.longitude is not None else None


def public_children(master):
    return master.events.filter(status=Event.PUBLISHED).select_related('organizer_location').order_by('name', 'pk')


def collaborators(master):
    """The locations that run its public events («In collaborazione con» on its page), by name."""
    return Location.objects.filter(
        organized_events__master_event=master, organized_events__status=Event.PUBLISHED,
    ).distinct().order_by('name', 'pk')


def public_program(master):
    return Table.objects.public().filter(event__master_event=master).select_related(
        'event__organizer_location',
    ).order_by('date', 'time', 'pk')
