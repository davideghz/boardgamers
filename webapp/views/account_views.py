from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils.translation import gettext_lazy as _, pgettext_lazy

from meta.views import Meta

from webapp.forms import UserProfileForm, UserNotificationPreferencesForm, GuestProfileForm, \
    MemberPersonalDataForm
from webapp.models import (
    GuestProfile, Member, Membership, Notification, Table,
)
from webapp.services import memberships as memberships_service
from webapp.services.appointments import paginate_appointments
from webapp.services.game_loans import loans_of, open_loans_of
from webapp.services.my_activities import my_activities
from webapp.services.viewer import get_viewer


@login_required
def index(request, template_name='accounts/account_index.html'):
    user = request.user
    viewer = get_viewer(request)
    upcoming = viewer.upcoming_participations
    loan_counts = loans_of(viewer.profile).aggregate(
        total=Count('pk'), open=Count('pk', filter=Q(returned_at__isnull=True)))

    return render(request, template_name, {
        'user': user,
        # Counters on the entries, and the entries only some users need
        'upcoming_activities_count': len(upcoming.table_ids) + len(upcoming.event_ids),
        'active_memberships_count': len(viewer.member_location_ids),
        'managed_locations_count': len(viewer.managed_location_ids),
        'has_loans': bool(loan_counts['total']),
        'open_loans_count': loan_counts['open'],
        'meta': Meta(
            title=_("My Account"),
            description=_("Manage your profile: view your activities, notifications and settings."),
        )
    })


@login_required
def events(request):
    """My events became a view of My activities, as My tables: the events the user runs or proposed."""
    return redirect(reverse('account-activities', query={'type': 'events', 'role': 'organizer'}))


@login_required
def edit_profile(request, template_name='accounts/account_edit_profile.html'):
    user = request.user
    form = UserProfileForm

    return render(request, template_name, {
        'user': user,
        'form': form,
        'meta': Meta(
            title=_("Edit Profile"),
            description=_("Edit your profile: update photo, bio and game preferences."),
        )
    })


@login_required
def locations(request, template_name='accounts/account_locations.html'):
    user = request.user
    user_profile = user.user_profile

    # Separate owned, full-manager, and staff locations
    owned_locations = user_profile.locations.all().order_by('name', 'pk')
    owned_ids = owned_locations.values_list('id', flat=True)
    managed_locations = user_profile.managed_locations.filter(
        manager_roles__user_profile=user_profile, manager_roles__is_full_manager=True,
    ).exclude(id__in=owned_ids).order_by('name', 'pk').distinct()
    staff_locations = user_profile.managed_locations.filter(
        manager_roles__user_profile=user_profile, manager_roles__is_full_manager=False,
    ).exclude(id__in=owned_ids).order_by('name', 'pk').distinct()

    return render(request, template_name, {
        'user': user,
        'owned_locations': owned_locations,
        'managed_locations': managed_locations,
        'staff_locations': staff_locations,
        'meta': Meta(
            title=_("My Locations"),
            description=_("Manage your locations: create new locations, edit their data and manage their activities."),
        )
    })


#: Returned loans per page of «I miei prestiti»
RETURNED_LOANS_PAGE = 20


@login_required
def loans(request):
    """The games the user borrowed as a member, from every location: those to return, the first due
    first, or the returned ones."""
    profile = request.user.user_profile
    returned = request.GET.get('status') == 'returned'
    context = {}
    if returned:
        paginator = Paginator(
            loans_of(profile).filter(returned_at__isnull=False).select_related('location', 'location_game__game')
            .defer('location_game__game__description').order_by('-returned_at', '-pk'), RETURNED_LOANS_PAGE)
        page_obj = paginator.get_page(request.GET.get('page'))
        context = {'paginator': paginator, 'page_obj': page_obj, 'is_paginated': page_obj.has_other_pages()}
    return render(request, 'accounts/account_loans.html', {
        **context,
        'loans': page_obj.object_list if returned else open_loans_of(profile),
        'status': 'returned' if returned else '',
        'statuses': {'': pgettext_lazy('loans', 'To return'), 'returned': pgettext_lazy('loans', 'Returned')},
        'meta': Meta(title=_('My loans'), description=_('The games you borrowed from your locations.')),
    })


