"""Разбор zip-пакета: безопасные имена, лимиты по настоящим байтам, закрытая схема манифеста."""

import io
import re
import stat
import struct
import unicodedata
import zipfile
import zlib

import yaml

from modules.content_management.contracts import KINDS, SCHEMA, PackageError

MANIFEST = "manifest.yaml"
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


class _Control:
    """Управляющие, форматирующие и разделяющие знаки Unicode: Cc, Cf, Zl, Zp."""

    def search(self, text):
        return any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in text)

    def sub(self, repl, text):
        return "".join(repl if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c for c in text)


CONTROL = _Control()
BINARY = {"attachments"}
# поля каждого вида: обязательные и необязательные
FIELDS = {
    "lectures": ({"id", "title", "file"}, {"attachments"}),
    "articles": ({"id", "title", "file"}, set()),
    "templates": ({"id", "title", "engine", "file"}, set()),
    "assignments": (
        {"id", "title", "statement", "engine", "template", "max_score", "max_attempts"},
        {"criteria"},
    ),
    "attachments": ({"id", "name", "file"}, set()),
}
FILE_FIELDS = {
    "lectures": ("file",),
    "articles": ("file",),
    "templates": ("file",),
    "assignments": ("statement", "criteria"),
    "attachments": ("file",),
}
# пределы владельцев: knowledge, assignments, environments; пакет отказывает раньше, чем публикация упрётся в них
TEXT_LIMITS = {
    ("lectures", "file"): 200_000,
    ("articles", "file"): 200_000,
    ("templates", "file"): 100_000,
    ("assignments", "statement"): 100_000,
}
TEMPLATE_TITLE = 100
MAX_LECTURE_ATTACHMENTS = 10
MAX_RELEASE = 10**9
MAX_SCORE = 10_000
MAX_ATTEMPTS = 100


class Errors:
    def __init__(self, cap):
        self.items = []
        self.cap = cap

    def add(self, path, code, message):
        if len(self.items) < self.cap:
            self.items.append(PackageError(path, code, message))


class DuplicateKey(yaml.YAMLError):
    pass


class MergeKey(yaml.YAMLError):
    pass


def _mapping(loader, node, deep=False):
    if any(key.tag == "tag:yaml.org,2002:merge" for key, _ in node.value):
        raise MergeKey("merge key")
    loader.flatten_mapping(node)
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        try:
            known = key in seen
        except TypeError:
            raise DuplicateKey("unhashable key") from None
        if known:
            raise DuplicateKey("duplicate key")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def check(data, limits, engines):
    errs = Errors(limits.MAX_ERRORS)
    if len(data) > limits.MAX_ARCHIVE:
        errs.add("archive", "archive_too_large", "архив больше допустимого размера")
        return errs.items, None, {}
    if _entry_count(data) > limits.MAX_ENTRIES:
        errs.add("archive", "too_many_entries", "в архиве слишком много записей")
        return errs.items, None, {}
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, NotImplementedError, UnicodeDecodeError):
        errs.add("archive", "not_a_zip", "это не zip-архив")
        return errs.items, None, {}
    with zf:
        entries = _read(zf, limits, errs)
    if entries is None:
        return errs.items, None, {}
    release, counts = _manifest(entries, errs, limits, engines)
    return errs.items, release, counts


def load(data, limits):
    """Манифест и тексты файлов уже проверенного пакета; для непроверенного не вызывать."""
    errs = Errors(limits.MAX_ERRORS)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        entries = _read(zf, limits, errs, keep=True)
    manifest = _parse(entries[MANIFEST], errs)
    texts = {k: v.decode() for k, v in entries.items() if k.split("/")[0] not in BINARY}
    return manifest, texts, {k: v for k, v in entries.items() if k.split("/")[0] in BINARY}


def _entry_count(data):
    """Число записей из конца архива: каталог не читается, пока число не проверено."""
    at = data.rfind(b"PK\x05\x06", max(len(data) - 65557, 0))
    if at < 0 or at + 22 > len(data):
        return 0
    return struct.unpack_from("<H", data, at + 10)[0]


