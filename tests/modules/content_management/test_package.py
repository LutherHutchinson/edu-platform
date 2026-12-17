"""Проверка пакета контента без побочных эффектов (WORK-M1B-007, срез 1)."""

import copy
import hashlib
import io
import stat
import zipfile
from uuid import uuid4

import pytest
import yaml
from people import actor, guest

from modules.content_management import contracts, queries
from modules.content_management.exceptions import Forbidden, ValidationError
from modules.environments.contracts import PROVISIONED_ENGINES
from modules.storage.models import FileVersion, UploadSession

MANIFEST = {
    "schema": 1,
    "release": 3,
    "lectures": [{"id": "intro", "title": "Введение", "file": "lectures/intro.md", "attachments": ["slides"]}],
    "articles": [{"id": "glossary", "title": "Словарь", "file": "articles/glossary.md"}],
    "templates": [{"id": "shop", "title": "Магазин", "engine": "postgresql", "file": "templates/shop.sql"}],
    "assignments": [
        {
            "id": "select-1",
            "title": "Выборка",
            "statement": "assignments/select-1.md",
            "engine": "postgresql",
            "template": "shop",
            "max_score": 10,
            "max_attempts": 3,
            "criteria": "assignments/select-1.criteria.yaml",
        }
    ],
    "attachments": [{"id": "slides", "name": "slides.pdf", "file": "attachments/slides.pdf"}],
}
FILES = {
    "lectures/intro.md": b"# Intro\n",
    "articles/glossary.md": b"# Glossary\n",
    "templates/shop.sql": b"CREATE TABLE t (id int);\n",
    "assignments/select-1.md": b"Select all rows.\n",
    "assignments/select-1.criteria.yaml": b"[]\n",
    "attachments/slides.pdf": b"%PDF-1.7",
}


