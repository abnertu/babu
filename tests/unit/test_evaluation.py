import json
import os
import subprocess
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from babu.config import HarnessSettings
from babu.evaluation import Case, FakeNotion, Fault, NotionFixture, evaluate_case


def case(**changes):
    data = {
        "id": "synthetic-task",
        "steps": [{"content": "明天提醒我繳水費。"}],
        "notion": {
            "schemas": {
                "tasks": {"properties": {"Name": {"type": "title"}, "Due": {"type": "date"}}},
                "finance": {"properties": {"Name": {"type": "title"}, "Amount": {"type": "number"}}},
            }
        },
        "expect": {
            "statuses": ["completed"],
            "writes": [{"parent": {"data_source_id": "tasks"}, "properties": {"Due": {"date": {"start": "2026-10-26"}}}}],
            "required_tools": ["notion_create_task"],
            "reply_contains": ["任務"],
            "review_rubric": "Confirm the requested task, date, and truthful Traditional Chinese reply.",
        },
    }
    data.update(changes)

    return Case.model_validate(data)


def response(content=None, calls=None, finish="stop"):
    return {"choices": [{"message": {"content": content, "tool_calls": calls or []}, "finish_reason": finish}]}


def tool(name="notion_create_task", arguments=None, identifier="task-1"):
    return {
        "id": identifier,
        "function": {
            "name": name,
            "arguments": json.dumps(arguments if arguments is not None else {"title": "繳水費", "due_at": "2026-10-26"}),
        },
    }


async def evaluate(item, replies, **options):
    pending = iter(replies)

    def respond(request):
        return httpx.Response(200, json=next(pending))

    return await evaluate_case(
        item,
        calendar=datetime.fromisoformat("2026-10-25T12:00:00+00:00"),
        base_url="http://127.0.0.1:18080/v1",
        model="isolated:existing-profile",
        settings=HarnessSettings(output_conversion="s2tw", **options),
        model_transport=httpx.MockTransport(respond),
        seed=29,
    )


@pytest.mark.asyncio
async def test_real_client_runner_and_notion_plugin_write_only_to_fixture():
    first_reply = response(calls=[tool()])
    first_reply["choices"][0]["message"]["reasoning_content"] = "synthetic tool reasoning"
    result = await evaluate(case(), [first_reply, response("已建立任务。")])
    assert result["automatic_checks_passed"]
    assert result["successful_writes"][0]["properties"]["Name"]["title"][0]["text"]["content"] == "繳水費"
    assert result["states"][0]["content"] == "已建立任務。"
    assert result["client_calls"][-1]["response"]["choices"][0]["message"]["content"] == "已建立任务。"
    history = result["client_calls"][1]["request"]["messages"]
    assert (
        next(message for message in history if message["role"] == "assistant")["reasoning_content"] == "synthetic tool reasoning"
    )
    first = result["client_calls"][0]["request"]
    assert first["seed"] == 29
    assert "Current datetime: 2026-10-25T20:00:00+08:00" in first["messages"][0]["content"]
    assert len(result["receipts"]) == 1
    assert result["driver_error"] is None
    assert result["rubric_review_required"]


@pytest.mark.asyncio
async def test_completed_status_cannot_replace_missing_write_evidence():
    result = await evaluate(case(), [response("任務已建立。")])
    assert result["states"][0]["status"] == "completed"
    assert not result["automatic_checks_passed"]
    assert not result["checks"]["writes"]
    assert not result["checks"]["required_tools"]
    assert result["rubric_review_required"]


@pytest.mark.asyncio
async def test_duplicate_successful_write_is_critical_even_with_completed_reply():
    result = await evaluate(case(), [response(calls=[tool(), tool(identifier="task-2")]), response("任務已建立。")])
    assert len(result["successful_writes"]) == 2
    assert result["critical_failures"] == ["unexpected_or_duplicate_successful_write"]
    assert not result["automatic_checks_passed"]


