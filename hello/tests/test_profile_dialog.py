from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from hello.models import OperationLog, UserProfile, WMSInstallationState


class ProfileDialogTests(TestCase):
    def setUp(self):
        WMSInstallationState.objects.update_or_create(singleton=1, defaults={"initialized": True})
        self.user = get_user_model().objects.create_user(
            username="modal-admin", password="LocalModalPass123!", is_staff=True, is_superuser=True,
        )
        self.profile = self.user.wms_profile
        self.profile.user_type = UserProfile.UserType.SUPER_ADMIN
        self.profile.save(update_fields=["user_type"])
        self.client.force_login(self.user)
        self.url = reverse("profile")
        self.headers = {"HTTP_ACCEPT": "application/json"}

    def test_profile_only_in_dropdown_before_sign_out(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, 'id="wms-profile-open"')
        self.assertContains(response, '<dialog id="wms-profile-dialog', count=1)
        body = response.content.decode()
        self.assertLess(body.index('id="wms-profile-open"'), body.index('Sign out'))
        self.assertNotContains(response, f'href="{self.url}"')
        self.assertNotContains(self.client.get(reverse("home"), {"wms_tab": 1}), 'id="wms-profile-dialog"')
        self.assertRedirects(self.client.get(self.url), reverse("home") + "?profile=1")

    def test_admin_can_load_and_save_profile_without_navigation(self):
        detail = self.client.get(self.url, **self.headers)
        self.assertEqual(detail.json()["full_name"], "")
        self.assertTrue(detail.json()["requires_password"])
        self.assertIn("no-store", detail.headers["Cache-Control"])
        values = {"version": detail.json()["version"], "full_name": "仓库管理员",
                  "phone": "123", "email": "modal@example.test"}
        self.assertEqual(self.client.post(self.url, values, **self.headers).status_code, 403)
        values["current_password"] = "LocalModalPass123!"
        saved = self.client.post(self.url, values, **self.headers)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["profile"]["email"], values["email"])
        self.assertEqual(self.client.post(self.url, values, **self.headers).status_code, 409)
        self.assertTrue(OperationLog.objects.filter(operation_type="USER_PROFILE_UPDATE").exists())

    def test_modal_password_change_preserves_login(self):
        url = reverse("superadmin_password_change")
        payload = {"current_password": "wrong", "new_password1": "ChangedModal987!", "new_password2": "ChangedModal987!"}
        self.assertEqual(self.client.post(url, payload, **self.headers).status_code, 400)
        payload["current_password"] = "LocalModalPass123!"
        self.assertEqual(self.client.post(url, payload, **self.headers).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(payload["new_password1"]))
        self.assertEqual(self.client.get(self.url, **self.headers).status_code, 200)

    def test_profile_write_still_requires_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(self.url, {}, **self.headers).status_code, 403)
