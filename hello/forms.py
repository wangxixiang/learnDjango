from django.contrib.auth.forms import AuthenticationForm, SetPasswordForm
from django.core.exceptions import ValidationError
from django.utils import timezone


class WMSAuthenticationForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.error_messages["invalid_login"] = "用户名或密码错误。"
        self.error_messages["inactive"] = "用户名或密码错误。"

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        try:
            profile = user.wms_profile
        except AttributeError as exc:
            raise ValidationError("用户名或密码错误。", code="invalid_login") from exc

        if profile.is_manually_locked:
            raise ValidationError(
                "账号已被管理员锁定，请联系管理员。",
                code="manual_lock",
            )
        if profile.locked_until and profile.locked_until > timezone.now():
            minutes = max(1, int((profile.locked_until - timezone.now()).total_seconds() // 60) + 1)
            raise ValidationError(
                f"账号暂时锁定，请稍后再试（约剩余 {minutes} 分钟）。",
                code="temporary_lock",
            )


class ForcedPasswordChangeForm(SetPasswordForm):
    pass
