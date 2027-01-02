import re
from collections.abc import Callable, Container
from datetime import date, datetime
from itertools import takewhile
from typing import Any

# The arguments of a call, each with the property type that it usually has and its value. None empties the property.
# An empty type marks a value that the database cannot hold.
Given = dict[str, tuple[str, Any]]


def _text_items(value: str) -> list[dict[str, object]]:
    return [{"text": {"content": value}}]


def _option(value: str) -> dict[str, object]:
    return {"name": value}


def _period(value: tuple[date, date | None]) -> dict[str, object]:
    start, end = value
    period: dict[str, object] = {"start": start.isoformat()}
    if end:
        period["end"] = end.isoformat()

    return period


_PROPERTY_FORMS: dict[str, Callable[[Any], object]] = {
    "title": _text_items,
    "rich_text": _text_items,
    "select": _option,
    "status": _option,
    "date": _period,
    "number": float,
    "relation": lambda page_ids: [{"id": page_id} for page_id in page_ids],
    "people": lambda user_ids: [{"object": "user", "id": user_id} for user_id in user_ids],
    "multi_select": lambda values: [{"name": value} for value in values],
}
_LIST_TYPES = {"rich_text", "relation", "people", "multi_select"}


def _writable_type(kind: str, present: dict[str, Any] | None) -> str | None:
    """Return the type that the page reports, if a value of the usual type fits it."""
    reported = present.get("type", "") if present else None
    if reported == kind or {reported, kind} == {"select", "status"}:
        return reported

    return None


