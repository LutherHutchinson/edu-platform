import os
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from django.db import Error, connection, transaction

from modules.audit import commands, queries
from modules.audit.contracts import USER, ObjectRef
from modules.audit.exceptions import Forbidden, ValidationError
from modules.audit.validation import is_secret
from shared.actor import ActorContext, Role


def make_actor(*roles, mfa=False, user=True):
    return ActorContext(
        user_uuid=uuid4() if user else None,
        correlation_id=uuid4(),
        roles=tuple(Role(name) for name in roles),
        mfa_passed=mfa,
    )


ADMIN = make_actor("admin", mfa=True)


def record(obj, actor=ADMIN, action="role.assigned", reason="приём на работу", data=None):
    return commands.record(actor, action, obj, reason, {} if data is None else data)


def events(obj):
    return queries.events_for(ADMIN, obj)


@contextmanager
def other_connection(user=None, password=None):
    cfg = connection.settings_dict
    with psycopg.connect(
        host=cfg["HOST"],
        port=cfg["PORT"],
        dbname=cfg["NAME"],
        user=user or cfg["USER"],
        password=password or cfg["PASSWORD"],
        autocommit=True,
    ) as conn:
        yield conn


def app_connection():
    return other_connection("edu_app", os.environ["POSTGRES_APP_PASSWORD"])


def count(conn, table="audit_auditevent"):
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


@pytest.fixture
def probe(committed):
    """Таблица, изображающая изменение, которое сопровождается аудитом."""
    with connection.cursor() as cur:
        cur.execute("CREATE TABLE audit_probe (x int)")
    yield "audit_probe"
    with connection.cursor() as cur:
        cur.execute("DROP TABLE audit_probe")


def change():
    with connection.cursor() as cur:
        cur.execute("INSERT INTO audit_probe VALUES (1)")


# F-AUD-01
def test_event_is_written_with_the_change(probe):
    actor = make_actor("admin", mfa=True)
    obj = ObjectRef(USER, uuid4())

    with other_connection() as outside:
        with transaction.atomic():
            change()
            made = record(obj, actor=actor, data={"role": "teacher"})
            assert (count(outside, probe), count(outside)) == (0, 0)
        assert (count(outside, probe), count(outside)) == (1, 1)

    [event] = events(obj)
    assert event == made
    assert (event.actor_uuid, event.action, event.object) == (actor.user_uuid, "role.assigned", obj)
    assert (event.reason, dict(event.data)) == ("приём на работу", {"role": "teacher"})
    assert event.occurred_at is not None


@pytest.mark.django_db
def test_service_command_has_no_author():
    obj = ObjectRef(USER, uuid4())

    record(obj, actor=make_actor(user=False))

    assert events(obj)[0].actor_uuid is None


# F-AUD-02
def test_rolled_back_change_leaves_no_event(probe):
    with pytest.raises(LookupError), transaction.atomic():
        change()
        record(ObjectRef(USER, uuid4()))
        raise LookupError

    with other_connection() as outside:
        assert (count(outside, probe), count(outside)) == (0, 0)


def test_invalid_event_rolls_back_the_change(probe):
    with pytest.raises(ValidationError), transaction.atomic():
        change()
        record(ObjectRef(USER, uuid4()), reason="")

    with other_connection() as outside:
        assert (count(outside, probe), count(outside)) == (0, 0)


def test_database_failure_of_audit_rolls_back_the_change(probe):
    with pytest.raises(Error), transaction.atomic():
        change()
        with connection.cursor() as cur:
            cur.execute("ALTER TABLE audit_auditevent ADD CONSTRAINT broken CHECK (false) NOT VALID")
        record(ObjectRef(USER, uuid4()))

    with other_connection() as outside:
        assert (count(outside, probe), count(outside)) == (0, 0)


def test_record_requires_a_transaction(committed):
    with pytest.raises(RuntimeError, match="open transaction"):
        record(ObjectRef(USER, uuid4()))

    with other_connection() as outside:
        assert count(outside) == 0


# F-AUD-03
@pytest.mark.django_db
@pytest.mark.parametrize(
    "data",
    [
        {"password": "x"},
        {"newPassword": "x"},
        {"password_hash": "x"},
        {"reset_token": "x"},
        {"accessToken": "x"},
        {"totp": "123456"},
        {"totp_secret": "x"},
        {"otp": "123456"},
        {"secret_encrypted": "x"},
        {"Cookie": "x"},
        {"api-key": "x"},
        {"session_key": "x"},
        {"Authorization": "x"},
        {"solution": "x"},
        {"answer_text": "x"},
        {"sql": "x"},
        {"user": {"device": {"secret": "x"}}},
        {"items": [{"ok": 1}, {"pwd": "x"}]},
    ],
)
def test_secrets_are_rejected(data):
    obj = ObjectRef(USER, uuid4())

    with pytest.raises(ValidationError) as err:
        record(obj, data=data)

    assert "123456" not in str(err.value)
    assert events(obj) == ()


@pytest.mark.parametrize(
    "key",
    ["sessionid", "session_id", "passphrase", "pass", "db_pass", "jwt", "recovery_code", "recoveryCodes"]
    + ["пароль", "новыйПароль", "секрет", "токен_сброса", "ПАРОЛЬ"],
)
def test_more_secret_keys_are_recognized(key):
    assert is_secret(key)


@pytest.mark.parametrize("key", ["session_epoch", "passed", "compass", "recovery_at", "причина", "роль"])
def test_similar_keys_stay_allowed(key):
    assert not is_secret(key)


