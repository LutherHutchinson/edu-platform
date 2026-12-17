import hashlib
from dataclasses import replace
from decimal import Decimal

from django.db import connection, transaction

from modules.assignments import commands as assignments
from modules.assignments import queries as assignment_queries
from modules.audit import commands as audit
from modules.audit.contracts import CONTENT_RELEASE, COURSE, ObjectRef
from modules.content_management import contracts, package, queries
from modules.content_management.contracts import PackageError
from modules.content_management.exceptions import Conflict, PackageRejected, ValidationError
from modules.content_management.models import ContentRelease
from modules.courses import queries as courses
from modules.environments import commands as environments
from modules.knowledge import commands as knowledge
from modules.storage import commands as storage
from modules.storage import queries as storage_queries
from modules.storage.exceptions import ChecksumMismatch


def publish_package(actor, course, data, engines):
    """Релиз пакета одной транзакцией; активным становится последним шагом."""
    courses.get_course(actor, course)
    report = _checked(actor, course, data, engines)
    known = ContentRelease.objects.filter(course_uuid=course, sha256=report.sha256).first()
    if known is not None:
        return known.to_ref()
    manifest, texts, blobs = package.load(data, contracts)
    try:
        files = _upload(actor, course, manifest, blobs, report)
        return _publish(actor, course, report, manifest, texts, files)
    except PackageRejected:
        raise
    except ValidationError as err:
        # владелец строже проверки пакета: отказ должен выглядеть как отказ пакета, а не как сбой
        error = PackageError("manifest.yaml", "owner_refused", str(err)[:300])
        _reject(actor, course, replace(report, ok=False, errors=(error,)))


def _publish(actor, course, report, manifest, texts, files):
    with transaction.atomic():
        _lock(course)
        known = ContentRelease.objects.filter(course_uuid=course, sha256=report.sha256).first()
        if known is not None:
            return known.to_ref()
        top = ContentRelease.objects.filter(course_uuid=course).order_by("-number").values_list("number", flat=True)
        if report.release <= (top.first() or 0):
            raise Conflict("release number must be above the last one")
        items = _publish_items(actor, course, manifest, texts, files)
        row = ContentRelease.objects.create(
            course_uuid=course, number=report.release, sha256=report.sha256, author_uuid=actor.user_uuid, items=items
        )
        event = {"course_uuid": str(course), "number": row.number, "sha256": row.sha256, "items": report.counts}
        audit.record(
            actor, "content_release.published", ObjectRef(CONTENT_RELEASE, row.uuid), "публикация пакета", event
        )
        _activate(row)
    return row.to_ref()


def _checked(actor, course, data, engines):
    report = queries.validate_package(actor, data, engines)
    if report.ok:
        return report
    _reject(actor, course, report)


def _reject(actor, course, report):
    with transaction.atomic():
        event = {"errors": len(report.errors), "sha256": report.sha256}
        audit.record(actor, "content_package.rejected", ObjectRef(COURSE, course), "пакет не прошёл проверку", event)
    raise PackageRejected(report)


def _upload(actor, course, manifest, blobs, report):
    """Файлы пишутся до транзакции: запись на диск не откатить, зато у каждого есть строка версии."""
    files = {}
    for index, item in enumerate(manifest.get("attachments", [])):
        try:
            session = storage.start_upload(actor, item["name"], len(blobs[item["file"]]))
            version = storage.complete_upload(actor, session.uuid, blobs[item["file"]]).uuid
            # прикрепление в транзакции откатило бы аудит о повреждённом файле, поэтому сверяем сейчас
            storage_queries.attachable(actor, [version])
            files[item["id"]] = version
        except (ValidationError, ChecksumMismatch) as err:
            error = PackageError(f"manifest.yaml:attachments[{index}].file", "attachment_refused", str(err)[:300])
            _reject(actor, course, replace(report, ok=False, errors=(error,)))
    return files


def _lock(course):
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"content_management.course:{course}"])


def _activate(row):
    ContentRelease.objects.filter(course_uuid=row.course_uuid, active=True).update(active=False)
    row.active = True
    row.save(update_fields=["active"])


def _publish_items(actor, course, manifest, texts, files):
    items = []
    templates = {}
    for item in manifest.get("templates", []):
        ref = environments.create_template(actor, item["title"], item["engine"], texts[item["file"]])
        templates[item["id"]] = ref
        items.append({"kind": "template", "id": item["id"], "uuid": str(ref.uuid)})
    for key, version in files.items():
        items.append({"kind": "attachment", "id": key, "uuid": str(version)})
    for item in manifest.get("lectures", []):
        md = texts[item["file"]]
        attached = [files[i] for i in item.get("attachments", [])]
        ref = knowledge.load_lecture(actor, course, item["id"], md, attached, _sha(md))
        items.append({"kind": "lecture", "id": item["id"], "uuid": str(ref.uuid), "number": ref.number})
    for item in manifest.get("articles", []):
        md = texts[item["file"]]
        ref = knowledge.load_article(actor, item["id"], md, _sha(md))
        items.append({"kind": "article", "id": item["id"], "uuid": str(ref.uuid), "number": ref.number})
    existing = {a.slug: a.uuid for a in assignment_queries.list_assignments(actor, course)}
    for item in manifest.get("assignments", []):
        uuid = (
            existing.get(item["id"])
            or assignments.create_assignment(actor, course, None, None, item["id"], "graded").uuid
        )
        tpl = templates[item["template"]]
        score, tries = Decimal(item["max_score"]), item["max_attempts"]
        ref = assignments.publish_version(actor, uuid, texts[item["statement"]], item["engine"], tpl.uuid, score, tries)
        items.append({"kind": "assignment", "id": item["id"], "uuid": str(uuid), "number": ref.number})
    return items


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()
