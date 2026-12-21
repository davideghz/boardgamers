import datetime
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.gis.measure import Distance
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models.deletion import RestrictedError
from django.db.models import Prefetch, Q
from django.db.models.functions import Lower
from django.forms import inlineformset_factory
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from urllib.parse import urlencode
from django.utils import timezone
from django.utils.translation import gettext_lazy as _, ngettext
from django.views import generic, View
from django.views.decorators.http import require_POST
from meta.views import Meta

from webapp.forms import TableForm, TableLinkFormSet, TableDuplicateForm, DuplicateTableLinkForm, CommentForm, AddTablePlayerForm, \
    CreatableLocationPickerWidget
from webapp.messages import MSG_VERIFY_EMAIL_BEFORE_PROCEEDING
from webapp.models import Event, Game, Table, TableLink, Comment, Player, UserProfile, Location, CommentType, GuestProfile, LocationAccess, \
    GameOutcome, PlayerOutcome, ResultMode
from webapp.services.duplication import MAX_DUPLICATES
from webapp.services.event_games import event_picker_games, location_picker_games
from webapp.services.station_conflicts import station_conflict_ids
from webapp.services.viewer import get_viewer
from webapp.templatetags.custom_tags import appointment_summary
from webapp.services.tables import (
    TableActionError, add_guest, can_comment, can_delete_comment, can_duplicate_table, can_moderate_comments, can_edit_leaderboard, can_manage_roster,
    comment_badges, duplicate_draft, duplicate_table, is_table_host, join_table,
    can_change_result_mode, leaderboard_turned_off, leave_table, remove_guest, save_table_result, set_member_names,
)
from webapp.views.decorators import only_author_or_admin_can_edit, only_admin_can_edit_closed_table, author_or_admin_required


class IsAuthorOrAdminTestMixin(UserPassesTestMixin):
    def test_func(self):
        obj = self.get_object()
        user = self.request.user
        if obj.author.user == user or user.is_superuser:
            return True
        location = getattr(obj, 'location', None)
        if location and user.is_authenticated:
            up = user.user_profile
            if location.is_manager(up):
                return True
        return False


class IsNotClosedMixin(UserPassesTestMixin):
    """
    Impedisce l'accesso (GET/POST) se l'oggetto è in stato CLOSED.
    Da usare insieme a IsAuthorOrAdminTestMixin.
    """
    closed_status = Table.CLOSED  # così è override-abile se mai cambiasse

    def test_func(self):
        obj = self.get_object()
        return obj.status != self.closed_status

    def handle_no_permission(self):
        # Se oggetto esiste ed è chiuso, rendi chiaro il motivo
        obj = getattr(self, "object", None)
        if obj and obj.status == self.closed_status:
            raise PermissionDenied("Non è possibile eliminare un tavolo chiuso.")
        return super().handle_no_permission()


