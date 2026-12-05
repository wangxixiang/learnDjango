from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from hello import account_views


urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/login/", account_views.WMSLoginView.as_view(), name="login"),
    path(
        "accounts/logout/",
        auth_views.LogoutView.as_view(next_page="login"),
        name="logout",
    ),
    path(
        "accounts/password_change/",
        account_views.forced_password_change,
        name="password_change",
    ),
    path(
        "accounts/password_change/done/",
        account_views.password_change_done,
        name="password_change_done",
    ),
    path("", include("hello.urls")),
    path("accounts/", include("django.contrib.auth.urls")),
]
