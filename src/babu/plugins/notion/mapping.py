import re
from collections.abc import Callable, Sequence
from datetime import date, datetime
from decimal import Decimal
from itertools import takewhile
from typing import Any


def title_property(name: str, value: str) -> dict[str, object]:
    return {name: {"title": [{"text": {"content": value}}]}}


def rich_text_property(name: str, value: str) -> dict[str, object]:
    return {name: {"rich_text": [{"text": {"content": value}}]}}


def select_property(name: str, value: str) -> dict[str, object]:
    return {name: {"select": {"name": value}}}


def status_property(name: str, value: str) -> dict[str, object]:
    return {name: {"status": {"name": value}}}


def date_property(name: str, value: date | datetime) -> dict[str, object]:
    return {name: {"date": {"start": value.isoformat()}}}


def date_range_property(name: str, start: date | datetime, end: date | datetime | None = None) -> dict[str, object]:
    value = {"start": start.isoformat()}
    if end is not None:
        value["end"] = end.isoformat()

    return {name: {"date": value}}


def number_property(name: str, value: Decimal) -> dict[str, object]:
    return {name: {"number": float(value)}}


def relation_property(name: str, page_ids: list[str]) -> dict[str, object]:
    return {name: {"relation": [{"id": page_id} for page_id in page_ids]}}


def people_property(name: str, user_ids: list[str]) -> dict[str, object]:
    return {name: {"people": [{"object": "user", "id": user_id} for user_id in user_ids]}}


def multi_select_property(name: str, values: Sequence[str]) -> dict[str, object]:
    return {name: {"multi_select": [{"name": value} for value in values]}}


def merge(*properties: dict[str, object]) -> dict[str, object]:
    result: dict[str, object] = {}
    for property_group in properties:
        result.update(property_group)

    return result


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


def report_not_saved(data: dict[str, object], requested: dict[str, object], names: dict[str, str], saved: dict[str, Any]) -> None:
    """Name the requested arguments that the database has no property for.

    Without the names, the model reports them to the user as saved.
    """
    missing = [argument for argument, value in requested.items() if value and names.get(argument) not in saved]
    if missing:
        data["not_saved"] = missing
