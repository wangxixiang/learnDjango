from django.test import TestCase
from django.urls import reverse


class LoginRequiredMiddlewareTest(TestCase):
    def test_anonymous_user_is_redirected_to_login_with_next_parameter(self):
        response = self.client.get(reverse("inbound_list"))

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response,
            f"{reverse('login')}?next={reverse('inbound_list')}",
            fetch_redirect_response=False,
        )
