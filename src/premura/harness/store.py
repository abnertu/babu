"""The SQLite file that keeps each run, its receipts, its events and the session leases."""

import asyncio
import json
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any, NamedTuple
from uuid import uuid4

from premura.harness.models import (
    TERMINAL_STATUSES,
    UNFINISHED_STATUSES,
    RunEvent,
    RunRequest,
    RunState,
    RunStatus,
    UndeliveredRun,
)
from premura.schemas.common import ToolResult
from premura.texts import Text, UserError

# Raise the number with each change of a table, or of a field name or a field type of RunState or ToolResult.
# The store converts nothing: it refuses a file with another number.
SCHEMA_VERSION = 1
TABLES = (
    """CREATE TABLE runs (
        id TEXT PRIMARY KEY,
        principal_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        source TEXT NOT NULL,
        event_id TEXT NOT NULL,
        status TEXT NOT NULL,
        state_json TEXT NOT NULL,
        updated_at REAL NOT NULL,
        attempted INTEGER NOT NULL DEFAULT 0,
        delivered INTEGER NOT NULL DEFAULT 0,
        UNIQUE (source, event_id)
    ) STRICT""",
    "CREATE INDEX runs_by_session ON runs (principal_id, session_id, updated_at)",
    """CREATE TABLE executions (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES runs (id),
        tool_name TEXT NOT NULL,
        writes INTEGER NOT NULL,
        arguments_json TEXT NOT NULL,
        status TEXT NOT NULL,
        result_json TEXT
    ) STRICT""",
    "CREATE INDEX executions_by_run ON executions (run_id)",
    """CREATE TABLE run_events (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT NOT NULL REFERENCES runs (id),
        kind TEXT NOT NULL,
        created_at REAL NOT NULL,
        data_json TEXT NOT NULL
    ) STRICT""",
    "CREATE INDEX run_events_by_run ON run_events (run_id)",
    """CREATE TABLE session_leases (
        principal_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        owner TEXT NOT NULL,
        expires_at REAL NOT NULL,
        PRIMARY KEY (principal_id, session_id)
    ) STRICT""",
)
# `_state` sets this text for a cancelled run without an own text. A transport shows it in its language.
CANCELLED = Text.RUN_CANCELLED.english


class SessionBusyError(UserError):
    def __init__(self) -> None:
        super().__init__(Text.SESSION_BUSY)


class RunCancelled(Exception):
    pass


class SchemaError(ValueError):
    """The file has another schema number."""


class Result(NamedTuple):
    rows: list[sqlite3.Row]
    changed: int
    inserted: int | None


def _is_empty(connection: sqlite3.Connection) -> bool:
    return connection.execute("SELECT 1 FROM sqlite_master").fetchone() is None


def check_schema(path: Path) -> None:
    """Refuse a file of another schema number. Never change the file."""
    if not path.exists():
        return

    # Only a read-only connection leaves the write-ahead log of a killed process alone.
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as connection:
        found = connection.execute("PRAGMA user_version").fetchone()[0]
        if found != SCHEMA_VERSION and (found or not _is_empty(connection)):
            raise SchemaError(
                f"{path} has schema {found}, but this version of Premura needs schema {SCHEMA_VERSION}. "
                "Premura converts no database. Move the file away to start with an empty one."
            )