def _leaderboard_context(table, players, profile, can_edit):
    """What the leaderboard section shows (read view) and the editor's initial data."""
    is_set = Table.is_position_set
    mode = table.result_mode
    ranked = [p for p in players if is_set(p.position)]
    if mode == ResultMode.NONE:
        compiled = True
    elif mode == ResultMode.COOP:
        compiled = table.game_outcome is not None
    elif mode == ResultMode.FFA:
        compiled = bool(ranked) or table.game_outcome == GameOutcome.LOST
    elif mode == ResultMode.TEAMS:
        compiled = bool(ranked)
    else:
        compiled = bool(ranked)  # legacy rows without a mode (should not exist after the backfill)
        mode = ResultMode.FFA if compiled else None

    # Player.score is not nullable: 0 means "not entered" unless someone scored something.
    show_scores = any(p.score for p in players)
    ordered = sorted(ranked, key=lambda p: p.position)
    teams = []
    if mode == ResultMode.TEAMS:
        for p in ordered:
            if not teams or teams[-1]['label'] != p.team:
                teams.append({'label': p.team, 'position': p.position, 'score': p.score, 'members': []})
            teams[-1]['members'].append(p)
    suggested = table.game.default_result_mode if table.game_id else ResultMode.NONE

    editor = None
    if can_edit:
        editor = {
            'saveUrl': reverse('table-save-result', args=[table.slug]),
            'contactsUrl': (reverse('contacts') + '?' + urlencode({'topic': 'result-mode', 'game': table.game.slug})
                            if table.game_id else None),
            'canChangeMode': can_change_result_mode(profile, table),
            'suggested': suggested,
            'effective': table.effective_result_mode,
            'saved': {
                'result_mode': mode, 'game_outcome': table.game_outcome, 'coop_score': table.coop_score,
            } if compiled else None,
            'players': [{
                'id': p.pk,
                'name': p.guest_profile.name if p.guest_profile_id else (p.user_profile.nickname if p.user_profile_id else '—'),
                'guestOf': p.guest_profile.owner.nickname if p.guest_profile_id else None,
                'fullName': p.shown_full_name,
                'position': p.position if is_set(p.position) else None,
                'score': p.score if show_scores else None,
                'team': p.team,
            } for p in players],
        }
    return {
        'compiled': compiled,
        # Saved as "no leaderboard", or not filled in and the game suggests none.
        'no_leaderboard': mode == ResultMode.NONE or (not compiled and table.effective_result_mode == ResultMode.NONE),
        'mode': mode,
        'mode_label': ResultMode(mode).label if mode else '',
        'game_outcome': table.game_outcome,
        'coop_score': table.coop_score,
        'rows': ordered,
        'unranked': [p for p in players if not is_set(p.position)],
        'all_players': players,
        'teams': teams,
        'draw': bool(ranked) and all(p.outcome == PlayerOutcome.DRAW for p in ranked),
        'show_scores': show_scores,
        'can_change_mode': bool(profile) and can_change_result_mode(profile, table),
        'editor': editor,
    }


class CommentPostMixin:
    """Posting a comment from the page it goes on: a table's (in `table`) or an event's (in
    `event`), named by `comment_field`; who may is the subclass's `can_comment`."""
    comment_field = None

    def can_comment(self, profile):
        raise NotImplementedError

    def get_comment_redirect(self):
        raise NotImplementedError

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if 'comment_form' in request.POST:
            profile = request.user.user_profile if request.user.is_authenticated else None
            if not self.can_comment(profile):
                raise PermissionDenied
            form = CommentForm(request.POST)
            if form.is_valid():
                comment = form.save(commit=False)
                setattr(comment, self.comment_field, self.object)
                comment.author = profile
                comment.save()
                return self.get_comment_redirect()
        context = self.get_context_data(object=self.object)
        return self.render_to_response(context)