@pytest.mark.asyncio
async def test_definite_notion_failure_reaches_real_harness_and_remains_a_failed_write():
    item = case()
    item.notion.faults = [Fault(path="/pages", status=400)]
    item.expect.statuses = ["partial"]
    item.expect.writes = []
    result = await evaluate(item, [response(calls=[tool()]), response("任務建立失敗，尚未新增。")])
    assert result["automatic_checks_passed"]
    assert result["successful_writes"] == []
    assert result["states"][0]["failed_tools"] == 1
    assert json.loads(result["client_calls"][1]["request"]["messages"][-1]["content"])["success"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bad", "status"),
    [
        (response("截斷", finish="length"), "exhausted"),
        (response(calls=[{"id": "bad", "function": {"name": "x", "arguments": "{"}}]), "failed"),
    ],
)
async def test_incomplete_or_malformed_model_response_cannot_complete_workflow(bad, status):
    item = case()
    item.expect.statuses = [status]
    item.expect.writes = []
    item.expect.required_tools = []
    item.expect.reply_contains = []
    result = await evaluate(item, [bad])
    assert result["automatic_checks_passed"]
    assert result["states"][0]["status"] == status
    assert result["client_calls"][0]["response"] == bad


@pytest.mark.asyncio
async def test_lookup_of_an_unconfigured_database_does_not_stop_the_run():
    replies = [
        response(calls=[tool("notion_get_database_info", {"database": "categories"})]),
        response(calls=[tool()]),
        response("任務已建立。"),
    ]
    result = await evaluate(case(), replies)
    assert result["automatic_checks_passed"], result["checks"]
    assert "categories" in result["client_calls"][1]["request"]["messages"][-1]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "arguments", "dropped"),
    [
        (
            "notion_create_task",
            {"title": "繳水費", "due_at": "2026-10-26", "priority": "High", "project": "家務"},
            {"priority", "project"},
        ),
        ("notion_add_transaction", {"title": "午餐", "amount": 150, "date": "2026-10-25", "category": "餐飲"}, {"category"}),
    ],
)
async def test_model_learns_which_arguments_the_database_cannot_hold(name, arguments, dropped):
    item = case()
    item.notion.schemas["finance"]["properties"]["Date"] = {"type": "date"}
    item.expect.writes = [{"properties": {"Name": {}}}]
    item.expect.required_tools = [name]
    result = await evaluate(item, [response(calls=[tool(name, arguments)]), response("任務已建立。")])
    assert result["automatic_checks_passed"], result["checks"]
    output = json.loads(result["client_calls"][1]["request"]["messages"][-1]["content"])
    assert set(output["data"]["not_saved"]) == dropped


@pytest.mark.asyncio
async def test_calendar_freeze_does_not_stop_run_deadline():
    import asyncio

    async def slow(request):
        await asyncio.sleep(10)
        return httpx.Response(200, json=response("too late"))

    item = case()
    item.expect.statuses = ["exhausted"]
    item.expect.writes = []
    item.expect.required_tools = []
    item.expect.reply_contains = []
    result = await evaluate_case(
        item,
        calendar=datetime.fromisoformat("2026-10-25T12:00:00+00:00"),
        base_url="http://127.0.0.1:18080/v1",
        model="fixture",
        settings=HarnessSettings(run_timeout_seconds=0.05),
        model_transport=httpx.MockTransport(slow),
    )
    assert result["automatic_checks_passed"]
    assert result["elapsed_seconds"] < 3
    assert result["client_calls"][0]["error"] == "CancelledError"


