<!-- Generated from the code by `nix develop -c python scripts/generate_reference.py`. Do not edit. -->

# Configuration reference

The settings of `config.toml`. A dot separates the tables. Premura rejects an unknown setting.

A kind of table shows its settings at its first appearance. The later ones have the same settings.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `harness` | table | none | Limits and behavior of a run. |
| `harness.timezone` | string | `"Asia/Taipei"` | IANA time zone of dates and of the calendar in the prompt. |
| `harness.state_dir` | path | `$XDG_STATE_HOME/premura, or ~/.local/state/premura` | Directory of the SQLite state. It can start with `~`. |
| `harness.instructions_path` | path | none | UTF-8 file that replaces the bundled response preferences. Premura reads it at startup. |
| `harness.language` | `en`, `zh-TW` | `"en"` | Language of the fixed texts that Premura sends to Discord and to the local socket, such as an approval or an error. It does not change the language of the model. A saved run keeps its text. |
| `harness.output_conversion` | `s2t`, `s2tw`, `s2hk` | none | OpenCC conversion for each reply sentence that contains Simplified-only characters. |
| `harness.instructions_max_bytes` | integer, more than 0, at most 1048576 | `32768` | Size limit of the preferences file. |
| `harness.max_model_calls` | integer, more than 0, at most 100 | `6` | Model calls of one run. |
| `harness.max_tool_calls` | integer, more than 0, at most 100 | `10` | Tool calls of one run. |
| `harness.max_input_chars` | integer, more than 0, at most 1000000 | `16000` | Size limit of one user message. |
| `harness.max_context_chars` | integer, more than 0, at most 1000000 | `48000` | Size limit of one model request: messages, reasoning and tool definitions. Session history can fill half of it. The context of the server must hold it and `llm.max_tokens`. |
| `harness.max_tool_result_bytes` | integer, more than 256, at most 1000000 | `32768` | Size limit of a tool result for the model. The receipt keeps all of it. |
| `harness.run_timeout_seconds` | number, more than 0, at most 3600 | `900` | Execution time of one run. Time that a run waits for you does not count. |
| `harness.tool_timeout_seconds` | number, more than 0, at most 600 | `30` | Execution time of one tool call. |
| `harness.history_messages` | integer, at least 0, at most 100 | `20` | Messages of earlier turns that a new run receives. A turn counts as two. |
| `harness.session_ttl_seconds` | integer, more than 0 | `7200` | Age limit of the turns in the history. |
| `harness.approval_ttl_seconds` | integer, more than 0 | `600` | Time that an approval request stays valid. A late approval cancels the run. |
| `llm` | table | required | Model server. |
| `llm.base_url` | uri, length at least 1, length at most 2083 | `"http://127.0.0.1:8080/v1"` | API root of the server. |
| `llm.model` | string, length at least 1 | required | Model name from the `/v1/models` list of the server. |
| `llm.temperature` | number, at least 0, at most 2 | none | Sampling temperature. Without it, the server decides. |
| `llm.max_tokens` | integer, more than 0 | `8192` | Output limit of one model call, reasoning included. The context must have room for it. |
| `llm.timeout_seconds` | number, more than 0 | `600` | Time limit of one model call. The first call can also wait for the model to load. |
| `plugins` | table | none | Settings of each plugin, by its name. |

## Discord

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `plugins.discord.enabled` | boolean | `false` | Load the plugin. |
| `plugins.discord.guild_id` | integer, more than 0 | required | Server that Premura listens to. |
| `plugins.discord.channel_id` | integer, more than 0 | required | Channel that Premura listens to. |
| `plugins.discord.owner_user_ids` | list of integer, each more than 0 | required | Users that can start and control runs. At least one. |

## Local socket

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `plugins.local.enabled` | boolean | `false` | Serve the socket `$XDG_RUNTIME_DIR/premura/acp.sock`. |
| `plugins.local.users` | list of string, each length at least 1 | required | Accounts of this machine that can start and control runs on the socket. At least one. |

## Notion

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `plugins.notion.enabled` | boolean | `false` | Load the plugin. It then needs `default` or `users`. |
| `plugins.notion.default` | table | none | Data sources of each principal without its own. |
| `plugins.notion.default.tasks` | table | required | Tasks. |
| `plugins.notion.default.tasks.data_source_id` | string, length at least 1 | required | ID of the data source. |
| `plugins.notion.default.tasks.properties` | table | none | Property names that override the detection, by the argument that they hold. |
| `plugins.notion.default.finance` | table | required | Transactions. |
| `plugins.notion.default.projects` | table | none | Projects. Without it, the relation of the tasks decides. |
| `plugins.notion.default.categories` | table | none | Categories. Without it, the relation of the transactions decides. |
| `plugins.notion.default.accounts` | table | none | Accounts. Without it, the relation of the transactions decides. |
| `plugins.notion.users.<name>` | table | none | Data sources of one principal, by `discord:<user-id>` or `local:<unix-uid>`. |

## Credentials

Set these variables in the environment or in the environment file, never in `config.toml`.

| Variable | Description |
| --- | --- |
| `DISCORD_TOKEN` | Token of the bot. |
| `NOTION_TOKEN` | Token of the integration. |
