import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from discord import PartialEmoji

from premura.harness.models import RunEvent, RunRequest, RunState, RunStatus
from premura.plugins.discord import bot
from premura.plugins.discord.bot import DiscordPlugin
from premura.plugins.discord.config import DiscordSettings
from premura.plugins.discord.handler import MessageAuthorizer, render_run

LOADING = PartialEmoji(name="premura_working", id=1, animated=True)


def message(user=1, channel=2, guild=3, bot=False, content="hello"):
    @asynccontextmanager
    async def typing():
        yield

    return SimpleNamespace(
        id=100,
        author=SimpleNamespace(id=user, bot=bot),
        channel=SimpleNamespace(id=channel, typing=typing),
        guild=SimpleNamespace(id=guild) if guild else None,
        content=content,
    )


def test_authorizer_checks_all_discord_dimensions():
    auth = MessageAuthorizer(3, 2, [1, 4])
    assert auth.allows(message())
    assert auth.allows(message(user=4))
    assert not auth.allows(message(user=9))
    assert not auth.allows(message(channel=9))
    assert not auth.allows(message(guild=9))
    assert not auth.allows(message(guild=None))
    assert not auth.allows(message(bot=True))


@pytest.mark.parametrize("status", RunStatus)
def test_rendered_run_names_its_status(status):
    request = RunRequest(principal_id="discord:1", session_id="3:2", source="discord", event_id="1", content="hello")
    text = render_run(RunState(id="run", request=request, status=status, content="Reply")).lower()
    words = {
        RunStatus.AWAITING_APPROVAL: "approval required",
        RunStatus.AWAITING_INPUT: "input required",
        RunStatus.OUTCOME_UNKNOWN: "outcome is unknown",
        RunStatus.PARTIAL: "partially completed",
        RunStatus.EXHAUSTED: "limit reached",
        RunStatus.COMPLETED: "reply",
    }
    assert words.get(status, status.value) in text
    assert ("failed" in text) == (status == RunStatus.FAILED)


@pytest.mark.asyncio
async def test_unauthorized_message_never_enters_harness():
    harness = AsyncMock()
    plugin = DiscordPlugin(DiscordSettings(guild_id=3, channel_id=2, owner_user_ids=[1]), harness)
    await plugin.on_message(message(user=9))
    harness.start.assert_not_called()
    harness.store.get.assert_not_called()
    await plugin.close()


def discord_plugin(harness):
    return DiscordPlugin(DiscordSettings(guild_id=3, channel_id=2, owner_user_ids=[1]), harness)


async def ready_plugin(harness, existing=(LOADING,)):
    """Return a plugin after the login, with the emojis that its application has."""
    plugin = discord_plugin(harness)
    plugin.fetch_application_emojis = AsyncMock(return_value=list(existing))
    plugin.create_application_emoji = AsyncMock(return_value=LOADING)
    await plugin.setup_hook()

    return plugin


async def deliver(plugin, msg):
    # Bound the handler so that a blocking regression fails instead of hanging.
    await asyncio.wait_for(plugin.on_message(msg), 5)


def model_run(*events, after=None):
    async def start(request, sink):
        for kind in events:
            await sink(RunEvent(sequence=1, run_id="run", kind=kind))

        if after:
            await after()

        return RunState(id="run", request=request, status=RunStatus.COMPLETED, content="Created")

    return start


@pytest.mark.asyncio
async def test_transport_passes_identity_and_renders_model_progress():
    harness = AsyncMock()
    msg = message()
    status = SimpleNamespace(edit=AsyncMock())
    msg.channel.send = AsyncMock(return_value=status)
    start = model_run("ModelStarted", "ModelStarted")

    async def checked_start(request, sink):
        assert request.principal_id == "discord:1"
        assert request.session_id == "3:2"

        return await start(request, sink)

    harness.start.side_effect = checked_start
    plugin = await ready_plugin(harness)
    await deliver(plugin, msg)
    msg.channel.send.assert_awaited_once_with(str(LOADING))
    status.edit.assert_awaited_once_with(content="Created")
    await plugin.close()


