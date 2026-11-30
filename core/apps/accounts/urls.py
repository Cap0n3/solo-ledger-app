from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path(
        "password-change/", views.PasswordChangeView.as_view(), name="password_change"
    ),
    path(
        "password-change/done/",
        views.PasswordChangeDoneView.as_view(),
        name="password_change_done",
    ),
    path("help/", views.help_view, name="help"),
    path("settings/", views.settings_view, name="settings"),
    path("settings/profile/", views.profile_update_view, name="profile_update"),
    path("settings/avatar/", views.avatar_update_view, name="avatar_update"),
    path("settings/avatar/remove/", views.avatar_remove_view, name="avatar_remove"),
    path(
        "settings/payment-keywords/",
        views.payment_keywords_update_view,
        name="payment_keywords_update",
    ),
    path(
        "settings/payment-due-day/",
        views.payment_due_day_update_view,
        name="payment_due_day_update",
    ),
    path(
        "settings/lesson-years/new/",
        views.lesson_year_create_view,
        name="lesson_year_create",
    ),
    path(
        "settings/lesson-years/<int:lesson_year_id>/edit/",
        views.lesson_year_update_view,
        name="lesson_year_update",
    ),
]
