import asyncio
import hashlib
import json
import sqlite3
import threading
from contextlib import closing
from enum import Enum
from typing import get_args

import pytest
from pydantic import BaseModel

from premura.harness.models import RunRequest, RunState, RunStatus
from premura.harness.store import SCHEMA_VERSION, Database, RunStore, SchemaError, SessionBusyError
from premura.schemas.common import ToolResult

SCHEMA_DIGEST = "cf799a05862842d1"


def run(event="event-1", **fields):
    request = RunRequest(principal_id="local:1", session_id="session", source="fixture", event_id=event, content="hello")

    return RunState(id=event, request=request, status=RunStatus.RUNNING, **fields)


class SlowConnection:
    """A connection whose first statement with a marker waits until the test releases it."""

    def __init__(self, connection, marker):
        self.connection, self.marker = connection, marker
        self.entered, self.released = threading.Event(), threading.Event()

    def execute(self, sql, parameters=()):
        if self.marker in str(parameters) and not self.entered.is_set():
            self.entered.set()
            assert self.released.wait(5)

        return self.connection.execute(sql, parameters)

    def close(self):
        self.connection.close()


@pytest.fixture
async def database(tmp_path):
    db = Database(tmp_path / "state.db")
    await db.open()
    yield db
    await db.close()


def slow(database, marker):
    database.connection = SlowConnection(database.connection, marker)

    return database.connection


async def cancel(task):
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_save_of_a_cancelled_caller_never_lands_after_a_later_save(database):
    store = RunStore(database)
    await store.create(run())
    connection = slow(database, "older state")
    older = asyncio.create_task(store.save(run(content="older state")))
    await asyncio.to_thread(connection.entered.wait, 5)
    await cancel(older)
    newer = asyncio.create_task(store.save(run(content="newer state")))
    # Give a second worker the time to overtake.
    await asyncio.sleep(0.05)
    connection.released.set()
    await newer
    assert (await store.get("event-1", "local:1")).content == "newer state"


async def test_receipt_of_a_cancelled_caller_is_saved_after_the_statement_before_it(database):
    store = RunStore(database)
    await store.create(run())
    await store.begin_execution("event-1:0", "event-1", "task", {}, True)
    connection = slow(database, "busy worker")
    busy = asyncio.create_task(store.event("event-1", "busy worker"))
    await asyncio.to_thread(connection.entered.wait, 5)
    receipt = asyncio.create_task(store.finish_execution("event-1:0", ToolResult.ok()))
    await asyncio.sleep(0)
    await cancel(receipt)
    connection.released.set()
    await busy
    assert (await store.execution("event-1:0"))[0] == "completed"


async def test_cancelled_request_for_a_lease_leaves_no_lease(database):
    store = RunStore(database)
    connection = slow(database, "session")
    waiting = asyncio.create_task(store.acquire("local:1", "session", 60))
    await asyncio.to_thread(connection.entered.wait, 5)
    waiting.cancel()
    await asyncio.sleep(0)
    connection.released.set()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    await store.acquire("local:1", "session", 60)


async def test_open_keeps_the_lease_of_another_process_until_it_is_cleared(database):
    await RunStore(database).acquire("local:1", "session", 60)
    other = Database(database.path)
    await other.open()
    try:
        store = RunStore(other)
        with pytest.raises(SessionBusyError):
            await store.acquire("local:1", "session", 60)

        await store.clear_leases("discord:")
        with pytest.raises(SessionBusyError):
            await store.acquire("local:1", "session", 60)

        await store.clear_leases("local:")
        await store.acquire("local:1", "session", 60)
    finally:
        await other.close()


@pytest.mark.parametrize("number", [0, SCHEMA_VERSION + 1])
async def test_file_with_another_schema_number_is_refused_and_unchanged(tmp_path, number):
    path = tmp_path / "state #1.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE runs (id TEXT)")
        connection.execute(f"PRAGMA user_version={number}")
        connection.commit()

    before = path.read_bytes()
    database = Database(path)
    with pytest.raises(SchemaError) as error:
        await database.open()

    await database.close()
    assert str(path) in str(error.value)
    assert f"schema {number}," in str(error.value)
    assert f"schema {SCHEMA_VERSION}." in str(error.value)
    assert path.read_bytes() == before


def type_name(annotation):
    """Name a field type by its own parts, so that a new Pydantic or a moved module changes nothing."""
    parts = [type_name(part) if isinstance(part, type) or get_args(part) else str(part) for part in get_args(annotation)]
    # Python names a union in more than one way.
    name = "union" if type(None) in get_args(annotation) else annotation.__name__
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        parts = [str(member.value) for member in annotation]

    return f"{name}[{', '.join(parts)}]" if parts else name


def models_in(annotation):
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        yield annotation
        for field in annotation.model_fields.values():
            yield from models_in(field.annotation)

    for part in get_args(annotation):
        yield from models_in(part)


async def test_schema_number_changes_with_the_tables_and_the_stored_models(database):
    with closing(sqlite3.connect(database.path)) as connection:
        tables = [
            " ".join(sql.split())
            for (sql,) in connection.execute("SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name")
        ]

    stored = {model.__name__: model for root in (RunState, ToolResult) for model in models_in(root)}
    fields = {
        name: {field: type_name(info.annotation) for field, info in model.model_fields.items()} for name, model in stored.items()
    }
    content = json.dumps([tables, fields], sort_keys=True)
    digest = hashlib.sha256(content.encode()).hexdigest()[:16]
    assert (SCHEMA_VERSION, digest) == (1, SCHEMA_DIGEST), f"raise SCHEMA_VERSION, then record the digest of: {content}"