class BaseTableDetailView(CommentPostMixin, generic.DetailView):
    """Shared logic for both location-table and event-table detail pages."""
    model = Table
    comment_field = 'table'

    def get_queryset(self):
        comments_prefetch = Prefetch('comments', queryset=Comment.objects.select_related('author', 'author__user'))
        return super().get_queryset().visible_to(self.request.user).prefetch_related(comments_prefetch)

    def can_comment(self, profile):
        return can_comment(profile, self.object)

    def get_context_data(self, **kwargs):
        table = self.get_object()

        if self.request.user.is_authenticated:
            self.request.user.user_profile.notifications.filter(
                Q(notification_type='new_comment') & Q(table=table)
            ).update(is_read=True)

        max_players = table.max_players
        external_players = table.external_players
        today = timezone.localdate()

        players = list(Player.objects.filter(table=table).select_related(
            'user_profile__user', 'guest_profile', 'guest_profile__owner'
        ).order_by('position'))
        current_players = len(players) + external_players

        profile = self.request.user.user_profile if self.request.user.is_authenticated else None
        set_member_names([(table, players)], get_viewer(self.request).member_location_ids)
        # Reused by the subclasses for their own manager checks
        self.is_table_host = is_table_host(profile, table)
        comments = list(table.comments.all())
        badges = comment_badges(table, comments)
        can_moderate = can_moderate_comments(profile, table=table, is_manager=self.is_table_host)
        for comment in comments:
            comment.badge = badges.get(comment.author_id)
            comment.can_delete = can_delete_comment(profile, comment, can_moderate)
        user_can_edit_leaderboard = can_edit_leaderboard(profile, table)
        leaderboard = _leaderboard_context(table, players, profile, user_can_edit_leaderboard)
        leaderboard_visible = leaderboard['compiled']
        # Every table with a game has a leaderboard section ("none" ones say so); results always show.
        leaderboard_enabled = leaderboard_visible or bool(table.game_id)
        leaderboard_hidden = leaderboard_turned_off(table)  # the event switched it off: no section at all
        if leaderboard_hidden:
            leaderboard_enabled = leaderboard_visible = False

        # The guest picker items (see search_picker.js), None when the user can't bring guests
        user_available_guests = None
        user_has_guests = False
        if (self.request.user.is_authenticated and
                table.status == Table.OPEN and
                (can_manage_roster(profile, table)
                 or Player.objects.filter(table=table, user_profile=profile).exists())):
            already_at_table = [p.guest_profile_id for p in players if p.guest_profile_id]
            guests = GuestProfile.objects.filter(owner=self.request.user.user_profile)
            user_has_guests = guests.exists()
            user_available_guests = [{'id': guest.id, 'title': guest.name}
                                     for guest in guests.exclude(id__in=already_at_table)]

        table_data = table.structured_data(self.request)
        context = super().get_context_data(**kwargs)
        summary = appointment_summary('table', table, viewer=get_viewer(self.request), banner=True)
        context.update({
            'comment_form': CommentForm(),
            'can_comment': can_comment(profile, table, is_host=self.is_table_host),
            'is_player': bool(profile) and any(p.user_profile_id == profile.pk for p in players),
            'just_joined': self.request.session.pop('table_just_joined', None) == table.pk,
            'login_url': f"{reverse('login')}?{urlencode({'next': self.request.path})}",
            'comments': comments,
            # A late start can still be live after midnight.
            'table_past': table.date < today and table.computed_table_status() == Table.CLOSED,
            'available_seats': max_players - current_players,
            'available_seats_range': range(max(0, max_players - current_players)),
            'current_players': current_players,
            'availability_percent': round(current_players / max_players * 100),
            'today': today,
            'players': players,
            'leaderboard_enabled': leaderboard_enabled,
            'leaderboard_visible': leaderboard_visible,
            'leaderboard_hidden': leaderboard_hidden,
            'leaderboard': leaderboard,
            'user_can_edit_leaderboard': user_can_edit_leaderboard,
            'user_available_guests': user_available_guests,
            'user_has_guests': user_has_guests,
            # The banner's kicker, place, room and seats in the words of the table's rows and cards
            'summary': summary,
            'meta': table.as_meta(self.request),
            'table_jsonld': (
                json.dumps(table_data, ensure_ascii=False) if table_data else None),
        })
        return context


#: The pages a table's page leads back to when opened from them (?from=): a festival's page and
#: its program; otherwise the table's event or location
TABLE_BACK_PAGES = ('festival', 'festival-program')


class TableDetailView(BaseTableDetailView):
    template_name = "tables/table_detail.html"

    def dispatch(self, request, *args, **kwargs):
        table = get_object_or_404(Table.objects.visible_to(request.user).select_related('event'), slug=kwargs['slug'])
        if table.event_id:
            # Keeping where it was opened from (a festival's page or program), for the way back
            url = reverse('event_table_detail', kwargs={'event_slug': table.event.slug, 'table_slug': table.slug})
            came_from = request.GET.get('from')
            return redirect(f'{url}?from={came_from}' if came_from in TABLE_BACK_PAGES else url)
        return super().dispatch(request, *args, **kwargs)

    def get_comment_redirect(self):
        return redirect('table-detail', slug=self.object.slug)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        table = self.object

        table_join = get_viewer(self.request).table_join_access(table.location) if table.location else LocationAccess()

        context.update({
            'table_join': table_join,
            'join_location': table.location,
            # Mirrors the service rule, so the template never offers a control
            # the action would then refuse.
            'can_manage_roster': (
                self.request.user.is_authenticated
                and can_manage_roster(self.request.user.user_profile, table)
            ),
        })
        return context


