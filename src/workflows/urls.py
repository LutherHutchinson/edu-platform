from django.urls import path

from workflows import views

app_name = "workflows"

urlpatterns = [
    path("teaching/<uuid:offering>/submissions", views.review_list, name="review_list"),
    path(
        "teaching/<uuid:offering>/submissions/<uuid:submission>",
        views.review_submission,
        name="review_submission",
    ),
    path(
        "teaching/<uuid:offering>/submissions/<uuid:submission>/grade",
        views.review_grade,
        name="review_grade",
    ),
    path("password/issue", views.issue, name="issue"),
    path("reference", views.reference, name="reference"),
    path("reference/<uuid:article>", views.article, name="article"),
    path("my/courses", views.courses, name="courses"),
    path("my/courses/<uuid:offering>", views.course, name="course"),
    path("my/courses/<uuid:offering>/lectures/<uuid:lecture>", views.lecture, name="lecture"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>", views.practice, name="practice"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/start", views.start, name="practice_start"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/state", views.state, name="practice_state"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/draft", views.draft, name="practice_draft"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/run", views.run, name="practice_run"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/submit", views.submit, name="practice_submit"),
    path(
        "my/courses/<uuid:offering>/practices/<uuid:assignment>/submission",
        views.submission,
        name="practice_submission",
    ),
    path(
        "my/courses/<uuid:offering>/practices/<uuid:assignment>/result/<uuid:execution>",
        views.result,
        name="practice_result",
    ),
]
