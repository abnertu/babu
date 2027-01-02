"""Change, read and delete single items through the runner, the plugin and a fake Notion."""

import json

import httpx
import pytest

from premura.config import HarnessSettings
from premura.harness.models import RunRequest, RunStatus
from premura.harness.runner import RunRunner
from premura.harness.store import Database, RunStore
from premura.llm.models import AssistantResponse, ToolCall
from premura.plugins.notion.client import NotionClient
from premura.plugins.notion.config import NotionSettings
from premura.plugins.notion.plugin import NotionPlugin
from premura.texts import QUESTIONS
from premura.tools.executor import ToolExecutor
from premura.tools.policy import Policy
from premura.tools.registry import ToolRegistry

TASKS, FINANCE, CATEGORIES, OTHER_TASKS = (f"{number:08d}-0000-4000-8000-000000000000" for number in range(1, 5))
TASK, TRANSACTION, FOREIGN, TRASHED, FOOD, TRAVEL = (f"{number:08d}-0000-4000-8000-00000000000a" for number in range(1, 7))
OWNER = "discord:100"


def text(kind, value):
    return {"type": kind, kind: [{"plain_text": value, "text": {"content": value}}]}


def typed(kind, value):
    return {"type": kind, kind: value}


def page(page_id, source, properties, **fields):
    return {
        "id": page_id,
        "url": f"https://notion.invalid/{page_id}",
        "parent": {"type": "data_source_id", "data_source_id": source},
        "in_trash": False,
        "properties": properties,
        **fields,
    }


def task(page_id=TASK, source=TASKS, **fields):
    properties = {
        "Name": text("title", "secret task"),
        "Status": typed("status", {"name": "To Do"}),
        "Due": typed("date", {"start": "2027-01-05T10:00:00.000+08:00", "end": "2027-01-05T11:00:00.000+08:00"}),
        "Recur Interval": typed("number", None),
    }

    return page(page_id, source, properties, **fields)


def transaction():
    properties = {
        "Name": text("title", "lunch"),
        "Amount": typed("number", 120.1),
        "Date": typed("date", {"start": "2027-01-02", "end": None}),
        "Category": typed("relation", [{"id": FOOD}]),
    }

    return page(TRANSACTION, FINANCE, properties)


def matches(item, condition):
    """Apply a title filter as Notion does, which knows nothing about spaces. Other filters match each page."""
    if "and" in condition:
        return all(matches(item, part) for part in condition["and"])

    if "title" not in condition:
        return True

    title = item["properties"][condition["property"]]["title"][0]["plain_text"].casefold()
    [(operator, value)] = condition["title"].items()

    return title == value.casefold() if operator == "equals" else value.casefold() in title


