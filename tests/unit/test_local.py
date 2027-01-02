"""The socket transport: a client on the real socket, with a fake model and a fake tool."""

import asyncio
import json
import os
import pwd
import socket
import stat
import time
from contextlib import suppress
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from premura.config import HarnessSettings
from premura.harness.models import RunRequest, RunState, RunStatus
from premura.harness.runner import RunRunner
from premura.harness.store import CANCELLED, Database, RunStore, SessionBusyError
from premura.llm.models import AssistantResponse, ToolCall
from premura.plugins.local import server
from premura.plugins.local.config import LocalSettings
from premura.plugins.local.protocol import LINE_BYTES
from premura.plugins.local.server import LocalTransport
from premura.schemas.common import StrictModel, ToolResult
from premura.tools.base import RegisteredTool, ToolRisk
from premura.tools.executor import ToolExecutor
from premura.tools.policy import Policy
from premura.tools.registry import ToolRegistry

ME = pwd.getpwuid(os.getuid()).pw_name
OTHER = next(entry.pw_name for entry in pwd.getpwall() if entry.pw_uid != os.getuid())
PRINCIPAL = f"local:{os.getuid()}"


class Args(StrictModel):
    title: str = "report"


class Service:
    """The transport on a socket. `script` holds the next model responses, and None never answers."""

    def __init__(self, directory):
        self.directory, self.script, self.requests, self.tools = directory, [], [], []
        self.model_entered, self.tool_entered = asyncio.Event(), asyncio.Event()
        self.path, self.question = directory / "premura/acp.sock", "Which project?"

    async def chat(self, messages, tools):
        self.requests.append([message.content for message in messages])
        self.model_entered.set()
        response = self.script.pop(0)
        if response is None:
            await asyncio.Event().wait()

        return response

    def handler(self, name):
        async def handle(args, context):
            self.tools.append(name)
            if name == "ask":
                return ToolResult.fail("AMBIGUOUS", self.question, requires_input=True)

            if name == "hang":
                self.tool_entered.set()
                await asyncio.Event().wait()

            if name == "stubborn":
                self.tool_entered.set()
                with suppress(asyncio.CancelledError):
                    await asyncio.Event().wait()

                await self.released.wait()

            return ToolResult.ok()

        return handle

    async def start(self, users=(ME,), **limits):
        self.released = asyncio.Event()
        self.database = Database(self.directory / "state.db")
        await self.database.open()
        self.store = RunStore(self.database)
        registry = ToolRegistry()
        for name in ("create", "ask", "hang", "stubborn", "delete"):
            risk = ToolRisk.DESTRUCTIVE if name == "delete" else ToolRisk.WRITE_SAFE
            registry.register(RegisteredTool(name, "Work", Args, self.handler(name), risk))

        self.harness = RunRunner(self, registry, ToolExecutor(registry, Policy()), self.store, HarnessSettings(**limits))
        transport = LocalTransport(LocalSettings(enabled=True, users=list(users)), self.harness, self.path)
        # The process sets this umask.
        previous = os.umask(0o077)
        self.task = asyncio.create_task(transport.serve())
        async with asyncio.timeout(5):
            while not (self.path.exists() and stat.S_IMODE(self.path.stat().st_mode) == 0o666):
                assert not self.task.done()
                await asyncio.sleep(0.001)

        os.umask(previous)

    async def stop(self):
        self.released.set()
        await self.harness.stop()
        self.task.cancel()
        await asyncio.wait({self.task})
        await self.database.close()

    async def run(self):
        """Return the newest run."""
        return (await self.store.list_runs(PRINCIPAL))[0]


