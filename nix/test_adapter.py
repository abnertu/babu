# pyright: standard
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import adapter
from host_engine import FakeProcess

REAL_RUN = subprocess.run
SOURCE = Path(adapter.__file__)


class FakeRun:
    def __init__(self):
        self.calls: list[tuple[str, ...]] = []
        self.enabled: set[str] = set()
        self.active: set[str] = set()

    def __call__(self, argv, **kwargs):
        argv = (Path(argv[0]).name, *argv[1:])
        self.calls.append(argv)
        output, code = "", 0
        if argv[:3] == ("systemctl", "is-enabled", "--quiet"):
            code = 0 if argv[3] in self.enabled else 1
        elif argv[:3] == ("systemctl", "is-active", "--quiet"):
            code = 0 if argv[3] in self.active else 3
        elif argv[:2] == ("systemctl", "enable"):
            self.enabled.add(argv[2])
        elif argv[:2] in (("systemctl", "start"), ("systemctl", "restart")):
            self.active.add(argv[2])
        elif argv[:2] == ("systemctl", "disable"):
            self.enabled.discard(argv[-1])
            self.active.discard(argv[-1])

        return FakeProcess(output, "", code)


class PremuraTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        for directory in (
            "etc/premura",
            "etc/systemd/system",
            "var/lib/nix-config/arch",
            "bin",
        ):
            (self.root / directory).mkdir(parents=True)

        executable = self.root / "bin/premura"
        executable.touch()
        self.desired: adapter.Manifest = {
            "executable": str(executable),
            "settings": {"llm": {"max_tokens": 4096}, "plugins": {"discord": {"enabled": True}}},
            "config": "/etc/premura/config.toml",
            "secrets": "/etc/premura/agent.env",
            "stateHome": "/var/lib",
            "unitPath": "/etc/systemd/system/premura.service",
            "receipt": "/var/lib/nix-config/arch/premura.ready",
            "pending": "/var/lib/nix-config/arch/premura.pending",
            "unit": "[Service]\nExecStart=/nix/store/premura\n",
        }
        self.fake_run = FakeRun()
        patch = mock.patch("host_engine.native.subprocess.run", self.fake_run)
        patch.start()
        self.addCleanup(patch.stop)

    def write_secrets(self):
        secrets = self.root / "etc/premura/agent.env"
        secrets.write_text("DISCORD_TOKEN=synthetic-discord\nNOTION_TOKEN=synthetic-notion\n")
        secrets.chmod(0o600)

    def subject(self):
        return adapter.Premura(self.desired, root=self.root)

    def test_first_missing_configuration_is_not_ready(self):
        with self.assertRaises(adapter.NotReady):
            self.subject().preflight()

    def test_missing_prepared_configuration_is_drift(self):
        (self.root / "var/lib/nix-config/arch/premura.ready").touch()
        with self.assertRaises(adapter.Conflict):
            self.subject().preflight()

    def test_only_the_tokens_of_enabled_plugins_are_necessary(self):
        self.desired["settings"] = {"plugins": {"discord": {"enabled": False}, "local": {"enabled": True}}}
        (self.root / "etc/premura").rmdir()
        self.subject().converge()
        self.assertIn("premura.service", self.fake_run.active)
        self.assertFalse(any("--env-file" in call for call in self.fake_run.calls))
        self.assertTrue((self.root / "etc/premura/config.toml").exists())

        secrets = self.root / "etc/premura/agent.env"
        secrets.write_text("NOTION_TOKEN=synthetic-notion\n")
        secrets.chmod(0o600)
        self.subject().preflight()
        self.desired["settings"] = {"plugins": {"discord": {"enabled": True}}}
        with self.assertRaisesRegex(adapter.Conflict, "DISCORD_TOKEN"):
            self.subject().preflight()

    def test_invalid_secrets_do_not_enter_diagnostics(self):
        self.write_secrets()
        secrets = self.root / "etc/premura/agent.env"
        for content in (
            "DISCORD_TOKEN=synthetic-private\nUNKNOWN=value\n",
            "DISCORD_TOKEN=${UNAVAILABLE:-synthetic-private}\n",
            'DISCORD_TOKEN="synthetic-private\n',
            # systemd and dotenv read each of these in another way.
            "DISCORD_TOKEN=synthetic-private # note\n",
            'DISCORD_TOKEN="synthetic-private" # note\n',
            r"DISCORD_TOKEN=synthetic-private\n" + "\n",
            r'DISCORD_TOKEN="synthetic-private\n"' + "\n",
            "# note \\\nDISCORD_TOKEN=synthetic-private\n",
            "# note\x0cDISCORD_TOKEN=synthetic-private\n",
            "\u00a0DISCORD_TOKEN=synthetic-private\n",
        ):
            with self.subTest(content=content):
                secrets.write_text(content)
                with self.assertRaises(adapter.Conflict) as raised:
                    self.subject().preflight()

                self.assertNotIn("synthetic-private", str(raised.exception))

        self.assertEqual(self.fake_run.calls, [])

    def test_converges_unit_and_service_idempotently(self):
        self.write_secrets()
        subject = self.subject()
        subject.converge()
        self.assertIn("premura.service", self.fake_run.enabled)
        self.assertIn("premura.service", self.fake_run.active)
        self.assertTrue((self.root / "var/lib/nix-config/arch/premura.ready").exists())
        self.assertFalse((self.root / "var/lib/nix-config/arch/premura.pending").exists())
        unit = self.root / "etc/systemd/system/premura.service"
        before = unit.stat().st_ino
        calls = len(self.fake_run.calls)
        subject.converge()
        self.assertEqual(before, unit.stat().st_ino)
        repeated = self.fake_run.calls[calls:]
        self.assertFalse(any(call[:2] in (("systemctl", "start"), ("systemctl", "restart")) for call in repeated))

    def test_purge_retires_the_service_and_keeps_the_secrets(self):
        self.write_secrets()
        self.subject().converge()
        self.subject().purge()
        self.assertNotIn("premura.service", self.fake_run.enabled | self.fake_run.active)
        self.assertFalse((self.root / "etc/systemd/system/premura.service").exists())
        self.assertFalse((self.root / "etc/premura/config.toml").exists())
        self.assertTrue((self.root / "etc/premura/agent.env").exists())
        self.assertIn(("systemctl", "daemon-reload"), self.fake_run.calls)
        self.assertFalse((self.root / "var/lib/nix-config/arch/premura.ready").exists())

    def test_plan_reports_readiness_config_unit_and_service_then_agrees(self):
        self.assertEqual(self.subject().plan()[0].kind, "-")
        self.write_secrets()
        lines = [f"{c.kind} {c.text}" for c in self.subject().plan()]
        unit = self.root / "etc/systemd/system/premura.service"
        self.assertIn(f"+ {unit}", lines)
        self.assertIn(f"+ {self.root / 'etc/premura/config.toml'}", lines)
        self.assertIn("~ start premura.service", lines)
        self.assertFalse(unit.exists())
        self.subject().converge()
        lines = [f"{c.kind} {c.text}" for c in self.subject().plan()]
        self.assertTrue(all(line.startswith("=") for line in lines), lines)

    def test_settings_change_rewrites_config_and_restarts(self):
        self.write_secrets()
        self.subject().converge()
        self.desired["settings"] = {"llm": {"max_tokens": 16384}}
        calls = len(self.fake_run.calls)
        self.subject().converge()
        config = (self.root / "etc/premura/config.toml").read_text()
        self.assertIn("max_tokens = 16384", config)
        self.assertIn(("systemctl", "restart", "premura.service"), self.fake_run.calls[calls:])

    def test_secrets_that_others_can_read_stop_before_any_change(self):
        self.write_secrets()
        (self.root / "etc/premura/agent.env").chmod(0o640)
        with self.assertRaises(adapter.Conflict):
            self.subject().converge()

        self.assertEqual(self.fake_run.calls, [])
        self.assertFalse((self.root / "etc/premura/config.toml").exists())

    def test_settings_that_premura_refuses_keep_the_live_service(self):
        self.write_secrets()
        self.subject().converge()
        config = self.root / "etc/premura/config.toml"
        before = config.read_text()
        self.desired["settings"] = {"llm": {"max_tokens": 1}}
        calls = len(self.fake_run.calls)

        def refuse(argv, **kwargs):
            if "check-runtime" in argv:
                self.assertIn("XDG_STATE_HOME=/var/lib", argv)
                return FakeProcess("", "schema 99", 2)

            return self.fake_run(argv, **kwargs)

        with (
            mock.patch("host_engine.native.subprocess.run", side_effect=refuse),
            self.assertRaises(adapter.Conflict),
        ):
            self.subject().converge()

        self.assertEqual(config.read_text(), before)
        self.assertFalse([call for call in self.fake_run.calls[calls:] if call[0] == "systemctl"])

    def test_foreign_unit_is_rejected_before_replacement(self):
        self.write_secrets()
        (self.root / "etc/systemd/system/premura.service").write_text("foreign\n")
        with self.assertRaises(adapter.Conflict):
            self.subject().converge()

    def invoke_cli(self, desired, phase, *flags):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps(desired))
        argv = [str(SOURCE), str(manifest), phase, *flags]
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch("host_engine.cli.os.geteuid", return_value=0),
        ):
            return adapter.main()

    def test_cli_factory_validates_manifest_before_any_command(self):
        with self.assertRaises(adapter.Conflict):
            self.invoke_cli({**self.desired, "unknown": "synthetic"}, "plan")

        self.assertEqual(self.fake_run.calls, [])

    def test_cli_context_flags_reach_native_output(self):
        output, errors = io.StringIO(), io.StringIO()

        def probe(subject):
            self.assertTrue(subject.context.color)
            subject.run("probe")

        with (
            mock.patch.object(adapter.Premura, "preflight", probe),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(errors),
        ):
            result = self.invoke_cli(self.desired, "preflight", "--verbose", "--color")

        self.assertEqual(result, 0)
        self.assertIn("+ /usr/bin/probe", errors.getvalue())
        self.assertEqual(self.fake_run.calls, [("probe",)])

    def test_preflight_executes_the_declared_absolute_binary(self):
        self.write_secrets()
        executable = Path(self.desired["executable"])
        executable.write_text(f"#!{sys.executable}\nimport sys\nprint(sys.argv[0])\n")
        executable.chmod(0o755)
        subject = adapter.Premura(self.desired, root=self.root, context=adapter.AdapterContext(verbose=True))
        output = io.StringIO()
        env = shutil.which("env")
        assert env is not None
        with (
            mock.patch("host_engine.native.subprocess.run", side_effect=REAL_RUN),
            mock.patch("host_engine.native.COMMAND_DIRECTORY", str(Path(env).parent) + "/"),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            subject.preflight()

        self.assertIn(str(executable), output.getvalue())

    def test_command_failures_keep_streams_and_redact_secrets_in_both_modes(self):
        self.write_secrets()
        secrets = self.root / "etc/premura/agent.env"
        token = "synthetic-discord"
        for content in (
            "# operator comment\nDISCORD_TOKEN=synthetic-discord\n",
            'DISCORD_TOKEN="synthetic-discord"\n',
            "DISCORD_TOKEN='synthetic-discord'\n",
        ):
            secrets.write_text(content + "NOTION_TOKEN=synthetic-notion\n")
            failures = (
                subprocess.CompletedProcess([], 7, f"public stdout {token}", "public stderr synthetic-notion"),
                subprocess.TimeoutExpired(
                    [],
                    60,
                    output=f"public stdout {token}".encode(),
                    stderr=b"public stderr synthetic-notion",
                ),
                OSError(f"public startup {token} synthetic-notion"),
            )
            for verbose in (False, True):
                for failure in failures:
                    with self.subTest(content=content, verbose=verbose, failure=type(failure).__name__):
                        subject = adapter.Premura(
                            self.desired,
                            root=self.root,
                            context=adapter.AdapterContext(verbose=verbose),
                        )
                        output, errors = io.StringIO(), io.StringIO()

                        def execute(argv, failure=failure, **kwargs):
                            if isinstance(failure, Exception):
                                raise failure

                            return failure

                        with (
                            mock.patch("host_engine.native.subprocess.run", side_effect=execute),
                            contextlib.redirect_stdout(output),
                            contextlib.redirect_stderr(errors),
                            self.assertRaises(adapter.Conflict) as raised,
                        ):
                            subject.preflight()

                        diagnostic = str(raised.exception) + output.getvalue() + errors.getvalue()
                        self.assertNotIn(token, diagnostic)
                        self.assertNotIn("synthetic-notion", diagnostic)
                        self.assertIn("<redacted>", diagnostic)
                        if isinstance(failure, OSError):
                            self.assertIn("public startup", diagnostic)
                        else:
                            self.assertIn("public stdout", diagnostic)
                            self.assertIn("public stderr", diagnostic)

                        if isinstance(failure, subprocess.TimeoutExpired):
                            self.assertIn("timed out after 60s", diagnostic)
                        elif not isinstance(failure, Exception):
                            self.assertIn("exit 7", diagnostic)

    def test_failed_restart_keeps_pending_intent_until_recovery(self):
        self.write_secrets()
        self.subject().converge()
        self.desired["settings"] = {"llm": {"max_tokens": 2048}}

        def fail_restart(argv, **kwargs):
            if argv[:2] == ["/usr/bin/systemctl", "restart"]:
                return FakeProcess("restart output", "restart failure", 1)

            return self.fake_run(argv, **kwargs)

        with (
            mock.patch("host_engine.native.subprocess.run", side_effect=fail_restart),
            self.assertRaises(adapter.Conflict),
        ):
            self.subject().converge()

        pending = self.root / "var/lib/nix-config/arch/premura.pending"
        self.assertTrue(pending.exists())
        calls = len(self.fake_run.calls)
        self.subject().converge()
        self.assertIn(("systemctl", "restart", "premura.service"), self.fake_run.calls[calls:])
        self.assertFalse(pending.exists())


if __name__ == "__main__":
    unittest.main()
