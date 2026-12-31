# Harness execution

The harness owns the lifecycle of a run. CLI and Discord are transport adapters; Notion supplies registered capabilities. Core modules under `src/premura/harness/` depend on neither transport nor Notion. `bootstrap.py` and `plugins/loader.py` compose the explicitly supported plugins.

## Requests and identities

A transport authenticates its caller before submitting `RunRequest(principal_id, session_id, source, event_id, content)`. Discord uses `MessageAuthorizer` for guild/channel/user checks and emits `discord:<user-id>` principals. The CLI uses the current OS user's `local:<uid>` principal. Neither exposes an option to impersonate another principal.

A source event identifies one immutable request. Reuse with different input or ownership is rejected. History and execution locks use both principal and session ID. Showing, resuming, approving, or cancelling a run verifies its owner.

## Checkpoints and receipts

The runner persists each model tool-call batch before starting its tools.
It retains separate `reasoning_content` for subsequent tool turns. The context character limit counts the messages, that reasoning and the tool definitions. Every operation gets a stable `<run-id>:<tool-index>` ID, and its write classification is saved independently of the current plugin set. Its intent is committed before invocation, and its complete result is committed before the run advances its cursor. Full receipts remain in SQLite when model-visible output is shortened; inspect them with `premura show RUN_ID --receipts`.

After an interruption, completed receipts are reused without repeating the corresponding action. An interrupted read can be retried. An interrupted write without a completed receipt stops as `outcome_unknown`; SQLite cannot atomically commit a remote Notion write. The optional Notion `properties.external_id` mapping records the operation ID for manual investigation. Premura does not automatically reconcile uncertain Notion writes or promise exactly-once remote execution.

Same-process requests for one session are serialized. Cross-process session leases reject competing execution. The lease of a crashed CLI command expires after the configured run timeout plus 60 seconds; resume after expiry. `premura run` clears the leases of the Discord principals at its start, because only one service answers in Discord. A `chat` in work keeps its lease. Each active execution has a deadline shorter than its lease.

## Database

One worker thread runs each SQLite statement, in the order of the calls. A statement ends when its caller is cancelled, so an old state never replaces a newer one, and no receipt is lost.

`SCHEMA_VERSION` in `src/premura/harness/store.py` is the schema number of the file. Raise it with each change of a table, or of a field name or a field type of a stored model. The store converts nothing and refuses a file with another number.

## Start and stop of the service

A SIGTERM closes the harness for new runs and interrupts each run in work. The run stays `running`, its lease goes, and then the database closes. A request that waited for an earlier run of its session is saved as `queued`. The status of the process is 0.

After the first ready event of a process, the Discord transport handles the runs of its own channel that an earlier process left:

- It continues a `queued` or `running` run when its principal is a configured owner and the run changed within the last run timeout. The column `attempted` is set before the run continues, so no later start tries it again. The rules for receipts and uncertain writes are the same as for `resume`.
- It names each other interrupted run of an owner in the channel. More than three get one message.
- It sends the text of each run in another state that has no delivery mark. The first line says that it can be a repeat, because Discord cannot tell whether an earlier message arrived.

The column `delivered` says that the channel got the present state. The transport sets it after the last part of the text is sent. A run that continues loses the mark.

## Session history

A new run receives the recent completed turns of its session: the input, the completed writes with their results, and the reply.
Without the writes, a model denies its earlier actions.
Reads stay out, because their results are old.
The history, the new input and the tool definitions together fill at most half of the context character limit.
The oldest turns go first. The other half stays free for the tool results of the run.

## Waiting and stopping

`awaiting_approval` saves the original tool call and approval deadline without invoking the handler. The original arguments are displayed for review. Approval is consumed for that operation only. Tool definitions, risks, application version, and plugin routing bindings are fingerprinted. Changes invalidate continuation instead of applying an old approval to a new destination. Rejection or expiry cancels the run. The expiry holds until the operation starts, also for an approval that was given before a restart. Existing Notion create tools retain their configured safe-write policy; sensitive or destructive registered tools require approval.

`awaiting_input` saves a tool's clarification result and closes the remaining tool-call batch without executing it. Resume with input to let the model produce corrected arguments. Waiting does not consume execution time; model/tool call counters and elapsed execution time survive resumes.

An empty model response gets one system request for the final reply while the model call budget allows it. A second empty response finishes as `Completed.`. The configured output conversion applies to the final model reply before it is stored.

`completed`, `partial`, `failed`, `exhausted`, and `cancelled` are terminal states. `partial` records a final model answer after a tool error. Budget exhaustion preserves successful receipts and reports the limit explicitly. This includes the context and output limits that the model server reports. Cancellation prevents subsequent tool dispatch and cannot undo an action already in flight. It does not roll back completed external writes.

## Plugin contracts

Capability plugins register a Pydantic argument schema, description, risk classification, and async handler with `ToolRegistry`. Handlers receive validated arguments and an immutable `ExecutionContext` containing principal, session, run, and operation IDs. Return `ToolResult`. Mark missing input with `requires_input`. Mark uncertain effects with `outcome_unknown`.

Tool definitions expand local schema references and expose finite choices as enums.
Optional nullable arguments use omission as their canonical empty value.
Required nullable arguments retain their union.
Primitive types and constraint descriptions help templates that display only simple schemas.
Pydantic still validates every call against the original argument schema.
Recursive or external references remain references; the application does not fetch external schemas.

The host constructs plugin clients, loads credentials only for enabled plugins, and closes resources on shutdown. Plugins are trusted code in the application's process; registration controls model access and does not sandbox Python code. New plugins require explicit loader registration and dependencies fixed at build time.

Transport adapters submit requests or authenticated run-control commands and render `RunEvent` notifications. Events carry sequence numbers, timestamps, run IDs, and operation metadata. Presentation failures do not invalidate a committed tool receipt; replayed source events can retrieve the saved result. The owner can inspect run events and receipts. Application logs contain identifiers and error categories, without prompts, tool arguments, or credentials.

## Validation

Exercise the runner with scripted models and fake tools. Use mock HTTP transports for Notion. Preserve coverage for interruption around writes, duplicate events, and approval ownership.
Also cover session isolation, cancellation, deadlines, and bounded output. CLI tests start a local fake model endpoint and run the actual command against temporary XDG directories and SQLite files. Production APIs are excluded from the test suite.
