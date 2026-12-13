import re
from uuid import uuid4

import pytest
from course_support import ADMIN, make_invite, make_offering, make_student, make_teacher
from django.db import connection
from django.test import Client

from modules.courses import commands
from modules.courses.models import Enrollment, InviteCode, JoinRequest
from modules.identity.contracts import SessionData
from modules.identity.models import RoleAssignment, User

pytestmark = pytest.mark.django_db

# без тега под шаблон попадают цифровые группы UUID из ссылок
CODE = re.compile(r"<strong>((?:[0-9A-Z]{4}-){2}[0-9A-Z]{4})</strong>")


@pytest.fixture
def as_app():
    """Права как у работающего приложения: забытый GRANT проявится только так."""

    def switch():
        with connection.cursor() as cur:
            cur.execute("SET LOCAL ROLE edu_app")

    yield switch
    with connection.cursor() as cur:
        cur.execute("RESET ROLE")


def signed_in(actor=None, mfa=None, **kwargs):
    client = Client(HTTP_HOST="localhost", **kwargs)
    if actor is None:
        return client
    user = User.objects.get(uuid=actor.user_uuid)
    # веб-слой берёт роли из БД, а не из тестового контекста
    for role in actor.roles:
        RoleAssignment.objects.get_or_create(user=user, role=role.name, revoked_at=None)
    client.force_login(user)
    session = client.session
    session.update(SessionData(user.uuid, user.session_epoch, actor.mfa_passed if mfa is None else mfa).to_session())
    session.save()
    # после force_login у клиента остаётся cookie первой сессии
    client.cookies["sessionid"] = session.session_key
    return client


def get(client, path):
    return client.get(path, secure=True)


def post(client, path, data=None):
    return client.post(path, data or {}, secure=True)


def setup():
    offering = make_offering()
    teacher = make_teacher(offering)
    return offering, teacher, make_student()


def test_student_joins_and_teacher_approves(as_app):
    offering, teacher, student = setup()
    as_app()
    staff, pupil = signed_in(teacher), signed_in(student)
    base = f"/teaching/{offering.uuid}"

    listing = get(staff, "/teaching")
    created = post(staff, f"{base}/invites", {"group": offering.group_uuids[0], "hours": "24", "max_uses": ""})
    code = CODE.search(created.content.decode()).group(1)
    joined = post(pupil, "/courses/join", {"code": code})
    pending = get(staff, base)
    request = JoinRequest.objects.get()
    decided = post(staff, f"{base}/approve", {"request": [request.uuid]})
    mine = get(pupil, "/courses/join")

    assert [r.status_code for r in (listing, created, joined, pending, decided, mine)] == [200] * 6
    assert f"/teaching/{offering.uuid}" in listing.content.decode()
    assert "no-store" in created["Cache-Control"]
    assert code not in pending.content.decode()
    assert User.objects.get(uuid=student.user_uuid).email in pending.content.decode()
    assert "зачислен" in mine.content.decode()
    assert Enrollment.objects.get().user_id == student.user_uuid


def test_teacher_rejects_and_disables(as_app):
    offering, teacher, student = setup()
    invite = make_invite(offering, teacher)
    request = commands.request_join(student, invite.code)
    as_app()
    staff = signed_in(teacher)
    base = f"/teaching/{offering.uuid}"

    rejected = post(staff, f"{base}/reject", {"request": request.uuid})
    disabled = post(staff, f"{base}/invites/{invite.uuid}/disable")

    assert (rejected.status_code, disabled.status_code) == (302, 302)
    assert JoinRequest.objects.get().status == "rejected"
    assert InviteCode.objects.get().disabled_at is not None


def test_wrong_code_is_reported_and_limited_by_address(settings):
    settings.JOIN_ADDR_LIMIT = 1
    pupil = signed_in(make_student())

    first = post(pupil, "/courses/join", {"code": "AAAA-AAAA-AAAA"})
    second = post(signed_in(make_student()), "/courses/join", {"code": "AAAA-AAAA-AAAA"})

    assert (first.status_code, second.status_code) == (422, 429)


# AC-001-10
def test_teacher_without_mfa_is_refused():
    offering, teacher, student = setup()
    request = commands.request_join(student, make_invite(offering, teacher).code)
    staff = signed_in(teacher, mfa=False)
    base = f"/teaching/{offering.uuid}"

    answers = [
        get(staff, "/teaching"),
        get(staff, base),
        post(staff, f"{base}/approve", {"request": [request.uuid]}),
        post(staff, f"{base}/reject", {"request": request.uuid}),
        post(staff, f"{base}/invites", {"group": offering.group_uuids[0], "hours": "1"}),
    ]

    assert [r.status_code for r in answers] == [403] * 5
    assert JoinRequest.objects.get().status == "pending"


