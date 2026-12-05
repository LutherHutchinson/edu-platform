from django.urls import path

from config import health

urlpatterns = [path("health/ready", health.ready)]