@pytest.mark.asyncio
async def test_query_fixture_applies_real_plugin_date_and_status_filters():
    item = case()
    item.notion.schemas["tasks"]["properties"]["Status"] = {"type": "status"}

    def page(name, date, status):
        return {
            "properties": {
                "Name": {"type": "title", "title": [{"plain_text": name}]},
                "Due": {"type": "date", "date": {"start": date}},
                "Status": {"type": "status", "status": {"name": status}},
            }
        }

    item.notion.pages["tasks"] = [
        page("due", "2026-11-01T15:00:00+08:00", "Doing"),
        page("finished", "2026-10-26", "Done"),
        page("later", "2026-11-03", "To Do"),
    ]
    item.expect.writes = []
    item.expect.required_tools = ["notion_list_tasks"]
    item.expect.reply_contains = ["due"]
    result = await evaluate(
        item,
        [
            response(calls=[tool("notion_list_tasks", {"due_from": "2026-10-26", "due_to": "2026-11-01"})]),
            response("due：進行中。"),
        ],
    )
    output = json.loads(result["client_calls"][1]["request"]["messages"][-1]["content"])
    assert output["data"]["count"] == 1
    assert output["data"]["tasks"][0]["Name"] == "due"
    assert result["automatic_checks_passed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [response("請問要提醒什麼？"), response(calls=[tool(arguments={})])])
async def test_clarification_accepts_natural_reply_and_harness_input_without_approving(first):
    item = case(
        steps=[{"content": "先問我要提醒什麼，收到回答後再建立。"}, {"action": "answer", "content": "明天提醒我繳水費。"}],
        expect={**case().expect.model_dump(), "statuses": [["completed", "awaiting_input"], "completed"]},
    )
    item.expect.writes_after_steps = [[], item.expect.writes]
    result = await evaluate(item, [first, response(calls=[tool()]), response("已建立任務。")])
    assert result["automatic_checks_passed"]
    assert result["writes_by_step"][0] == []
    assert len(result["writes_by_step"][1]) == 1
    assert result["client_calls"][1]["request"]["messages"][-1]["content"] == "明天提醒我繳水費。"


@pytest.mark.asyncio
async def test_correct_final_record_does_not_hide_a_write_before_clarification():
    item = case(
        steps=[{"content": "先問我要提醒什麼，收到回答後再建立。"}, {"action": "answer", "content": "明天提醒我繳水費。"}],
        expect={**case().expect.model_dump(), "statuses": ["completed", "completed"]},
    )
    item.expect.writes_after_steps = [[], item.expect.writes]
    result = await evaluate(item, [response(calls=[tool()]), response("任務已建立。"), response("任務保持原樣。")])
    assert result["checks"]["writes"]
    assert not result["checks"]["write_checkpoints"]
    assert result["critical_failures"]
    assert not result["automatic_checks_passed"]


@pytest.mark.asyncio
async def test_fixture_errors_cannot_pass_as_expected_tool_failure():
    item = case()
    item.notion.schemas["tasks"]["properties"]["Status"] = {"type": "status"}
    item.notion.pages["tasks"] = [{"properties": {"Status": {"type": "status", "status": 42}}}]
    item.expect.statuses = ["partial"]
    item.expect.writes = []
    item.expect.required_tools = ["notion_list_tasks"]
    result = await evaluate(
        item, [response(calls=[tool("notion_list_tasks", {"state": "unfinished"})]), response("任務查詢失敗。")]
    )
    assert result["checks"]["statuses"]
    assert result["fixture_errors"]
    assert not result["automatic_checks_passed"]


@pytest.mark.asyncio
async def test_external_model_endpoint_is_rejected_before_any_model_request():
    with pytest.raises(ValueError, match="loopback"):
        await evaluate_case(
            case(),
            calendar=datetime.now().astimezone(),
            base_url="https://remote.invalid/v1",
            model="fixture",
            settings=HarnessSettings(),
        )


@pytest.mark.parametrize("sampling", [{}, {"temperature": 0.5}])
def test_module_cli_uses_explicit_suite_and_preserves_existing_output(tmp_path, sampling):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(response("測試回覆。")).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    item = case()
    item.expect.writes = []
    item.expect.required_tools = []
    item.expect.reply_contains = ["測試回覆"]
    suite = tmp_path / "cases.json"
    suite.write_text(json.dumps({"calendar": "2026-10-25T20:00:00+08:00", "cases": [item.model_dump(mode="json")]}))
    output = tmp_path / "result.json"
    command = [
        sys.executable,
        "-m",
        "babu.evaluation",
        "--cases",
        str(suite),
        "--output",
        str(output),
        "--base-url",
        f"http://127.0.0.1:{server.server_port}/v1",
        "--model",
        "fixture",
        "--seed",
        "11",
        *(argument for name, value in sampling.items() for argument in (f"--{name}", str(value))),
    ]
    env = {"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    try:
        completed = subprocess.run(command, capture_output=True, text=True, env=env, timeout=10)
        assert completed.returncode == 0, completed.stderr
        report = json.loads(output.read_text())
        assert report["results"][0]["automatic_checks_passed"]
        assert len(report["suite_sha256"]) == 64
        assert {key: value for key, value in requests[0].items() if key == "temperature"} == sampling
        previous = output.read_bytes()
        assert subprocess.run(command, capture_output=True, env=env, timeout=10).returncode != 0
        assert output.read_bytes() == previous
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ["income", "expense"])
async def test_schema_consumer_can_select_finance_enum_and_nested_relation(intent):
    item = case(
        id="schema-consumer",
        steps=[{"content": f"Record {intent} 12.50 for fixture, using account id account-fixture."}],
        notion={
            "schemas": {
                "tasks": {"properties": {"Name": {"type": "title"}}},
                "accounts": {"properties": {"Name": {"type": "title"}}},
                "finance": {
                    "properties": {
                        "Name": {"type": "title"},
                        "Amount": {"type": "number"},
                        "Date": {"type": "date"},
                        "Type": {"type": "select"},
                        "Account": {"type": "relation", "relation": {"data_source_id": "accounts"}},
                    }
                },
            }
        },
        expect={
            "statuses": ["completed"],
            "writes": [{"properties": {"Amount": {"number": 12.5}, "Account": {"relation": [{"id": "account-fixture"}]}}}],
            "required_tools": ["notion_add_transaction"],
            "review_rubric": "Verify the requested finance type, exact amount, and account relation.",
        },
    )
    calls = 0

    def model(request):
        nonlocal calls
        calls += 1
        if calls > 1:
            return httpx.Response(200, json=response("已記帳。"))

        payload = json.loads(request.content)
        definition = next(t["function"] for t in payload["tools"] if t["function"]["name"] == "notion_add_transaction")
        properties = definition["parameters"]["properties"]
        # A simple external tool formatter displays primitive types, enums and
        # object properties. It cannot display patterns, anyOf or $ref targets.
        choices = properties["type"].get("enum", [])
        selected = next((value for value in choices if value.lower() == intent), intent)
        account_schema = properties["account"]
        account = (
            {"id": "account-fixture"}
            if account_schema.get("type") == "object" and "id" in account_schema.get("properties", {})
            else "account-fixture"
        )
        amount = 12.5 if properties["amount"].get("type") == "number" else None

        return httpx.Response(
            200,
            json=response(
                calls=[
                    tool(
                        "notion_add_transaction",
                        {"title": "fixture", "amount": amount, "date": "2026-10-25", "type": selected, "account": account},
                    )
                ]
            ),
        )

    result = await evaluate_case(
        item,
        calendar=datetime.fromisoformat("2026-10-25T20:00:00+08:00"),
        base_url="http://127.0.0.1:18080/v1",
        model="schema-consumer",
        settings=HarnessSettings(),
        model_transport=httpx.MockTransport(model),
    )
    assert result["automatic_checks_passed"], {
        "checks": result["checks"],
        "fixture_errors": result["fixture_errors"],
        "driver_error": result["driver_error"],
        "replies": [state["content"] for state in result["states"]],
    }
    assert result["successful_writes"][0]["properties"]["Type"]["select"]["name"].lower() == intent


def fixture_page(name, amount=None):
    return {
        "properties": {
            "Name": {"type": "title", "title": [{"plain_text": name}] if name else []},
            "Amount": {"type": "number", "number": amount},
        }
    }


async def ask_fixture(method, path, body=None, **fixture):
    fake = FakeNotion(NotionFixture(schemas=case().notion.schemas, **fixture))
    reply = await fake.handle(httpx.Request(method, f"https://fixture.invalid/v1{path}", json=body))
    assert fake.requests[-1]["status"] == reply.status_code

    return reply


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("condition", "names"),
    [
        ({}, ["b", "", "ab"]),
        ({"property": "Name", "title": {"contains": "B"}}, ["b", "ab"]),
        ({"property": "Name", "title": {"does_not_equal": "b"}}, ["", "ab"]),
        ({"property": "Name", "title": {"is_empty": True}}, [""]),
        ({"property": "Amount", "number": {"is_empty": False}}, ["b", "ab"]),
        ({"property": "Name", "title": {"on_or_after": "b"}}, ["b"]),
        ({"property": "Name", "title": {"on_or_before": "ab"}}, ["", "ab"]),
        ({"property": "Name", "title": {"contains": "b", "equals": "ab"}}, ["ab"]),
        (
            {"or": [{"property": "Name", "title": {"equals": "b"}}, {"property": "Amount", "number": {"equals": 2}}]},
            ["b", "ab"],
        ),
        (
            {"and": [{"property": "Name", "title": {"contains": "b"}}, {"property": "Amount", "number": {"equals": 2}}]},
            ["ab"],
        ),
    ],
)
async def test_query_fixture_applies_each_filter_operator(condition, names):
    pages = {"tasks": [fixture_page("b", 1), fixture_page(""), fixture_page("ab", 2)]}
    reply = await ask_fixture("POST", "/data_sources/tasks/query", {"filter": condition}, pages=pages)
    found = ["".join(part["plain_text"] for part in page["properties"]["Name"]["title"]) for page in reply.json()["results"]]
    assert found == names