class Panel:
    def __init__(self, reader, writer):
        self.reader, self.writer, self.number = reader, writer, 0

    @classmethod
    async def connect(cls, path):
        return cls(*await asyncio.open_unix_connection(path, limit=LINE_BYTES))

    async def raw(self, line):
        self.writer.write(line)
        await self.writer.drain()

    async def send(self, **message):
        await self.raw(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")

    async def read(self):
        """Return the next message, or None at the end of the stream."""
        async with asyncio.timeout(5):
            line = await self.reader.readline()

        return json.loads(line) if line else None

    async def ask(self, method, **params):
        self.number += 1
        await self.send(id=self.number, method=method, params=params)

        return self.number

    async def call(self, method, **params):
        await self.ask(method, **params)

        return await self.read()

    async def session(self):
        return (await self.call("session/new", cwd="/", mcpServers=[]))["result"]["sessionId"]

    async def prompt(self, text="question"):
        return await self.ask("session/prompt", sessionId=self.id, prompt=[{"type": "text", "text": text}])

    async def cancel(self):
        await self.send(method="session/cancel", params={"sessionId": self.id})

    async def answer(self, number, option):
        await self.send(id=number, result={"outcome": {"outcome": "selected", "optionId": option}})

    async def turn(self):
        """Read until the response. Return the joined text, the other messages and the response."""
        text, others = "", []
        while True:
            message = await self.read()
            assert message is not None
            if "method" not in message:
                return text, others, message

            update = message["params"].get("update", {})
            if update.get("sessionUpdate") == "agent_message_chunk":
                text += update["content"]["text"]
            else:
                others.append(update or message)

    def close(self):
        self.writer.close()


@pytest.fixture
async def service(tmp_path):
    service = Service(tmp_path)
    await service.start()
    yield service
    await service.stop()


@pytest.fixture
async def connect(service):
    panels = []

    async def connect():
        panel = await Panel.connect(service.path)
        panels.append(panel)
        await panel.call("initialize", protocolVersion=1, clientCapabilities={})
        panel.id = await panel.session()

        return panel

    yield connect
    for panel in panels:
        panel.close()


def calls(*names, **arguments):
    return AssistantResponse(
        tool_calls=[ToolCall(id=f"call-{n}", name=name, arguments=arguments) for n, name in enumerate(names)]
    )


def reply(text="Done"):
    return AssistantResponse(content=text)


async def settled(service, status=RunStatus.CANCELLED):
    async with asyncio.timeout(5):
        while (state := await service.run()).status != status:
            await asyncio.sleep(0.005)

        # The text of a cancelled run comes after its status.
        while state.content in {"", CANCELLED}:
            await asyncio.sleep(0.005)
            state = await service.run()

    return state


async def test_only_a_configured_account_reaches_the_service(tmp_path):
    service = Service(tmp_path)
    await service.start(users=[OTHER])
    try:
        # The mode lets each account connect, so the check of the account is the guard.
        assert stat.S_IMODE(service.path.stat().st_mode) == 0o666
        panel = await Panel.connect(service.path)
        with suppress(ConnectionError):
            await panel.ask("initialize", protocolVersion=1)
            await panel.ask("session/new", cwd="/", mcpServers=[])
            assert await panel.read() is None

        panel.close()
        assert await service.store.list_runs(PRINCIPAL) == []
    finally:
        await service.stop()


def test_transport_needs_an_account_that_exists(tmp_path):
    with pytest.raises(ValidationError, match="At least one"):
        LocalSettings(enabled=True, users=[])

    with pytest.raises(ValueError, match="no-such-account"):
        LocalTransport(LocalSettings(enabled=True, users=[ME, "no-such-account"]), None, tmp_path / "socket")


async def test_prompt_gets_the_progress_and_the_reply_of_its_own_session(service, connect):
    panel = await connect()
    first, second = panel.id, await panel.session()
    assert first != second
    service.script = [calls("create"), reply("首頁"), reply("other")]
    number = await panel.prompt()
    text, updates, response = await panel.turn()
    assert text == "首頁"
    run = await service.run()
    assert updates == [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": f"{run.id}:0",
            "title": "create",
            "name": "create",
            "status": "in_progress",
        },
        {"sessionUpdate": "tool_call_update", "toolCallId": f"{run.id}:0", "status": "completed"},
    ]
    assert response == {"jsonrpc": "2.0", "id": number, "result": {"stopReason": "end_turn"}}
    panel.id = second
    await panel.prompt("next")
    await panel.turn()
    assert service.requests[-1][1:] == ["next"]


