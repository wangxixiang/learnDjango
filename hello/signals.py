from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in
from django.db.models.signals import post_save
from django.dispatch import receiver

from hello.models import UserProfile
from hello.services.account_security import AUTH_VERSION_SESSION_KEY


User = get_user_model()


@receiver(post_save, sender=User)
def ensure_user_profile(sender, instance, created, **kwargs):
    if created:
        UserProfile.objects.get_or_create(
            user_id=instance.pk,
            defaults={"user_type": UserProfile.UserType.PENDING},
        )


@receiver(user_logged_in)
def store_auth_version(sender, request, user, **kwargs):
    profile = UserProfile.objects.filter(user_id=user.pk).first()
    if profile is None:
        request.session.pop(AUTH_VERSION_SESSION_KEY, None)
        return
    request.session[AUTH_VERSION_SESSION_KEY] = profile.auth_version
