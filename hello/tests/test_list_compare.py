from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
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
        self.assertContains(self.client.get(reverse("home")), "<p>列表比对</p>", html=True)
        response = self.client.get(url, {"wms_tab": 1})
        self.assertContains(response, "<h1 class=\"h4 mb-0\">列表比对</h1>", html=True)
        self.assertContains(response, "wms-tab-page")
        self.assertContains(response, 'class="app-content-header visually-hidden"')
        self.assertContains(response, "<textarea", count=5)
        self.assertContains(response, "readonly", count=3)
        self.assertContains(response, "/static/hello/list_compare.js")
        self.assertIsNotNone(finders.find("hello/list_compare.js"))
        self.assertEqual(self.client.post(url, {"input_a": "not submitted"}).status_code, 405)

    def test_anonymous_visitor_is_redirected_to_login(self):
        url = reverse("list_compare")
        self.assertRedirects(
            self.client.get(url), f"{reverse('login')}?next={url}", fetch_redirect_response=False,
        )
