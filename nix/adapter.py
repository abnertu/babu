"""Converge the Premura service of an Arch machine. Forma runs this file with its own Python and host_engine."""

from __future__ import annotations

import grp
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypedDict

from host_engine import (
    AdapterContext,
    BaseServiceAdapter,
    Change,
    Conflict,
    Native,
    NotReady,
    atomic_write,
    dump_toml,
    read_managed,
    run_adapter_cli,
    validate,
)

# The token that each plugin needs while it is enabled.
TOKENS = {"discord": "DISCORD_TOKEN", "notion": "NOTION_TOKEN"}


class Manifest(TypedDict):
    """The manifest of module.nix: absolute paths, the settings and the unit."""

    executable: str
    settings: dict[str, Any]
    config: str
    secrets: str
    stateHome: str
    receipt: str
    pending: str
    unit: str
    unitPath: str


def secret_value(value: str) -> str:
    """Return the value of a token. Refuse what systemd and python-dotenv can read in two ways, and never show it."""
    match = re.fullmatch(r"""[ \t]*(["']?)([^\s"'\\#$]+)\1""", value)
    if match is None:
        raise Conflict(
            "A value in the Premura secret configuration must be one word without a quotation mark, a backslash, # or $. "
            "One pair of quotation marks can surround it. A comment needs its own line"
        )

    return match.group(2)


class Premura(BaseServiceAdapter[Manifest]):
    def __init__(
        self,
        desired: Manifest,
        root: Path = Path("/"),
        native: Native | None = None,
        context: AdapterContext | None = None,
    ):
        invocation = context or AdapterContext()
        super().__init__(
            desired=desired,
            root=root,
            native=native or invocation.native(timeout=60),
            context=invocation,
        )

    def required_tokens(self) -> set[str]:
        plugins = self.desired["settings"].get("plugins", {})

        return {token for name, token in TOKENS.items() if plugins.get(name, {}).get("enabled")}

    def validate_secrets(self, path: Path) -> tuple[str, ...]:
        keys: set[str] = set()
        values: list[str] = []
        text = path.read_text()
        # systemd continues a line after a backslash, also in a comment.
        if "\\" in text or re.search(r"[^\n\t -~\u00a1-\U0010ffff]", text):
            raise Conflict("Premura secret configuration must hold no backslash and no control character")

        for line in text.split("\n"):
            stripped = line.strip(" \t")
            if not stripped or stripped.startswith("#"):
                continue

            match = re.fullmatch(r"(DISCORD_TOKEN|NOTION_TOKEN)=(.+)", stripped)
            if not match or match.group(1) in keys:
                raise Conflict("Premura secret configuration can hold DISCORD_TOKEN and NOTION_TOKEN only, one time each")

            keys.add(match.group(1))
            values.append(secret_value(match.group(2)))

        missing = self.required_tokens() - keys
        if missing:
            raise Conflict(f"Premura secret configuration must hold {' and '.join(sorted(missing))}")

        return tuple(values)

    def config_text(self) -> str:
        return dump_toml(self.desired["settings"])

    def preflight(self) -> None:
        prepared = self.path("secrets").exists()
        if not prepared and self.required_tokens():
            if self.path("receipt").exists():
                raise Conflict("prepared Premura secrets are missing")

            raise NotReady(f"{self.path('secrets')} does not exist")

        environment: tuple[str, ...] = ()
        if prepared:
            secrets = self.validate_file("secrets", 0o077)
            self.native = self.native.redacting(*self.validate_secrets(secrets))
            environment = ("--env-file", str(secrets))

        executable = self.desired["executable"]
        # Validate the declared settings before they replace the live file.
        descriptor, candidate = tempfile.mkstemp(suffix=".toml")
        try:
            with os.fdopen(descriptor, "w") as stream:
                stream.write(self.config_text())

            self.run("env", executable, "check-config", "--config", candidate)
            # check-runtime also compares the schema number of the service's database.
            self.run(
                "env",
                f"XDG_STATE_HOME={self.desired['stateHome']}",
                executable,
                "check-runtime",
                "--config",
                candidate,
                *environment,
            )
        finally:
            os.unlink(candidate)

    def write_config(self) -> bool:
        """Write config.toml as root:premura 0640; outside / the test user owns it."""
        if self.root == Path("/"):
            uid, gid = 0, grp.getgrnam("premura").gr_gid
        else:
            uid, gid = os.geteuid(), os.getegid()

        return atomic_write(self.path("config"), self.config_text(), mode=0o640, uid=uid, gid=gid)

    def plan(self) -> list[Change]:
        """What converge would change; preparation and secrets are only checked."""
        try:
            self.preflight()
        except NotReady as error:
            return [Change("-", f"Premura not ready: {error}")]

        config_path = self.path("config")
        current = read_managed(config_path)
        if not current:
            config = Change("+", str(config_path))
        elif current != self.config_text():
            config = Change("~", f"{config_path} (content differs)")
        else:
            config = Change("=", str(config_path))

        unit_path = self.path("unitPath")
        if not unit_path.exists():
            unit = Change("+", str(unit_path))
        elif unit_path.read_text() != self.desired["unit"]:
            unit = Change("~", f"{unit_path} (content differs)")
        else:
            unit = Change("=", str(unit_path))

        changes = [config, unit]
        name = "premura.service"
        if not self.systemd.is_enabled(name):
            changes.append(Change("~", f"enable {name}"))

        if not self.systemd.is_active(name):
            changes.append(Change("~", f"start {name}"))
        elif config.kind != "=" or unit.kind != "=" or self.path("pending").exists():
            changes.append(Change("~", f"restart {name}"))

        if len(changes) == 2 and config.kind == unit.kind == "=":
            changes.append(Change("=", name))

        return changes

    def converge(self) -> None:
        self.preflight()
        retry = self.path("pending").exists()
        self.path("pending").touch()
        # A service without a token needs no preparation, so this directory can be missing.
        self.path("config").parent.mkdir(mode=0o750, exist_ok=True)
        self.ensure_metadata(self.path("config").parent, "root", "premura", 0o750)
        configured = self.write_config()
        changed = self.write_unit(self.path("unitPath"), self.desired["unit"], self.path("receipt"), self.path("pending"))
        if changed:
            self.systemd.daemon_reload()

        if not self.systemd.is_enabled("premura.service"):
            self.systemd.enable("premura.service")

        if not self.systemd.is_active("premura.service"):
            # A unit that used up its start limit refuses a start until systemd forgets the failures.
            self.run("systemctl", "reset-failed", "premura.service", check=False)
            self.systemd.start("premura.service")
        elif changed or configured or retry:
            self.systemd.restart("premura.service")

        self.path("receipt").touch()
        self.path("pending").unlink(missing_ok=True)

    def purge(self) -> None:
        """Retire the service when Premura leaves the declaration or Forma uninstalls.

        The secrets, the state directory and the account stay: they are
        mutable data and credentials that only the operator removes.
        """
        name = "premura.service"
        if self.systemd.is_enabled(name) or self.systemd.is_active(name):
            self.systemd.disable(name, now=True)

        unit = self.path("unitPath")
        if unit.exists():
            unit.unlink()
            self.systemd.daemon_reload()

        self.path("config").unlink(missing_ok=True)
        for marker in ("receipt", "pending"):
            self.path(marker).unlink(missing_ok=True)


def load(desired: Mapping[str, object], context: AdapterContext) -> Premura:
    return Premura(validate(Manifest, desired, "Premura manifest"), context=context)


def main() -> int:
    return run_adapter_cli(load, name="Premura")


if __name__ == "__main__":
    raise SystemExit(main())
