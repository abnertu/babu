from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from premura.plugins.notion.schemas.query import ListTasksArgs
from premura.plugins.notion.schemas.task import CreateTaskArgs
from premura.schemas.common import ToolResult

from .client import NotionClient, NotionError
from .mapping import (
    date_range_property,
    extract_page_properties,
    filter_body,
    merge,
    multi_select_property,
    number_property,
    paragraph_blocks,
    people_property,
    relation_property,
    report_not_saved,
    rich_text_property,
    select_property,
    status_property,
    title_property,
)
from .relations import RelationResolver, name_relations, relation_target

if TYPE_CHECKING:
    from .schema import NotionSchemaCache

MAX_DESCRIPTION_LENGTH = 2000


def _description_text(note: str | None, body: str | None) -> str | None:
    value = (note or body or "").strip()
    if not value:
        return None

    if len(value) <= MAX_DESCRIPTION_LENGTH:
        return value

    return value[: MAX_DESCRIPTION_LENGTH - 1].rstrip() + "…"


class TaskService:
    def __init__(
        self,
        client: NotionClient,
        data_source_id: str,
        properties: dict[str, str] | None = None,
        resolver: RelationResolver | None = None,
        project_data_source_id: str | None = None,
        schema_cache: "NotionSchemaCache | None" = None,
    ) -> None:
        self.client, self.data_source_id = client, data_source_id
        self.properties = dict(properties or {})
        self.resolver = resolver
        self.project_data_source_id = project_data_source_id
        self.schema_cache = schema_cache

    async def _get_properties(self) -> dict[str, str]:
        if self.schema_cache:
            return await self.schema_cache.resolve_task_properties(self.data_source_id, self.properties)

        fallback = {"title": "Name"}
        fallback.update(self.properties)

        return fallback

    async def _relations(self, args: CreateTaskArgs, names: dict[str, str], title: str) -> dict[str, object]:
        properties: dict[str, object] = {}
        if not self.resolver:
            return properties

        if args.project and names.get("project"):
            target = await relation_target(self.schema_cache, self.data_source_id, names["project"], self.project_data_source_id)
            if target:
                target_title = await self.schema_cache.get_title_property_name(target) if self.schema_cache else "Name"
                project = await self.resolver.resolve(target, target_title, args.project)
                properties.update(relation_property(names["project"], [project.id]))

        if args.parent_task and names.get("parent_task"):
            parent = await self.resolver.resolve(self.data_source_id, title, args.parent_task)
            properties.update(relation_property(names["parent_task"], [parent.id]))

        return properties

    async def create(self, args: CreateTaskArgs, external_id: str | None = None) -> ToolResult:
        try:
            p = await self._get_properties()
            title = p.get("title", "Name")
            names = {
                **p,
                "assignee_user_ids": p.get("assignee", ""),
                "description": p.get("description") or p.get("note") or "",
            }
            properties = merge(
                title_property(title, args.title),
                date_range_property(p.get("due", "Due"), args.due_at, args.due_end_at) if args.due_at else {},
                _detected_properties(
                    names,
                    ("status", args.status, status_property),
                    ("priority", args.priority and args.priority.capitalize(), status_property),
                    ("description", _description_text(args.description, None), rich_text_property),
                    ("external_id", external_id, rich_text_property),
                ),
                await self._relations(args, names, title),
                _detected_properties(
                    names,
                    ("assignee", args.assignee_user_ids, people_property),
                    ("smart_list", args.smart_list, select_property),
                    ("recur_interval", args.recur_interval, number_property),
                    ("recur_unit", args.recur_unit, select_property),
                    ("recur_days", args.recur_days, multi_select_property),
                ),
            )
            page = await self.client.create_page(
                self.data_source_id,
                properties,
                paragraph_blocks(args.body) if args.body else None,
            )
            data: dict[str, object] = {
                "task_id": page.get("id", ""),
                "title": args.title,
                "due_at": args.due_at.isoformat() if args.due_at else None,
                "body_written": bool(args.body),
            }
            requested = args.model_dump(exclude={"title", "due_at", "due_end_at", "body"})
            report_not_saved(data, requested, names, properties)

            return ToolResult.ok(data)
        except NotionError as exc:
            return exc.result()

    async def list(self, args: ListTasksArgs) -> ToolResult:
        try:
            p = await self._get_properties()
            due = p.get("due")
            if (args.due_from or args.due_to) and not due:
                return ToolResult.fail("UNSUPPORTED_FILTER", "The task database has no due date property")

            body: dict[str, Any] = {"page_size": args.limit}
            if due:
                body["sorts"] = [{"property": due, "direction": "ascending"}]

            body.update(filter_body(_task_filters(args, p)))
            pages = await self.client.query_data_source(self.data_source_id, body)
            project = p.get("project")
            projects = await relation_target(self.schema_cache, self.data_source_id, project, self.project_data_source_id)
            tasks = []
            for page in pages:
                item = extract_page_properties(page)
                await name_relations(self.schema_cache, item, project, projects)
                tasks.append(item)

            return ToolResult.ok({"tasks": tasks, "count": len(tasks)})
        except NotionError as exc:
            return exc.result()


def _detected_properties(
    names: dict[str, str], *arguments: tuple[str, Any, Callable[[str, Any], dict[str, object]]]
) -> dict[str, object]:
    """Build the property of each argument that has a value and that the database can hold."""
    return merge(*(build(names[argument], value) for argument, value, build in arguments if value and names.get(argument)))


def _task_filters(args: ListTasksArgs, p: dict[str, str]) -> list[dict[str, Any]]:
    filters: list[dict[str, Any]] = []
    states = {"unfinished": ("does_not_equal", "Done"), "doing": ("equals", "Doing"), "done": ("equals", "Done")}
    if p.get("status"):
        operator, name = states[args.state]
        filters.append({"property": p["status"], "status": {operator: name}})

    if args.due_from:
        filters.append({"property": p["due"], "date": {"on_or_after": args.due_from.isoformat()}})

    if args.due_to:
        filters.append({"property": p["due"], "date": {"on_or_before": args.due_to.isoformat()}})

    return filters