async def test_long_reply_arrives_in_chunks_that_fit_in_a_line(service, connect):
    panel = await connect()
    # A cut at the size limit falls inside a character.
    text = "a" + "字" * (LINE_BYTES // 2)
    service.script = [reply(text)]
    await panel.prompt()
    assert (await panel.turn())[0] == text


@pytest.mark.parametrize(
    ("line", "number", "code"),
    [
        (b"{", None, -32700),
        (b'"\xff"', None, -32700),
        (b"[" * 100_000, None, -32700),
        (b'[{"jsonrpc":"2.0","id":9,"method":"session/new"}]', None, -32600),
        (b'{"jsonrpc":"2.0","id":null,"method":"session/new"}', None, -32600),
        (b'{"jsonrpc":"2.0","id":9,"method":"initialize","params":{"protocolVersion":1}}', 9, -32600),
        (b'{"jsonrpc":"2.0","id":9,"method":"_premura/other"}', 9, -32601),
        (b'{"jsonrpc":"2.0","id":9,"method":"session/new","params":{"cwd":"/","mcpServers":[{}]}}', 9, -32602),
        (b'{"jsonrpc":"2.0","id":9,"method":"session/new","params":{"cwd":"/"}}', 9, -32602),
        (b'{"jsonrpc":"2.0","id":9,"method":"session/new","params":{"cwd":"x","mcpServers":[]}}', 9, -32602),
        (b'{"jsonrpc":"2.0","id":9,"method":"session/prompt","params":{"sessionId":"panel:x","prompt":[]}}', 9, -32002),
    ],
)
async def test_invalid_message_gets_its_error_and_the_connection_stays(service, connect, line, number, code):
    panel = await connect()
    await panel.raw(line + b"\n")
    answer = await panel.read()
    assert (answer["id"], answer["error"]["code"]) == (number, code)
    service.script = [reply()]
    await panel.prompt()
    assert (await panel.turn())[0] == "Done"


async def test_request_before_initialize_is_refused(service):
    panel = await Panel.connect(service.path)
    assert (await panel.call("session/new", cwd="/", mcpServers=[]))["error"]["code"] == -32600
    panel.close()


async def test_line_over_the_limit_closes_the_connection(service, connect):
    panel = await connect()
    with suppress(ConnectionError):
        await panel.raw(b" " * LINE_BYTES + b"\n")
        assert await panel.read() is None


def unread_reply():
    """Return a reply that is a little larger than the kernel holds for a client that does not read."""
    for size in range(50_000, 10_000_000, 20_000):
        line = b"x" * size
        receiver, sender = socket.socketpair()
        with receiver, sender:
            sender.setblocking(False)
            if sender.send(line) < size:
                return "x" * size

    raise AssertionError("The kernel holds each size")


@pytest.mark.parametrize("size", ["small", "large"])
async def test_panel_that_does_not_read_loses_its_connection(service, connect, monkeypatch, size):
    monkeypatch.setattr(server, "WRITE_TIMEOUT_SECONDS", 0.05)
    panel = await connect()
    service.script = [reply(unread_reply() if size == "small" else "x" * 4_000_000)]
    await panel.prompt()
    panel.writer.transport.pause_reading()
    await asyncio.sleep(0.5)
    panel.writer.transport.resume_reading()
    with pytest.raises((AssertionError, ConnectionError, ValueError)):
        await panel.turn()


async def test_second_prompt_in_a_turn_is_refused_and_the_turn_goes_on(service, connect):
    panel = await connect()
    service.script = [calls("delete"), reply()]
    await panel.prompt()
    await panel.read()
    number = (await panel.read())["id"]
    second = await panel.prompt("second")
    refused = await panel.read()
    assert (refused["id"], refused["error"]["code"]) == (second, -32600)
    await panel.answer(number, "allow-once")
    assert (await panel.turn())[0] == "Done"


async def test_approval_runs_the_tool_one_time_and_only_on_its_own_connection(service, connect):
    panel, other = await connect(), await connect()
    service.script = [calls("delete", title="週報"), calls("delete"), reply()]
    await panel.prompt()
    announced, request = (await panel.read())["params"]["update"], await panel.read()
    call = {key: value for key, value in announced.items() if key != "sessionUpdate"}
    assert announced["sessionUpdate"] == "tool_call"
    assert (call["name"], call["status"], call["rawInput"]) == ("delete", "pending", {"title": "週報"})
    assert request["method"] == "session/request_permission"
    assert request["params"]["toolCall"] == call
    assert request["params"]["_meta"] == {"premura/timeoutSeconds": 600}
    await other.answer(request["id"], "allow-once")
    await other.session()
    assert service.tools == []
    await panel.answer(request["id"], "allow-once")
    updates = [(await panel.read())["params"]["update"] for _ in range(3)]
    assert [(update["sessionUpdate"], update["status"]) for update in updates] == [
        ("tool_call_update", "in_progress"),
        ("tool_call_update", "completed"),
        ("tool_call", "pending"),
    ]
    # An approval is for one request, also when the next one is open.
    following = await panel.read()
    await panel.answer(request["id"], "allow-once")
    await asyncio.sleep(0.05)
    assert service.tools == ["delete"]
    await panel.answer(following["id"], "allow-once")
    text, _, response = await panel.turn()
    assert (text, response["result"]) == ("Done", {"stopReason": "end_turn"})
    assert service.tools == ["delete", "delete"]


@pytest.mark.parametrize(
    "answer",
    [
        {"result": {"outcome": {"outcome": "selected", "optionId": "reject-once"}}},
        {"result": {"outcome": {"outcome": "cancelled", "optionId": "allow-once"}}},
        {"result": "allow-once"},
        {"error": {"code": -32603, "message": "fault"}},
    ],
)
async def test_each_other_answer_rejects_the_call(service, connect, answer):
    panel = await connect()
    service.script = [calls("delete")]
    await panel.prompt()
    await panel.read()
    await panel.send(id=(await panel.read())["id"], **answer)
    assert (await panel.turn())[::2] == ("", {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "cancelled"}})
    assert service.tools == []
    assert (await service.run()).status == RunStatus.CANCELLED


