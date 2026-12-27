import asyncio
import logging
from pathlib import Path
from typing import Any

import discord
from discord.ext import commands

from babu.harness.models import EventSink, RunEvent, RunRequest, RunState
from babu.harness.runner import RunRunner
from babu.harness.store import SessionBusyError

from .config import DiscordSettings
from .handler import MessageAuthorizer, render_run

logger = logging.getLogger(__name__)
# An emoji file is a GIF, but Discord shows it as a small animation inside the text.
LOADING_PATH = Path(__file__).resolve().parents[2] / "assets/loading.gif"
LOADING_NAME = "babu_loading"
THINKING_WAIT_SECONDS = 10.0


class DiscordPlugin(commands.Bot):
    def __init__(self, settings: DiscordSettings, harness: RunRunner) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!babu ", intents=intents)
        self.authorizer = MessageAuthorizer(settings.guild_id, settings.channel_id, settings.owner_user_ids)
        self.harness = harness
        self._cleanups: set[asyncio.Task[Any]] = set()
        self._loading: str | None = None

    async def setup_hook(self) -> None:
        # The emoji belongs to the application, so it needs no permission in the server.
        try:
            found = [emoji for emoji in await self.fetch_application_emojis() if emoji.name == LOADING_NAME]
            emoji = found[0] if found else await self.create_application_emoji(name=LOADING_NAME, image=LOADING_PATH.read_bytes())
        except Exception:
            # Babu starts without the animation. The typing indicator still shows that it works.
            logger.warning("discord_loading_emoji_failed")
        else:
            self._loading = str(emoji)

    async def on_message(self, message: Any) -> None:
        if not self.authorizer.allows(message) or not message.content.strip():
            return

        thinking: asyncio.Task[Any] | None = None

        async def show_event(event: RunEvent) -> None:
            nonlocal thinking
            # Send in the background: the model call must not wait for Discord.
            if event.kind == "ModelStarted" and thinking is None and self._loading is not None:
                thinking = asyncio.create_task(message.channel.send(self._loading))

        try:
            text = await self._answer(message, show_event)
            chunks = [text[index : index + 1900] for index in range(0, len(text), 1900)]
            if thinking is not None:
                # _replace_thinking owns the message from here; finally must not abandon it.
                pending, thinking = thinking, None
                if await self._replace_thinking(pending, chunks[0]):
                    chunks = chunks[1:]

            for chunk in chunks:
                await message.channel.send(chunk)
        finally:
            if thinking is not None:
                self._abandon(thinking)

    async def _answer(self, message: Any, sink: EventSink) -> str:
        """Run the message and return the reply, or the text of the error."""
        principal = f"discord:{message.author.id}"
        text = message.content.strip()
        try:
            async with message.channel.typing():
                if text.startswith("!babu "):
                    state = await self._command(text[6:], principal, sink)
                else:
                    request = RunRequest(
                        principal_id=principal,
                        session_id=f"{message.guild.id}:{message.channel.id}",
                        source="discord",
                        event_id=str(message.id),
                        content=text,
                    )
                    state = await self.harness.start(request, sink)

            return render_run(state)
        except (ValueError, RuntimeError, SessionBusyError) as exc:
            return str(exc)
        except Exception:
            logger.warning("discord_request_failed")
            return "Request failed. Check the run trace."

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

    async def _command(self, text: str, principal: str, sink: Any) -> RunState:
        parts = text.split(maxsplit=2)
        if len(parts) < 2:
            raise ValueError("Use !babu show/resume/approve/cancel <run-id>, or !babu answer <run-id> <details>.")

        action, run_id = parts[:2]
        if action == "show":
            return await self.harness.store.get(run_id, principal)

        if action == "cancel":
            return await self.harness.cancel(run_id, principal)

        if action == "approve":
            return await self.harness.resume(run_id, principal, approved=True, sink=sink)

        if action == "answer" and len(parts) == 3:
            return await self.harness.resume(run_id, principal, content=parts[2], sink=sink)

        if action == "resume":
            return await self.harness.resume(run_id, principal, sink=sink)

        raise ValueError("Unknown Babu command")
