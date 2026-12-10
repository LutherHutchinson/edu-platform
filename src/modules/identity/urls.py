from django.urls import path

from modules.identity import views

app_name = "identity"

urlpatterns = [
    path("register", views.register, name="register"),
    path("login", views.login, name="login"),
    path("logout", views.logout, name="logout"),
    path("password/reset", views.reset, name="reset"),
    path("account/events", views.events, name="events"),
    path("account/profile", views.profile, name="profile"),
    path("account/settings", views.settings_page, name="settings"),
    path("account/password", views.password, name="password"),
    path("totp", views.enroll, name="totp"),
    path("totp/confirm", views.confirm, name="totp_confirm"),
]