def stored_emoji(name, delete=None):
    """Return an emoji of the application that records its deletion."""
    return SimpleNamespace(name=name, delete=delete or AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("added", [False, True])
async def test_start_replaces_the_old_loading_emoji(added):
    old, other = stored_emoji("premura_loading"), stored_emoji("premura_loading_2")
    plugin = await ready_plugin(AsyncMock(), [other, old, *([LOADING] if added else [])])
    assert [call.kwargs["name"] for call in plugin.create_application_emoji.await_args_list] == [LOADING.name] * (not added)
    old.delete.assert_awaited_once_with()
    other.delete.assert_not_awaited()
    await plugin.close()


@pytest.mark.asyncio
async def test_old_loading_emoji_stays_when_the_new_one_fails():
    old = stored_emoji("premura_loading")
    plugin = discord_plugin(AsyncMock())
    plugin.fetch_application_emojis = AsyncMock(return_value=[old])
    plugin.create_application_emoji = AsyncMock(side_effect=OSError("unavailable"))
    await plugin.setup_hook()
    plugin.create_application_emoji.assert_awaited_once()
    old.delete.assert_not_awaited()
    await plugin.close()


@pytest.mark.asyncio
async def test_model_run_shows_the_new_emoji_after_a_failed_delete(caplog):
    harness = AsyncMock()
    harness.start.side_effect = model_run("ModelStarted")
    msg = message()
    msg.channel.send = AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))
    old = stored_emoji("premura_loading", AsyncMock(side_effect=OSError("unavailable")))
    plugin = await ready_plugin(harness, [old])
    old.delete.assert_awaited_once_with()
    assert [(record.levelname, record.message) for record in caplog.records] == [("WARNING", "discord_old_emoji_delete_failed")]
    await deliver(plugin, msg)
    msg.channel.send.assert_awaited_once_with(str(LOADING))
    await plugin.close()


@pytest.mark.asyncio
async def test_reply_arrives_without_the_loading_emoji():
    harness = AsyncMock()
    harness.start.side_effect = model_run("ModelStarted")
    msg = message()
    msg.channel.send = AsyncMock()
    plugin = discord_plugin(harness)
    plugin.fetch_application_emojis = AsyncMock(side_effect=OSError("unavailable"))
    await plugin.setup_hook()
    await deliver(plugin, msg)
    msg.channel.send.assert_awaited_once_with("Created")
    await plugin.close()


@pytest.mark.asyncio
async def test_model_run_does_not_wait_for_thinking_message(monkeypatch):
    monkeypatch.setattr(bot, "THINKING_WAIT_SECONDS", 0.01)
    harness = AsyncMock()
    msg = message()
    released = asyncio.Event()
    sink_returned = False

    status = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock())

    async def send(content):
        if content == str(LOADING):
            await released.wait()

        return status

    msg.channel.send = AsyncMock(side_effect=send)

    async def start(request, sink):
        nonlocal sink_returned
        await asyncio.wait_for(sink(RunEvent(sequence=1, run_id="run", kind="ModelStarted")), 1)
        sink_returned = True

        return RunState(id="run", request=request, status=RunStatus.COMPLETED, content="Created")

    harness.start.side_effect = start
    plugin = await ready_plugin(harness)
    try:
        await deliver(plugin, msg)
    finally:
        released.set()

    assert sink_returned
    msg.channel.send.assert_any_await("Created")
    await plugin.close()


class Stall:
    """A Discord request that outlives the wait, like one in a rate-limit sleep."""

    def __init__(self, result=None):
        self.result, self.started, self.released, self.cancelled = result, asyncio.Event(), asyncio.Event(), False

    async def __call__(self, *args, **kwargs):
        self.started.set()
        try:
            await self.released.wait()
        except asyncio.CancelledError:
            # Cancelling discord.py in a rate-limit sleep leaves its global gate closed.
            self.cancelled = True
            raise

        return self.result


async def fail(*args, **kwargs):
    raise RuntimeError("discord unavailable")


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["send", "edit"])
async def test_failed_thinking_request_still_delivers_reply(monkeypatch, caplog, failing):
    monkeypatch.setattr(bot, "THINKING_WAIT_SECONDS", 0.01)
    harness = AsyncMock()
    msg = message()
    status = SimpleNamespace(edit=AsyncMock(side_effect=fail if failing == "edit" else None), delete=AsyncMock())

    async def send(content):
        if content == str(LOADING) and failing == "send":
            await fail()

        return status

    msg.channel.send = AsyncMock(side_effect=send)
    harness.start.side_effect = model_run("ModelStarted")
    plugin = await ready_plugin(harness)
    await deliver(plugin, msg)
    msg.channel.send.assert_any_await("Created")
    assert "discord_thinking_failed" in caplog.text
    await plugin.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("stalled", ["send", "edit"])
