import pytest

from premura.plugins.notion.schemas.task import CreateTaskArgs
from premura.plugins.notion.tasks import TaskService


class FakeNotion:
    def __init__(self):
        self.properties = None
        self.children = None

    async def create_page(self, data_source_id, properties, children=None):
        self.properties = properties
        self.children = children

        return {"id": "page-id"}


class FakeResolver:
    async def resolve(self, data_source_id, title_property, reference):
        from premura.plugins.notion.relations import ResolvedRelation

        return ResolvedRelation("related-id", reference.name or "related")


@pytest.mark.asyncio
async def test_long_task_content_is_written_to_page_body():
    notion = FakeNotion()
    service = TaskService(notion, "source-id", {"title": "Name", "due_date": "Due"})
    result = await service.create(CreateTaskArgs(title="整理伺服器", description="更新套件", body="1. 更新套件\n2. 檢查服務"))
    assert result.success is True
    assert result.data["body_written"] is True
    assert [block["numbered_list_item"]["rich_text"][0]["text"]["content"] for block in notion.children] == [
        "更新套件",
        "檢查服務",
    ]


@pytest.mark.asyncio
async def test_description_is_written_without_creating_a_body():
    notion = FakeNotion()
    service = TaskService(notion, "source-id", {"title": "Name", "description": "Description"})

    result = await service.create(CreateTaskArgs(title="整理伺服器", description="更新套件並檢查服務"))

    assert result.success is True
    assert notion.properties["Description"] == {"rich_text": [{"text": {"content": "更新套件並檢查服務"}}]}
    assert notion.children is None


@pytest.mark.asyncio
async def test_description_is_omitted_when_not_provided():
    notion = FakeNotion()
    service = TaskService(notion, "source-id", {"title": "Name", "description": "Description"})

    result = await service.create(CreateTaskArgs(title="整理伺服器"))

    assert result.success is True
    assert "Description" not in notion.properties


@pytest.mark.asyncio
async def test_description_and_body_are_written_to_separate_destinations():
    notion = FakeNotion()
    service = TaskService(notion, "source-id", {"title": "Name", "description": "Description"})

    result = await service.create(
        CreateTaskArgs(title="整理伺服器", description="更新伺服器套件", body="**更新套件**\n- 檢查服務")
    )

    assert result.success is True
    assert notion.properties["Description"]["rich_text"][0]["text"]["content"] == "更新伺服器套件"
    assert notion.children[0]["type"] == "paragraph"
    assert notion.children[0]["paragraph"]["rich_text"][0]["annotations"]["bold"] is True
    assert notion.children[1]["type"] == "bulleted_list_item"


@pytest.mark.asyncio
async def test_description_and_body_remain_within_their_own_limits():
    notion = FakeNotion()
    service = TaskService(notion, "source-id", {"title": "Name", "description": "Description"})
    body = "x" * 20000

    result = await service.create(CreateTaskArgs(title="長任務", description="長任務摘要", body=body))

    assert result.success is True
    description = notion.properties["Description"]["rich_text"][0]["text"]["content"]
    assert description == "長任務摘要"
    assert notion.children[0]["paragraph"]["rich_text"][0]["text"]["content"] == body


@pytest.mark.asyncio
async def test_task_project_is_written_as_relation():
    notion = FakeNotion()
    service = TaskService(notion, "tasks", {"title": "Name", "project": "Project"}, FakeResolver(), "projects")
    result = await service.create(CreateTaskArgs(title="部署", project={"name": "Premura"}))
    assert result.success is True
    assert notion.properties["Project"] == {"relation": [{"id": "related-id"}]}


@pytest.mark.asyncio
async def test_task_auto_detects_schema_and_accepts_string_project():
    from premura.plugins.notion.schema import NotionSchemaCache

    class SchemaNotion(FakeNotion):
        async def retrieve_data_source(self, data_source_id):
            if data_source_id == "tasks":
                return {
                    "properties": {
                        "任務": {"type": "title"},
                        "狀態": {"type": "status"},
                        "專案": {
                            "type": "relation",
                            "relation": {"data_source_id": "projects-auto"},
                        },
                    }
                }

            if data_source_id == "projects-auto":
                return {"properties": {"專案名稱": {"type": "title"}}}

            return {"properties": {}}

    notion = SchemaNotion()
    cache = NotionSchemaCache(notion)
    service = TaskService(
        notion,
        "tasks",
        properties={},
        resolver=FakeResolver(),
        schema_cache=cache,
    )
    result = await service.create(CreateTaskArgs(title="測試任務", status="To Do", project="AI Agent"))
    assert result.success is True
    assert notion.properties["任務"] == {"title": [{"text": {"content": "測試任務"}}]}
    assert notion.properties["狀態"] == {"status": {"name": "To Do"}}
    assert notion.properties["專案"] == {"relation": [{"id": "related-id"}]}


@pytest.mark.asyncio
async def test_task_list_filters_and_sorts_by_due_date():
    from datetime import date

    from premura.plugins.notion.schemas.query import ListTasksArgs

    class QueryNotion(FakeNotion):
        async def query_data_source(self, data_source_id, body):
            self.body = body
            return []

    notion = QueryNotion()
    service = TaskService(notion, "tasks", {"title": "Name", "due": "Due", "status": "Status"})
    result = await service.list(ListTasksArgs(state="doing", due_from=date(2026, 10, 26), due_to=date(2026, 11, 1)))
    assert result.success is True
    assert notion.body["sorts"] == [{"property": "Due", "direction": "ascending"}]
    assert notion.body["filter"] == {
        "and": [
            {"property": "Status", "status": {"equals": "Doing"}},
            {"property": "Due", "date": {"on_or_after": "2026-10-26"}},
            {"property": "Due", "date": {"on_or_before": "2026-11-01"}},
        ]
    }