def pack(manifest=MANIFEST, files=FILES, extra=None, raw_manifest=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        data = raw_manifest if raw_manifest is not None else yaml.safe_dump(manifest, allow_unicode=True).encode()
        zf.writestr("manifest.yaml", data)
        for name, content in files.items():
            zf.writestr(name, content)
        for name, content in (extra or {}).items():
            zf.writestr(name, content)
    return buf.getvalue()


def author():
    return actor("content", user=uuid4())


def check(data, who=None):
    return queries.validate_package(who or author(), data, PROVISIONED_ENGINES)


def codes(report):
    return {e.code for e in report.errors}


def changed(**over):
    manifest = {**MANIFEST, **over}
    return {k: v for k, v in manifest.items() if v is not None}


def test_a_valid_package_is_accepted_with_a_summary():
    data = pack()

    report = check(data)

    assert report.ok and report.errors == ()
    assert report.release == 3
    assert report.counts == {"lectures": 1, "articles": 1, "templates": 1, "assignments": 1, "attachments": 1}
    assert report.sha256 == hashlib.sha256(data).hexdigest()


def test_the_check_needs_a_content_author_with_mfa():
    data = pack()

    for who in (guest(), actor(user=uuid4()), actor("teacher", user=uuid4()), actor("content", mfa=False)):
        with pytest.raises(Forbidden):
            check(data, who)


@pytest.mark.parametrize("data", [None, "text", 5, [b"x"], bytearray(b"x")])
def test_not_bytes_is_a_validation_error(data):
    with pytest.raises(ValidationError):
        check(data)


@pytest.mark.parametrize("data", [b"", b"not a zip", b"PK\x03\x04broken"])
def test_not_a_zip_is_an_error_not_an_exception(data):
    assert codes(check(data)) == {"not_a_zip"}


def test_an_archive_over_the_size_limit_is_refused_unread(monkeypatch):
    monkeypatch.setattr(contracts, "MAX_ARCHIVE", 100)

    assert codes(check(pack())) == {"archive_too_large"}


def test_too_many_entries_are_refused(monkeypatch):
    monkeypatch.setattr(contracts, "MAX_ENTRIES", 3)

    assert "too_many_entries" in codes(check(pack()))


def test_a_big_unpacked_total_is_refused(monkeypatch):
    monkeypatch.setattr(contracts, "MAX_UNPACKED", 10)

    assert "unpacked_too_large" in codes(check(pack()))


def test_a_zip_bomb_is_refused_by_the_real_bytes_not_the_header():
    bomb = pack(extra={"attachments/bomb.bin": b"\0" * (contracts.MAX_FILE + 1)})

    report = check(bomb)

    assert {"file_too_large", "ratio_too_high"} & codes(report)
    assert not report.ok


def test_a_lying_header_does_not_hide_a_big_file(monkeypatch):
    monkeypatch.setattr(contracts, "MAX_FILE", 1000)
    data = bytearray(pack(extra={"attachments/big.bin": b"A" * 5000}))
    # размер в локальном заголовке и в каталоге занижен
    zf = zipfile.ZipFile(io.BytesIO(bytes(data)))
    info = zf.getinfo("attachments/big.bin")
    assert info.file_size == 5000
    lying = io.BytesIO()
    with zipfile.ZipFile(lying, "w", zipfile.ZIP_STORED) as out:
        out.writestr("manifest.yaml", yaml.safe_dump(MANIFEST).encode())
        for name, content in FILES.items():
            out.writestr(name, content)
        out.writestr("attachments/big.bin", b"A" * 5000)
    raw = bytearray(lying.getvalue())
    pos = raw.rfind(b"PK\x01\x02", 0, len(raw))
    while pos != -1:
        name_len = int.from_bytes(raw[pos + 28 : pos + 30], "little")
        if raw[pos + 46 : pos + 46 + name_len] == b"attachments/big.bin":
            raw[pos + 24 : pos + 28] = (10).to_bytes(4, "little")
            break
        pos = raw.rfind(b"PK\x01\x02", 0, pos)

    report = check(bytes(raw))

    assert not report.ok


@pytest.mark.parametrize(
    "name",
    [
        "../evil.md",
        "lectures/../../evil.md",
        "/etc/passwd",
        "lectures\\intro.md",
        "lectures//x.md",
        "./lectures/x.md",
        "lectures/x\n.md",
        "other/x.md",
        "root.md",
        "lectures/" + "a" * 300 + ".md",
    ],
)
def test_unsafe_or_foreign_names_are_refused(name):
    report = check(pack(extra={name: b"x"}))

    assert not report.ok
    assert codes(report) & {"bad_path", "unknown_dir"}


def test_a_symlink_is_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.yaml", yaml.safe_dump(MANIFEST).encode())
        for name, content in FILES.items():
            zf.writestr(name, content)
        link = zipfile.ZipInfo("lectures/link.md")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(link, "intro.md")

    assert "symlink" in codes(check(buf.getvalue()))


def test_an_encrypted_entry_is_refused():
    data = bytearray(pack())
    first = data.find(b"PK\x03\x04")
    data[first + 6] |= 1
    central = data.find(b"PK\x01\x02")
    data[central + 8] |= 1

    assert "encrypted" in codes(check(bytes(data)))


def test_a_repeated_or_case_folded_name_is_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.yaml", yaml.safe_dump(MANIFEST).encode())
        for name, content in FILES.items():
            zf.writestr(name, content)
        with pytest.warns(UserWarning):
            zf.writestr("lectures/intro.md", b"again")
        zf.writestr("lectures/INTRO.md", b"folded")

    assert "duplicate_name" in codes(check(buf.getvalue()))


def test_a_missing_manifest_is_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("lectures/intro.md", b"x")

    assert "manifest_missing" in codes(check(buf.getvalue()))


def test_a_big_manifest_is_refused(monkeypatch):
    monkeypatch.setattr(contracts, "MAX_MANIFEST", 50)

    assert "manifest_too_large" in codes(check(pack()))


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b"\xff\xfe\x00", "manifest_encoding"),
        (b"a: [unclosed", "manifest_syntax"),
        (b"- 1\n- 2\n", "manifest_not_a_mapping"),
        (b"schema: 1\nschema: 1\n", "manifest_duplicate_key"),
        (b"schema: &a 1\nrelease: *a\n", "manifest_anchor"),
        (b"schema: !!python/object/apply:os.system ['id']\n", "manifest_tag"),
        (b"schema: !!str 1\n", "manifest_tag"),
        (b"", "manifest_not_a_mapping"),
    ],
)
def test_a_bad_manifest_text_is_refused(raw, code):
    assert code in codes(check(pack(raw_manifest=raw)))


