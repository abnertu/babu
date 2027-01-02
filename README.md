<!-- Markdown has no centered block and no image width. -->
<!-- rumdl-disable MD033 MD041 -->
<div align="center">

<img src="docs/assets/mascot.svg" width="120" alt="The mascot of Premura, an animal in the form of a speech bubble">

# Premura

Self-hosted personal agent. It saves each run, continues an interrupted run, and stops for your approval. With a local CLI and optional Discord, local socket and Notion plugins.

[![Validate](https://github.com/abnertu/premura/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/abnertu/premura/actions/workflows/validate.yml?query=branch%3Amain)
[![Python](https://img.shields.io/badge/dynamic/toml?url=https%3A%2F%2Fraw.githubusercontent.com%2Fabnertu%2Fpremura%2Fmain%2Fpyproject.toml&query=%24.project%5B%22requires-python%22%5D&label=Python&logo=python&logoColor=white&color=3776AB)](https://www.python.org/)

</div>
<!-- rumdl-enable MD033 MD041 -->

## What it does

- Sends your message to one OpenAI-compatible model endpoint and runs the tools that the model calls.
- Saves each run in SQLite, so an interrupted run continues without a repeat of its completed tool calls.
- Lets the model call only registered tools, with arguments that Pydantic validates.
- Stops a run for an approval, for missing input, or when the result of an external write is unknown.
- Takes requests from the local CLI, from the users that you allow in one Discord channel, and from the accounts that you allow on a Unix socket.
- Adds task and finance tools with the Notion plugin.

## Install

Requirements:

- [Nix](https://nixos.org/) with flakes, on `x86_64-linux`;
- an OpenAI-compatible chat endpoint, such as llama-swap, with a model that supports tool calls.

```bash
git clone https://github.com/abnertu/premura.git premura
cd premura
mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/premura"
cp config.example.toml "${XDG_CONFIG_HOME:-$HOME/.config}/premura/config.toml"
```

Set `base_url` and `model` in the `[llm]` section of the configuration. Premura needs a model name that the server offers.
The example disables each plugin, so local chat needs no Discord or Notion credentials.

Open a shell that has the command `premura`. The flake builds Premura with the Python packages of nixpkgs:

```bash
nix shell .#premura
premura --version
```

The commands below run in this shell.

## Usage

Check the configuration, then send one message:

```bash
premura check-config
premura check-runtime
premura chat 'Hello' --session personal
```

`chat` calls the model and can execute enabled tools. It prints the run ID, the status and the reply.

Inspect your runs:

```bash
premura runs
premura show RUN_ID
premura show RUN_ID --events
premura show RUN_ID --receipts
```

The [command reference](docs/reference/cli.md) lists each command and its options.

Continue or stop a run:

```bash
premura resume RUN_ID
premura resume RUN_ID --input 'Use the cash account'
premura resume RUN_ID --approve
premura cancel RUN_ID
```

| Status | Meaning | Next step |
| --- | --- | --- |
| `queued` or `running` after an interruption | The process stopped before the run ended. | `resume RUN_ID` |
| `awaiting_input` | A tool needs more detail. | `resume RUN_ID --input TEXT` |
| `awaiting_approval` | A tool waits for your decision. | `resume RUN_ID --approve`, or `cancel RUN_ID` |
| `outcome_unknown` | An external write was interrupted. | Inspect the external system, then start a new run. |

An approval applies only to the saved operation and its original arguments.
An approval request expires after 10 minutes by default. An operation that did not start by then cancels its run.
A Notion tool that deletes an item waits for your approval. The other Notion tools run without one, also those that change an item.
A completed write stays completed when its run is cancelled or reaches a limit.
A repeated delivery of the same source event returns the saved run.
After a crash of a CLI command, `resume` works when the session lease has expired: the run timeout plus 60 seconds.

## Configuration

| Content | Default location |
| --- | --- |
| Configuration | `$XDG_CONFIG_HOME/premura/config.toml`, or `~/.config/premura/config.toml` |
| Optional environment file | `agent.env` in the same configuration directory |
| SQLite state | `$XDG_STATE_HOME/premura/premura.db`, or `~/.local/state/premura/premura.db` |

Premura needs no root access when it runs as your account.
Each command accepts `--config PATH` and `--env-file PATH` after its name.
`harness.state_dir` sets a different state directory.
A path that you set can start with `~`.
Premura ignores an XDG variable that holds a relative path.
Premura loads no `.env` file from the working directory.

The [configuration reference](docs/reference/configuration.md) lists each setting with its type, default and limits.
The context of the model server must hold `harness.max_context_chars` and `llm.max_tokens` together.

`runs`, `show` and `cancel` need no model connection and no plugin credentials.

One session belongs to one authenticated principal and one session ID.
A new run receives the recent turns of its session that ended with a reply as history.
By default, the history holds 10 turns from the last two hours. A long history drops its oldest turns.
An older turn leaves the history, but its run record stays in SQLite.

The bundled [response preferences](src/premura/harness/default_preferences.md) tell the model to reply in Taiwanese Traditional Chinese.
`harness.instructions_path` replaces them with a UTF-8 file that Premura reads at startup.
`harness.output_conversion` converts each reply sentence that contains Simplified-only characters to Traditional Chinese.
Other sentences stay unchanged.

`harness.language` selects English (`en`, the default) or Traditional Chinese (`zh-TW`) for the fixed texts of Premura in Discord and on the local socket.
These are, for example, approvals, errors and the end of a run. The CLI prints its own texts in English, but a saved run keeps the language that it was saved in.

## Plugins

Plugins are trusted Python code that ships with Premura. The configuration enables each plugin explicitly.
The model can call only registered tools, and Pydantic validates the arguments of each call.
Premura, not the plugin, asks for the approval, applies the limits and saves the result of each call.

Store each token in the process environment or in the optional `agent.env`.
Set the permissions of `agent.env` to `600`.
Keep credentials out of version control and out of the Nix store.
A disabled plugin needs no credentials.

### Discord

1. Enable `[plugins.discord]`.
2. Set `guild_id`, `channel_id` and the allowed `owner_user_ids`.
3. Provide `DISCORD_TOKEN`.
4. Enable the Message Content Intent for the bot.
5. Give the bot the channel permissions to read messages and send messages.
6. Start the bot:

```bash
premura run
```

A message from an allowed user in that channel starts a run, unless it starts with `!premura`.
While the model runs, Premura shows its mascot at work. The reply replaces it.
Premura adds the emoji `premura_working` to its Discord application at the first start.

At a SIGTERM, Premura interrupts the runs in work and ends. The next start does this work one time:

- It continues each interrupted run of an allowed user, if the run changed within the last run timeout.
- It names each other interrupted run of an allowed user in the channel, so that you can resume it.
- It sends each result that the channel did not get. The first line says that the message can be a repeat.

A start tries to continue a run only one time. So a run that breaks the service does not break the next start.
A run that another version of Premura started, or that had other Notion settings, ends as `failed` instead.

Messages that start with `!premura` control your own runs. The [Discord command reference](docs/reference/discord.md) lists them.

### Local socket

The plugin serves a program on the same machine, such as a desktop panel, over a Unix socket.

1. Enable `[plugins.local]`.
2. Set `users` to the names of the accounts that can connect.
3. Set `XDG_RUNTIME_DIR`. The socket is `$XDG_RUNTIME_DIR/premura/acp.sock`.
4. Run `premura run`.

Each account can open the socket file. Premura asks the kernel for the account of each connection and closes one that `users` does not hold.
This check proves the account, not the program. So each process of an allowed account can ask, and can approve its own runs.

The socket needs no token. [Harness execution](docs/harness.md#the-local-socket) describes its messages, its sessions and its end.

`premura run` serves each enabled transport. When one fails, the log names it, and the other one still serves.
While the socket serves, Premura starts a failed Discord transport again. The delay grows from 5 seconds to 5 minutes.
The process ends when the last transport ends. So without the socket, a failure of Discord ends the process.

### Notion

1. Enable `[plugins.notion]`.
2. Provide `NOTION_TOKEN`.
3. Set the data source IDs in `[plugins.notion.default.tasks]` and `[plugins.notion.default.finance]`.
4. Give the integration access to those databases and to the databases of their relations.
5. Give the integration the capabilities "Read content", "Insert content" and "Update content". A change and a delete need the last one.

The [tool reference](docs/reference/tools.md) lists the tools that the plugin registers.

The name of an item matches also when it differs only in spaces and case. A name that matches as written wins.
For another writing, Premura reads at most 300 similar items of a database. When there are more, it says that it did not check each one.

Premura changes and deletes only tasks and transactions in the data sources of the principal.
A change takes effect at once. `premura show RUN_ID --receipts` prints the old and the new value of each changed property.
For a passage in the body of a task, it prints the old and the new text in the arguments of the call.
An edit of a body adds only tags that format text. It adds no image, because Notion loads the address of an image without a click. It refuses a passage of a synced block, because other pages show it too.

A delete moves the item to the trash of Notion, where you can restore it. Premura cannot restore it.
The approval shows the title and the date of the item, and the amount of a transaction.
Premura deletes nothing when one of these values differs from the item in Notion.
The title can differ in spaces and case, and the approval shows it as the model wrote it. The result shows the title of Notion.
It also refuses to delete an item that the same run changed. A new process does not know the changes of an earlier one.
So this refusal does not work when `premura resume RUN_ID --approve` gives the approval.

The plugin detects the properties of each database. A `properties` table overrides the detection.

Optional `[plugins.notion.users."discord:USER_ID"]` and `[plugins.notion.users."local:UNIX_UID"]` tables give one principal its own data sources.
Each such table sets both `tasks` and `finance`. Other principals use the defaults.
Notion routing does not authorize Discord users.

## Deployment

On an Arch machine that Forma manages, the module of this flake runs the service. [Deployment](docs/deployment.md) tells you how.

On another host, write the service yourself. A user service can use the XDG paths above, and Home Manager can generate the configuration without secrets.
Load secrets at runtime. Keep the SQLite state in writable storage.
The database has a schema number. Each command that needs another number stops and leaves the file unchanged.
Move that file away to start with an empty database.
`check-runtime` makes the same comparison, so run it before you restart the service with a new version.

## Documentation

| Document | Content |
| --- | --- |
| [config.example.toml](config.example.toml) | A small configuration to start from. |
| [Reference](docs/reference/) | Each setting, command and tool, generated from the code. |
| [Deployment](docs/deployment.md) | The service of a machine that Forma manages. |
| [Harness execution](docs/harness.md) | Run recovery, approvals, stopping, and the plugin contracts. |

## License

Copyright (C) 2026 abner. [GPL-3.0-or-later](LICENSE).
