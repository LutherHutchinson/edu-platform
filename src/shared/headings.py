from markdown_it import MarkdownIt

_md = MarkdownIt("commonmark")


def heading(markdown, default):
    """Текст заголовка, с которого начинается Markdown, без разметки; без заголовка default."""
    # дальше первого абзаца заголовок быть не может, а весь текст разбирать долго
    tokens = _md.parse(markdown.lstrip().split("\n\n", 1)[0])
    if not tokens or tokens[0].type != "heading_open":
        return default
    parts = tokens[1].children
    text = "".join(" " if part.type == "softbreak" else part.content for part in parts)
    return text.strip() or default
