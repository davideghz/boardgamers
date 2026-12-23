import json
import logging
import uuid
from collections import defaultdict
from datetime import date, timedelta

from django.contrib import messages
from django.contrib.gis.geos import Point
from django.contrib.gis.db.models.functions import Distance as DbDistance
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Exists, Prefetch, Q, Count, OuterRef, Max, Subquery, Value
from django.db.models.deletion import RestrictedError
from django.db.models.functions import Coalesce, Concat
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.formats import date_format
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext, ngettext, gettext_lazy as _, pgettext_lazy
from django.views import generic, View
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.views.generic import DetailView, CreateView

from meta.views import Meta

from webapp.forms import LocationForm, LocationManageDataForm, AddLocationManagerForm, TransferOwnershipForm, MemberForm, ApproveMembershipForm, \
    MembershipRequestForm, MembershipEditForm, MembershipDocumentForm, LocationGameForm, LocationPermissionsForm, \
    PhysicalTableForm, LocationGameTagForm, LocationGameWithdrawalForm, BGGCollectionImportForm, AddLocationNetworkForm, \
    LocationNetworkForm, LocationGamesCSVImportForm, LocationLibrarySettingsForm, \
    LocationMembersSettingsForm, LocationMembersCSVUploadForm, LocationMembersCSVConfirmForm
from webapp.messages import MSG_VERIFY_EMAIL_BEFORE_PROCEEDING
from webapp.models import Location, LocationManager, LocationPerm, Table, UserProfile, Comment, Game, LocationFollower, Member, Membership, \
    MembershipDocument, LocationGame, LocationGameTag, TelegramGroupConfig, Player, Event, \
    PhysicalTable, LocationNetwork, Network, GuestProfile, ResultMode, FestivalLinkRequest
from webapp.services.bgg import BGGCollectionError, fetch_bgg_collection, import_games_from_bgg, normalize_bgg_id
from webapp.services import csv_export, game_loans, member_documents, members_csv, memberships as memberships_service
from webapp.services.appointments import ACTIVITY_CARDS, by_day, events_at, past_events
from webapp.services.event_attendance import day_attendance
from webapp.services.event_games import location_entries, location_library, location_library_preview
from webapp.services.manager_todo import manager_todo
from webapp.services.viewer import MANAGER, STAFF, get_viewer
from webapp.services.station_conflicts import station_conflict_ids
from webapp.services.tables import reopen_location_leaderboards
from webapp.views.auth_views import get_login_url, get_next_url, get_verify_code_url
from webapp.views.event_views import (
    LIBRARY_MANAGE_PAGE, answer_link_request, library_context, library_list_query, upcoming_events_queryset,
)
from webapp.views.ordered_items import (
    AREAS, STATIONS, OrderedItemDeleteView, OrderedItemsReorderView, OrderedItemsView, reorder,
)
from webapp.views.permissions import require_location_permission
from webapp.views.table_views import warn_station_conflict

logger = logging.getLogger(__name__)


def _public_affiliations():
    return LocationNetwork.objects.filter(network__is_active=True).select_related('network')


def _location_map_data(locations):
    markers = []
    for location in locations:
        try:
            lat, lng = float(location.latitude), float(location.longitude)
        except (TypeError, ValueError):
            continue
        if -90 <= lat <= 90 and -180 <= lng <= 180:
            markers.append({
                'name': location.name,
                'lat': lat,
                'lng': lng,
                'url': reverse('location-detail', args=[location.slug]),
                'affiliations': [a.display_name for a in getattr(location, 'public_affiliations', ())],
            })
    return markers


#: Where "Near me" measures from when the user picked "Where I am now": rounded to about a
#: kilometre, and kept in the session, never in the URL (links get shared and logged).
NEAR_SESSION_KEY = 'locations_near_point'
#: The params of the locations list kept across its filters.
INDEX_PARAMS = ('q', 'network', 'view')


def _session_point(request):
    try:
        lat, lng = request.session.get(NEAR_SESSION_KEY) or (None, None)
        return Point(float(lng), float(lat), srid=4326)
    except (TypeError, ValueError):
        return None


@require_POST
def locations_near_view(request):
    """Keep the browser's position for "Near me", then show the locations nearest to it."""
    try:
        lat, lng = float(request.POST['lat']), float(request.POST['lng'])
    except (KeyError, ValueError):
        return redirect('locations-index')
    query = {key: request.POST[key] for key in INDEX_PARAMS if request.POST.get(key)}
    if -90 <= lat <= 90 and -180 <= lng <= 180:
        request.session[NEAR_SESSION_KEY] = [round(lat, 2), round(lng, 2)]
        query['near'] = 'here'
    return redirect(reverse('locations-index', query=query))


def index_view(request, template_name="locations/location_index.html"):
    if request.GET.get('new_table'):
        return redirect('table-new')  # the old "New table" entry point (plan F2)
    user_location = None
    followed_location_ids = set()
    networks = list(Network.objects.filter(is_active=True).only('name', 'slug', 'logo', 'website'))
    network_slug = request.GET.get('network', '')
    selected_network = next((network for network in networks if network.slug == network_slug), None)
    network_unavailable = bool(network_slug and not selected_network)
    query = request.GET.get('q', '').replace('\x00', '').strip()[:100]
    nearby_locations = Location.objects.all()
    if query:
        nearby_locations = nearby_locations.filter(Q(name__icontains=query) | Q(city__icontains=query))
    if selected_network:
        # A network can be archived after the filter options have been loaded.
        nearby_locations = nearby_locations.filter(
            network_affiliations__network=selected_network, network_affiliations__network__is_active=True,
        )
    elif network_unavailable:
        nearby_locations = nearby_locations.none()

    viewer = get_viewer(request)
    # "Your locations", as on the home: every location the user has a tie with, with the role
    my_locations = viewer.my_locations if not network_slug and not query else []
    if request.user.is_authenticated:
        followed_location_ids = viewer.followed_location_ids
        try:
            profile = UserProfile.objects.only('latitude', 'longitude', 'point').filter(user=request.user).first()
            if profile and profile.latitude and profile.longitude:
                user_location = Point(float(profile.longitude), float(profile.latitude), srid=4326)
        except (TypeError, ValueError):
            pass

    # "Near": the user's address, where the browser says they are now, or anywhere (by name).
    # By default the address, else the position picked earlier in this session.
    origins = {'address': user_location, 'here': _session_point(request)}
    near = request.GET.get('near')
    if near != 'anywhere' and not origins.get(near):
        near = 'address' if origins['address'] else 'here' if origins['here'] else 'anywhere'
    origin = origins.get(near)
    if origin:
        nearby_locations = nearby_locations.annotate(distance=DbDistance('point', origin)).order_by('distance', 'pk')
    else:
        nearby_locations = nearby_locations.order_by('name', 'pk')

    if networks:
        affiliations = Prefetch('network_affiliations', queryset=_public_affiliations(), to_attr='public_affiliations')
        nearby_locations = nearby_locations.prefetch_related(affiliations)

    map_selected = request.GET.get('view') == 'map'
    map_locations = _location_map_data(nearby_locations)
    kept = {key: request.GET[key] for key in ('view', 'near') if request.GET.get(key)}

    context = {
        'nearby_locations': nearby_locations,
        'near': near,
        'near_address': user_location and (request.user.user_profile.city or request.user.user_profile.address),
        'my_locations': my_locations,
        'followed_location_ids': followed_location_ids,
        'networks': networks,
        'selected_network': selected_network,
        'network_unavailable': network_unavailable,
        'q': query,
        # The filters are chips that apply at once and show their own state; "Clear all" keeps
        # the view and where "near" measures from
        'has_filters': bool(query or network_slug),
        'reset_url': reverse('locations-index', query=kept),
        'map_locations': map_locations,
        'map_selected': map_selected,
        'meta': Meta(
            title=(selected_network.name
                   if selected_network else _("Game Locations")),
            description=_("Discover all board game locations near you. Find the perfect place for your next game!"),
        )
    }

    return render(request, template_name, context)


def _membership_for_card(viewer, location, relation):
    """The membership the location page shows the user: the one in force, else the pending
    request, else the latest (expired or rejected). None for managers and visitors."""
    if relation in ('manager', 'anonymous') or viewer.sees_as_visitor or not location.enable_membership:
        return None
    memberships = list(Membership.objects.filter(
        member__location=location, member__user_profile=viewer.profile).order_by('-created_at')[:5])
    for wanted in (('active', 'expiring'), ('pending',)):
        found = next((membership for membership in memberships if membership.state() in wanted), None)
        if found:
            return found
    return memberships[0] if memberships else None


class LocationDetailView(DetailView):
    model = Location
    template_name = 'locations/location_detail.html'
    slug_field = 'slug'
    slug_url_kwarg = 'slug'

    def get_context_data(self, **kwargs):
        today = timezone.localdate()
        location = self.object

        # The viewer's ties and permissions here, from the request's cached facts
        viewer = get_viewer(self.request)
        relation = viewer.relation(location)
        followers_count = location.followers.count()
        is_following = location.pk in viewer.followed_location_ids
        if viewer.sees_as_visitor:
            # A manager previewing the page: show what a signed-in visitor would be offered
            # (the actions themselves still check the real permissions).
            def visitor_access(permission):
                return Location.decide_access(permission, signed_in=True, is_manager=False, membership=None,
                                              is_superuser=False)
            table_creation = visitor_access(location.table_creation_permission)
            table_join = visitor_access(location.table_join_permission)
            event_creation = visitor_access(location.event_creation_permission)
            event_join = visitor_access(location.event_join_permission)
        else:
            table_creation = viewer.table_creation_access(location)
            table_join = viewer.table_join_access(location)
            event_creation = viewer.event_creation_access(location)
            event_join = viewer.event_join_access(location)

        # Prefetching per ottimizzare le query
        comments_prefetch = Prefetch('comments', queryset=Comment.objects.select_related('author', 'author__user'))
        players_prefetch = Prefetch('player_set', queryset=Player.objects.select_related('user_profile__user', 'guest_profile'))
        games_prefetch = Prefetch('game', queryset=Game.objects.all())

        # Query per i tavoli futuri di questa location
        future_tables = Table.objects.filter(
            location=location,
            date__gte=today,
            event__isnull=True
        ).select_related('author', 'author__user', 'location', 'play_area', 'physical_table').prefetch_related(
            comments_prefetch, players_prefetch, games_prefetch
        ).order_by('date', 'time')

        # Query per i tavoli passati di questa location
        past_tables = Table.objects.filter(
            location=location,
            date__lt=today,
            event__isnull=True
        ).select_related('author', 'author__user', 'location', 'play_area', 'physical_table').prefetch_related(
            comments_prefetch, players_prefetch, games_prefetch
        ).order_by('-date', '-time')

        popular_games = []
        if location.show_most_played_games:
            popular_games = _played_games(location, today)[:10]

            winners = _top_winners(location, popular_games, today)
            for game in popular_games:
                game.top_winners = winners.get(game.pk, [])

        # Query per i giocatori con numero di partite e posizioni
        player_stats = []
        if location.show_top_gamers:
            player_stats = UserProfile.objects.filter(
                Q(joined_tables__location=location)
            ).annotate(
                play_count=Count('joined_tables', distinct=True),
                first_place=Count('joined_tables', filter=Q(player__position=1), distinct=True),
                second_place=Count('joined_tables', filter=Q(player__position=2), distinct=True),
                third_place=Count('joined_tables', filter=Q(player__position=3), distinct=True)
            ).order_by('-first_place', '-second_place', '-third_place', '-play_count')[:15]

        # Inserisco i dati nel contesto
        context = super().get_context_data(**kwargs)
        context['affiliations'] = _public_affiliations().filter(location=location)
        if location.show_stats:
            # «Attività»: its tables and the published events it organizes, hosts or sponsors; the
            # past and the upcoming tables in one query, so the events' count adds none
            table_counts = Table.objects.filter(location=location, event__isnull=True).aggregate(
                past=Count('pk', filter=Q(date__lt=today)), future=Count('pk', filter=Q(date__gte=today)))
            context['past_tables_count'] = table_counts['past']
            context['future_tables_count'] = table_counts['future']
            events_count = events_at([location.pk]).filter(status=Event.PUBLISHED).distinct().count()
            context['activities_count'] = table_counts['past'] + table_counts['future'] + events_count
            context['total_gamers_count'] = UserProfile.objects.filter(
                Q(joined_tables__location=location) | Q(created_tables__location=location)
            ).distinct().count()
        context['popular_games'] = popular_games
        # «Ludoteca», as on an event's page (events/_event_library.html): its first games, or why
        # there are none for its managers
        library_games, library_total, library_hint = [], 0, None
        if game_loans.can_view_game_library(location, is_member=table_creation.is_active_member):
            library_games, library_total = location_library_preview(location)
        if viewer.has_location_permission(location, LocationPerm.LIBRARY) and not library_games:
            library_hint = 'private' if location.location_games.filter(is_archived=False).exists() else 'empty'
        context.update({
            'library_games': library_games,
            'library_total': library_total,
            'library_hint': library_hint,
            'library_id': 'location-library',
            'library_url': reverse('location-games', args=[location.slug]),
            'library_manage_url': reverse('location-manage-games', args=[location.slug]),
            'game_query': f"?{urlencode({'from_location': location.slug})}",
        })
        can_manage_location = relation in (MANAGER, STAFF)
        context['player_stats'] = player_stats
        context['is_following'] = is_following
        context['is_manager'] = table_creation.is_manager
        context['can_manage_location'] = can_manage_location
        context['can_edit_location_info'] = (
            can_manage_location and viewer.has_location_permission(location, LocationPerm.INFO)
        )
        context['show_membership_actions'] = relation != MANAGER
        context['followers_count'] = followers_count
        context['has_pending_membership'] = table_creation.membership_pending
        context['is_active_member'] = table_creation.is_active_member
        context['table_creation'] = table_creation
        context['table_join'] = table_join
        context['relation'] = relation
        context['sees_as_visitor'] = viewer.sees_as_visitor
        context['membership'] = _membership_for_card(viewer, location, relation)
        scopes = viewer.location_scopes(location)
        context['location_todo'] = (
            manager_todo({location.pk: scopes}) if relation in (MANAGER, STAFF) and scopes else []
        )
        context['joined_table_ids'] = viewer.upcoming_table_ids
        context['create_table_url'] = reverse(
            'location-calendar' if location.enable_calendar else 'location-table-create', args=[location.slug])
        # «Attività»: the location's tables and the events it organizes, hosts or sponsors, by day, as
        # on the home; ACTIVITY_CARDS each way, the search has the rest
        location_events = upcoming_events_queryset().filter(pk__in=events_at([location.pk]).values('pk'))
        upcoming_events = list(location_events[:ACTIVITY_CARDS])
        if relation != MANAGER and not context['membership']:  # who gets the «In breve» chips
            context['upcoming_activities_count'] = future_tables.count() + location_events.count()
        ended_events = past_events([location.pk], limit=ACTIVITY_CARDS)
        context['upcoming_appointments'] = by_day(
            future_tables[:ACTIVITY_CARDS], upcoming_events, today)[:ACTIVITY_CARDS]
        context['past_appointments'] = by_day(
            past_tables[:ACTIVITY_CARDS], ended_events, today, past=True)[:ACTIVITY_CARDS]
        context['event_creation'] = event_creation
        context['event_join'] = event_join
        context['needs_membership_to_participate'] = (
            table_creation.needs_membership or table_join.needs_membership or event_join.needs_membership
        )
        claimable = (
            memberships_service.claimable_members(viewer.profile, location=location)
            if viewer.is_authenticated and relation != MANAGER and not viewer.sees_as_visitor and not context['membership']
            else []
        )
        context['claimable_member'] = claimable[0] if claimable else None
        context['member_to_name_after'] = (
            None if viewer.sees_as_visitor else memberships_service.member_to_name_after(viewer.profile, location))
        context['show_push_prompt'] = (
            self.request.session.pop('prompt_push', False) if viewer.is_authenticated else False
        )
        context['day_attendance'] = day_attendance([*upcoming_events, *ended_events])
        context['today'] = today
        context['meta'] = location.as_meta(self.request)
        context['location_jsonld'] = json.dumps(
            location.structured_data(self.request), ensure_ascii=False)

        return context


