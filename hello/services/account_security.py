import secrets
import string
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from hello.models import UserProfile
from hello.services.optimistic_lock import compare_and_swap


AUTH_VERSION_SESSION_KEY = "_wms_auth_version"
MAX_FAILED_LOGINS = 5
LOCK_DURATION = timedelta(minutes=15)
TEMPORARY_PASSWORD_DURATION = timedelta(hours=24)


def temporary_password_expired(profile, now=None):
    now = now or timezone.now()
    expires_at = profile.temporary_password_expires_at
    return bool(profile.must_change_password and expires_at and expires_at <= now)


def active_lock_remaining(profile, now=None):
    now = now or timezone.now()
    if profile.is_manually_locked:
        return None
    if profile.locked_until and profile.locked_until > now:
        return profile.locked_until - now
    return None


def record_failed_login(username, now=None):
    now = now or timezone.now()
    User = get_user_model()
    user_id = User._default_manager.filter(username=username).values_list("pk", flat=True).first()
    if user_id is None:
        return None

    with transaction.atomic():
        profile = (
            UserProfile.objects.select_for_update()
            .filter(user_id=user_id)
            .first()
        )
        if profile is None or profile.is_manually_locked:
            return profile
        if profile.locked_until and profile.locked_until > now:
            return profile
        if profile.locked_until and profile.locked_until <= now:
            profile.failed_login_count = 0
            profile.locked_until = None

        profile.failed_login_count = min(
            profile.failed_login_count + 1,
            MAX_FAILED_LOGINS,
        )
        fields = ["failed_login_count", "locked_until"]
        if profile.failed_login_count >= MAX_FAILED_LOGINS:
            profile.locked_until = now + LOCK_DURATION
            profile.auth_version += 1
            fields.append("auth_version")
        profile.save(update_fields=fields)
        return profile


def clear_failed_logins(user):
    profile = UserProfile.objects.filter(user_id=user.pk).first()
    if profile is None:
        return None
    if profile.failed_login_count or profile.locked_until:
        profile.failed_login_count = 0
        profile.locked_until = None
        profile.save(update_fields=["failed_login_count", "locked_until"])
    return profile


def invalidate_auth_sessions(profile):
    profile.auth_version += 1
    profile.save(update_fields=["auth_version"])
    return profile.auth_version


@transaction.atomic
def lock_profile(profile, reason, actor=None, expected_version=None):
    reason=(reason or "").strip()
    if not reason: raise ValidationError("手动锁定必须填写原因。")
    if actor is not None and actor.pk==profile.user_id: raise ValidationError("不能锁定自己的账号。")
    if profile.user_type==UserProfile.UserType.SUPER_ADMIN: raise ValidationError("不能手动锁定 Super Admin。")
    if profile.is_manually_locked: raise ValidationError("账号已经处于手动锁定状态。")
    if profile.manual_lock_reason:
        reason=profile.manual_lock_reason+f"\n[{timezone.now().isoformat()}] "+reason
    compare_and_swap(UserProfile,profile.pk,expected_version if expected_version is not None else profile.version,
        {"is_manually_locked":True,"manual_lock_reason":reason,"locked_until":None,
         "auth_version":F("auth_version")+1})
    profile.refresh_from_db(); return profile


@transaction.atomic
def unlock_profile(profile, expected_version=None):
    if not profile.is_manually_locked and not profile.locked_until and not profile.failed_login_count: return profile
    compare_and_swap(UserProfile,profile.pk,expected_version if expected_version is not None else profile.version,
        {"is_manually_locked":False,"locked_until":None,"failed_login_count":0,
         "auth_version":F("auth_version")+1})
    profile.refresh_from_db(); return profile


@transaction.atomic
def set_account_active(user, is_active, actor=None, expected_version=None):
    User=get_user_model(); locked_user=User.objects.get(pk=user.pk); profile=UserProfile.objects.get(user_id=locked_user.pk)
    is_active=bool(is_active)
    if actor is not None and actor.pk==locked_user.pk and not is_active: raise ValidationError("不能禁用自己的账号。")
    if profile.user_type==UserProfile.UserType.SUPER_ADMIN and not is_active: raise ValidationError("不能禁用 Super Admin。")
    if locked_user.is_active==is_active: return locked_user
    compare_and_swap(UserProfile,profile.pk,expected_version if expected_version is not None else profile.version,
        {"auth_version":F("auth_version")+1},{"user_type":profile.user_type})
    locked_user.is_active=is_active; locked_user.save(update_fields=["is_active"])
    return locked_user


def generate_temporary_password(user):
    alphabet = string.ascii_letters + string.digits + "-_"
    for _ in range(100):
        password = "".join(secrets.choice(alphabet) for _ in range(24))
        try:
            validate_password(password, user=user)
        except ValidationError:
            continue
        return password
    raise RuntimeError("Could not generate a password that satisfies the configured policy.")


@transaction.atomic
def reset_user_password(user, expected_version=None):
    User = get_user_model()
    locked_user = User.objects.select_for_update().get(pk=user.pk)
    profile = UserProfile.objects.select_for_update().get(user_id=locked_user.pk)
    temporary_password = generate_temporary_password(locked_user)

    locked_user.set_password(temporary_password)
    locked_user.save(update_fields=["password"])

    compare_and_swap(UserProfile,profile.pk,expected_version if expected_version is not None else profile.version,{
        "auth_version":F("auth_version")+1,
        "failed_login_count":0,
        "locked_until":None,
        "must_change_password":True,
        "temporary_password_expires_at":timezone.now()+TEMPORARY_PASSWORD_DURATION,
    })
    return temporary_password
