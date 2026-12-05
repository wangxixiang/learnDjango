import math

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.views import LoginView
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone

from hello.forms import ForcedPasswordChangeForm, WMSAuthenticationForm
from hello.models import UserProfile
from hello.services.account_security import (
    AUTH_VERSION_SESSION_KEY,
    active_lock_remaining,
    clear_failed_logins,
    record_failed_login,
    temporary_password_expired,
)


class WMSLoginView(LoginView):
    authentication_form = WMSAuthenticationForm
    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def form_invalid(self, form):
        username = form.cleaned_data.get("username") or self.request.POST.get("username", "")
        profile = record_failed_login(username)
        remaining = active_lock_remaining(profile) if profile else None
        if remaining:
            form._errors.clear()
            minutes = max(1, math.ceil(remaining.total_seconds() / 60))
            form.add_error(None, f"账号暂时锁定，请稍后再试（约剩余 {minutes} 分钟）。")
        return super().form_invalid(form)

    def form_valid(self, form):
        user = form.get_user()
        clear_failed_logins(user)
        return super().form_valid(form)


def account_pending(request):
    if request.user.wms_profile.user_type != UserProfile.UserType.PENDING:
        return redirect("home")
    return render(request, "hello/account_pending.html")


def password_expired(request):
    profile = request.user.wms_profile
    if not temporary_password_expired(profile):
        return redirect("password_change" if profile.must_change_password else "home")
    return render(request, "hello/password_expired.html")


def forced_password_change(request):
    profile = request.user.wms_profile
    if not profile.must_change_password:
        return redirect("home")
    if temporary_password_expired(profile):
        return redirect("password_expired")

    form = ForcedPasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            user = form.save()
            profile = UserProfile.objects.select_for_update().get(user_id=user.pk)
            profile.auth_version += 1
            profile.version += 1
            profile.must_change_password = False
            profile.temporary_password_expires_at = None
            profile.failed_login_count = 0
            profile.locked_until = None
            profile.save(
                update_fields=[
                    "auth_version",
                    "version",
                    "must_change_password",
                    "temporary_password_expires_at",
                    "failed_login_count",
                    "locked_until",
                ]
            )
        update_session_auth_hash(request, user)
        request.session[AUTH_VERSION_SESSION_KEY] = profile.auth_version
        return redirect("password_change_done")

    return render(request, "hello/password_change.html", {"form": form})

def password_change_done(request):
    return render(request, "hello/password_change_done.html")
