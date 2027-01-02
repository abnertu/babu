# Harness execution

The harness is the part of Premura that runs the model and its tools and saves each step. It is the code in `src/premura/harness/`, which imports no transport and no Notion code.
A transport takes the requests of a user: the CLI, Discord or the local socket. The Notion plugin adds tools. `bootstrap.py` and `plugins/loader.py` name each plugin that Premura can load.

## Requests and identities

A transport checks who sends a request. Then it submits `RunRequest(principal_id, session_id, source, event_id, content)`.
The principal is the user that owns the run:

- In Discord, `MessageAuthorizer` checks the server, the channel and the user. The principal is `discord:<user-id>`.
- The CLI uses the account that runs the command. The principal is `local:<uid>`.
- On the local socket, the kernel names the account of the connection. The principal is `local:<uid>`.

No command and no option selects another principal.

A source event, such as one Discord message, belongs to one request. The harness refuses the same event with another text, session or principal.
The history and the lock of a session use the principal and the session ID together. A run can be shown, resumed, approved or cancelled only by its principal.

## Saved steps and receipts

The harness saves each step before the next one starts:

1. It saves the tool calls of a model response before it starts the first tool. It also saves `reasoning_content`, which the next model calls receive.
2. It saves each operation before it calls the tool, with its ID `<run-id>:<tool-index>` and whether the tool writes.
3. It saves the full result, the receipt, before the run goes to the next call.

The model can get a shortened result. `premura show RUN_ID --receipts` prints the full one.
The context character limit counts the messages, the reasoning and the tool definitions.

After an interruption, the harness does this with each operation:

- It uses the receipt of a completed operation and does not repeat the action.
- It repeats an interrupted read.
- It stops at an interrupted write with the status `outcome_unknown`. SQLite and Notion share no transaction, so the harness cannot know whether the write arrived.

The optional Notion mapping `properties.external_id` writes the operation ID into the page, so that you can search for it. Premura does not search for it.

In one process, the requests for one session wait for each other. A lease in the database stops a second process from working on the same session.
The lease ends 60 seconds after the run timeout, so a run reaches its own time limit first. After a crash of a CLI command, resume the run when the lease has ended.
`premura run` clears the leases of the Discord principals at its start, because only one service answers in Discord. A `chat` in work keeps its lease.
The local socket clears the leases of its own sessions, which start with `panel:`.

## Database

One worker thread runs each SQLite statement, in the order of the calls. A statement ends also when its caller is cancelled. So an old state does not replace a newer one, and a cancelled run keeps the receipt of a completed tool.

`SCHEMA_VERSION` in `src/premura/harness/store.py` is the schema number of the file. Raise it with each change of a table, or of a field name or a field type of a stored model. The store converts nothing and refuses a file with another number.

## Start and stop of the service

A SIGTERM closes the harness for new runs and interrupts each run in work. The run stays `running`, its lease goes, and then the database closes. A request that waited for an earlier run of its session is saved as `queued`. The status of the process is 0.

After its first ready event, a Discord client handles the runs of its own channel that an earlier process or an earlier client left:

- It continues a `queued` or `running` run when its principal is a configured owner and the run changed within the last run timeout. The column `attempted` is set before the run continues, so no later start tries it again. The rules for receipts and interrupted writes are the same as for `resume`.
- It names each other interrupted run of an owner in the channel. More than three share a message.
- It sends the text of each run in another state that has no delivery mark. The first line says that it can be a repeat, because Discord cannot tell whether an earlier message arrived.

The column `delivered` says that the channel got the present state. The transport sets it after the last part of the text is sent. A run that continues loses the mark.

The local socket continues no run. Its start cancels each run that an earlier process left in work or waiting, before it listens.

## The local socket