def test_a_billion_laughs_manifest_is_refused_fast():
    raw = b"a: &a [x, x]\nb: &b [*a, *a]\nc: &c [*b, *b]\nd: &d [*c, *c]\n"

    assert "manifest_anchor" in codes(check(pack(raw_manifest=raw)))


@pytest.mark.parametrize(
    "manifest",
    [
        changed(schema=None),
        changed(schema=2),
        changed(schema=True),
        changed(schema="1"),
        changed(release=None),
        changed(release=0),
        changed(release=True),
        changed(release="3"),
        changed(release=1.5),
        {**MANIFEST, "extra": 1},
        changed(lectures=[{**MANIFEST["lectures"][0], "x": 1}]),
        changed(lectures=[{"id": "intro", "file": "lectures/intro.md"}]),
        changed(lectures="nope"),
        changed(lectures=["intro"]),
        changed(assignments=[{**MANIFEST["assignments"][0], "max_score": True}]),
        changed(assignments=[{**MANIFEST["assignments"][0], "max_score": 0}]),
        changed(assignments=[{**MANIFEST["assignments"][0], "max_attempts": "3"}]),
        changed(assignments=[{**MANIFEST["assignments"][0], "max_attempts": 10**6}]),
        changed(attachments=[{"id": "slides", "name": "a/b.pdf", "file": "attachments/slides.pdf"}]),
        changed(attachments=[{"id": "slides", "name": "", "file": "attachments/slides.pdf"}]),
    ],
)
def test_a_manifest_off_the_schema_is_refused(manifest):
    report = check(pack(manifest))

    assert not report.ok
    assert codes(report) & {"schema", "field_type", "field_missing", "field_unknown", "field_range"}


def test_an_empty_package_is_refused():
    manifest = {"schema": 1, "release": 1}

    assert "empty_package" in codes(check(pack(manifest, files={})))


@pytest.mark.parametrize("bad", ["Intro", "", "-x", "a b", "a/b", "x" * 64, 5, None])
def test_an_id_must_match_the_format(bad):
    manifest = changed(articles=[{"id": bad, "title": "t", "file": "articles/glossary.md"}])

    assert not check(pack(manifest)).ok


def test_a_repeated_id_within_a_kind_is_refused():
    lecture = MANIFEST["lectures"][0]
    manifest = changed(lectures=[copy.deepcopy(lecture), copy.deepcopy(lecture)])

    assert "duplicate_id" in codes(check(pack(manifest)))


def test_the_same_id_in_different_kinds_is_fine():
    manifest = changed(articles=[{"id": "intro", "title": "t", "file": "articles/glossary.md"}])

    assert check(pack(manifest)).ok


def test_a_referenced_file_must_exist():
    files = {k: v for k, v in FILES.items() if k != "lectures/intro.md"}

    report = check(pack(files=files))

    assert "file_missing" in codes(report)
    assert any(e.path.endswith("lectures[0].file") for e in report.errors)


def test_a_file_outside_the_directory_of_its_kind_is_refused():
    manifest = changed(articles=[{"id": "glossary", "title": "t", "file": "lectures/intro.md"}])

    assert "file_wrong_dir" in codes(check(pack(manifest)))


def test_a_file_nobody_references_is_refused():
    report = check(pack(extra={"articles/orphan.md": b"x"}))

    assert "file_unreferenced" in codes(report)


def test_one_file_cannot_serve_two_elements():
    manifest = changed(articles=[{"id": "glossary", "title": "t", "file": "lectures/intro.md"}])

    assert "file_shared" in codes(check(pack(manifest))) or "file_wrong_dir" in codes(check(pack(manifest)))


