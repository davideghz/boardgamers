import logging

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import BooleanField, Case, Count, Exists, OuterRef, Q, Subquery, Value, When
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _

from webapp.models import (
    Event, Location, LocationPerm, Festival, FestivalDate, FestivalLinkRequest, Notification, NotificationType, Table,
)
from webapp.services.new_events import notify_new_festival

logger = logging.getLogger(__name__)

#: The decisions on a link request: the side that received it accepts or declines, the sender withdraws
ACCEPT, DECLINE, WITHDRAW = 'accept', 'decline', 'withdraw'
#: The states in which an event can be linked to a festival: not blocked nor cancelled, whoever asks (a
#: superuser too) and whatever changed it (the admin's list does not go through cancel_event). A festival
#: an admin blocked stays open to its own managers, as a draft; a cancelled one to nobody.
LINKABLE_STATES = (Event.DRAFT, Event.PUBLISHED)


def linkable_events(user, festival):
    """The events a festival's managers may link or invite."""
    events = Event.objects.filter(organizer_location__isnull=False, festival__isnull=True)
    if user.is_superuser:
        return events.filter(status__in=LINKABLE_STATES)
    managed = Event.objects.managed_by(user.user_profile).filter(status__in=LINKABLE_STATES)
    if not festival.is_published:
        return events.filter(pk__in=managed)
    return events.filter(Q(status=Event.PUBLISHED) | Q(pk__in=managed))


def open_festivals(user, event):
    """The festivals an event's panel shows: still to come, published or a draft of the user's,
    whatever their calendar. linkable_festivals keeps those that can take the event."""
    if not event.organizer_location_id or event.festival_id is not None or event.status not in LINKABLE_STATES:
        return Festival.objects.none()
    if user.is_superuser:
        festivals = Festival.objects.filter(status__in=LINKABLE_STATES)
    else:
        festivals = Festival.objects.filter(
            Q(status=Event.PUBLISHED) | Q(status=Event.DRAFT, managers=user.user_profile),
        ).distinct()
    return festivals.filter(Exists(FestivalDate.objects.filter(
        festival_id=OuterRef('pk'), date__gte=timezone.localdate())))


def with_event_fit(festivals, event):
    """Annotates `fits`: every day of the event is in the festival's calendar (an undated event fits all)."""
    event_dates = set(event.dates.values_list('date', flat=True))
    if not event_dates:
        return festivals.annotate(fits=Value(True))
    covered = (FestivalDate.objects.filter(festival_id=OuterRef('pk'), date__in=event_dates)
               .order_by().values('festival_id').annotate(n=Count('pk')).values('n'))
    return festivals.annotate(covered_days=Subquery(covered)).annotate(fits=Case(
        When(covered_days=len(event_dates), then=Value(True)), default=Value(False), output_field=BooleanField()))


def linkable_festivals(user, event):
    """The festivals an event's managers may ask to join (or join at once, managing both): still
    to come, with every day of the event in their calendar."""
    return with_event_fit(open_festivals(user, event), event).filter(fits=True)


def unrequested(festivals, event):
    """`festivals` less those the event already asked to join: what its panel offers."""
    return festivals.exclude(
        link_requests__event=event, link_requests__initiated_by=FestivalLinkRequest.EVENT,
    )


def days_off_calendar(event_dates, festival_dates):
    """The note of a festival and an event that don't fit: the event's days not in the festival's
    calendar, short («12 ott, 13 ott»)."""
    missing = sorted(set(event_dates) - set(festival_dates))
    if not missing:
        return ''
    return _('Days not in the calendar: %(dates)s') % {
        'dates': ', '.join(date_format(day, 'j b') for day in missing)}


def _validate_event_dates_in_festival(event, festival, *, from_event=False):
    missing_dates = list(event.dates.exclude(date__in=festival.dates.values('date')).values_list('date', flat=True))
    if missing_dates:
        dates_str = ', '.join(date_format(day) for day in missing_dates)
        if from_event:
            raise ValidationError(_('These event dates are not in the festival calendar: %(dates)s.') % {
                'dates': dates_str,
            })
        raise ValidationError(_('Add these dates to the festival calendar before linking the event: %(dates)s.') % {
            'dates': dates_str,
        })


