import asyncio
import itertools
import json
import os
import pwd
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest

from premura.bootstrap import open_store
from premura.config import ApplicationConfig
from premura.harness.models import RunState, RunStatus
from premura.main import main
from premura.plugins.cli import request


def test_cli_uses_xdg_config_and_persists_runs_across_processes(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers["Content-Length"])
            payload = json.loads(self.rfile.read(length))
            assert payload["messages"][-1]["content"] == "hello"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps({"choices": [{"message": {"content": "fixture reply"}, "finish_reason": "stop"}]}).encode()
            )

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    directory = tmp_path / "config/premura"
    directory.mkdir(parents=True)
    config = directory / "config.toml"
    config.write_text(f'[llm]\nbase_url = "http://127.0.0.1:{server.server_port}/v1"\nmodel = "fixture"\n')
    env = {**os.environ, "XDG_CONFIG_HOME": str(tmp_path / "config"), "XDG_STATE_HOME": str(tmp_path / "state")}

    # The fixture uses its own loopback endpoint and the dependency's bundled CA defaults.
    # Nix deliberately sets nonexistent CA paths in build environments; host proxy settings
    # and credentials must not influence this isolated endpoint.
    for key in (
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        env.pop(key, None)

    def cli(*args):
        return subprocess.run(
            [sys.executable, "-m", "premura.main", *args], env=env, capture_output=True, text=True, timeout=10, check=True
        )

    try:
        assert "valid" in cli("check-runtime").stdout
        output = cli("chat", "hello").stdout
        assert "completed\nfixture reply" in output
        run_id = re.search(r"\[([a-f0-9]+)\]", output).group(1)
        state = json.loads(cli("show", run_id).stdout)
        assert state["content"] == "fixture reply"
        events = [json.loads(line) for line in cli("show", run_id, "--events").stdout.splitlines()]
        assert [event["kind"] for event in events] == ["RunStarted", "ModelStarted", "RunFinished"]
        assert (tmp_path / "state/premura/premura.db").is_file()
        # Inspection remains available when an enabled integration's credentials are missing.
        config.write_text(
            config.read_text() + "\n[plugins.notion]\nenabled = true\n"
            '[plugins.notion.default.tasks]\ndata_source_id = "fixture-tasks"\n'
            '[plugins.notion.default.finance]\ndata_source_id = "fixture-finance"\n'
        )
        env.pop("NOTION_TOKEN", None)
        assert json.loads(cli("show", run_id).stdout)["id"] == run_id
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


DISCORD = "[plugins.discord]\nenabled = true\nguild_id = 3\nchannel_id = 2\nowner_user_ids = [1]\n"


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    """Run a command in this process, with its own state and a model server that refuses the connection."""
    for variable in ("SSL_CERT_FILE", "SSL_CERT_DIR", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(variable, raising=False)
        monkeypatch.delenv(variable.lower(), raising=False)

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(os, "umask", lambda mask: mask)
    config = tmp_path / "config.toml"
    config.write_text('[llm]\nbase_url = "http://127.0.0.1:9/v1"\nmodel = "fixture"\n')

    def run(command, *args):
        monkeypatch.setattr(sys, "argv", ["premura", command, "--config", str(config), *args])
        main()

        return capsys.readouterr().out

    run.config = config

    return run


def saved_run(config, status, **fields):
    """Create a run with one receipt and return its ID."""

    async def create():
        state = RunState(id=uuid4().hex, request=request("hello", "fixture-session"), status=status, **fields)
        async with open_store(ApplicationConfig.from_toml(config)) as store:
            await store.create(state)
            await store.begin_execution(f"{state.id}:0", state.id, "task", {"title": "fixture"}, True)

        return state.id

    return asyncio.run(create())


def test_cli_lists_inspects_and_cancels_saved_runs(cli):
    finished = saved_run(cli.config, RunStatus.COMPLETED, content="Done")
    waiting = saved_run(cli.config, RunStatus.AWAITING_INPUT)
    assert cli("runs").splitlines() == [f"{waiting} awaiting_input fixture-session", f"{finished} completed fixture-session"]
    receipt = json.loads(cli("show", finished, "--receipts"))
    assert [(item["tool"], item["arguments"]) for item in receipt] == [("task", {"title": "fixture"})]

    # Only the cancellation of an open run leaves an event.
    assert cli("cancel", finished) == f"[{finished}] completed\nDone\n"
    assert cli("show", finished, "--events") == ""
    assert cli("cancel", waiting).startswith(f"[{waiting}] cancelled\n")
    assert json.loads(cli("show", waiting, "--events"))["kind"] == "RunCancelled"


def test_cli_resume_passes_the_answer_and_the_approval(cli):
    waiting = saved_run(cli.config, RunStatus.AWAITING_INPUT)
    assert cli("resume", waiting, "--input", "Use cash").startswith(f"[{waiting}] failed\n")
    messages = json.loads(cli("show", waiting))["messages"]
    assert [message["content"] for message in messages] == ["Use cash"]

    pending = saved_run(cli.config, RunStatus.AWAITING_APPROVAL, approval_expires_at=time.time() + 60)
    with pytest.raises(SystemExit):
        cli("resume", pending)

    cli("resume", pending, "--approve")
    assert json.loads(cli("show", pending))["approved_operations"] == [f"{pending}:0"]


@pytest.mark.parametrize("command", [["check-runtime"], ["runs"], ["run"]])
def test_cli_refuses_a_database_of_another_schema(cli, tmp_path, capsys, command):
    path = tmp_path / "state/premura/premura.db"
    saved_run(cli.config, RunStatus.COMPLETED)
    assert "valid" in cli("check-runtime")
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA user_version=99")

    before = path.read_bytes()
    with pytest.raises(SystemExit) as stopped:
        cli(*command)

    error = capsys.readouterr().err
    assert stopped.value.code != 0
    assert all(part in error for part in (str(path), "has schema 99", "needs schema 1"))
    assert path.read_bytes() == before


def test_cli_run_takes_the_session_of_a_killed_process(cli, monkeypatch):
    message = request("hello", "default").model_copy(update={"principal_id": "discord:1"})

    async def leave_leases():
        async with open_store(ApplicationConfig.from_toml(cli.config)) as store:
            await store.acquire(message.principal_id, "default", 960)
            await store.acquire(request("hello", "default").principal_id, "default", 960)

    asyncio.run(leave_leases())
    with pytest.raises(SystemExit):
        cli("chat", "hello")

    states = []

    async def serve(settings, env_file, harness):
        states.append(await harness.start(message))

    monkeypatch.setattr("premura.main._serve_discord", serve)
    cli.config.write_text(cli.config.read_text() + DISCORD)
    cli("run")
    assert [state.request.principal_id for state in states] == ["discord:1"]
    # A `chat` in another process keeps its session, and its refused request leaves no run.
    with pytest.raises(SystemExit):
        cli("chat", "hello")

    assert cli("runs") == ""


@pytest.mark.parametrize("working", [True, False])
def test_cli_run_ends_in_order_at_a_sigterm(cli, monkeypatch, tmp_path, working):
    def unhandled(*args):
        raise AssertionError("The service has no handler for SIGTERM")

    async def serve(settings, env_file, harness):
        entered = asyncio.Event()

        class WaitingLLM:
            async def chat(self, messages, tools):
                entered.set()
                await asyncio.Event().wait()

        harness.llm = WaitingLLM()
        if working:
            tasks = [asyncio.create_task(harness.start(request(text, "default"))) for text in ("first", "waits for the first")]
            await entered.wait()

        os.kill(os.getpid(), signal.SIGTERM)
        try:
            await asyncio.wait_for(asyncio.Event().wait(), 5)
        finally:
            # The service takes no new run and has none in work when its transport closes.
            assert not working or all(task.done() for task in tasks)
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(harness.start(request("late", "default")), 5)

    monkeypatch.setattr("premura.main._serve_discord", serve)
    cli.config.write_text(cli.config.read_text() + DISCORD)
    previous = signal.signal(signal.SIGTERM, unhandled)
    try:
        cli("run")
    finally:
        signal.signal(signal.SIGTERM, previous)

    with closing(sqlite3.connect(tmp_path / "state/premura/premura.db")) as connection:
        assert connection.execute("SELECT status FROM runs ORDER BY rowid").fetchall() == [("running",), ("queued",)] * working
        assert connection.execute("SELECT * FROM session_leases").fetchall() == []


def test_cli_run_starts_only_an_enabled_discord_plugin(cli, monkeypatch, tmp_path, capsys):
    started = []

    class Transport:
        def __init__(self, settings, harness):
            self.channel = settings.channel_id

        async def __aenter__(self):
            return self

        async def __aexit__(self, *error):
            return None

        async def start(self, token):
            started.append((self.channel, token))

    monkeypatch.setattr("premura.plugins.discord.bot.DiscordPlugin", Transport)
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        cli("run")

    assert "Enable the Discord plugin" in capsys.readouterr().err
    assert started == []

    environment = tmp_path / "synthetic.env"
    environment.write_text("DISCORD_TOKEN=synthetic\n")
    cli.config.write_text(cli.config.read_text() + DISCORD)
    assert cli("run", "--env-file", str(environment)) == ""
    assert started == [(2, "synthetic")]


BOTH = DISCORD + '[plugins.local]\nenabled = true\nusers = ["fixture"]\n'


def test_cli_run_tries_discord_again_while_the_socket_serves(cli, monkeypatch, caplog):
    monkeypatch.setattr("premura.main.DISCORD_RETRY_SECONDS", (0.01, 0.03))
    connected, attempts = asyncio.Event(), []

    async def discord(settings, env_file, harness):
        attempts.append(asyncio.get_running_loop().time())
        if len(attempts) < 5:
            raise OSError("synthetic-secret")

        connected.set()
        await asyncio.Event().wait()

    async def local(settings, harness):
        await asyncio.wait_for(connected.wait(), 5)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(asyncio.Event().wait(), 5)

    monkeypatch.setattr("premura.main._serve_discord", discord)
    monkeypatch.setattr("premura.main._serve_local", local)
    cli.config.write_text(cli.config.read_text() + BOTH)
    cli("run")
    retries = [record.args for record in caplog.records if record.msg.startswith("transport_retry")]
    assert retries == [("discord", "OSError", delay) for delay in (0.01, 0.02, 0.03, 0.03)]
    pauses = [later - earlier for earlier, later in itertools.pairwise(attempts)]
    assert all(pause >= delay - 0.002 for pause, (*_, delay) in zip(pauses, retries, strict=True))
    assert "synthetic-secret" not in caplog.text


@pytest.mark.parametrize("plugins", [DISCORD, BOTH])
def test_cli_run_ends_with_the_failure_of_discord_when_nothing_else_serves(cli, monkeypatch, capsys, plugins):
    monkeypatch.setattr("premura.main.DISCORD_RETRY_SECONDS", (0.01, 0.01))

    async def discord(settings, env_file, harness):
        raise OSError("unavailable")

    async def local(settings, harness):
        await asyncio.sleep(0.05)

    monkeypatch.setattr("premura.main._serve_discord", discord)
    monkeypatch.setattr("premura.main._serve_local", local)
    cli.config.write_text(cli.config.read_text() + plugins)
    with pytest.raises(SystemExit):
        cli("run")

    assert "unavailable" in capsys.readouterr().err


@pytest.mark.parametrize("terminated", [False, True])
def test_cli_run_serves_discord_after_a_failure_of_the_socket(cli, monkeypatch, caplog, terminated):
    """Without a signal, the process ends with the failure when the last transport ends."""
    served = []

    async def discord(settings, env_file, harness):
        while "transport_ended name=local category=OSError" not in caplog.text:
            await asyncio.sleep(0.001)

        served.append((await harness.start(request("hello", "default"))).status)
        if terminated:
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.wait_for(asyncio.Event().wait(), 5)

    async def local(settings, harness):
        raise OSError("unavailable")

    monkeypatch.setattr("premura.main._serve_discord", discord)
    monkeypatch.setattr("premura.main._serve_local", local)
    cli.config.write_text(cli.config.read_text() + BOTH)
    if terminated:
        cli("run")
    else:
        with pytest.raises(SystemExit):
            cli("run")

    assert served == [RunStatus.FAILED]


def test_cli_check_runtime_refuses_an_unknown_account(cli, capsys):
    cli.config.write_text(cli.config.read_text() + '[plugins.local]\nenabled = true\nusers = ["no-such-account"]\n')
    with pytest.raises(SystemExit):
        cli("check-runtime")

    assert "no-such-account" in capsys.readouterr().err


def test_cli_run_serves_the_socket_without_a_token(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text(
        '[llm]\nbase_url = "http://127.0.0.1:9/v1"\nmodel = "fixture"\n'
        f'[plugins.local]\nenabled = true\nusers = ["{pwd.getpwuid(os.getuid()).pw_name}"]\n'
    )
    for variable in ("DISCORD_TOKEN", "NOTION_TOKEN", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(variable, raising=False)

    for variable in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
        monkeypatch.setenv(variable, str(tmp_path))

    process = subprocess.Popen([sys.executable, "-m", "premura.main", "run", "--config", str(config)])
    path = tmp_path / "premura/acp.sock"
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(5)
            for _ in range(1000):
                # The file exists a moment before the process listens.
                if process.poll() is not None or client.connect_ex(str(path)) == 0:
                    break

                time.sleep(0.01)

            client.sendall(b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1}}\n')
            assert json.loads(client.makefile().readline())["result"]["protocolVersion"] == 1
    finally:
        process.terminate()

    assert process.wait(10) == 0
    assert not path.exists()
