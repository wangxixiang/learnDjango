import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from hello.models import (
    RoleNameReservation,
    UserProfile,
    WMSInstallationState,
    WMSRole,
)
from hello.services.account_security import TEMPORARY_PASSWORD_DURATION


class Command(BaseCommand):
    help = "Initialize the one manually confirmed WMS Super Admin account."

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True)
        parser.add_argument("--confirm-username", required=True)

    def handle(self, *args, **options):
        username = options["username"].strip()
        confirmation = options["confirm_username"].strip()
        if not username or username != confirmation:
            raise CommandError("--username and --confirm-username must match exactly.")

        User = get_user_model()
        state = self._get_installation_state()
        if state.initialized:
            self._assert_initialized_state(username)
            self.stdout.write(self.style.SUCCESS("WMS Super Admin is already initialized."))
            return

        target = User.objects.filter(username=username).first()
        selected_user_id = target.pk if target is not None else None
        if target is not None:
            self._check_target(target, UserProfile.objects.filter(user_id=target.pk).first())
        self._check_admin_accounts(excluding_user_id=target.pk if target else None)
        self._check_preset_roles()

        password = getpass.getpass("Initial password (hidden): ")
        confirmation_password = getpass.getpass("Confirm initial password (hidden): ")
        if password != confirmation_password:
            raise CommandError("The two password entries do not match.")
        password_user = target or User(username=username)
        try:
            validate_password(password, user=password_user)
        except ValidationError as exc:
            raise CommandError("Initial password rejected: " + " ".join(exc.messages)) from exc

        with transaction.atomic():
            state = WMSInstallationState.objects.select_for_update().get(pk=1)
            if state.initialized:
                raise CommandError("WMS was initialized while this command was running; rerun to verify.")
            if UserProfile.objects.filter(
                user_type=UserProfile.UserType.SUPER_ADMIN
            ).exists():
                raise CommandError("A Super Admin Profile already exists; initialization stopped.")

            target = User.objects.filter(username=username).first()
            if selected_user_id is None:
                if target is not None:
                    raise CommandError(
                        "The selected username was created during setup; confirm it and rerun."
                    )
                target = User.objects.create_user(username=username, password=None)
            elif target is None or target.pk != selected_user_id:
                raise CommandError(
                    "The selected account changed during setup; no identity was modified."
                )
            target = User.objects.select_for_update().get(pk=target.pk)
            profile = UserProfile.objects.select_for_update().filter(user_id=target.pk).first()
            self._check_target(target, profile)
            self._check_admin_accounts(excluding_user_id=target.pk)
            self._check_preset_roles()

            target.set_password(password)
            target.is_staff = True
            target.is_superuser = True
            target.save(update_fields=["password", "is_staff", "is_superuser"])

            profile.user_type = UserProfile.UserType.SUPER_ADMIN
            profile.auth_version += 1
            profile.version += 1
            profile.failed_login_count = 0
            profile.locked_until = None
            profile.is_manually_locked = False
            profile.manual_lock_reason = ""
            profile.must_change_password = True
            profile.temporary_password_expires_at = (
                timezone.now() + TEMPORARY_PASSWORD_DURATION
            )
            profile.save(
                update_fields=[
                    "user_type",
                    "auth_version",
                    "version",
                    "failed_login_count",
                    "locked_until",
                    "is_manually_locked",
                    "manual_lock_reason",
                    "must_change_password",
                    "temporary_password_expires_at",
                ]
            )

            state.initialized = True
            state.updated_by = target
            state.save(update_fields=["initialized", "updated_at", "updated_by"])

        self.stdout.write(
            self.style.SUCCESS(
                "WMS Super Admin initialized. The selected account must change its "
                "password within 24 hours."
            )
        )

    def _get_installation_state(self):
        try:
            return WMSInstallationState.objects.get(pk=1)
        except WMSInstallationState.DoesNotExist as exc:
            raise CommandError("M2.1 migration is not applied; installation state is missing.") from exc

    def _check_target(self, user, profile):
        if not user.is_active:
            raise CommandError("The selected account is disabled.")
        if profile is None or profile.user_type != UserProfile.UserType.PENDING:
            raise CommandError(
                "The selected account must have a PENDING Profile; no identity was changed."
            )

    def _check_admin_accounts(self, excluding_user_id):
        User = get_user_model()
        accounts = User.objects.filter(Q(is_staff=True) | Q(is_superuser=True))
        if excluding_user_id is not None:
            accounts = accounts.exclude(pk=excluding_user_id)
        accounts = list(accounts.order_by("pk"))
        if accounts:
            details = "; ".join(
                f"id={user.pk}, username={user.get_username()!r}, email={user.email!r}, "
                f"is_staff={user.is_staff}, is_superuser={user.is_superuser}"
                for user in accounts
            )
            raise CommandError(
                "Other Django administrator accounts must be manually reviewed before "
                "initialization. No accounts were changed: " + details
            )

    def _check_preset_roles(self):
        for name in ("Super Admin", "System Admin"):
            exists = RoleNameReservation.objects.filter(
                name=name,
                is_current=True,
                role__role_type=WMSRole.RoleType.SYSTEM_PRESET,
                role__group__name=name,
            ).exists()
            if not exists:
                raise CommandError(
                    f"Required preset role {name!r} is missing or inconsistent. "
                    "Resolve the Group migration conflict before initialization."
                )

    def _assert_initialized_state(self, username):
        User = get_user_model()
        profiles = list(
            UserProfile.objects.filter(
                user_type=UserProfile.UserType.SUPER_ADMIN
            ).select_related("user")
        )
        if len(profiles) != 1:
            raise CommandError(
                "initialized=True but the canonical Super Admin Profile count is inconsistent."
            )
        profile = profiles[0]
        user = profile.user
        if (
            user.username != username
            or not user.is_active
            or not user.is_staff
            or not user.is_superuser
            or profile.is_manually_locked
            or (profile.locked_until and profile.locked_until > timezone.now())
        ):
            raise CommandError(
                "initialized=True but the selected canonical account is inconsistent; "
                "ordinary initialization cannot repair it."
            )
        self._check_admin_accounts(excluding_user_id=user.pk)
