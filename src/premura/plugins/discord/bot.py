import asyncio
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import batched
from pathlib import Path
from typing import Any

import discord
from discord.ext import commands

from premura.harness.models import (
    TERMINAL_STATUSES,
    UNFINISHED_STATUSES,
    EventSink,
    RunEvent,
    RunRequest,
    RunState,
    RunStatus,
    UndeliveredRun,
)
from premura.harness.runner import RunRunner, RunSettledError
from premura.texts import Text, UserError

from .config import DiscordSettings
from .handler import PREFIX, MessageAuthorizer, is_cancel, render_run, run_command

logger = logging.getLogger(__name__)
# An emoji file is a GIF, but Discord shows it as a small animation inside the text.
LOADING_PATH = Path(__file__).resolve().parents[2] / "assets/loading.gif"
# Discord keeps the image of an emoji that exists, so a new image needs a new name.
LOADING_NAME = "premura_working"
THINKING_WAIT_SECONDS = 10.0
SEPARATE_NOTICES = 3
IDS_OF_ONE_MESSAGE = 50


def _chunks(text: str) -> list[str]:
    """Split a text at the size limit of a Discord message."""
    return [text[index : index + 1900] for index in range(0, len(text), 1900)]


class DiscordPlugin(commands.Bot):
    def __init__(self, settings: DiscordSettings, harness: RunRunner) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix=PREFIX, intents=intents)
        self.authorizer = MessageAuthorizer(settings.guild_id, settings.channel_id, settings.owner_user_ids)
        self.settings, self.harness = settings, harness
        self._cleanups: set[asyncio.Task[Any]] = set()
        self._working: set[asyncio.Task[Any]] = set()
        self._loading: str | None = None
        self._started, self._recovered = time.time(), False
        # The run that the start continues now, and the final results that it sends.
        self._continuing: str | None = None
        self._continued: set[str] = set()

    async def setup_hook(self) -> None:
        # The emoji belongs to the application, so it needs no permission in the server.
        try:
            found = [emoji for emoji in await self.fetch_application_emojis() if emoji.name == LOADING_NAME]
            emoji = found[0] if found else await self.create_application_emoji(name=LOADING_NAME, image=LOADING_PATH.read_bytes())
        except Exception:
            # Premura starts without the animation. The typing indicator still shows that it works.
            logger.warning("discord_loading_emoji_failed")
        else:
            self._loading = str(emoji)

    @contextmanager
    def _handling(self) -> Iterator[None]:
        """Let `close` end the current task."""
        task = asyncio.current_task()
        assert task is not None
        self._working.add(task)
        try:
            yield
        finally:
            self._working.discard(task)

    async def close(self) -> None:
        # A closed client cannot send a reply. The next client continues the interrupted runs and answers.
        handlers = self._working.copy()
        for task in handlers:
            task.cancel()

        if handlers:
            await asyncio.wait(handlers)

        await super().close()

    async def on_ready(self) -> None:
        with self._handling():
            await self._recover()

    async def _recover(self) -> None:
        """Handle the runs that an earlier client left."""
        # Discord sends this event again after each new session of the gateway.
        if self._recovered:
            return

        self._recovered = True
        channel: Any = self.get_channel(self.settings.channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(self.settings.channel_id)
            except Exception:
                logger.warning("discord_channel_not_found")
                # The next ready event tries again.
                self._recovered = False

                return

        skipped = []
        for run_id in [run.state.id for run in await self._undelivered()]:
            # An owner can control a run while this loop works on an earlier one.
            run = next((run for run in await self._undelivered() if run.state.id == run_id), None)
            if run is None:
                continue

            if run.state.status not in UNFINISHED_STATUSES:
                await self._deliver(channel, run.state, f"{self._text(Text.REPEAT)}\n{self._render(run.state)}")
            elif run.state.request.principal_id in self._owners() and not await self._continue(channel, run):
                skipped.append(run.state)

        await self._announce(channel, skipped)

    def _text(self, text: Text, **values: object) -> str:
        return text.of(self.harness.settings.language, **values)

    def _render(self, state: RunState) -> str:
        return render_run(state, self.harness.settings.language)

    def _owners(self) -> set[str]:
        return {f"discord:{user}" for user in self.settings.owner_user_ids}

    async def _undelivered(self) -> list[UndeliveredRun]:
        """Return the runs that an earlier client left in the configured channel."""
        session = f"{self.settings.guild_id}:{self.settings.channel_id}"

        return await self.harness.store.undelivered("discord", session, self._started)

    async def _continue(self, channel: Any, run: UndeliveredRun) -> bool:
        """Continue an interrupted run and send its result. Return False when only its owner can continue it."""
        if run.attempted or self._started - run.updated_at > self.harness.settings.run_timeout_seconds:
            return False

        self._continuing, started = run.state.id, time.monotonic()
        try:
            state = await self.harness.resume(run.state.id, run.state.request.principal_id, automatic=True)
        except RunSettledError:
            # The command that took the run answers.
            return True
        except Exception as exc:
            logger.warning("discord_resume_failed run_id=%s category=%s", run.state.id, type(exc).__name__)
            return False
        finally:
            self._continuing = None

        # The command that cancelled the run answers.
        if not self._cancelled_since(state, started):
            if state.status in TERMINAL_STATUSES:
                self._continued.add(state.id)

            await self._deliver(channel, state, self._render(state))

        return True

    def _cancelled_since(self, state: RunState, started: float) -> bool:
        """Return whether a command cancelled the run after a time. That command answers."""
        return state.status == RunStatus.CANCELLED and self.harness.cancels.get(state.id, 0.0) >= started

    async def _deliver(self, channel: Any, state: RunState, text: str) -> None:
        """Send the text of a run. Without the mark, the next start sends it again."""
        try:
            for chunk in _chunks(text):
                await channel.send(chunk)

            await self.harness.store.mark_delivered(state)
        except Exception as exc:
            logger.warning("discord_delivery_failed run_id=%s category=%s", state.id, type(exc).__name__)

    async def _announce(self, channel: Any, skipped: list[RunState]) -> None:
        """Name the interrupted runs that wait for a decision of their owner."""
        if len(skipped) <= SEPARATE_NOTICES:
            for state in skipped:
                await self._deliver(channel, state, self._text(Text.INTERRUPTED, run=state.id))

            return

        for states in batched(skipped, IDS_OF_ONE_MESSAGE, strict=False):
            ids = "\n".join(state.id for state in states)
            try:
                await channel.send(self._text(Text.INTERRUPTED_RUNS, runs=ids))
                for state in states:
                    await self.harness.store.mark_delivered(state)
            except Exception as exc:
                logger.warning("discord_delivery_failed category=%s", type(exc).__name__)

    async def on_message(self, message: Any) -> None:
        if not self.authorizer.allows(message) or not message.content.strip():
            return

        with self._handling():
            await self._reply(message)

    async def _reply(self, message: Any) -> None:
        thinking: asyncio.Task[Any] | None = None

        async def show_event(event: RunEvent) -> None:
            nonlocal thinking
            # Send in the background: the model call must not wait for Discord.
            if event.kind == "ModelStarted" and thinking is None and self._loading is not None:
                thinking = asyncio.create_task(message.channel.send(self._loading))

        try:
            text, state = await self._answer(message, show_event)
            chunks = _chunks(text)
            if chunks and thinking is not None:
                # _replace_thinking owns the message from here; finally must not abandon it.
                pending, thinking = thinking, None
                if await self._replace_thinking(pending, chunks[0]):
                    chunks = chunks[1:]

            for chunk in chunks:
                await message.channel.send(chunk)

            if state is not None and state.status not in UNFINISHED_STATUSES:
                await self.harness.store.mark_delivered(state)
        finally:
            if thinking is not None:
                self._abandon(thinking)

    async def _answer(self, message: Any, sink: EventSink) -> tuple[str, RunState | None]:
        """Run the message and return the reply with its run, or the text of the error. No text means that another message answers."""
        principal = f"discord:{message.author.id}"
        text = message.content.strip()
        continuing, started = self._continuing, time.monotonic()
        try:
            async with message.channel.typing():
                if text.startswith(PREFIX):
                    state = await run_command(text.removeprefix(PREFIX), self.harness, principal, sink)
                else:
                    request = RunRequest(
                        principal_id=principal,
                        session_id=f"{message.guild.id}:{message.channel.id}",
                        source="discord",
                        event_id=str(message.id),
                        content=text,
                    )
                    state = await self.harness.start(request, sink)

            # The start sends the result of the run that it continued. This command only waited for it.
            waited = state.id == continuing and state.id in self._continued
            # The command that cancelled the run answers for each message that worked on it.
            cancelled = self._cancelled_since(state, started) and not is_cancel(text)
            if waited or cancelled:
                return "", None

            return self._render(state), state
        except UserError as exc:
            return exc.of(self.harness.settings.language), None
        except Exception:
            logger.warning("discord_request_failed")
            return self._text(Text.REQUEST_FAILED), None

    async def _replace_thinking(self, thinking: asyncio.Task[Any], content: str) -> bool:
        if not await self._settle(thinking):
            return False

        status_message = thinking.result()
        edit = asyncio.ensure_future(status_message.edit(content=content))

        return await self._settle(edit, status_message)

    async def _settle(self, request: asyncio.Future[Any], target: Any = None) -> bool:
        # Never cancel a Discord request: discord.py keeps its global rate-limit
        # gate closed when a request is cancelled during the rate-limit sleep.
        try:
            await asyncio.wait({request}, timeout=THINKING_WAIT_SECONDS)
        except asyncio.CancelledError:
            self._abandon(request, target)
            raise

        if not request.done():
            self._abandon(request, target)

        if not request.done() or request.cancelled() or request.exception() is not None:
            logger.warning("discord_thinking_failed")
            return False

        return True

    def _abandon(self, request: asyncio.Future[Any], target: Any = None) -> None:
        """Delete the thinking message once an abandoned request finishes."""

        def cleanup(done: asyncio.Future[Any]) -> None:
            if done.cancelled():
                return

            if done.exception() is not None:
                logger.warning("discord_thinking_failed")
                if target is None:
                    return

            delete = asyncio.create_task((target or done.result()).delete())
            self._cleanups.add(delete)
            delete.add_done_callback(finish)

        def finish(delete: asyncio.Task[Any]) -> None:
            self._cleanups.discard(delete)
            if not delete.cancelled() and delete.exception() is not None:
                logger.warning("discord_thinking_cleanup_failed")

        request.add_done_callback(cleanup)