def _read(zf, limits, errs, keep=False):
    infos = zf.infolist()
    if len(infos) > limits.MAX_ENTRIES:
        errs.add("archive", "too_many_entries", "в архиве слишком много записей")
        return None
    if sum(i.file_size for i in infos) > limits.MAX_UNPACKED:
        errs.add("archive", "unpacked_too_large", "распакованный объём больше допустимого")
        return None
    entries, seen, total = {}, set(), 0
    for info in infos:
        name = info.filename
        shown = _shown(name)
        folded = unicodedata.normalize("NFC", name.rstrip("/")).casefold()
        if folded in seen:
            errs.add(shown, "duplicate_name", "повтор имени, в том числе с другим регистром")
            continue
        seen.add(folded)
        if not _name_ok(name, shown, errs):
            continue
        if info.flag_bits & 0x1:
            errs.add(shown, "encrypted", "зашифрованные записи не принимаются")
            continue
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            errs.add(shown, "symlink", "символические ссылки не принимаются")
            continue
        # архиваторы часто не ставят тип файла вовсе, это обычный файл
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
            errs.add(shown, "special_file", "специальные файлы не принимаются")
            continue
        if info.is_dir():
            continue
        cap = limits.MAX_MANIFEST if name == MANIFEST else limits.MAX_FILE
        content = _bytes(zf, info, cap, shown, errs, limits)
        if content is None:
            continue
        total += len(content)
        if total > limits.MAX_UNPACKED:
            errs.add("archive", "unpacked_too_large", "распакованный объём больше допустимого")
            return None
        entries[name] = content if keep or name.split("/")[0] not in BINARY else len(content)
    return entries


def _name_ok(name, shown, errs):
    base = name[:-1] if name.endswith("/") else name
    parts = base.split("/")
    if len(base) > 200 or "\\" in base or CONTROL.search(base) or any(p in ("", ".", "..") for p in parts):
        errs.add(shown, "bad_path", "недопустимое имя записи")
        return False
    if base == MANIFEST:
        return True
    if parts[0] not in KINDS:
        errs.add(shown, "unknown_dir", "запись вне каталогов пакета")
        return False
    if len(parts) > 2:
        errs.add(shown, "bad_path", "вложенные каталоги не принимаются")
        return False
    return True


def _bytes(zf, info, cap, shown, errs, limits):
    try:
        with zf.open(info) as handle:
            content = handle.read(cap + 1)
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, EOFError, OSError, ValueError):
        errs.add(shown, "entry_unreadable", "запись повреждена или сжата неподдерживаемым способом")
        return None
    if len(content) > cap:
        code = "manifest_too_large" if info.filename == MANIFEST else "file_too_large"
        errs.add(shown, code, "запись больше допустимого размера")
        return None
    packed = max(info.compress_size, 1)
    if len(content) > limits.MIN_RATIO_SIZE and len(content) / packed > limits.MAX_RATIO:
        errs.add(shown, "ratio_too_high", "подозрительно высокая степень сжатия")
        return None
    return content


def _shown(name):
    """Имя для отчёта без управляющих символов и без чрезмерной длины."""
    return CONTROL.sub("?", name)[:120]


def _manifest(entries, errs, limits, engines):
    raw = entries.get(MANIFEST)
    if raw is None:
        if not any(e.code == "manifest_too_large" for e in errs.items):
            errs.add(MANIFEST, "manifest_missing", "в корне пакета нет manifest.yaml")
        return None, {}
    data = _parse(raw, errs)
    if data is None:
        return None, {}
    check = _Check(entries, errs, limits, engines)
    check.run(data)
    return check.release, check.counts


def _parse(raw, errs):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        errs.add(MANIFEST, "manifest_encoding", "манифест должен быть в UTF-8")
        return None
    try:
        documents = 0
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.DocumentStartEvent):
                documents += 1
            if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
                errs.add(MANIFEST, "manifest_anchor", "якоря и алиасы YAML не принимаются")
                return None
            if getattr(event, "tag", None) is not None:
                errs.add(MANIFEST, "manifest_tag", "теги YAML не принимаются")
                return None
        if documents > 1:
            errs.add(MANIFEST, "manifest_syntax", "в манифесте должен быть один документ")
            return None
        data = yaml.load(text, Loader=_Loader)  # noqa: S506 - свой наследник SafeLoader
    except MergeKey:
        errs.add(MANIFEST, "manifest_merge_key", "ключ слияния << не принимается")
        return None
    except DuplicateKey:
        errs.add(MANIFEST, "manifest_duplicate_key", "повторный ключ в манифесте")
        return None
    except (yaml.YAMLError, RecursionError, ValueError):
        errs.add(MANIFEST, "manifest_syntax", "манифест не разбирается как YAML")
        return None
    if not isinstance(data, dict):
        errs.add(MANIFEST, "manifest_not_a_mapping", "манифест должен быть словарём")
        return None
    return data