@pytest.mark.django_db
def test_harmless_keys_are_accepted():
    obj = ObjectRef(USER, uuid4())
    data = {"role": "teacher", "session_epoch": 2, "footprint": None, "scopes": [{"type": "offering", "ok": True}]}

    record(obj, data=data)

    assert events(obj)[0].data["scopes"] == [{"type": "offering", "ok": True}]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "fields",
    [
        {"action": ""},
        {"action": "   "},
        {"action": "a" * 101},
        {"reason": ""},
        {"reason": "a\x00b"},
        {"data": ["x"]},
        {"data": {1: "x"}},
        {"data": {"at": object()}},
        {"data": {"n": float("nan")}},
        {"data": {"note": "a\x00b"}},
    ],
)
def test_invalid_input_is_rejected(fields):
    obj = ObjectRef(USER, uuid4())
    args = {"action": "role.assigned", "reason": "r", "data": {}} | fields

    with pytest.raises(ValidationError):
        commands.record(ADMIN, args["action"], obj, args["reason"], args["data"])

    assert events(obj) == ()


@pytest.mark.django_db
@pytest.mark.parametrize("obj", [ObjectRef("", uuid4()), ObjectRef("a" * 51, uuid4()), ObjectRef(USER, "not-uuid")])
def test_invalid_object_is_rejected(obj):
    with pytest.raises(ValidationError):
        record(obj)


# F-AUD-04
@pytest.fixture
def stored(committed):
    obj = ObjectRef(USER, uuid4())
    with transaction.atomic():
        record(obj)
    return obj


@pytest.mark.django_db
def test_app_role_can_append():
    obj = ObjectRef(USER, uuid4())
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")
    record(obj)

    assert len(events(obj)) == 1
    with connection.cursor() as cur:
        cur.execute("RESET ROLE")


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_auditevent SET reason = 'forged'",
        "DELETE FROM audit_auditevent",
        "TRUNCATE audit_auditevent",
        "ALTER TABLE audit_auditevent DISABLE TRIGGER ALL",
        "DROP TRIGGER audit_no_change ON audit_auditevent",
        "DROP TABLE audit_auditevent",
        "SET session_replication_role = replica",
        "SET ROLE edu",
    ],
)
def test_app_role_cannot_change_history(stored, statement):
    with app_connection() as conn:
        assert count(conn) == 1
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(statement)

    assert [e.reason for e in events(stored)] == ["приём на работу"]


@pytest.mark.parametrize(
    "statement",
    ["UPDATE audit_auditevent SET reason = 'forged'", "DELETE FROM audit_auditevent", "TRUNCATE audit_auditevent"],
)
def test_trigger_holds_even_with_privileges(stored, statement):
    with other_connection() as owner:
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
            owner.execute(statement)

    assert len(events(stored)) == 1


def test_app_role_is_unprivileged(committed):
    with app_connection() as conn:
        flags = conn.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls,"
            " EXISTS (SELECT FROM pg_auth_members m WHERE m.member = r.oid)"
            " FROM pg_roles r WHERE rolname = current_user"
        ).fetchone()

    assert flags == (False,) * 6


# F-AUD-05
@pytest.mark.django_db
def test_events_of_requested_object_only():
    uuid = uuid4()
    first, other, same_uuid = ObjectRef(USER, uuid), ObjectRef(USER, uuid4()), ObjectRef("course", uuid)
    record(first, action="a.one")
    record(other, action="a.other")
    record(same_uuid, action="a.course")
    record(first, action="a.two")

    assert [e.action for e in events(first)] == ["a.one", "a.two"]


# F-AUD-06
OWNER = make_actor()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("actor", "kind"),
    [
        (make_actor(), USER),
        (make_actor("teacher", mfa=True), USER),
        (make_actor("transfer_officer", mfa=True), USER),
        (make_actor("admin"), USER),
        (make_actor(user=False), USER),
        (OWNER, "course"),
    ],
)
def test_foreign_events_are_forbidden(actor, kind):
    uuid = OWNER.user_uuid if actor is OWNER else uuid4()

    with pytest.raises(Forbidden):
        queries.events_for(actor, ObjectRef(kind, uuid))


@pytest.mark.django_db
def test_own_account_events_are_visible():
    obj = ObjectRef(USER, OWNER.user_uuid)
    record(obj)

    assert len(queries.events_for(OWNER, obj)) == 1


# N1
FORGE = (
    "INSERT INTO audit_auditevent (id, uuid, created_at, occurred_at, action, object_type, object_uuid, reason, data)"
    " OVERRIDING SYSTEM VALUE VALUES (%s, gen_random_uuid(), '2000-01-01', '2000-01-01', 'forged', 'user', %s, 'r',"
    " '{}') RETURNING id, created_at, occurred_at"
)


@pytest.mark.parametrize("offset", [-1000, 1, 2, 3])
def test_app_role_cannot_choose_id_or_time(stored, offset):
    with app_connection() as conn:
        last = conn.execute("SELECT max(id) FROM audit_auditevent").fetchone()[0]
        wanted = last + offset
        made, created_at, occurred_at = conn.execute(FORGE, [wanted, stored.uuid]).fetchone()

    assert made > last
    assert created_at.year > 2000 and occurred_at.year > 2000
    with transaction.atomic():
        record(stored)
        record(stored)
    assert [e.action for e in events(stored)] == ["role.assigned", "forged", "role.assigned", "role.assigned"]