@login_required
def tables(request):
    """My tables became a view of My activities (plan E5): the tables the user organizes."""
    query = {'type': 'tables', 'role': 'organizer'}
    if request.GET.get('tab') == 'past':
        query['tab'] = 'past'
    for key in ('q', 'location'):
        if request.GET.get(key):
            query[key] = request.GET[key]
    return redirect(reverse('account-activities', query=query))


@login_required
def activities(request):
    user = request.user
    activity_type = request.GET.get('type', 'all')
    if activity_type not in ('events', 'tables'):
        activity_type = 'all'
    past = request.GET.get('tab') == 'past'
    organizer = request.GET.get('role') == 'organizer'
    query = request.GET.get('q', '').replace('\x00', '').strip()[:200]
    venue = request.GET.get('location', '').replace('\x00', '').strip()[:144]
    sources, locations = my_activities(
        user, past=past, organizer=organizer, activity_type=activity_type, venue=venue, query=query)
    page, items = paginate_appointments(sources, request.GET.get('page'), newest_first=past)

    # The filters are chips that apply at once and show their own state (the ui-change skill:
    # a few filters are a row of chips, many go in Search's "Filters" dialog)
    params = request.GET.copy()
    params.pop('page', None)
    for key in ('q', 'location', 'role'):
        params.pop(key, None)
    locations = list(locations)
    return render(request, 'accounts/account_activities.html', {
        'activity_type': activity_type, 'tab': 'past' if past else 'upcoming', 'past': past, 'organizer': organizer,
        'items': items, 'page_obj': page, 'paginator': page.paginator, 'is_paginated': page.has_other_pages(),
        'q': query, 'selected_location': venue,
        'selected_location_name': next((location.name for location in locations if location.slug == venue), venue),
        'locations': locations,
        'location_options': [(location.slug, location.name) for location in locations],
        'reset_url': f'?{params.urlencode()}' if params else '?',
        'has_filters': bool(query or venue or organizer),
        'meta': Meta(title=_('My activities')),
    })


@login_required
def notifications(request, template_name='accounts/account_notifications.html'):
    user_profile = request.user.user_profile

    # Recupera tutte le notifiche dell'utente
    user_notifications = (Notification.objects.filter(Table.public_condition('table__'), recipient=user_profile)
                          .select_related('table', 'location', 'member', 'event', 'festival').order_by('-created_at'))

    # Aggiorna in blocco quelle non ancora lette
    user_notifications.filter(is_read=False).update(is_read=True)

    paginator = Paginator(user_notifications, 20)
    page_obj = paginator.get_page(request.GET.get('page'))

    return render(request, template_name, {
        'notifications': page_obj.object_list,
        'paginator': paginator,
        'page_obj': page_obj,
        'is_paginated': page_obj.has_other_pages(),
        'meta': Meta(
            title=_("Notifications"),
            description=_("View your notifications: new activities, comments, invitations and community updates."),
        )
    })


@login_required
def memberships(request, template_name='accounts/account_memberships.html'):
    user_profile = request.user.user_profile
    base_qs = Membership.objects.filter(
        member__user_profile=user_profile
    ).select_related('member__location').prefetch_related('member__location__membership_documents')

    active_memberships = base_qs.filter(
        status__in=[Membership.ACTIVE, Membership.PENDING]
    ).order_by('-start_date')
    past_memberships = base_qs.filter(
        status__in=[Membership.EXPIRED, Membership.REJECTED]
    ).order_by('-end_date')

    # Documents of each location, with the signed copy of the online ones.
    active_memberships = list(active_memberships.prefetch_related('signed_documents'))
    for membership in active_memberships:
        signed_by_document = {signed.document_id: signed for signed in membership.signed_documents.all()}
        membership.document_rows = [
            (document, signed_by_document.get(document.pk))
            for document in membership.member.location.membership_documents.all()
            if document.is_active
        ]

    return render(request, template_name, {
        'active_memberships': active_memberships,
        'past_memberships': past_memberships,
        'claimable_members': memberships_service.claimable_members(user_profile),
        'show_push_prompt': request.session.pop('prompt_push', False),
        'meta': Meta(
            title=_("My Memberships"),
            description=_("View your active and past memberships."),
        )
    })