class LocationCreateView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    model = Location
    form_class = LocationForm
    template_name = 'locations/location_add_or_edit.html'
    success_message = _("Location was created successfully")

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not (
            request.user.user_profile.is_email_verified or request.user.is_superuser
        ):
            messages.warning(request, MSG_VERIFY_EMAIL_BEFORE_PROCEEDING)
            return redirect(get_verify_code_url(request.get_full_path()))
        return super().dispatch(request, *args, **kwargs)

    def get_form_class(self):
        return LocationForm

    def form_valid(self, form):
        form.instance.creator = self.request.user.user_profile
        response = super(LocationCreateView, self).form_valid(form)
        # with transaction.atomic():
        #     self.object.players.add(self.request.user.user_profile)
        return response

    def get_success_url(self):
        return reverse("location-detail", kwargs={'slug': self.object.slug})


class LocationUpdateView(LoginRequiredMixin, SuccessMessageMixin, generic.UpdateView):
    model = Location
    form_class = LocationForm
    template_name = 'locations/location_add_or_edit.html'
    success_message = _("Location was updated successfully")

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return super().dispatch(request, *args, **kwargs)
        location = self.get_object()
        require_location_permission(request, location, LocationPerm.INFO, "You don't have permission to edit this location.")
        return super().dispatch(request, *args, **kwargs)

    def get_form_class(self):
        return LocationForm

    # No form_valid override: the form has no `creator` field, so the owner is
    # preserved by simply saving the instance.

    def get_success_url(self):
        return reverse("account-locations")


class LocationManageIndexView(LoginRequiredMixin, generic.DetailView):
    """Landing page for location management with navigation to sub-sections"""
    model = Location
    template_name = 'locations/location_manage_index.html'
    slug_field = 'slug'
    slug_url_kwarg = 'slug'

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        if not request.user.is_authenticated:
            return response

        location = self.get_object()
        user_profile = request.user.user_profile
        if not location.has_any_management_access(user_profile):
            raise PermissionDenied("You don't have permission to manage this location.")
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        location = self.get_object()
        scopes = location.scopes_for(self.request.user.user_profile)
        context['is_owner'] = location.creator == self.request.user.user_profile
        context['scopes'] = scopes
        context['can_admin'] = LocationPerm.ADMIN in scopes
        context['can_members'] = LocationPerm.MEMBERS in scopes
        context['can_library'] = LocationPerm.LIBRARY in scopes
        context['can_activities'] = LocationPerm.ACTIVITIES in scopes
        context['can_info'] = LocationPerm.INFO in scopes
        context['todo'] = manager_todo({location.pk: scopes})  # on top of the panel (plan G1)
        # The library's tile says what is in it (only query when the viewer can manage the library)
        if LocationPerm.LIBRARY in scopes:
            context['library_games'] = location.location_games.filter(is_archived=False).count()
            context['open_loans'] = location.game_loans.filter(returned_at__isnull=True).count()
        context['meta'] = Meta(
            title=_("Management – %(name)s") % {'name': location.name},
            description=_("Game nights in %(address)s") % {'address': location.address},
        )
        return context


class LocationManageManagersView(LoginRequiredMixin, generic.DetailView):
    """View to manage location managers (accessible to owners and managers)"""
    model = Location
    template_name = 'locations/location_manage_managers.html'
    slug_field = 'slug'
    slug_url_kwarg = 'slug'

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        if not request.user.is_authenticated:
            return response

        location = self.get_object()
        require_location_permission(request, location, LocationPerm.ADMIN, "You don't have permission to manage this location.")
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        location = self.get_object()
        context['managers'] = location.managers.all()
        context['manager_roles'] = location.manager_roles.select_related('user_profile').order_by(
            '-is_full_manager', 'user_profile__nickname', 'pk',
        )
        context['is_owner'] = location.creator == self.request.user.user_profile
        context['add_manager_form'] = AddLocationManagerForm()
        context['transfer_ownership_form'] = TransferOwnershipForm()
        context['meta'] = Meta(
            title=_("Managers and staff – %(name)s") % {'name': location.name},
            description=_("Manage managers and staff of %(name)s: add, edit areas, remove and transfer ownership.") % {'name': location.name},
        )
        return context


class LocationManageDataView(LoginRequiredMixin, SuccessMessageMixin, generic.UpdateView):
    """View to edit location data (accessible to owners and managers)"""
    model = Location
    form_class = LocationManageDataForm
    template_name = 'locations/location_manage_data.html'
    success_message = _("Location was updated successfully")

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return super().dispatch(request, *args, **kwargs)
        location = self.get_object()
        require_location_permission(request, location, LocationPerm.INFO, "You don't have permission to edit this location.")
        return super().dispatch(request, *args, **kwargs)

    # The owner is preserved as in LocationUpdateView (no `creator` field).
    def form_valid(self, form):
        lengthened = ('leaderboard_edit_days' in form.changed_data
                      and form.cleaned_data['leaderboard_edit_days'] > form.initial['leaderboard_edit_days'])
        response = super().form_valid(form)
        if lengthened:
            reopen_location_leaderboards(self.object)
        return response

    def get_success_url(self):
        return reverse("location-detail", kwargs={'slug': self.object.slug})

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        location = self.get_object()
        context['meta'] = Meta(
            title=_("Edit – %(name)s") % {'name': location.name},
            description=_("Game nights in %(address)s") % {'address': location.address},
        )
        return context


class LocationManagePermissionsView(LoginRequiredMixin, SuccessMessageMixin, generic.UpdateView):
    """Who may create and join the location's tables and events (LocationPermissionsForm)."""
    model = Location
    form_class = LocationPermissionsForm
    template_name = 'locations/location_manage_permissions.html'
    success_message = _("Permissions updated successfully")

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return super().dispatch(request, *args, **kwargs)
        location = self.get_object()
        require_location_permission(request, location, LocationPerm.ADMIN)
        return super().dispatch(request, *args, **kwargs)

    def get_success_url(self):
        return reverse("location-manage", kwargs={'slug': self.object.slug})

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['location'] = self.object
        context['meta'] = Meta(title=f"{_('Permissions')} – {self.object.name}")
        return context


class FollowLocationView(LoginRequiredMixin, View):
    @staticmethod
    def post(request, *args, **kwargs):
        location = get_object_or_404(Location, slug=kwargs['slug'])
        profile = request.user.user_profile
        action = request.POST.get('action')

        if action == 'follow':
            _follow, created = LocationFollower.objects.get_or_create(
                user_profile=profile, location=location,
            )
            is_following = True
        elif action == 'unfollow':
            LocationFollower.objects.filter(user_profile=profile, location=location).delete()
            created = False
            is_following = False
        else:
            follow, created = LocationFollower.objects.get_or_create(
                user_profile=profile, location=location,
            )
            if created:
                is_following = True
            else:
                follow.delete()
                is_following = False

        if is_following:
            feedback = gettext("You are now following %(name)s.") % {'name': location.name}
        else:
            feedback = gettext("You no longer follow %(name)s.") % {'name': location.name}

        wants_json = (
            'application/json' in request.headers.get('Accept', '')
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        )
        if wants_json:
            followers_count = location.followers.count()
            return JsonResponse({
                'following': is_following,
                'followers_count': followers_count,
                'followers_label': ngettext(
                    '%(n)s follower', '%(n)s followers', followers_count
                ) % {'n': followers_count},
                'message': feedback,
                'prompt_push': bool(is_following and created),
            })

        if is_following and created:
            request.session['prompt_push'] = True
        messages.success(request, feedback)
        return redirect('location-detail', slug=location.slug)


#: Who narrows their own role loses the team's page, and can't undo it
OWN_ROLE_MESSAGE = _("You can't change your own permissions: ask another manager.")


def _parse_role_scopes(post_data, default_role=None):
    """Parse role ('full' or 'staff') and operational area flags from POST data. Any other role is not
    valid, a missing one neither unless `default_role` says what it stands for."""
    role = post_data.get('role', default_role)
    if role not in ('full', 'staff'):
        return None, False
    if role == 'full':
        return {
            'is_full_manager': True,
            'can_manage_members': False,
            'can_manage_library': False,
            'can_manage_activities': False,
            'can_manage_info': False,
        }, True
    flags = {
        'is_full_manager': False,
        'can_manage_members': post_data.get('can_manage_members') == 'on',
        'can_manage_library': post_data.get('can_manage_library') == 'on',
        'can_manage_activities': post_data.get('can_manage_activities') == 'on',
        'can_manage_info': post_data.get('can_manage_info') == 'on',
    }
    return flags, any(flags.values())


class AddLocationManagerView(LoginRequiredMixin, View):
    """Add a full manager or staff member to a location (owner and full managers)."""

    def post(self, request, *args, **kwargs):
        location = get_object_or_404(Location, slug=kwargs['slug'])
        require_location_permission(request, location, LocationPerm.ADMIN, "You don't have permission to add managers.")

        manager_id = request.POST.get('manager')
        if not manager_id:
            messages.error(request, "No manager selected.")
            return redirect('location-manage-managers', slug=location.slug)

        # The form without the role, open since before it existed, added full managers
        flags, valid = _parse_role_scopes(request.POST, default_role='full')
        if not valid:
            messages.error(request, _("Assign full management or at least one operational area."))
            return redirect('location-manage-managers', slug=location.slug)

        try:
            manager = UserProfile.objects.get(id=manager_id)
            if manager == location.creator:
                messages.warning(request, "The owner is already the owner.")
                return redirect('location-manage-managers', slug=location.slug)
            if manager == request.user.user_profile:
                messages.error(request, OWN_ROLE_MESSAGE)
                return redirect('location-manage-managers', slug=location.slug)

            _role, created = LocationManager.objects.update_or_create(
                location=location, user_profile=manager, defaults=flags,
            )
            if not created:
                message = _("Permissions updated for %(name)s.")
            elif flags['is_full_manager']:
                message = _("%(name)s is now a manager.")
            else:
                message = _("%(name)s is now part of the staff.")
            messages.success(request, message % {'name': manager.nickname})
        except UserProfile.DoesNotExist:
            messages.error(request, "User not found.")

        return redirect('location-manage-managers', slug=location.slug)


class EditLocationManagerView(LoginRequiredMixin, View):
    """Update a manager's or staff member's scopes (owner and full managers)."""

    def post(self, request, *args, **kwargs):
        location = get_object_or_404(Location, slug=kwargs['slug'])
        require_location_permission(request, location, LocationPerm.ADMIN, "You don't have permission to edit managers.")
        manager_id = kwargs.get('manager_id')

        if location.creator_id == manager_id:
            messages.error(request, "Cannot change the owner's role.")
            return redirect('location-manage-managers', slug=location.slug)
        if manager_id == request.user.user_profile.pk:
            messages.error(request, OWN_ROLE_MESSAGE)
            return redirect('location-manage-managers', slug=location.slug)

        role = get_object_or_404(location.manager_roles.select_related('user_profile'), user_profile_id=manager_id)
        flags, valid = _parse_role_scopes(request.POST)
        if not valid:
            messages.error(request, _("Assign full management or at least one operational area."))
            return redirect('location-manage-managers', slug=location.slug)

        for field, value in flags.items():
            setattr(role, field, value)
        role.save(update_fields=[*flags.keys(), 'updated_at'])
        messages.success(request, _("Permissions updated for %(name)s.") % {'name': role.user_profile.nickname})
        return redirect('location-manage-managers', slug=location.slug)


class RemoveLocationManagerView(LoginRequiredMixin, View):
    """Remove a manager or staff member from a location (owner and full managers)."""

    def post(self, request, *args, **kwargs):
        location = get_object_or_404(Location, slug=kwargs['slug'])
        manager_id = kwargs.get('manager_id')
        require_location_permission(request, location, LocationPerm.ADMIN, "You don't have permission to remove managers.")

        try:
            manager = UserProfile.objects.get(id=manager_id)

            # Don't allow removing the owner
            if manager == location.creator:
                messages.error(request, "Cannot remove the owner.")
                return redirect('location-manage-managers', slug=location.slug)

            # Remove manager
            location.managers.remove(manager)
            if manager == request.user.user_profile:  # the team's page is closed to them now
                messages.success(request, _("You left the team of %(name)s.") % {'name': location.name})
                return redirect('location-detail', slug=location.slug)
            messages.success(request, _("%(name)s is no longer part of the team.") % {'name': manager.nickname})
        except UserProfile.DoesNotExist:
            messages.error(request, "Manager not found.")

        return redirect('location-manage-managers', slug=location.slug)


class TransferOwnershipView(LoginRequiredMixin, View):
    """View to transfer ownership of a location (owner only)"""

    def post(self, request, *args, **kwargs):
        location = get_object_or_404(Location, slug=kwargs['slug'])
        user_profile = request.user.user_profile

        # Only owner can transfer ownership
        if location.creator != user_profile:
            raise PermissionDenied("Only the owner can transfer ownership.")

        # Get the new owner from POST data
        new_owner_id = request.POST.get('new_owner')
        if not new_owner_id:
            messages.error(request, "No new owner selected.")
            return redirect('location-managers', slug=location.slug)

        try:
            new_owner = UserProfile.objects.get(id=new_owner_id)

            # Transfer ownership
            old_owner = location.creator
            location.creator = new_owner

            # Remove new owner from managers if they were a manager
            if new_owner in location.managers.all():
                location.managers.remove(new_owner)

            # Optionally add old owner as manager
            add_old_owner_as_manager = request.POST.get('add_as_manager') == 'on'
            if add_old_owner_as_manager:
                location.set_full_manager(old_owner)

            location.save()
            messages.success(request, f"Ownership transferred to {new_owner.nickname}.")
        except UserProfile.DoesNotExist:
            messages.error(request, "User not found.")

        return redirect('location-detail', slug=location.slug)


# ---- Member Management Views ----

def _annotate_current_membership(members):
    """Attach `current_membership_pk`, as `Member.current_membership`: the active membership
    (end_date >= today), else a pending request, else the latest."""
    memberships = Membership.objects.filter(member=OuterRef('pk')).order_by('-created_at')
    current = Coalesce(
        Subquery(memberships.filter(
            status=Membership.ACTIVE, end_date__gte=date.today()).values('pk')[:1]),
        Subquery(memberships.filter(status=Membership.PENDING).values('pk')[:1]),
        Subquery(memberships.values('pk')[:1]),
    )
    return members.annotate(current_membership_pk=current)