class FakeNotion:
    """Keep the pages in memory and record each request."""

    def __init__(self):
        named = [
            page(FOOD, CATEGORIES, {"Name": text("title", "food")}),
            page(TRAVEL, CATEGORIES, {"Name": text("title", "travel")}),
        ]
        items = [task(), transaction(), task(FOREIGN, OTHER_TASKS), task(TRASHED, in_trash=True), *named]
        self.pages = {item["id"]: item for item in items}
        self.markdown = {"markdown": "one\n\ntwo", "truncated": False}
        self.edit = httpx.Response(200, json=self.markdown)
        self.requests = []

    @property
    def writes(self):
        return [(path, body) for method, path, body in self.requests if method == "PATCH"]

    def name_categories(self, *titles):
        """Replace the categories, and return their IDs."""
        self.pages = {key: item for key, item in self.pages.items() if item["parent"]["data_source_id"] != CATEGORIES}
        ids = [f"{number:08d}-0000-4000-8000-00000000000c" for number in range(len(titles))]
        self.pages |= {key: page(key, CATEGORIES, {"Name": text("title", title)}) for key, title in zip(ids, titles, strict=True)}

        return ids

    def queries(self, source):
        return [body for _, path, body in self.requests if path == f"/data_sources/{source}/query" and "filter" in body]

    def respond(self, request):
        path = request.url.path.removeprefix("/v1")
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, path, body))
        _, kind, item, *rest = path.split("/")
        if kind == "data_sources":
            source = [
                found
                for found in self.pages.values()
                if found["parent"]["data_source_id"].replace("-", "") == item.replace("-", "")
            ]
            if rest:
                found = [page for page in source if matches(page, body.get("filter", {}))]
                start = int(body.get("start_cursor", 0))
                end = start + body.get("page_size", 100)
                more = {"has_more": end < len(found), "next_cursor": str(end) if end < len(found) else None}

                return httpx.Response(200, json={"results": found[start:end], **more})

            properties = {name: {"type": value["type"]} for name, value in source[0]["properties"].items()}
            if "Category" in properties:
                properties["Category"]["relation"] = {"data_source_id": CATEGORIES}

            return httpx.Response(200, json={"properties": properties})

        if rest:
            if request.method == "PATCH":
                return self.edit

            # Without the version, Notion answers in the old syntax.
            return httpx.Response(200 if request.url.params.get("markdown_version") == "v2" else 400, json=self.markdown)

        found = self.pages[item]
        if request.method == "PATCH":
            for name, value in body.get("properties", {}).items():
                found["properties"][name] |= value

            found["in_trash"] = body.get("in_trash", False)

        return httpx.Response(200, json=found)


class Script:
    """Answer with the given tool calls, one in each response, and then with text."""

    def __init__(self, calls):
        self.calls = list(calls)
        self.results = []

    async def chat(self, messages, tools):
        if messages[-1].role == "tool":
            self.results.append(json.loads(messages[-1].content))

        if not self.calls:
            return AssistantResponse(content="done")

        name, arguments = self.calls.pop(0)

        return AssistantResponse(tool_calls=[ToolCall(id="call", name=name, arguments=arguments)])


@pytest.fixture
async def notion(tmp_path):
    fake = FakeNotion()
    settings = NotionSettings.model_validate(
        {
            "enabled": True,
            "default": {"tasks": {"data_source_id": OTHER_TASKS}, "finance": {"data_source_id": FINANCE}},
            # Settings and answers can write one ID in two ways.
            "users": {OWNER: {"tasks": {"data_source_id": TASKS.replace("-", "")}, "finance": {"data_source_id": FINANCE}}},
        }
    )
    database = Database(tmp_path / "state.db")
    await database.open()
    async with httpx.AsyncClient(
        base_url="https://notion.invalid/v1",
        transport=httpx.MockTransport(fake.respond),
    ) as http:
        registry = ToolRegistry()
        NotionPlugin(settings, NotionClient("synthetic", client=http, retry_delay=0)).register(registry)

        async def run(*calls, approve=True, language="en"):
            script = Script(calls)
            settings = HarnessSettings(language=language)
            runner = RunRunner(script, registry, ToolExecutor(registry, Policy()), RunStore(database), settings)
            state = await runner.start(
                RunRequest(principal_id=OWNER, session_id="s", source="fixture", event_id=str(len(fake.requests)), content="go")
            )
            if approve and state.status == RunStatus.AWAITING_APPROVAL:
                state = await runner.resume(state.id, OWNER, approved=True)

            return state, script.results

        fake.run = run
        yield fake

    await database.close()


DELETE_TASK = (
    "notion_delete_task",
    {
        "id": TASK,
        "title": "secret task",
        # notion_list_tasks shows a period in this form. Another writing of the same moment is equal.
        "due": "2027-01-05T10:00:00+08:00 to 2027-01-05T03:00:00Z",
    },
)
DELETE_TRANSACTION = (
    "notion_delete_transaction",
    {"id": TRANSACTION, "title": "lunch", "date": "2027-01-02", "amount": 120.10},
)