The socket speaks a subset of version 1 of the [Agent Client Protocol](https://agentclientprotocol.com/protocol/v1/overview): JSON-RPC 2.0, with one message in each line.

- The client sends `initialize`, `session/new`, `session/prompt` and `session/cancel`. Premura sends `session/update`, `session/request_permission` and `$/cancel_request`.
- A session, its history, its runs and its approvals belong to one connection. Another connection cannot use them.
- A connection has one open prompt at a time and at most 64 sessions. One more gets an error.
- Premura sends the start and the end of each tool call, and the reply as a whole. It sends no result of a tool.
- An approval request ends at `harness.approval_ttl_seconds`. Only the option `allow-once` approves the operation.
- When a tool asks for input, the response holds `_meta["premura/awaitsInput"]`. The next prompt of the session is the answer.
- A line has at most 1 MiB. Premura closes the connection after a longer one, and when the client reads nothing for 10 seconds.

`session/cancel` and the end of the connection cancel the run at once, also inside a model call or a tool call.
Premura does not wait for a tool that does not stop. The result of its write is then unknown.
The text of the cancelled run names each completed write, and each write with an unknown result.

## Texts and languages

`src/premura/texts.py` holds each fixed text that a person reads, in English and in Traditional Chinese. `harness.language` selects one for all transports.
A run saves its text in that language. A later change of the setting does not change a saved text.

Texts for the model stay in English. So a tool result with a question has an English `error_message`.
`QUESTIONS` names the text for the person by the error code of the result, and its `data` fills the text. Without an entry, the person gets the `error_message`.

## Session history

A new run receives the recent turns of its session that ended as `completed` or `partial`. A turn is the input, the completed writes with their results, and the reply.
Without the writes, a model denies its earlier actions.
Reads stay out, because their results are old.
The history fills only what the system prompt, the tool definitions and the new input leave of half the context character limit. The oldest turns go first.
The other half stays free for the tool results of the run.

## Waiting and stopping

### Approval

A tool with the risk `write_sensitive` or `destructive` needs an approval. The Notion tools that delete an item have the risk `destructive`. The other Notion tools have the risk `read` or `write_safe` and run without one.

- `awaiting_approval` saves the tool call and the time limit of the approval, and does not call the tool. The text of the run shows the arguments.
- An approval is valid for that one operation.
- The harness calls no handler before the approval. So the arguments of a destructive tool must let the user recognize the item, and its handler compares them with the item.
- A rejection or a late approval cancels the run. The time limit holds until the operation starts, also for an approval that was given before a restart.

A run also saves a hash of the tool definitions, their risks, the settings of their plugin and the version of Premura. When one of them changed, the run ends as `failed` instead of continuing. So an old approval does not reach a new destination.

### Input

`awaiting_input` saves the question of a tool and closes the other calls of that model response without running them. Resume with input, and the model writes new arguments.
The time that a run waits does not count. The model calls, the tool calls and the execution time before the wait do count.

### End

When a model response is empty, the harness asks one time for the reply, if a model call is left. A second empty response ends the run with the text `Completed.`.
`harness.output_conversion` converts the final reply before the harness saves it.

`completed`, `partial`, `failed`, `exhausted` and `cancelled` are final.

- `partial` is a final reply after a tool error.
- `exhausted` names the limit that the run reached. It includes the context limit and the output limit that the model server reports. The receipts stay.
- `cancelled` starts no further tool. `premura cancel` and the Discord command wait for the present model call or tool call to end. It cannot undo an action in progress or a completed external write. `premura show RUN_ID --receipts` prints the old values of a change in Notion.

## Plugin contracts

A plugin registers each tool with `ToolRegistry`: a name, a description, a Pydantic schema for the arguments, a risk and an async handler.
The handler receives the validated arguments and an immutable `ExecutionContext` with the principal, the session, the run and the operation ID. It returns a `ToolResult`:

- Set `requires_input` when the user must supply more.
- Set `outcome_unknown` when a write may have arrived.

Premura simplifies the schema for model templates that show only simple types:

- It replaces each local reference with its target and writes a fixed value as an enum.
- It omits null from an optional argument. The model leaves the argument out instead. A required argument that can be null keeps null.
- It repeats limits, such as `maxLength`, in the description.
- It does not repeat a `format` or a minimum length of 1. Name the format in the description of the argument, such as `YYYY-MM-DD`.
- It omits the titles that Pydantic derives from the names.
- It keeps recursive and external references, and it downloads no schema.

Pydantic validates each call against the original schema.

The host creates the client of a plugin, loads credentials only for enabled plugins, and closes the client at the end.
A plugin is trusted code in the process of Premura. The registry limits what the model can call, but it does not sandbox Python code.
A new plugin needs an entry in the loader, and its dependencies in the package.

A transport submits requests and the commands that control a run, and it shows `RunEvent` notifications. An event has a sequence number, a time, a run ID and data of the operation.
An error while a transport shows an event does not change the run or its receipts. When the same source event arrives again, the harness returns the saved run.
The log lines of Premura hold run IDs, event names and error types. They hold no prompt, no tool argument and no credential.

## Validation

The tests use scripted models, fake tools and mock HTTP transports, and call no real service. The CLI tests run the command against a local fake model endpoint, with temporary XDG directories and SQLite files.

Keep tests for these cases:

- an interruption around a write
- duplicate events
- the owner of an approval
- the separation of sessions
- cancellation and time limits
- the size limit of tool results