def _members_needing_signed_document(members):
    """
    Database version of `Member.needs_signed_document`, so the filter works
    across pages: the current membership (the active one, else the latest) is
    pending or active and its signed form is still missing.
    """
    return _annotate_current_membership(members).filter(Exists(Membership.objects.filter(
        pk=OuterRef('current_membership_pk'),
        status__in=(Membership.PENDING, Membership.ACTIVE),
        signed_document=False,
    )))


def _filter_members_by_status(members, status):
    """Filter a Member queryset by its current membership status across pages."""
    today = date.today()
    if status == 'active':
        return members.filter(Exists(Membership.objects.filter(
            member=OuterRef('pk'), status=Membership.ACTIVE, end_date__gte=today,
        )))
    if status == 'pending':
        return _annotate_current_membership(members).filter(Exists(Membership.objects.filter(
            pk=OuterRef('current_membership_pk'), status=Membership.PENDING,
        )))
    if status == 'expired':
        return _annotate_current_membership(members).filter(Exists(Membership.objects.filter(
            pk=OuterRef('current_membership_pk'),
        ).filter(Q(status=Membership.EXPIRED) | Q(status=Membership.ACTIVE, end_date__lt=today))))
    return members


class LocationManageMembersView(LoginRequiredMixin, generic.DetailView):
    """View to list and manage members of a location (accessible to owners and managers)"""
    model = Location
    template_name = 'locations/location_manage_members.html'
    slug_field = 'slug'
    slug_url_kwarg = 'slug'
    paginate_by = 50

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        if not request.user.is_authenticated:
            return response

        location = self.get_object()
        require_location_permission(request, location, LocationPerm.MEMBERS)
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        location = self.get_object()
        slug = location.slug
        # Only nag about signed forms when the location actually publishes some.
        has_documents = location.membership_documents.filter(is_active=True).exists()
        q = self.request.GET.get('q', '').strip()
        only_unsigned = has_documents and self.request.GET.get('unsigned') == '1'
        statuses = {
            '': pgettext_lazy('members', 'All'),
            'active': pgettext_lazy('members', 'Active'),
            'pending': pgettext_lazy('members', 'Pending'),
            'expired': pgettext_lazy('members', 'Expired'),
        }
        status = self.request.GET.get('status', '')
        if status not in statuses:
            status = ''

        base_members = location.members.all()
        pending_count = _filter_members_by_status(base_members, 'pending').count()

        members = location.members.select_related('user_profile').prefetch_related('memberships')
        if status:
            members = _filter_members_by_status(members, status)
        # Every word must match one of the fields, so "mario rossi" finds Mario Rossi.
        for term in q.split():
            members = members.filter(
                Q(first_name__icontains=term) | Q(last_name__icontains=term)
                | Q(user_profile__nickname__icontains=term) | Q(email__icontains=term)
                | Q(fiscal_code__icontains=term) | Q(phone_number__icontains=term))
        if only_unsigned:
            members = _members_needing_signed_document(members)

        duplicate_groups_count = len(memberships_service.find_possible_duplicate_member_groups(location))
        paginator = Paginator(members.order_by('last_name', 'first_name', 'pk'), self.paginate_by)
        page_obj = paginator.get_page(self.request.GET.get('page'))
        context.update({
            'members': page_obj,
            'paginator': paginator,
            'page_obj': page_obj,
            'is_paginated': page_obj.has_other_pages(),
            'q': q,
            'only_unsigned': only_unsigned,
            'status': status,
            'statuses': statuses,
            'pending_count': pending_count,
            'duplicate_groups_count': duplicate_groups_count,
            'is_filtered': bool(q or only_unsigned),
            'has_members': base_members.exists(),
            'has_documents': has_documents,
            'requests_status': 'requests_open' if location.enable_membership else 'requests_closed',
            'tools': [
                {'label': _("Settings"), 'icon': 'cog',
                 'url': reverse('location-manage-members-settings', args=[slug])},
                {'label': _("Documents"), 'icon': 'document',
                 'url': reverse('location-membership-documents', args=[slug])},
                {'label': _("Invites"), 'icon': 'send',
                 'url': reverse('location-manage-members-invites', args=[slug])},
                {'label': _("Import and export"), 'icon': 'arrows',
                 'url': reverse('location-manage-members-transfer', args=[slug])},
            ],
        })
        context['is_owner'] = location.creator == self.request.user.user_profile
        context['meta'] = Meta(
            title=_("Members – %(name)s") % {'name': location.name},
            description=_("Manage members of %(name)s location.") % {'name': location.name},
        )
        return context


def _set_membership_requests(request, location, enabled):
    """Turn public membership requests on/off and reset dependent settings when turning off."""
    location.enable_membership = bool(enabled)
    update_fields = ['enable_membership']
    if location.enable_membership:
        messages.success(request, _("Membership requests are now open to visitors."))
    else:
        # Members-only permissions can't be met once nobody can request a
        # membership: fall back to "anyone" rather than locking people out.
        if location.table_creation_permission == Location.PERM_MEMBERS_ONLY:
            location.table_creation_permission = Location.PERM_ANYONE
            update_fields.append('table_creation_permission')
        if location.table_join_permission == Location.PERM_MEMBERS_ONLY:
            location.table_join_permission = Location.PERM_ANYONE
            update_fields.append('table_join_permission')
        permissions_reset = len(update_fields) > 1
        # Loans go to members as well: off with them. The open ones can still be returned.
        loans_off = location.enable_game_loans
        for field in ('enable_game_loans', *LocationLibrarySettingsForm.LOAN_DEPENDENT_FIELDS):
            if getattr(location, field):
                setattr(location, field, False)
                update_fields.append(field)
        messages.success(request, _("Membership requests are now closed to visitors."))
        if permissions_reset:
            messages.warning(request, _("Members-only table permissions have been reset to \"Anyone\"."))
        if loans_off:
            messages.warning(request, _("Game loans have been turned off."))
    location.save(update_fields=update_fields)


@method_decorator(never_cache, name='dispatch')
class LocationMembersSettingsView(LoginRequiredMixin, View):
    """Settings of a location's member registry, on a page of its own (as the library's)."""

    template_name = 'locations/location_manage_members_settings.html'

    def _render(self, request, location, form):
        return render(request, self.template_name, {
            'location': location,
            'form': form,
            'meta': Meta(title=_("Members settings – %(name)s") % {'name': location.name}),
        })

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        form = LocationMembersSettingsForm(initial={'enable_membership': location.enable_membership})
        return self._render(request, location, form)

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        form = LocationMembersSettingsForm(request.POST)
        if not form.is_valid():
            return self._render(request, location, form)
        _set_membership_requests(request, location, form.cleaned_data['enable_membership'])
        return redirect('location-manage-members', slug=location.slug)


class ToggleMembershipView(LoginRequiredMixin, View):
    """
    Turn the public side of member management on or off. The management area
    is always available to owners and managers; this flag only decides whether
    visitors can request a membership and whether members-only options apply.
    """

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        _set_membership_requests(request, location, request.POST.get('enabled') == 'on')
        return redirect('location-manage-members', slug=location.slug)


def _member_documents_context(member):
    """Signed documents of a member, and the online ones still to collect."""
    membership = member_documents.signing_membership(member)
    return {
        'signed_documents': member.signed_documents.select_related('collected_by', 'signed_by'),
        'documents_to_sign': member_documents.pending_online_documents(membership),
        'has_online_documents': member.location.membership_documents.filter(
            kind=MembershipDocument.ONLINE, is_active=True).exists(),
    }


def _member_invite_context(location, member):
    can_invite, invite_block_reason = memberships_service.can_send_invite(member)
    return {
        'can_invite': can_invite,
        'invite_block_reason': invite_block_reason,
        'remaining_invite_quota': memberships_service.remaining_daily_invite_quota(location),
        'invite_cooldown_days': memberships_service.MEMBER_INVITE_COOLDOWN_DAYS,
    }


class MemberDetailEditView(LoginRequiredMixin, View):
    """View to see and edit a member's details (GET+POST). Accessible to owners and managers."""

    def _check_permission(self, request, location):
        require_location_permission(request, location, LocationPerm.MEMBERS)

    def get(self, request, slug, member_uuid):
        location = get_object_or_404(Location, slug=slug)
        self._check_permission(request, location)
        member = get_object_or_404(Member, uuid=member_uuid, location=location)
        memberships = member.memberships.select_related('approved_by').all()
        form = MemberForm(instance=member)
        membership_forms = {
            ms.uuid: MembershipEditForm(initial={
                'status': ms.status,
                'start_date': ms.start_date.isoformat() if ms.start_date else '',
                'end_date': ms.end_date.isoformat() if ms.end_date else '',
                'notes': ms.notes,
            })
            for ms in memberships
        }
        return render(request, 'locations/location_manage_member_detail.html', {
            'location': location,
            'member': member,
            'form': form,
            'memberships': memberships,
            'membership_forms': membership_forms,
            'deletion_summary': memberships_service.member_deletion_summary(member),
            'has_other_members': location.members.exclude(pk=member.pk).exists(),
            **_member_documents_context(member),
            **_member_invite_context(location, member),
            'meta': Meta(
                title=_("Member – %(name)s") % {'name': member.full_name},
            ),
        })

    def post(self, request, slug, member_uuid):
        location = get_object_or_404(Location, slug=slug)
        self._check_permission(request, location)
        member = get_object_or_404(Member, uuid=member_uuid, location=location)
        previous_email = (member.email or '').strip().lower()
        memberships = member.memberships.select_related('approved_by').all()
        form = MemberForm(request.POST, instance=member)
        if form.is_valid():
            updated = form.save(commit=False)
            # Fixing a typo in email resets invite cooldown so managers can resend right away.
            if (updated.email or '').strip().lower() != previous_email:
                updated.invite_sent_at = None
            updated.save()
            messages.success(request, _("Member updated successfully."))
            return redirect('location-manage-members', slug=location.slug)
        membership_forms = {
            ms.uuid: MembershipEditForm(initial={
                'status': ms.status,
                'start_date': ms.start_date.isoformat() if ms.start_date else '',
                'end_date': ms.end_date.isoformat() if ms.end_date else '',
                'notes': ms.notes,
            })
            for ms in memberships
        }
        return render(request, 'locations/location_manage_member_detail.html', {
            'location': location,
            'member': member,
            'form': form,
            'memberships': memberships,
            'membership_forms': membership_forms,
            'deletion_summary': memberships_service.member_deletion_summary(member),
            'has_other_members': location.members.exclude(pk=member.pk).exists(),
            **_member_documents_context(member),
            **_member_invite_context(location, member),
            'meta': Meta(
                title=_("Member – %(name)s") % {'name': member.full_name},
            ),
        })


