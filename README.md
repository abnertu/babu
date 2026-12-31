# Babu

A self-hosted personal agent harness with durable runs, approvals, a local CLI, and optional Discord and Notion plugins.

[![Validate](https://github.com/abnertu/babu/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/abnertu/babu/actions/workflows/validate.yml?query=branch%3Amain)
[![Python](https://img.shields.io/badge/dynamic/toml?url=https%3A%2F%2Fraw.githubusercontent.com%2Fabnertu%2Fbabu%2Fmain%2Fpyproject.toml&query=%24.project%5B%22requires-python%22%5D&label=Python&logo=python&logoColor=white&color=3776AB)](https://www.python.org/)

## What it does

- Runs a tool-calling loop against an OpenAI-compatible model endpoint on one host.
- Saves each run in SQLite, so an interrupted run continues without a repeat of its completed tool calls.
- Lets the model call only registered tools, with arguments that Pydantic validates.
- Stops a run for an approval, for missing input, or when the result of an external write is unknown.
- Takes requests from the local CLI and from one authorized Discord channel. The Notion plugin adds task and finance tools.

## Install

Requirements:

- [Nix](https://nixos.org/) with flakes, on `x86_64-linux`;
- an OpenAI-compatible chat endpoint, such as llama-swap, with a model that supports tool calls.

```bash
git clone https://github.com/abnertu/babu.git babu
cd babu
mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/babu"
cp config.example.toml "${XDG_CONFIG_HOME:-$HOME/.config}/babu/config.toml"
```

Set `base_url` and `model` in the `[llm]` section of the configuration. Babu needs a model name that the server offers.
The example disables both plugins, so local chat needs no Discord or Notion credentials.

Open a shell that has the command `babu`. The flake builds Babu with the Python packages of nixpkgs:

```bash
nix shell .#babu
babu --version
```

The commands below run in this shell.

## Usage

Check the configuration, then send one message:

```bash
babu check-config
babu check-runtime
babu chat 'Hello' --session personal
```

`chat` calls the model and can execute enabled tools. It prints the run ID, the status and the reply.

Inspect your runs:

```bash
babu runs
babu show RUN_ID
babu show RUN_ID --events
babu show RUN_ID --receipts
```

The [command reference](docs/reference/cli.md) lists each command and its options.

Continue or stop a run:

```bash
babu resume RUN_ID
babu resume RUN_ID --input 'Use the cash account'
babu resume RUN_ID --approve
babu cancel RUN_ID
```

| Status | Meaning | Next step |
| --- | --- | --- |
| `queued` or `running` after an interruption | The process stopped before the run ended. | `resume RUN_ID` |
| `awaiting_input` | A tool needs more detail. | `resume RUN_ID --input TEXT` |
| `awaiting_approval` | A tool waits for your decision. | `resume RUN_ID --approve`, or `cancel RUN_ID` |
| `outcome_unknown` | An external write was interrupted. | Inspect the external system, then start a new run. |

An approval applies only to the saved operation and its original arguments.
An approval request expires after 10 minutes by default. An operation that did not start by then cancels its run.
The bundled Notion tools run without approval. Only a tool that is registered as sensitive or destructive waits for approval.
A completed write stays completed when its run is cancelled or reaches a limit.
A repeated delivery of the same source event returns the saved run.
After a crash of a CLI command, `resume` works when the session lease has expired: the run timeout plus 60 seconds.

## Configuration

| Content | Default location |
| --- | --- |
| Configuration | `$XDG_CONFIG_HOME/babu/config.toml`, or `~/.config/babu/config.toml` |
| Optional environment file | `agent.env` in the same configuration directory |
| SQLite state | `$XDG_STATE_HOME/babu/babu.db`, or `~/.local/state/babu/babu.db` |

Babu needs no root access when it runs as your account.
Each command accepts `--config PATH` and `--env-file PATH` after its name.
`harness.state_dir` sets a different state directory.
A path that you set can start with `~`.
Babu ignores an XDG variable that holds a relative path.
Babu loads no `.env` file from the working directory.

The [configuration reference](docs/reference/configuration.md) lists each setting with its type, default and limits.
The context of the model server must hold `harness.max_context_chars` and `llm.max_tokens` together.

`runs`, `show` and `cancel` need no model connection and no plugin credentials.

One session belongs to one authenticated principal and one session ID.
A new run receives the recent completed turns of its session as history.
By default, the history holds 10 turns from the last two hours. A long history drops its oldest turns.
An older turn leaves the history, but its run record stays in SQLite.

The bundled [response preferences](src/babu/harness/default_preferences.md) require replies in Taiwanese Traditional Chinese.
`harness.instructions_path` replaces them with a UTF-8 file that Babu reads at startup.
`harness.output_conversion` converts each reply sentence that contains Simplified-only characters to Traditional Chinese.
Other sentences stay unchanged.

## Plugins

Plugins are trusted Python code that ships with Babu. The configuration enables each plugin explicitly.
The model can call only registered tools, and Pydantic validates the arguments of each call.
The host controls policy, approval, limits and execution receipts.
Tool definitions show nested arguments and finite choices to simple model templates.
In a tool definition, omission is the empty value of an optional argument.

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
babu run
```

An ordinary message from an allowed user in that channel starts a run.
While the model runs, Babu shows a loading animation. The reply replaces it.
Babu adds the emoji `babu_loading` to its Discord application at the first start.

At a SIGTERM, Babu interrupts the runs in work and ends. The next start does this work one time:

- It continues each interrupted run of an allowed user, if the run changed within the last run timeout.
- It names each other interrupted run of an allowed user in the channel, so that you can resume it.
- It sends each result that the channel did not get. The first line says that the message can be a repeat.

A start tries to continue a run only one time, so a run that breaks the service cannot do it again.

These commands control your own runs:

| Command | Effect |
| --- | --- |
| `!babu show RUN_ID` | Show the saved result of the run. |
| `!babu resume RUN_ID` | Continue an interrupted run. |
| `!babu approve RUN_ID` | Approve the saved operation. |
| `!babu answer RUN_ID details` | Supply the missing input. |
| `!babu cancel RUN_ID` | Cancel the run. |

### Notion

1. Enable `[plugins.notion]`.
2. Provide `NOTION_TOKEN`.
3. Set the data source IDs in `[plugins.notion.default.tasks]` and `[plugins.notion.default.finance]`.
4. Give the integration access to those databases and to the databases of their relations.

The [tool reference](docs/reference/tools.md) lists the tools that the plugin registers.

The plugin detects the properties of each database. A `properties` table overrides the detection.

Optional `[plugins.notion.users."discord:USER_ID"]` and `[plugins.notion.users."local:UNIX_UID"]` tables give one principal its own data sources.
Each such table sets both `tasks` and `finance`. Other principals use the defaults.
Notion routing does not authorize Discord users.

## Deployment

On an Arch machine that Forma manages, the module of this flake runs the service. [Deployment](docs/deployment.md) tells you how.

On another host, write the service yourself. A user service can use the XDG paths above, and Home Manager can generate the configuration without secrets.
Load secrets at runtime. Keep the SQLite state in writable storage.
Babu does not migrate the configuration or the state of an earlier version.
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

[MIT](LICENSE)
