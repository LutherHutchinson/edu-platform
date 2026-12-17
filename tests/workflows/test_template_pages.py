"""Страницы шаблонов учебной базы (WORK-M1A-027, срез 3)."""

import pytest
from assignment_support import content
from people import actor, make_user
from web import get, post, signed_in

from modules.environments.models import EnvironmentTemplate, TemplateCheck

pytestmark = pytest.mark.django_db

LIST = "/materials/templates"
NEW = "/materials/templates/new"


@pytest.fixture
def author():
    return signed_in(content())


def form(**kw):
    return {"title": "Поле", "script": "CREATE TABLE a (id int);\r\nSELECT 1;"} | kw


def test_materials_lead_to_templates(author):
    page = get(author, "/materials").content.decode()

    assert f'href="{LIST}"' in page


def test_a_created_template_appears_in_the_list_as_being_checked(author):
    done = post(author, NEW, form())

    assert done.status_code == 302 and done["Location"] == f"{LIST}?saved=1"
    tpl = EnvironmentTemplate.objects.get()
    assert tpl.init_script == "CREATE TABLE a (id int);\nSELECT 1;"
    page = get(author, done["Location"]).content.decode()
    assert "Поле" in page and "Проверяется" in page
    assert "CREATE TABLE a" not in page


def test_a_failed_check_is_shown_and_can_be_repeated(author):
    post(author, NEW, form())
    TemplateCheck.objects.update(status="failed", error='syntax error at or near "("', line=2)

    page = get(author, LIST).content.decode()
    assert "Ошибка" in page and "строка 2" in page and "syntax error at or near" in page

    uuid = EnvironmentTemplate.objects.get().uuid
    done = post(author, f"{LIST}/{uuid}/check", {})

    assert done.status_code == 302 and done["Location"] == LIST
    assert TemplateCheck.objects.get().status == "queued"


def test_bad_input_keeps_the_typed_text(author):
    response = post(author, NEW, form(title=""))

    assert response.status_code == 422
    assert "CREATE TABLE a" in response.content.decode()
    assert not EnvironmentTemplate.objects.exists()


@pytest.mark.parametrize("who", ["teacher", "student", "no_mfa"])
def test_others_get_nothing(who):
    user = make_user().uuid
    # студент: пользователь без ролей сотрудника
    signed = actor(user=user) if who == "student" else actor("teacher", user=user)
    client = signed_in(content(mfa=False) if who == "no_mfa" else signed)

    assert get(client, LIST).status_code == 403
    assert post(client, NEW, form()).status_code == 403
    assert not EnvironmentTemplate.objects.exists()


def test_a_guest_is_sent_to_login(client):
    assert client.get(LIST).status_code == 302


def test_the_same_script_again_says_the_template_exists(author):
    post(author, NEW, form())

    done = post(author, NEW, form(title="Другое"))

    assert done["Location"] == f"{LIST}?exists=1"
    page = get(author, done["Location"]).content.decode()
    assert "уже есть" in page and "идёт пробная сборка" not in page


def test_a_sqlite_template_can_be_created_through_the_browser_form(author):
    form_html = get(author, NEW).content.decode()
    assert 'name="engine"' in form_html and 'value="sqlite"' in form_html

    done = post(author, NEW, form(engine="sqlite"))

    assert done.status_code == 302 and done["Location"] == f"{LIST}?saved=1"
    tpl = EnvironmentTemplate.objects.get()
    assert tpl.engine == "sqlite"
