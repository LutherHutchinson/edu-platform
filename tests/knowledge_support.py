import hashlib
from uuid import uuid4

from assignment_support import content

from modules.knowledge import commands

__all__ = ["content", "digest", "new_article", "new_lecture"]


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def new_lecture(who=None, course=None, slug=None, markdown="# Заголовок", **kw):
    args = {"checksum": digest(markdown), "attachments": []} | kw
    return commands.load_lecture(
        who or content(), course or uuid4(), slug or uuid4().hex[:10], markdown, args["attachments"], args["checksum"]
    )


def new_article(who=None, slug=None, markdown="# Статья", **kw):
    checksum = kw.pop("checksum", digest(markdown))
    return commands.load_article(who or content(), slug or uuid4().hex[:10], markdown, checksum, **kw)
