"""Cancelling an event or a festival from its management panel, restoring it, and the page a cancelled
one keeps for its visitors (services/cancellation.py)."""
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST
from meta.views import Meta

from webapp.models import Event, MasterEvent
from webapp.services.cancellation import (
    can_cancel_event, can_cancel_festival, cancel_event, cancel_festival, event_cancel_blocker,
    event_cancel_summary, festival_cancel_blocker, festival_cancel_summary, restore_event, restore_festival,
)


class Cancelled(Exception):
    """Raised by a public page of an event or a festival cancelled after it was published, for who
    doesn't manage it: `shows_cancelled` answers with the page saying so."""

    def __init__(self, item):
        super().__init__(item)
        self.item = item


def cancelled_response(request, item):
    """The page a cancelled event or festival keeps at its link: what it was and that it was
    cancelled, with no action. 410: search engines drop it, the people who had the link learn why."""
    is_festival = isinstance(item, MasterEvent)
    title = _('Festival cancelled') if is_festival else _('Event cancelled')
    response = render(request, 'events/cancelled.html', {
        'item': item, 'is_festival': is_festival, 'title': title,
        'organizer': None if is_festival else item.organizer_location,
        'meta': Meta(title=f'{title} – {item.name}'),
    }, status=410)
    add_never_cache_headers(response)
    return response


def shows_cancelled(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except Cancelled as cancelled:
            return cancelled_response(request, cancelled.item)
    return wrapped


def _confirm_page(request, item, *, title, lines, action_label, back_url):
    return render(request, 'events/cancel_confirm.html', {
        'item': item, 'title': title, 'lines': lines, 'action_label': action_label, 'back_url': back_url,
        'meta': Meta(title=f'{title} – {item.name}'),
    })


@login_required
@require_http_methods(['GET', 'POST'])
def event_cancel(request, slug):
    """«Annulla l'evento»: the confirmation with what it does, then the cancellation."""
    event = get_object_or_404(Event.objects.select_related('organizer_location'), slug=slug)
    if not can_cancel_event(request.user, event):
        raise PermissionDenied
    if blocker := event_cancel_blocker(event):
        messages.error(request, blocker, extra_tags='danger')
        return redirect('event-manage', slug=slug)
    if request.method == 'POST':
        try:
            cancel_event(event, request.user)
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages), extra_tags='danger')
        else:
            messages.success(request, _('The event was cancelled.'))
        return redirect('event-manage', slug=slug)
    return _confirm_page(request, event, title=_('Cancel the event?'), lines=event_cancel_summary(event, request.user),
                         action_label=_('Cancel the event'), back_url=reverse('event-manage', args=[slug]))


@login_required
@require_POST
def event_restore(request, slug):
    event = get_object_or_404(Event, slug=slug)
    try:
        restore_event(event, request.user)
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages), extra_tags='danger')
    else:
        messages.success(request, _('The event is a draft again: publish it when it is ready.'))
    return redirect('event-manage', slug=slug)


@login_required
@require_http_methods(['GET', 'POST'])
def festival_cancel(request, slug):
    """«Annulla la manifestazione», for its owner: the confirmation with what it does, then the
    cancellation."""
    master = get_object_or_404(MasterEvent, slug=slug)
    if not can_cancel_festival(request.user, master):
        raise PermissionDenied
    if blocker := festival_cancel_blocker(master):
        messages.error(request, blocker, extra_tags='danger')
        return redirect('master-event-manage', slug=slug)
    if request.method == 'POST':
        try:
            cancel_festival(master, request.user)
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages), extra_tags='danger')
        else:
            messages.success(request, _('The festival was cancelled.'))
        return redirect('master-event-manage', slug=slug)
    return _confirm_page(request, master, title=_('Cancel the festival?'), lines=festival_cancel_summary(master, request.user),
                         action_label=_('Cancel the festival'), back_url=reverse('master-event-manage', args=[slug]))


@login_required
@require_POST
def festival_restore(request, slug):
    master = get_object_or_404(MasterEvent, slug=slug)
    try:
        restore_festival(master, request.user)
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages), extra_tags='danger')
    else:
        messages.success(request, _('The festival is a draft again: publish it when it is ready.'))
    return redirect('master-event-manage', slug=slug)