def build_properties(
    names: dict[str, str], given: Given, page: dict[str, Any] | None = None
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Build the property of each argument, and name the arguments that the database cannot hold.

    With a page, the type that it reports decides the form of a value.
    """
    properties: dict[str, dict[str, Any]] = {}
    missing = []
    for argument, (usual, value) in given.items():
        name = names.get(argument, "")
        kind = _writable_type(usual, page["properties"].get(name)) if page else usual
        if not name or not kind:
            missing.append(argument)
        elif value is None:
            properties[name] = {kind: [] if kind in _LIST_TYPES else None}
        else:
            properties[name] = {kind: _PROPERTY_FORMS[kind](value)}

    return properties, missing


def report_not_saved(data: dict[str, object], requested: Container[str], missing: list[str]) -> None:
    """Name the requested arguments that the database has no property for.

    Without the names, the model reports them to the user as saved.
    """
    if not_saved := [argument for argument in missing if argument in requested]:
        data["not_saved"] = not_saved


def parse_moment(value: str) -> date:
    """Parse one date or timestamp of Notion. A timestamp becomes a `datetime`."""
    return date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)


def parse_period(value: str) -> tuple[date, date | None]:
    """Parse a date in the form of `_date_value`."""
    start, _, end = value.partition(" to ")

    return parse_moment(start), parse_moment(end) if end else None


def read_period(prop: dict[str, Any] | None) -> tuple[date | None, date | None]:
    value = prop.get("date") if prop else None
    if not value:
        return None, None

    return parse_moment(value["start"]), parse_moment(value["end"]) if value.get("end") else None


def compact_id(value: str) -> str:
    """Notion writes an ID with and without hyphens."""
    return value.replace("-", "").casefold()


def _comparable_text(items: list[dict[str, Any]]) -> str:
    return "".join(item["plain_text"] if "plain_text" in item else item["text"]["content"] for item in items).strip()


def _comparable_ids(items: list[dict[str, Any]]) -> set[str]:
    return {compact_id(item["id"]) for item in items}


_COMPARABLE_FORMS: dict[str, Callable[[Any], object]] = {
    "title": _comparable_text,
    "rich_text": _comparable_text,
    "select": lambda option: option["name"],
    "status": lambda option: option["name"],
    "date": lambda value: read_period({"date": value}),
    # Both sides are the nearest float of a decimal text, so 120.10 equals 120.1.
    "number": float,
    "relation": _comparable_ids,
    "people": _comparable_ids,
    "multi_select": lambda options: {option["name"] for option in options},
}


def same_value(present: dict[str, Any], built: dict[str, Any]) -> bool:
    """Return whether a property of a page holds the value of a built one. Two writings of one moment are equal."""
    kind = next(iter(built))
    # Notion writes an empty value as null or as an empty list. Zero is a value.
    first, second = (
        None if value in (None, []) else _COMPARABLE_FORMS[kind](value) for value in (present.get(kind), built[kind])
    )

    return first == second


def filter_body(filters: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the part of a query body that requires every filter."""
    if not filters:
        return {}

    return {"filter": {"and": filters} if len(filters) > 1 else filters[0]}


def _plain_value(prop: dict[str, Any]) -> Any:
    return prop.get(prop["type"])


def _text_value(prop: dict[str, Any]) -> str:
    return "".join(item.get("plain_text", "") for item in prop.get(prop["type"], [])).strip()


def _option_value(prop: dict[str, Any]) -> Any:
    option = prop.get(prop["type"])
    return option.get("name") if option else None


def _date_value(prop: dict[str, Any]) -> Any:
    value = prop.get("date")
    if not value:
        return None

    start, end = value.get("start"), value.get("end")

    return f"{start} to {end}" if end else start


def _multi_select_value(prop: dict[str, Any]) -> list[Any]:
    return [item.get("name") for item in prop.get("multi_select", []) if item.get("name")]


def _relation_value(prop: dict[str, Any]) -> list[Any]:
    return [item.get("id") for item in prop.get("relation", []) if item.get("id")]


def _people_value(prop: dict[str, Any]) -> list[Any]:
    return [person.get("name") or person.get("id") for person in prop.get("people", [])]


def _formula_value(prop: dict[str, Any]) -> Any:
    formula = prop.get("formula", {})
    kind = formula.get("type")

    return formula.get(kind) if kind else None


def _rollup_value(prop: dict[str, Any]) -> Any:
    rollup = prop.get("rollup", {})
    kind = rollup.get("type")
    if kind in {"number", "date"}:
        return rollup.get(kind)

    if kind == "array":
        return [extract_property_value(item) for item in rollup.get("array", [])]

    return None


_PROPERTY_VALUES: dict[str, Callable[[dict[str, Any]], Any]] = {
    "title": _text_value,
    "rich_text": _text_value,
    "number": _plain_value,
    "select": _option_value,
    "status": _option_value,
    "date": _date_value,
    "multi_select": _multi_select_value,
    "relation": _relation_value,
    "formula": _formula_value,
    "checkbox": _plain_value,
    "people": _people_value,
    "url": _plain_value,
    "email": _plain_value,
    "phone_number": _plain_value,
    "rollup": _rollup_value,
}


def extract_property_value(prop: dict[str, Any]) -> Any:
    """Return the value of a property, or None for an empty value or an unsupported type."""
    read = _PROPERTY_VALUES.get(prop.get("type", ""))

    return read(prop) if read else None


def extract_page_properties(page: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": page.get("id", ""),
        "url": page.get("url", ""),
    }
    raw_props = page.get("properties", {})
    for name, prop in raw_props.items():
        val = extract_property_value(prop)
        if val is not None:
            result[name] = val

    return result


def paragraph_blocks(content: str) -> list[dict[str, object]]:
    """Convert the supported Markdown subset into native Notion blocks."""
    blocks: list[dict[str, object]] = []
    lines = iter(content.splitlines())
    for raw in lines:
        line = raw.strip()
        if line.startswith("```"):
            # takewhile also consumes the closing fence.
            code = takewhile(lambda item: not item.strip().startswith("```"), lines)
            blocks.append(_block("code", "\n".join(code), language=line[3:].strip() or "plain text"))
        elif line:
            blocks.append(_line_block(line))

    return blocks


def _block(kind: str, content: str, **fields: object) -> dict[str, object]:
    return {"object": "block", "type": kind, kind: {"rich_text": _rich_text(content), **fields}}


def _line_block(line: str) -> dict[str, object]:
    if heading := re.match(r"^(#{1,3})\s+(.+)$", line):
        return _block(f"heading_{len(heading.group(1))}", heading.group(2))

    if checkbox := re.match(r"^-\s+\[([ xX])\]\s+(.+)$", line):
        return _block("to_do", checkbox.group(2), checked=checkbox.group(1).lower() == "x")

    if bullet := re.match(r"^[-*+]\s+(.+)$", line):
        return _block("bulleted_list_item", bullet.group(1))

    if numbered := re.match(r"^\d+[.)]\s+(.+)$", line):
        return _block("numbered_list_item", numbered.group(1))

    if line.startswith("> "):
        return _block("quote", line[2:])

    return _block("paragraph", line)


_INLINE_MARKDOWN = re.compile(r"(\[([^]]+)\]\(([^)]+)\)|\*\*([^*]+)\*\*|__([^_]+)__|`([^`]+)`|\*([^*]+)\*|_([^_]+)_)")


def _rich_text(value: str) -> list[dict[str, object]]:
    """Convert inline Markdown into Notion rich-text annotations."""
    result: list[dict[str, object]] = []
    position = 0
    for match in _INLINE_MARKDOWN.finditer(value):
        if match.start() > position:
            result.append({"type": "text", "text": {"content": value[position : match.start()]}})

        link_text, link_url, bold, bold_alt, code, italic = match.group(2, 3, 4, 5, 6, 7)
        text = link_text or bold or bold_alt or code or italic or ""
        item: dict[str, object] = {"type": "text", "text": {"content": text}}
        annotations: dict[str, object] = {}
        if bold or bold_alt:
            annotations["bold"] = True

        if italic:
            annotations["italic"] = True

        if code:
            annotations["code"] = True

        if link_url:
            item["text"] = {"content": text, "link": {"url": link_url}}

        if annotations:
            item["annotations"] = annotations

        result.append(item)
        position = match.end()

    if position < len(value):
        result.append({"type": "text", "text": {"content": value[position:]}})

    return result or [{"type": "text", "text": {"content": ""}}]