def _manages(user, event, festival):
    """Whether `user` manages the event and the festival (superusers manage both)."""
    manages_event = user.is_authenticated and (user.is_superuser or event.is_manager(user.user_profile))
    return festival.can_manage(user), manages_event


def _link_locked(event, festival, by):
    event.festival = festival
    event.save(update_fields=['festival', 'updated_at'])
    event.festival_link_requests.all().delete()
    if festival.is_published and event.is_published:
        notify_new_festival(festival, by, location_ids=[event.organizer_location_id])


def _lock(event, festival):
    # EventDate.save uses the same lock order.
    return (Event.objects.select_for_update().get(pk=event.pk),
            Festival.objects.select_for_update().get(pk=festival.pk))


@transaction.atomic
def set_festival(event, festival, user, *, unlink=False):
    event, festival = _lock(event, festival)
    manages_festival, manages_event = _manages(user, event, festival)
    if unlink:
        # Either the festival's managers or the event's managers can unlink.
        if not (manages_festival or manages_event):
            raise PermissionDenied
        if event.festival_id != festival.pk:
            raise ValidationError(_('The event is no longer linked to this festival.'))
        event.festival = None
        event.save(update_fields=['festival', 'updated_at'])
        return
    # Direct linking without a pending request requires managing both sides (or being a superuser).
    if not (manages_festival and manages_event):
        raise PermissionDenied
    if not linkable_events(user, festival).filter(pk=event.pk).exists():
        raise ValidationError(_('The event is no longer available to link.'))
    _validate_event_dates_in_festival(event, festival)
    _link_locked(event, festival, user.user_profile)


@transaction.atomic
def request_or_link(event, festival, user, *, initiated_by):
    """Link immediately when `user` manages both sides (or an opposite request already waits);
    otherwise record a pending invitation or request for the other side to accept, and tell them.
    Returns 'linked', 'requested' or 'already_requested'."""
    if initiated_by not in (FestivalLinkRequest.FESTIVAL, FestivalLinkRequest.EVENT):
        raise ValueError(f'Unknown initiator: {initiated_by}')
    event, festival = _lock(event, festival)
    manages_festival, manages_event = _manages(user, event, festival)
    from_event = initiated_by == FestivalLinkRequest.EVENT
    if not (manages_event if from_event else manages_festival):
        raise PermissionDenied
    if not event.organizer_location_id:
        raise ValidationError(_('A linked event needs an organizing location.'))
    if event.festival_id is not None:
        raise ValidationError(_('This event is already linked to a festival.'))
    if festival.status == Event.CANCELLED:
        raise ValidationError(_('This festival is not open for requests.'))
    if from_event:
        if event.status not in LINKABLE_STATES:
            raise ValidationError(_('The event is no longer available to link.'))
        if not festival.is_published and not manages_festival:
            raise ValidationError(_('This festival is not open for requests.'))
    elif not linkable_events(user, festival).filter(pk=event.pk).exists():
        raise ValidationError(_('The event is no longer available to link.'))
    _validate_event_dates_in_festival(event, festival, from_event=from_event)

    existing = FestivalLinkRequest.objects.select_for_update().filter(festival=festival, event=event).first()
    if (manages_festival and manages_event) or (existing and existing.initiated_by != initiated_by):
        _link_locked(event, festival, user.user_profile)
        if existing:
            _notify_on_commit(existing, accepted=True)
        return 'linked'
    if existing:
        return 'already_requested'
    link_request = FestivalLinkRequest(festival=festival, event=event, initiated_by=initiated_by,
                                          created_by=user.user_profile)
    if not _still_to_come(event, festival):
        raise ValidationError(_('An invitation or a request needs the event and the festival still to come.'))
    link_request.save()
    _notify_on_commit(link_request)
    return 'requested'


def _still_to_come(event, festival):
    today = timezone.localdate()
    return (event.dates.filter(date__gte=today).exists()
            and FestivalDate.objects.filter(festival=festival, date__gte=today).exists())