async def test_stalled_thinking_request_is_abandoned_not_cancelled(monkeypatch, caplog, stalled):
    monkeypatch.setattr(bot, "THINKING_WAIT_SECONDS", 0.01)
    harness = AsyncMock()
    msg = message()
    status = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock())
    stall = Stall(result=status)
    if stalled == "edit":
        status.edit = stall

    async def send(content):
        if content == str(LOADING) and stalled == "send":
            return await stall()

        return status

    msg.channel.send = AsyncMock(side_effect=send)
    harness.start.side_effect = model_run("ModelStarted")
    plugin = await ready_plugin(harness)
    await deliver(plugin, msg)
    msg.channel.send.assert_any_await("Created")
    assert "discord_thinking_failed" in caplog.text
    status.delete.assert_not_awaited()
    stall.released.set()
    await asyncio.wait_for(until(lambda: status.delete.await_count), 1)
    assert not stall.cancelled
    await plugin.close()


async def until(condition):
    while not condition():
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_cancelled_request_deletes_thinking_message_without_cancelling_send():
    harness = AsyncMock()
    msg = message()
    status = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock())
    stall = Stall(result=status)

    async def send(content):
        return await stall() if content == str(LOADING) else status

    msg.channel.send = AsyncMock(side_effect=send)

    async def cancel():
        await asyncio.wait_for(stall.started.wait(), 1)
        raise asyncio.CancelledError

    harness.start.side_effect = model_run("ModelStarted", after=cancel)
    plugin = await ready_plugin(harness)
    with pytest.raises(asyncio.CancelledError):
        await deliver(plugin, msg)

    stall.released.set()
    await asyncio.wait_for(until(lambda: status.delete.await_count), 1)
    assert not stall.cancelled
    await plugin.close()


@pytest.mark.asyncio
async def test_cancelled_reply_deletes_message_that_just_finished():
    harness = AsyncMock()
    msg = message()
    status = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock())
    stall = Stall(result=status)

    async def send(content):
        return await stall() if content == str(LOADING) else status

    msg.channel.send = AsyncMock(side_effect=send)
    harness.start.side_effect = model_run("ModelStarted")
    plugin = await ready_plugin(harness)
    handler = asyncio.create_task(plugin.on_message(msg))
    await asyncio.wait_for(stall.started.wait(), 1)
    for _ in range(5):
        await asyncio.sleep(0)

    # The send finishes in the same loop pass that cancels the waiting reply.
    stall.released.set()
    handler.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(handler, 5)

    await asyncio.wait_for(until(lambda: status.delete.await_count), 1)
    status.edit.assert_not_awaited()
    await plugin.close()


@pytest.mark.asyncio
async def test_cancelled_request_reports_finished_send_failure(caplog):
    harness = AsyncMock()
    msg = message()
    msg.channel.send = AsyncMock(side_effect=fail)

    async def cancel():
        await asyncio.sleep(0.01)
        raise asyncio.CancelledError

    harness.start.side_effect = model_run("ModelStarted", after=cancel)
    plugin = await ready_plugin(harness)
    with pytest.raises(asyncio.CancelledError):
        await deliver(plugin, msg)

    await asyncio.wait_for(until(lambda: "discord_thinking_failed" in caplog.text), 1)
    await plugin.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "reply"),
    [(ValueError("Run not found"), "Run not found"), (OSError("private detail"), "Request failed. Check the run trace.")],
)
async def test_failed_request_explains_only_the_known_errors(error, reply):
    harness = AsyncMock()
    harness.start.side_effect = error
    msg = message()
    msg.channel.send = AsyncMock()
    plugin = discord_plugin(harness)
    await deliver(plugin, msg)
    msg.channel.send.assert_awaited_once_with(reply)
    await plugin.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("thinks", [True, False])
async def test_long_reply_is_split_and_starts_in_the_thinking_message(thinks):
    async def start(request, sink):
        if thinks:
            await sink(RunEvent(sequence=1, run_id="run", kind="ModelStarted"))

        return RunState(id="run", request=request, status=RunStatus.COMPLETED, content="a" * 1900 + "b" * 1900 + "c")

    harness = AsyncMock()
    harness.start.side_effect = start
    status = SimpleNamespace(edit=AsyncMock())
    msg = message()
    msg.channel.send = AsyncMock(return_value=status)
    plugin = await ready_plugin(harness)
    await deliver(plugin, msg)
    edited = [call.kwargs["content"] for call in status.edit.await_args_list]
    sent = [call.args[0] for call in msg.channel.send.await_args_list]
    chunks = ["a" * 1900, "b" * 1900, "c"]
    assert (edited, sent) == ((chunks[:1], [str(LOADING), *chunks[1:]]) if thinks else ([], chunks))
    await plugin.close()
