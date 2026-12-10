import re

import pytest
from course_support import make_invite, make_offering, make_student, make_teacher
from people import actor, make_user
from web import get, post, signed_in

from modules.courses import commands as courses
from modules.identity.models import PasswordResetToken, User

pytestmark = pytest.mark.django_db

LINK = re.compile(r"/password/reset\?token=([\w-]+)")
CSRF = re.compile(r'name="csrfmiddlewaretoken" value="[^"]+"')


def teacher_with_student():
    offering = make_offering()
    teacher = make_teacher(offering)
    student = make_student()
    request = courses.request_join(student, make_invite(offering, teacher).code)
    courses.approve_join(teacher, [request.uuid])
    return teacher, User.objects.get(uuid=student.user_uuid)


# F-RST-02
def test_teacher_gets_link_once():
    teacher, student = teacher_with_student()
    client = signed_in(teacher)

    form = get(client, "/password/issue")
    res = post(client, "/password/issue", {"email": student.email})

    assert form.status_code == 200
    assert res.status_code == 200
    assert LINK.search(res.content.decode())
    assert "no-store" in res["Cache-Control"]
    assert PasswordResetToken.objects.count() == 1
    assert not LINK.search(get(client, "/password/issue").content.decode())


def test_refusals_look_the_same():
    teacher, student = teacher_with_student()
    stranger = make_teacher(make_offering())
    pages = set()

    for who, email in [(teacher, "nobody@example.test"), (stranger, student.email)]:
        res = post(signed_in(who), "/password/issue", {"email": email})
        assert res.status_code == 404
        assert "Учётная запись недоступна" in res.content.decode()
        # в меню своя почта вошедшего, она к отказу не относится
        own = User.objects.get(uuid=who.user_uuid).email
        pages.add(CSRF.sub("", res.content.decode()).replace(own, ""))

    assert len(pages) == 1
    assert not PasswordResetToken.objects.exists()


@pytest.mark.parametrize(("roles", "mfa"), [((), True), (("teacher",), False)])
def test_only_teacher_with_mfa_issues_link(roles, mfa):
    candidate = actor(*roles, mfa=mfa, user=make_user().uuid)

    res = post(signed_in(candidate), "/password/issue", {"email": make_user().email})

    assert res.status_code == 403
    assert not PasswordResetToken.objects.exists()


def test_guest_is_refused():
    assert post(signed_in(), "/password/issue", {"email": "a@example.test"}).status_code == 401


# F-RST-14
def test_post_without_csrf_token_is_refused():
    teacher, student = teacher_with_student()

    res = post(signed_in(teacher, enforce_csrf_checks=True), "/password/issue", {"email": student.email})

    assert res.status_code == 403
    assert not PasswordResetToken.objects.exists()


@pytest.mark.parametrize("method", ["put", "delete"])
def test_other_methods_are_refused(method):
    teacher, _ = teacher_with_student()

    assert getattr(signed_in(teacher), method)("/password/issue", secure=True).status_code == 405
