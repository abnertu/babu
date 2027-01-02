import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from premura.plugins.notion.schemas.query import ListTasksArgs
from premura.plugins.notion.schemas.task import (
    CreateTaskArgs,
    DeleteTaskArgs,
    EditTaskBodyArgs,
    ItemArgs,
    RelationRef,
    Schedule,
    TaskProperties,
    UpdateTaskArgs,
)
from premura.schemas.common import ToolResult

from .body import adds_reaching_text, can_free_code, touches_synced_block
from .client import NotionClient, NotionError
from .mapping import (
    Given,
    build_properties,
    extract_page_properties,
    extract_property_value,
    filter_body,
    paragraph_blocks,
    parse_period,
    read_period,
    report_not_saved,
)
from .pages import DELETED, ChangedPages, DataSourcePages
from .relations import RelationResolver, name_relations, relation_target

if TYPE_CHECKING:
    from .schema import NotionSchemaCache

MAX_DESCRIPTION_LENGTH = 2000
# The harness replaces a result over `max_tool_result_bytes` as a whole. JSON can double a byte of the body.
MAX_BODY_BYTES = 12000
# The Markdown of an image, and the tags of the other file blocks.
_FILE_LINK = re.compile(r"!\[[^\]]*\]\(|<(?:file|video|audio|pdf)\s|X-Amz-", re.IGNORECASE)

