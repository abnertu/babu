from collections.abc import Awaitable, Callable
from typing import Any, NamedTuple

from premura.harness.models import UNFINISHED_STATUSES, EventSink, RunState, RunStatus
from premura.harness.runner import RunRunner

PREFIX = "!premura "


class Command(NamedTuple):
    """A control of a saved run. `execute` gets the runner, the run ID, the principal, the details and the sink."""

    arguments: str
    effect: str
    execute: Callable[[RunRunner, str, str, str, EventSink], Awaitable[RunState]]


COMMANDS = {
    "show": Command(
        "RUN_ID",
        "Show the saved result of the run.",
        lambda runner, run_id, principal, _, __: runner.store.get(run_id, principal),
    ),
    "resume": Command(
        "RUN_ID",
        "Continue an interrupted run.",
        lambda runner, run_id, principal, _, sink: runner.resume(run_id, principal, sink=sink),
    ),
    "approve": Command(
        "RUN_ID",
        "Approve the saved operation.",
        lambda runner, run_id, principal, _, sink: runner.resume(run_id, principal, approved=True, sink=sink),
    ),
    "answer": Command(
        "RUN_ID DETAILS",
        "Supply the missing input.",
        lambda runner, run_id, principal, details, sink: runner.resume(run_id, principal, content=details, sink=sink),
    ),
    "cancel": Command(
        "RUN_ID",
        "Cancel the run.",
        lambda runner, run_id, principal, _, __: runner.cancel(run_id, principal),
    ),
}


def is_cancel(text: str) -> bool:
    """Return whether a message is the command that cancels a run."""
    return text.startswith(PREFIX) and text.removeprefix(PREFIX).split()[:1] == ["cancel"]


async def run_command(text: str, runner: RunRunner, principal: str, sink: EventSink) -> RunState:
    """Execute the text of a message after the prefix."""
    name, run_id, details = [*text.split(maxsplit=2), "", "", ""][:3]
    command = COMMANDS.get(name)
    if command is None or not run_id or ("DETAILS" in command.arguments and not details):
        usage = ", ".join(f"`{PREFIX}{name} {command.arguments}`" for name, command in COMMANDS.items())
        raise ValueError(f"Use one of these commands: {usage}.")

    return await command.execute(runner, run_id, principal, details, sink)


class MessageAuthorizer:
    def __init__(self, guild_id: int, channel_id: int, owner_user_ids: list[int]) -> None:
        self.guild_id, self.channel_id, self.owner_user_ids = guild_id, channel_id, set(owner_user_ids)

    def allows(self, message: Any) -> bool:
        return (
            not message.author.bot
            and message.guild is not None
            and message.guild.id == self.guild_id
            and message.channel.id == self.channel_id
            and message.author.id in self.owner_user_ids
        )


def render_run(state: RunState) -> str:
    if state.status in UNFINISHED_STATUSES:
        return f"The run is {state.status}. If the service restarted, use `!premura resume {state.id}`.\nRun: {state.id}"

    content = state.content or "Completed."
    if state.status == RunStatus.COMPLETED:
        return content

    prefix = {
        RunStatus.AWAITING_APPROVAL: f"Approval required. Use `!premura approve {state.id}` or `!premura cancel {state.id}`.",
        RunStatus.AWAITING_INPUT: f"Input required. Use `!premura answer {state.id} <details>`.",
        RunStatus.OUTCOME_UNKNOWN: "External outcome is unknown. Inspect the operation before retrying.",
        RunStatus.PARTIAL: "Partially completed; inspect the tool results.",
        RunStatus.CANCELLED: "Cancelled.",
        RunStatus.EXHAUSTED: "Execution limit reached.",
        RunStatus.FAILED: "Failed.",
    }[state.status]

    return f"{prefix}\nRun: {state.id}\n\n{content}"