@pytest.mark.parametrize("kind", ["status", "select"])
async def test_task_update_writes_one_property_in_the_form_of_the_page(notion, kind):
    notion.pages[TASK]["properties"]["Status"] = typed(kind, {"name": "To Do"})
    _, [result] = await notion.run(("notion_update_task", {"id": TASK, "status": "Done", "smart_list": "Someday"}))
    assert notion.writes == [(f"/pages/{TASK}", {"properties": {"Status": {kind: {"name": "Done"}}}})]
    assert result["data"] == {
        "task_id": TASK,
        "changed": {"Status": {"before": "To Do", "after": "Done"}},
        "not_saved": ["smart_list"],
    }


async def test_transaction_update_writes_only_the_values_that_differ(notion):
    arguments = {"id": TRANSACTION, "title": "lunch", "amount": 130, "category": "travel"}
    _, [result] = await notion.run(("notion_update_transaction", arguments))
    properties = {"Amount": {"number": 130.0}, "Category": {"relation": [{"id": TRAVEL}]}}
    assert notion.writes == [(f"/pages/{TRANSACTION}", {"properties": properties})]
    assert result["data"]["changed"] == {
        "Amount": {"before": 120.1, "after": 130.0},
        "Category": {"before": ["food"], "after": ["travel"]},
    }


async def test_new_start_date_keeps_the_end_date(notion):
    await notion.run(("notion_update_task", {"id": TASK, "due_at": "2027-01-05T09:00:00+08:00"}))
    period = {"start": "2027-01-05T09:00:00+08:00", "end": "2027-01-05T11:00:00+08:00"}
    assert notion.writes == [(f"/pages/{TASK}", {"properties": {"Due": {"date": period}}})]


async def test_period_can_end_at_midnight(notion):
    await notion.run(("notion_update_task", {"id": TASK, "due_end_at": "2027-01-06T00:00:00+08:00"}))
    [(_, body)] = notion.writes
    assert body["properties"]["Due"]["date"]["end"] == "2027-01-06T00:00:00+08:00"


async def test_update_fills_an_empty_property(notion):
    _, [result] = await notion.run(("notion_update_task", {"id": TASK, "recur_interval": 2}))
    assert notion.writes == [(f"/pages/{TASK}", {"properties": {"Recur Interval": {"number": 2.0}}})]
    assert result["data"]["changed"] == {"Recur Interval": {"before": None, "after": 2.0}}


@pytest.mark.parametrize(
    ("call", "properties"),
    [
        (("notion_update_task", {"id": TASK, "clear": ["due"]}), {"Due": {"date": None}}),
        (("notion_update_transaction", {"id": TRANSACTION, "clear": ["category"]}), {"Category": {"relation": []}}),
    ],
    ids=["task", "transaction"],
)
async def test_cleared_property_becomes_empty(notion, call, properties):
    await notion.run(call)
    assert notion.writes == [(f"/pages/{call[1]['id']}", {"properties": properties})]


@pytest.mark.parametrize(
    ("arguments", "reply"),
    [
        ({"clear": ["due"]}, "due_at is required for recurring tasks"),
        ({"due_at": "2027-01-06T10:00:00+08:00"}, "due_end_at must not be before due_at"),
        ({"due_at": "2027-01-05"}, "must both be dates or both be timestamps"),
        ({"due_at": "2027-01-05T09:00:00"}, None),
        ({"clear": ["due"], "due_at": "2027-01-06"}, None),
        ({"status": "To Do", "due_at": "2027-01-05T02:00:00Z"}, "no given value differs"),
    ],
    ids=["recurring", "end before start", "mixed forms", "no offset", "cleared and set", "equal"],
)
async def test_task_update_without_a_valid_change_writes_nothing(notion, arguments, reply):
    notion.pages[TASK]["properties"]["Recur Interval"]["number"] = 1
    state, results = await notion.run(("notion_update_task", {"id": TASK, **arguments}))
    assert notion.writes == []
    if reply:
        assert reply in json.dumps(results)
    else:
        assert state.status == RunStatus.AWAITING_INPUT


