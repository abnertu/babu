import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from itertools import chain
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo

from premura.config import HarnessSettings
from premura.harness.conversion import ScriptConverter
from premura.harness.models import (
    TERMINAL_STATUSES,
    UNFINISHED_STATUSES,
    EventSink,
    ExecutionContext,
    RunRequest,
    RunState,
    RunStatus,
)
from premura.harness.prompt import MISSING_REPLY, system_prompt
from premura.harness.store import RunCancelled, RunStore, SessionBusyError
from premura.llm.client import LLMLimitReached
from premura.llm.models import Message, ToolCall, ToolDefinition
from premura.llm.protocol import ChatClient
from premura.schemas.common import ToolResult
from premura.tools.base import ToolRisk
from premura.tools.executor import ToolExecutor
from premura.tools.registry import ToolNotFound, ToolRegistry

logger = logging.getLogger(__name__)


class RunSettledError(Exception):
    """An owner controlled the run before the automatic resume took it."""


def _context_chars(messages: list[Message], definitions: list[ToolDefinition]) -> int:
    """Count the characters that a model request puts in the context."""
    tools = json.dumps([definition.model_dump() for definition in definitions], ensure_ascii=False) if definitions else ""

    return len(tools) + sum(
        len(message.content or "") + len(message.reasoning_content or "") + len(json.dumps(message.tool_calls or []))
        for message in messages
    )


