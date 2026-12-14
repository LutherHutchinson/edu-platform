"""Задания, версии и критерии из браузера (WORK-M1A-027, срез 4)."""

import json
from decimal import Decimal

import pytest
from assignment_support import content, make_course, new_assignment
from assignment_support import publish as publish_v
from course_support import enroll, interval, make_offering, make_teacher
from django.core.files.uploadedfile import SimpleUploadedFile
from env_support import make_template
from people import actor, make_user
from web import get, post, signed_in

from modules.assessment.models import CriteriaVersion, TestSet
from modules.assignments.models import Assignment, AssignmentSeries, AssignmentVersion
from modules.courses import commands as courses
from modules.courses.contracts import Target
from modules.environments.models import TemplateCheck

pytestmark = pytest.mark.django_db

SECRET = "SELECT name FROM field -- hidden-marker"
STATEMENT = "# Поля\n\nВыведите названия полей."


def passed_template(title="Поля", status="passed"):
    tpl = make_template()
    tpl.title = title
    tpl.save(update_fields=["title"])
    TemplateCheck.objects.create(template=tpl, status=status)
    return tpl


def criteria_file(data=None, raw=None):
    data = data or {
        "criteria": [{"key": "names", "weight": 1.5, "title": "Названия полей"}],
        "tests": {"names": {"query": SECRET, "expected": {"columns": ["name"], "rows": [["north"]]}}},
    }
    body = raw if raw is not None else json.dumps(data, ensure_ascii=False).encode()
    return SimpleUploadedFile("criteria.json", body, content_type="application/json")


def criteria_with_column(name):
    """name уже записан JSON-экранированием."""
    head = '{"criteria": [{"key": "a", "weight": 1, "title": "t"}], '
    test = '"tests": {"a": {"query": "SELECT 1", "expected": {"columns": ["' + name + '"], "rows": []}}}}'
    return (head + test).encode()


@pytest.fixture
def course():
    return make_course()


@pytest.fixture
def author():
    return signed_in(content())


@pytest.fixture
def tpl():
    return passed_template()


def new_url(course):
    return f"/materials/courses/{course.uuid}/assignments/new"


def form(tpl, **kw):
    base = {
        "slug": "fields",
        "kind": "graded",
        "series": "",
        "position": "",
        "statement": STATEMENT,
        "template": str(tpl.uuid),
        "max_score": "10,5",
        "max_attempts": "3",
        "expected_number": "0",
        "action": "publish",
    }
    return {k: v for k, v in (base | kw).items() if v is not None}


def text(response):
    return response.content.decode()


def nothing_published():
    return not (Assignment.objects.exists() or AssignmentVersion.objects.exists() or CriteriaVersion.objects.exists())


def test_materials_lead_to_the_assignments_of_a_course(author, course):
    listing = f"/materials/courses/{course.uuid}/assignments"

    assert f'href="{listing}"' in text(get(author, f"/materials/courses/{course.uuid}"))
    assert f'href="{new_url(course)}"' in text(get(author, listing))


def test_an_assignment_with_criteria_is_published_in_one_step(author, course, tpl):
    done = post(author, new_url(course), form(tpl, criteria=criteria_file()))

    item = Assignment.objects.get()
    assert done.status_code == 302 and done["Location"] == f"/materials/assignments/{item.uuid}?published=1"
    version = AssignmentVersion.objects.get()
    assert (version.number, version.max_score, version.max_attempts) == (1, Decimal("10.50"), 3)
    assert version.environment_template_id == tpl.uuid and version.statement == STATEMENT
    row = CriteriaVersion.objects.get()
    assert row.assignment_version == version.uuid and row.criteria[0]["weight"] == "1.5"
    assert TestSet.objects.get().manifest["names"]["query"] == SECRET
    page = text(get(author, done["Location"]))
    assert "Опубликована версия 1" in page and "Названия полей" in page
    assert "hidden-marker" not in page
    assert "Поля" in text(get(author, f"/materials/courses/{course.uuid}/assignments"))