@pytest.mark.parametrize(
    ("call", "title"), [(DELETE_TASK, "secret task"), (DELETE_TRANSACTION, "lunch")], ids=["task", "transaction"]
)
async def test_delete_waits_for_the_approval(notion, call, title):
    state, _ = await notion.run(call, approve=False)
    assert state.status == RunStatus.AWAITING_APPROVAL
    assert title in state.content
    assert notion.writes == []


@pytest.mark.parametrize("call", [DELETE_TASK, DELETE_TRANSACTION], ids=["task", "transaction"])
async def test_approved_delete_moves_the_page_to_the_trash(notion, call):
    _, [result] = await notion.run(call)
    assert notion.writes == [(f"/pages/{call[1]['id']}", {"in_trash": True})]
    assert result["success"]


@pytest.mark.parametrize("due", ["none", "None", ""])
async def test_delete_accepts_a_task_without_a_due_date(notion, due):
    notion.pages[TASK]["properties"]["Due"]["date"] = None
    _, [result] = await notion.run((DELETE_TASK[0], DELETE_TASK[1] | {"due": due}))
    assert result["success"]


@pytest.mark.parametrize(
    ("call", "change"),
    [
        (DELETE_TASK, {"title": "other"}),
        (DELETE_TASK, {"due": None}),
        (DELETE_TASK, {"due": "2027-01-05T10:00:00+08:00"}),
        (DELETE_TRANSACTION, {"title": "dinner"}),
        (DELETE_TRANSACTION, {"date": "2027-01-03"}),
        (DELETE_TRANSACTION, {"amount": 120}),
    ],
)
async def test_delete_refuses_a_value_that_is_not_the_present_one(notion, call, change):
    _, [result] = await notion.run((call[0], call[1] | change))
    assert notion.writes == []
    assert result["error_code"] == "ITEM_DIFFERS"
    assert next(iter(change)) in result["error_message"]


async def test_delete_refuses_a_value_that_the_database_cannot_hold(notion):
    del notion.pages[TRANSACTION]["properties"]["Date"]
    _, [result] = await notion.run(DELETE_TRANSACTION)
    assert notion.writes == []
    assert result["error_code"] == "ITEM_DIFFERS"


@pytest.mark.parametrize(
    "change",
    [
        ("notion_update_task", {"id": TASK, "title": "secret task 2"}),
        ("notion_edit_task_body", {"id": TASK, "append": "three"}),
    ],
    ids=["update", "edit"],
)
async def test_delete_refuses_a_page_that_the_run_changed(notion, change):
    title = notion.pages[TASK]["properties"]["Name"]
    delete = (DELETE_TASK[0], DELETE_TASK[1] | {"title": change[1].get("title", title["title"][0]["plain_text"])})
    _, results = await notion.run(change, delete)
    assert len(notion.writes) == 1
    assert results[1]["error_code"] == "CHANGED_IN_RUN"
    # The next run can delete it.
    assert (await notion.run(delete))[1][0]["success"]


@pytest.mark.parametrize("target", [TRANSACTION, FOREIGN, TRASHED], ids=["other kind", "other principal", "trash"])
@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("notion_get_task", {}),
        ("notion_update_task", {"status": "Done"}),
        ("notion_edit_task_body", {"append": "three"}),
        DELETE_TASK,
    ],
)
async def test_task_tools_refuse_a_page_that_is_no_task_of_the_principal(notion, name, arguments, target):
    _, [result] = await notion.run((name, arguments | {"id": target}))
    assert [(method, path) for method, path, _ in notion.requests if path.startswith("/pages")] == [("GET", f"/pages/{target}")]
    assert result["error_code"] == "ITEM_NOT_FOUND"
    assert result["data"] is None


