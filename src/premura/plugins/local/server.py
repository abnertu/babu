import asyncio
import logging
import socket
import struct
from collections.abc import Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from premura import __version__
from premura.harness.models import RunEvent, RunRequest, RunState, RunStatus
from premura.harness.runner import RunRunner
from premura.harness.store import CANCELLED
from premura.texts import Text, sentences

from .config import LocalSettings
from .protocol import (
    AWAITS_INPUT,
    LINE_BYTES,
    PERMISSION_OPTIONS,
    PROTOCOL_VERSION,
    TIMEOUT_SECONDS,
    Call,
    ErrorCode,
    InitializeParams,
    NewSessionParams,
    PromptParams,
    Response,
    RpcError,
    SessionParams,
    allows,
    chunks,
    decode,
    encode,
    encode_error,
    encode_update,
    parse,
)

logger = logging.getLogger(__name__)
# The start of the service settles each run of this source, so no other transport uses it.
SOURCE = "panel"
SESSION_PREFIX = "panel:"
WRITE_TIMEOUT_SECONDS = 10.0
MAX_SESSIONS = 64
STOP_REASONS = {
    RunStatus.COMPLETED: "end_turn",
    RunStatus.PARTIAL: "end_turn",
    RunStatus.AWAITING_INPUT: "end_turn",
    RunStatus.EXHAUSTED: "max_turn_requests",
    RunStatus.CANCELLED: "cancelled",
}


@dataclass
class Session:
    """A conversation. `request` started the run that is not over, and `waiting` is its ID while it waits for input."""

    id: str
    request: RunRequest | None = None
    waiting: str | None = None


@dataclass
class Turn:
    """The time between a prompt and its response."""

    request_id: int
    session: Session
    request: RunRequest
    message_id: str = field(default_factory=lambda: uuid4().hex)
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    announced: set[str] = field(default_factory=set)


def _consume(work: asyncio.Task[RunState]) -> None:
    """Read the error of a task that nobody waits for any more."""
    if not work.cancelled():
        work.exception()


