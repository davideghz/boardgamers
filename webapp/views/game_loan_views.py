
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import RedirectView
from meta.views import Meta

from webapp.forms import LocationGameLoanForm
from webapp.models import Location, LocationPerm
from webapp.services import csv_export
from webapp.services.game_loans import (
    GameLoanError, active_members, check_game_loan_availability, create_game_loan, default_loan_due_date,
    get_borrowing_member, reopen_game_loan, return_game_loan,
)
from webapp.views.permissions import require_location_permission


class LocationGameLoanManageView(RedirectView):
    """The loans' old page: they are the library's «In prestito» now."""

    def get_redirect_url(self, slug):
        return f"{reverse('location-manage-games', args=[slug])}?status=on_loan"


class LocationGameLoansCSVView(LoginRequiredMixin, View):
    """Every loan of a location's library as CSV, the open and the returned ones: the history,
    which the library's page and a game's page show only in part."""

    def get(self, request, slug):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="loans-{location.slug}.csv"'
        response.write('\ufeff')  # BOM for Excel UTF-8
        writer = csv_export.writer(response)
        writer.writerow([_('Game'), _('Member'), _('Loaned on'), _('Due date'), _('Returned on'),
                         _('Loan recorded by'), _('Return recorded by')])
        loans = location.game_loans.select_related(
            'location_game__game', 'member', 'loaned_by', 'returned_by').order_by('-loaned_at', '-pk')
        for loan in loans:
            writer.writerow([
                loan.location_game.game.name,
                loan.member.full_name if loan.member and loan.member.location_id == location.pk else '',  # None: anonymized
                timezone.localtime(loan.loaned_at).date().isoformat(),
                loan.due_date.isoformat(),
                timezone.localtime(loan.returned_at).date().isoformat() if loan.returned_at else '',
                loan.loaned_by.nickname if loan.loaned_by else '',
                loan.returned_by.nickname if loan.returned_by else '',
            ])
        return response


@method_decorator(never_cache, name='dispatch')
class LocationGameLoanCreateView(LoginRequiredMixin, View):
    def render_page(self, request, location_game, form):
        return render(request, 'locations/location_game_loan_checkout.html', {
            'location': location_game.location, 'location_game': location_game, 'form': form,
            'has_members': active_members(location_game.location).exists(),
            'meta': Meta(title=_("%(game)s – %(name)s") % {
                'game': location_game.game.name, 'name': location_game.location.name}),
        })

    def dispatch(self, request, slug, game_uuid):
        if request.user.is_authenticated:
            self.location = get_object_or_404(Location, slug=slug)
            require_location_permission(request, self.location, LocationPerm.LIBRARY)
            self.location_game = get_object_or_404(self.location.location_games.select_related('game'), uuid=game_uuid)
        return super().dispatch(request, slug, game_uuid)

    def get(self, request, slug, game_uuid):
        try:
            check_game_loan_availability(self.location, self.location_game)
        except GameLoanError as exc:
            messages.warning(request, str(exc))
            return redirect('location-game-detail', slug=slug, game_uuid=game_uuid)
        return self.render_page(request, self.location_game, LocationGameLoanForm(location=self.location))

    def post(self, request, slug, game_uuid):
        form = LocationGameLoanForm(request.POST, location=self.location)
        if form.is_valid():
            try:
                create_game_loan(self.location, self.location_game, request.user.user_profile, **form.cleaned_data)
            except GameLoanError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, _('Game loan recorded.'))
                return redirect('location-game-detail', slug=slug, game_uuid=game_uuid)
        return self.render_page(request, self.location_game, form)


@method_decorator(never_cache, name='dispatch')
class LocationGameLoanBorrowView(LoginRequiredMixin, View):
    def get(self, request, slug, game_uuid):
        location = get_object_or_404(Location, slug=slug)
        try:
            get_borrowing_member(location, getattr(request.user, 'user_profile', None))
            location_game = get_object_or_404(location.location_games.select_related('game'), uuid=game_uuid)
            check_game_loan_availability(location, location_game)
        except GameLoanError as exc:
            messages.warning(request, str(exc))
            return redirect('location-games', slug=slug)
        return render(request, 'locations/location_game_loan_checkout.html', {
            'location': location, 'location_game': location_game, 'due_date': default_loan_due_date(location),
            'meta': Meta(title=_("%(game)s – %(name)s") % {'game': location_game.game.name, 'name': location.name}),
        })

    def post(self, request, slug, game_uuid):
        location = get_object_or_404(Location, slug=slug)
        profile = getattr(request.user, 'user_profile', None)
        try:
            get_borrowing_member(location, profile)
            location_game = get_object_or_404(location.location_games, uuid=game_uuid)
            loan = create_game_loan(location, location_game, profile)
        except GameLoanError as exc:
            messages.warning(request, str(exc))
        else:
            messages.success(request, _('Game loan recorded. Return by %(date)s.') % {
                'date': formats.date_format(loan.due_date, 'DATE_FORMAT'),
            })
            # Where they find it again, and return it
            return redirect('account-loans')
        return redirect('location-games', slug=slug)


class LocationGameLoanReturnView(LoginRequiredMixin, View):
    """A return, recorded by who manages the library or, where the members record their own loans,
    by the borrower (services.game_loans.can_return_loan)."""

    def post(self, request, slug, loan_uuid):
        location = get_object_or_404(Location, slug=slug)
        profile = request.user.user_profile
        loan = get_object_or_404(location.game_loans, uuid=loan_uuid)
        if return_game_loan(location, loan, profile):
            messages.success(request, _('Game return recorded.'))
        else:
            messages.info(request, _('This game loan was already returned.'))
        # Back where the return was recorded: the library, the game's page, the home, «I miei prestiti»
        next_url = request.POST.get('next', '')
        if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return redirect(next_url)
        if location.has_permission(profile, LocationPerm.LIBRARY):
            return redirect('location-manage-games', slug=slug)
        return redirect('account-loans')


class LocationGameLoanReopenView(LoginRequiredMixin, View):
    """Undo a return, from the game's page in the library's management."""

    def post(self, request, slug, loan_uuid):
        location = get_object_or_404(Location, slug=slug)
        require_location_permission(request, location, LocationPerm.LIBRARY)
        loan = get_object_or_404(location.game_loans.select_related('location_game'), uuid=loan_uuid)
        try:
            reopen_game_loan(location, loan, request.user.user_profile)
        except GameLoanError as exc:
            messages.warning(request, str(exc))
        else:
            messages.success(request, _('Loan reopened: the game is on loan again.'))
        return redirect('location-game-detail', slug=slug, game_uuid=loan.location_game.uuid)