class DeleteMemberView(LoginRequiredMixin, View):
    """Safely delete a member record of a location (POST only, blocked while loans are open)."""

    def post(self, request, slug, member_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        member = get_object_or_404(Member, uuid=member_uuid, location=location)
        summary = memberships_service.member_deletion_summary(member)
        if not summary['can_delete']:
            messages.error(
                request,
                _("This member cannot be deleted while they still have open game loans."),
                extra_tags='danger',
            )
            return redirect('location-member-detail', slug=location.slug, member_uuid=member.uuid)

        full_name = member.full_name

        def delete_signed_pdfs():
            for pdf in signed_pdfs:
                try:
                    pdf.storage.delete(pdf.name)
                except Exception:
                    # No row points to the file any more: its name in the log is the way to find it
                    logger.exception('Could not delete the signed document %s of a deleted member', pdf.name)

        try:
            with transaction.atomic():
                # Locked: no document is signed meanwhile
                member = get_object_or_404(Member.objects.select_for_update(), pk=member.pk)
                signed_pdfs = [signed.pdf for signed in member.signed_documents.all() if signed.pdf]
                member.delete()
                transaction.on_commit(delete_signed_pdfs)
        except RestrictedError:
            messages.error(
                request,
                _("This member cannot be deleted while they still have open game loans."),
                extra_tags='danger',
            )
            return redirect('location-member-detail', slug=location.slug, member_uuid=member.uuid)

        messages.success(request, _("Member %(name)s deleted.") % {'name': full_name})
        return redirect('location-manage-members', slug=location.slug)


class LocationManageMemberDuplicatesView(LoginRequiredMixin, View):
    """List groups of existing members in a location that may be duplicates."""

    template_name = 'locations/location_manage_member_duplicates.html'

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        groups = memberships_service.find_possible_duplicate_member_groups(location)
        return render(request, self.template_name, {
            'location': location,
            'groups': groups,
            'meta': Meta(title=_("Possible duplicate members – %(name)s") % {'name': location.name}),
        })


class MergeMemberView(LoginRequiredMixin, View):
    """Compare and merge another member record of the same location into `member_uuid`."""

    template_name = 'locations/location_manage_member_merge.html'

    def _resolve_other(self, location, keeper, raw_uuid):
        if not raw_uuid:
            return None
        try:
            parsed = uuid.UUID(str(raw_uuid))
        except ValueError:
            return None
        if parsed == keeper.uuid:
            return None
        return (
            Member.objects
            .select_related('user_profile__user')
            .filter(location=location, uuid=parsed)
            .first()
        )

    def _render(self, request, location, keeper, other=None, *, error_message=''):
        other_members = (
            location.members
            .exclude(pk=keeper.pk)
            .select_related('user_profile__user')
            .order_by('last_name', 'first_name', 'pk')
        )
        preview = memberships_service.member_merge_preview(keeper, other) if other is not None else None
        return render(request, self.template_name, {
            'location': location,
            'keeper': keeper,
            'other': other,
            'other_members': other_members,
            'preview': preview,
            'error_message': error_message,
            'meta': Meta(title=_("Merge member – %(name)s") % {'name': keeper.full_name}),
        })

    def get(self, request, slug, member_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        keeper = get_object_or_404(
            Member.objects.select_related('user_profile__user'),
            uuid=member_uuid,
            location=location,
        )
        other = self._resolve_other(location, keeper, request.GET.get('with', '').strip())
        return self._render(request, location, keeper, other)

    def post(self, request, slug, member_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        keeper = get_object_or_404(
            Member.objects.select_related('user_profile__user'),
            uuid=member_uuid,
            location=location,
        )
        other = self._resolve_other(location, keeper, request.POST.get('duplicate_uuid', '').strip())
        if other is None:
            messages.error(request, _("Select another member of this location to merge."), extra_tags='danger')
            return redirect('location-merge-member', slug=location.slug, member_uuid=keeper.uuid)

        field_sources = {}
        for field_name in Member.PERSONAL_DATA_FIELDS:
            choice = request.POST.get(f'field_{field_name}')
            if choice in ('keeper', 'duplicate'):
                field_sources[field_name] = choice

        other_name = other.full_name
        try:
            merged = memberships_service.merge_members(
                keeper.pk,
                other.pk,
                location=location,
                field_sources=field_sources,
            )
        except ValidationError as exc:
            error_text = exc.messages[0] if getattr(exc, 'messages', None) else str(exc)
            return self._render(request, location, keeper, other, error_message=error_text)

        messages.success(
            request,
            _("Merged %(duplicate)s into %(keeper)s.") % {'duplicate': other_name, 'keeper': merged.full_name},
        )
        return redirect('location-member-detail', slug=location.slug, member_uuid=merged.uuid)


class SendMemberInviteView(LoginRequiredMixin, View):
    """Send a signed email invitation to a single unlinked member (POST only)."""

    def post(self, request, slug, member_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        member = get_object_or_404(Member, uuid=member_uuid, location=location)
        sender_lang = request.user.user_profile.preferred_language
        summary = memberships_service.send_member_invites(location, [member], sender_language=sender_lang)
        if summary['sent']:
            messages.success(request, _("Invitation sent to %(email)s.") % {'email': member.email})
        elif summary['skipped_linked']:
            messages.info(request, _("This member is already linked to an account."))
        elif summary['skipped_no_email']:
            messages.warning(request, _("Add an email address before sending an invitation."))
        elif summary['skipped_cooldown']:
            messages.warning(
                request,
                _("An invitation was already sent to this member within the last %(days)d days.")
                % {'days': memberships_service.MEMBER_INVITE_COOLDOWN_DAYS},
            )
        elif summary['skipped_quota']:
            messages.warning(
                request,
                _("Daily invitation limit (%(max)d) reached for this location. Try again tomorrow.")
                % {'max': memberships_service.MAX_INVITES_PER_LOCATION_PER_DAY},
            )
        else:
            messages.error(
                request,
                _("Could not send the invitation email. Please try again later."),
                extra_tags='danger',
            )
        return redirect('location-member-detail', slug=location.slug, member_uuid=member.uuid)


class LocationManageMemberInvitesView(LoginRequiredMixin, View):
    """Bulk email invitations for unlinked members with an email address (Phase 3c)."""

    template_name = 'locations/location_manage_member_invites.html'

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        now = timezone.now()
        remaining_quota = memberships_service.remaining_daily_invite_quota(location, now=now)
        max_selectable = min(remaining_quota, memberships_service.MAX_INVITES_PER_BATCH)

        rows = []
        eligible_count = 0
        prechecked = 0
        for member in memberships_service.unlinked_members_with_email(location):
            allowed, reason = memberships_service.can_send_invite(member, now=now)
            checked = False
            if allowed:
                eligible_count += 1
                if prechecked < max_selectable:
                    checked = True
                    prechecked += 1
            rows.append({
                'member': member,
                'can_invite': allowed,
                'reason': reason,
                'checked': checked,
            })

        return render(request, self.template_name, {
            'location': location,
            'rows': rows,
            'eligible_count': eligible_count,
            'remaining_quota': remaining_quota,
            'daily_limit': memberships_service.MAX_INVITES_PER_LOCATION_PER_DAY,
            'batch_limit': memberships_service.MAX_INVITES_PER_BATCH,
            'cooldown_days': memberships_service.MEMBER_INVITE_COOLDOWN_DAYS,
            'meta': Meta(title=_("Member invites – %(name)s") % {'name': location.name}),
        })

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        raw_uuids = request.POST.getlist('members')
        valid_uuids = []
        for raw in raw_uuids:
            try:
                valid_uuids.append(uuid.UUID(raw))
            except ValueError:
                continue
        if not valid_uuids:
            messages.warning(request, _("Select at least one member to invite."))
            return redirect('location-manage-members-invites', slug=location.slug)

        selected = list(
            Member.objects.filter(location=location, uuid__in=valid_uuids)
            .order_by('invite_sent_at', 'last_name', 'first_name', 'pk')
        )
        sender_lang = request.user.user_profile.preferred_language
        summary = memberships_service.send_member_invites(location, selected, sender_language=sender_lang)
        if summary['sent']:
            messages.success(
                request,
                ngettext(
                    '%(n)d invitation email sent.',
                    '%(n)d invitation emails sent.',
                    summary['sent'],
                ) % {'n': summary['sent']},
            )
        skipped_parts = []
        if summary['skipped_quota']:
            skipped_parts.append(
                ngettext('%(n)d over daily limit', '%(n)d over daily limit', summary['skipped_quota'])
                % {'n': summary['skipped_quota']}
            )
        if summary['skipped_batch']:
            skipped_parts.append(
                ngettext('%(n)d over per-send limit', '%(n)d over per-send limit', summary['skipped_batch'])
                % {'n': summary['skipped_batch']}
            )
        if summary['skipped_cooldown']:
            skipped_parts.append(
                ngettext('%(n)d recently invited', '%(n)d recently invited', summary['skipped_cooldown'])
                % {'n': summary['skipped_cooldown']}
            )
        if summary['failed']:
            skipped_parts.append(
                ngettext('%(n)d failed to send', '%(n)d failed to send', summary['failed'])
                % {'n': summary['failed']}
            )
        if skipped_parts:
            messages.warning(
                request,
                _("Some invitations were not sent: %(details)s.") % {'details': ', '.join(skipped_parts)},
            )
        elif not summary['sent']:
            messages.info(request, _("No invitations were sent."))
        return redirect('location-manage-members-invites', slug=location.slug)


class AcceptMemberInviteView(View):
    """Landing and confirmation page for a signed member invitation link (Phase 3c)."""

    template_name = 'locations/location_accept_member_invite.html'

    def _state(self, request, location, member):
        if member is None:
            return 'invalid'
        if not request.user.is_authenticated:
            return 'already_linked_other' if member.user_profile_id is not None else 'anonymous'
        profile = request.user.user_profile
        if member.user_profile_id == profile.pk:
            return 'already_linked_to_me'
        if member.user_profile_id is not None:
            return 'already_linked_other'
        if Member.objects.filter(location=location, user_profile=profile).exists():
            return 'user_already_member'
        return 'ready'

    def _render(self, request, location, member, state):
        return render(request, self.template_name, {
            'location': location,
            'member_first_name': member.first_name if member is not None else '',
            'state': state,
            'meta': Meta(title=_("Member invitation – %(name)s") % {'name': location.name}),
        })

    def get(self, request, slug, token):
        location = get_object_or_404(Location, slug=slug)
        member = memberships_service.resolve_member_invite(location, token)
        state = self._state(request, location, member)
        return self._render(request, location, member, state)

    def post(self, request, slug, token):
        location = get_object_or_404(Location, slug=slug)
        if not request.user.is_authenticated:
            return redirect(get_login_url(request.get_full_path()))

        outcome, member = memberships_service.accept_member_invite(
            request.user.user_profile, location, token,
        )
        if outcome == 'linked':
            request.session['prompt_push'] = True
            messages.success(
                request,
                _("Your account is now linked to %(location)s. You are now following this location.")
                % {'location': location.name},
            )
            return redirect('location-detail', slug=location.slug)
        if outcome == 'already_linked_to_me':
            messages.info(request, _("Your account is already linked to %(location)s.") % {'location': location.name})
            return redirect('location-detail', slug=location.slug)
        return self._render(request, location, member, outcome)


class AddMemberView(LoginRequiredMixin, View):
    """View to manually add a member to a location (owner and managers)"""

    def _check_permission(self, request, location):
        require_location_permission(request, location, LocationPerm.MEMBERS)

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        self._check_permission(request, location)
        FormClass = MemberForm
        form = FormClass()
        return render(request, 'locations/location_manage_member_detail.html', {
            'location': location,
            'member': None,
            'form': form,
            'is_new': True,
            'meta': Meta(
                title=_("Add Member – %(name)s") % {'name': location.name},
            ),
        })

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        self._check_permission(request, location)
        FormClass = MemberForm
        form = FormClass(request.POST, location=location)
        if form.is_valid():
            member = form.save(commit=False)
            member.save()
            messages.success(request, _("Member %(name)s added successfully.") % {'name': member.full_name})
            return redirect('location-manage-members', slug=location.slug)
        return render(request, 'locations/location_manage_member_detail.html', {
            'location': location,
            'member': None,
            'form': form,
            'is_new': True,
            'meta': Meta(
                title=_("Add Member – %(name)s") % {'name': location.name},
            ),
        })


class ApproveMembershipView(LoginRequiredMixin, View):
    """View to approve or reject a pending membership (owner and managers)"""

    def post(self, request, slug, member_uuid):
        location = get_object_or_404(Location, slug=slug)
        user_profile = request.user.user_profile
        require_location_permission(request, location, LocationPerm.MEMBERS, _("You don't have permission to manage memberships."))

        member = get_object_or_404(Member, uuid=member_uuid, location=location)

        action = request.POST.get('action')  # 'approve' or 'reject'

        if action == 'reject':
            # Reject the latest pending membership
            pending = member.memberships.filter(status=Membership.PENDING).first()
            if pending:
                pending.status = Membership.REJECTED
                pending.save()
                transaction.on_commit(
                    lambda: memberships_service.notify_membership_decision(pending, approved=False)
                )
                messages.success(request, _("Membership for %(name)s rejected.") % {'name': member.full_name})
            return redirect('location-manage-members', slug=location.slug)

        if action == 'approve':
            form = ApproveMembershipForm(request.POST)
            if form.is_valid():
                pending = member.memberships.filter(status=Membership.PENDING).first()
                if pending:
                    pending.status = Membership.ACTIVE
                    pending.start_date = form.cleaned_data['start_date']
                    pending.end_date = form.cleaned_data['end_date']
                    pending.notes = form.cleaned_data.get('notes', '')
                    pending.signed_document = form.cleaned_data.get('signed_document', False)
                    pending.approved_by = user_profile
                    pending.save()
                    transaction.on_commit(
                        lambda: memberships_service.notify_membership_decision(pending, approved=True)
                    )
                    messages.success(request, _("Membership for %(name)s approved.") % {'name': member.full_name})
                return redirect('location-manage-members', slug=location.slug)

        return redirect('location-manage-members', slug=location.slug)


class EditMembershipView(LoginRequiredMixin, View):
    """View to edit an existing membership (owner and managers)."""

    def post(self, request, slug, member_uuid, membership_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS, _("You don't have permission to manage memberships."))
        member = get_object_or_404(Member, uuid=member_uuid, location=location)
        membership = get_object_or_404(Membership, uuid=membership_uuid, member=member)
        form = MembershipEditForm(request.POST)
        if form.is_valid():
            membership.status = form.cleaned_data['status']
            membership.start_date = form.cleaned_data['start_date'] or None
            membership.end_date = form.cleaned_data['end_date'] or None
            membership.notes = form.cleaned_data.get('notes', '')
            membership.signed_document = form.cleaned_data.get('signed_document', False)
            membership.save()
            messages.success(request, _("Membership updated successfully."))
        else:
            for field, errors in form.errors.items():
                label = form.fields[field].label if field != '__all__' else None
                for error in errors:
                    msg = f"{label}: {error}" if label else error
                    messages.error(request, msg, extra_tags='danger')
        return redirect('location-member-detail', slug=location.slug, member_uuid=member.uuid)


class AddMembershipView(LoginRequiredMixin, View):
    """View to create a new PENDING membership for an existing member (owner and managers)."""

    def post(self, request, slug, member_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS, _("You don't have permission to manage memberships."))
        member = get_object_or_404(Member, uuid=member_uuid, location=location)
        Membership.objects.create(member=member, status=Membership.PENDING)
        messages.success(request, _("New membership created."))
        return redirect('location-member-detail', slug=location.slug, member_uuid=member.uuid)


class DownloadMembersCSVView(LoginRequiredMixin, View):
    """Download a CSV of all members for a location."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="members-{location.slug}.csv"'
        response.write('\ufeff')  # BOM for Excel UTF-8

        writer = csv_export.writer(response)
        writer.writerow([
            _('First Name'), _('Last Name'), _('Fiscal Code'), _('Identity document number'), _('Email'),
            _('Phone'), _('Date of Birth'), _('Place of Birth'), _('Nationality'),
            _('Address'), _('ZIP Code'), _('City'), _('Province'),
            _('Username'), _('Membership Status'),
            _('Start Date'), _('End Date'), _('Signed document received'),
        ])

        members = location.members.prefetch_related('memberships', 'user_profile').order_by('last_name', 'first_name')
        for member in members:
            latest = member.memberships.first()
            writer.writerow([
                member.first_name,
                member.last_name,
                member.fiscal_code,
                member.id_document_number,
                member.email,
                member.phone_number,
                member.birth_date.isoformat() if member.birth_date else '',
                member.birth_place,
                member.nationality,
                member.address,
                member.zip_code,
                member.city,
                member.province,
                member.user_profile.nickname if member.user_profile else '',
                latest.get_status_display() if latest else '',
                latest.start_date.isoformat() if latest and latest.start_date else '',
                latest.end_date.isoformat() if latest and latest.end_date else '',
                _('Yes') if latest and latest.signed_document else _('No'),
            ])

        return response


class LocationManageMembersTransferView(LoginRequiredMixin, View):
    """Seldom used member registry tools (CSV import, CSV export, empty template)."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        return render(request, 'locations/location_manage_members_transfer.html', {
            'location': location,
            'meta': Meta(title=_("Import and export – %(name)s") % {'name': location.name}),
        })


class DownloadMembersCSVTemplateView(LoginRequiredMixin, View):
    """Download an empty UTF-8 CSV template matching the expected member columns."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="members-template.csv"'
        response.write('\ufeff')
        writer = csv_export.writer(response)
        writer.writerow([str(header) for header in members_csv.CSV_TEMPLATE_HEADERS])
        return response


class LocationMembersCSVImportView(LoginRequiredMixin, View):
    """Upload a members CSV and preview created/updated members and proposed account links."""

    template_name = 'locations/location_manage_members_csv_import.html'

    @staticmethod
    def preview_context(request, location, *, upload_form=None, confirm_form=None, preview=None,
                        checked_link_rows=None, possible_duplicate_actions=None):
        if checked_link_rows is None and preview is not None:
            # A username match is only a hint: the manager ticks it, a verified email starts ticked
            checked_link_rows = {
                row['index'] for row in preview['rows']
                if row.get('proposed_link') and row['proposed_link']['reason'] == 'verified_email'
            }
        actions = possible_duplicate_actions or {}
        if preview is not None:
            for row in preview['rows']:
                if row['outcome'] == 'possible_duplicate':
                    row['selected_action'] = actions.get(row['index'], 'skip')
        return {
            'location': location,
            'upload_form': upload_form or LocationMembersCSVUploadForm(),
            'confirm_form': confirm_form,
            'preview': preview,
            'checked_link_rows': checked_link_rows or set(),
            'meta': Meta(title=_("Import members from CSV – %(name)s") % {'name': location.name}),
        }

    def _render(self, request, location, **kwargs):
        return render(request, self.template_name, self.preview_context(request, location, **kwargs))

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        return self._render(request, location)

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)

        upload_form = LocationMembersCSVUploadForm(request.POST, request.FILES)
        if not upload_form.is_valid():
            return self._render(request, location, upload_form=upload_form)

        upload = upload_form.cleaned_data['csv_file']
        preview = members_csv.build_members_import_preview(location, upload['parsed'])
        payload = members_csv.sign_import_payload(location, request.user.user_profile, upload['text'], preview)
        confirm_form = LocationMembersCSVConfirmForm(initial={'import_payload': payload})
        return self._render(request, location, upload_form=LocationMembersCSVUploadForm(),
                            confirm_form=confirm_form, preview=preview)


class LocationMembersCSVImportConfirmView(LoginRequiredMixin, View):
    """Apply the previewed members CSV import inside a single atomic transaction."""

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)

        profile = request.user.user_profile
        payload = request.POST.get('import_payload', '')
        digest = members_csv.payload_digest(payload)
        applied = request.session.get(members_csv.SESSION_APPLIED_IMPORTS_KEY, [])
        saved = members_csv.load_import_payload(location, profile, payload)
        if saved is None or digest in applied:
            messages.error(
                request,
                _("The import preview has expired. Upload the CSV file again."),
                extra_tags='danger',
            )
            return redirect('location-members-csv-import', slug=location.slug)

        # The preview again, on the members as they are now
        try:
            preview = members_csv.build_members_import_preview(location, members_csv.read_members_csv(saved['csv']))
        except ValidationError:
            messages.error(request, _("The import preview has expired. Upload the CSV file again."),
                           extra_tags='danger')
            return redirect('location-members-csv-import', slug=location.slug)

        def render_preview(confirm_form, **kwargs):
            return render(request, LocationMembersCSVImportView.template_name,
                          LocationMembersCSVImportView.preview_context(
                              request, location, confirm_form=confirm_form, preview=preview, **kwargs))

        if members_csv.preview_fingerprint(preview) != saved['fingerprint']:
            messages.warning(
                request,
                _("The members of this location changed since the preview. Check it again before confirming."),
            )
            payload = members_csv.sign_import_payload(location, profile, saved['csv'], preview)
            return render_preview(LocationMembersCSVConfirmForm(initial={'import_payload': payload}))

        confirm_form = LocationMembersCSVConfirmForm(request.POST)
        approved_link_rows = {int(v) for v in request.POST.getlist('link_rows') if v.isdigit()}
        possible_duplicate_actions = {
            row['index']: request.POST.get(f"possible_dup_{row['index']}", 'skip')
            for row in preview['rows']
            if row['outcome'] == 'possible_duplicate'
        }
        if not confirm_form.is_valid():
            return render_preview(
                confirm_form,
                checked_link_rows=approved_link_rows,
                possible_duplicate_actions=possible_duplicate_actions,
            )

        summary = members_csv.apply_members_csv_import(
            location,
            preview,
            manager_profile=profile,
            approved_link_rows=approved_link_rows,
            possible_duplicate_actions=possible_duplicate_actions,
            default_membership=confirm_form.default_membership(),
        )
        request.session[members_csv.SESSION_APPLIED_IMPORTS_KEY] = \
            (applied + [digest])[-members_csv.MAX_APPLIED_IMPORTS_KEPT:]

        parts = []
        if summary['created']:
            parts.append(ngettext('%(n)d new member', '%(n)d new members', summary['created']) % {'n': summary['created']})
        if summary['updated']:
            parts.append(ngettext('%(n)d updated', '%(n)d updated', summary['updated']) % {'n': summary['updated']})
        if summary['linked']:
            parts.append(ngettext('%(n)d account linked', '%(n)d accounts linked', summary['linked']) % {'n': summary['linked']})
        if summary['memberships_created']:
            parts.append(
                ngettext('%(n)d membership added', '%(n)d memberships added', summary['memberships_created'])
                % {'n': summary['memberships_created']}
            )
        if parts:
            messages.success(request, _("Import completed: %(summary)s.") % {'summary': ', '.join(parts)})
        else:
            messages.info(request, _("Import completed: no changes were made."))

        skipped = (
            summary['skipped_errors'] + summary['skipped_duplicates']
            + summary['skipped_possible_duplicates'] + summary['skipped_conflicts']
        )
        if skipped:
            messages.warning(
                request,
                ngettext(
                    '%(n)d row was skipped because of errors or duplicates.',
                    '%(n)d rows were skipped because of errors or duplicates.',
                    skipped,
                ) % {'n': skipped},
            )
        return redirect('location-manage-members', slug=location.slug)


class DeleteMembershipView(LoginRequiredMixin, View):
    """View to delete a membership (owner and managers)."""

    def post(self, request, slug, member_uuid, membership_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS, _("You don't have permission to manage memberships."))
        member = get_object_or_404(Member, uuid=member_uuid, location=location)
        membership = get_object_or_404(Membership, uuid=membership_uuid, member=member)
        membership.delete()
        messages.success(request, _("Membership deleted."))
        return redirect('location-member-detail', slug=location.slug, member_uuid=member.uuid)


class LocationManageMembershipDocumentsView(LoginRequiredMixin, View):
    """List and upload the blank documents members have to print and sign."""

    def _check_permission(self, request, location):
        require_location_permission(request, location, LocationPerm.MEMBERS)

    def _render(self, request, location, form):
        return render(request, 'locations/location_manage_membership_documents.html', {
            'location': location,
            'documents': location.membership_documents.all(),
            'form': form,
            'meta': Meta(
                title=_("Membership documents – %(name)s") % {'name': location.name},
            ),
        })

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        self._check_permission(request, location)
        return self._render(request, location, MembershipDocumentForm())

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        self._check_permission(request, location)
        form = MembershipDocumentForm(request.POST, request.FILES)
        if form.is_valid():
            document = form.save(commit=False)
            document.location = location
            document.save()
            messages.success(request, _("Document %(name)s uploaded.") % {'name': document.name})
            return redirect('location-membership-documents', slug=location.slug)
        return self._render(request, location, form)


class MembershipDocumentActionView(LoginRequiredMixin, View):
    """Rename, activate/deactivate or delete a membership document."""

    def post(self, request, slug, document_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.MEMBERS)
        document = get_object_or_404(MembershipDocument, uuid=document_uuid, location=location)

        action = request.POST.get('action')

        if action == 'delete':
            # Drop the stored file too: nothing else points at it.
            document.file.delete(save=False)
            document.delete()
            messages.success(request, _("Document deleted."))
            return redirect('location-membership-documents', slug=location.slug)

        if action == 'toggle':
            document.is_active = not document.is_active
            document.save(update_fields=['is_active', 'updated_at'])
            messages.success(request, _("Document updated."))
            return redirect('location-membership-documents', slug=location.slug)

        name = (request.POST.get('name') or '').strip()
        if name:
            document.name = name[:200]
            document.save(update_fields=['name', 'updated_at'])
            messages.success(request, _("Document updated."))
        else:
            messages.error(request, _("The name cannot be empty."), extra_tags='danger')
        return redirect('location-membership-documents', slug=location.slug)


class RequestMembershipView(LoginRequiredMixin, View):
    """View for a logged-in user to request a membership for a location."""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not (
            request.user.user_profile.is_email_verified or request.user.is_superuser
        ):
            messages.warning(request, MSG_VERIFY_EMAIL_BEFORE_PROCEEDING)
            return redirect(get_verify_code_url(request.get_full_path()))
        return super().dispatch(request, *args, **kwargs)

    def _get_existing_membership(self, user_profile, location):
        """A membership that blocks the request: pending, or active and not yet renewable."""
        return Membership.blocking_request(user_profile, location)

    def _build_form(self, request, location, user_profile, data=None):
        """
        The request form also collects the personal data the association needs
        on its membership form. Bind it to the member record of this location
        when there is one (or to a single unlinked record matching the user's
        verified email), otherwise prefill it from the member's most recent
        record elsewhere, falling back to the account's own details.
        """
        member = Member.objects.filter(location=location, user_profile=user_profile).first()
        if member is None:
            member = memberships_service.find_unlinked_member_by_email(location, user_profile)
        known = {
            'first_name': request.user.first_name or '',
            'last_name': request.user.last_name or '',
            'email': request.user.email or '',
            'phone_number': user_profile.phone or '',
            **Member.personal_data_from_latest(user_profile),
        }
        if member is not None:
            # What this location already has wins; its gaps are filled.
            keep = Member.ADDRESS_FIELDS if member.address else ()
            known = {field: value for field, value in known.items()
                     if field not in keep and (not getattr(member, field)
                                               or not member.address and field in Member.ADDRESS_FIELDS
                                               and known.get('address'))}
        documents = location.membership_documents.filter(is_active=True)
        return MembershipRequestForm(
            data, instance=member, initial=known, documents=documents, location=location,
            offer_name=not user_profile.has_full_name), member

    def _render(self, request, location, form):
        documents = list(location.membership_documents.filter(is_active=True))
        is_following = LocationFollower.objects.filter(
            user_profile=request.user.user_profile, location=location,
        ).exists()
        return render(request, 'locations/location_request_membership.html', {
            'location': location,
            'form': form,
            'documents': documents,
            'signs_online': any(document.is_online for document in documents),
            'is_following': is_following,
            'next': get_next_url(request),
            'meta': Meta(
                title=_("Request Membership – %(name)s") % {'name': location.name},
            ),
        })

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        if not location.enable_membership:
            raise PermissionDenied(_("This location does not accept membership requests."))
        user_profile = request.user.user_profile
        if self._get_existing_membership(user_profile, location):
            messages.warning(request, _("You already have a pending or active membership for this location."))
            return redirect('location-detail', slug=location.slug)
        form, _member = self._build_form(request, location, user_profile)
        return self._render(request, location, form)

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        if not location.enable_membership:
            raise PermissionDenied(_("This location does not accept membership requests."))
        user_profile = request.user.user_profile
        form, member = self._build_form(request, location, user_profile, data=request.POST)

        if form.is_valid():
            # Check if there's already a pending or active membership
            if self._get_existing_membership(user_profile, location):
                messages.warning(request, _("You already have a pending or active membership for this location."))
                return redirect('location-detail', slug=location.slug)

            # The form doubles as the member's personal data: create the member
            # record on the first request, update/link it on a later or unlinked one.
            was_unlinked = member is not None and member.user_profile_id is None
            member = form.save(commit=False)
            member.user_profile = user_profile
            member.save()

            if form.cleaned_data.get('use_name_in_profile'):
                memberships_service.use_member_name(user_profile, member)
            if form.cleaned_data.get('follow_location'):
                LocationFollower.objects.get_or_create(user_profile=user_profile, location=location)
            request.session['prompt_push'] = True

            next_url = get_next_url(request)

            # If we just linked an unlinked member who already holds an active membership, no new request needed.
            if was_unlinked and member.active_membership is not None:
                messages.success(
                    request,
                    _("Your existing membership for %(name)s is now linked to your account.") % {'name': location.name},
                )
                return redirect(next_url or reverse('location-detail', kwargs={'slug': location.slug}))

            # Create pending membership
            membership = Membership.objects.create(
                member=member,
                status=Membership.PENDING,
                notes=form.cleaned_data.get('notes', ''),
            )
            transaction.on_commit(lambda: memberships_service.notify_membership_request(membership))

            # Documents signed online come right after the request, one by one.
            to_sign = member_documents.pending_online_documents(membership).first()
            if to_sign is not None:
                if next_url:
                    request.session['membership_return_url'] = next_url
                messages.success(request, _("Membership request sent. Now read and sign the documents."))
                return redirect('location-sign-document', slug=location.slug, document_uuid=to_sign.uuid)
            messages.success(request, _("Membership request sent. A manager will review it."))
            if location.membership_documents.filter(is_active=True).exists():
                messages.info(request, _(
                    "Remember to print and sign the membership documents: you can download "
                    "them from \"My memberships\"."))
            return redirect(next_url or reverse('location-detail', kwargs={'slug': location.slug}))

        return self._render(request, location, form)


class ClaimMemberView(LoginRequiredMixin, View):
    """Link an unlinked Member matching the user's verified email and auto-follow the location."""

    def post(self, request, slug, member_uuid):
        location = get_object_or_404(Location, slug=slug)
        member = get_object_or_404(Member, uuid=member_uuid, location=location)
        profile = request.user.user_profile
        next_url = get_next_url(request) or reverse('location-detail', kwargs={'slug': location.slug})

        if memberships_service.claim_member(profile, member):
            request.session['prompt_push'] = True
            messages.success(
                request,
                _("Account linked as a member of %(name)s. You are now following this location too.")
                % {'name': location.name},
            )
        else:
            messages.warning(request, _("This membership record could not be linked to your account."))
        return redirect(next_url)


class DismissMemberClaimView(LoginRequiredMixin, View):
    """Hide the member claim prompt for this user and unlinked Member."""

    def post(self, request, slug, member_uuid):
        location = get_object_or_404(Location, slug=slug)
        member = get_object_or_404(Member, uuid=member_uuid, location=location)
        memberships_service.dismiss_member_claim(request.user.user_profile, member)
        next_url = get_next_url(request) or reverse('location-detail', kwargs={'slug': location.slug})
        return redirect(next_url)


class UseMemberNameView(LoginRequiredMixin, View):
    """«Yes» to using the name of the user's own member record in their profile too."""

    def post(self, request, slug, member_uuid):
        profile = request.user.user_profile
        member = get_object_or_404(Member, uuid=member_uuid, location__slug=slug, user_profile=profile)
        if not profile.has_full_name:  # never over a name written meanwhile
            memberships_service.use_member_name(profile, member)
        messages.success(
            request,
            _("Your profile now has your name: %(name)s. You can change it, and choose whether everyone sees it, "
              "in your profile.") % {'name': profile.user.get_full_name()},
        )
        return redirect(get_next_url(request) or reverse('location-detail', kwargs={'slug': slug}))


class DeclineMemberNameView(LoginRequiredMixin, View):
    """«No» to it, for every location: not asked again."""

    def post(self, request, slug, member_uuid):
        profile = request.user.user_profile
        get_object_or_404(Member, uuid=member_uuid, location__slug=slug, user_profile=profile)
        profile.member_name_declined = True
        profile.save(update_fields=['member_name_declined'])
        return redirect(get_next_url(request) or reverse('location-detail', kwargs={'slug': slug}))


# ---- Game Library Management Views ----

def _check_layout_manager(request, location):
    """Allow activities-area staff/managers, and superusers who manage events using the layout."""
    if not request.user.is_superuser:
        require_location_permission(request, location, LocationPerm.ACTIVITIES)


class LocationManageNetworksView(LoginRequiredMixin, View):
    template_name = 'locations/location_manage_networks.html'

    def _editable_affiliations(self):
        return _public_affiliations().filter(location=self.location)

    def _render(self, request, form, affiliation=None):
        context = {
            'location': self.location,
            'form': form,
            'affiliation': affiliation,
            'meta': Meta(title=_('National affiliations – %(name)s') % {'name': self.location.name}),
        }
        if affiliation is None:
            context.update({
                'affiliations': self.location.network_affiliations.select_related('network'),
                'can_add': form.is_bound or form.fields['network'].queryset.exists(),
            })
        return render(request, self.template_name, context)

    def get(self, request, slug, pk=None):
        self.location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, self.location, LocationPerm.INFO)
        if pk is None:
            return self._render(request, AddLocationNetworkForm(location=self.location))
        affiliation = get_object_or_404(self._editable_affiliations(), pk=pk)
        return self._render(request, LocationNetworkForm(instance=affiliation), affiliation)

    def post(self, request, slug, pk=None):
        self.location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, self.location, LocationPerm.INFO)
        if pk is None:
            return self._add_affiliation(request)

        with transaction.atomic():
            affiliation = get_object_or_404(self._editable_affiliations().select_for_update(), pk=pk)
            form = LocationNetworkForm(request.POST, request.FILES, instance=affiliation)
            if form.is_valid():
                if form.has_changed():
                    affiliation.save(update_fields=[*form.changed_data, 'updated_at'])
                messages.success(request, _('Affiliation updated.'))
                return redirect('location-manage-networks', slug=slug)
        return self._render(request, form, affiliation)

    def _add_affiliation(self, request):
        form = AddLocationNetworkForm(request.POST, request.FILES, location=self.location)
        if form.is_valid():
            with transaction.atomic():
                network = Network.objects.select_for_update().filter(
                    pk=form.cleaned_data['network'].pk, is_active=True,
                ).first()
                if network:
                    affiliation, created = self.location.network_affiliations.get_or_create(network=network, defaults={
                        'local_name': form.cleaned_data['local_name'],
                        'custom_logo': form.cleaned_data['custom_logo'] or '',
                    })
                    if not created:
                        messages.warning(request, _('This affiliation already exists.'))
                        return redirect('location-edit-network', slug=self.location.slug, pk=affiliation.pk)
                    messages.success(request, _('Affiliation added.'))
                    return redirect('location-manage-networks', slug=self.location.slug)
                form.add_error('network', _('This national network is no longer available.'))
        return self._render(request, form)


