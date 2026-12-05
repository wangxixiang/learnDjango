from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command, CommandError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hello.models import UserProfile, WMSInstallationState
from hello.services.account_security import (
    AUTH_VERSION_SESSION_KEY,
    invalidate_auth_sessions,
    lock_profile,
    unlock_profile,
    reset_user_password,
    set_account_active,
)
from hello.validators import WMSPasswordComplexityValidator


class PasswordPolicyTests(TestCase):
    def test_password_needs_length_uppercase_lowercase_and_number_but_not_symbol(self):
        validator = WMSPasswordComplexityValidator()
        validator.validate("GoodPassword9")

        for password in ("goodpassword9", "GOODPASSWORD9", "GoodPassword", "good9"):
            with self.subTest(password=password):
                with self.assertRaises(ValidationError):
                    validator.validate(password)

    def test_configured_password_validators_reject_username_and_common_passwords(self):
        User = get_user_model()
        user = User.objects.create_user(username="StrongUser9")
        from django.contrib.auth.password_validation import validate_password

        with self.assertRaises(ValidationError):
            validate_password("StrongUser9", user=user)
        with self.assertRaises(ValidationError):
            validate_password("password", user=user)
        validate_password("SecureWarehouse9", user=user)


class AccountSecurityFlowTests(TestCase):
    def setUp(self):
        self.User = get_user_model()

    def create_user(self, username="employee", password="OldPassword9XY", **kwargs):
        return self.User.objects.create_user(username=username, password=password, **kwargs)

    def test_five_bad_passwords_lock_account_for_fifteen_minutes_and_show_remaining_time(self):
        user = self.create_user()
        for attempt in range(5):
            response = self.client.post(
                reverse("login"),
                {"username": user.username, "password": "wrong"},
            )
        profile = user.wms_profile
        profile.refresh_from_db()

        self.assertEqual(profile.failed_login_count, 5)
        self.assertGreater(profile.locked_until, timezone.now())
        self.assertAlmostEqual((profile.locked_until - timezone.now()).total_seconds(), 900, delta=2)
        self.assertContains(response, "账号暂时锁定")
        self.assertContains(response, "15 分钟")

        response = self.client.post(
            reverse("login"),
            {"username": user.username, "password": "OldPassword9XY"},
        )
        self.assertContains(response, "账号暂时锁定")

    def test_successful_login_clears_failed_attempts(self):
        user = self.create_user()
        profile = user.wms_profile
        profile.failed_login_count = 3
        profile.save(update_fields=["failed_login_count"])

        response = self.client.post(
            reverse("login"),
            {"username": user.username, "password": "OldPassword9XY"},
        )
        profile.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(profile.failed_login_count, 0)
        self.assertIsNone(profile.locked_until)
        self.assertEqual(self.client.session[AUTH_VERSION_SESSION_KEY], profile.auth_version)

    def test_expired_lock_is_released_and_login_starts_a_clean_session(self):
        user = self.create_user()
        profile = user.wms_profile
        profile.failed_login_count = 5
        profile.locked_until = timezone.now() - timedelta(seconds=1)
        profile.save(update_fields=["failed_login_count", "locked_until"])

        response = self.client.post(
            reverse("login"),
            {"username": user.username, "password": "OldPassword9XY"},
        )
        profile.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(profile.failed_login_count, 0)
        self.assertIsNone(profile.locked_until)

    def test_auth_version_change_revokes_existing_session_on_next_request(self):
        user = self.create_user()
        profile = user.wms_profile
        profile.user_type = UserProfile.UserType.NORMAL_USER
        profile.save(update_fields=["user_type"])
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("home")).status_code, 200)

        profile.refresh_from_db()
        invalidate_auth_sessions(profile)
        response = self.client.get(reverse("home"))

        self.assertRedirects(
            response, reverse("login"), fetch_redirect_response=False
        )
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_pending_user_can_only_open_pending_page_and_logout(self):
        user = self.create_user()
        self.client.force_login(user)

        self.assertEqual(self.client.get(reverse("account_pending")).status_code, 200)
        for url in (reverse("home"), reverse("inbound_list"), reverse("inventory_list")):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertRedirects(
                    response, reverse("account_pending"), fetch_redirect_response=False
                )
        response = self.client.post(reverse("inbound_create"), {})
        self.assertRedirects(
            response, reverse("account_pending"), fetch_redirect_response=False
        )
        response = self.client.post(reverse("logout"))
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_forced_password_change_blocks_business_pages_then_releases_user(self):
        user = self.create_user()
        profile = user.wms_profile
        profile.user_type = UserProfile.UserType.NORMAL_USER
        profile.must_change_password = True
        profile.temporary_password_expires_at = timezone.now() + timedelta(hours=1)
        profile.save(
            update_fields=[
                "user_type",
                "must_change_password",
                "temporary_password_expires_at",
            ]
        )
        self.client.force_login(user)

        response = self.client.get(reverse("home"))
        self.assertRedirects(
            response, reverse("password_change"), fetch_redirect_response=False
        )
        response = self.client.post(
            reverse("password_change"),
            {
                "new_password1": "NewSecureWarehouse9",
                "new_password2": "NewSecureWarehouse9",
            },
        )

        profile.refresh_from_db()
        user.refresh_from_db()
        self.assertRedirects(response, reverse("password_change_done"), fetch_redirect_response=False)
        self.assertFalse(profile.must_change_password)
        self.assertIsNone(profile.temporary_password_expires_at)
        self.assertTrue(user.check_password("NewSecureWarehouse9"))
        self.assertEqual(self.client.session[AUTH_VERSION_SESSION_KEY], profile.auth_version)
        self.assertEqual(self.client.get(reverse("home")).status_code, 200)

    def test_expired_temporary_password_only_allows_expired_page_and_logout(self):
        user = self.create_user()
        profile = user.wms_profile
        profile.user_type = UserProfile.UserType.NORMAL_USER
        profile.must_change_password = True
        profile.temporary_password_expires_at = timezone.now() - timedelta(seconds=1)
        profile.save(
            update_fields=[
                "user_type",
                "must_change_password",
                "temporary_password_expires_at",
            ]
        )
        self.client.force_login(user)

        response = self.client.get(reverse("home"))
        self.assertRedirects(
            response, reverse("password_expired"), fetch_redirect_response=False
        )
        response = self.client.get(reverse("password_change"))
        self.assertRedirects(
            response, reverse("password_expired"), fetch_redirect_response=False
        )
        self.assertEqual(self.client.get(reverse("password_expired")).status_code, 200)

    def test_admin_requires_canonical_initialized_super_admin(self):
        user = self.create_user(is_staff=True, is_superuser=True)
        profile = user.wms_profile
        profile.user_type = UserProfile.UserType.SUPER_ADMIN
        profile.save(update_fields=["user_type"])
        self.client.force_login(user)

        response = self.client.get("/admin/")
        self.assertNotEqual(response.status_code, 200)
        self.assertFalse(WMSInstallationState.objects.get(pk=1).initialized)

    def test_disabled_user_cannot_use_an_existing_session(self):
        user = self.create_user()
        profile = user.wms_profile
        profile.user_type = UserProfile.UserType.NORMAL_USER
        profile.save(update_fields=["user_type"])
        self.client.force_login(user)
        user.is_active = False
        user.save(update_fields=["is_active"])

        response = self.client.get(reverse("home"))
        self.assertTrue(response.url.startswith(reverse("login")))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_password_content_is_not_rendered_in_login_response(self):
        user = self.create_user()
        secret = "WrongSecret123"
        response = self.client.post(
            reverse("login"), {"username": user.username, "password": secret}
        )
        self.assertNotContains(response, secret)



    def test_manual_lock_revokes_sessions_and_unlock_keeps_reason_history(self):
        user = self.create_user()
        profile = user.wms_profile
        profile.user_type = UserProfile.UserType.NORMAL_USER
        profile.save(update_fields=["user_type"])
        actor = self.create_user(username="administrator")
        self.client.force_login(user)
        original_version = profile.auth_version

        lock_profile(profile, "incident review", actor=actor)
        profile.refresh_from_db()
        self.assertTrue(profile.is_manually_locked)
        self.assertEqual(profile.manual_lock_reason, "incident review")
        self.assertGreater(profile.auth_version, original_version)
        response = self.client.get(reverse("home"))
        self.assertTrue(response.url.startswith(reverse("login")))

        unlock_profile(profile)
        profile.refresh_from_db()
        self.assertFalse(profile.is_manually_locked)
        self.assertEqual(profile.manual_lock_reason, "incident review")
        self.assertEqual(profile.failed_login_count, 0)

    def test_password_reset_hashes_a_temporary_password_and_revokes_old_session(self):
        user = self.create_user()
        user.wms_profile.user_type = UserProfile.UserType.NORMAL_USER
        user.wms_profile.save(update_fields=["user_type"])
        self.client.force_login(user)
        old_version = user.wms_profile.auth_version

        temporary_password = reset_user_password(user)
        user.refresh_from_db()
        user.wms_profile.refresh_from_db()
        self.assertFalse(user.check_password("OldPassword9XY"))
        self.assertTrue(user.check_password(temporary_password))
        self.assertTrue(user.wms_profile.must_change_password)
        self.assertGreater(user.wms_profile.auth_version, old_version)
        response = self.client.get(reverse("home"))
        self.assertTrue(response.url.startswith(reverse("login")))

        response = self.client.post(
            reverse("login"),
            {"username": user.username, "password": temporary_password},
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.get(reverse("home"))
        self.assertEqual(response.url, reverse("password_change"))
class SuperAdminInitializationCommandTests(TestCase):
    def setUp(self):
        self.User = get_user_model()

    def run_init(self, username, password="SafeInitialPass9Z"):
        with patch(
            "hello.management.commands.init_superadmin.getpass.getpass",
            side_effect=[password, password],
        ):
            output = StringIO()
            call_command(
                "init_superadmin",
                username=username,
                confirm_username=username,
                stdout=output,
            )
            return output.getvalue()

    def test_init_requires_manual_target_and_creates_only_selected_super_admin(self):
        target = self.User.objects.create_user(username="chosen")
        pending = self.User.objects.create_user(username="not-yet-confirmed")

        output = self.run_init("chosen")
        target.refresh_from_db()
        target.wms_profile.refresh_from_db()
        pending.refresh_from_db()

        self.assertIn("initialized", output)
        self.assertTrue(target.is_staff)
        self.assertTrue(target.is_superuser)
        self.assertTrue(target.check_password("SafeInitialPass9Z"))
        self.assertEqual(target.wms_profile.user_type, UserProfile.UserType.SUPER_ADMIN)
        self.assertTrue(target.wms_profile.must_change_password)
        self.assertFalse(WMSInstallationState.objects.get(pk=1).initialized is False)
        self.assertEqual(pending.wms_profile.user_type, UserProfile.UserType.PENDING)
        self.assertFalse(pending.groups.exists())
        self.assertFalse(pending.user_permissions.exists())
        self.assertFalse(pending.is_staff)
        self.assertFalse(pending.is_superuser)

    def test_other_staff_or_superuser_accounts_are_reported_and_untouched(self):
        target = self.User.objects.create_user(username="chosen")
        cases = (("extra_staff", {"is_staff": True}), ("extra_superuser", {"is_superuser": True}))
        for extra_username, flags in cases:
            with self.subTest(flags=flags):
                extra = self.User.objects.create_user(username=extra_username, **flags)
                with patch(
                    "hello.management.commands.init_superadmin.getpass.getpass"
                ) as getpass_mock:
                    with self.assertRaisesRegex(CommandError, extra.username):
                        call_command(
                            "init_superadmin",
                            username=target.username,
                            confirm_username=target.username,
                        )
                getpass_mock.assert_not_called()
                extra.refresh_from_db()
                self.assertEqual(extra.is_staff, flags.get("is_staff", False))
                self.assertEqual(extra.is_superuser, flags.get("is_superuser", False))
                self.assertFalse(WMSInstallationState.objects.get(pk=1).initialized)

    def test_initialization_is_idempotent_and_does_not_prompt_again(self):
        self.User.objects.create_user(username="chosen")
        self.run_init("chosen")
        with patch(
            "hello.management.commands.init_superadmin.getpass.getpass"
        ) as getpass_mock:
            call_command(
                "init_superadmin",
                username="chosen",
                confirm_username="chosen",
                stdout=StringIO(),
            )
        getpass_mock.assert_not_called()
        self.assertEqual(UserProfile.objects.filter(user_type=UserProfile.UserType.SUPER_ADMIN).count(), 1)

    def test_inconsistent_initialized_state_fails_closed(self):
        self.User.objects.create_user(username="chosen")
        state = WMSInstallationState.objects.get(pk=1)
        state.initialized = True
        state.save(update_fields=["initialized", "updated_at"])

        with self.assertRaisesRegex(CommandError, "inconsistent"):
            call_command(
                "init_superadmin",
                username="chosen",
                confirm_username="chosen",
                stdout=StringIO(),
            )
        self.assertFalse(UserProfile.objects.filter(user_type=UserProfile.UserType.SUPER_ADMIN).exists())

    def test_username_confirmation_must_match(self):
        self.User.objects.create_user(username="chosen")
        with self.assertRaisesRegex(CommandError, "must match"):
            call_command(
                "init_superadmin",
                username="chosen",
                confirm_username="other",
                stdout=StringIO(),
            )

    def test_password_confirmation_and_policy_are_enforced_without_state_change(self):
        self.User.objects.create_user(username="chosen")
        with patch(
            "hello.management.commands.init_superadmin.getpass.getpass",
            side_effect=["weak", "weak"],
        ):
            with self.assertRaises(CommandError):
                call_command(
                    "init_superadmin",
                    username="chosen",
                    confirm_username="chosen",
                    stdout=StringIO(),
                )
        self.assertFalse(WMSInstallationState.objects.get(pk=1).initialized)
        self.assertFalse(UserProfile.objects.filter(user_type=UserProfile.UserType.SUPER_ADMIN).exists())




    def test_initialization_can_create_the_explicitly_selected_first_account(self):
        output = self.run_init("fresh_super_admin")
        user = self.User.objects.get(username="fresh_super_admin")
        self.assertIn("initialized", output)
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)
        self.assertEqual(user.wms_profile.user_type, UserProfile.UserType.SUPER_ADMIN)

    def test_manual_cleanup_of_extra_admin_flags_allows_safe_rerun(self):
        target = self.User.objects.create_user(username="chosen")
        extra = self.User.objects.create_user(username="old_staff", is_staff=True)
        with patch(
            "hello.management.commands.init_superadmin.getpass.getpass"
        ) as getpass_mock:
            with self.assertRaisesRegex(CommandError, "old_staff"):
                call_command(
                    "init_superadmin",
                    username="chosen",
                    confirm_username="chosen",
                )
        getpass_mock.assert_not_called()
        extra.is_staff = False
        extra.is_superuser = False
        extra.save(update_fields=["is_staff", "is_superuser"])

        self.run_init("chosen")
        target.refresh_from_db()
        extra.refresh_from_db()
        self.assertTrue(WMSInstallationState.objects.get(pk=1).initialized)
        self.assertTrue(target.is_staff and target.is_superuser)
        self.assertFalse(extra.is_staff or extra.is_superuser)
        self.assertEqual(extra.wms_profile.user_type, UserProfile.UserType.PENDING)

    def test_django_createsuperuser_shortcut_is_disabled(self):
        with self.assertRaisesRegex(CommandError, "disabled"):
            call_command("createsuperuser", stdout=StringIO())