@pytest.mark.parametrize(("name", "arguments"), [("notion_update_transaction", {"amount": 1}), DELETE_TRANSACTION])
async def test_transaction_tools_refuse_a_task(notion, name, arguments):
    _, [result] = await notion.run((name, arguments | {"id": TASK}))
    assert notion.writes == []
    assert result["error_code"] == "ITEM_NOT_FOUND"


async def test_body_edit_replaces_one_passage(notion):
    edit = ("notion_edit_task_body", {"id": TASK, "old": "two", "new": "2"})
    _, [read, edited] = await notion.run(("notion_get_task", {"id": TASK}), edit)
    assert (read["data"]["body"], read["data"]["incomplete"]) == ("one\n\ntwo", False)
    assert read["data"]["task"]["Name"] == "secret task"
    command = {"type": "update_content", "update_content": {"content_updates": [{"old_str": "two", "new_str": "2"}]}}
    assert notion.writes == [(f"/pages/{TASK}/markdown", {"markdown_version": "v2", **command})]
    assert edited["data"]["fully_applied"]


async def test_body_addition_goes_to_the_end(notion):
    await notion.run(("notion_edit_task_body", {"id": TASK, "append": "three"}))
    command = {"type": "insert_content", "insert_content": {"content": "three", "position": {"type": "end"}}}
    assert notion.writes == [(f"/pages/{TASK}/markdown", {"markdown_version": "v2", **command})]


@pytest.mark.parametrize(
    ("markdown", "truncated"),
    # The cut is inside a character of the first body, and JSON doubles each byte of the second.
    [("a" + "字" * 11000, False), ('"' * 33000, False), ("short", True)],
    ids=["wide", "escaped", "truncated by Notion"],
)
async def test_incomplete_body_is_marked_and_stays_below_the_result_limit(notion, markdown, truncated):
    notion.markdown = {"markdown": markdown, "truncated": truncated}
    _, [result] = await notion.run(("notion_get_task", {"id": TASK}))
    assert result["data"]["incomplete"]
    assert result["data"]["body"]
    assert markdown.startswith(result["data"]["body"])


async def test_refused_and_partial_body_edits_are_reported(notion):
    edit = ("notion_edit_task_body", {"id": TASK, "old": "two", "new": "2"})
    notion.edit = httpx.Response(400, json={"code": "validation_error"})
    _, [refused] = await notion.run(edit)
    assert refused["error_code"] == "EDIT_REFUSED"
    notion.edit = httpx.Response(200, json={"markdown": "", "warnings": [{"type": "unsupported_tag", "message": "ignored"}]})
    _, [partial] = await notion.run(edit)
    assert partial["data"] == {"task_id": TASK, "fully_applied": False, "warnings": ["ignored"]}


@pytest.mark.parametrize(
    ("body", "edit"),
    [
        ("two", {"append": '<synced-block-reference url="u">x</synced-block-reference>'}),
        ("two", {"append": "<Synced_Block_Reference url='u'>x</Synced_Block_Reference>"}),
        ("two", {"old": "two", "new": r'\\<page url="u" />'}),
        ("two", {"append": '<span discussion-urls="u">x</span>'}),
        ("two", {"append": "<database>x</database>"}),
        ("two", {"append": '<callout icon="https://a.invalid/i.png">x</callout>'}),
        ("two", {"append": "![x](https://a.invalid/p.png?d=two)"}),
        ("two", {"append": "[Ann](user://1)"}),
        # The edit only removes the backslash that makes the tag plain text.
        (r'\<page url="u">', {"old": r"\<p", "new": "<p"}),
    ],
    ids=[
        "reference",
        "old spelling",
        "escaped backslash",
        "link in a tag",
        "tag without a link",
        "icon",
        "image",
        "user",
        "completed tag",
    ],
)
async def test_body_edit_refuses_a_tag_that_reaches_outside_the_task(notion, body, edit):
    notion.markdown = {"markdown": body, "truncated": False}
    _, [result] = await notion.run(("notion_edit_task_body", {"id": TASK, **edit}))
    assert notion.writes == []
    assert result["error_code"] == "TAG_REFUSED"


