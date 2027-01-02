"""Generate docs/reference/ from the code, or check that it is current."""

import argparse
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import httpx
from pydantic import BaseModel

from premura.config import ApplicationConfig
from premura.main import parser as premura_parser
from premura.plugins.discord.config import DiscordSecrets, DiscordSettings
from premura.plugins.discord.handler import COMMANDS, PREFIX
from premura.plugins.local.config import LocalSettings
from premura.plugins.notion.client import NotionClient
from premura.plugins.notion.config import NotionSecrets, NotionSettings
from premura.plugins.notion.plugin import NotionPlugin
from premura.tools.registry import ToolRegistry

OUTPUT = Path(__file__).parent.parent / "docs/reference"
COMMAND = "nix develop -c python scripts/generate_reference.py"
HEADER = f"<!-- Generated from the code by `{COMMAND}`. Do not edit. -->\n\n"
LIMITS = {
    "exclusiveMinimum": "more than",
    "minimum": "at least",
    "exclusiveMaximum": "less than",
    "maximum": "at most",
    "minLength": "length at least",
    "maxLength": "length at most",
    "minItems": "items at least",
    "maxItems": "items at most",
}
Schema = dict[str, Any]


def resolve(schema: Schema, root: Schema) -> Schema:
    """Follow a local reference."""
    reference = schema.get("$ref")

    return cast(Schema, root["$defs"][reference.rpartition("/")[2]]) if reference else schema


def variants(schema: Schema, root: Schema) -> list[Schema]:
    """Return the alternatives of a value, without null."""
    return [resolve(item, root) for item in schema.get("anyOf", [schema]) if item.get("type") != "null"]


def type_name(schema: Schema, root: Schema) -> str:
    """Describe the type of a value."""
    names: list[str] = []
    for item in variants(schema, root):
        if "enum" in item:
            names.append(", ".join(f"`{value}`" for value in item["enum"]))
        elif "const" in item:
            names.append(f"`{item['const']}`")
        elif item.get("type") == "array":
            names.append(f"list of {type_name(item['items'], root)}{limits(item['items'], root, ' each')}")
        elif item.get("type") == "object":
            names.append("table")
        else:
            names.append(str(item.get("format") or item["type"]))

    return " or ".join(dict.fromkeys(names))


def number(value: float) -> str:
    """Show a limit without a needless fraction or exponent."""
    return str(int(value)) if value == int(value) else str(value)


def limits(schema: Schema, root: Schema, scope: str = "") -> str:
    """List the limits of a value."""
    found = {**schema, **{key: value for item in variants(schema, root) for key, value in item.items() if key in LIMITS}}

    return "".join(f",{scope} {text} {number(found[key])}" for key, text in LIMITS.items() if key in found)


def cell(text: str) -> str:
    """Escape text for a table cell."""
    return text.replace("|", "\\|").replace("\n", " ")


def default_text(name: str, schema: Schema, required: bool) -> str:
    """Show a default. A rule replaces a value that depends on the environment."""
    if required:
        return "required"

    if "default_rule" in schema:
        return f"`{schema['default_rule']}`"

    value = schema.get("default")
    if value is None and "default" not in schema and type_name(schema, {}) != "table":
        raise ValueError(f"{name}: declare default_rule for a computed default")

    return "none" if value in (None, {}, []) else f"`{json.dumps(value, ensure_ascii=False)}`"


def rows(schema: Schema, root: Schema, prefix: str, seen: set[str]) -> Iterator[str]:
    """Render each setting of a table, then the settings of its tables at their first appearance."""
    for key, field in schema["properties"].items():
        name = f"{prefix}{key}"
        nested = [item for item in variants(field, root) if "properties" in item]
        members = field.get("additionalProperties")
        if isinstance(members, dict) and "properties" in resolve(members, root):
            nested = [resolve(members, root)]
            name += ".<name>"

        if "description" not in field:
            raise ValueError(f"{name}: add a description")

        required = key in schema.get("required", [])
        default = "required" if required else "none" if nested else default_text(name, field, required)
        kind = type_name(field, root) + limits(field, root)
        yield f"| `{name}` | {cell(kind)} | {default} | {cell(field['description'])} |"

        for item in nested:
            if item["title"] not in seen:
                seen.add(item["title"])
                yield from rows(item, root, f"{name}.", seen)


