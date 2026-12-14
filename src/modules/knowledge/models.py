from uuid import uuid4

from django.db import models

from modules.knowledge.contracts import ArticleRef, LectureRef

SLUG = r"^[a-z0-9][a-z0-9-]{0,62}$"
CHECKSUM = r"^[0-9a-f]{64}$"


class Lecture(models.Model):
    """Курс указан просто UUID: knowledge не зависит от courses."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    course_uuid = models.UUIDField()
    slug = models.CharField(max_length=63)
    current_version = models.PositiveIntegerField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["course_uuid", "slug"], name="knowledge_lecture_slug"),
            models.CheckConstraint(condition=models.Q(slug__regex=SLUG), name="knowledge_lecture_slug_format"),
        ]


class LectureVersion(models.Model):
    """Неизменяема после загрузки; HTML строится при чтении."""

    created_at = models.DateTimeField(auto_now_add=True)
    lecture = models.ForeignKey(Lecture, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    markdown = models.TextField()
    checksum = models.CharField(max_length=64)
    # uuid версий файлов storage по порядку; db_default: старый код во время выкладки поле не знает
    attachments = models.JSONField(default=list, db_default=models.Value([], models.JSONField()))

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["lecture", "number"], name="knowledge_lecture_version"),
            models.CheckConstraint(condition=models.Q(number__gte=1), name="knowledge_lecture_number"),
            models.CheckConstraint(
                condition=models.Q(checksum__regex=CHECKSUM), name="knowledge_lecture_checksum_format"
            ),
        ]

    def to_ref(self):
        return LectureRef(self.lecture.uuid, self.lecture.course_uuid, self.lecture.slug, self.number, self.checksum)


class ReferenceArticle(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    slug = models.CharField(max_length=63, unique=True)
    current_version = models.PositiveIntegerField(null=True)
    # db_default: старый код во время выкладки вставляет строку без этих полей
    subject = models.CharField(max_length=63, blank=True, db_default="")
    topic = models.CharField(max_length=63, blank=True, db_default="")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(slug__regex=SLUG), name="knowledge_article_slug_format")
        ]


class ReferenceArticleVersion(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    article = models.ForeignKey(ReferenceArticle, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    markdown = models.TextField()
    checksum = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["article", "number"], name="knowledge_article_version"),
            models.CheckConstraint(condition=models.Q(number__gte=1), name="knowledge_article_number"),
            models.CheckConstraint(
                condition=models.Q(checksum__regex=CHECKSUM), name="knowledge_article_checksum_format"
            ),
        ]

    def to_ref(self):
        return ArticleRef(self.article.uuid, self.article.slug, self.number, self.checksum)
