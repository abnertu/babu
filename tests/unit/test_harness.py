import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from premura.config import HarnessSettings
from premura.harness.models import RunRequest, RunState, RunStatus
from premura.harness.runner import RunRunner
from premura.harness.store import Database, RunStore, SessionBusyError
from premura.llm.client import LLMLimitReached
from premura.llm.models import AssistantResponse, ToolCall
from premura.schemas.common import StrictModel, ToolResult
from premura.texts import Text
from premura.tools.base import RegisteredTool, ToolRisk
from premura.tools.executor import ToolExecutor
from premura.tools.policy import Policy
from premura.tools.registry import ToolRegistry


class Args(StrictModel):
    title: str


class ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.histories = []

    async def chat(self, messages, tools):
        self.histories.append([m.model_dump() for m in messages])
        return self.responses.pop(0)


def call(title="fixture"):
    return AssistantResponse(tool_calls=[ToolCall(id="call-1", name="task", arguments={"title": title})])


def request(event="event-1", principal="local:1", content="Create a task"):
    return RunRequest(principal_id=principal, session_id="session", source="fixture", event_id=event, content=content)


@pytest.fixture
async def database(tmp_path):
    db = Database(tmp_path / "state.db")
    await db.open()
    yield db
    await db.close()


def runner(db, llm, handler, risk=ToolRisk.WRITE_SAFE, store=None, **limits):
    registry = ToolRegistry()
    registry.register(RegisteredTool("task", "Create task", Args, handler, risk))

    return RunRunner(llm, registry, ToolExecutor(registry, Policy()), store or RunStore(db), HarnessSettings(**limits))


@pytest.mark.asyncio
async def test_successful_receipt_survives_restart_and_duplicate_delivery(database):
    writes = []

    async def handler(args, context):
        writes.append(context.operation_id)
        return ToolResult.ok({"task_id": "external-task"})

    class CrashAfterReceipt(RunStore):
        async def finish_execution(self, operation_id, result):
            await super().finish_execution(operation_id, result)
            raise asyncio.CancelledError

    initial = call()
    initial.reasoning_content = "synthetic reasoning before the committed write"
    llm = ScriptedLLM([initial, AssistantResponse(content="Created")])
    first = runner(database, llm, handler, store=CrashAfterReceipt(database))
    with pytest.raises(asyncio.CancelledError):
        await first.start(request())

    # Reopen SQLite and reconstruct the runner, keeping no runtime checkpoint in memory.
    reopened = Database(database.path)
    await reopened.open()
    try:
        restored = runner(reopened, llm, handler)
        result = await restored.start(request())
        assert result.status == RunStatus.COMPLETED
        assert result.content == "Created"
        assert len(writes) == 1
        assert json.loads(llm.histories[-1][-1]["content"])["data"]["task_id"] == "external-task"
        assert llm.histories[-1][-2]["reasoning_content"] == initial.reasoning_content
        again = await restored.start(request())
        assert again.id == result.id
        assert len(llm.histories) == 2
        assert len(writes) == 1
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_interrupted_write_is_not_repeated_without_a_receipt(database):
    attempts = 0

    async def handler(args, context):
        nonlocal attempts
        attempts += 1

        raise asyncio.CancelledError

    llm = ScriptedLLM([call()])
    first = runner(database, llm, handler)
    with pytest.raises(asyncio.CancelledError):
        await first.start(request())

    restored = runner(database, llm, handler)
    result = await restored.start(request())
    assert result.status == RunStatus.OUTCOME_UNKNOWN
    assert attempts == 1
    with pytest.raises(ValueError, match="unknown"):
        await restored.resume(result.id, "local:1")


@pytest.mark.asyncio
async def test_approval_is_bound_to_principal_and_saved_operation(database):
    executed = []

    async def handler(args, context):
        executed.append((args.title, context.operation_id))
        return ToolResult.ok()

    llm = ScriptedLLM([call("original"), AssistantResponse(content="Done")])
    harness = runner(database, llm, handler, ToolRisk.WRITE_SENSITIVE)
    pending = await harness.start(request())
    assert pending.status == RunStatus.AWAITING_APPROVAL
    assert executed == []
    with pytest.raises(ValueError, match="not found"):
        await harness.resume(pending.id, "local:2", approved=True)

    restored = runner(database, llm, handler, ToolRisk.WRITE_SENSITIVE)
    complete = await restored.resume(pending.id, "local:1", approved=True)
    assert complete.status == RunStatus.COMPLETED
    assert executed == [("original", f"{pending.id}:0")]
    await restored.resume(pending.id, "local:1", approved=True)
    assert len(executed) == 1