def settings_table(model: type[BaseModel], prefix: str = "") -> str:
    """Render the settings of a model."""
    schema = model.model_json_schema()
    head = "| Setting | Type | Default | Description |\n| --- | --- | --- | --- |\n"

    return head + "\n".join(rows(schema, schema, prefix, set())) + "\n"


def configuration_page() -> str:
    """Render the settings of the application, its plugins and their credentials."""
    page = [
        HEADER + "# Configuration reference\n",
        "The settings of `config.toml`. A dot separates the tables. Premura rejects an unknown setting.\n",
        "A kind of table shows its settings at its first appearance. The later ones have the same settings.\n",
        settings_table(ApplicationConfig),
        "## Discord\n",
        settings_table(DiscordSettings, "plugins.discord."),
        "## Local socket\n",
        settings_table(LocalSettings, "plugins.local."),
        "## Notion\n",
        settings_table(NotionSettings, "plugins.notion."),
        "## Credentials\n",
        "Set these variables in the environment or in the environment file, never in `config.toml`.\n",
        "| Variable | Description |\n| --- | --- |",
    ]
    secrets = [
        f"| `{field.validation_alias}` | {field.description} |"
        for model in (DiscordSecrets, NotionSecrets)
        for field in model.model_fields.values()
    ]

    return "\n".join(page + secrets) + "\n"


def cli_page() -> str:
    """Render the help of each command."""
    # argparse wraps its help to the terminal, so fix the width.
    os.environ.update(COLUMNS="80", NO_COLOR="1")
    root = premura_parser()
    commands = next(action.choices for action in root._actions if isinstance(action.choices, dict))
    page = HEADER + "# Command reference\n\n" + f"```text\n{root.format_help()}```\n"
    for name, command in commands.items():
        page += f"\n## `premura {name}`\n\n```text\n{command.format_help()}```\n"

    return page


def discord_page() -> str:
    """Render the commands of the Discord channel."""
    page = HEADER + "# Discord command reference\n\nAn allowed user controls their own runs with these commands.\n\n"
    page += "| Command | Effect |\n| --- | --- |\n"
    for name, command in COMMANDS.items():
        page += f"| `{PREFIX}{name} {command.arguments}` | {cell(command.effect)} |\n"

    return page


def tools_page() -> str:
    """Render the tools that the model can call."""
    registry = ToolRegistry()
    # The tools need a client to register. This one has no connection.
    offline = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503)))
    NotionPlugin(NotionSettings(), NotionClient("", offline)).register(registry)
    page = HEADER + "# Tool reference\n\nThe model sees these names, descriptions and arguments.\n"
    for definition in registry.definitions():
        schema = definition.parameters
        page += f"\n## `{definition.name}`\n\n{definition.description}\n\nRisk: `{registry.get(definition.name).risk}`\n\n"
        page += "| Argument | Type | Required | Description |\n| --- | --- | --- | --- |\n"
        for name, field in cast(Schema, schema["properties"]).items():
            required = "yes" if name in cast(list[str], schema.get("required", [])) else "no"
            kind = type_name(field, schema) + limits(field, schema)
            # The model gets the limits in the description, too. The type column shows them here.
            description = str(field.get("description", "")).partition("Constraints: ")[0].strip()
            page += f"| `{name}` | {cell(kind)} | {required} | {cell(description)} |\n"

    return page


def main() -> int:
    """Run the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="change no file; fail when a page is stale")
    arguments = parser.parse_args()

    pages = {
        "configuration.md": configuration_page(),
        "cli.md": cli_page(),
        "discord.md": discord_page(),
        "tools.md": tools_page(),
    }
    found = {path.name: path.read_text("utf-8") for path in OUTPUT.glob("*")}
    if arguments.check:
        if found != pages:
            print(f"docs/reference/ is stale; run: {COMMAND}", file=sys.stderr)

        return int(found != pages)

    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name in found.keys() - pages.keys():
        (OUTPUT / name).unlink()

    for name, text in pages.items():
        (OUTPUT / name).write_text(text, "utf-8")

    return 0


if __name__ == "__main__":
    sys.exit(main())