@login_required
def table_players_view(request, slug):
    table = get_object_or_404(Table.objects.visible_to(request.user), slug=slug)

    if not can_manage_roster(request.user.user_profile, table):
        messages.error(request, "You do not have permission to manage players for this table.", extra_tags="danger")
        return redirect("table-detail", slug=slug)

    players = list(
        Player.objects.filter(table=table).select_related("user_profile__user", "guest_profile", "guest_profile__owner"))
    set_member_names([(table, players)], get_viewer(request).member_location_ids)
    add_player_form = AddTablePlayerForm(table=table)

    return render(request, "tables/table_players.html", {
        "table": table,
        "players": players,
        'available_seats': max(0, table.max_players - len(players) - table.external_players),
        'add_player_form': add_player_form,
    })


class AddTablePlayerView(LoginRequiredMixin, View):
    """View to manually add a player to a table (author/admin only)"""

    def post(self, request, *args, **kwargs):
        table = get_object_or_404(Table.objects.visible_to(request.user), slug=kwargs['slug'])

        if not can_manage_roster(request.user.user_profile, table):
            messages.error(request, _("You do not have permission to add players to this table."), extra_tags="danger")
            return redirect("table-players", slug=table.slug)

        form = AddTablePlayerForm(request.POST, table=table)
        if form.is_valid():
            user_profile = form.cleaned_data['player']

            # Check if already in table
            if Player.objects.filter(table=table, user_profile=user_profile).exists():
                messages.warning(request, _(f"{user_profile.nickname} is already at the table."))
                return redirect("table-players", slug=table.slug)

            # Check available seats (includes guest players)
            current_players = Player.objects.filter(table=table).count() + table.external_players
            if not table.unlimited_seats and current_players >= table.max_players:
                messages.error(request, _("The table is full."), extra_tags="danger")
                return redirect("table-players", slug=table.slug)

            # Add player
            Player.objects.create(table=table, user_profile=user_profile)

            # Create system comment
            Comment.objects.create(
                table=table,
                content=f"PLAYER_ADDED:{user_profile.nickname}",
                comment_type=CommentType.SYSTEM
            )

            messages.success(request, _(f"{user_profile.nickname} added to the table."))
        else:
            messages.error(request, _("Invalid selection."), extra_tags="danger")

        return redirect("table-players", slug=table.slug)


@login_required
@require_POST
def remove_player_view(request, slug, player_id):
    table = get_object_or_404(Table.objects.visible_to(request.user), slug=slug)
    player = get_object_or_404(Player, id=player_id, table=table)

    if not can_manage_roster(request.user.user_profile, table):
        messages.error(request, _("You don’t have permission to remove players from this table."), extra_tags="danger")
        return redirect("table-players", slug=slug)

    # Cascade-remove guests owned by this player
    if player.user_profile:
        guest_players = Player.objects.filter(
            table=table, guest_profile__owner=player.user_profile
        ).select_related('guest_profile')
        for gp in guest_players:
            Comment.objects.create(
                table=table,
                content=f"GUEST_REMOVED:{gp.guest_profile.name}",
                comment_type=CommentType.SYSTEM
            )
        guest_players.delete()

    nickname = player.user_profile.nickname if player.user_profile else player.display_name
    player.delete()

    # Create system comment
    Comment.objects.create(
        table=table,
        content=f"PLAYER_REMOVED:{nickname}",
        comment_type=CommentType.SYSTEM
    )

    messages.success(request, _(f"{nickname} has been removed from the table."))

    return redirect("table-players", slug=slug)


def _links_formset_open(link_formset):
    """Whether the collapsible extra-links section should start expanded:
    when the table already has links or when the formset has validation errors."""
    return bool(link_formset.initial_forms) or any(f.errors for f in link_formset.forms)


def _selected_game_for_form(form):
    """Game chosen on `form`, surviving a POST validation error (and clearing when emptied)."""
    if 'game' not in form.fields:
        return form.instance.game if form.instance.game_id else None
    raw = form['game'].value()
    if not raw:
        return None
    if form.instance.game_id and str(form.instance.game_id) == str(raw):
        return form.instance.game
    try:
        return Game.objects.defer('description').filter(pk=int(raw)).first()
    except (TypeError, ValueError):
        return None


