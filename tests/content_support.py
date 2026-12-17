import io
import zipfile
from uuid import uuid4

import yaml
from course_support import ADMIN
from people import actor, make_user

from modules.courses import commands as courses
from modules.environments.contracts import PROVISIONED_ENGINES


def author(mfa=True):
    return actor("content", user=make_user().uuid, mfa=mfa)


def make_course():
    return courses.create_course(ADMIN, uuid4().hex[:8], "Курс")


def package(
    release=1, text="# Intro\n", script="CREATE TABLE t (id int);\n", statement="Select all rows.\n", extra=None
):
    manifest = {
        "schema": 1,
        "release": release,
        "lectures": [{"id": "intro", "title": "Введение", "file": "lectures/intro.md"}],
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
            }
        ],
    }
    files = {
        "lectures/intro.md": text,
        "articles/glossary.md": "# Glossary\n",
        "templates/shop.sql": script,
        "assignments/select-1.md": statement,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.yaml", yaml.safe_dump(manifest, allow_unicode=True))
        for name, body in (files | (extra or {})).items():
            zf.writestr(name, body)
    return buf.getvalue()


def engines():
    return PROVISIONED_ENGINES
