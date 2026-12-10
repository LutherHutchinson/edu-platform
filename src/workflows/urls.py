from django.urls import path

from workflows import views

app_name = "workflows"

urlpatterns = [
    path("password/issue", views.issue, name="issue"),
    path("my/courses", views.courses, name="courses"),
    path("my/courses/<uuid:offering>", views.course, name="course"),
    path("my/courses/<uuid:offering>/lectures/<uuid:lecture>", views.lecture, name="lecture"),
]
