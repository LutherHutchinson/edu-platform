from django.urls import path

from modules.courses import views

app_name = "courses"

urlpatterns = [
    path("courses/join", views.join, name="join"),
    path("teaching", views.teaching, name="teaching"),
    path("teaching/<uuid:offering>", views.offering, name="offering"),
    path("teaching/<uuid:offering>/invites", views.create_invite, name="create_invite"),
    path("teaching/<uuid:offering>/invites/<uuid:invite>/disable", views.disable_invite, name="disable_invite"),
    path("teaching/<uuid:offering>/approve", views.approve, name="approve"),
    path("teaching/<uuid:offering>/reject", views.reject, name="reject"),
]