@pytest.mark.parametrize(
    ("body", "old", "error"),
    [
        ("```\n<page>x</page>\n```", "```\n", "CODE_EDIT_REFUSED"),
        # Without the line break, the first mark no longer starts a code block.
        ("one\n```\n<page>x</page>\n```", "one\n", "CODE_EDIT_REFUSED"),
        # The first closing tag is text in code.
        ("<synced-block>\n`</synced-block>`\ntwo\n</synced-block>", "two", "SYNCED_BLOCK"),
        ("<synced-block>\ntwo\n</synced-block>", "<synced-block>\ntwo", "SYNCED_BLOCK"),
        ("two and two", "two", "EDIT_REFUSED"),
    ],
    ids=["code mark", "line before code", "in a synced block", "start of a synced block", "two places"],
)
async def test_body_edit_refuses_an_unsafe_passage(notion, body, old, error):
    notion.markdown = {"markdown": body, "truncated": False}
    _, [result] = await notion.run(("notion_edit_task_body", {"id": TASK, "old": old, "new": "x"}))
    assert notion.writes == []
    assert result["error_code"] == error


@pytest.mark.parametrize(
    ("code", "edit"),
    [
        ("", {"append": r'a < b, x<y, \<page>, [link](https://example.invalid) and <span color="red">red</span>'}),
        ("", {"old": '<mention url="u">Ann</mention> two', "new": '2 <mention url="u">Ann</mention>'}),
        ("\n\n`three`", {"old": "three", "new": "drei"}),
    ],
    ids=["text and format", "kept tag", "words beside code"],
)
async def test_body_edit_takes_harmless_text(notion, code, edit):
    notion.markdown = {"markdown": f'one <mention url="u">Ann</mention> two{code}', "truncated": False}
    await notion.run(("notion_edit_task_body", {"id": TASK, **edit}))
    assert len(notion.writes) == 1


@pytest.mark.parametrize(
    "arguments",
    [
        {"id": "../users", "append": "three"},
        {"id": TASK, "old": "two", "new": "2", "append": "three"},
        {"id": TASK, "old": "two"},
        {"id": TASK, "old": "x" * 2001, "new": ""},
    ],
    ids=["no UUID", "two commands", "half a command", "long passage"],
)
async def test_body_edit_with_invalid_arguments_sends_nothing(notion, arguments):
    state, _ = await notion.run(("notion_edit_task_body", arguments))
    assert state.status == RunStatus.AWAITING_INPUT
    assert notion.requests == []


async def test_body_edit_refuses_a_passage_with_a_file(notion):
    old = "![photo](https://files.invalid/a.png?X-Amz-Expires=3600)"
    _, [result] = await notion.run(("notion_edit_task_body", {"id": TASK, "old": old, "new": "photo"}))
    assert notion.writes == []
    assert result["error_code"] == "FILE_LINK"


@pytest.mark.parametrize(
    ("name", "question", "for_model"),
    [
        ("parking", "找不到這個名稱的項目：parking", "No item has the name: parking"),
        ("food", "有多個項目符合這個名稱：food、Food", "More than one item has this name: food, Food"),
    ],
)
async def test_question_about_a_name_has_the_language_of_its_reader(notion, name, question, for_model):
    notion.pages["double"] = page("double", CATEGORIES, {"Name": text("title", "Food")})
    call = ("notion_update_transaction", {"id": TRANSACTION, "category": {"name": name}})
    state, _ = await notion.run(call, language="zh-TW")
    assert (state.status, state.content) == (RunStatus.AWAITING_INPUT, question)
    assert json.loads(state.messages[-1].content)["error_message"] == for_model