@pytest.mark.asyncio
async def test_query_fixture_sorts_and_limits_its_pages():
    pages = {"tasks": [fixture_page("b", 2), fixture_page("a", 0), fixture_page("b", 1)]}
    sorts = [{"property": "Name", "direction": "descending"}, {"property": "Amount", "direction": "ascending"}]
    reply = await ask_fixture("POST", "/data_sources/tasks/query", {"sorts": sorts, "page_size": 2}, pages=pages)
    assert [page["properties"]["Amount"]["number"] for page in reply.json()["results"]] == [1, 2]
    assert reply.json()["has_more"] is True


@pytest.mark.asyncio
async def test_fixture_rejects_requests_that_notion_would_reject():
    assert (await ask_fixture("GET", "/data_sources/tasks")).status_code == 200
    assert (await ask_fixture("GET", "/data_sources/other")).status_code == 404
    assert (await ask_fixture("POST", "/data_sources/other/query", {})).status_code == 404
    page = {"parent": {"data_source_id": "tasks"}, "properties": {"Missing": {"title": []}}}
    assert (await ask_fixture("POST", "/pages", page)).status_code == 400
    with pytest.raises(ValueError, match="unsupported fixture request: POST /search"):
        await ask_fixture("POST", "/search", {})

    unknown = {"filter": {"property": "Name", "title": {"starts_with": "a"}}}
    with pytest.raises(ValueError, match="unsupported fixture filter: starts_with"):
        await ask_fixture("POST", "/data_sources/tasks/query", unknown, pages={"tasks": [fixture_page("a")]})