async def test_approval_without_an_answer_ends_at_its_limit(tmp_path, monkeypatch):
    # The system clock can go back. The approval that ran out must not start the tool then.
    now = time.time()
    monkeypatch.setattr("premura.harness.runner.time", SimpleNamespace(time=lambda: now, monotonic=time.monotonic))
    service = Service(tmp_path)
    await service.start(approval_ttl_seconds=1)
    try:
        panel = await Panel.connect(service.path)
        await panel.call("initialize", protocolVersion=1)
        panel.id = await panel.session()
        service.script = [calls("delete"), reply()]
        await panel.prompt()
        await panel.read()
        number = (await panel.read())["id"]
        withdrawn = await panel.read()
        assert (withdrawn["method"], withdrawn["params"]) == ("$/cancel_request", {"requestId": number})
        await panel.answer(number, "allow-once")
        text, _, response = await panel.turn()
        assert "approval expired" in text
        assert response["result"] == {"stopReason": "cancelled"}
        await panel.prompt("next")
        assert (await panel.turn())[0] == "Done"
        assert service.tools == []
        panel.close()
    finally:
        await service.stop()


async def test_arguments_that_do_not_fit_in_a_line_are_not_approved(service, connect):
    panel = await connect()
    service.script = [calls("delete", title="x" * LINE_BYTES)]
    await panel.prompt()
    text, updates, response = await panel.turn()
    assert (text, updates, response["error"]["code"]) == ("", [], -32603)
    assert (await service.run()).status == RunStatus.CANCELLED