def test_the_student_sees_the_statement_and_no_hidden_tests(author, course, tpl):
    offering = make_offering(course=course)
    teacher = make_teacher(offering)
    student = enroll(offering, teacher)
    post(author, new_url(course), form(tpl, criteria=criteria_file()))
    item = Assignment.objects.get()
    courses.set_availability(
        teacher, offering.uuid, offering.group_uuids[0], Target("assignment", item.uuid), *interval(start=-1), None
    )

    pages = [
        get(signed_in(student), f"/my/courses/{offering.uuid}/practices/{item.uuid}"),
        get(signed_in(teacher), f"/teaching/{offering.uuid}/schedule"),
    ]

    assert [p.status_code for p in pages] == [200, 200]
    assert "Выведите названия полей" in text(pages[0])
    assert all("hidden-marker" not in text(p) for p in pages)


def test_an_assignment_without_criteria_is_marked_as_manual(author, course, tpl):
    done = post(author, new_url(course), form(tpl))

    assert done.status_code == 302 and not CriteriaVersion.objects.exists()
    assert "оценка ставится вручную" in text(get(author, done["Location"]))


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"{not json", "не JSON"),
        (b"[1]", "criteria и tests"),
        (b'{"criteria": [], "tests": {}}', "критерии: список"),
        (b'{"criteria": [{"key": "a", "weight": NaN, "title": "t"}], "tests": {}}', "не JSON"),
        (b"[" * 100_000, "не JSON"),
        (b"\xff\xfe", "UTF-8"),
        (b" " * 500_001, "500 КБ"),
        (b'{"criteria": [{"key": "a", "weight": 1, "title": "t"}], "tests": {}}', "тесты: ровно"),
        (criteria_with_column("\\u0000"), "columns"),
        (criteria_with_column("\\ud800"), "columns"),
    ],
    ids=["syntax", "not_object", "empty", "nan", "deep", "encoding", "big", "no_tests", "nul_column", "surrogate"],
)
def test_a_bad_criteria_file_publishes_nothing(author, course, tpl, body, message):
    response = post(author, new_url(course), form(tpl, criteria=criteria_file(raw=body)))

    assert response.status_code == 422 and message in text(response)
    assert "Выведите названия полей" in text(response)
    assert nothing_published()


@pytest.mark.parametrize(
    "change",
    [
        {"max_score": "десять"},
        {"max_score": "NaN"},
        {"max_attempts": "0"},
        {"statement": " "},
        {"template": "nonsense"},
        {"slug": "Не адрес"},
        {"kind": "exam"},
        {"position": "2"},
        {"series": "nonsense", "position": "1"},
    ],
    ids=lambda change: next(iter(change)),
)
def test_bad_values_publish_nothing(author, course, tpl, change):
    response = post(author, new_url(course), form(tpl, **change))

    assert response.status_code == 422
    assert nothing_published()


@pytest.mark.parametrize("status", ["queued", "failed", None])
def test_only_a_checked_template_can_be_chosen(author, course, status):
    tpl = make_template() if status is None else passed_template("Плохой", status)

    offered = text(get(author, new_url(course)))
    response = post(author, new_url(course), form(tpl))

    assert str(tpl.uuid) not in offered
    assert response.status_code == 422 and nothing_published()


def test_a_new_version_keeps_the_old_one(author, course, tpl):
    post(author, new_url(course), form(tpl, criteria=criteria_file()))
    item = Assignment.objects.get()
    url = f"/materials/assignments/{item.uuid}"

    edit = text(get(author, url))
    assert "Выведите названия полей" in edit and 'name="expected_number" value="1"' in edit

    done = post(author, url, form(tpl, statement="Иначе", expected_number="1", criteria=criteria_file()))

    assert done.status_code == 302
    assert list(AssignmentVersion.objects.order_by("number").values_list("number", flat=True)) == [1, 2]
    assert CriteriaVersion.objects.count() == 2


def test_dropping_autocheck_in_a_new_version_needs_a_confirmation(author, course, tpl):
    post(author, new_url(course), form(tpl, criteria=criteria_file()))
    url = f"/materials/assignments/{Assignment.objects.get().uuid}"
    change = form(tpl, statement="Иначе", expected_number="1")

    refused = post(author, url, change)

    assert refused.status_code == 422 and "отметьте ручную проверку" in text(refused)
    assert AssignmentVersion.objects.count() == 1

    done = post(author, url, change | {"manual": "1"})

    assert done.status_code == 302
    assert (AssignmentVersion.objects.count(), CriteriaVersion.objects.count()) == (2, 1)