@login_required
def member_data(request, member_uuid):
    """
    Let a member review and correct the personal data a location holds for
    them. Members are per-location, so this edits one location's record.
    """
    user_profile = request.user.user_profile
    member = get_object_or_404(Member, uuid=member_uuid, user_profile=user_profile)
    if not member.memberships.filter(status__in=[Membership.PENDING, Membership.ACTIVE]).exists():
        raise PermissionDenied(_("This membership is no longer editable."))

    if request.method == 'POST':
        form = MemberPersonalDataForm(request.POST, instance=member)
        if form.is_valid():
            form.save()
            messages.success(request, _("Your details have been updated."))
            return redirect('account-memberships')
    else:
        form = MemberPersonalDataForm(instance=member)

    return render(request, 'accounts/account_member_data.html', {
        'member': member,
        'location': member.location,
        'form': form,
        'meta': Meta(
            title=_("My details – %(name)s") % {'name': member.location.name},
        ),
    })


@login_required
def edit_notification_preferences(request):
    """The notification preferences: each switch saves the whole form in the background (`fetch`,
    answered 204), and without JavaScript the form's button does (a redirect back)."""
    profile = request.user.user_profile
    viewer = get_viewer(request)
    has_email = bool(request.user.email)
    form = UserNotificationPreferencesForm(
        request.POST if request.method == 'POST' else None, instance=profile, has_email=has_email,
        manages=bool(viewer.managed_location_ids or viewer.manages_festivals))
    in_background = request.headers.get('X-Requested-With') == 'fetch'

    if request.method == 'POST':
        if form.is_valid():
            form.save()
            if in_background:
                return HttpResponse(status=204)
            messages.success(request, _("Notification preferences updated"))
            return redirect('account-notifications-edit')
        if in_background:
            return JsonResponse({'errors': form.errors}, status=400)

    return render(request, 'accounts/account_notifications_preferences.html', {
        'form': form,
        'sections': form.sections(),
        'has_email': has_email,
        'follows_nothing': not viewer.followed_location_ids,
        'meta': Meta(
            title=_("Notification Preferences"),
            description=_("Configure your notification preferences: choose which updates to receive and how."),
        )
    })


@login_required
def guests(request, template_name='accounts/account_guests.html'):
    profile = request.user.user_profile
    guest_list = profile.guest_profiles.all()
    form = GuestProfileForm()
    return render(request, template_name, {
        'guests': guest_list,
        'form': form,
        'meta': Meta(title=_("My guests")),
    })


@login_required
def create_guest(request):
    if request.method == 'POST':
        form = GuestProfileForm(request.POST)
        if form.is_valid():
            guest = form.save(commit=False)
            guest.owner = request.user.user_profile
            guest.save()
            messages.success(request, _("Guest created."))
    return redirect('account-guests')


@login_required
def update_guest(request, guest_id):
    profile = request.user.user_profile
    guest = get_object_or_404(GuestProfile, id=guest_id, owner=profile)
    if request.method == 'POST':
        form = GuestProfileForm(request.POST, instance=guest)
        if form.is_valid():
            form.save()
            messages.success(request, _("Guest updated."))
        else:
            messages.error(request, _("Invalid name."), extra_tags='danger')
    return redirect('account-guests')


@login_required
def delete_guest(request, guest_id):
    profile = request.user.user_profile
    guest = get_object_or_404(GuestProfile, id=guest_id, owner=profile)
    if request.method == 'POST':
        active_count = guest.table_players.select_related('table').filter(
            table__status__in=[Table.OPEN, Table.ONGOING]
        ).count()
        if active_count > 0:
            messages.error(request, _("This guest is currently at an active table and cannot be deleted."), extra_tags='danger')
        else:
            guest.delete()
            messages.success(request, _("Guest deleted."))
    return redirect('account-guests')