def _duration_touched(form, selected_game, default_duration):
    """True when the user edited duration by hand on a POST that came back with errors."""
    if not form.is_bound or 'duration' not in form.fields:
        return False
    if form.data.get('duration_touched') == '1':
        return True
    raw = str(form['duration'].value() or '').strip()
    if not raw:
        return False
    suggested = None
    if selected_game:
        if selected_game.max_playtime and selected_game.max_playtime > 0:
            suggested = selected_game.max_playtime
        elif selected_game.min_playtime and selected_game.min_playtime > 0:
            suggested = selected_game.min_playtime
    expected = {str(default_duration)}
    if suggested is not None:
        expected.add(str(suggested))
    return raw not in expected


def table_form_context(form, *, is_create, location=None, event=None, user=None):
    """Shared context for `tables/table_add_or_edit.html` (location, event, create, edit, duplicate)."""
    selected_game = _selected_game_for_form(form)
    default_duration = Table._meta.get_field('duration').default
    default_max_players = Table._meta.get_field('max_players').default
    title_value = (form['title'].value() or '').strip() if 'title' in form.fields else ''
    title_errors = bool(form['title'].errors) if 'title' in form.fields else False
    # On a fresh create, the table takes the game's name by default so custom title stays folded;
    # on edit/duplicate (or when typed / invalid) it starts open for scan-and-edit.
    title_section_open = (not is_create) or bool(title_value) or title_errors
    if event is not None:
        library_games = event_picker_games(event, user)
        library_name = event.name
    elif location is not None:
        library_games = location_picker_games(location, user)
        library_name = location.name
    else:
        library_games, library_name = [], ''
    return {
        'selected_game': selected_game,
        'title_section_open': title_section_open,
        'is_create': is_create,
        'default_duration': default_duration,
        'default_max_players': default_max_players,
        'duration_touched': _duration_touched(form, selected_game, default_duration),
        'library_games': library_games,
        'library_name': library_name,
    }


def _table_creation_refusal(request, location):
    """A redirect when the user may not create tables at `location`, else None.
    Shared by the create and the duplicate views."""
    if not (request.user.user_profile.is_email_verified or request.user.is_superuser):
        messages.error(request, MSG_VERIFY_EMAIL_BEFORE_PROCEEDING, extra_tags="danger")
        return redirect("location-detail", location.slug)

    access = location.table_creation_access(request.user.user_profile)
    if access.managers_only:
        messages.error(request, _("Only owners and managers can create tables here."), extra_tags="danger")
        return redirect("location-detail", location.slug)
    if access.needs_membership:
        messages.error(request, _("Only members can create tables here."), extra_tags="danger")
        return redirect("location-detail", location.slug)
    return None


@login_required
def table_new_view(request):
    """"New table" (plan F2): straight to the table form when the location is known, from
    the context (?location=, ?event=, with an optional ?date=) or because it is the only one
    the user may use; otherwise a chooser of the locations where they may create tables."""
    profile = request.user.user_profile
    date_query = {'date': request.GET['date']} if request.GET.get('date') else None
    creatable = Location.table_creation_locations(request.user)

    if event_slug := request.GET.get('event', '').replace('\x00', ''):
        event = Event.objects.filter(slug=event_slug).first()
        if event and event.can_create_table(profile):
            return redirect(reverse('event-table-create', args=[event.slug], query=date_query))
    if location_slug := request.GET.get('location', '').replace('\x00', ''):
        location = creatable.filter(slug=location_slug).first()
        if location:
            return redirect(reverse('location-table-create', args=[location.slug], query=date_query))

    first_two = list(creatable.order_by('pk')[:2])
    if len(first_two) == 1:
        return redirect(reverse('location-table-create', args=[first_two[0].slug], query=date_query))

    viewer = get_viewer(request)
    yours = list(creatable.filter(pk__in=viewer.own_location_ids).order_by(Lower('name'), 'pk'))
    picker = CreatableLocationPickerWidget().render('location', '')
    return render(request, 'tables/table_new.html', {
        'has_choices': bool(first_two), 'your_locations': yours, 'picker': picker,
        'date': request.GET.get('date', ''),
        'meta': Meta(title=_('New table')),
    })