class LocationRemoveNetworkView(LoginRequiredMixin, View):
    def post(self, request, slug, pk):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.INFO)
        affiliation = get_object_or_404(location.network_affiliations, pk=pk)
        affiliation.delete()
        messages.success(request, _('Affiliation removed.'))
        return redirect('location-manage-networks', slug=slug)


class LocationManageGamesView(LoginRequiredMixin, View):
    """The library, for its managers: all the current games, those on loan (who has each and until
    when, the overdue first) or the withdrawn ones, searched and paged; the settings, the tags and
    the imports and exports a page each."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        open_loans = location.game_loans.filter(returned_at__isnull=True).count()
        statuses = {'': pgettext_lazy("library filter", "All")}
        if location.enable_game_loans or open_loans:
            statuses['on_loan'] = pgettext_lazy("library filter", "On loan")
        statuses['archived'] = pgettext_lazy("library filter", "Withdrawn")
        status = request.GET.get('status', '')
        if status not in statuses:
            status = ''
        q = request.GET.get('q', '').strip()
        location_games = location.location_games.filter(is_archived=status == 'archived')
        if q:  # the whole query, in the game, a tag or the owner's name («Mario Rossi»)
            matching = location_games.annotate(owner_name=Concat(
                'owner_member__first_name', Value(' '), 'owner_member__last_name')).filter(
                Q(game__name__icontains=q) | Q(tags__name__icontains=q) | Q(owner_name__icontains=q))
            location_games = location_games.filter(pk__in=matching.values('pk'))
        location_games = game_loans.with_game_loan_status(location_games.select_related(
            'game', 'owner_member').prefetch_related('tags').defer('game__description'), include_dates=True)
        if status == 'on_loan':
            location_games = location_games.filter(is_on_loan=True).order_by('loan_due_date', 'game__name', 'pk')
        else:
            location_games = location_games.order_by('game__name', 'pk')
        paginator = Paginator(location_games, LIBRARY_MANAGE_PAGE)
        page_obj = paginator.get_page(request.GET.get('page'))
        loans = {loan.location_game_id: loan for loan in game_loans.open_game_loans(
            location=location, location_game__in=[lg.pk for lg in page_obj]).select_related('member')}
        for lg in page_obj:
            lg.loan = loans.get(lg.pk)
            lg.availability = None if lg.loan else game_loans.availability(lg)
            # Why and when it was withdrawn, as its page says it
            lg.withdrawal_label = ' · '.join(filter(None, (
                lg.get_withdrawal_reason_display(), lg.withdrawn_on and date_format(lg.withdrawn_on)))) or _("Withdrawn")
        return render(request, 'locations/location_manage_games.html', {
            'location': location,
            'location_games': page_obj.object_list,
            'paginator': paginator,
            'page_obj': page_obj,
            'is_paginated': page_obj.has_other_pages(),
            'q': q,
            'statuses': statuses,
            'status': status,
            'open_loans': open_loans,
            'visibility': 'public' if location.enable_public_games else 'private',
            'tools': [  # the most used first
                {'label': _("Settings"), 'icon': 'cog',
                 'url': reverse('location-manage-games-settings', args=[slug])},
                {'label': _("Tags"), 'icon': 'tag', 'url': reverse('location-manage-game-tags', args=[slug]),
                 'count': location.game_tags.count()},
                {'label': _("Import and export"), 'icon': 'arrows',
                 'url': reverse('location-manage-games-transfer', args=[slug])},
                {'label': _("View public page") if location.enable_public_games else _("Preview"),
                 'icon': 'arrow-top-right', 'url': reverse('location-games', args=[slug])},
            ],
            'list_query': library_list_query(request.GET),
            'meta': Meta(title=_("Library – %(name)s") % {'name': location.name}),
        })


class LocationGamesTransferView(LoginRequiredMixin, View):
    """The library's seldom used tools on a page of their own: the imports, from BoardGameGeek and
    from a CSV, and the games and the loans as CSV."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        return render(request, 'locations/location_manage_games_transfer.html', {
            'location': location,
            'meta': Meta(title=_("Import and export – %(name)s") % {'name': location.name}),
        })