@pytest.mark.asyncio
async def test_exhaustion_preserves_success_instead_of_reporting_generic_failure(database):
    writes = []

    async def handler(args, context):
        writes.append(args.title)
        return ToolResult.ok({"id": "created"})

    harness = runner(database, ScriptedLLM([call()]), handler, max_model_calls=1)
    result = await harness.start(request())
    assert result.status == RunStatus.EXHAUSTED
    assert result.successful_tools == 1
    assert writes == ["fixture"]
    assert "preserved" in result.content


@pytest.mark.asyncio
async def test_history_is_scoped_to_principal_and_session(database):
    async def handler(args, context):
        return ToolResult.ok()

    llm = ScriptedLLM(
        [
            AssistantResponse(content="private answer"),
            AssistantResponse(content="other answer"),
            AssistantResponse(content="next answer"),
        ]
    )
    harness = runner(database, llm, handler)
    await harness.start(request(content="private input"))
    await harness.start(request("event-2", "local:2"))
    await harness.start(request("event-3"))
    assert len(llm.histories[1]) == 2
    assert "private input" not in str(llm.histories[1])
    assert [m["content"] for m in llm.histories[2]][1:3] == ["private input", "private answer"]


@pytest.mark.asyncio
async def test_clarification_resumes_without_executing_rest_of_batch(database):
    executed = []

    async def handler(args, context):
        if args.title == "ambiguous":
            return ToolResult.fail("AMBIGUOUS", "Which account?", requires_input=True)

        executed.append(args.title)

        return ToolResult.ok()

    response = call("ambiguous")
    response.tool_calls.append(ToolCall(id="call-2", name="task", arguments={"title": "must-not-run"}))
    llm = ScriptedLLM([response, call("clarified"), AssistantResponse(content="Done")])
    harness = runner(database, llm, handler)
    state = await harness.start(request())
    assert state.status == RunStatus.AWAITING_INPUT
    assert executed == []
    result = await harness.resume(state.id, "local:1", content="Use cash")
    assert result.status == RunStatus.COMPLETED
    assert executed == ["clarified"]
    assert llm.histories[1][-1]["content"] == "Use cash"
    assert len([m for m in llm.histories[1] if m["role"] == "tool"]) == 2


@pytest.mark.asyncio
async def test_session_lease_excludes_other_processes_and_allows_stale_recovery(database):
    store = RunStore(database)
    owner = await store.acquire("local:1", "session", 60)
    with pytest.raises(SessionBusyError):
        await RunStore(database).acquire("local:1", "session", 60)

    await store.release(owner)
    await store.acquire("local:1", "session", -1)
    recovered = await store.acquire("local:1", "session", 60)
    await store.release(recovered)


@pytest.mark.asyncio
async def test_cancellation_cannot_be_undone_by_inflight_model_response(database):
    entered, release = asyncio.Event(), asyncio.Event()

    class SlowLLM:
        async def chat(self, messages, tools):
            entered.set()
            await release.wait()

            return AssistantResponse(content="Must not win")

    async def handler(args, context):
        raise AssertionError("No tool should execute")

    harness = runner(database, SlowLLM(), handler)
    task = asyncio.create_task(harness.start(request()))
    await entered.wait()
    state = (await harness.store.list_runs("local:1"))[0]
    await harness.cancel(state.id, "local:1")
    release.set()
    result = await task
    assert result.status == RunStatus.CANCELLED
    assert (await harness.store.get(state.id, "local:1")).status == RunStatus.CANCELLED


@pytest.mark.asyncio
async def test_whole_run_timeout_during_write_is_unknown(database):
    async def handler(args, context):
        await asyncio.sleep(10)
        return ToolResult.ok()

    harness = runner(database, ScriptedLLM([call()]), handler, run_timeout_seconds=1, tool_timeout_seconds=10)
    result = await harness.start(request())
    assert result.status == RunStatus.OUTCOME_UNKNOWN
    assert result.successful_tools == 0