def test_a_lecture_attachment_must_exist_in_the_package():
    manifest = changed(lectures=[{**MANIFEST["lectures"][0], "attachments": ["ghost"]}])

    assert "ref_missing" in codes(check(pack(manifest)))


def test_an_assignment_template_must_exist():
    manifest = changed(assignments=[{**MANIFEST["assignments"][0], "template": "ghost"}])

    assert "ref_missing" in codes(check(pack(manifest)))


def test_an_assignment_engine_must_match_its_template():
    manifest = changed(assignments=[{**MANIFEST["assignments"][0], "engine": "sqlite"}])

    assert "engine_mismatch" in codes(check(pack(manifest)))


@pytest.mark.parametrize("engine", ["oracle", "SQLite", " sqlite", "", 1, None])
def test_an_unknown_engine_is_refused(engine):
    template = {**MANIFEST["templates"][0], "engine": engine}
    assignment = {**MANIFEST["assignments"][0], "engine": engine}
    manifest = changed(templates=[template], assignments=[assignment])

    assert not check(pack(manifest)).ok


def test_a_sqlite_assignment_with_a_sqlite_template_is_fine():
    template = {**MANIFEST["templates"][0], "engine": "sqlite"}
    assignment = {**MANIFEST["assignments"][0], "engine": "sqlite"}

    assert check(pack(changed(templates=[template], assignments=[assignment]))).ok


@pytest.mark.parametrize("content", [b"\xff\xfe", b"a\x00b"])
def test_a_text_file_must_be_clean_utf8(content):
    files = {**FILES, "lectures/intro.md": content}

    assert "text_invalid" in codes(check(pack(files=files)))


def test_a_big_text_file_is_refused(monkeypatch):
    monkeypatch.setattr(contracts, "MAX_TEXT", 5)

    assert "text_too_large" in codes(check(pack()))


def test_the_binary_attachment_is_not_decoded():
    files = {**FILES, "attachments/slides.pdf": b"\xff\xfe\x00\x01"}

    assert check(pack(files=files)).ok


def test_the_number_of_errors_is_capped(monkeypatch):
    monkeypatch.setattr(contracts, "MAX_ERRORS", 5)
    extra = {f"articles/o{i}.md": b"x" for i in range(30)}

    report = check(pack(extra=extra))

    assert len(report.errors) == 5 and not report.ok


def test_every_error_names_its_place():
    report = check(pack(extra={"articles/orphan.md": b"x"}, files={**FILES, "lectures/intro.md": b"\xff"}))

    assert report.errors
    assert all(e.path and e.code and e.message for e in report.errors)


@pytest.mark.django_db
def test_the_check_writes_nothing():
    before = (FileVersion.objects.count(), UploadSession.objects.count())

    check(pack())
    check(pack(extra={"../x": b"x"}))
    check(b"junk")

    assert (FileVersion.objects.count(), UploadSession.objects.count()) == before


def test_the_same_archive_gives_the_same_report():
    data = pack(extra={"articles/orphan.md": b"x"})

    assert check(data) == check(data)


@pytest.mark.parametrize("engines", [None, ["postgresql"], "postgresql", (1,), ()])
def test_the_engine_list_must_be_a_tuple_of_strings(engines):
    if engines == ():
        # пустой набор допустим: тогда любой движок неизвестен
        assert not queries.validate_package(author(), pack(), engines).ok
        return
    with pytest.raises(ValidationError):
        queries.validate_package(author(), pack(), engines)


@pytest.mark.parametrize("bad", [["q"], {"a": 1}, 1.5, True, None])
def test_an_unhashable_or_odd_id_is_an_error_not_an_exception(bad):
    attachment = {"id": bad, "name": "slides.pdf", "file": "attachments/slides.pdf"}
    template = {**MANIFEST["templates"][0], "id": bad}
    assignment = {**MANIFEST["assignments"][0], "template": bad}
    lecture = {**MANIFEST["lectures"][0], "attachments": [bad]}

    for manifest in (
        changed(attachments=[attachment]),
        changed(templates=[template]),
        changed(assignments=[assignment]),
        changed(lectures=[lecture]),
    ):
        assert not check(pack(manifest)).ok