WRITINGS = pytest.mark.parametrize(
    ("title", "name"),
    [
        ("更新README檔案", "更新 README 檔案"),
        ("更新 README 檔案", "更新readme檔案"),
        ("更 新README檔 案", "更新READ ME檔案"),
    ],
    ids=["more spaces", "fewer spaces", "spaces in a word"],
)


@WRITINGS
async def test_relation_name_can_differ_in_spaces(notion, title, name):
    wanted, _ = notion.name_categories(title, "更新README檔案2")
    await notion.run(("notion_update_transaction", {"id": TRANSACTION, "category": name}))
    assert notion.writes == [(f"/pages/{TRANSACTION}", {"properties": {"Category": {"relation": [{"id": wanted}]}}})]


async def test_relation_name_as_written_wins_with_one_request(notion):
    _, wanted = notion.name_categories("更新README檔案", "更新 README 檔案")
    await notion.run(("notion_update_transaction", {"id": TRANSACTION, "category": "更新 README 檔案"}))
    [(_, body)] = notion.writes
    assert body["properties"]["Category"]["relation"] == [{"id": wanted}]
    assert len(notion.queries(CATEGORIES)) == 1


@pytest.mark.parametrize(
    ("titles", "error", "requests"),
    [
        (["讀 書會", "讀書 會"], "RELATION_AMBIGUOUS", 2),
        (["讀書"], "RELATION_NOT_FOUND", 2),
        # The name is in the last answer that Premura reads, or in the first one that it does not read.
        ([f"讀書會{number}" for number in range(299)] + ["讀書 會"], None, 4),
        ([f"讀書會{number}" for number in range(300)] + ["讀書 會"], "RELATION_UNCERTAIN", 4),
        (["讀書 會"] + [f"讀書會{number}" for number in range(300)], "RELATION_UNCERTAIN", 4),
    ],
    ids=["two writings", "no item", "last answer", "not read", "one found, more not read"],
)
async def test_similar_names_are_read_up_to_a_limit(notion, titles, error, requests):
    notion.name_categories(*titles)
    state, _ = await notion.run(("notion_update_transaction", {"id": TRANSACTION, "category": "讀書會"}))
    assert len(notion.queries(CATEGORIES)) == requests
    assert len(notion.writes) == (0 if error else 1)
    if error:
        assert state.status == RunStatus.AWAITING_INPUT
        assert QUESTIONS[error].of("en", name="讀書會", names=titles[:2]) == state.content


@WRITINGS
async def test_search_finds_a_title_with_other_spaces(notion, title, name):
    wanted, _ = notion.name_categories(f"{title}（舊）", "檔案README更新")
    _, [result] = await notion.run(("notion_search", {"query": name}))
    assert [item["id"] for item in result["data"]["results"]] == [wanted]
    assert "incomplete" not in result["data"]


async def test_search_as_written_wins_with_one_request(notion):
    wanted, _ = notion.name_categories("讀書會", "讀書 會")
    _, [result] = await notion.run(("notion_search", {"query": "讀書會", "database": "categories"}))
    assert [item["id"] for item in result["data"]["results"]] == [wanted]
    assert len(notion.queries(CATEGORIES)) == 1


async def test_search_says_when_it_did_not_read_each_title(notion):
    notion.name_categories(*(f"會書讀{number}" for number in range(301)))
    _, [result] = await notion.run(("notion_search", {"query": "讀書會", "database": "categories"}))
    assert result["data"]["results"] == []
    assert result["data"]["incomplete"]


@WRITINGS
async def test_delete_accepts_other_spaces_and_returns_the_real_title(notion, title, name):
    notion.pages[TASK]["properties"]["Name"] = text("title", title)
    _, [result] = await notion.run((DELETE_TASK[0], DELETE_TASK[1] | {"title": name}))
    assert notion.writes == [(f"/pages/{TASK}", {"in_trash": True})]
    assert result["data"]["title"] == title