@login_required
def table_create_view(request, location_slug):
    location = get_object_or_404(Location, slug=location_slug)
    initial = {"location": location}
    if location.default_table_time:
        initial["time"] = location.default_table_time

    if refusal := _table_creation_refusal(request, location):
        return refusal

    if request.method == "POST":
        form = TableForm(request.POST, request.FILES, location=location, user=request.user)
        link_formset = TableLinkFormSet(request.POST)
        if form.is_valid() and link_formset.is_valid():
            table = form.save(commit=False)
            table.author = request.user.user_profile
            table.location = location
            table.save()
            form.save_m2m()

            link_formset.instance = table
            link_formset.save()

            if request.POST.get("join_table"):
                # Not players.add(), which bulk-creates the seat and skips its signals
                Player.objects.create(table=table, user_profile=request.user.user_profile)

            messages.success(request, _("Table was created successfully"))
            warn_station_conflict(request, table)
            return redirect(reverse("table-detail", kwargs={"slug": table.slug}))
    else:
        if date_param := request.GET.get('date'):
            initial['date'] = date_param
        form = TableForm(initial=initial, location=location, user=request.user)
        link_formset = TableLinkFormSet()

    context = {
        "form": form,
        "link_formset": link_formset,
        "links_formset_open": _links_formset_open(link_formset),
        "location": location,
        "meta": Meta(title=_("New table")),
        **table_form_context(form, is_create=True, location=location, user=request.user),
    }

    return render(request, "tables/table_add_or_edit.html", context)


@login_required
@only_admin_can_edit_closed_table
@only_author_or_admin_can_edit
def table_update_view(request, location_slug, table_slug):
    table = get_object_or_404(Table.objects.visible_to(request.user), slug=table_slug, location__slug=location_slug)

    if table.location is None:  # Controllo di sicurezza per evitare problemi
        table.location = get_object_or_404(Location, slug=location_slug)
        table.save()

    location = table.location  # Ora la location è sempre valida

    if request.method == "POST":
        form = TableForm(request.POST, request.FILES, instance=table, location=location, user=request.user)
        link_formset = TableLinkFormSet(request.POST, instance=table)
        if form.is_valid() and link_formset.is_valid():
            table = form.save(commit=False)
            table.location = location  # Assegna manualmente la location
            table.save()
            form.save_m2m()  # Per salvare correttamente i giochi
            link_formset.save()
            messages.success(request, _("Table was updated successfully"))
            warn_station_conflict(request, table)
            return redirect(reverse("table-detail", kwargs={"slug": table.slug}))
    else:
        form = TableForm(instance=table, location=location, user=request.user)
        link_formset = TableLinkFormSet(instance=table)

    context = {
        "form": form,
        "link_formset": link_formset,
        "links_formset_open": _links_formset_open(link_formset),
        "location": location,
        "table": table,
        "meta": Meta(title=_("Edit table")),
        **table_form_context(form, is_create=False, location=location, user=request.user),
    }
    return render(request, "tables/table_add_or_edit.html", context)


def warn_station_conflict(request, table):
    if not table.physical_table_id:
        return False
    user = request.user
    public_only = not (user.is_superuser or is_table_host(user.user_profile, table))
    if not station_conflict_ids([table], public_only=public_only):
        return False
    messages.warning(request, _(
        "Warning: this station is already booked by another table at an overlapping time."))
    return True


def remove_layout_resource(request, queryset, success_message):
    try:
        with transaction.atomic():
            resource = queryset.select_for_update().first()
            if resource is not None:
                resource.delete()
    except RestrictedError:
        messages.error(request, _('Reassign upcoming event sessions before removing this play area or station.'))
    else:
        messages.success(request, success_message)


def _duplicate_link_formset(source, data=None):
    """Links formset of the duplicate page, prefilled with the source's links."""
    initial = [{'label': link.label, 'url': link.url} for link in source.links.all()]
    formset_class = inlineformset_factory(
        Table, TableLink, form=DuplicateTableLinkForm, extra=max(len(initial), 1), can_delete=True)
    return formset_class(data, instance=Table(), initial=initial)


