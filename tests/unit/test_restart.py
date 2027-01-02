"""The Discord service on a real store: its commands, and what it continues and sends after a stop."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from premura.config import HarnessSettings
from premura.harness.models import RunRequest, RunState, RunStatus
from premura.harness.runner import RunRunner
from premura.harness.store import Database, RunStore
from premura.llm.models import AssistantResponse, Message, ToolCall
from premura.plugins.discord.bot import DiscordPlugin
from premura.plugins.discord.config import DiscordSettings
from premura.schemas.common import StrictModel, ToolResult
from premura.tools.base import RegisteredTool, ToolRisk
from premura.tools.executor import ToolExecutor
from premura.tools.policy import Policy
from premura.tools.registry import ToolRegistry

REPEAT = "Sent again after a restart. It can be a repeat."


class Args(StrictModel):
    pass


class Channel:
    def __init__(self):
        self.sent, self.edited, self.deleted, self.failing = [], [], [], False

    async def send(self, content):
        if self.failing:
            raise OSError("unavailable")

        self.sent.append(content)

        async def edit(content):
            self.edited.append(content)

        async def delete():
            self.deleted.append(content)

        return SimpleNamespace(edit=edit, delete=delete)


class Service:
    """The processes that serve one file after each other. Each start builds new objects."""

    def __init__(self, path, risk=ToolRisk.READ):
        self.path, self.risk, self.channel = path, risk, Channel()
        self.model_calls, self.tool_calls, self.tool = [], 0, self.succeed
        self.found, self.fetched, self.language = True, False, "en"

    async def succeed(self):
        return ToolResult.ok()

    async def chat(self, messages, tools):
        """Call the tool one time in each run, then reply."""
        question = messages[-1].content
        self.model_calls.append(question)
        if messages[-1].role == "user":
            return AssistantResponse(tool_calls=[ToolCall(id="call", name="task", arguments={})])

        return AssistantResponse(content="reply to " + next(m.content for m in reversed(messages) if m.role == "user"))

    async def handler(self, args, context):
        self.tool_calls += 1

        return await self.tool()

    async def start(self):
        self.database = Database(self.path)
        await self.database.open()
        registry = ToolRegistry()
        registry.register(RegisteredTool("task", "Work", Args, self.handler, self.risk))
        self.store = RunStore(self.database)
        await self.store.clear_leases("discord:")
        settings = HarnessSettings(language=self.language)
        self.harness = RunRunner(self, registry, ToolExecutor(registry, Policy()), self.store, settings)
        self.connect()

    def connect(self):
        """Make a new client of Discord in this process."""
        self.plugin = DiscordPlugin(DiscordSettings(guild_id=3, channel_id=2, owner_user_ids=[1, 4]), self.harness)
        self.plugin.get_channel = lambda channel: self.channel if channel == 2 and self.found else None
        self.plugin.fetch_channel = self.fetch_channel

    async def fetch_channel(self, channel):
        if channel != 2 or not self.fetched:
            raise OSError("unavailable")

        return self.channel

    async def stop(self):
        await self.plugin.close()
        await self.database.close()

    async def restart(self):
        """Start again, get the ready event of Discord and return the new messages."""
        await self.stop()
        await self.start()
        self.channel.sent = []
        await self.plugin.on_ready()

        return self.channel.sent

    async def interrupted(self, content="question", user=1, channel=2):
        """Leave a run in the state of a process that ended inside its tool."""

        async def end():
            raise asyncio.CancelledError

        self.tool = end
        with pytest.raises(asyncio.CancelledError):
            await self.harness.start(request(content, user, channel))

        self.tool, self.model_calls, self.tool_calls = self.succeed, [], 0

        return (await self.store.by_event("discord", content, f"discord:{user}")).id

    async def age(self, run_id, seconds):
        await self.database.execute("UPDATE runs SET updated_at = updated_at - ? WHERE id = ?", seconds, run_id)


def request(content="question", user=1, channel=2):
    return RunRequest(
        principal_id=f"discord:{user}", session_id=f"3:{channel}", source="discord", event_id=content, content=content
    )


@pytest.fixture
async def service(tmp_path):
    service = Service(tmp_path / "state.db")
    await service.start()
    yield service
    await service.stop()


async def test_start_continues_the_interrupted_run_of_each_owner(service):
    await service.interrupted("first")
    await service.interrupted("second", user=4)
    assert await service.restart() == ["reply to first", "reply to second"]
    assert await service.restart() == []


async def test_start_reports_an_interrupted_write_and_does_not_repeat_it(service):
    service.risk = ToolRisk.WRITE_SAFE
    await service.stop()
    await service.start()
    run_id = await service.interrupted()
    (text,) = await service.restart()
    assert "outcome is unknown" in text
    assert run_id in text
    assert (await service.store.get(run_id, "discord:1")).status == RunStatus.OUTCOME_UNKNOWN
    assert service.tool_calls == 0


@pytest.mark.parametrize(
    ("place", "age", "messages"),
    [({"channel": 9}, 0, 0), ({"user": 9}, 0, 0), ({}, HarnessSettings().run_timeout_seconds + 1, 1)],
)
async def test_start_leaves_a_run_outside_the_limits_for_a_manual_resume(service, place, age, messages):
    run_id = await service.interrupted(**place)
    await service.age(run_id, age)
    sent = await service.restart()
    assert len(sent) == messages
    assert all(f"!premura resume {run_id}" in text for text in sent)
    assert service.model_calls == []
    result = await service.harness.resume(run_id, f"discord:{place.get('user', 1)}")
    assert result.status == RunStatus.COMPLETED


@pytest.mark.parametrize("error", [SystemExit, OSError])
async def test_start_tries_a_run_one_time_and_still_serves_the_others(service, monkeypatch, error):
    bad = await service.interrupted("bad")
    attempts, event = [], RunStore.event

    async def end_the_process():
        attempts.append(bad)
        raise SystemExit

    async def full_disk(self, run_id, kind, data=None):
        if run_id == bad and kind == "RunResumed":
            attempts.append(bad)
            raise OSError

        return await event(self, run_id, kind, data)

    if error is OSError:
        monkeypatch.setattr(RunStore, "event", full_disk)

    sent = []
    for content in ("second", "third"):
        await service.interrupted(content, user=4)
        if error is SystemExit and not attempts:
            service.tool = end_the_process

        try:
            sent += await service.restart()
        except SystemExit:
            sent += service.channel.sent

        service.tool = service.succeed

    sent += await service.restart()
    assert attempts == [bad]
    assert sorted(text for text in sent if bad not in text) == ["reply to second", "reply to third"]
    (skipped,) = [text for text in sent if bad in text]
    assert f"!premura resume {bad}" in skipped

    monkeypatch.undo()
    assert (await service.harness.resume(bad, "discord:1")).status == RunStatus.COMPLETED


@pytest.mark.parametrize(("runs", "messages"), [(2, 2), (3, 3), (5, 1)])
async def test_start_names_each_skipped_run(service, runs, messages):
    ids = [await service.interrupted(f"question {number}") for number in range(runs)]
    for run_id in ids:
        await service.age(run_id, 10_000)

    sent = await service.restart()
    assert len(sent) == messages
    assert all(any(run_id in text for text in sent) for run_id in ids)
    assert await service.restart() == []


@pytest.mark.parametrize(
    "status", [RunStatus.COMPLETED, RunStatus.AWAITING_INPUT, RunStatus.AWAITING_APPROVAL, RunStatus.OUTCOME_UNKNOWN]
)
async def test_start_sends_a_result_that_nobody_got_one_time(service, status):
    await service.store.create(RunState(id="lost", request=request(), status=status, content="Saved text"))
    await service.store.create(RunState(id="other", request=request("other", channel=9), status=status, content="Other text"))
    await service.age("lost", 10_000)
    (text,) = await service.restart()
    assert text.startswith(REPEAT + "\n")
    assert "Saved text" in text
    # Discord sends a ready event for each new session of the gateway.
    await service.plugin.on_ready()
    assert len(service.channel.sent) == 1
    assert await service.restart() == []


async def test_failed_send_is_repeated_at_the_next_start(service):
    await service.store.create(RunState(id="lost", request=request(), status=RunStatus.COMPLETED, content="Saved text"))
    service.channel.failing = True
    assert await service.restart() == []
    service.channel.failing = False
    assert len(await service.restart()) == 1


def message(content, channel):
    class Typing:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *error):
            return None

    return SimpleNamespace(
        id=content,
        author=SimpleNamespace(id=1, bot=False),
        channel=SimpleNamespace(id=2, typing=Typing, send=channel.send),
        guild=SimpleNamespace(id=3),
        content=content,
    )


async def test_answered_message_is_not_sent_again_but_its_next_result_is(service):
    async def ask():
        return ToolResult.fail("AMBIGUOUS", "Which account?", requires_input=True)

    service.tool = ask
    await service.plugin.on_message(message("question", service.channel))
    assert "Which account?" in service.channel.sent[0]
    assert await service.restart() == []

    # The process ends after the run of the answer and before its reply.
    run_id = (await service.store.by_event("discord", "question", "discord:1")).id
    await service.harness.resume(run_id, "discord:1", content="cash")
    service.tool = service.succeed
    (text,) = await service.restart()
    assert text.startswith(REPEAT)


async def test_ready_event_leaves_the_runs_of_its_own_process_alone(service):
    # A message can arrive before the ready event.
    await service.store.create(RunState(id="live", request=request(), status=RunStatus.RUNNING))
    await service.plugin.on_ready()
    assert service.channel.sent == []
    assert service.model_calls == []


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.001)


def hold(service):
    """Let the tool of the service wait until the test releases it."""
    entered, released = asyncio.Event(), asyncio.Event()

    async def wait():
        entered.set()
        await released.wait()

        return ToolResult.ok()

    service.tool = wait

    return entered, released


async def test_start_answers_a_message_that_waited_for_an_earlier_one(service):
    entered, _ = hold(service)
    tasks = [asyncio.create_task(service.plugin.on_message(message("first", service.channel)))]
    await entered.wait()
    tasks.append(asyncio.create_task(service.plugin.on_message(message("second", service.channel))))
    # The first run is saved again after the second message arrived.
    await asyncio.sleep(0.05)
    await service.harness.stop()
    assert all(isinstance(end, asyncio.CancelledError) for end in await asyncio.gather(*tasks, return_exceptions=True))
    service.tool = service.succeed
    assert await service.restart() == ["reply to first", "reply to second"]
    state = await service.store.by_event("discord", "second", "discord:1")
    assert [m.content for m in state.messages if m.role == "user"] == ["first", "second"]


async def test_new_client_in_the_same_process_answers_the_message_of_the_closed_one(service):
    entered, _ = hold(service)
    answer = asyncio.create_task(service.plugin.on_message(message("first", service.channel)))
    await entered.wait()
    await service.plugin.close()
    assert answer.done()
    service.tool = service.succeed
    service.connect()
    await service.plugin.on_ready()
    assert service.channel.sent == ["reply to first"]


@pytest.mark.parametrize("fetched", [True, False])
async def test_channel_that_is_not_ready_delays_the_work_of_the_start(service, fetched):
    await service.interrupted()
    service.found, service.fetched = False, fetched
    assert await service.restart() == ["reply to question"] * fetched
    service.found = True
    await service.plugin.on_ready()
    assert service.channel.sent == ["reply to question"]


@pytest.mark.parametrize("command", ["resume", "cancel"])
async def test_command_during_the_automatic_resume_gives_one_reply(service, command):
    run_id = await service.interrupted()
    await service.stop()
    await service.start()
    entered, released = hold(service)
    ready = asyncio.create_task(service.plugin.on_ready())
    await entered.wait()
    control = asyncio.create_task(service.plugin.on_message(message(f"!premura {command} {run_id}", service.channel)))
    await asyncio.sleep(0.05)
    released.set()
    await asyncio.gather(ready, control)
    assert len(service.channel.sent) == 1
    assert ("Cancelled." if command == "cancel" else "reply to question") in service.channel.sent[0]
    assert await service.restart() == []


async def run_of_state(service, status, **fields):
    """Save a run that waits at its one tool call."""
    waits = status == RunStatus.AWAITING_APPROVAL or "approved_operations" in fields
    calls = [ToolCall(id="call", name="task", arguments={})] if waits else []
    state = RunState(
        id="run",
        request=request(),
        status=status,
        toolset_id=service.harness.registry.fingerprint(),
        messages=[Message(role="user", content="question")],
        pending_calls=calls,
        **fields,
    )
    await service.store.create(state)


async def test_start_sends_the_reason_of_an_approval_that_expired(service):
    service.risk = ToolRisk.WRITE_SENSITIVE
    await service.stop()
    await service.start()
    await run_of_state(service, RunStatus.RUNNING, approved_operations=["run:0"], approval_expires_at=time.time() - 1)
    (text,) = await service.restart()
    assert "approval expired" in text
    assert service.tool_calls == 0


@pytest.mark.parametrize("waits", [True, False])
async def test_cancelled_message_leaves_the_answer_to_the_command(service, waits):
    service.plugin._loading = "loading"
    entered, released = hold(service)
    tasks = [asyncio.create_task(service.plugin.on_message(message("first", service.channel)))]
    await entered.wait()
    if waits:
        tasks.append(asyncio.create_task(service.plugin.on_message(message("second", service.channel))))
        await asyncio.sleep(0.05)

    run_id = (await service.store.by_event("discord", "second" if waits else "first", "discord:1")).id
    await service.plugin.on_message(message(f"!premura cancel {run_id}", service.channel))
    released.set()
    await asyncio.gather(*tasks)
    assert [text.partition("\n")[0] for text in service.channel.sent if text != "loading"] == ["Cancelled."]
    # The animation of the first message becomes its reply, or goes.
    assert service.channel.edited == ["reply to first"] * waits
    await until(lambda: service.channel.deleted == ["loading"] * (not waits))
    for command in ("show", "resume"):
        await service.plugin.on_message(message(f"!premura {command} {run_id}", service.channel))
        assert service.channel.sent[-1].startswith("Cancelled.")
        service.channel.sent.pop()

    assert await service.restart() == []


@pytest.mark.parametrize("asks", [True, False])
async def test_automatic_resume_leaves_a_run_that_a_command_continued(service, asks):
    run_id = await service.interrupted()
    await service.stop()
    await service.start()
    entered, released = hold(service)
    wait = service.tool

    async def work():
        await wait()

        return ToolResult.fail("AMBIGUOUS", "Which account?", requires_input=True) if asks else ToolResult.ok()

    service.tool = work
    # The start looks for its runs just before the command takes this one.
    found = await service.store.undelivered("discord", "3:2", time.time())

    async def undelivered(*args):
        return found

    service.store.undelivered = undelivered
    control = asyncio.create_task(service.plugin.on_message(message(f"!premura resume {run_id}", service.channel)))
    await entered.wait()
    ready = asyncio.create_task(service.plugin.on_ready())
    await asyncio.sleep(0.05)
    released.set()
    await asyncio.gather(ready, control)
    (text,) = service.channel.sent
    assert ("Which account?" if asks else "reply to question") in text


@pytest.mark.parametrize(
    ("command", "before", "after", "reply"),
    [
        ("show run", RunStatus.COMPLETED, RunStatus.COMPLETED, "Saved text"),
        ("cancel run", RunStatus.AWAITING_INPUT, RunStatus.CANCELLED, "Cancelled."),
        ("resume run", RunStatus.RUNNING, RunStatus.COMPLETED, "reply to question"),
        ("approve run", RunStatus.AWAITING_APPROVAL, RunStatus.COMPLETED, "reply to question"),
        ("answer run cash account", RunStatus.AWAITING_INPUT, RunStatus.COMPLETED, "reply to cash account"),
        ("resume run", RunStatus.AWAITING_APPROVAL, RunStatus.AWAITING_APPROVAL, "Approval decision required"),
        ("answer run", RunStatus.AWAITING_INPUT, RunStatus.AWAITING_INPUT, "!premura answer RUN_ID DETAILS"),
        ("approve", RunStatus.AWAITING_APPROVAL, RunStatus.AWAITING_APPROVAL, "!premura answer RUN_ID DETAILS"),
        ("unknown run", RunStatus.RUNNING, RunStatus.RUNNING, "!premura answer RUN_ID DETAILS"),
    ],
)
async def test_command_changes_the_saved_run_and_answers(service, command, before, after, reply):
    if before == RunStatus.AWAITING_APPROVAL:
        service.risk = ToolRisk.WRITE_SENSITIVE
        await service.stop()
        await service.start()

    await run_of_state(service, before, content="Saved text", approval_expires_at=time.time() + 60)
    await service.plugin.on_message(message(f"!premura {command}", service.channel))
    assert (await service.store.get("run", "discord:1")).status == after
    (text,) = service.channel.sent
    assert reply in text


async def test_command_does_not_reach_the_run_of_another_owner(service):
    await run_of_state(service, RunStatus.AWAITING_INPUT)
    other = message("!premura cancel run", service.channel)
    other.author.id = 4
    await service.plugin.on_message(other)
    assert service.channel.sent == ["Run not found"]
    assert (await service.store.get("run", "discord:1")).status == RunStatus.AWAITING_INPUT


async def test_owner_reads_the_configured_language(service):
    service.risk, service.language = ToolRisk.WRITE_SENSITIVE, "zh-TW"
    await service.restart()
    await service.plugin.on_message(message("question", service.channel))
    (state,) = await service.store.list_runs("discord:1")
    await service.plugin.on_message(message("!premura resume", service.channel))
    await service.plugin.on_message(message(f"!premura resume {state.id}", service.channel))
    await service.plugin.on_message(message(f"!premura cancel {state.id}", service.channel))
    approval, usage, error, cancelled = service.channel.sent
    assert f"`!premura approve {state.id}` 核准" in approval
    assert "task 需要核准。" in approval
    assert usage.startswith("請使用下列指令：`!premura show RUN_ID`、")
    assert error == "請先決定是否核准。"
    assert cancelled == f"已取消。\n執行編號：{state.id}\n\n這次執行已取消。已完成的操作不會復原。"


async def test_saved_run_keeps_the_language_of_its_text(service):
    await run_of_state(service, RunStatus.FAILED, content="Saved text")
    service.language = "zh-TW"
    (text,) = await service.restart()
    assert text == "服務重新啟動後再次傳送，內容可能重複。\n執行失敗。\n執行編號：run\n\nSaved text"