@transaction.atomic
def decide_link_request(link_request, user, action, *, side):
    """Answer a pending link request for `side` (the festival's managers, FESTIVAL, or the event's,
    EVENT): accept or decline what the other side sent, withdraw what this side sent. Returns the
    message for the user; ValueError for an action that does not fit."""
    event, festival = _lock(link_request.event, link_request.festival)
    link_request = FestivalLinkRequest.objects.select_for_update().filter(pk=link_request.pk).first()
    if link_request is None:
        raise ValidationError(_('This request is no longer pending.'))
    manages_festival, manages_event = _manages(user, event, festival)
    if not (manages_festival if side == FestivalLinkRequest.FESTIVAL else manages_event):
        raise PermissionDenied
    received = link_request.initiated_by != side
    if action == ACCEPT and received:
        if not event.organizer_location_id or event.status not in LINKABLE_STATES:
            raise ValidationError(_('The event is no longer available to link.'))
        if festival.status == Event.CANCELLED:
            raise ValidationError(_('This festival is not open for requests.'))
        if not festival.is_published and not (manages_festival and manages_event):
            raise ValidationError(_('This festival is not published yet.'))
        _validate_event_dates_in_festival(event, festival, from_event=side == FestivalLinkRequest.EVENT)
        _link_locked(event, festival, user.user_profile)
        _notify_on_commit(link_request, accepted=True)
        return _('Event linked to the festival.')
    if action == DECLINE and received:
        link_request.delete()
        return _('Invitation declined.') if side == FestivalLinkRequest.EVENT else _('Request declined.')
    if action == WITHDRAW and not received:
        link_request.delete()
        return _('Request withdrawn.') if side == FestivalLinkRequest.EVENT else _('Invitation withdrawn.')
    raise ValueError(f'{action} does not fit a request sent by {link_request.initiated_by}')


def _notify_on_commit(link_request, *, accepted=False):
    """Tell the side that has to answer (or, `accepted`, the side that asked) once the change is saved."""
    transaction.on_commit(lambda: notify_link_request(link_request, accepted=accepted))


def notify_link_request(link_request, *, accepted=False):
    from webapp.emails import send_notification_festival_link
    to_event_side = (link_request.initiated_by == FestivalLinkRequest.FESTIVAL) != accepted
    if to_event_side:
        location = link_request.event.organizer_location
        exclude_id = link_request.created_by_id if not accepted else None
        recipients = {
            profile.pk: profile
            for profile in location.managers_with_permission(LocationPerm.ACTIVITIES, exclude_id=exclude_id)
        }
    else:
        recipients = {profile.pk: profile for profile in link_request.festival.managers.select_related('user')}
        if link_request.created_by_id and not accepted:
            recipients.pop(link_request.created_by_id, None)
    if to_event_side:
        kind = Notification.LINK_REQUEST_ACCEPTED if accepted else Notification.LINK_INVITATION
    else:
        kind = Notification.LINK_INVITATION_ACCEPTED if accepted else Notification.LINK_REQUEST
    # In the app always; by email (sent at once: a few managers) when they want it
    Notification.objects.bulk_create(
        Notification(recipient=profile, notification_type=NotificationType.FESTIVAL_LINK, message=kind,
                     event=link_request.event, festival=link_request.festival,
                     location=link_request.event.organizer_location, sent=True)
        for profile in recipients.values())
    for profile in recipients.values():
        if not profile.notification_festival_links:
            continue
        try:
            send_notification_festival_link(profile, link_request, accepted=accepted, to_event_side=to_event_side)
        except Exception:
            # The request is saved: a mail hiccup must not turn it into an error page.
            logger.exception('Could not notify %s of link request %s', profile.pk, link_request.pk)


def copy_venue_from_festival(event, festival):
    """Copy the festival's venue fields onto an event before saving it."""
    event.venue_location = festival.venue_location
    if festival.venue_location_id:
        event.venue_name = ''
        event.address = None
        event.city = None
        event.latitude = None
        event.longitude = None
    else:
        event.venue_name = festival.venue_name or ''
        event.address = festival.address or None
        event.city = festival.city or None
        event.latitude = str(festival.latitude) if festival.latitude is not None else None
        event.longitude = str(festival.longitude) if festival.longitude is not None else None


def public_children(festival):
    return festival.events.filter(status=Event.PUBLISHED).select_related('organizer_location').order_by('name', 'pk')


def collaborators(festival):
    """The locations that run its public events («In collaborazione con» on its page), by name."""
    return Location.objects.filter(
        organized_events__festival=festival, organized_events__status=Event.PUBLISHED,
    ).distinct().order_by('name', 'pk')


def public_program(festival):
    return Table.objects.public().filter(event__festival=festival).select_related(
        'event__organizer_location',
    ).order_by('date', 'time', 'pk')