def duplicate_dates_context(request, source_date):
    """What the dates of a duplicate page (partials/_duplicate_dates.html) start from: the source's
    weekday a week on, never in the past, or what was posted."""
    today = timezone.localdate()
    start = (source_date or today) + datetime.timedelta(days=7)
    if start < today:
        start += datetime.timedelta(days=7 * -(-(today - start).days // 7))
    return {
        "repeat_start": request.POST.get("repeat_start") or start.isoformat(),
        "repeat_freq": request.POST.get("repeat_freq", "once"),
        "repeat_count": request.POST.get("repeat_count", "4"),
        "posted_dates": request.POST.getlist("dates"),
        "max_duplicates": MAX_DUPLICATES,
        "today": today,
    }


@login_required
def table_duplicate_view(request, slug):
    source = get_object_or_404(Table.objects.visible_to(request.user).select_related('location', 'game', 'author'), slug=slug)
    profile = request.user.user_profile
    if not can_duplicate_table(profile, source):
        messages.error(request, _("You don't have permission to duplicate this table."), extra_tags="danger")
        return redirect("table-detail", slug=slug)
    if refusal := _table_creation_refusal(request, source.location):
        return refusal

    draft = duplicate_draft(source)
    if request.method == "POST":
        form = TableDuplicateForm(request.POST, request.FILES, instance=draft)
        link_formset = _duplicate_link_formset(source, request.POST)
        if form.is_valid() and link_formset.is_valid():
            links = [(f.cleaned_data['label'], f.cleaned_data['url']) for f in link_formset.forms
                     if f.cleaned_data and not f.cleaned_data.get('DELETE')]
            try:
                copies = duplicate_table(
                    source, form.instance, form.cleaned_data['dates'], links,
                    copy_players=form.cleaned_data['copy_players'], by=profile,
                )
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, ngettext(
                    "%(count)d table was created", "%(count)d tables were created", len(copies),
                ) % {'count': len(copies)})
                return redirect("table-detail", slug=copies[0].slug)
    else:
        form = TableDuplicateForm(instance=draft)
        link_formset = _duplicate_link_formset(source)

    source_players = list(source.player_set.select_related('user_profile', 'guest_profile'))
    context = {
        "form": form,
        "link_formset": link_formset,
        "links_formset_open": bool(link_formset.initial_extra) or any(f.errors for f in link_formset.forms),
        "location": source.location,
        "table": source,
        "duplicate_source": source,
        "source_players": source_players,
        "source_has_players": bool(source_players or source.external_players),
        **duplicate_dates_context(request, source.date),
        # Copied details stay locked unless the user unlocked them or must fix one of them
        "details_unlocked": (
            request.POST.get("edit_details") == "1"
            or bool(set(form.errors) - {"dates", "time"})
            or any(f.errors for f in link_formset.forms)
        ),
        **table_form_context(form, is_create=False, location=source.location, user=request.user),
    }
    return render(request, "tables/table_add_or_edit.html", context)


@login_required
@require_POST
@author_or_admin_required
def add_external_player(request, slug, available_seats):
    # `available_seats` in the URL is only what the page showed: the server counts again
    with transaction.atomic():
        table = get_object_or_404(
            Table.objects.select_for_update(of=('self',)).visible_to(request.user), slug=slug)
        if table.seats_available > 0 or table.unlimited_seats:
            table.external_players += 1
            table.save(update_fields=['external_players'])

    return redirect("table-players", slug=slug)


@login_required
@require_POST
@author_or_admin_required
def remove_external_player(request, slug):
    with transaction.atomic():
        table = get_object_or_404(
            Table.objects.select_for_update(of=('self',)).visible_to(request.user), slug=slug)
        if table.external_players > 0:
            table.external_players -= 1
            table.save(update_fields=['external_players'])

    return redirect("table-players", slug=slug)


@login_required
@require_POST
@author_or_admin_required
def clear_external_players(request, slug):
    with transaction.atomic():
        table = get_object_or_404(
            Table.objects.select_for_update(of=('self',)).visible_to(request.user), slug=slug)
        if table.external_players > 0:
            table.external_players = 0
            table.save(update_fields=['external_players'])

    return redirect("table-players", slug=slug)


class TableDeleteView(
    LoginRequiredMixin,
    IsAuthorOrAdminTestMixin,
    IsNotClosedMixin,
    SuccessMessageMixin,
    generic.DeleteView
):
    model = Table
    template_name = "tables/table_delete.html"

    def get_queryset(self):
        return super().get_queryset().visible_to(self.request.user)

    slug_field = "slug"
    slug_url_kwarg = "slug"

    def test_func(self):
        table = self.get_object()
        if table.status == Table.CLOSED:
            return False
        if table.event_id and table.event.organizer_location_id:
            return can_manage_roster(self.request.user.user_profile, table)
        return super().test_func()

    success_message = _("Table was deleted successfully")

    def get_success_url(self):
        if self.object.event_id:
            return reverse('event_detail', kwargs={'slug': self.object.event.slug})
        return reverse('home')


class CommentDeleteView(LoginRequiredMixin, View):
    """Deletes a comment: its author, or who moderates the page it is on (`can_delete_comment`)."""
    http_method_names = ['post']

    def post(self, request, uuid):
        comment = get_object_or_404(Comment.objects.select_related('table', 'event'), uuid=uuid)
        if not can_delete_comment(request.user.user_profile, comment):
            raise PermissionDenied
        url = comment.get_absolute_url()
        comment.delete()
        messages.success(request, _('Comment deleted.'))
        return redirect(url)


def _report_table_action_error(request, error):
    """Render a TableActionError the way the views used to render it inline."""
    if error.level == 'warning':
        messages.warning(request, error.message)
    else:
        messages.error(request, error.message, extra_tags='danger')


class JoinTableView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        table = get_object_or_404(Table.objects.visible_to(request.user), slug=self.kwargs['slug'])

        try:
            result = join_table(request.user.user_profile, table)
        except TableActionError as error:
            _report_table_action_error(request, error)
            return redirect('table-detail', slug=self.kwargs['slug'])

        # Shown once by the table page as the "You're in!" dialog, with the share button
        request.session['table_just_joined'] = table.pk
        for warning in result.warnings:
            messages.warning(request, warning.message)

        came_from = request.GET.get('from')
        url = reverse('table-detail', kwargs={'slug': self.kwargs['slug']})
        return redirect(f'{url}?from={came_from}' if came_from in TABLE_BACK_PAGES else url)


class SaveTableResultView(LoginRequiredMixin, View):
    """JSON endpoint of the leaderboard editor: validates and stores the whole result."""

    def post(self, request, *args, **kwargs):
        table = get_object_or_404(Table.objects.visible_to(request.user), slug=self.kwargs['slug'])
        try:
            data = json.loads(request.body)
        except (ValueError, TypeError):
            return JsonResponse({'success': False, 'error': 'invalid_json'}, status=400)
        if not isinstance(data, dict):
            return JsonResponse({'success': False, 'error': 'invalid_json'}, status=400)
        try:
            save_table_result(request.user.user_profile, table, data)
        except TableActionError as error:
            status = 403 if error.code in ('forbidden', 'mode_forbidden') else 400
            return JsonResponse({'success': False, 'error': error.code, 'message': str(error.message)},
                                status=status)
        return JsonResponse({'success': True})


class LeaveTableView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        table = get_object_or_404(Table.objects.visible_to(request.user), slug=self.kwargs['slug'])

        try:
            leave_table(request.user.user_profile, table)
        except TableActionError as error:
            _report_table_action_error(request, error)

        return redirect('table-detail', slug=self.kwargs['slug'])


class AddGuestToTableView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        table = get_object_or_404(Table.objects.visible_to(request.user), slug=kwargs['slug'])
        guest = get_object_or_404(
            GuestProfile, id=request.POST.get('guest_id'), owner=request.user.user_profile)

        try:
            add_guest(request.user.user_profile, table, guest)
        except TableActionError as error:
            _report_table_action_error(request, error)

        return redirect('table-detail', slug=table.slug)


class RemoveGuestFromTableView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        table = get_object_or_404(Table.objects.visible_to(request.user), slug=kwargs['slug'])
        player = get_object_or_404(
            Player, id=kwargs['player_id'], table=table, guest_profile__isnull=False)

        try:
            remove_guest(request.user.user_profile, table, player)
        except TableActionError as error:
            _report_table_action_error(request, error)

        return redirect('table-detail', slug=table.slug)
