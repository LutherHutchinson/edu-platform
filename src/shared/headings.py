import re

HEADING = re.compile(r"#{1,6}[ \t]+(.+?)[ \t#]*$")


def heading(markdown, default):
    """Заголовок из первой непустой строки Markdown, без него default."""
    first = next((line.strip() for line in markdown.splitlines() if line.strip()), "")
    found = HEADING.match(first)
    return found.group(1) if found else default