def test_the_same_new_assignment_twice_makes_one(author, course, tpl):
    first = post(author, new_url(course), form(tpl, criteria=criteria_file()))
    second = post(author, new_url(course), form(tpl, criteria=criteria_file()))

    assert second.status_code == 302 and second["Location"] == first["Location"]
    assert (AssignmentVersion.objects.count(), CriteriaVersion.objects.count()) == (1, 1)


def test_a_taken_address_is_refused(author, course, tpl):
    post(author, new_url(course), form(tpl))

    response = post(author, new_url(course), form(tpl, statement="Другое"))

    assert response.status_code == 409 and "заняты" in text(response)
    assert AssignmentVersion.objects.count() == 1


def test_two_tabs_do_not_make_two_versions(author, course, tpl):
    post(author, new_url(course), form(tpl))
    url = f"/materials/assignments/{Assignment.objects.get().uuid}"
    mine = form(tpl, statement="Моя", expected_number="1")
    post(author, url, mine)

    again = post(author, url, mine)
    other = post(author, url, form(tpl, statement="Чужая", expected_number="1"))
    other_tests = post(author, url, mine | {"criteria": criteria_file()})

    assert again.status_code == 302
    assert other.status_code == 409 and "Чужая" in text(other)
    assert other_tests.status_code == 409
    assert (AssignmentVersion.objects.count(), CriteriaVersion.objects.count()) == (2, 0)


def test_a_broken_form_number_is_refused(author, course, tpl):
    post(author, new_url(course), form(tpl))
    url = f"/materials/assignments/{Assignment.objects.get().uuid}"

    response = post(author, url, form(tpl, statement="Иначе", expected_number="x"))

    assert response.status_code == 422 and AssignmentVersion.objects.count() == 1


def test_an_assignment_made_without_a_version_can_get_one(author, course, tpl):
    item = new_assignment(course=course, slug="shell")

    done = post(author, f"/materials/assignments/{item.uuid}", form(tpl))

    assert done.status_code == 302 and AssignmentVersion.objects.get().number == 1


def test_preview_renders_without_publishing(author, course, tpl):
    markdown = "# Тема\n\n<script>alert(1)</script>"

    response = post(author, new_url(course), form(tpl, statement=markdown, action="preview"))

    assert response.status_code == 200 and "<h1>Тема</h1>" in text(response)
    assert "<script>alert(1)" not in text(response)
    assert nothing_published()


def test_a_series_is_created_once_and_takes_assignments(author, course, tpl):
    url = f"/materials/courses/{course.uuid}/series"

    first = post(author, url, {"title": "Неделя 1"})
    post(author, url, {"title": "Неделя 1"})

    series = AssignmentSeries.objects.get()
    assert first.status_code == 302
    post(author, new_url(course), form(tpl, series=str(series.uuid), position="1"))
    item = Assignment.objects.get()
    assert (item.series_id, item.series_position) == (series.pk, 1)
    assert "Неделя 1" in text(get(author, f"/materials/courses/{course.uuid}/assignments"))


@pytest.mark.parametrize("who", ["teacher", "student", "no_mfa", "admin"])
def test_others_get_nothing(course, tpl, who):
    item = new_assignment(course=course)
    publish_v(content(), item, tpl, statement="Секрет условия")
    user = make_user().uuid
    signed = {"teacher": actor("teacher", user=user), "admin": actor("admin", user=user), "student": actor(user=user)}
    client = signed_in(content(mfa=False) if who == "no_mfa" else signed[who])

    for path in (
        f"/materials/courses/{course.uuid}/assignments",
        new_url(course),
        f"/materials/assignments/{item.uuid}",
    ):
        response = get(client, path)
        assert response.status_code == 403 and "Секрет условия" not in text(response)
    assert post(client, new_url(course), form(tpl)).status_code == 403
    assert post(client, f"/materials/courses/{course.uuid}/series", {"title": "x"}).status_code == 403
    assert Assignment.objects.count() == 1 and not AssignmentSeries.objects.exists()


def test_unknown_objects_are_not_found(author):
    assert get(author, "/materials/assignments/" + "0" * 32).status_code == 404
    assert get(author, f"/materials/courses/{'0' * 32}/assignments").status_code == 404
