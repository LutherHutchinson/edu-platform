from django.urls import path

from workflows import views

app_name = "workflows"

urlpatterns = [
    path("password/issue", views.issue, name="issue"),
    path("reference", views.reference, name="reference"),
    path("reference/<uuid:article>", views.article, name="article"),
    path("my/courses", views.courses, name="courses"),
    path("my/courses/<uuid:offering>", views.course, name="course"),
    path("my/courses/<uuid:offering>/lectures/<uuid:lecture>", views.lecture, name="lecture"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>", views.practice, name="practice"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/start", views.start, name="practice_start"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/state", views.state, name="practice_state"),
]
