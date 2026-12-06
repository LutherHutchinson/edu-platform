from django.urls import include, path

from config import health

urlpatterns = [
    path("health/ready", health.ready),
    path("", include("modules.identity.urls")),
    path("", include("modules.courses.urls")),
    path("", include("workflows.urls")),
]