class RunRunner:
    def __init__(
        self,
        llm: ChatClient,
        registry: ToolRegistry,
        executor: ToolExecutor,
        store: RunStore,
        settings: HarnessSettings,
        preferences: str = "",
    ) -> None:
        self.llm, self.registry, self.executor, self.store = llm, registry, executor, store
        self.settings, self.preferences = settings, preferences
        self._converter = ScriptConverter(settings.output_conversion) if settings.output_conversion else None
        self._locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()
        self._working: set[asyncio.Task[Any]] = set()
        self._stopped = False
        # The monotonic time of each `cancel`. An approval that expired also ends as `cancelled`, but is not here.
        self.cancels: dict[str, float] = {}

    def _lock(self, principal: str, session: str) -> asyncio.Lock:
        return self._locks.setdefault((principal, session), asyncio.Lock())

    @asynccontextmanager
    async def _work(self) -> AsyncIterator[None]:
        """Let `stop` end the current task and wait for it."""
        task = asyncio.current_task()
        assert task is not None
        if self._stopped:
            raise asyncio.CancelledError

        self._working.add(task)
        try:
            yield
        finally:
            self._working.discard(task)

    @asynccontextmanager
    async def _session(self, principal: str, session: str) -> AsyncIterator[None]:
        """Hold the session for one run."""
        async with self._lock(principal, session):
            owner = await self.store.acquire(principal, session, self.settings.run_timeout_seconds + 60)
            try:
                yield
            finally:
                await self.store.release(owner)

    async def stop(self) -> None:
        """Take no new run and interrupt each run in work. It has no lease then, and stays `running`, or `queued` if it waited."""
        self._stopped = True
        working = self._working.copy()
        for task in working:
            task.cancel()

        if working:
            await asyncio.wait(working)

    async def _emit(self, state: RunState, kind: str, sink: EventSink | None, **data: object) -> None:
        event = await self.store.event(state.id, kind, data)
        logger.info("run_event run_id=%s kind=%s", state.id, kind)
        if sink:
            try:
                await sink(event)
            except Exception:
                logger.warning("transport_event_failed run_id=%s kind=%s", state.id, kind)

    async def start(self, request: RunRequest, sink: EventSink | None = None) -> RunState:
        if len(request.content) > self.settings.max_input_chars:
            raise ValueError("Input exceeds configured size limit")

        async with self._work():
            # A stop can end the wait for an earlier run. The saved request is then answered after the next start.
            created = await self.store.create(RunState(id=uuid4().hex, request=request))
            state = await self.store.by_event(request.source, request.event_id, request.principal_id)
            assert state is not None
            if state.request.session_id != request.session_id or state.request.content != request.content:
                raise ValueError("Source event was reused with different input")

            try:
                async with self._session(request.principal_id, request.session_id):
                    return await self._begin(state.id, request.principal_id, sink)
            except SessionBusyError:
                if created:
                    await self.store.discard(state.id)

                raise

    async def _begin(self, run_id: str, principal: str, sink: EventSink | None) -> RunState:
        """Work on a run of `start`, or return the result that it has."""
        state = await self.store.get(run_id, principal)
        if state.status not in UNFINISHED_STATUSES:
            return state

        try:
            await self._prepare(state, sink)

            return await self._drive(state, sink)
        except RunCancelled:
            return await self.store.get(run_id, principal)

    async def _prepare(self, state: RunState, sink: EventSink | None) -> None:
        """Write the first messages of a run that did not begin. Its session is free, so the history is complete."""
        if state.status != RunStatus.QUEUED or state.toolset_id:
            return

        request = state.request
        state.toolset_id = self.registry.fingerprint()
        now = datetime.now(ZoneInfo(self.settings.timezone))
        state.messages = [Message(role="system", content=system_prompt(now, self.settings.timezone, self.preferences))]
        history = await self.store.history(
            request.principal_id,
            request.session_id,
            self.settings.session_ttl_seconds,
            self.settings.history_messages // 2,
        )
        turns = [await self._turn(previous) for previous in history]
        question = Message(role="user", content=request.content)
        # The run needs the other half for its own tool results.
        budget = self.settings.max_context_chars // 2
        budget -= _context_chars([*state.messages, question], self.registry.definitions())
        while turns and _context_chars(list(chain.from_iterable(turns)), []) > budget:
            turns.pop(0)

        state.messages.extend(chain.from_iterable(turns))
        state.history_length = len(state.messages)
        state.messages.append(question)
        await self._emit(state, "RunStarted", sink)

    async def _turn(self, previous: RunState) -> list[Message]:
        """Replay an earlier run as its input, its completed writes and its reply.

        Without the writes, the model denies them in a later reply. Reads stay out, because
        their results are old.
        """
        questions = [message.content or "" for message in previous.messages[previous.history_length :] if message.role == "user"]
        turn = [Message(role="user", content="\n\n".join(questions))]
        for operation, name, arguments, result in await self.store.completed_writes(previous.id):
            function = {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}
            turn += [
                Message(role="assistant", tool_calls=[{"id": operation, "type": "function", "function": function}]),
                Message(role="tool", tool_call_id=operation, content=self._model_output(operation, result)),
            ]

        return [*turn, Message(role="assistant", content=previous.content)]

    def _model_output(self, operation: str, result: ToolResult) -> str:
        """Return a tool result for the model. The execution ledger keeps the full receipt."""
        raw = result.model_dump_json()
        if len(raw.encode()) <= self.settings.max_tool_result_bytes:
            return raw

        return ToolResult(
            success=result.success,
            data={"receipt": operation, "output_omitted": True},
            error_code=result.error_code,
            requires_input=result.requires_input,
        ).model_dump_json()

    async def resume(
        self,
        run_id: str,
        principal_id: str,
        *,
        approved: bool | None = None,
        content: str | None = None,
        sink: EventSink | None = None,
        automatic: bool = False,
    ) -> RunState:
        """Continue a run. An automatic resume leaves a mark, so that a start of the service tries a run one time."""
        initial = await self.store.get(run_id, principal_id)
        async with self._work(), self._session(principal_id, initial.request.session_id):
            try:
                state = await self.store.get(run_id, principal_id)
                if automatic and state.status not in UNFINISHED_STATUSES:
                    raise RunSettledError

                if state.status in TERMINAL_STATUSES:
                    return state

                if state.status == RunStatus.OUTCOME_UNKNOWN:
                    raise ValueError("External outcome is unknown; inspect the operation before starting a new run")

                if state.status == RunStatus.AWAITING_APPROVAL:
                    if approved is None:
                        raise ValueError("Approval decision required")

                    if not approved:
                        return await self.cancel(run_id, principal_id)

                    if self._approval_expired(state):
                        return await self._expire(state, sink)

                await self._accept(state, approved, content, sink)
                if automatic:
                    await self.store.mark_attempted(run_id)

                await self._prepare(state, sink)
                state.status = RunStatus.RUNNING
                await self.store.save(state)
                await self._emit(state, "RunResumed", sink)

                return await self._drive(state, sink)
            except RunCancelled:
                return await self.store.get(run_id, principal_id)

    async def _accept(self, state: RunState, approved: bool | None, content: str | None, sink: EventSink | None) -> None:
        """Add the decision or the answer of the owner to a run that waits for it."""
        if state.status == RunStatus.AWAITING_APPROVAL:
            operation = f"{state.id}:{state.tool_calls}"
            state.approved_operations.append(operation)
            await self._emit(state, "ApprovalGranted", sink, operation_id=operation)
        elif state.status == RunStatus.AWAITING_INPUT:
            if not content or len(content) > self.settings.max_input_chars:
                raise ValueError("A clarification within the input size limit is required")

            state.messages.append(Message(role="user", content=content))
        elif approved is not None or content is not None:
            raise ValueError("Run is not waiting for this input")

    async def cancel(self, run_id: str, principal_id: str) -> RunState:
        # A run in work can see its new state before this call returns.
        self.cancels[run_id] = time.monotonic()
        try:
            state = await self.store.cancel(run_id, principal_id)
        except ValueError:
            self.cancels.pop(run_id, None)
            raise

        if state.status == RunStatus.CANCELLED:
            await self._emit(state, "RunCancelled", None)

        return state

    async def abort(self, request: RunRequest, work: asyncio.Task[RunState] | None = None) -> RunState | None:
        """Cancel the run of a request at once, also inside a model call or a tool call.

        `work` is the task of its `start` or `resume`. This call does not wait for it, because a tool can ignore its
        cancellation. The store runs the statements in order, so the receipts are complete. A run that ended first keeps its result. The text of a
        cancelled run names each completed write and each write with an unknown result. Return None when the
        request has no run.
        """
        if work is not None:
            work.cancel()

        state = await self.store.by_event(request.source, request.event_id, request.principal_id)
        if state is None:
            return None

        state = await self.cancel(state.id, request.principal_id)
        if state.status == RunStatus.CANCELLED and (actions := await self._actions(state.id)):
            state.content = f"Cancelled. {actions}"
            await self.store.explain(state)

        return state

    async def _actions(self, run_id: str) -> str:
        """Name the writes of a run that changed something or that can have changed something."""
        completed, unknown = await self.store.write_outcomes(run_id)
        parts = []
        if completed:
            parts.append(f"Completed actions: {', '.join(completed)}.")

        if unknown:
            parts.append(f"Actions with an unknown result: {', '.join(unknown)}. Check them before you ask again.")

        return " ".join(parts)

    async def expire(self, run_id: str, principal_id: str) -> RunState:
        """Cancel a run whose approval came to its time limit."""
        state = await self.store.get(run_id, principal_id)

        return await self._expire(state, None) if state.status == RunStatus.AWAITING_APPROVAL else state

    async def _finish(self, state: RunState, status: RunStatus, content: str, sink: EventSink | None) -> RunState:
        state.status, state.content = status, content
        try:
            await self.store.save(state)
        except RunCancelled:
            current = await self.store.get(state.id, state.request.principal_id)
            state.status, state.content = current.status, current.content

            return state

        await self._emit(state, "RunFinished", sink, status=str(status), successful_tools=state.successful_tools)

        return state

    async def _drive(self, state: RunState, sink: EventSink | None) -> RunState:
        """Advance the run and turn each interruption into a saved status."""
        started = time.monotonic()
        earlier = state.elapsed_seconds

        def elapsed() -> float:
            return earlier + time.monotonic() - started

        state.status = RunStatus.RUNNING
        await self.store.save(state)
        try:
            return await self._advance(state, sink, elapsed)
        except RunCancelled:
            # start and resume return the cancelled run.
            raise
        except TimeoutError:
            status, content = RunStatus.EXHAUSTED, "Run time budget exhausted; inspect completed actions."
            if await self._uncertain_write(state):
                status, content = RunStatus.OUTCOME_UNKNOWN, "Run deadline interrupted a write; verify its external outcome."

            return await self._finish(state, status, content, sink)
        except LLMLimitReached as exc:
            return await self._finish(state, RunStatus.EXHAUSTED, str(exc), sink)
        except asyncio.CancelledError:
            await self._emit(state, "RunInterrupted", None)
            raise
        except Exception as exc:
            category = type(exc).__name__
            logger.warning("run_failed run_id=%s category=%s", state.id, category)
            if await self._uncertain_write(state):
                return await self._finish(
                    state, RunStatus.OUTCOME_UNKNOWN, "An interrupted write requires external verification.", sink
                )

            await self._emit(state, "RunError", sink, category=category)

            return await self._finish(state, RunStatus.FAILED, f"Run failed ({category}). Inspect its event trace.", sink)
        finally:
            state.elapsed_seconds = elapsed()
            with suppress(RunCancelled):
                await self.store.save(state)

    async def _advance(self, state: RunState, sink: EventSink | None, elapsed: Callable[[], float]) -> RunState:
        """Alternate between the model and its tools until the run finishes or waits."""
        if await self._uncertain_write(state):
            return await self._finish(
                state,
                RunStatus.OUTCOME_UNKNOWN,
                "An earlier write requires external verification before any continuation.",
                sink,
            )

        remaining = self.settings.run_timeout_seconds - state.elapsed_seconds
        if remaining <= 0:
            return await self._finish(state, RunStatus.EXHAUSTED, "Run time budget exhausted.", sink)

        async with asyncio.timeout(remaining):
            if state.toolset_id != self.registry.fingerprint():
                return await self._finish(state, RunStatus.FAILED, "Tool configuration changed; start a new run.", sink)

            stopped = False
            while not stopped:
                await self._raise_if_cancelled(state)
                state.elapsed_seconds = elapsed()
                stopped = await (self._tools(state, sink) if state.pending_calls else self._ask_model(state, sink))

        return state

    async def _raise_if_cancelled(self, state: RunState) -> None:
        if (await self.store.get(state.id, state.request.principal_id)).status == RunStatus.CANCELLED:
            raise RunCancelled

    async def _ask_model(self, state: RunState, sink: EventSink | None) -> bool:
        """Call the model once. Return whether the run stops."""
        if state.model_calls >= self.settings.max_model_calls:
            await self._finish(state, RunStatus.EXHAUSTED, "Model call budget exhausted. Completed actions are preserved.", sink)
            return True

        definitions = self.registry.definitions()
        if _context_chars(state.messages, definitions) > self.settings.max_context_chars:
            await self._finish(state, RunStatus.EXHAUSTED, "Context size limit reached.", sink)
            return True

        state.model_calls += 1
        await self.store.save(state)
        await self._emit(state, "ModelStarted", sink, model_call=state.model_calls)
        response = await self.llm.chat(state.messages, definitions)
        if not response.tool_calls:
            return await self._reply(state, (response.content or "").strip(), sink)

        state.messages.append(
            Message(
                role="assistant",
                content=response.content,
                reasoning_content=response.reasoning_content,
                tool_calls=[
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments, ensure_ascii=False),
                        },
                    }
                    for call in response.tool_calls
                ],
            )
        )
        state.pending_calls, state.cursor = response.tool_calls, 0
        await self.store.save(state)

        return False

    async def _reply(self, state: RunState, reply: str, sink: EventSink | None) -> bool:
        """Finish the run with the reply, or ask once for a missing one. Return whether the run stops."""
        retry = state.model_calls < self.settings.max_model_calls and state.messages[-1].content != MISSING_REPLY
        if not reply and retry:
            # Some models end a tool run without text; ask once for the reply.
            state.messages.append(Message(role="system", content=MISSING_REPLY))
            await self.store.save(state)

            return False

        if reply and self._converter:
            reply = self._converter.convert(reply)

        status = RunStatus.PARTIAL if state.failed_tools else RunStatus.COMPLETED
        await self._finish(state, status, reply or "Completed.", sink)

        return True

    async def _uncertain_write(self, state: RunState) -> bool:
        if not state.pending_calls or state.cursor >= len(state.pending_calls):
            return False

        execution = await self.store.execution(f"{state.id}:{state.tool_calls}")
        if not execution or execution[0] == "completed":
            return False

        return execution[2]

    async def _tools(self, state: RunState, sink: EventSink | None) -> bool:
        """Run the pending calls in order. Return whether the run stops."""
        while state.cursor < len(state.pending_calls):
            await self._raise_if_cancelled(state)
            if state.tool_calls >= self.settings.max_tool_calls:
                await self._finish(
                    state, RunStatus.EXHAUSTED, "Tool call budget exhausted. Completed actions are preserved.", sink
                )
                return True

            call = state.pending_calls[state.cursor]
            operation = f"{state.id}:{state.tool_calls}"
            result = await self._result(state, call, operation, sink)
            if result is None:
                return True

            await self._record(state, call, operation, result, sink)
            if result.requires_input:
                await self._request_input(state, result, sink)
                return True

        state.pending_calls, state.cursor = [], 0
        await self.store.save(state)

        return False

    async def _result(self, state: RunState, call: ToolCall, operation: str, sink: EventSink | None) -> ToolResult | None:
        """Return the saved or the new result of a call, or None when the run stops before a certain result."""
        writes = self._writes(call)
        result: ToolResult | None = None
        execution = await self.store.execution(operation)
        if execution:
            status, saved, wrote = execution
            writes = writes or wrote
            if status == "completed":
                result = saved

        if result is None:
            if execution and writes:
                await self._report_unknown(state, call, operation, sink)
                return None

            if operation not in state.approved_operations and self._requires_approval(call):
                await self._request_approval(state, call, operation, sink)
                return None

            # A stop can separate the approval from its operation.
            if operation in state.approved_operations and self._approval_expired(state):
                await self._expire(state, sink)
                return None

            result = await self._execute(state, call, operation, writes, sink)

        if result.outcome_unknown:
            await self._report_unknown(state, call, operation, sink)
            return None

        return result

    def _writes(self, call: ToolCall) -> bool:
        try:
            return self.registry.get(call.name).risk != ToolRisk.READ
        except ToolNotFound:
            return False

    def _requires_approval(self, call: ToolCall) -> bool:
        """Return whether a valid call needs approval. The executor reports an invalid one."""
        try:
            tool = self.registry.get(call.name)
            tool.validate(call.arguments)
        except (ToolNotFound, ValueError):
            return False

        return self.executor.policy.evaluate(tool).requires_confirmation

    async def _request_approval(self, state: RunState, call: ToolCall, operation: str, sink: EventSink | None) -> None:
        state.status = RunStatus.AWAITING_APPROVAL
        state.content = (
            f"Approval required for {call.name}.\nArguments:\n{json.dumps(call.arguments, ensure_ascii=False, indent=2)}"
        )
        state.approval_expires_at = time.time() + self.settings.approval_ttl_seconds
        await self.store.save(state)
        await self._emit(state, "ApprovalRequested", sink, operation_id=operation, tool=call.name, arguments=call.arguments)

    @staticmethod
    def _approval_expired(state: RunState) -> bool:
        return time.time() > (state.approval_expires_at or 0)

    async def _expire(self, state: RunState, sink: EventSink | None) -> RunState:
        return await self._finish(
            state,
            RunStatus.CANCELLED,
            "The approval expired before the operation started. Completed actions are preserved.",
            sink,
        )

    async def _execute(self, state: RunState, call: ToolCall, operation: str, writes: bool, sink: EventSink | None) -> ToolResult:
        await self.store.begin_execution(operation, state.id, call.name, call.arguments, writes)
        await self._emit(state, "ToolStarted", sink, operation_id=operation, tool=call.name)
        context = ExecutionContext(state.request.principal_id, state.request.session_id, state.id, operation)
        try:
            async with asyncio.timeout(self.settings.tool_timeout_seconds):
                result = await self.executor.execute(
                    call.name, call.arguments, context, confirmed=operation in state.approved_operations
                )
        except TimeoutError:
            result = ToolResult.fail("TOOL_TIMEOUT", "Tool deadline exceeded", outcome_unknown=writes)

        await self.store.finish_execution(operation, result)

        return result

    async def _report_unknown(self, state: RunState, call: ToolCall, operation: str, sink: EventSink | None) -> None:
        state.status = RunStatus.OUTCOME_UNKNOWN
        state.content = f"Operation {operation} needs external outcome verification."
        await self.store.save(state)
        await self._emit(state, "OutcomeUnknown", sink, operation_id=operation, tool=call.name)

    async def _record(self, state: RunState, call: ToolCall, operation: str, result: ToolResult, sink: EventSink | None) -> None:
        """Give the result to the model and move to the next call."""
        state.messages.append(Message(role="tool", tool_call_id=call.id, content=self._model_output(operation, result)))
        state.tool_calls += 1
        state.cursor += 1
        if result.success:
            state.successful_tools += 1
        elif not result.requires_input:
            state.failed_tools += 1

        await self.store.save(state)
        await self._emit(
            state,
            "ToolFinished",
            sink,
            operation_id=operation,
            tool=call.name,
            success=result.success,
            requires_input=result.requires_input,
        )

    async def _request_input(self, state: RunState, result: ToolResult, sink: EventSink | None) -> None:
        # Close the rest of the assistant's batch without executing actions before clarification.
        for skipped in state.pending_calls[state.cursor :]:
            state.messages.append(
                Message(
                    role="tool",
                    tool_call_id=skipped.id,
                    content=ToolResult.fail("SKIPPED", "Waiting for clarification").model_dump_json(),
                )
            )

        state.pending_calls, state.cursor = [], 0
        state.status = RunStatus.AWAITING_INPUT
        state.content = result.error_message or "Please clarify the tool arguments."
        await self.store.save(state)
        await self._emit(state, "InputRequested", sink)
