from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.test import TestCase
from django.urls import reverse

from hello.models import UserProfile


class ListComparePageTests(TestCase):
    def test_sidebar_and_workspace_tab_do_not_require_a_selected_warehouse(self):
        user = get_user_model().objects.create_user(username="list-compare-user")
        UserProfile.objects.filter(user=user).update(user_type=UserProfile.UserType.NORMAL_USER)
        self.client.force_login(user)

        url = reverse("list_compare")
        self.assertContains(self.client.get(reverse("home")), f'href="{url}"')
        home = self.client.get(reverse("home"))
        self.assertContains(home, "<p>列表比对</p>", html=True)
        self.assertContains(home, ">XI WMS</span>")
        self.assertContains(home, "hello/xi-wms-mark.svg")
        self.assertIsNotNone(finders.find("hello/xi-wms-mark.svg"))
        workspace = self.client.get(reverse("home"), {"wms_tab": 1})
        self.assertContains(workspace, 'id="workbench-tools"')
        self.assertContains(workspace, f'href="{url}" data-wms-tab-link>列表比对</a>')
        response = self.client.get(url, {"wms_tab": 1})
        self.assertContains(response, "<h1 class=\"h4 mb-0\">列表比对</h1>", html=True)
        self.assertContains(response, "wms-tab-page")
        self.assertContains(response, 'class="app-content-header visually-hidden"')
        self.assertContains(response, "<textarea", count=5)
        self.assertContains(response, "readonly", count=3)
        self.assertContains(response, "/static/hello/list_compare.js")
        self.assertIsNotNone(finders.find("hello/list_compare.js"))
        self.assertEqual(self.client.post(url, {"input_a": "not submitted"}).status_code, 405)

    def test_workspace_and_login_use_brand_favicon(self):
        favicon = f'<link rel="icon" type="image/svg+xml" href="{static("hello/xi-wms-mark.svg")}">'
        self.assertContains(self.client.get(reverse("login")), favicon, html=True)
        user = get_user_model().objects.create_user(username="favicon-user")
        UserProfile.objects.filter(user=user).update(user_type=UserProfile.UserType.NORMAL_USER)
        self.client.force_login(user)
        for page in ("home", "list_compare"):
            with self.subTest(page=page):
                self.assertContains(self.client.get(reverse(page)), favicon, html=True)

    def test_anonymous_visitor_is_redirected_to_login(self):
        url = reverse("list_compare")
        self.assertRedirects(
            self.client.get(url), f"{reverse('login')}?next={url}", fetch_redirect_response=False,
        )
