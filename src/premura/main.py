import argparse
import asyncio
import json
import logging
import os
import signal
import sqlite3
from pathlib import Path

from premura import __version__
from premura.bootstrap import database_path, open_harness, open_store
from premura.config import ApplicationConfig, config_directory, default_config_path
from premura.harness.runner import RunRunner
from premura.harness.store import RunStore, SessionBusyError, check_schema
from premura.plugins.cli import principal_id, progress, request
from premura.plugins.loader import PluginConfiguration

COMMANDS = {
    "run": "Start the Discord transport.",
    "chat": "Send one message. The model can execute the enabled tools.",
    "check-config": "Validate the configuration. It contacts no service.",
    "check-runtime": "Validate the configuration, the credentials of the enabled plugins and the schema of the database. "
    "It contacts no service.",
    "runs": "List the ID, the status and the session of your 20 most recent runs.",
    "show": "Print the saved state of a run.",
    "resume": "Continue a run that was interrupted or that waits for you.",
    "cancel": "Cancel a run. Completed external actions stay.",
}


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="premura", description="Self-hosted personal agent.")
    result.add_argument("--version", action="version", version=f"Premura {__version__}")
    commands = result.add_subparsers(dest="command", required=True)
    for name, summary in COMMANDS.items():
        command = commands.add_parser(name, help=summary, description=summary)
        command.add_argument(
            "--config",
            type=Path,
            default=default_config_path(),
            help="configuration file; default: $XDG_CONFIG_HOME/premura/config.toml, or ~/.config/premura/config.toml",
        )
        command.add_argument(
            "--env-file", type=Path, help="file with the plugin credentials; default: agent.env beside the default file"
        )
        if name == "chat":
            command.add_argument("message", help="text for the model")
            command.add_argument("--session", default="default", help="session that supplies the history; default: %(default)s")

        if name in {"show", "resume", "cancel"}:
            command.add_argument("run_id", help="run ID that chat and runs print")

        if name == "show":
            inspection = command.add_mutually_exclusive_group()
            inspection.add_argument("--events", action="store_true", help="print the events of the run")
            inspection.add_argument(
                "--receipts", action="store_true", help="print the arguments and full results of its tool calls"
            )

        if name == "resume":
            command.add_argument("--approve", action="store_true", default=None, help="approve the saved operation")
            command.add_argument("--input", help="answer for a run that waits for input")

    return result


async def _show(args: argparse.Namespace, store: RunStore) -> None:
    state = await store.get(args.run_id, principal_id())
    if args.events:
        for event in await store.events(state.id, principal_id()):
            print(event.model_dump_json())
    elif args.receipts:
        print(json.dumps(await store.receipts(state.id, principal_id()), indent=2, ensure_ascii=False))
    else:
        print(state.model_dump_json(indent=2))


async def _use_store(args: argparse.Namespace, store: RunStore) -> None:
    """Run a command that needs neither the model nor the plugin credentials."""
    if args.command == "runs":
        for state in await store.list_runs(principal_id()):
            print(f"{state.id} {state.status} {state.request.session_id}")
    elif args.command == "show":
        await _show(args, store)
    else:
        state = await store.cancel(args.run_id, principal_id())
        if state.status == "cancelled":
            await store.event(state.id, "RunCancelled")

        print(f"[{state.id}] {state.status}\n{state.content}")


async def _serve_discord(config: ApplicationConfig, env_file: Path | None, harness: RunRunner) -> None:
    from premura.plugins.discord.bot import DiscordPlugin
    from premura.plugins.discord.config import DiscordSecrets

    settings = PluginConfiguration(config).discord
    if settings is None or not settings.enabled:
        raise ValueError("Enable the Discord plugin for 'run', or use 'premura chat <message>'")

    async with DiscordPlugin(settings, harness) as plugin:
        await plugin.start(DiscordSecrets.load(env_file).token.get_secret_value())


async def _serve(config: ApplicationConfig, env_file: Path | None, harness: RunRunner) -> None:
    """Serve until the transport ends or the process gets a SIGTERM."""
    # Only one service answers in Discord, so each lease of a Discord user is of a dead process.
    await harness.store.clear_leases("discord:")
    loop = asyncio.get_running_loop()
    service = asyncio.create_task(_serve_discord(config, env_file, harness))
    terminated = asyncio.Event()
    signalled = asyncio.create_task(terminated.wait())
    loop.add_signal_handler(signal.SIGTERM, terminated.set)
    try:
        await asyncio.wait({service, signalled}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # The runs end while the transport and the database are open.
        await harness.stop()
        signalled.cancel()
        service.cancel()
        await asyncio.wait({service})
        loop.remove_signal_handler(signal.SIGTERM)

    if not service.cancelled():
        service.result()


async def execute(args: argparse.Namespace, config: ApplicationConfig, env_file: Path | None) -> None:
    if args.command in {"runs", "show", "cancel"}:
        async with open_store(config) as store:
            await _use_store(args, store)

        return

    async with open_harness(config, env_file) as harness:
        if args.command == "run":
            await _serve(config, env_file, harness)

            return

        if args.command == "chat":
            state = await harness.start(request(args.message, args.session), progress)
        else:
            state = await harness.resume(args.run_id, principal_id(), approved=args.approve, content=args.input, sink=progress)

        print(f"[{state.id}] {state.status}\n{state.content}")


def main() -> None:
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    argument_parser = parser()
    args = argument_parser.parse_args()
    try:
        config = ApplicationConfig.from_toml(args.config)
        plugins = PluginConfiguration(config)
        env_file = args.env_file.expanduser() if args.env_file else None
        if env_file is not None and not env_file.is_file():
            raise ValueError("The specified environment file does not exist")

        if env_file is None and (config_directory() / "agent.env").is_file():
            env_file = config_directory() / "agent.env"

        if args.command == "check-config":
            print("Premura configuration is valid")
            return

        if args.command == "check-runtime":
            plugins.check_secrets(env_file)
            check_schema(database_path(config))
            print("Premura runtime configuration is valid")

            return

        asyncio.run(execute(args, config, env_file))
    except sqlite3.Error:
        argument_parser.error("Cannot access the Premura state database")
    except (ValueError, OSError, SessionBusyError) as exc:
        # Pydantic errors hide input values; environment-file contents and tokens are never logged.
        argument_parser.error(str(exc))


if __name__ == "__main__":
    main()
