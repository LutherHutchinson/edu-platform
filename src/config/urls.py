from django.urls import include, path

from config import health, theme

urlpatterns = [
    path("health/ready", health.ready),
    path("theme", theme.switch, name="theme"),
    path("", include("modules.identity.urls")),
    path("", include("modules.courses.urls")),
    path("", include("workflows.urls")),
]