class Connection:
    """One panel. Its sessions, its runs and its approvals end with it."""

    def __init__(self, harness: RunRunner, principal: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.harness, self.principal, self.reader, self.writer = harness, principal, reader, writer
        self._initialized = False
        self._sessions: dict[str, Session] = {}
        self._turn: Turn | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        # The open permission request and its answer.
        self._requests = 0
        self._permission: tuple[int, asyncio.Future[bool]] | None = None
        # Without a buffer, `drain` ends when the panel has read all of it.
        writer.transport.set_write_buffer_limits(high=0)

    async def serve(self) -> None:
        try:
            while True:
                await self._receive(await self.reader.readuntil(b"\n"))
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            # The panel left, or its line is too long.
            pass
        finally:
            self.writer.transport.abort()
            await self._settle()

    async def _settle(self) -> None:
        """Cancel each run of the connection."""
        if self._turn is not None:
            self._turn.stop.set()

        if self._tasks:
            await asyncio.wait(self._tasks)

        for session in self._sessions.values():
            if session.request is not None:
                await self.harness.abort(session.request)

    async def _send(self, line: bytes) -> None:
        if self.writer.is_closing():
            return

        self.writer.write(line)
        try:
            async with asyncio.timeout(WRITE_TIMEOUT_SECONDS):
                await self.writer.drain()
        except (TimeoutError, ConnectionError):
            # `serve` sees the end of the stream and cancels the runs.
            self.writer.transport.abort()

    async def _receive(self, line: bytes) -> None:
        try:
            message = decode(line)
        except RpcError as error:
            await self._send(encode_error(None, error))
            return

        if isinstance(message, Response):
            self._answer(message)
        elif message.id is None:
            if message.method == "session/cancel":
                await self._cancel(message.params)
        else:
            try:
                await self._request(message, message.id)
            except RpcError as error:
                await self._send(encode_error(message.id, error))

    def _answer(self, response: Response) -> None:
        """Take the decision of the user. An answer to another request is late or unknown."""
        if self._permission is None or type(response.id) is not int:
            return

        number, answer = self._permission
        if response.id == number and not answer.done():
            answer.set_result(allows(response.result))

    async def _cancel(self, params: Any) -> None:
        try:
            session = self._sessions.get(parse(SessionParams, params).session_id)
        except RpcError:
            return

        if session is None:
            return

        if self._turn is not None and self._turn.session is session:
            self._turn.stop.set()
        elif session.request is not None:
            request, session.request, session.waiting = session.request, None, None
            await self.harness.abort(request)

    def _text(self, text: Text, **values: object) -> str:
        return text.of(self.harness.settings.language, **values)

    def _with_run(self, text: str, state: RunState) -> str:
        return sentences(self.harness.settings.language, text, self._text(Text.RUN_ID, run=state.id))

    async def _request(self, call: Call, request_id: int) -> None:
        if self._initialized == (call.method == "initialize"):
            raise RpcError(ErrorCode.INVALID_REQUEST, "Send initialize one time, before each other request")

        if call.method == "initialize":
            parse(InitializeParams, call.params)
            self._initialized = True
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "agentCapabilities": {},
                "authMethods": [],
                "agentInfo": {"name": "premura", "version": __version__},
            }
            await self._send(encode(id=request_id, result=result))
        elif call.method == "session/new":
            parse(NewSessionParams, call.params)
            if len(self._sessions) >= MAX_SESSIONS:
                raise RpcError(ErrorCode.INVALID_PARAMS, f"A connection has at most {MAX_SESSIONS} sessions")

            session = Session(SESSION_PREFIX + uuid4().hex)
            self._sessions[session.id] = session
            await self._send(encode(id=request_id, result={"sessionId": session.id}))
        elif call.method == "session/prompt":
            self._prompt(request_id, parse(PromptParams, call.params))
        else:
            raise RpcError(ErrorCode.METHOD_NOT_FOUND, "Unknown method")

    def _prompt(self, request_id: int, params: PromptParams) -> None:
        """Open a turn. It starts a run, or answers the question of the waiting one."""
        session = self._sessions.get(params.session_id)
        if session is None:
            raise RpcError(ErrorCode.UNKNOWN_SESSION, "Unknown session", {"sessionId": params.session_id})

        if self._turn is not None:
            raise RpcError(ErrorCode.INVALID_REQUEST, "A turn is open. Wait for its end, or cancel it")

        text = "\n\n".join(block.text for block in params.prompt)
        if not text.strip():
            raise RpcError(ErrorCode.INVALID_PARAMS, self._text(Text.PROMPT_EMPTY))

        limit = self.harness.settings.max_input_chars
        if len(text) > limit:
            raise RpcError(ErrorCode.INVALID_PARAMS, self._text(Text.PROMPT_TOO_LONG, limit=limit))

        waiting, session.waiting = session.waiting, None
        if waiting is None or session.request is None:
            session.request = RunRequest(
                principal_id=self.principal, session_id=session.id, source=SOURCE, event_id=uuid4().hex, content=text
            )

        turn = self._turn = Turn(request_id, session, session.request)

        async def show(event: RunEvent) -> None:
            await self._show(turn, event)

        if waiting is None:
            work = self.harness.start(turn.request, show)
        else:
            work = self.harness.resume(waiting, self.principal, content=text, sink=show)

        task = asyncio.create_task(self._play(turn, work))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _play(self, turn: Turn, work: Coroutine[Any, Any, RunState]) -> None:
        """Bring the run to an end or to a question, then answer the prompt."""
        try:
            state = await self._advance(turn, work)
            while state is not None and state.status == RunStatus.AWAITING_APPROVAL:
                state = await self._decide(turn, state)

            response = await self._report(turn, state)
        except RpcError as error:
            response = encode_error(turn.request_id, error)
        except Exception as exc:
            logger.warning("local_request_failed category=%s", type(exc).__name__)
            response = encode_error(
                turn.request_id, RpcError(ErrorCode.INTERNAL, self._text(Text.REQUEST_FAILED_BY, category=type(exc).__name__))
            )

        # The next prompt can arrive before the panel has read all of the response.
        self._turn = None
        await self._send(response)

    async def _advance(self, turn: Turn, work: Coroutine[Any, Any, RunState]) -> RunState | None:
        """Wait for the run, or cancel it when the panel cancels the turn or leaves."""
        task = asyncio.create_task(work)
        task.add_done_callback(_consume)
        stop = asyncio.create_task(turn.stop.wait())
        await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
        stop.cancel()
        if turn.stop.is_set():
            return await self.harness.abort(turn.request, task)

        # A stop of the service cancels the run and, with this line, the turn. The panel then gets no response.
        return await task

    async def _decide(self, turn: Turn, state: RunState) -> RunState | None:
        """Ask the user for the approval of the saved call and continue the run, or end it."""
        call = state.pending_calls[state.cursor]
        operation = f"{state.id}:{state.tool_calls}"
        shown = {"toolCallId": operation, "title": call.name, "name": call.name, "status": "pending", "rawInput": call.arguments}
        limit = self.harness.settings.approval_ttl_seconds
        self._requests += 1
        number = self._requests
        params = {
            "sessionId": turn.session.id,
            "toolCall": shown,
            "options": PERMISSION_OPTIONS,
            "_meta": {TIMEOUT_SECONDS: limit},
        }
        lines = [
            encode_update(turn.session.id, "tool_call", **shown),
            encode(id=number, method="session/request_permission", params=params),
        ]
        if max(map(len, lines)) > LINE_BYTES:
            turn.session.request = None
            await self.harness.abort(turn.request)

            raise RpcError(ErrorCode.INTERNAL, self._with_run(self._text(Text.ARGUMENTS_TOO_LARGE, tool=call.name), state))

        turn.announced.add(operation)
        answer = asyncio.get_running_loop().create_future()
        self._permission = (number, answer)
        stop = asyncio.create_task(turn.stop.wait())
        try:
            for line in lines:
                await self._send(line)

            await asyncio.wait({answer, stop}, timeout=limit, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self._permission = None
            stop.cancel()

        if turn.stop.is_set():
            return await self.harness.abort(turn.request)

        if not answer.done():
            await self._send(encode(method="$/cancel_request", params={"requestId": number}))

            return await self.harness.expire(state.id, self.principal)

        if not answer.result():
            return await self.harness.abort(turn.request)

        return await self._advance(
            turn, self.harness.resume(state.id, self.principal, approved=True, sink=lambda event: self._show(turn, event))
        )

    async def _show(self, turn: Turn, event: RunEvent) -> None:
        """Show the progress of a tool call."""
        if event.kind == "ToolStarted":
            status = "in_progress"
        elif event.kind == "ToolFinished":
            # A tool that asks for input did not fail. Its question is the reply of the turn.
            status = "completed" if event.data["success"] or event.data["requires_input"] else "failed"
        else:
            return

        operation, name = str(event.data["operation_id"]), event.data["tool"]
        if operation in turn.announced:
            line = encode_update(turn.session.id, "tool_call_update", toolCallId=operation, status=status)
        else:
            turn.announced.add(operation)
            line = encode_update(turn.session.id, "tool_call", toolCallId=operation, title=name, name=name, status=status)

        await self._send(line)

    async def _report(self, turn: Turn, state: RunState | None) -> bytes:
        """Send the text of the run and return the response to the prompt."""
        session = turn.session
        if state is None:
            session.request = None

            return encode(id=turn.request_id, result={"stopReason": "cancelled"})

        result: dict[str, Any] = {"stopReason": STOP_REASONS.get(state.status)}
        if state.status == RunStatus.AWAITING_INPUT:
            session.waiting = state.id
            result["_meta"] = {AWAITS_INPUT: True}
        else:
            session.request = None

        if state.status not in STOP_REASONS:
            raise RpcError(ErrorCode.INTERNAL, self._with_run(state.content, state))

        # A cancelled run has its own text only when it has something to report.
        if state.content != CANCELLED:
            for part in chunks(state.content):
                content = {"type": "text", "text": part}
                await self._send(encode_update(session.id, "agent_message_chunk", messageId=turn.message_id, content=content))

        # A cancel can arrive while the panel reads the question.
        if state.status == RunStatus.AWAITING_INPUT and turn.stop.is_set():
            session.request, session.waiting = None, None
            await self.harness.abort(turn.request)
            result = {"stopReason": "cancelled"}

        return encode(id=turn.request_id, result=result)


class LocalTransport:
    """The socket. Each account can open it, so the check of the account is the guard."""

    def __init__(self, settings: LocalSettings, harness: RunRunner, path: Path) -> None:
        self.users, self.harness, self.path = settings.user_ids(), harness, path
        self._connections: set[asyncio.Task[None]] = set()

    async def serve(self) -> None:
        """Serve until the task is cancelled. Then cancel the runs of each connection."""
        # A panel session ends with its connection, so these runs and leases are of a dead process.
        await self.harness.store.clear_leases("local:", SESSION_PREFIX)
        for request in await self.harness.store.open_requests(SOURCE):
            await self.harness.abort(request)

        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        # asyncio replaces the socket file of a process that was killed.
        server = await asyncio.start_unix_server(self._accept, self.path, limit=LINE_BYTES - 1)
        try:
            # The umask of the process closes the file for other accounts.
            self.path.chmod(0o666)
            logger.info("local_socket_ready")
            await asyncio.Event().wait()
        finally:
            server.close()
            connections = self._connections.copy()
            for connection in connections:
                connection.cancel()

            if connections:
                await asyncio.wait(connections)

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("socket")
        size = struct.calcsize("iII")
        _, user, _ = struct.unpack("iII", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size))
        if user not in self.users:
            logger.warning("local_connection_refused uid=%s", user)
            writer.transport.abort()

            return

        task = asyncio.create_task(Connection(self.harness, f"local:{user}", reader, writer).serve())
        self._connections.add(task)
        task.add_done_callback(self._connections.discard)
