"""Действующие доступность и сроки группы для страницы преподавателя (WORK-M1A-027, срез 2)."""

from uuid import uuid4

import pytest
from course_support import interval, make_offering, make_student, make_teacher, tomorrow
from people import actor, guest

from modules.courses import commands, queries
from modules.courses.contracts import DeadlineScope, Target
from modules.courses.exceptions import Forbidden, NotFound

pytestmark = pytest.mark.django_db


def test_the_rules_of_a_group_come_with_their_numbers():
    offering = make_offering(2)
    teacher = make_teacher(offering)
    mine, other = offering.group_uuids
    lecture, task = uuid4(), uuid4()
    opens, closes = interval()
    commands.set_availability(teacher, offering.uuid, mine, Target("lecture", lecture), opens, closes, None)
    commands.set_availability(teacher, offering.uuid, other, Target("lecture", uuid4()), opens, closes, None)
    scope = DeadlineScope(offering.uuid, mine)
    commands.set_deadline(teacher, scope, task, tomorrow(), None, "первый", None)
    last = commands.set_deadline(teacher, scope, task, tomorrow(), None, "перенос", 1)

    rules, deadlines = queries.offering_content_rules(teacher, offering.uuid, mine)

    assert list(rules) == [("lecture", lecture)]
    assert (rules[("lecture", lecture)].opens_at, rules[("lecture", lecture)].version) == (opens, 1)
    assert deadlines == {task: last}


def test_a_group_teacher_reads_only_the_own_group():
    offering = make_offering(2)
    teacher = make_teacher(offering, offering.group_uuids[0])

    assert queries.offering_content_rules(teacher, offering.uuid, offering.group_uuids[0]) == ({}, {})
    with pytest.raises(Forbidden):
        queries.offering_content_rules(teacher, offering.uuid, offering.group_uuids[1])


@pytest.mark.parametrize("who", [make_student, lambda: actor("content"), lambda: actor("teacher", mfa=False), guest])
def test_only_a_teacher_reads_the_rules(who):
    offering = make_offering()

    with pytest.raises(Forbidden):
        queries.offering_content_rules(who(), offering.uuid, offering.group_uuids[0])


def test_a_foreign_offering_is_not_found():
    offering = make_offering()
    stranger = make_teacher(make_offering())

    with pytest.raises(NotFound):
        queries.offering_content_rules(stranger, offering.uuid, offering.group_uuids[0])