@pytest.mark.asyncio
async def test_oversized_tool_output_preserves_receipt_and_bounds_model_context(database):
    async def handler(args, context):
        return ToolResult.ok({"long": "x" * 5000})

    llm = ScriptedLLM([call(), AssistantResponse(content="Done")])
    harness = runner(database, llm, handler, max_tool_result_bytes=512)
    result = await harness.start(request())
    output = json.loads(llm.histories[-1][-1]["content"])
    assert output["success"] is True
    assert output["data"]["output_omitted"] is True
    receipt = await harness.store.execution(output["data"]["receipt"])
    assert len(receipt[1].data["long"]) == 5000
    assert result.status == RunStatus.COMPLETED


@pytest.mark.asyncio
async def test_same_session_requests_are_serialized_and_share_completed_history(database):
    entered, release = asyncio.Event(), asyncio.Event()
    histories = []

    class OrderedLLM:
        async def chat(self, messages, tools):
            histories.append([m.content for m in messages])
            if len(histories) == 1:
                entered.set()
                await release.wait()

            return AssistantResponse(content=f"reply {len(histories)}")

    async def handler(args, context):
        return ToolResult.ok()

    harness = runner(database, OrderedLLM(), handler)
    first = asyncio.create_task(harness.start(request(content="first")))
    await entered.wait()
    second = asyncio.create_task(harness.start(request("event-2", content="second")))
    release.set()
    await asyncio.gather(first, second)
    assert histories[1][1:3] == ["first", "reply 1"]


@pytest.mark.asyncio
async def test_expired_approval_cannot_execute_and_receipts_are_owner_scoped(database):
    executed = []

    async def handler(args, context):
        executed.append(args.title)
        return ToolResult.ok()

    harness = runner(database, ScriptedLLM([call()]), handler, ToolRisk.DESTRUCTIVE)
    state = await harness.start(request())
    state.approval_expires_at = 0
    await harness.store.save(state)
    cancelled = await harness.resume(state.id, "local:1", approved=True)
    assert cancelled.status == RunStatus.CANCELLED
    assert executed == []
    with pytest.raises(ValueError, match="not found"):
        await harness.store.receipts(state.id, "local:2")


@pytest.mark.asyncio
@pytest.mark.parametrize("approved_before_the_stop", [True, False])
async def test_approval_that_expires_before_its_operation_starts_cancels_the_run(database, monkeypatch, approved_before_the_stop):
    executed = []
    clock = SimpleNamespace(time=lambda: clock.now, monotonic=time.monotonic, now=time.time())
    monkeypatch.setattr("premura.harness.runner.time", clock)

    async def handler(args, context):
        executed.append(args.title)
        return ToolResult.ok()

    class StopBeforeTheOperation(RunStore):
        async def begin_execution(self, *args):
            raise asyncio.CancelledError

    responses = [call(), AssistantResponse(content="Done")]
    harness = runner(database, ScriptedLLM(responses), handler, ToolRisk.DESTRUCTIVE, store=StopBeforeTheOperation(database))
    state = await harness.start(request())
    if approved_before_the_stop:
        with pytest.raises(asyncio.CancelledError):
            await harness.resume(state.id, "local:1", approved=True)

    clock.now += harness.settings.approval_ttl_seconds + 1
    later = runner(database, ScriptedLLM(responses[1:]), handler, ToolRisk.DESTRUCTIVE)
    result = await later.resume(state.id, "local:1", approved=None if approved_before_the_stop else True)
    saved = await later.store.get(state.id, "local:1")
    assert executed == []
    assert result.status == saved.status == RunStatus.CANCELLED
    assert "approval expired" in result.content
    assert saved.content == result.content


@pytest.mark.asyncio
async def test_plugin_removal_cannot_reclassify_interrupted_write_as_read(database):
    async def handler(args, context):
        raise asyncio.CancelledError

    original = runner(database, ScriptedLLM([call()]), handler)
    with pytest.raises(asyncio.CancelledError):
        await original.start(request())

    state = (await original.store.list_runs("local:1"))[0]
    empty = ToolRegistry()
    changed = RunRunner(ScriptedLLM([]), empty, ToolExecutor(empty, Policy()), RunStore(database), HarnessSettings())
    result = await changed.resume(state.id, "local:1")
    assert result.status == RunStatus.OUTCOME_UNKNOWN
    assert (await changed.store.execution(f"{state.id}:0"))[0] == "started"


