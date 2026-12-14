from modules.knowledge.exceptions import Forbidden, ValidationError

MARKDOWN_LIMIT = 200_000


def require_content(actor):
    if not (actor.mfa_passed and actor.has_role("content")):
        raise Forbidden("content role with MFA is required")


def check_text(markdown):
    if not isinstance(markdown, str) or not markdown.strip() or len(markdown) > MARKDOWN_LIMIT or "\x00" in markdown:
        raise ValidationError(f"текст: от 1 до {MARKDOWN_LIMIT} знаков без нулевых символов")
    try:
        return markdown.encode()
    except UnicodeEncodeError:
        raise ValidationError("текст содержит непарные суррогаты") from None
