from django.contrib import messages
from django.contrib.auth import login as auth_login, logout
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.models import User
from django.contrib.auth.views import LoginView, LogoutView
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.views import PasswordChangeView, PasswordChangeDoneView
from django.contrib.auth.views import (
    PasswordResetView, PasswordResetDoneView,
    PasswordResetConfirmView, PasswordResetCompleteView
)
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlsafe_base64_decode
from django.utils.translation import gettext as _, gettext_lazy
from django.views import generic, View
from django.views.decorators.http import require_POST

from meta.views import Meta

from webapp import emails
from webapp.forms import UserRegistrationForm, CustomPasswordResetForm, CustomSetPasswordForm
from webapp.messages import MSG_EMAIL_VERIFICATION_CODE_SENT
from webapp.services import email_verification, follow_intent
from webapp.tokens import email_verification_token_generator


def get_next_url(request):
    """The page to go back to (`next`), or '' without one or when it is not on this site."""
    next_url = request.POST.get('next') or request.GET.get('next') or ''
    if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()},
                                       require_https=request.is_secure()):
        return next_url
    return ''


def get_login_url(next_url):
    return reverse('login', query={'next': next_url} if next_url else None)


def get_verify_code_url(next_url=''):
    return reverse('email-verify-code', query={'next': next_url} if next_url else None)


# SIGNUP

class SignupView(generic.CreateView):
    form_class = UserRegistrationForm
    template_name = 'auth/signup.html'

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect(get_next_url(request) or 'account-index')
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if not email_verification.check_signup_rate_limit(request):
            messages.error(
                request,
                _("Too many registration attempts. Please try again later."),
                extra_tags="danger",
            )
            return redirect('signup')
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        next_url = get_next_url(self.request)
        context['next'] = next_url
        context['follow_intent_location'] = follow_intent.get_follow_intent_location(self.request, next_url=next_url)
        context['meta'] = Meta(
            title=gettext_lazy("Register"),
            description=gettext_lazy("Join the community to find places to play and meet other players."),
        )
        return context

    def form_valid(self, form):
        next_url = get_next_url(self.request)
        clean_next = follow_intent.strip_follow_query(next_url)
        user, _profile = form.save(next_url=clean_next)
        auth_login(self.request, user, backend='django.contrib.auth.backends.ModelBackend')
        messages.success(
            self.request,
            _("Account created! Enter the 6-digit code sent to your email to verify it."),
        )
        return HttpResponseRedirect(get_verify_code_url(clean_next))


# LOGIN AND LOGOUT

class CustomLoginView(LoginView):
    template_name = 'auth/login.html'
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        next_url = get_next_url(self.request)
        context['follow_intent_location'] = follow_intent.get_follow_intent_location(self.request, next_url=next_url)
        context['meta'] = Meta(
            title=_("Log in"),
            description=_("Access your account to manage your activities and profile."),
        )
        return context

    def get_success_url(self):
        next_url = get_next_url(self.request)
        if next_url:
            return follow_intent.strip_follow_query(next_url)
        return reverse("home")


class CustomLogoutView(LogoutView):
    def get_success_url(self):
        return reverse("home")


# PASSWORD CHANGE

class CustomPasswordChangeView(PasswordChangeView):
    template_name = 'auth/password_change_form.html'

    def get_form_class(self):
        if not self.request.user.has_usable_password():
            return SetPasswordForm
        return super().get_form_class()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['is_set_password'] = not self.request.user.has_usable_password()
        return context


class CustomPasswordChangeDoneView(PasswordChangeDoneView):
    template_name = 'auth/password_change_done.html'


# PASSWORD RESET

class CustomPasswordResetView(PasswordResetView):
    form_class = CustomPasswordResetForm
    template_name = 'auth/password_reset_form.html'


class CustomPasswordResetDoneView(PasswordResetDoneView):
    template_name = 'auth/password_reset_done.html'


class CustomPasswordResetConfirmView(PasswordResetConfirmView):
    form_class = CustomSetPasswordForm
    template_name = 'auth/password_reset_confirm.html'


class CustomPasswordResetCompleteView(PasswordResetCompleteView):
    template_name = 'auth/password_reset_complete.html'


# VERIFY EMAIL

class VerifyEmailView(View):
    def get(self, request, uidb64, token):
        try:
            uid = urlsafe_base64_decode(uidb64)
            user = User.objects.get(pk=uid)
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            user = None

        if email_verification_token_generator.check_token(user, token):
            user.user_profile.is_email_verified = True
            user.user_profile.save(update_fields=['is_email_verified'])
            email_verification.clear_verification_code(user.user_profile)
            next_url = get_next_url(request)
            if request.user.is_authenticated:
                messages.success(request, _("Email verified."))
                return redirect(next_url or 'home')
            messages.success(request, _("Email verified. You can now log in."))
            return redirect(get_login_url(next_url))
        else:
            messages.error(request, _("Invalid or expired verification link."), extra_tags="danger")
            return redirect("home")


class VerifyEmailCodeView(LoginRequiredMixin, View):
    """Inline 6-digit OTP email verification step for signed-in unverified users."""
    template_name = 'auth/verify_email_code.html'

    def _render(self, request, *, error='', next_url=''):
        profile = request.user.user_profile
        return render(request, self.template_name, {
            'next': next_url,
            'error': error,
            'cooldown_seconds': email_verification.cooldown_remaining(profile),
            'meta': Meta(title=gettext_lazy("Verify your email")),
        })

    def get(self, request):
        next_url = get_next_url(request)
        if request.user.user_profile.is_email_verified:
            return redirect(next_url or 'home')
        return self._render(request, next_url=next_url)

    def post(self, request):
        next_url = get_next_url(request)
        profile = request.user.user_profile
        if profile.is_email_verified:
            return redirect(next_url or 'home')

        code = request.POST.get('code', '')
        outcome = email_verification.verify_code(profile, code)
        if outcome == 'ok':
            messages.success(request, _("Email verified."))
            return redirect(next_url or 'home')
        if outcome == 'too_many_attempts':
            error = _("Too many invalid attempts. Request a new code.")
        elif outcome == 'expired':
            error = _("The verification code has expired. Request a new code.")
        else:
            error = _("Invalid verification code. Please check and try again.")
        return self._render(request, error=error, next_url=next_url)


@login_required
@require_POST
def send_email_verification_code(request):
    next_url = get_next_url(request)
    profile = request.user.user_profile
    if not profile.is_email_verified:
        code, remaining = email_verification.issue_verification_code(profile)
        if remaining > 0:
            messages.info(
                request,
                _("Please wait %(seconds)d seconds before requesting a new code.") % {'seconds': remaining},
            )
        elif code is not None:
            emails.send_user_email_verification_code(profile, next_url=next_url, code=code)
            messages.info(request, MSG_EMAIL_VERIFICATION_CODE_SENT)
    return redirect(get_verify_code_url(next_url))

