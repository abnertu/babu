# Babu

A self-hosted personal agent harness with durable runs, approvals, a local CLI, and optional Discord and Notion plugins.

[![Validate](https://github.com/abnertu/babu/actions/workflows/check.yml/badge.svg?branch=main)](https://github.com/abnertu/babu/actions/workflows/check.yml?query=branch%3Amain)
[![Python](https://img.shields.io/badge/dynamic/toml?url=https%3A%2F%2Fraw.githubusercontent.com%2Fabnertu%2Fbabu%2Fmain%2Fpyproject.toml&query=%24.project%5B%22requires-python%22%5D&label=Python&logo=python&logoColor=white&color=3776AB)](https://www.python.org/)

## What it does

- Runs a tool-calling loop against an OpenAI-compatible model endpoint on one host.
- Saves each run in SQLite, so an interrupted run continues without a repeat of its completed tool calls.
- Lets the model call only registered tools, with arguments that Pydantic validates.
- Stops a run for an approval, for missing input, or when the result of an external write is unknown.
- Takes requests from the local CLI and from one authorized Discord channel. The Notion plugin adds task and finance tools.

## Install

Requirements:

- Python 3.13 or later, and [uv](https://docs.astral.sh/uv/);
- an OpenAI-compatible chat endpoint, such as llama-swap, with a model that supports tool calls.

```bash
git clone https://github.com/abnertu/babu.git babu
cd babu
uv sync --locked
mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/babu"
cp config.example.toml "${XDG_CONFIG_HOME:-$HOME/.config}/babu/config.toml"
```

Set `base_url` and `model` in the `[llm]` section of the configuration.
The example disables both plugins, so local chat needs no Discord or Notion credentials.

With Nix, the flake builds Babu and its locked dependencies for `x86_64-linux`:

```bash
nix build .#babu
./result/bin/babu --version
```

The commands below use `uv run babu`. With the Nix build, use `./result/bin/babu` instead.

## Usage

Check the configuration, then send one message:

```bash
uv run babu check-config
uv run babu check-runtime
uv run babu chat 'Hello' --session personal
```

- `check-config` validates the configuration and the plugin settings.
- `check-runtime` also checks that each enabled plugin has its credential.
- Neither command contacts an external service.
- `chat` calls the model and can execute enabled tools. It prints the run ID, the status and the reply.

Inspect your runs:

```bash
uv run babu runs
uv run babu show RUN_ID
uv run babu show RUN_ID --events
uv run babu show RUN_ID --receipts
```

`runs` lists the ID, the status and the session of your 20 most recent runs.
`show` prints the saved state of one run, its events, or its tool receipts.

Continue or stop a run:

```bash
uv run babu resume RUN_ID
uv run babu resume RUN_ID --input 'Use the cash account'
uv run babu resume RUN_ID --approve
uv run babu cancel RUN_ID
```

| Status | Meaning | Next step |
| --- | --- | --- |
| `running` after an interruption | The process stopped before the run ended. | `resume RUN_ID` |
| `awaiting_input` | A tool needs more detail. | `resume RUN_ID --input TEXT` |
| `awaiting_approval` | A tool waits for your decision. | `resume RUN_ID --approve`, or `cancel RUN_ID` |
| `outcome_unknown` | An external write was interrupted. | Inspect the external system, then start a new run. |

An approval applies only to the saved operation and its original arguments.
An approval request expires after 10 minutes by default, and a late approval cancels the run.
The bundled Notion tools run without approval. Only a tool that is registered as sensitive or destructive waits for approval.
A completed write stays completed when its run is cancelled or reaches a limit.
A repeated delivery of the same source event returns the saved run.
After a crash, `resume` works when the session lease has expired: the run timeout plus 60 seconds.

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

The `[harness]` section sets these limits:

- the model calls and the tool calls of one run;
- the execution time of a run and of one tool call;
- the size of the input, the context and one tool result;
- the history that a new run receives;
- the time that an approval request stays valid.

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
5. Give the bot the channel permissions to read messages, send messages and attach files.
6. Start the bot:

```bash
uv run babu run
```

An ordinary message from an allowed user in that channel starts a run.
While the model runs, Babu shows an animated thinking message.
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

The plugin registers these tools:

- create a task, with an optional Markdown body;
- record income or an expense;
- list tasks;
- query transactions;
- search the configured data sources by title;
- inspect a schema and its property options.

The plugin detects the properties of each database. A `properties` table overrides the detection.

Optional `[plugins.notion.users."discord:USER_ID"]` and `[plugins.notion.users."local:UNIX_UID"]` tables give one principal its own data sources.
Each such table sets both `tasks` and `finance`. Other principals use the defaults.
Notion routing does not authorize Discord users.

## Model evaluation

`uv run python -m babu.evaluation` runs isolated workflows against a loopback model endpoint that you name.
The evaluator uses the real harness and the real Notion plugin, with mock HTTP, temporary SQLite and the bundled preferences.
It never loads the application configuration or plugin credentials.

## Deployment

The host owns deployment and mutable files.
A user service can use the XDG paths above, and Home Manager can generate the configuration without secrets.
Load secrets at runtime. Keep the SQLite state in writable storage.
Babu 0.2 does not migrate the configuration or the state of an earlier version.

## Documentation

| Document | Content |
| --- | --- |
| [config.example.toml](config.example.toml) | The complete configuration example. |
| [Harness execution](docs/harness.md) | Run recovery, approvals, stopping, and the plugin contracts. |
| [Model evaluation](docs/evaluation.md) | Case files, reports and the review rules of the evaluator. |

## License

[MIT](LICENSE)