def test_guest_is_sent_to_sign_in():
    for path in ("/courses/join", "/teaching", f"/teaching/{uuid4()}"):
        res = get(signed_in(), path)
        assert res.status_code == 401
        assert 'href="/login"' in res.content.decode()


def test_foreign_offering_is_not_found():
    offering = make_offering()

    assert get(signed_in(make_teacher(make_offering())), f"/teaching/{offering.uuid}").status_code == 404


@pytest.mark.parametrize(
    ("action", "data"),
    [
        ("invites", {"group": "x", "hours": "24"}),
        ("invites", {"group": str(uuid4()), "hours": "0"}),
        ("invites", {"group": str(uuid4()), "hours": "9" * 30}),
        ("approve", {}),
        ("approve", {"request": ["x"]}),
        ("reject", {"request": ""}),
    ],
)
def test_bad_form_values_are_rejected(action, data):
    offering, teacher, _ = setup()

    res = post(signed_in(teacher), f"/teaching/{offering.uuid}/{action}", data)

    assert res.status_code == 422
    assert not InviteCode.objects.exists()


def test_batch_reports_refused_request():
    offering, teacher, _ = setup()

    res = post(signed_in(teacher), f"/teaching/{offering.uuid}/approve", {"request": [uuid4()]})

    assert res.status_code == 200
    assert "не найдена" in res.content.decode()


# F-ENR-13
@pytest.mark.parametrize(
    "path",
    [
        "/courses/join",
        "/teaching/{offering}/invites",
        "/teaching/{offering}/invites/{invite}/disable",
        "/teaching/{offering}/approve",
        "/teaching/{offering}/reject",
    ],
)
def test_post_without_csrf_token_is_refused(path):
    offering, teacher, student = setup()
    invite = make_invite(offering, teacher)
    who = student if path == "/courses/join" else teacher
    client = signed_in(who, enforce_csrf_checks=True)

    res = post(client, path.format(offering=offering.uuid, invite=invite.uuid), {"code": invite.code})

    assert res.status_code == 403
    assert not JoinRequest.objects.exists()
    assert InviteCode.objects.get().disabled_at is None


@pytest.mark.parametrize("path", ["/teaching/{offering}/invites", "/teaching/{offering}/approve"])
def test_changes_need_post(path):
    offering, teacher, _ = setup()

    assert get(signed_in(teacher), path.format(offering=offering.uuid)).status_code == 405


def two_offerings():
    first, second = make_offering(), make_offering()
    teacher = make_teacher(first)
    commands.assign_teacher(ADMIN, second.uuid, teacher.user_uuid, None)
    return first, second, teacher


@pytest.mark.parametrize("action", ["disable", "approve", "reject"])
def test_url_offering_must_own_the_object(action):
    first, second, teacher = two_offerings()
    invite = make_invite(second, teacher)
    request = commands.request_join(make_student(), invite.code)
    paths = {
        "disable": (f"/teaching/{first.uuid}/invites/{invite.uuid}/disable", {}),
        "approve": (f"/teaching/{first.uuid}/approve", {"request": [str(request.uuid)]}),
        "reject": (f"/teaching/{first.uuid}/reject", {"request": str(request.uuid)}),
    }
    path, data = paths[action]

    res = post(signed_in(teacher), path, data)

    assert res.status_code == 404
    assert InviteCode.objects.get(uuid=invite.uuid).disabled_at is None
    assert JoinRequest.objects.get(uuid=request.uuid).status == "pending"


# F-AVL-15; ссылка преподавателя только преподавателю по WORK-M1A-017
def test_login_page_links_to_course_pages_when_signed_in():
    teacher = make_teacher(make_offering())

    res = get(signed_in(make_student()), "/login").content.decode()
    teacher_page = get(signed_in(teacher), "/login").content.decode()
    guest_page = get(signed_in(), "/login").content.decode()

    assert 'href="/courses/join"' in res
    assert 'href="/teaching"' not in res
    assert 'href="/teaching"' in teacher_page
    assert "/courses/join" not in guest_page


def test_the_join_page_shows_requests_as_cards_with_a_status():
    offering, teacher, student = setup()
    commands.request_join(student, make_invite(offering, teacher).code)
    client = signed_in(student)

    html = get(client, "/courses/join").content.decode()

    assert "<h1>Вступить в курс</h1>" in html
    assert re.search(
        r'<section class="course-card">.*?<span class="badge soon">ждёт решения преподавателя</span>', html, re.S
    )


def test_the_join_page_without_requests_says_so():
    html = get(signed_in(make_student()), "/courses/join").content.decode()

    assert "Заявок пока нет" in html
