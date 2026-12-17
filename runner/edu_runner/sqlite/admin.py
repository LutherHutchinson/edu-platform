import json

from edu_runner.sqlite.store import StoreError

SCRIPT_LIMIT = 100_000
# какие поля несёт каждая операция; capability выдаётся на op и на db_name, generation, snapshot из этого набора
OPS = {
    "create": ("db_name", "generation", "init_script", "max_db_bytes"),
    "ready": ("db_name", "generation"),
    "size": ("db_name", "generation"),
    "drop": ("db_name", "generation"),
    "catalog": ("db_name", "generation"),
    "freeze": ("db_name", "generation"),
    "unfreeze": ("db_name", "generation"),
    "take": ("db_name", "generation", "snapshot", "max_db_bytes"),
    "restore": ("db_name", "generation", "snapshot", "max_db_bytes"),
    "drop_snapshot": ("snapshot",),
    "leftovers": (),
}
BOUND = ("db_name", "generation", "snapshot")
STATUSES = {
    "invalid_name": 400,
    "missing": 404,
    "snapshot_missing": 404,
    "too_large": 422,
    "script_failed": 422,
    "limit": 422,
    "unavailable": 503,
}


def parse(raw):
    """Поля запроса или None: операция из белого списка, ровно её поля нужных типов."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("op"), str)
        or data["op"] not in OPS
        or set(data) != {"op", *OPS[data["op"]]}
    ):
        return None
    ok = all(_valid(key, data[key]) for key in OPS[data["op"]])
    return data if ok else None


def _valid(key, value):
    if key == "init_script":
        return isinstance(value, str) and 0 < len(value) <= SCRIPT_LIMIT
    if key in ("db_name", "snapshot"):
        return isinstance(value, str)
    return type(value) is int and value >= 1


def matches(claims, fields):
    """Capability выдана на эту операцию и на эти же база, поколение и снимок."""
    return claims.get("op") == fields["op"] and all(_same(claims.get(k), fields.get(k)) for k in BOUND)


def _same(a, b):
    return type(a) is type(b) and a == b


class Admin:
    """Файловые операции SQLite-runner; студент к ним доступа не имеет."""

    def __init__(self, store, executor):
        self._store = store
        self._executor = executor

    def run(self, fields):
        try:
            return 200, self._dispatch(fields["op"], fields)
        except _Refused as err:
            return err.status, {"error": err.code}
        except StoreError as err:
            body = {"error": err.code}
            if err.message:
                body["message"] = err.message[:500]
            return STATUSES.get(err.code, 500), body

    def _dispatch(self, op, f):
        store, executor = self._store, self._executor
        db, gen = f.get("db_name"), f.get("generation")
        if op == "create":
            return {"status": store.create(db, gen, f["init_script"], self._quota(f))}
        if op == "ready":
            return {"ready": store.ready(db, gen)}
        if op == "size":
            return {"size": store.size(db, gen)}
        if op == "drop":
            store.drop(db, gen)
            return {"status": "dropped"}
        if op == "catalog":
            return {"tables": store.catalog(db, gen)}
        if op == "freeze":
            if not store.ready(db, gen):
                raise StoreError("missing")
            if not executor.freeze(db, gen):
                raise _Refused(409, "busy")
            return {"status": "frozen"}
        if op == "unfreeze":
            store.path(db, gen)
            executor.unfreeze(db, gen)
            return {"status": "unfrozen"}
        if op == "take":
            store.path(db, gen)
            if not executor.is_frozen(db, gen):
                raise _Refused(409, "not_frozen")
            return {"size": store.take(db, gen, f["snapshot"], self._quota(f))}
        if op == "restore":
            return {"size": store.restore(f["snapshot"], db, gen, self._quota(f))}
        if op == "drop_snapshot":
            store.drop_snapshot(f["snapshot"])
            return {"status": "dropped"}
        return {"names": sorted(store.leftovers())}

    def _quota(self, fields):
        ceiling = self._executor.ceilings.get("max_db_bytes")
        asked = fields["max_db_bytes"]
        return asked if ceiling is None else min(asked, ceiling)


class _Refused(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code