@pytest.mark.asyncio
async def test_tool_binding_change_invalidates_pending_approval(database):
    executed = []

    async def handler(args, context):
        executed.append(args.title)
        return ToolResult.ok()

    original = runner(database, ScriptedLLM([call()]), handler, ToolRisk.WRITE_SENSITIVE)
    state = await original.start(request())
    changed = runner(database, ScriptedLLM([]), handler, ToolRisk.WRITE_SENSITIVE)
    changed.registry.get("task").binding = "different destination"
    result = await changed.resume(state.id, "local:1", approved=True)
    assert result.status == RunStatus.FAILED
    assert "configuration changed" in result.content
    assert executed == []


@pytest.mark.asyncio
async def test_cancellation_does_not_replace_concurrent_completion(database):
    class CompleteBetweenReadAndCancel(RunStore):
        completed = False

        async def get(self, run_id, principal_id):
            state = await super().get(run_id, principal_id)
            if not self.completed:
                self.completed = True
                late = state.model_copy(update={"status": RunStatus.COMPLETED, "content": "Already done"})
                await self.save(late)

            return state

    state = RunState(id="fixture-run", request=request())
    store = CompleteBetweenReadAndCancel(database)
    await store.create(state)
    result = await store.cancel(state.id, "local:1")
    assert result.status == RunStatus.COMPLETED
    assert result.content == "Already done"


def test_calendar_names_monday_based_weeks_on_sunday():
    from datetime import datetime

    from premura.harness.prompt import calendar

    text = calendar(datetime(2026, 10, 25, 23, 30))
    assert "Today: 2026-10-25 (Sunday)" in text
    assert "This week: 2026-10-19 to 2026-10-25" in text
    assert "Next week: 2026-10-26 to 2026-11-01" in text


@pytest.mark.asyncio
async def test_empty_final_reply_is_requested_once_within_budget(database):
    from premura.harness.prompt import MISSING_REPLY

    async def handler(args, context):
        return ToolResult.ok({"task_id": "external-task"})

    llm = ScriptedLLM([call(), AssistantResponse(content=""), AssistantResponse(content="已建立任务。")])
    result = await runner(database, llm, handler, output_conversion="s2tw").start(request())
    assert result.status == RunStatus.COMPLETED
    assert result.content == "已建立任務。"
    assert result.model_calls == 3
    assert (llm.histories[-1][-1]["role"], llm.histories[-1][-1]["content"]) == ("system", MISSING_REPLY)

    llm = ScriptedLLM([call(), AssistantResponse(content=""), AssistantResponse(content=""), call()])
    result = await runner(database, llm, handler).start(request(event="event-2"))
    assert result.content == "Completed."
    assert result.model_calls == 3


@pytest.mark.asyncio
async def test_tool_reasoning_counts_toward_context_budget(database):
    async def handler(args, context):
        return ToolResult.ok()

    initial = call()
    initial.reasoning_content = "x" * 100000
    llm = ScriptedLLM([initial, AssistantResponse(content="Should not run")])
    result = await runner(database, llm, handler, max_context_chars=64000).start(request())
    assert result.status == RunStatus.EXHAUSTED
    assert result.successful_tools == 1
    assert len(llm.histories) == 1


@pytest.mark.asyncio
async def test_tool_definitions_count_toward_context_budget(database):
    async def handler(args, context):
        return ToolResult.ok()

    llm = ScriptedLLM([AssistantResponse(content="reply"), AssistantResponse(content="Should not run")])
    harness = runner(database, llm, handler)
    await harness.start(request())
    prompt = sum(len(message["content"]) for message in llm.histories[0])
    harness = runner(database, llm, handler, max_context_chars=prompt + 10)
    result = await harness.start(request("event-2", "local:2"))
    assert result.status == RunStatus.EXHAUSTED
    assert result.content == "Context size limit reached."
    assert len(llm.histories) == 1


@pytest.mark.asyncio
async def test_server_size_limit_exhausts_the_run_and_keeps_receipts(database):
    class LimitedLLM(ScriptedLLM):
        async def chat(self, messages, tools):
            if not self.responses:
                raise LLMLimitReached(Text.CONTEXT_LIMIT)

            return await super().chat(messages, tools)

    async def handler(args, context):
        return ToolResult.ok()

    harness = runner(database, LimitedLLM([call()]), handler)
    result = await harness.start(request())
    assert result.status == RunStatus.EXHAUSTED
    assert result.content == "Context size limit reached."
    assert len(await harness.store.receipts(result.id, "local:1")) == 1


