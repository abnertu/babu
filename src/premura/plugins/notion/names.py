"""Compare names that differ only in spaces and case. People, models and speech put spaces in different places."""

from typing import Any

from .client import NotionClient
from .mapping import filter_body

MAX_CHARACTERS = 20
MAX_REQUESTS = 3


def compact_name(value: str) -> str:
    """Return the form in which two writings of one name are equal."""
    return "".join(value.split()).casefold()


async def find_similar(
    client: NotionClient, data_source_id: str, title_property: str, name: str
) -> tuple[list[dict[str, Any]], bool]:
    """Return the pages whose title can hold the name with other spaces, and whether Notion has more of them.

    Notion cannot ignore spaces. So it filters by the characters of the name, in any order, and the caller compares.
    A part of the name does not work, because the title can have a space at any place.
    """
    characters = [character for character in dict.fromkeys(name) if not character.isspace()]
    # A combining mark or a part of an emoji is no character of its own for a filter.
    characters = [character for character in characters if character.isalnum()] or characters
    if not characters:
        return [], False

    filters = [{"property": title_property, "title": {"contains": character}} for character in characters[:MAX_CHARACTERS]]

    return await client.query_pages(data_source_id, {**filter_body(filters), "page_size": 100}, MAX_REQUESTS)
