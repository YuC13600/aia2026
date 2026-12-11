from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("welcome/", views.welcome, name="welcome"),
    path("guest/start/", views.guest_start, name="guest_start"),
    path("signup/", views.signup, name="signup"),
    path("login/", views.LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("password/", views.PasswordChangeView.as_view(), name="password_change"),
    path("password/forgot/", views.reset_request, name="reset_request"),
    path("password/reset/", views.reset_confirm, name="reset_confirm"),
    path("profile/", views.profile, name="profile"),
    path("profile/preview/", views.profile_preview, name="profile_preview"),
    path("guest/reset/", views.reset_guest, name="reset_guest"),
    path("delete/", views.delete_account, name="delete_account"),
]