@pytest.mark.asyncio
async def test_task_list_excludes_done_tasks_by_default():
    from premura.plugins.notion.schemas.query import ListTasksArgs

    class QueryNotion(FakeNotion):
        async def query_data_source(self, data_source_id, body):
            self.body = body
            return []

    notion = QueryNotion()
    service = TaskService(notion, "tasks", {"title": "Name", "status": "Status"})
    await service.list(ListTasksArgs())
    assert notion.body["filter"] == {"property": "Status", "status": {"does_not_equal": "Done"}}
    await service.list(ListTasksArgs(state="done"))
    assert notion.body["filter"] == {"property": "Status", "status": {"equals": "Done"}}


@pytest.mark.asyncio
async def test_task_body_keeps_its_markdown_blocks():
    notion = FakeNotion()
    body = "# One\n### Three\n\n- [ ] open\n- [X] closed\n> quoted\n```python\n- code\n\nend\n```\n```\nunclosed"
    await TaskService(notion, "source-id").create(CreateTaskArgs(title="整理", body=body))

    def block(kind, content, **extra):
        return {"object": "block", "type": kind, kind: {"rich_text": [{"type": "text", "text": {"content": content}}], **extra}}

    assert notion.children == [
        block("heading_1", "One"),
        block("heading_3", "Three"),
        block("to_do", "open", checked=False),
        block("to_do", "closed", checked=True),
        block("quote", "quoted"),
        block("code", "- code\n\nend", language="python"),
        block("code", "unclosed", language="plain text"),
    ]


@pytest.mark.asyncio
async def test_task_fills_each_configured_property():
    arguments = {
        "due_at": "2026-10-26",
        "due_end_at": "2026-10-27",
        "status": "Doing",
        "priority": "high",
        "parent_task": "上層",
        "assignee_user_ids": ["user"],
        "smart_list": "Someday",
        "recur_interval": 1,
        "recur_unit": "Day(s)",
        "recur_days": ["Monday"],
        "description": "摘要",
    }
    names = {name: name for name in ("due", "assignee", "external_id", "note", *arguments) if name != "description"}
    expected = {
        "Name": {"title": [{"text": {"content": "整理"}}]},
        "due": {"date": {"start": "2026-10-26", "end": "2026-10-27"}},
        "status": {"status": {"name": "Doing"}},
        "priority": {"status": {"name": "High"}},
        "note": {"rich_text": [{"text": {"content": "摘要"}}]},
        "external_id": {"rich_text": [{"text": {"content": "run:0"}}]},
        "parent_task": {"relation": [{"id": "related-id"}]},
        "assignee": {"people": [{"object": "user", "id": "user"}]},
        "smart_list": {"select": {"name": "Someday"}},
        "recur_interval": {"number": 1.0},
        "recur_unit": {"select": {"name": "Day(s)"}},
        "recur_days": {"multi_select": [{"name": "Monday"}]},
    }
    notion = FakeNotion()
    task = CreateTaskArgs(title="整理", **arguments)
    result = await TaskService(notion, "source-id", names, FakeResolver()).create(task, external_id="run:0")
    assert notion.properties == expected
    assert result.data == {"task_id": "page-id", "title": "整理", "due_at": "2026-10-26", "body_written": False}

    # Only the title and the due date have a fallback name. The result names the other arguments.
    result = await TaskService(notion, "source-id", {}, FakeResolver()).create(task, external_id="run:0")
    assert notion.properties == {"Name": expected["Name"], "Due": expected["due"]}
    assert result.data["not_saved"] == [name for name in CreateTaskArgs.model_fields if name in arguments and "due" not in name]


@pytest.mark.asyncio
async def test_task_list_names_the_related_projects():
    from premura.plugins.notion.schema import NotionSchemaCache
    from premura.plugins.notion.schemas.query import ListTasksArgs

    class ProjectNotion(FakeNotion):
        async def retrieve_data_source(self, data_source_id):
            if data_source_id == "projects":
                return {"properties": {"Name": {"type": "title"}}}

            return {"properties": {"Project": {"type": "relation", "relation": {"data_source_id": "projects"}}}}

        async def query_data_source(self, data_source_id, body):
            if data_source_id == "projects":
                return [{"id": "p1", "properties": {"Name": {"title": [{"plain_text": "Premura"}]}}}]

            self.body = body
            relation = {"type": "relation", "relation": [{"id": "p1"}, {"id": "gone"}]}

            return [{"id": "a", "properties": {"Project": relation}}, {"id": "b"}]

    notion = ProjectNotion()
    result = await TaskService(notion, "tasks", schema_cache=NotionSchemaCache(notion)).list(ListTasksArgs(limit=3))
    assert notion.body == {"page_size": 3}
    tasks = [{"id": "a", "url": "", "Project": ["Premura", "gone"]}, {"id": "b", "url": ""}]
    assert result.data == {"tasks": tasks, "count": 2}


@pytest.mark.asyncio
async def test_task_failures_are_results():
    from datetime import date

    from premura.plugins.notion.client import NotionError
    from premura.plugins.notion.schemas.query import ListTasksArgs

    class FailingNotion:
        async def request(self, *args):
            raise NotionError("NOTION_500", "rejected", outcome_unknown=True)

        create_page = query_data_source = request

    service = TaskService(FailingNotion(), "tasks")
    created = await service.create(CreateTaskArgs(title="整理"))
    assert (created.error_code, created.outcome_unknown) == ("NOTION_500", True)
    assert (await service.list(ListTasksArgs())).error_code == "NOTION_500"
    assert (await service.list(ListTasksArgs(due_to=date(2026, 10, 26)))).error_code == "UNSUPPORTED_FILTER"