class Database:
    """One connection in one worker thread, so the statements run one at a time, in the order of the calls."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.connection: sqlite3.Connection | None = None
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="premura-store")

    async def _call[T](self, function: Callable[[], T]) -> T:
        # The shield lets the statement end when its caller is cancelled. A receipt is then never lost.
        return await asyncio.shield(asyncio.get_running_loop().run_in_executor(self._worker, function))

    def _open(self) -> None:
        check_schema(self.path)
        self.connection = connection = sqlite3.connect(self.path, timeout=5, autocommit=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        # Another process can create the tables at the same time.
        connection.execute("BEGIN IMMEDIATE")
        try:
            if _is_empty(connection):
                for statement in TABLES:
                    connection.execute(statement)

                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

        connection.execute("COMMIT")

    async def open(self) -> None:
        await self._call(self._open)

    async def execute(self, sql: str, *parameters: Any) -> Result:
        """Run one statement as its own transaction."""

        def run() -> Result:
            assert self.connection is not None
            cursor = self.connection.execute(sql, parameters)

            return Result(cursor.fetchall(), cursor.rowcount, cursor.lastrowid)

        return await self._call(run)

    def _close(self) -> None:
        if self.connection is not None:
            self.connection.close()

    async def close(self) -> None:
        await self._call(self._close)
        self._worker.shutdown()


class RunStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def _state(row: sqlite3.Row) -> RunState:
        state = RunState.model_validate_json(row["state_json"])
        status = RunStatus(row["status"])
        # `cancel` changes only the column. A run that the runner cancelled keeps its reason.
        if status == RunStatus.CANCELLED != state.status:
            state.content = CANCELLED

        state.status = status

        return state

    async def get(self, run_id: str, principal_id: str) -> RunState:
        rows = (await self.database.execute("SELECT * FROM runs WHERE id = ? AND principal_id = ?", run_id, principal_id)).rows
        if not rows:
            raise UserError(Text.RUN_NOT_FOUND)

        return self._state(rows[0])

    async def by_event(self, source: str, event_id: str, principal_id: str) -> RunState | None:
        rows = (await self.database.execute("SELECT * FROM runs WHERE source = ? AND event_id = ?", source, event_id)).rows
        if not rows:
            return None

        if rows[0]["principal_id"] != principal_id:
            raise UserError(Text.EVENT_OF_ANOTHER)

        return self._state(rows[0])

    async def create(self, state: RunState) -> bool:
        """Save a new run. Return False and change nothing when its source event has a run."""
        request = state.request
        result = await self.database.execute(
            "INSERT INTO runs (id, principal_id, session_id, source, event_id, status, state_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (source, event_id) DO NOTHING",
            state.id,
            request.principal_id,
            request.session_id,
            request.source,
            request.event_id,
            state.status,
            state.model_dump_json(),
            time.time(),
        )

        return result.changed == 1

    async def discard(self, run_id: str) -> None:
        """Forget a run that never began."""
        await self.database.execute("DELETE FROM runs WHERE id = ? AND status = ?", run_id, RunStatus.QUEUED)

    async def save(self, state: RunState) -> None:
        # A run that continues has a new result to deliver.
        result = await self.database.execute(
            "UPDATE runs SET state_json = ?, status = ?, updated_at = ?, delivered = delivered AND NOT ? "
            "WHERE id = ? AND status != ?",
            state.model_dump_json(),
            state.status,
            time.time(),
            state.status in UNFINISHED_STATUSES,
            state.id,
            RunStatus.CANCELLED,
        )
        if result.changed != 1:
            raise RunCancelled

    async def cancel(self, run_id: str, principal_id: str) -> RunState:
        await self.get(run_id, principal_id)
        # A run can finish after the check of its owner. The condition keeps that result.
        await self.database.execute(
            f"UPDATE runs SET status = ?, updated_at = ? WHERE id = ? "
            f"AND status NOT IN ({', '.join('?' * len(TERMINAL_STATUSES))})",
            RunStatus.CANCELLED,
            time.time(),
            run_id,
            *TERMINAL_STATUSES,
        )

        return await self.get(run_id, principal_id)

    async def explain(self, state: RunState) -> None:
        """Save the text of a cancelled run. `save` refuses each change of such a run."""
        await self.database.execute(
            "UPDATE runs SET state_json = ? WHERE id = ? AND status = ?", state.model_dump_json(), state.id, RunStatus.CANCELLED
        )

    async def open_requests(self, source: str) -> list[RunRequest]:
        """Return the requests of a transport whose runs are in work or wait for their owner."""
        statuses = (*UNFINISHED_STATUSES, RunStatus.AWAITING_APPROVAL, RunStatus.AWAITING_INPUT)
        result = await self.database.execute(
            f"SELECT * FROM runs WHERE source = ? AND status IN ({', '.join('?' * len(statuses))}) ORDER BY rowid",
            source,
            *statuses,
        )

        return [self._state(row).request for row in result.rows]

    async def list_runs(self, principal_id: str, limit: int = 20) -> list[RunState]:
        result = await self.database.execute(
            "SELECT * FROM runs WHERE principal_id = ? ORDER BY updated_at DESC LIMIT ?", principal_id, limit
        )

        return [self._state(row) for row in result.rows]

    async def history(self, principal_id: str, session_id: str, ttl: int, limit: int) -> list[RunState]:
        result = await self.database.execute(
            "SELECT * FROM runs WHERE principal_id = ? AND session_id = ? AND status IN (?, ?) AND updated_at >= ? "
            "ORDER BY updated_at DESC LIMIT ?",
            principal_id,
            session_id,
            RunStatus.COMPLETED,
            RunStatus.PARTIAL,
            time.time() - ttl,
            limit,
        )

        return [self._state(row) for row in reversed(result.rows)]

    async def undelivered(self, source: str, session_id: str, before: float) -> list[UndeliveredRun]:
        """Return the undelivered runs of a session that did not change since a time, in the order of their requests."""
        result = await self.database.execute(
            "SELECT * FROM runs WHERE source = ? AND session_id = ? AND NOT delivered AND updated_at < ? ORDER BY rowid",
            source,
            session_id,
            before,
        )

        return [UndeliveredRun(self._state(row), row["updated_at"], bool(row["attempted"])) for row in result.rows]

    async def mark_delivered(self, state: RunState) -> None:
        """Record that the owner got this state. A state that changed in the meantime stays undelivered."""
        await self.database.execute("UPDATE runs SET delivered = 1 WHERE id = ? AND status = ?", state.id, state.status)

    async def mark_attempted(self, run_id: str) -> None:
        """Record that a start of the service continues this run."""
        await self.database.execute("UPDATE runs SET attempted = 1 WHERE id = ?", run_id)

    async def event(self, run_id: str, kind: str, data: dict[str, object] | None = None) -> RunEvent:
        data, now = data or {}, time.time()
        result = await self.database.execute(
            "INSERT INTO run_events (run_id, kind, created_at, data_json) VALUES (?, ?, ?, ?)",
            run_id,
            kind,
            now,
            json.dumps(data, ensure_ascii=False),
        )
        assert result.inserted is not None

        return RunEvent(sequence=result.inserted, run_id=run_id, kind=kind, created_at=now, data=data)

    async def events(self, run_id: str, principal_id: str) -> list[RunEvent]:
        await self.get(run_id, principal_id)
        result = await self.database.execute("SELECT * FROM run_events WHERE run_id = ? ORDER BY sequence", run_id)

        return [
            RunEvent(
                sequence=row["sequence"],
                run_id=run_id,
                kind=row["kind"],
                created_at=row["created_at"],
                data=json.loads(row["data_json"]),
            )
            for row in result.rows
        ]

    async def execution(self, operation_id: str) -> tuple[str, ToolResult | None, bool] | None:
        rows = (await self.database.execute("SELECT * FROM executions WHERE id = ?", operation_id)).rows
        if not rows:
            return None

        result = rows[0]["result_json"]

        return rows[0]["status"], ToolResult.model_validate_json(result) if result else None, bool(rows[0]["writes"])

    async def begin_execution(
        self, operation_id: str, run_id: str, name: str, arguments: dict[str, object], writes: bool
    ) -> None:
        await self.database.execute(
            "INSERT INTO executions (id, run_id, tool_name, writes, arguments_json, status) "
            "VALUES (?, ?, ?, ?, ?, 'started') ON CONFLICT (id) DO NOTHING",
            operation_id,
            run_id,
            name,
            writes,
            json.dumps(arguments, sort_keys=True),
        )

    async def finish_execution(self, operation_id: str, result: ToolResult) -> None:
        await self.database.execute(
            "UPDATE executions SET status = ?, result_json = ? WHERE id = ?",
            "unknown" if result.outcome_unknown else "completed",
            result.model_dump_json(),
            operation_id,
        )

    async def _executions(self, run_id: str) -> list[sqlite3.Row]:
        """Return the executions of a run in the order of its calls."""
        # The ID ends with the number of the call.
        rows = (await self.database.execute("SELECT * FROM executions WHERE run_id = ?", run_id)).rows

        return sorted(rows, key=lambda row: int(row["id"].rpartition(":")[2]))

    async def completed_writes(self, run_id: str) -> list[tuple[str, str, dict[str, object], ToolResult]]:
        """Return the operation ID, tool, arguments and result of each finished write, in order."""
        return [
            (row["id"], row["tool_name"], json.loads(row["arguments_json"]), ToolResult.model_validate_json(row["result_json"]))
            for row in await self._executions(run_id)
            if row["writes"] and row["status"] == "completed"
        ]

    async def write_outcomes(self, run_id: str) -> tuple[list[str], list[str]]:
        """Return the tools of the writes that succeeded, and of those with an unknown result, in order."""
        completed, unknown = [], []
        for row in await self._executions(run_id):
            if not row["writes"]:
                continue

            if row["status"] != "completed":
                unknown.append(row["tool_name"])
            elif ToolResult.model_validate_json(row["result_json"]).success:
                completed.append(row["tool_name"])

        return completed, unknown

    async def receipts(self, run_id: str, principal_id: str) -> list[dict[str, object]]:
        await self.get(run_id, principal_id)

        return [
            {
                "operation_id": row["id"],
                "tool": row["tool_name"],
                "writes": bool(row["writes"]),
                "status": row["status"],
                "arguments": json.loads(row["arguments_json"]),
                "result": json.loads(row["result_json"]) if row["result_json"] else None,
            }
            for row in await self._executions(run_id)
        ]

    async def acquire(self, principal_id: str, session_id: str, ttl: float) -> str:
        owner, now = uuid4().hex, time.time()
        try:
            result = await self.database.execute(
                "INSERT INTO session_leases (principal_id, session_id, owner, expires_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (principal_id, session_id) DO UPDATE SET owner = excluded.owner, expires_at = excluded.expires_at "
                "WHERE expires_at < ?",
                principal_id,
                session_id,
                owner,
                now + ttl,
                now,
            )
        except asyncio.CancelledError:
            # The statement still ends, and the caller never learns the owner.
            await self.release(owner)
            raise

        if result.changed != 1:
            raise SessionBusyError

        return owner

    async def release(self, owner: str) -> None:
        await self.database.execute("DELETE FROM session_leases WHERE owner = ?", owner)

    async def clear_leases(self, principal_prefix: str, session_prefix: str = "") -> None:
        """Forget the leases of one kind of principal and session. Only its transport calls this, before it serves."""
        await self.database.execute(
            "DELETE FROM session_leases WHERE substr(principal_id, 1, length(?)) = ? AND substr(session_id, 1, length(?)) = ?",
            principal_prefix,
            principal_prefix,
            session_prefix,
            session_prefix,
        )
