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
    path("teaching/<uuid:offering>/schedule", views.teaching_schedule, name="teaching_schedule"),
    path("teaching/<uuid:offering>/schedule/availability", views.schedule_availability, name="schedule_availability"),
    path("teaching/<uuid:offering>/schedule/deadline", views.schedule_deadline, name="schedule_deadline"),
    path("teaching/<uuid:offering>/schedule/late-policy", views.schedule_late_policy, name="schedule_late_policy"),
    path("materials", views.materials, name="materials"),
    path("materials/courses/<uuid:course>", views.materials_course, name="materials_course"),
    path("materials/courses/<uuid:course>/lectures/new", views.new_lecture, name="new_lecture"),
    path("materials/lectures/<uuid:lecture>", views.edit_lecture, name="edit_lecture"),
    path("materials/courses/<uuid:course>/assignments", views.materials_assignments, name="materials_assignments"),
    path("materials/courses/<uuid:course>/assignments/new", views.new_assignment, name="new_assignment"),
    path("materials/courses/<uuid:course>/series", views.new_series, name="new_series"),
    path("materials/assignments/<uuid:assignment>", views.edit_assignment, name="edit_assignment"),
    path("materials/templates", views.materials_templates, name="materials_templates"),
    path("materials/templates/new", views.new_template, name="new_template"),
    path("materials/templates/<uuid:template>/check", views.check_template, name="check_template"),
    path("materials/articles", views.materials_articles, name="materials_articles"),
    path("materials/articles/new", views.new_article, name="new_article"),
    path("materials/articles/<uuid:article>", views.edit_article, name="edit_article"),
    path("password/issue", views.issue, name="issue"),
    path("reference", views.reference, name="reference"),
    path("reference/<uuid:article>", views.article, name="article"),
    path("my/courses", views.courses, name="courses"),
    path("my/courses/<uuid:offering>", views.course, name="course"),
    path("my/courses/<uuid:offering>/sandbox", views.sandbox_page, name="sandbox"),
    path("my/courses/<uuid:offering>/sandbox/run", views.sandbox_run, name="sandbox_run"),
    path("my/courses/<uuid:offering>/sandbox/result/<uuid:execution>", views.sandbox_result, name="sandbox_result"),
    path("my/courses/<uuid:offering>/lectures/<uuid:lecture>", views.lecture, name="lecture"),
    path(
        "my/courses/<uuid:offering>/lectures/<uuid:lecture>/files/<uuid:file>",
        views.lecture_file,
        name="lecture_file",
    ),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>", views.practice, name="practice"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/start", views.start, name="practice_start"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/state", views.state, name="practice_state"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/draft", views.draft, name="practice_draft"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/run", views.run, name="practice_run"),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/session", views.open_session, name="practice_session"),
    path(
        "my/courses/<uuid:offering>/practices/<uuid:assignment>/session/close",
        views.close_session,
        name="practice_session_close",
    ),
    path("my/courses/<uuid:offering>/practices/<uuid:assignment>/reset", views.reset, name="practice_reset"),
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