@pytest.mark.asyncio
async def test_long_history_drops_its_oldest_turns(database):
    async def handler(args, context):
        return ToolResult.ok()

    llm = ScriptedLLM([AssistantResponse(content=f"reply {index}") for index in range(4)])
    harness = runner(database, llm, handler, max_context_chars=16000)
    for index in range(3):
        await harness.start(request(f"event-{index}", content=f"input {index} " + "x" * 4000))

    result = await harness.start(request("event-3", content="now"))
    assert result.status == RunStatus.COMPLETED
    contents = [message["content"] for message in llm.histories[3]]
    assert contents[2] == "reply 2"
    assert contents[1].startswith("input 2 ")
    assert contents[3:] == ["now"]


@pytest.mark.asyncio
@pytest.mark.parametrize("risk", [ToolRisk.WRITE_SAFE, ToolRisk.READ])
async def test_history_shows_the_writes_of_earlier_runs(database, risk):
    async def handler(args, context):
        return ToolResult.ok({"task_id": "fixture-1"})

    llm = ScriptedLLM([call("earlier"), AssistantResponse(content="done"), AssistantResponse(content="next")])
    harness = runner(database, llm, handler, risk)
    await harness.start(request())
    await harness.start(request("event-2", content="again"))
    earlier = llm.histories[2][1:-1]
    if risk == ToolRisk.READ:
        assert [message["role"] for message in earlier] == ["user", "assistant"]
        return

    assert [message["role"] for message in earlier] == ["user", "assistant", "tool", "assistant"]
    assert json.loads(earlier[1]["tool_calls"][0]["function"]["arguments"]) == {"title": "earlier"}
    assert earlier[2]["tool_call_id"] == earlier[1]["tool_calls"][0]["id"]
    assert "fixture-1" in earlier[2]["content"]
    assert earlier[3]["content"] == "done"


def batch(*calls):
    return AssistantResponse(
        tool_calls=[
            ToolCall(id=f"call-{index}", name=name, arguments={"title": title}) for index, (name, title) in enumerate(calls)
        ]
    )


async def kinds(harness, state):
    return [event.kind for event in await harness.store.events(state.id, state.request.principal_id)]


@pytest.mark.asyncio
async def test_cancellation_stops_the_rest_of_a_tool_batch(database):
    executed = []

    async def handler(args, context):
        executed.append(args.title)
        return ToolResult.ok()

    llm = ScriptedLLM([batch(("task", "first"), ("task", "second"))])
    harness = runner(database, llm, handler)

    async def cancel(event):
        if event.kind == "ToolFinished":
            await harness.cancel(event.run_id, "local:1")

    result = await harness.start(request(), cancel)
    assert result.status == RunStatus.CANCELLED
    assert executed == ["first"]


@pytest.mark.asyncio
async def test_cancellation_before_a_model_call_prevents_it(database):
    class CancelAfterSave(RunStore):
        async def save(self, state):
            await super().save(state)
            await self.cancel(state.id, state.request.principal_id)

    async def handler(args, context):
        return ToolResult.ok()

    llm = ScriptedLLM([])
    result = await runner(database, llm, handler, store=CancelAfterSave(database)).start(request())
    assert result.status == RunStatus.CANCELLED
    assert llm.histories == []


@pytest.mark.asyncio
async def test_tool_budget_stops_the_rest_of_a_batch(database):
    executed = []

    async def handler(args, context):
        executed.append(args.title)
        return ToolResult.ok()

    llm = ScriptedLLM([batch(("task", "first"), ("task", "second"))])
    result = await runner(database, llm, handler, max_tool_calls=1).start(request())
    assert result.status == RunStatus.EXHAUSTED
    assert result.content == "Tool call budget exhausted. Completed actions are preserved."
    assert executed == ["first"]


@pytest.mark.asyncio
async def test_time_of_earlier_attempts_counts_toward_the_run_budget(database):
    async def handler(args, context):
        return ToolResult.fail("AMBIGUOUS", "Which account?", requires_input=True)

    llm = ScriptedLLM([call()])
    harness = runner(database, llm, handler, run_timeout_seconds=60)
    state = await harness.start(request())
    assert 0 < state.elapsed_seconds < 60
    state.elapsed_seconds = 60
    await harness.store.save(state)
    result = await harness.resume(state.id, "local:1", content="Use cash")
    assert result.status == RunStatus.EXHAUSTED
    assert result.content == "Run time budget exhausted."
    assert len(llm.histories) == 1