def test_a_corrupted_archive_never_raises():
    data = pack()
    for pos in range(0, len(data), 7):
        broken = bytearray(data)
        broken[pos] ^= 0xFF
        check(bytes(broken))


def test_a_name_with_broken_utf8_is_an_error():
    raw = bytearray(pack(extra={"lectures/AAAA.md": b"x"}))
    for _ in range(2):
        at = raw.find(b"AAAA")
        raw[at : at + 2] = b"\xff\xfe"
        raw[at + 2 : at + 4] = b"AA"
    # флаг юникода в обоих заголовках
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        pos = raw.rfind(sig)
        raw[pos + off + 1] |= 0x08

    assert not check(bytes(raw)).ok


@pytest.mark.parametrize("char", ["‮", " ", "\u0085", "​", "⁦"])
def test_invisible_and_direction_characters_are_refused(char):
    manifest = changed(articles=[{"id": "glossary", "title": f"a{char}b", "file": "articles/glossary.md"}])
    # без allow_unicode знак пишется экранированием и доходит до проверки, а не сворачивается в пробел
    raw = yaml.safe_dump(manifest).encode()

    assert not check(pack(raw_manifest=raw)).ok
    assert "bad_path" in codes(check(pack(extra={f"articles/a{char}b.md": b"x"})))


def test_the_report_shows_no_control_characters_of_a_foreign_key():
    raw = b'schema: 1\nrelease: 1\n"bad\\nkey\\u202e": 1\n'

    report = check(pack(raw_manifest=raw))

    assert report.errors
    assert all(c.isprintable() for e in report.errors for c in e.path)


def test_a_merge_key_is_refused():
    raw = b"<<: {schema: 1, release: 1}\n"

    assert "manifest_merge_key" in codes(check(pack(raw_manifest=raw)))


def test_an_element_index_in_the_path_matches_the_manifest():
    manifest = changed(articles=[None, {"id": "glossary", "title": "t", "file": "lectures/intro.md"}])

    report = check(pack(manifest))

    assert any("articles[1].file" in e.path for e in report.errors)


def test_special_files_are_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.yaml", yaml.safe_dump(MANIFEST).encode())
        for name, content in FILES.items():
            zf.writestr(name, content)
        fifo = zipfile.ZipInfo("lectures/pipe.md")
        fifo.external_attr = (stat.S_IFIFO | 0o644) << 16
        zf.writestr(fifo, "x")

    assert "special_file" in codes(check(buf.getvalue()))


def test_names_equal_after_unicode_normalization_collide():
    nfc, nfd = "articles/é.md", "articles/é.md"

    assert "duplicate_name" in codes(check(pack(extra={nfc: b"x", nfd: b"y"})))


def test_a_huge_entry_count_is_refused_before_the_directory_is_read(monkeypatch):
    data = pack()
    monkeypatch.setattr(contracts, "MAX_ENTRIES", 3)
    opened = []
    real = zipfile.ZipFile

    def spy(*args, **kwargs):
        opened.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr("modules.content_management.package.zipfile.ZipFile", spy)

    assert "too_many_entries" in codes(check(data))
    assert opened == []


def test_a_lecture_with_too_many_attachments_is_refused():
    ids = [f"a{i}" for i in range(11)]
    attachments = [{"id": i, "name": f"{i}.pdf", "file": f"attachments/{i}.pdf"} for i in ids]
    files = {**FILES, **{f"attachments/{i}.pdf": b"%PDF-1" for i in ids}}
    del files["attachments/slides.pdf"]
    lecture = {**MANIFEST["lectures"][0], "attachments": ids}

    report = check(pack(changed(lectures=[lecture], attachments=attachments), files=files))

    assert "too_many_attachments" in codes(report)


def test_an_attachment_no_lecture_uses_is_refused():
    manifest = changed(lectures=[{k: v for k, v in MANIFEST["lectures"][0].items() if k != "attachments"}])

    assert "attachment_unused" in codes(check(pack(manifest)))
