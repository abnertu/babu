"""Decide whether an edit of a body stays inside its task."""

import re
from collections import Counter

# The tags of Notion-flavored Markdown that only format the text. Each other tag can create or move a page, change a
# synced block in other pages, notify a person or load a link. The list also refuses the names of the old version of
# the syntax, and each tag that Notion adds later.
_FORMATTING_TAGS = frozenset(
    {
        "b",
        "i",
        "s",
        "u",
        "span",
        "br",
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "quote",
        "callout",
        "toggle",
        "ul",
        "ol",
        "li",
        "todo",
        "date",
        "equation",
        "columns",
        "column",
        "tabs",
        "tab",
        "table",
        "colgroup",
        "col",
        "tr",
        "th",
        "td",
        "table-of-contents",
    }
)
_FORMATTING_ATTRIBUTES = frozenset(
    {
        "color",
        "type",
        "heading",
        "checked",
        "ratio",
        "width",
        "fit-page-width",
        "header-row",
        "header-column",
        "start",
        "end",
        "start-time",
        "end-time",
        "time-zone",
    }
)
# An odd number of backslashes before a mark makes it plain text.
_LIVE = r"(?<!\\)(?:\\\\)*"
_TAG = re.compile(_LIVE + r"</?([a-z][\w:-]*)(?=[\s/>\"'])([^>]*)>", re.IGNORECASE)
_ATTRIBUTE = re.compile(r"""(?<![\w:-])([\w:-]+)\s*=\s*("[^"]*"|'[^']*'|[^\s"'/]+)""")
# Notion loads the address of an image without a click. The second form is an image whose address is elsewhere.
_IMAGE = re.compile(_LIVE + r"!\[(?:.*?\]\(\s*(?:<[^>\n]*>|\S*))?", re.DOTALL)
# A link can name a user or another object of Notion. A definition can hold the address of an image.
_LINK = re.compile(
    r"\]\(\s*(?:<\s*)?(?!https?:|mailto:)[a-z][a-z\d+.-]*:\S*|^[ \t>]*\[[^\]\n]+\]:[^\n]*", re.IGNORECASE | re.MULTILINE
)
_CODE_MARK = re.compile(r"[`~]")
# One line of words. It cannot start or end a block or a code span.
_WORDS = re.compile(r"[^\W\d_](?:[^\n\r`~<>\\]*[^\s`~<>\\])?")
_SYNCED_BLOCK = re.compile(r"<\s*(/?)\s*synced[-_]block", re.IGNORECASE)


def _only_formats(attributes: str) -> bool:
    for name, value in _ATTRIBUTE.findall(attributes):
        # An icon can be an emoji or an address.
        if name.casefold() not in _FORMATTING_ATTRIBUTES and (name.casefold() != "icon" or re.search(r"[./&\\]", value)):
            return False

    return not _ATTRIBUTE.sub("", attributes).strip().removesuffix("/")


def _reaching(markdown: str) -> Counter[str]:
    """Count the tags, images and links that can reach outside the task, also those in code."""
    found = Counter(
        match[0]
        for match in _TAG.finditer(markdown)
        if match[1].casefold() not in _FORMATTING_TAGS or not _only_formats(match[2])
    )
    found.update(match[0] for pattern in (_IMAGE, _LINK) for match in pattern.finditer(markdown))

    return found


def adds_reaching_text(before: str, after: str) -> bool:
    """Return whether an edit adds text that can reach outside the task.

    Compare whole bodies. A passage can complete a tag that the text around it begins.
    """
    return bool(_reaching(after) - _reaching(before))


def can_free_code(body: str, old: str, new: str) -> bool:
    """Return whether an edit can turn the text of a tag in code into a live tag.

    Each line break, indent or code mark can move the end of a code block. So in a body with both code and such a tag,
    an edit changes only words.
    """
    if not _reaching(body) or not _CODE_MARK.search(body + new):
        return False

    return not (_WORDS.fullmatch(old) and _WORDS.fullmatch(new))


def touches_synced_block(markdown: str, start: int, end: int) -> bool:
    """Return whether a passage can show in other pages too.

    The text of a tag in code can look like the end of a block. So all text from the first start to the last end counts.
    """
    tags = list(_SYNCED_BLOCK.finditer(markdown))
    opening = [tag.start() for tag in tags if not tag[1]]
    closing = [tag.start() for tag in tags if tag[1]]
    if not opening or end <= opening[0]:
        return False

    last_end = closing[-1] if closing else -1

    return start < last_end or (opening[-1] > last_end and end > opening[-1])
