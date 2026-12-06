import pytest
from course_support import make_invite, make_offering, make_student, make_teacher
from people import PASSWORD, actor, guest, make_user

from modules.courses import commands as courses
from modules.identity import commands as identity
from modules.identity.exceptions import Forbidden, NotFound
from modules.identity.models import PasswordResetToken, RoleAssignment, User
from workflows import password_reset

pytestmark = pytest.mark.django_db

NEW_PASSWORD = "sovsem-novyj-parol-77"


def enroll(offering, teacher, group=0):
    student = make_student()
    request = courses.request_join(student, make_invite(offering, teacher, group=group).code)
    courses.approve_join(teacher, [request.uuid])
    return User.objects.get(uuid=student.user_uuid)


def with_role(who):
    # роль нужна и в БД: identity берёт issued_by по пользователю
    user = User.objects.get(uuid=who.user_uuid)
    RoleAssignment.objects.get_or_create(user=user, role="teacher", granted_by=user)
    return who


# F-RST-02
def test_teacher_issues_link_to_student_in_area():
    offering = make_offering()
    teacher = with_role(make_teacher(offering))
    student = enroll(offering, teacher)

    reset = password_reset.issue_for_student(teacher, f" {student.email.upper()} ")

    identity.reset_password(guest(), reset.token, NEW_PASSWORD)
    assert identity.authenticate(guest(), student.email, NEW_PASSWORD, "")


def test_teacher_of_whole_offering_covers_every_group():
    offering = make_offering(count=2)
    teacher = with_role(make_teacher(offering))
    student = enroll(offering, teacher, group=1)

    assert password_reset.issue_for_student(teacher, student.email).token


# F-RST-11
def test_every_refusal_looks_the_same():
    offering = make_offering(count=2)
    owner = make_teacher(offering)
    other_group = with_role(make_teacher(offering, group=offering.group_uuids[1]))
    student = enroll(offering, owner, group=0)
    elsewhere = make_offering()
    foreign = enroll(elsewhere, make_teacher(elsewhere))
    staff = User.objects.get(uuid=owner.user_uuid)
    User.objects.filter(pk=staff.pk).update(is_staff_account=True)
    messages = set()

    for email in ["nobody@example.test", student.email, foreign.email, staff.email]:
        with pytest.raises(NotFound) as err:
            password_reset.issue_for_student(other_group, email)
        messages.add(str(err.value))

    assert len(messages) == 1
    assert not PasswordResetToken.objects.exists()


@pytest.mark.parametrize("who", [actor(), actor("content"), actor("teacher", mfa=False), guest()])
def test_only_teacher_with_mfa_issues_link(who):
    with pytest.raises(Forbidden):
        password_reset.issue_for_student(who, make_user().email)

    assert not PasswordResetToken.objects.exists()


def test_admin_resets_staff_account_only():
    staff = make_user()
    RoleAssignment.objects.create(user=staff, role="teacher", granted_by=staff)
    User.objects.filter(pk=staff.pk).update(is_staff_account=True)
    student = make_user()
    admin = actor("admin", user=make_user().uuid)

    assert password_reset.issue_for_student(admin, staff.email).token
    with pytest.raises(NotFound):
        password_reset.issue_for_student(admin, student.email)
    assert PasswordResetToken.objects.count() == 1
    assert identity.authenticate(guest(), student.email, PASSWORD, "")


def test_admin_with_teacher_role_stays_inside_the_area():
    offering, elsewhere = make_offering(), make_offering()
    teacher = with_role(make_teacher(offering))
    student = enroll(elsewhere, make_teacher(elsewhere))
    own = enroll(offering, teacher)
    staff = make_user()
    RoleAssignment.objects.create(user=staff, role="teacher", granted_by=staff)
    User.objects.filter(pk=staff.pk).update(is_staff_account=True)
    both = actor("admin", "teacher", user=teacher.user_uuid)

    with pytest.raises(NotFound):
        password_reset.issue_for_student(both, student.email)
    assert not PasswordResetToken.objects.exists()
    assert password_reset.issue_for_student(both, own.email).token
    assert password_reset.issue_for_student(both, staff.email).token