class _Check:
    def __init__(self, entries, errs, limits, engines):
        self.entries = entries
        self.engines = engines
        self.used = set()
        self.errs = errs
        self.limits = limits
        self.release = None
        self.counts = {}
        self.referenced = {}
        self.ids = {kind: set() for kind in KINDS}

    def err(self, path, code, message):
        self.errs.add(f"{MANIFEST}:{path}" if path else MANIFEST, code, message)

    def run(self, data):
        self._head(data)
        lists = {}
        for kind in KINDS:
            items = self._list(data, kind)
            lists[kind] = items
            self.counts[kind] = len(items)
        if not any(lists.values()) and not self.errs.items:
            self.err("", "empty_package", "в пакете нет ни одного элемента")
        # шаблоны и вложения идут первыми: на них ссылаются лекции и задания
        for kind in ("templates", "attachments", "lectures", "articles", "assignments"):
            for index, item in enumerate(lists[kind]):
                self._item(kind, index, item, lists)
        self._unused_attachments(lists["attachments"])
        self._unreferenced()

    def _head(self, data):
        for key in data:
            if key not in {"schema", "release", *KINDS}:
                self.err(_shown(str(key)), "field_unknown", "неизвестное поле манифеста")
        schema = data.get("schema")
        if "schema" not in data:
            self.err("schema", "field_missing", "нет версии схемы")
        elif type(schema) is not int or schema != SCHEMA:
            self.err("schema", "schema", f"поддерживается только схема {SCHEMA}")
        release = data.get("release")
        if "release" not in data:
            self.err("release", "field_missing", "нет номера релиза")
        elif type(release) is not int:
            self.err("release", "field_type", "номер релиза должен быть целым")
        elif not 1 <= release <= MAX_RELEASE:
            self.err("release", "field_range", "номер релиза вне допустимых границ")
        else:
            self.release = release

    def _list(self, data, kind):
        items = data.get(kind, [])
        if not isinstance(items, list):
            self.err(kind, "field_type", "ожидается список")
            return []
        return items

    def _item(self, kind, index, item, lists):
        where = f"{kind}[{index}]"
        if not isinstance(item, dict):
            self.err(where, "field_type", "элемент должен быть словарём")
            return
        required, optional = FIELDS[kind]
        for key in item:
            if key not in required | optional:
                self.err(f"{where}.{_shown(str(key))}", "field_unknown", "неизвестное поле")
        for key in sorted(required - item.keys()):
            self.err(f"{where}.{key}", "field_missing", "обязательное поле не задано")
        self._id(kind, where, item)
        for key in ("title", "name"):
            if key in item:
                limit = TEMPLATE_TITLE if kind == "templates" and key == "title" else 200 if key == "title" else 255
                self._text(f"{where}.{key}", item[key], limit, name=key == "name")
        for key in FILE_FIELDS[kind]:
            if key in item:
                self._file(kind, f"{where}.{key}", item[key])
        if kind == "templates" and "engine" in item:
            self._engine(f"{where}.engine", item["engine"])
        if kind == "lectures" and "attachments" in item:
            self._attachments(where, item["attachments"], lists)
        if kind == "assignments":
            self._assignment(where, item, lists)

    def _id(self, kind, where, item):
        value = item.get("id")
        if "id" not in item:
            return
        if type(value) is not str or not ID.fullmatch(value):
            self.err(f"{where}.id", "bad_id", "идентификатор: строчные латинские буквы, цифры и дефис, до 63 знаков")
        elif value in self.ids[kind]:
            self.err(f"{where}.id", "duplicate_id", "повтор идентификатора")
        else:
            self.ids[kind].add(value)

    def _text(self, path, value, limit, name=False):
        if type(value) is not str:
            self.err(path, "field_type", "ожидается строка")
        elif not value.strip() or len(value) > limit or CONTROL.search(value) or (name and re.search(r"[/\\]", value)):
            self.err(path, "field_range", "значение пустое, слишком длинное или с недопустимыми знаками")

    def _file(self, kind, path, value):
        if type(value) is not str:
            self.err(path, "field_type", "ожидается путь к файлу")
            return
        if not value.startswith(f"{kind}/"):
            self.err(path, "file_wrong_dir", f"файл должен лежать в каталоге {kind}/")
            return
        if value not in self.entries:
            self.err(path, "file_missing", "файла нет в архиве")
            return
        if value in self.referenced:
            self.err(path, "file_shared", "один файл указан у двух элементов")
            return
        self.referenced[value] = kind
        content = self.entries[value]
        if kind not in BINARY:
            self._utf8(value, content, TEXT_LIMITS.get((kind, path.rsplit(".", 1)[1])))

    def _utf8(self, name, content, limit):
        if len(content) > self.limits.MAX_TEXT:
            self.errs.add(name, "text_too_large", "текстовый файл больше допустимого размера")
            return
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        if text is None or "\x00" in text:
            self.errs.add(name, "text_invalid", "текстовый файл должен быть в UTF-8 без нулевых байтов")
        elif limit is not None and not text.strip():
            self.errs.add(name, "text_empty", "текст не должен быть пустым")
        elif limit is not None and len(text) > limit:
            self.errs.add(name, "text_too_large", f"текст длиннее {limit} знаков")

    def _engine(self, path, value):
        if type(value) is not str or value not in self.engines:
            self.err(path, "engine_unknown", "движок не поддерживается")

    def _attachments(self, where, value, lists):
        if not isinstance(value, list):
            self.err(f"{where}.attachments", "field_type", "ожидается список идентификаторов")
            return
        known = {i.get("id") for i in lists["attachments"] if isinstance(i, dict) and type(i.get("id")) is str}
        seen = set()
        for pos, ref in enumerate(value):
            path = f"{where}.attachments[{pos}]"
            if type(ref) is not str:
                self.err(path, "field_type", "ожидается идентификатор")
            elif ref not in known:
                self.err(path, "ref_missing", "такого вложения нет в пакете")
            elif ref in seen:
                self.err(path, "duplicate_ref", "вложение указано дважды")
            else:
                seen.add(ref)
                self.used.add(ref)
        if len(value) > MAX_LECTURE_ATTACHMENTS:
            self.err(
                f"{where}.attachments", "too_many_attachments", f"у лекции не больше {MAX_LECTURE_ATTACHMENTS} вложений"
            )

    def _assignment(self, where, item, lists):
        if "engine" in item:
            self._engine(f"{where}.engine", item["engine"])
        for key, top in (("max_score", MAX_SCORE), ("max_attempts", MAX_ATTEMPTS)):
            if key not in item:
                continue
            value = item[key]
            if type(value) is not int:
                self.err(f"{where}.{key}", "field_type", "ожидается целое число")
            elif not 1 <= value <= top:
                self.err(f"{where}.{key}", "field_range", f"значение от 1 до {top}")
        if "template" not in item:
            return
        ref = item["template"]
        template = None
        if type(ref) is str:
            template = next((t for t in lists["templates"] if isinstance(t, dict) and t.get("id") == ref), None)
        if template is None:
            self.err(f"{where}.template", "ref_missing", "такого шаблона базы нет в пакете")
        elif template.get("engine") != item.get("engine"):
            self.err(f"{where}.engine", "engine_mismatch", "движок задания не совпадает с движком шаблона")

    def _unused_attachments(self, items):
        for index, item in enumerate(items):
            if isinstance(item, dict) and type(item.get("id")) is str and item["id"] not in self.used:
                self.err(f"attachments[{index}].id", "attachment_unused", "на вложение не ссылается ни одна лекция")

    def _unreferenced(self):
        for name in self.entries:
            if name != MANIFEST and name not in self.referenced:
                self.errs.add(_shown(name), "file_unreferenced", "файл не указан в манифесте")
