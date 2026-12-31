from collections.abc import Sequence
from itertools import chain
from typing import Any

from .client import NotionClient


class NotionSchemaCache:
    def __init__(self, client: NotionClient) -> None:
        self.client = client
        self._schemas: dict[str, dict[str, Any]] = {}
        self._relation_page_cache: dict[tuple[str, str], str] = {}

    async def get_schema(self, data_source_id: str) -> dict[str, Any]:
        if data_source_id not in self._schemas:
            self._schemas[data_source_id] = await self.client.retrieve_data_source(data_source_id)

        return self._schemas[data_source_id]

    async def get_title_property_name(self, data_source_id: str) -> str:
        schema = await self.get_schema(data_source_id)
        properties = schema.get("properties", {})
        for name, prop in properties.items():
            if prop.get("type") == "title":
                return str(name)

        return "title"

    async def get_relation_target_data_source_id(self, data_source_id: str, property_name: str) -> str | None:
        schema = await self.get_schema(data_source_id)
        properties = schema.get("properties", {})
        # Exact or case-insensitive match
        matched_prop = properties.get(property_name)
        if not matched_prop:
            for name, prop in properties.items():
                if name.casefold() == property_name.casefold():
                    matched_prop = prop
                    break

        if not matched_prop or matched_prop.get("type") != "relation":
            return None

        rel = matched_prop.get("relation", {})
        target = rel.get("data_source_id") or rel.get("database_id")

        return str(target) if target else None

    async def get_relation_options(self, target_data_source_id: str) -> list[dict[str, str]]:
        target_title_prop = await self.get_title_property_name(target_data_source_id)
        pages = await self.client.query_data_source(target_data_source_id, {"page_size": 100})
        options: list[dict[str, str]] = []
        for page in pages:
            page_id = str(page.get("id", ""))
            title_parts = page.get("properties", {}).get(target_title_prop, {}).get("title", [])
            name = "".join(item.get("plain_text", "") for item in title_parts).strip()
            self._relation_page_cache[(target_data_source_id, page_id)] = name or page_id
            options.append({"id": page_id, "name": name or page_id})

        return options

    async def resolve_relation_names(self, target_data_source_id: str, page_ids: Sequence[str]) -> list[str]:
        missing = [pid for pid in page_ids if (target_data_source_id, pid) not in self._relation_page_cache]
        if missing:
            await self.get_relation_options(target_data_source_id)

        return [self._relation_page_cache.get((target_data_source_id, pid), pid) for pid in page_ids]

    async def get_property_options(self, data_source_id: str, property_name: str) -> dict[str, Any]:
        schema = await self.get_schema(data_source_id)
        properties = schema.get("properties", {})
        matched_name = None
        for name in properties:
            if name.casefold() == property_name.casefold():
                matched_name = name
                break

        if not matched_name:
            return {"error": f"Property '{property_name}' not found in database"}

        prop = properties[matched_name]
        prop_type = prop.get("type")
        if prop_type in {"select", "status"}:
            opts = [opt.get("name") for opt in prop.get(prop_type, {}).get("options", []) if opt.get("name")]
            return {"property": matched_name, "type": prop_type, "options": opts}

        if prop_type == "multi_select":
            opts = [opt.get("name") for opt in prop.get("multi_select", {}).get("options", []) if opt.get("name")]
            return {"property": matched_name, "type": prop_type, "options": opts}

        if prop_type == "relation":
            target_ds = await self.get_relation_target_data_source_id(data_source_id, matched_name)
            if not target_ds:
                return {"property": matched_name, "type": "relation", "options": []}

            opts_data = await self.get_relation_options(target_ds)
            names = [item["name"] for item in opts_data]

            return {
                "property": matched_name,
                "type": "relation",
                "target_data_source_id": target_ds,
                "options": names,
            }

        return {"property": matched_name, "type": prop_type, "options": []}

    async def get_database_summary(self, data_source_id: str) -> dict[str, Any]:
        schema = await self.get_schema(data_source_id)
        properties = schema.get("properties", {})
        summary: dict[str, Any] = {}
        for name, prop in properties.items():
            p_type = prop.get("type")
            info: dict[str, Any] = {"type": p_type}
            if p_type in {"select", "status"}:
                info["options"] = [opt.get("name") for opt in prop.get(p_type, {}).get("options", []) if opt.get("name")]
            elif p_type == "multi_select":
                info["options"] = [opt.get("name") for opt in prop.get("multi_select", {}).get("options", []) if opt.get("name")]
            elif p_type == "relation":
                rel = prop.get("relation", {})
                target = rel.get("data_source_id") or rel.get("database_id")
                info["target_data_source_id"] = str(target) if target else None

            summary[name] = info

        return {"data_source_id": data_source_id, "properties": summary}

    async def resolve_finance_properties(self, data_source_id: str, overrides: dict[str, str] | None = None) -> dict[str, str]:
        schema = await self.get_schema(data_source_id)
        properties = schema.get("properties", {})
        category = ["category", "類別", "分類", "項目分類"]
        account = ["account", "帳戶", "帳號", "資產", "支付方式", "付款帳戶"]
        detected = {
            "amount": _find_named(properties, ["number"], ["amount", "金額", "費用", "價格", "price", "cost", "total", "花費"])
            or _find_single(properties, "number"),
            "date": _find_named(properties, ["date"], ["date", "日期", "時間", "交易日期", "時間戳記"])
            or _find_single(properties, "date"),
            "type": _find_named(properties, ["select"], ["type", "類型", "種類", "收支"]),
            # A relation wins over a select property.
            "category": _find_named(properties, ["relation"], category) or _find_named(properties, ["select"], category),
            "account": _find_named(properties, ["relation"], account) or _find_named(properties, ["select"], account),
        }

        return _title(properties) | {argument: name for argument, name in detected.items() if name} | (overrides or {})

    async def resolve_task_properties(self, data_source_id: str, overrides: dict[str, str] | None = None) -> dict[str, str]:
        schema = await self.get_schema(data_source_id)
        properties = schema.get("properties", {})
        detected = {
            "status": _find_named(properties, ["status", "select"], ["status", "狀態", "進度"]),
            "due": _find_named(properties, ["date"], ["due", "due date", "截止", "到期", "日期", "執行日期"])
            or _find_single(properties, "date"),
            "priority": _find_named(properties, ["select", "status"], ["priority", "優先級", "優先度", "重要度"]),
            "description": _find_named(properties, ["rich_text"], ["description", "說明", "備註", "描述", "note", "notes"]),
            "project": _find_named(properties, ["relation"], ["project", "專案", "項目"]),
            "parent_task": _find_named(properties, ["relation"], ["parent task", "parent", "母任務", "父任務", "上層任務"]),
            "assignee": _find_named(properties, ["people"], ["assignee", "指派", "負責人", "人員"]),
            "smart_list": _find_named(properties, ["select"], ["smart list", "清單"]),
            "recur_interval": _find_named(properties, ["number"], ["recur interval", "週期", "間隔"]),
            "recur_unit": _find_named(properties, ["select"], ["recur unit", "週期單位", "單位"]),
            "recur_days": _find_named(
                properties, ["multi_select"], ["days (only if set to 1 day(s))", "recur days", "days", "星期"]
            ),
        }

        return _title(properties) | {argument: name for argument, name in detected.items() if name} | (overrides or {})


def _title(properties: dict[str, Any]) -> dict[str, str]:
    """Return the title entry. A data source has at most one title property."""
    return next(({"title": name} for name, prop in properties.items() if prop.get("type") == "title"), {})


def _find_named(properties: dict[str, Any], types: Sequence[str], candidates: Sequence[str]) -> str | None:
    """Find a property of the types by its exact name, then by a name that contains or is part of a candidate."""
    wanted = [candidate.casefold() for candidate in candidates]
    names = [str(name) for name, prop in properties.items() if prop.get("type") in types]
    exact = (name for name in names if name.casefold() in wanted)
    partial = (name for name in names if any(item in name.casefold() or name.casefold() in item for item in wanted))

    return next(chain(exact, partial), None)


def _find_single(properties: dict[str, Any], kind: str) -> str | None:
    matches = [str(name) for name, prop in properties.items() if prop.get("type") == kind]
    return matches[0] if len(matches) == 1 else None