EDIT_REFUSED = ToolResult.fail(
    "EDIT_REFUSED",
    "Nothing was written. `old` must occur exactly one time in the body, and an edit cannot remove a child page. "
    "Read the body again with notion_get_task",
)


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
        changed: ChangedPages | None = None,
    ) -> None:
        self.client, self.data_source_id = client, data_source_id
        self.properties = dict(properties or {})
        self.resolver = resolver
        self.project_data_source_id = project_data_source_id
        self.schema_cache = schema_cache
        self.pages = DataSourcePages(client, data_source_id, schema_cache, changed)

    async def _get_properties(self) -> dict[str, str]:
        if self.schema_cache:
            return await self.schema_cache.resolve_task_properties(self.data_source_id, self.properties)

        fallback = {"title": "Name"}
        fallback.update(self.properties)

        return fallback

    @staticmethod
    def _names(p: dict[str, str]) -> dict[str, str]:
        """Return the property name of each argument."""
        return {
            **p,
            "title": p.get("title", "Name"),
            "due_at": p.get("due", "Due"),
            "assignee_user_ids": p.get("assignee", ""),
            "description": p.get("description") or p.get("note") or "",
        }

    async def _project_target(self, names: dict[str, str]) -> str | None:
        return await relation_target(self.schema_cache, self.data_source_id, names.get("project"), self.project_data_source_id)

    async def _related(self, argument: str, reference: RelationRef | None, names: dict[str, str]) -> tuple[str, Any]:
        """Resolve a reference. The empty type says that the database cannot hold it."""
        if not reference:
            return "relation", None

        if not self.resolver or not names.get(argument):
            return "", reference

        target: str | None = self.data_source_id
        title = names["title"]
        if argument == "project":
            target = await self._project_target(names)
            title = await self.schema_cache.get_title_property_name(target) if self.schema_cache and target else "Name"

        if not target:
            return "", reference

        return "relation", [(await self.resolver.resolve(target, title, reference)).id]

    async def _given(self, args: TaskProperties, names: dict[str, str], cleared: Iterable[str] = ()) -> Given:
        """Return the value of each argument that the call gives or clears, without the dates."""
        values: Given = {
            "title": ("title", args.title),
            "status": ("status", args.status),
            "priority": ("status", args.priority and args.priority.capitalize()),
            "project": await self._related("project", args.project, names),
            "parent_task": await self._related("parent_task", args.parent_task, names),
            "assignee_user_ids": ("people", args.assignee_user_ids),
            "smart_list": ("select", args.smart_list),
            "recur_interval": ("number", args.recur_interval),
            "recur_unit": ("select", args.recur_unit),
            "recur_days": ("multi_select", args.recur_days),
            "description": ("rich_text", _description_text(args.description, None)),
        }

        return {name: (kind, value or None) for name, (kind, value) in values.items() if value or name in cleared}

    async def create(self, args: CreateTaskArgs, external_id: str | None = None) -> ToolResult:
        try:
            names = self._names(await self._get_properties())
            given = await self._given(args, names)
            if args.due_at:
                given["due_at"] = ("date", (args.due_at, args.due_end_at))

            if external_id:
                given["external_id"] = ("rich_text", external_id)

            properties, missing = build_properties(names, given)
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
            report_not_saved(data, args.model_dump(), missing)

            return ToolResult.ok(data)
        except NotionError as exc:
            return exc.result()

    async def update(self, args: UpdateTaskArgs, run_id: str) -> ToolResult:
        try:
            page = await self.pages.find(str(args.id))
            names = self._names(await self._get_properties())
            cleared = args.cleared()
            touched = cleared | args.given()
            schedule = _schedule_after(args, cleared, page["properties"], names)
            if error := schedule.error(touched):
                return ToolResult.fail("INVALID_CHANGE", f"Nothing was written. {error}")

            given = await self._given(args, names, cleared)
            if touched & {"due_at", "due_end_at"}:
                given["due_at"] = ("date", (schedule.start, schedule.end) if schedule.start else None)

            properties, missing = build_properties(names, given, page)
            relations = {names["project"]: await self._project_target(names)} if "project" in given and "project" in names else {}
            data = {"task_id": page["id"], **await self.pages.update(page, properties, relations, run_id)}
            report_not_saved(data, given, missing)

            return ToolResult.ok(data)
        except NotionError as exc:
            return exc.result()

    async def get(self, args: ItemArgs) -> ToolResult:
        try:
            page = await self.pages.find(str(args.id))
            names = self._names(await self._get_properties())
            body = await self.client.retrieve_markdown(page["id"])
            item = extract_page_properties(page)
            await name_relations(self.schema_cache, item, names.get("project"), await self._project_target(names))
            markdown = body["markdown"].encode()
            # A cut can split a character. The decoder drops the rest of it.
            shown = markdown[:MAX_BODY_BYTES].decode(errors="ignore")
            incomplete = len(markdown) > MAX_BODY_BYTES or bool(body.get("truncated"))

            return ToolResult.ok({"task": item, "body": shown, "incomplete": incomplete})
        except NotionError as exc:
            return exc.result()

    async def edit_body(self, args: EditTaskBodyArgs, run_id: str) -> ToolResult:
        if args.old and _FILE_LINK.search(args.old):
            return ToolResult.fail(
                "FILE_LINK", "Nothing was written. Notion changes the link of a file at each read. Give `old` without the file"
            )

        command: tuple[str, dict[str, object]] = (
            ("insert_content", {"content": args.append, "position": {"type": "end"}})
            if args.append is not None
            else ("update_content", {"content_updates": [{"old_str": args.old, "new_str": args.new}]})
        )
        try:
            page = await self.pages.find(str(args.id))
            if refusal := await self._edit_refusal(page["id"], args):
                return refusal

            warnings = await self.pages.edit_body(page, *command, run_id)
        except NotionError as exc:
            if exc.code != "NOTION_400":
                return exc.result()

            return EDIT_REFUSED

        data: dict[str, object] = {"task_id": page["id"], "fully_applied": not warnings}
        if warnings:
            data["warnings"] = warnings

        return ToolResult.ok(data)

    async def _edit_refusal(self, page_id: str, args: EditTaskBodyArgs) -> ToolResult | None:
        """Return why an edit must not go to Notion."""
        before, after = "", args.append or ""
        if args.old is not None and args.new is not None:
            before = (await self.client.retrieve_markdown(page_id))["markdown"]
            if before.count(args.old) != 1:
                return EDIT_REFUSED

            start = before.index(args.old)
            if touches_synced_block(before, start, start + len(args.old)):
                return ToolResult.fail("SYNCED_BLOCK", "Nothing was written. The passage also shows in other pages")

            if can_free_code(before, args.old, args.new):
                return ToolResult.fail(
                    "CODE_EDIT_REFUSED",
                    "Nothing was written. This body has code and a tag, an image or a special link. Here `old` and `new` "
                    "must be words in one line, which start with a letter and have no code mark, `<`, `>` or backslash",
                )

            after = before.replace(args.old, args.new)

        if adds_reaching_text(before, after):
            return ToolResult.fail(
                "TAG_REFUSED",
                "Nothing was written. An edit can add only tags that format text, and links to http, https or mailto. It cannot "
                "add an image. Write `\\<` for a literal `<`",
            )

        return None

    async def delete(self, args: DeleteTaskArgs, run_id: str) -> ToolResult:
        try:
            p = await self._get_properties()
            # No fallback name for the date: a database without one has no date to compare.
            names = {"title": p.get("title", "Name"), "due": p.get("due", "")}
            expected: Given = {
                "title": ("title", args.title.strip() or None),
                "due": ("date", parse_period(args.due) if args.due else None),
            }
            title = await self.pages.delete(str(args.id), names, expected, run_id)

            return ToolResult.ok({"task_id": str(args.id), "title": title, **DELETED})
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
            projects = await self._project_target(p)
            tasks = []
            for page in pages:
                item = extract_page_properties(page)
                await name_relations(self.schema_cache, item, project, projects)
                tasks.append(item)

            return ToolResult.ok({"tasks": tasks, "count": len(tasks)})
        except NotionError as exc:
            return exc.result()


def _schedule_after(args: UpdateTaskArgs, cleared: set[str], present: dict[str, Any], names: dict[str, str]) -> Schedule:
    """Return the dates and the recurrence of the page after the update."""

    def value(argument: str, old: Any) -> Any:
        return None if argument in cleared else getattr(args, argument) or old

    def read(argument: str) -> Any:
        return extract_property_value(present.get(names.get(argument, ""), {}))

    start, end = read_period(present.get(names["due_at"]))

    return Schedule(
        value("due_at", start),
        value("due_end_at", end),
        value("recur_interval", read("recur_interval")),
        value("recur_unit", read("recur_unit")),
        value("recur_days", read("recur_days")) or [],
    )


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