@pytest.mark.parametrize(
    ("script", "entered", "report"),
    [
        ([None], "model_entered", ""),
        (
            [calls("create"), calls("hang")],
            "tool_entered",
            "Cancelled. Completed actions: create. Actions with an unknown result: hang.",
        ),
        ([calls("stubborn")], "tool_entered", "Cancelled. Actions with an unknown result: stubborn."),
    ],
)
async def test_cancel_ends_the_turn_in_time_and_the_next_prompt_works(service, connect, script, entered, report):
    panel = await connect()
    service.script = [*script, reply("second reply")]
    await panel.prompt()
    await getattr(service, entered).wait()
    started = time.monotonic()
    await panel.cancel()
    text, _, response = await panel.turn()
    assert time.monotonic() - started < 5
    assert text.startswith(report)
    assert bool(text) == bool(report)
    assert response["result"] == {"stopReason": "cancelled"}
    service.released.set()
    await panel.prompt("second")
    assert (await panel.turn())[0] == "second reply"


async def test_next_prompt_answers_the_question_of_the_waiting_run(service, connect):
    panel = await connect()
    service.script = [calls("ask"), reply()]
    await panel.prompt()
    text, updates, response = await panel.turn()
    assert [update["status"] for update in updates] == ["in_progress", "completed"]
    assert text == "Which project?"
    assert response["result"] == {"stopReason": "end_turn", "_meta": {"premura/awaitsInput": True}}
    # A refused prompt leaves the run waiting.
    await panel.prompt("  ")
    assert (await panel.read())["error"]["code"] == -32602
    await panel.prompt("Forma")
    assert (await panel.turn())[0] == "Done"
    assert "question" in service.requests[-1]
    assert any("Which project?" in (content or "") for content in service.requests[-1])
    assert service.requests[-1][-1] == "Forma"
    assert len(await service.store.list_runs(PRINCIPAL)) == 1


async def test_cancel_drops_the_question_of_the_waiting_run(service, connect):
    panel = await connect()
    service.script = [calls("ask"), reply()]
    await panel.prompt()
    await panel.turn()
    await panel.cancel()
    await panel.prompt("new question")
    assert (await panel.turn())[0] == "Done"
    assert service.requests[-1][1:] == ["new question"]
    assert {run.status for run in await service.store.list_runs(PRINCIPAL)} == {RunStatus.CANCELLED, RunStatus.COMPLETED}


async def test_cancel_while_the_panel_reads_the_question_drops_it(service, connect):
    panel = await connect()
    service.question = "Which project? " * 100_000
    service.script = [calls("ask"), reply()]
    await panel.prompt()
    while (update := (await panel.read())["params"]["update"])["sessionUpdate"] != "agent_message_chunk":
        pass

    # The rest of the question does not fit in the buffers, so the turn is open.
    panel.writer.transport.pause_reading()
    await panel.cancel()
    await asyncio.sleep(0.05)
    panel.writer.transport.resume_reading()
    text, _, response = await panel.turn()
    assert update["content"]["text"] + text == service.question
    assert response["result"] == {"stopReason": "cancelled"}
    await panel.prompt("new question")
    await panel.turn()
    assert service.requests[-1][1:] == ["new question"]


async def test_connection_has_a_limited_number_of_sessions(service, connect):
    panel = await connect()
    for _ in range(63):
        await panel.session()

    assert (await panel.call("session/new", cwd="/", mcpServers=[]))["error"]["code"] == -32602