@method_decorator(never_cache, name='dispatch')
class LocationLibrarySettingsView(LoginRequiredMixin, View):
    """The library's settings, on one page of the management panel: whether visitors see it,
    and the loans."""

    def render_page(self, request, location, form):
        return render(request, 'locations/location_manage_library_settings.html', {
            'location': location, 'form': form,
            'meta': Meta(title=_("Library settings – %(name)s") % {'name': location.name}),
        })

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        return self.render_page(request, location, LocationLibrarySettingsForm(instance=location))

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        form = LocationLibrarySettingsForm(request.POST, instance=location)
        if not form.is_valid():
            return self.render_page(request, location, form)
        form.save(commit=False).save(update_fields=[*form.Meta.fields, 'updated_at'])
        messages.success(request, _("Library settings saved."))
        return redirect('location-manage-games', slug=slug)


class LocationGameTagsView(LoginRequiredMixin, View):
    """The library's tags, the managers' own: renamed, removed, reordered and added here."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        return render(request, 'locations/location_manage_game_tags.html', {
            'location': location,
            'tags': location.game_tags.all(),
            'tag_form': LocationGameTagForm(location=location),
            'meta': Meta(title=_("Tags – %(name)s") % {'name': location.name}),
        })


@method_decorator(never_cache, name='dispatch')
class LocationGamesView(View):
    """Browse the library, the event library's page (events/_library.html, library_context), with
    loan details for the location's active members, filtered by its public tags.
    Its managers get «Gestisci» and see it while private too."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        profile = getattr(request.user, 'user_profile', None)
        is_member = game_loans.is_active_member(location, profile)
        viewer = get_viewer(request)
        # Its library managers/staff see it even while private, with «Gestisci», unless previewing as a visitor
        can_manage = not viewer.sees_as_visitor and viewer.has_location_permission(location, LocationPerm.LIBRARY)
        if not can_manage and not game_loans.can_view_game_library(location, is_member=is_member):
            raise Http404
        member_loans = location.enable_game_loans and location.enable_member_game_loans
        context = library_context(
            request, games=location_library(location),
            entries=lambda games: location_entries(
                location, games, include_dates=is_member,
                include_borrower=is_member and location.show_game_loan_borrower,
                can_borrow=is_member and member_loans),
            tags=list(location.game_tags.filter(is_public=True)),
            filter_tag=lambda games, tag: games.filter(location_games__tags=tag),
        )
        # Back from a game to the same search, filters and page
        tag, page = context['selected_tag'], context['page_obj'].number
        back = {key: value for key, value in (
            ('q', context['q']), ('tag', tag and tag.pk), *context['filter_query'].items(),
            ('page', page if page > 1 else None)) if value}
        return render(request, 'locations/location_games.html', {
            **context,
            'location': location,
            # Who may not borrow learns why: sign in, or members only (its managers record the loans)
            'borrow_hint': (None if is_member or not member_loans or (profile and location.has_permission(profile, LocationPerm.LIBRARY))
                            else 'member' if profile else 'login'),
            'login_url': f"{reverse('login')}?{urlencode({'next': request.get_full_path()})}",
            'library_manage_url': reverse('location-manage-games', args=[slug]) if can_manage else None,
            'game_query': f"?{urlencode({'from_location': location.slug, **back})}",
            'meta': Meta(
                title=_("Library – %(name)s") % {'name': location.name},
                description=_("Board games available at %(name)s.") % {'name': location.name},
            ),
        })


def _played_games(location, today):
    """Games played at a location (past non-event tables), most played first."""
    return Game.objects.filter(
        created_tables__location=location,
        created_tables__event__isnull=True,
        created_tables__date__lt=today,
    ).annotate(
        play_count=Count('created_tables', distinct=True)
    ).defer('description').order_by('-play_count', 'name', 'pk')


def _ranked_players(location, today):
    """Players of the past non-event tables of a location whose result was recorded."""
    with_position = Player.objects.filter(
        table=OuterRef('table'), position__isnull=False).exclude(position=Table.UNSET_POSITION)
    return Player.objects.filter(
        Q(table__game_outcome__isnull=False) | Exists(with_position),
        table__location=location,
        table__event__isnull=True,
        table__date__lt=today,
    ).exclude(table__result_mode=ResultMode.NONE)


def _top_winners(location, games, today):
    """{game id: names with most wins}, ties included; same rules as the game leaderboard."""
    wins = (
        _ranked_players(location, today).filter(table__game__in=[game.pk for game in games], position=1)
        .values('table__game', 'user_profile', 'guest_profile')
        .annotate(name=Coalesce('user_profile__nickname', 'guest_profile__name'),
                  win_count=Count('table', distinct=True))
        .exclude(name__isnull=True)
        .order_by('-win_count', 'name')
    )
    most_wins, winners = {}, defaultdict(list)
    for row in wins:
        game = row['table__game']
        if row['win_count'] == most_wins.setdefault(game, row['win_count']):
            winners[game].append(row['name'])
    return winners


def _game_leaderboard(location, game, today):
    """Medal leaderboard of one game at a location: gold, silver, bronze, then most tables played.

    Users and guests are ranked separately by identity; tables without a recorded
    result are skipped. Equal players share the same rank.
    """
    criteria = ('first_place', 'second_place', 'third_place', 'play_count')
    rows = list(_ranked_players(location, today).filter(table__game=game).values('user_profile', 'guest_profile').annotate(
        name=Coalesce('user_profile__nickname', 'guest_profile__name'),
        play_count=Count('table', distinct=True),
        first_place=Count('table', filter=Q(position=1), distinct=True),
        second_place=Count('table', filter=Q(position=2), distinct=True),
        third_place=Count('table', filter=Q(position=3), distinct=True),
    ).order_by(*(f'-{field}' for field in criteria), 'name', 'user_profile', 'guest_profile'))

    users = UserProfile.objects.in_bulk([r['user_profile'] for r in rows if r['user_profile']])
    guests = GuestProfile.objects.select_related('owner').in_bulk(
        [r['guest_profile'] for r in rows if r['guest_profile']])
    for row in rows:
        row['user'] = users.get(row['user_profile'])
        row['guest'] = guests.get(row['guest_profile'])
    rows = [r for r in rows if r['user'] or r['guest']]
    previous = None
    for index, row in enumerate(rows, start=1):
        tied = previous and all(row[field] == previous[field] for field in criteria)
        row['rank'] = previous['rank'] if tied else index
        previous = row
    return rows


class LocationPlayedGamesView(View):
    """Public list of the games played at a location, each linking to its leaderboard."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug, show_most_played_games=True)
        played_games = _played_games(location, timezone.localdate())
        q = request.GET.get('q', '').strip()
        if q:
            played_games = played_games.filter(name__icontains=q)
        page_obj = Paginator(played_games, 40).get_page(request.GET.get('page'))
        return render(request, 'locations/location_played_games.html', {
            'location': location,
            'played_games': page_obj.object_list,
            'page_obj': page_obj,
            'paginator': page_obj.paginator,
            'is_paginated': page_obj.has_other_pages(),
            'q': q,
            'meta': Meta(
                title=_("Games played – %(name)s") % {'name': location.name},
                description=_("Board games played at %(name)s and their leaderboards.") % {'name': location.name},
            ),
        })


class LocationGameLeaderboardView(View):
    """Public leaderboard of one game at a location."""

    def get(self, request, slug, game_slug):
        location = get_object_or_404(
            Location, slug=slug, show_most_played_games=True, show_top_gamers=True)
        today = timezone.localdate()
        game = get_object_or_404(_played_games(location, today), slug=game_slug)
        return render(request, 'locations/location_game_leaderboard.html', {
            'location': location,
            'game': game,
            'leaderboard': _game_leaderboard(location, game, today),
            'meta': Meta(
                title=_("%(game)s leaderboard – %(name)s") % {'game': game.name, 'name': location.name},
                description=_("Who wins most at %(game)s at %(name)s.") % {'game': game.name, 'name': location.name},
            ),
        })


class AddLocationGameView(LoginRequiredMixin, View):
    """Add a game to a location's library."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        form = LocationGameForm(location=location)
        return render(request, 'locations/location_manage_game_detail.html', {
            'location': location,
            'location_game': None,
            'form': form,
            'is_new': True,
            'list_query': library_list_query(request.GET),
            'meta': Meta(title=_("Add Game – %(name)s") % {'name': location.name}),
        })

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        form = LocationGameForm(request.POST, location=location)
        if form.is_valid():
            try:
                with transaction.atomic():
                    location_game = form.save(commit=False)
                    location_game.location = location
                    location_game.save()
                    form.save_m2m()
            except IntegrityError:
                # A concurrent add or import may have inserted the same title.
                form = LocationGameForm(request.POST, location=location)
                if form.is_valid():
                    raise
            else:
                messages.success(request, _("Game «%(name)s» added to the library.") % {'name': location_game.game.name})
                return redirect('location-manage-games', slug=location.slug)
        return render(request, 'locations/location_manage_game_detail.html', {
            'location': location,
            'location_game': None,
            'form': form,
            'is_new': True,
            'list_query': library_list_query(request.GET),
            'meta': Meta(title=_("Add Game – %(name)s") % {'name': location.name}),
        })


#: How many of a game's past loans its page lists
GAME_LOAN_HISTORY = 5