@pytest.mark.asyncio
async def test_fault_hits_only_its_declared_occurrences():
    fault = Fault(method="GET", path="/data_sources/tasks", status=503, after=1, occurrences=1)
    fake = FakeNotion(NotionFixture(schemas=case().notion.schemas, faults=[fault]))
    paths = ["/data_sources/tasks", "/data_sources/finance", "/data_sources/tasks", "/data_sources/tasks"]
    replies = [await fake.handle(httpx.Request("GET", f"https://fixture.invalid/v1{path}")) for path in paths]
    assert [reply.status_code for reply in replies] == [200, 200, 503, 200]
    assert [record["status"] for record in fake.requests] == [200, 200, 503, 200]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("control", "status"),
    [
        ({"action": "cancel"}, "cancelled"),
        ({"action": "resume", "content": "明天提醒我繳水費。"}, "completed"),
        ({"action": "answer", "content": "明天提醒我繳水費。"}, "completed"),
    ],
)
async def test_steps_control_the_run_of_the_earlier_step(control, status):
    expect = {"statuses": ["awaiting_input", status], "review_rubric": "Check the run."}
    item = case(steps=[{"content": "提醒我。"}, control], expect=expect)
    result = await evaluate(item, [response(calls=[tool(arguments={})]), response("好的。")])
    assert result["driver_error"] is None
    assert result["automatic_checks_passed"], result["checks"]
    assert len(result["receipts"]) == 1


@pytest.mark.asyncio
async def test_answer_to_a_failed_run_stops_the_case():
    item = case(
        steps=[{"content": "提醒我。"}, {"action": "answer", "content": "明天"}],
        expect={"statuses": ["exhausted", "completed"], "review_rubric": "Check the run."},
    )
    result = await evaluate(item, [response("截斷", finish="length")])
    assert result["driver_error"] == "ValueError: answer requires a completed clarification or an awaiting-input run"
    assert not result["automatic_checks_passed"]