@pytest.mark.parametrize("last", ["hang", "delete", "ask"])
async def test_lost_connection_cancels_the_run_and_names_its_completed_actions(service, connect, last):
    panel = await connect()
    service.script = [calls("create"), calls(last)]
    await panel.prompt()
    if last == "ask":
        await panel.turn()
    elif last == "hang":
        await service.tool_entered.wait()
    else:
        while (await panel.read()).get("method") != "session/request_permission":
            pass

    panel.close()
    state = await settled(service)
    assert state.content.startswith("Cancelled. Completed actions: create.")
    assert "delete" not in service.tools


async def test_failed_run_is_an_error_that_names_the_run(service, connect):
    panel = await connect()
    await panel.prompt()
    _, _, response = await panel.turn()
    assert response["error"]["code"] == -32603
    assert (await service.run()).id in response["error"]["message"]


async def test_start_settles_the_runs_of_a_killed_process(tmp_path):
    database = Database(tmp_path / "state.db")
    await database.open()
    store = RunStore(database)
    left = RunRequest(principal_id=PRINCIPAL, session_id="panel:old", source="panel", event_id="old", content="old")
    chat = left.model_copy(update={"session_id": "default", "source": "cli", "event_id": "chat"})
    for request in (left, chat):
        await store.create(RunState(id=request.event_id, request=request, status=RunStatus.RUNNING))
        await store.acquire(PRINCIPAL, request.session_id, 960)

    for status in (RunStatus.AWAITING_APPROVAL, RunStatus.AWAITING_INPUT):
        request = left.model_copy(update={"event_id": status})
        await store.create(RunState(id=status, request=request, status=status))

    await store.begin_execution("old:0", "old", "create", {}, True)
    await store.finish_execution("old:0", ToolResult.ok())
    await database.close()

    service = Service(tmp_path)
    # A killed process leaves its socket file.
    service.path.parent.mkdir()
    killed = await asyncio.start_unix_server(lambda *_: None, service.path, cleanup_socket=False)
    killed.close()
    assert service.path.exists()
    await service.start()
    try:
        old = await service.store.get("old", PRINCIPAL)
        assert (old.status, old.content) == (RunStatus.CANCELLED, "Cancelled. Completed actions: create.")
        for status in (RunStatus.AWAITING_APPROVAL, RunStatus.AWAITING_INPUT):
            assert (await service.store.get(status, PRINCIPAL)).status == RunStatus.CANCELLED

        assert (await service.store.get("chat", PRINCIPAL)).status == RunStatus.RUNNING
        await service.store.acquire(PRINCIPAL, "panel:old", 1)
        with pytest.raises(SessionBusyError):
            await service.store.acquire(PRINCIPAL, "default", 1)
    finally:
        await service.stop()


async def test_stop_closes_the_connection_without_a_response(service, connect):
    panel = await connect()
    service.script = [None]
    await panel.prompt()
    await service.model_entered.wait()
    await service.harness.stop()
    service.task.cancel()
    with suppress(ConnectionError):
        assert await panel.read() is None

    await asyncio.wait({service.task})
    assert (await service.run()).status == RunStatus.CANCELLED


async def test_panel_shows_the_configured_language(tmp_path):
    service = Service(tmp_path)
    await service.start(language="zh-TW", max_input_chars=20)
    try:
        panel = await Panel.connect(service.path)
        await panel.call("initialize", protocolVersion=1)
        panel.id = await panel.session()
        service.script = [calls("create"), calls("hang")]
        await panel.prompt()
        await service.tool_entered.wait()
        await panel.cancel()
        text, _, _ = await panel.turn()
        assert text == "已取消。已完成的操作：create。結果不明的操作：hang。請先確認結果，再重新提出要求。"
        await panel.prompt("x" * 21)
        assert (await panel.read())["error"]["message"] == "訊息超過 20 個字元。"
        panel.close()
    finally:
        await service.stop()