@method_decorator(never_cache, name='dispatch')
class LocationGameDetailView(LoginRequiredMixin, View):
    """Edit details of a game in a location's library."""

    def render_page(self, request, location, location_game, form):
        loan = game_loans.open_game_loans(location=location, location_game=location_game).select_related('member').first()
        # The last returns; the whole history is in the loans' CSV
        returned = location_game.loans.filter(returned_at__isnull=False)
        past_loans = list(returned.select_related('member').order_by('-returned_at', '-pk')[:GAME_LOAN_HISTORY])
        return render(request, 'locations/location_manage_game_detail.html', {
            'location': location,
            'location_game': location_game,
            'loan': loan,
            'past_loans': past_loans,
            'more_past_loans': len(past_loans) == GAME_LOAN_HISTORY and returned.count() > GAME_LOAN_HISTORY,
            'has_loan_history': loan is not None or bool(past_loans),
            # A withdrawn game goes back to the withdrawn ones when it came from elsewhere
            'list_query': library_list_query(request.GET) or ('?status=archived' if location_game.is_archived else ''),
            'form': form,
            'is_new': False,
            'meta': Meta(title=_("%(game)s – %(name)s") % {'game': location_game.game.name, 'name': location.name}),
        })

    def get(self, request, slug, game_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        location_game = get_object_or_404(location.location_games.select_related('game'), uuid=game_uuid)
        return self.render_page(request, location, location_game, LocationGameForm(instance=location_game, location=location))

    def post(self, request, slug, game_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        with transaction.atomic():
            location_game = get_object_or_404(location.location_games.select_for_update(), uuid=game_uuid)
            form = LocationGameForm(request.POST, instance=location_game, location=location)
            if form.is_valid():
                form.save()
                messages.success(request, _("Game updated successfully."))
                return redirect(reverse('location-manage-games', args=[slug]) + library_list_query(request.GET))
        location_game.refresh_from_db()
        return self.render_page(request, location, location_game, form)


BGG_IMPORT_BATCH_SIZE = 10  # games per request: keeps BGG calls and cover downloads under the Heroku timeout


def _bgg_library_statuses(location, items, *, match_by_name):
    by_code, by_name = {}, {}
    matching = Q(game__bgg_code__in=[item['bgg_id'] for item in items])
    if match_by_name:
        matching |= Q(game__bgg_code__isnull=True) | Q(game__bgg_code='')
    library = location.location_games.filter(matching).order_by('is_archived').values_list(
        'game__bgg_code', 'game__name', 'is_archived',
    )
    for code, name, is_archived in library:
        status = 'archived' if is_archived else 'in_library'
        if code:
            by_code.setdefault(code, status)
        else:
            by_name.setdefault(name.lower(), status)
    return {
        item['bgg_id']: by_code.get(item['bgg_id']) or by_name.get(item['name'].lower())
        for item in items
    }


class LocationGamesBGGImportView(LoginRequiredMixin, View):
    """Preview the games a BGG user owns and pick the ones to add to the library.
    The import itself runs in batches through LocationGamesBGGImportBatchView."""
    template_name = 'locations/location_manage_games_bgg_import.html'
    match_by_name = True
    batch_url_name = 'location-games-bgg-import-batch'
    page_title = _("Import from BoardGameGeek")

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        username = request.GET.get('username', '').strip()[:64]
        items, error = None, None
        if username:
            try:
                items = fetch_bgg_collection(username)
            except BGGCollectionError as e:
                error = e.code
        return self.render_preview(request, location, items, username=username, error=error)

    def render_preview(self, request, location, items, **context):
        if items:
            statuses = _bgg_library_statuses(location, items, match_by_name=self.match_by_name)
            known_games = {game['bgg_code']: game for game in Game.objects.filter(
                bgg_code__in=statuses,
            ).order_by('-pk').values('bgg_code', 'name', 'year_published', 'is_expansion')}
            for item in items:
                bgg_id = item['bgg_id']
                status = statuses[bgg_id]
                if not self.match_by_name and bgg_id in known_games:
                    item.update(known_games[bgg_id])
                item['status'] = status or ('known' if bgg_id in known_games else 'new')
                item['can_import'] = status is None
        games = [i for i in items or [] if not i.get('is_expansion')]
        expansions = [i for i in items or [] if i.get('is_expansion')]
        return render(request, self.template_name, {
            'location': location,
            'page_title': self.page_title,
            'loaded': items is not None,
            'games': games,
            'expansions': expansions,
            'importable_count': sum(1 for i in items or [] if i['can_import']),
            'form': BGGCollectionImportForm(location=location),
            'tags': location.game_tags.all(),
            'batch_size': BGG_IMPORT_BATCH_SIZE,
            'batch_url': reverse(self.batch_url_name, args=[location.slug]),
            'meta': Meta(title=f'{self.page_title} – {location.name}'),
            **context,
        })


class LocationGamesCSVImportView(LocationGamesBGGImportView):
    match_by_name = False
    batch_url_name = 'location-games-csv-import-batch'
    page_title = _("Import from CSV")

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        return self.render_preview(request, location, None, csv_form=LocationGamesCSVImportForm())

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        form = LocationGamesCSVImportForm(request.POST, request.FILES)
        if not form.is_valid():
            return self.render_preview(request, location, None, csv_form=form)
        items, missing_lines, invalid_lines = form.cleaned_data['csv_file']
        return self.render_preview(request, location, items, csv_form=form,
                                   missing_lines=missing_lines, invalid_lines=invalid_lines,
                                   missing_lines_text=_csv_line_list(missing_lines),
                                   invalid_lines_text=_csv_line_list(invalid_lines))


CSV_REPORTED_LINES = 20


def _csv_line_list(lines):
    text = ', '.join(str(line) for line in lines[:CSV_REPORTED_LINES])
    return f'{text}, …' if len(lines) > CSV_REPORTED_LINES else text


class LocationGamesBGGImportBatchView(LoginRequiredMixin, View):
    """Add a batch of BGG games to the library. POST: the BGGCollectionImportForm
    fields plus `items`, a JSON list of {bgg_id, name}. Games already in the
    library are left untouched."""
    match_by_name = True

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        form = BGGCollectionImportForm(request.POST, location=location)
        try:
            payload = json.loads(request.POST.get('items', ''))
        except ValueError:
            payload = None
        if not isinstance(payload, list) or not 0 < len(payload) <= BGG_IMPORT_BATCH_SIZE or not form.is_valid():
            return JsonResponse({'error': 'invalid'}, status=400)
        items_by_code = {}
        for item in payload:
            code = normalize_bgg_id(item.get('bgg_id')) if isinstance(item, dict) else None
            if code is None:
                return JsonResponse({'error': 'invalid'}, status=400)
            name = str(item.get('name') or '')[:255] if self.match_by_name else ''
            items_by_code.setdefault(code, {'bgg_id': code, 'name': name})
        items = list(items_by_code.values())

        statuses = _bgg_library_statuses(location, items, match_by_name=self.match_by_name)
        eligible = [item for item in items if statuses[item['bgg_id']] is None]
        try:
            games = import_games_from_bgg(eligible) if eligible else {}
        except Exception as e:
            logger.warning(f'BGG collection import failed for {location.slug}: {e}')
            return JsonResponse({'error': 'bgg'}, status=502)

        data = form.cleaned_data
        added, skipped, archived, failed = [], [], [], []
        with transaction.atomic():
            # Recheck after fetching from BGG in case another batch added these IDs.
            Location.objects.select_for_update(no_key=True).only('pk').get(pk=location.pk)
            current_statuses = _bgg_library_statuses(location, items, match_by_name=self.match_by_name)
            new_entries = []
            for bgg_id in items_by_code:
                status = current_statuses[bgg_id] or statuses[bgg_id]
                game = games.get(bgg_id)
                if status == 'archived':
                    archived.append(bgg_id)
                elif status == 'in_library':
                    skipped.append(bgg_id)
                elif game is None:
                    failed.append(bgg_id)
                else:
                    entry, created = LocationGame.objects.get_or_create(location=location, game=game, defaults={
                        'ownership': data['ownership'],
                        'owner_member': data['owner_member'],
                        'physical_location': data['physical_location'],
                    })
                    if created:
                        new_entries.append(entry)
                        added.append(bgg_id)
                    elif entry.is_archived:
                        archived.append(bgg_id)
                    else:
                        skipped.append(bgg_id)
            if new_entries and data['tag_name']:
                tag = location.game_tags.filter(name__iexact=data['tag_name']).first()
                if tag is None:
                    order = (location.game_tags.aggregate(m=Max('order'))['m'] or 0) + 1
                    tag = LocationGameTag.objects.create(location=location, name=data['tag_name'], order=order)
                tag.games.add(*new_entries)
        return JsonResponse({'added': added, 'skipped': skipped, 'archived': archived, 'failed': failed})


class LocationGameTagAddView(LoginRequiredMixin, View):
    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        form = LocationGameTagForm(request.POST, location=location)
        if form.is_valid():
            tag = form.save(commit=False)
            tag.location = location
            tag.order = (location.game_tags.aggregate(m=Max('order'))['m'] or 0) + 1
            tag.save()
            messages.success(request, _("Tag added."))
        else:
            messages.error(request, ' '.join(form.errors.get('name', [])))
        return redirect('location-manage-game-tags', slug=location.slug)


class LocationGameTagUpdateView(LoginRequiredMixin, View):
    def post(self, request, slug, pk):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        tag = get_object_or_404(LocationGameTag, pk=pk, location=location)
        form = LocationGameTagForm(request.POST, instance=tag, location=location)
        if form.is_valid():
            form.save()
            messages.success(request, _("Tag updated."))
        else:
            messages.error(request, ' '.join(form.errors.get('name', [])))
        return redirect('location-manage-game-tags', slug=location.slug)


class LocationGameTagDeleteView(LoginRequiredMixin, View):
    def post(self, request, slug, pk):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        LocationGameTag.objects.filter(pk=pk, location=location).delete()
        messages.success(request, _("Tag removed."))
        return redirect('location-manage-game-tags', slug=location.slug)


class LocationGameTagsReorderView(LoginRequiredMixin, View):
    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        return reorder(request, location.game_tags.all(), key='tags')


@method_decorator(never_cache, name='dispatch')
class LocationGameArchiveView(LoginRequiredMixin, View):
    def render_page(self, request, location, location_game, form=None, *, restore=False):
        template = 'locations/location_game_restore.html' if restore else 'locations/location_game_withdrawal.html'
        return render(request, template, {
            'location': location, 'location_game': location_game, 'form': form,
            'withdrawal_version': location_game.updated_at.isoformat(),
        })

    def get(self, request, slug, game_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        location_game = get_object_or_404(location.location_games.select_related('game'), uuid=game_uuid)
        action = request.GET.get('action', 'update' if location_game.is_archived else 'archive')
        if action not in ('archive', 'update', 'restore'):
            return HttpResponse(status=400)
        expects_archived = action in ('update', 'restore')
        if location_game.is_archived != expects_archived:
            return redirect('location-game-detail', slug=slug, game_uuid=game_uuid)
        if action == 'restore':
            return self.render_page(request, location, location_game, restore=True)
        if action == 'archive' and game_loans.open_game_loans(location_game=location_game).exists():
            messages.error(request, _('Record the return before withdrawing this game.'))
            return redirect('location-game-detail', slug=slug, game_uuid=game_uuid)
        initial = None
        if action == 'update':
            initial = {field: getattr(location_game, field) for field in LocationGameWithdrawalForm.base_fields}
        form = LocationGameWithdrawalForm(initial=initial)
        return self.render_page(request, location, location_game, form)

    def post(self, request, slug, game_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        action = request.POST.get('action')
        if action not in ('archive', 'update', 'restore'):
            return HttpResponse(status=400)

        with transaction.atomic():
            location_game = get_object_or_404(location.location_games.select_for_update(), uuid=game_uuid)
            expects_archived = action in ('update', 'restore')
            if location_game.is_archived != expects_archived:
                return redirect('location-game-detail', slug=slug, game_uuid=game_uuid)
            if action == 'restore' and request.POST.get('confirmed') != 'yes':
                return self.render_page(request, location, location_game, restore=True)
            if action in ('update', 'restore') and (
                request.POST.get('withdrawal_version') != location_game.updated_at.isoformat()
            ):
                messages.error(request, _('This entry has changed. Reload it before saving.'))
                return redirect('location-game-detail', slug=slug, game_uuid=game_uuid)
            if action == 'restore':
                details = {}
                message = _('Game restored to the library.')
            else:
                if action == 'archive' and game_loans.open_game_loans(location_game=location_game).exists():
                    messages.error(request, _('Record the return before withdrawing this game.'))
                    return redirect('location-game-detail', slug=slug, game_uuid=game_uuid)
                form = LocationGameWithdrawalForm(request.POST)
                if not form.is_valid():
                    return self.render_page(request, location, location_game, form)
                details = form.cleaned_data
                message = _('Withdrawal details updated.') if action == 'update' else _('Game withdrawn from the library.')
            location.location_games.filter(pk=location_game.pk).update(
                is_archived=action != 'restore', updated_at=timezone.now(), **details,
            )
        messages.success(request, message)
        return redirect('location-game-detail', slug=slug, game_uuid=game_uuid)


class DeleteLocationGameView(LoginRequiredMixin, View):
    """Remove a game from a location's library."""

    def post(self, request, slug, game_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        try:
            with transaction.atomic():
                location_game = get_object_or_404(location.location_games.select_for_update(), uuid=game_uuid)
                if location_game.is_archived:
                    messages.error(request, _('Restore the game before deleting its entry.'))
                    return redirect('location-game-detail', slug=slug, game_uuid=game_uuid)
                game_name = location_game.game.name
                location_game.delete()
        except RestrictedError:
            messages.error(request, _("This game cannot be removed because it has loan history."))
            return redirect('location-game-detail', slug=slug, game_uuid=game_uuid)
        messages.success(request, _("Game «%(name)s» removed from the library.") % {'name': game_name})
        return redirect(reverse('location-manage-games', args=[slug]) + library_list_query(request.GET))


# ---- Play Area Management Views ----

class LocationLayoutOwner(LoginRequiredMixin):
    """A location's areas and stations: for its managers, and superusers (_check_layout_manager)."""
    owner_field = 'location'

    def get_owner(self):
        location = get_object_or_404(Location, slug=self.kwargs['slug'])
        _check_layout_manager(self.request, location)
        return location


class LocationAreas(LocationLayoutOwner):
    kind = AREAS


class LocationManageAreasView(LocationAreas, OrderedItemsView):
    """List, add and reorder the location's play areas (rooms, zones)."""


class LocationManageAreaDeleteView(LocationAreas, OrderedItemDeleteView):
    pass


class LocationManageAreasReorderView(LocationAreas, OrderedItemsReorderView):
    pass


# ---- Station Management Views ----

class LocationVenueLayoutRequestsView(LoginRequiredMixin, View):
    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        _check_layout_manager(request, location)
        requests = location.venue_layout_requests.select_related('organizer_location').prefetch_related('dates')
        paginator = Paginator(requests.order_by('venue_layout_approved', 'name', 'pk'), 24)
        page_obj = paginator.get_page(request.GET.get('page'))
        return render(request, 'locations/location_venue_layout_requests.html', {
            'location': location, 'page_obj': page_obj, 'paginator': paginator,
            'is_paginated': page_obj.has_other_pages(),
        })


class LocationVenueLayoutDecisionView(LoginRequiredMixin, View):
    @transaction.atomic
    def post(self, request, slug, pk):
        location = get_object_or_404(Location, slug=slug)
        _check_layout_manager(request, location)
        event = get_object_or_404(Event.objects.select_for_update(), pk=pk,
                                  venue_location=location, venue_layout_requested_from=location)
        action = request.POST.get('action')
        if action == 'approve' and not event.venue_layout_approved:
            event.venue_layout_approved = True
            message = _('Venue layout approved for this event.')
        elif action == 'decline' and not event.venue_layout_approved:
            event.venue_layout_requested_from = None
            message = _('Venue layout request declined.')
        elif action == 'revoke' and event.venue_layout_approved:
            event.layout_mode = Event.LayoutMode.EVENT
            event.venue_layout_approved = False
            event.venue_layout_requested_from = None
            message = _('Venue layout approval revoked.')
        elif action in ('approve', 'decline', 'revoke'):
            # Submitted twice, or from a stale page: the list shows the current state.
            return redirect('location-venue-layout-requests', slug=location.slug)
        else:
            return HttpResponseBadRequest()
        try:
            event.save(update_fields=['venue_layout_approved', 'venue_layout_requested_from', 'layout_mode', 'updated_at'])
        except ValidationError:
            messages.error(request, _('The organizer must reassign the upcoming sessions before you revoke access.'))
        else:
            messages.success(request, message)
        return redirect('location-venue-layout-requests', slug=location.slug)


class LocationFestivalInvitationsView(LoginRequiredMixin, View):
    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        _check_layout_manager(request, location)
        invitations = (
            FestivalLinkRequest.objects.awaiting_answer()
            .filter(initiated_by=FestivalLinkRequest.FESTIVAL, event__organizer_location=location)
            .select_related('festival__venue_location', 'event', 'created_by')
            .prefetch_related('festival__dates')
        )
        paginator = Paginator(invitations, 24)
        page_obj = paginator.get_page(request.GET.get('page'))
        return render(request, 'locations/location_festival_invitations.html', {
            'location': location, 'page_obj': page_obj, 'paginator': paginator,
            'is_paginated': page_obj.has_other_pages(),
            'meta': Meta(title=f"{_('Festival invitations')} – {location.name}"),
        })


class LocationFestivalInvitationDecisionView(LoginRequiredMixin, View):
    """Answer a festival invitation from the location's page: once accepted, on to the linked event."""

    def post(self, request, slug, pk):
        location = get_object_or_404(Location, slug=slug)
        _check_layout_manager(request, location)
        invitation = get_object_or_404(
            FestivalLinkRequest.objects.select_related('event'),
            pk=pk, initiated_by=FestivalLinkRequest.FESTIVAL, event__organizer_location=location,
        )
        response = answer_link_request(request, invitation, FestivalLinkRequest.EVENT)
        if response:
            return response
        invitation.event.refresh_from_db(fields=['festival'])
        if invitation.event.festival_id:
            return redirect('event-manage-festival', slug=invitation.event.slug)
        return redirect('location-festival-invitations', slug=location.slug)


class LocationStations(LocationLayoutOwner):
    kind = STATIONS


class LocationManageStationsView(LocationStations, OrderedItemsView):
    """List, add and reorder the location's physical stations (Table 1, 2, ...)."""
    can_hide = True
    edit_url, assign_url = 'location-manage-station-edit', 'location-manage-station-assignment'


class LocationManageStationEditView(LoginRequiredMixin, View):
    """Rename a station or move it to another play area."""
    template_name = 'locations/location_manage_station_edit.html'

    def _render(self, request, location, station, form):
        return render(request, self.template_name, {
            'location': location,
            'station': station,
            'form': form,
            'meta': Meta(title=_("Stations – %(name)s") % {'name': location.name}),
        })

    def get(self, request, slug, pk):
        location = get_object_or_404(Location, slug=slug)
        _check_layout_manager(request, location)
        station = get_object_or_404(PhysicalTable, pk=pk, location=location)
        return self._render(request, location, station, PhysicalTableForm(instance=station, location=location))

    def post(self, request, slug, pk):
        location = get_object_or_404(Location, slug=slug)
        _check_layout_manager(request, location)
        station = get_object_or_404(PhysicalTable, pk=pk, location=location)
        form = PhysicalTableForm(request.POST, instance=station, location=location)
        if form.is_valid():
            form.save()
            messages.success(request, _("Station updated."))
            return redirect('location-manage-stations', slug=location.slug)
        return self._render(request, location, station, form)


class LocationManageStationDeleteView(LocationStations, OrderedItemDeleteView):
    pass


class LocationManageStationsReorderView(LocationStations, OrderedItemsReorderView):
    pass


class LocationManageStationAssignmentView(LoginRequiredMixin, View):
    """Upcoming tables of the location, each with a station picker: the location
    staff can assign the games to their stations. Optional: tables without a
    station are fine. Overlapping bookings of a station are flagged, not blocked."""
    template_name = 'locations/location_manage_station_assignment.html'

    def _tables(self, location):
        return (
            Table.objects.filter(location=location, event__isnull=True, date__gte=timezone.localdate())
            .exclude(status=Table.CLOSED)
            .select_related('game', 'author', 'play_area', 'physical_table', 'physical_table__play_area')
            .order_by('date', 'time')
        )

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        _check_layout_manager(request, location)
        tables = list(self._tables(location))
        conflict_ids = station_conflict_ids(tables)
        unassigned_only = request.GET.get('unassigned') == '1'
        shown = [t for t in tables if not t.physical_table_id] if unassigned_only else tables
        days = defaultdict(list)
        for table in shown:
            days[table.date].append(table)
        return render(request, self.template_name, {
            'location': location,
            'stations': location.physical_tables.select_related('play_area'),
            'days': sorted(days.items()),
            'conflict_ids': conflict_ids,
            'unassigned_only': unassigned_only,
            'unassigned_count': sum(1 for t in tables if not t.physical_table_id),
            'meta': Meta(title=_("Assign stations – %(name)s") % {'name': location.name}),
        })

    def post(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        _check_layout_manager(request, location)
        table = get_object_or_404(self._tables(location), pk=request.POST.get('table'))
        station_id = request.POST.get('physical_table')
        if station_id:
            station = get_object_or_404(PhysicalTable, pk=station_id, location=location)
            # The table follows the station's area, so the two never disagree.
            table.physical_table, table.play_area = station, station.play_area
        else:
            table.physical_table = None
        table.save(update_fields=['physical_table', 'play_area', 'updated_at'])

        if not warn_station_conflict(request, table):
            messages.success(request, _("Station of «%(title)s» updated.") % {'title': table.display_title})
        url = reverse('location-manage-station-assignment', kwargs={'slug': location.slug})
        if request.POST.get('unassigned') == '1':
            url += '?unassigned=1'
        return redirect(f"{url}#table-{table.pk}")


class LocationManageWidgetView(LoginRequiredMixin, View):
    """Show embeddable widget snippet for a location."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.INFO)
        return render(request, 'locations/location_manage_widget.html', {
            'location': location,
            'meta': Meta(title=_("Widget – %(name)s") % {'name': location.name}),
        })


class LocationManageTelegramView(LoginRequiredMixin, View):
    """Telegram bot configuration for a location."""

    def get(self, request, slug):
        from django.conf import settings as django_settings
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.INFO)
        configs = location.telegram_configs.filter(active=True)
        from webapp.services.telegram import miniapp_link
        return render(request, 'locations/location_manage_telegram.html', {
            'location': location,
            'configs': configs,
            'bot_username': django_settings.TELEGRAM_BOT_USERNAME,
            'miniapp_link': miniapp_link(location),
            'meta': Meta(title=_("Telegram – %(name)s") % {'name': location.name}),
        })


class DisconnectTelegramGroupView(LoginRequiredMixin, View):
    """Deactivate a Telegram group config for a location."""

    def post(self, request, slug, config_id):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.INFO)
        TelegramGroupConfig.objects.filter(id=config_id, location=location).update(active=False)
        return redirect('location-manage-telegram', slug=slug)


class LocationManageTableSummaryView(LoginRequiredMixin, View):
    """Generate a copy-pasteable status message for tables in a date range."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.ACTIVITIES)

        today = date.today()
        date_from_str = request.GET.get('date_from', '')
        date_to_str = request.GET.get('date_to', '')

        try:
            date_from = date.fromisoformat(date_from_str) if date_from_str else today
        except ValueError:
            date_from = today
        try:
            date_to = date.fromisoformat(date_to_str) if date_to_str else date_from
        except ValueError:
            date_to = date_from

        if date_to < date_from:
            date_to = date_from

        submitted = bool(request.GET)
        show_full = request.GET.get('show_full') == 'on' if submitted else True
        show_closed = request.GET.get('show_closed') == 'on' if submitted else True
        show_names = request.GET.get('show_names') == 'on' if submitted else False
        show_links = request.GET.get('show_links') == 'on' if submitted else False

        tables = (
            Table.objects
            .filter(location=location, date__gte=date_from, date__lte=date_to)
            .select_related('game')
            .prefetch_related(
                Prefetch(
                    'player_set',
                    queryset=Player.objects.select_related('user_profile__user', 'guest_profile__owner'),
                )
            )
            .order_by('date', 'time')
        )

        location_url = request.build_absolute_uri(reverse('location-detail', args=[location.slug]))
        message_text = self._build_message(
            list(tables), date_from, date_to, show_full, show_closed, show_names, show_links, location_url,
            request.build_absolute_uri,
        )

        return render(request, 'locations/location_manage_table_summary.html', {
            'location': location,
            'date_from': date_from.isoformat(),
            'date_to': date_to.isoformat(),
            'show_full': show_full,
            'show_closed': show_closed,
            'show_names': show_names,
            'show_links': show_links,
            'message_text': message_text,
            'meta': Meta(title=_("Table summary – %(name)s") % {'name': location.name}),
        })

    def _build_message(self, tables, date_from, date_to, show_full, show_closed, show_names, show_links,
                       location_url, absolute_uri):
        lines = []

        if date_from == date_to:
            lines.append(gettext('Tables of %(date)s') % {'date': date_from.strftime('%d/%m/%Y')})
        else:
            lines.append(gettext('Tables from %(date_from)s to %(date_to)s') % {
                'date_from': date_from.strftime('%d/%m/%Y'),
                'date_to': date_to.strftime('%d/%m/%Y'),
            })

        active_tables = [t for t in tables if t.status in (Table.OPEN, Table.ONGOING)]
        closed_tables = [t for t in tables if t.status == Table.CLOSED]

        def table_label(t):
            name = t.game.name if t.game else (t.title if t.title else gettext('Table'))
            return f'*{name}*'

        def fmt_players(t):
            names = [p.display_name for p in t.player_set.all()]
            return ', '.join(names) if names else '–'

        def fmt_seats(t):
            # Unlimited tables have no seat cap: show only who joined
            if t.unlimited_seats:
                return ngettext('%(counter)s player', '%(counter)s players', t.total_players) % {
                    'counter': t.total_players}
            return gettext('%(occupied)s/%(max)s seats') % {'occupied': t.total_players, 'max': t.max_players}

        def append_table(t, line):
            lines.append(line)
            if show_links:
                lines.append(absolute_uri(t.get_absolute_url()))

        available_tables = [t for t in active_tables if t.unlimited_seats or t.total_players < t.max_players]
        full_tables = [t for t in active_tables if not t.unlimited_seats and t.total_players >= t.max_players]

        if available_tables:
            lines.append('')
            lines.append(gettext('🟢 Available seats:'))
            for t in available_tables:
                line = f'• {table_label(t)}: {fmt_seats(t)}'
                if show_names:
                    line += f' – {fmt_players(t)}'
                append_table(t, line)

        if show_full and full_tables:
            lines.append('')
            lines.append(gettext('🟡 Full tables:'))
            for t in full_tables:
                line = f'• {table_label(t)}: {fmt_seats(t)}'
                if show_names:
                    line += f' – {fmt_players(t)}'
                append_table(t, line)

        if show_closed and closed_tables:
            lines.append('')
            lines.append(gettext('🔴 Closed tables:'))
            for t in closed_tables:
                line = f'• {table_label(t)}'
                if show_names:
                    line += f': {fmt_players(t)}'
                append_table(t, line)

        if not active_tables and not closed_tables:
            lines.append('')
            lines.append(gettext('No tables found for this period.'))

        lines.append('')
        lines.append(gettext('Join a table: %(url)s') % {'url': location_url})

        return '\n'.join(lines)


class DownloadGamesCSVView(LoginRequiredMixin, View):
    """Download a CSV of all games in a location's library."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="games-{location.slug}.csv"'
        response.write('\ufeff')  # BOM for Excel UTF-8

        writer = csv_export.writer(response)
        writer.writerow([
            _('Game'), _('Tags'), _('Ownership'), _('Owner Member'), _('Physical Location'), _('Notes'),
            _('BGG ID'),
        ])

        location_games = location.location_games.filter(is_archived=False).select_related('game', 'owner_member').prefetch_related('tags')
        for lg in location_games:
            writer.writerow([
                lg.game.name,
                ', '.join(tag.name for tag in lg.tags.all()),
                lg.get_ownership_display(),
                str(lg.owner_member) if lg.owner_member else '',
                lg.get_physical_location_display(),
                lg.notes,
                lg.game.bgg_code,
            ])

        return response


class LocationCalendarView(View):
    """Calendar view: physical tables × days. Mock data — no DB changes."""

    template_name = 'locations/location_calendar.html'

    _MOCK_TABLES = [
        {'id': 1, 'nome': 'Tavolo 1', 'sala': 'Sala Grande'},
        {'id': 2, 'nome': 'Tavolo 2', 'sala': 'Sala Grande'},
        {'id': 3, 'nome': 'Tavolo 3', 'sala': 'Sala Grande'},
        {'id': 4, 'nome': 'Tavolo 4', 'sala': 'Sala Grande'},
        {'id': 5, 'nome': 'Tavolo 5', 'sala': 'Sala Grande'},
    ]

    _MOCK_SESSION_DURATION_H = 3  # assumed duration for overlap check

    @staticmethod
    def _times_overlap(t1, t2, duration_h):
        from datetime import datetime as dt
        d1 = dt(2000, 1, 1, t1.hour, t1.minute)
        d2 = dt(2000, 1, 1, t2.hour, t2.minute)
        return abs((d1 - d2).total_seconds()) / 3600 < duration_h

    def _assign_sessions_to_tables(self, sessions_by_date):
        """Greedy: assign each session to the first physical table with no time conflict."""
        assignment = defaultdict(list)
        dur = self._MOCK_SESSION_DURATION_H
        for day, sessions in sessions_by_date.items():
            for session in sorted(sessions, key=lambda s: s.time):
                for pt in self._MOCK_TABLES:
                    existing = assignment[(pt['id'], day)]
                    if not any(self._times_overlap(session.time, e.time, dur) for e in existing):
                        existing.append(session)
                        break
        return assignment

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        if not location.enable_calendar:
            raise Http404
        today = date.today()
        monday = today - timedelta(days=today.weekday())
        dates = [monday + timedelta(days=i) for i in range(35)]  # 5 weeks

        # Real sessions from DB
        sessions_qs = Table.objects.filter(
            location=location,
            date__gte=dates[0],
            date__lte=dates[-1],
        ).select_related('game').order_by('date', 'time')
        sessions_by_date = defaultdict(list)
        for s in sessions_qs:
            sessions_by_date[s.date].append(s)

        assignment = self._assign_sessions_to_tables(sessions_by_date)

        # Date headers
        date_headers = []
        prev_month = None
        for d in dates:
            date_headers.append({
                'date': d,
                'is_today': d == today,
                'is_weekend': d.weekday() >= 5,
                'month_changed': d.month != prev_month,
            })
            prev_month = d.month

        # Grid rows
        rows = []
        for pt in self._MOCK_TABLES:
            cells = []
            for dh in date_headers:
                d = dh['date']
                cells.append({
                    'sessions': assignment.get((pt['id'], d), []),
                    'is_today': dh['is_today'],
                    'is_weekend': dh['is_weekend'],
                    'month_changed': dh['month_changed'],
                    'date': d,
                })
            rows.append({'table': pt, 'cells': cells})

        is_manager = (
            request.user.is_authenticated
            and location.has_permission(request.user.user_profile, LocationPerm.ACTIVITIES)
        )

        return render(request, self.template_name, {
            'location': location,
            'date_headers': date_headers,
            'rows': rows,
            'today': today,
            'is_manager': is_manager,
            'meta': Meta(title=_('Calendar – %(name)s') % {'name': location.name}),
        })