@pytest.mark.asyncio
async def test_unknown_tool_is_reported_to_the_model(database):
    async def handler(args, context):
        raise AssertionError("No tool should execute")

    llm = ScriptedLLM([batch(("missing", "x")), AssistantResponse(content="No such tool")])
    harness = runner(database, llm, handler)
    result = await harness.start(request())
    assert result.status == RunStatus.PARTIAL
    assert json.loads(llm.histories[-1][-1]["content"])["error_code"] == "UNKNOWN_TOOL"
    assert [receipt["writes"] for receipt in await harness.store.receipts(result.id, "local:1")] == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize("risk", [ToolRisk.READ, ToolRisk.WRITE_SAFE])
async def test_tool_timeout_is_unknown_only_for_a_write(database, risk):
    async def handler(args, context):
        await asyncio.sleep(10)
        return ToolResult.ok()

    llm = ScriptedLLM([call(), AssistantResponse(content="Too slow")])
    harness = runner(database, llm, handler, risk, tool_timeout_seconds=0.01)
    result = await harness.start(request())
    if risk == ToolRisk.READ:
        assert result.status == RunStatus.PARTIAL
        assert json.loads(llm.histories[-1][-1]["content"])["error_code"] == "TOOL_TIMEOUT"

        return

    assert result.status == RunStatus.OUTCOME_UNKNOWN
    assert result.content == f"Operation {result.id}:0 needs external outcome verification."
    assert await kinds(harness, result) == ["RunStarted", "ModelStarted", "ToolStarted", "OutcomeUnknown"]
    assert len(llm.histories) == 1


@pytest.mark.asyncio
async def test_started_execution_of_a_write_tool_is_not_repeated(database):
    async def handler(args, context):
        raise AssertionError("No tool should execute")

    # The execution was recorded as a read, but the registered tool writes.
    harness = runner(database, ScriptedLLM([]), handler)
    state = RunState(id="fixture-run", request=request(), toolset_id=harness.registry.fingerprint())
    state.pending_calls = call().tool_calls
    await harness.store.create(state)
    await harness.store.begin_execution("fixture-run:0", state.id, "task", {"title": "fixture"}, False)
    result = await harness.start(request())
    assert result.status == RunStatus.OUTCOME_UNKNOWN
    assert await kinds(harness, result) == ["OutcomeUnknown"]


@pytest.mark.asyncio
async def test_failure_after_a_write_starts_is_unknown(database):
    class BrokenReceipts(RunStore):
        async def finish_execution(self, operation_id, result):
            raise OSError("disk full")

    async def handler(args, context):
        return ToolResult.ok()

    harness = runner(database, ScriptedLLM([call()]), handler, store=BrokenReceipts(database))
    result = await harness.start(request())
    assert result.status == RunStatus.OUTCOME_UNKNOWN
    assert result.content == "An interrupted write requires external verification."


@pytest.mark.asyncio
@pytest.mark.parametrize("moment", ["RunStarted", "ApprovalGranted", "RunResumed"])
async def test_cancellation_before_the_run_advances_returns_the_cancelled_run(database, moment):
    executed = []

    async def handler(args, context):
        executed.append(args.title)
        return ToolResult.ok()

    llm = ScriptedLLM([call()])
    harness = runner(database, llm, handler, ToolRisk.WRITE_SENSITIVE)

    async def cancel(event):
        if event.kind == moment:
            await harness.cancel(event.run_id, "local:1")

    result = await harness.start(request(), cancel)
    if moment != "RunStarted":
        assert result.status == RunStatus.AWAITING_APPROVAL
        result = await harness.resume(result.id, "local:1", approved=True, sink=cancel)

    assert result.status == RunStatus.CANCELLED
    assert result.content == "Run cancelled. Already completed external actions are preserved."
    assert len(llm.histories) == (0 if moment == "RunStarted" else 1)
    assert executed == []


@pytest.mark.asyncio
async def test_unsaved_approval_request_fails_the_run(database):
    class BrokenRequest(RunStore):
        async def save(self, state):
            if state.status == RunStatus.AWAITING_APPROVAL:
                raise ValueError("cannot serialize")

            await super().save(state)

    async def handler(args, context):
        raise AssertionError("No tool should execute")

    # A run that continued would store this request beside the ID of the next operation.
    llm = ScriptedLLM([batch(("task", "first"), ("task", "second"))])
    harness = runner(database, llm, handler, ToolRisk.WRITE_SENSITIVE, store=BrokenRequest(database))
    result = await harness.start(request())
    assert result.status == RunStatus.FAILED
    assert await harness.store.receipts(result.id, "local:1") == []
