<!-- Generated from the code by `nix develop -c python scripts/generate_reference.py`. Do not edit. -->

# Tool reference

The model sees these names, descriptions and arguments.

## `notion_create_task`

Create a Notion task with optional Markdown body.

Risk: `write_safe`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `title` | string, length at least 1, length at most 500 | yes |  |
| `due_at` | date or date-time | no | Due date, or timestamp with its UTC offset, in ISO-8601. |
| `due_end_at` | date or date-time | no | End in the same form as due_at. |
| `status` | `To Do`, `Doing`, `Done` | no |  |
| `priority` | `Low`, `Medium`, `High`, `low`, `medium`, `high` | no |  |
| `project` | table | no | Provide exactly one relation id or name, never both. |
| `parent_task` | table | no | Provide exactly one relation id or name, never both. |
| `assignee_user_ids` | list of string, items at most 20 | no |  |
| `smart_list` | `Someday` | no |  |
| `recur_interval` | integer, at least 1 | no |  |
| `recur_unit` | `Day(s)`, `Week(s)`, `Month(s)`, `Month(s) on the First Weekday`, `Month(s) on the Last Weekday`, `Month(s) on the Last Day`, `Year(s)` | no |  |
| `recur_days` | list of `Monday`, `Tuesday`, `Wednesday`, `Thursday`, `Friday`, `Saturday`, `Sunday` | no |  |
| `description` | string, length at most 2000 | no | Optional short summary shown in the Notion Description property. Omit it when the title is sufficient. |
| `body` | string, length at most 20000 | no | Full task details in Markdown. This becomes the Notion page body. |

## `notion_add_transaction`

Record income or an expense.

Risk: `write_safe`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `title` | string, length at least 1, length at most 500 | yes | Transaction title or description |
| `amount` | number, more than 0 | yes | Positive transaction amount with at most two decimal places. |
| `date` | date | yes | Transaction date (YYYY-MM-DD) |
| `category` | table | no | Category name (e.g. 餐飲, 娛樂) or RelationRef Provide exactly one relation id or name, never both. |
| `account` | table | no | Account name (e.g. 現金, 信用卡) or RelationRef Provide exactly one relation id or name, never both. |
| `type` | `Income`, `Expense` | no |  |

## `notion_list_tasks`

List the principal's Notion tasks, unfinished ones by default. Call it for every question about the user's tasks, to-dos or schedule; the conversation does not contain them. State each task's status in the reply.

Risk: `read`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `state` | `unfinished`, `doing`, `done` | no | unfinished: 待辦/未完成, To Do and Doing (default); doing: 進行中; done: 已完成 |
| `due_from` | date | no | Earliest due date, inclusive (YYYY-MM-DD) |
| `due_to` | date | no | Latest due date, inclusive (YYYY-MM-DD) |
| `limit` | integer, at least 1, at most 100 | no |  |
| `start_cursor` | string | no |  |

## `notion_query_expenses`

Query the principal's transactions. Call it for every question about the user's income, spending or balances; the conversation does not contain them.

Risk: `read`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `start_date` | date | no |  |
| `end_date` | date | no |  |
| `type` | `Income`, `Expense` | no |  |
| `limit` | integer, at least 1, at most 100 | no |  |
| `start_cursor` | string | no |  |

## `notion_search`

Search configured Notion data sources by title. The result has no dates and no amounts. Before a delete, get them from notion_list_tasks, notion_get_task or notion_query_expenses.

Risk: `read`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `query` | string, length at least 1, length at most 500 | yes |  |
| `database` | `tasks`, `projects`, `transactions`, `categories`, `accounts` | no |  |
| `limit` | integer, at least 1, at most 25 | no |  |

## `notion_get_task`

Get the properties and the Markdown body of one task. `incomplete` says that the body continues after the returned part.

Risk: `read`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | uuid | yes | ID of the item, from a tool result of this run |

## `notion_update_task`

Change properties of one existing task, such as its status, title or due date. Find its ID first with notion_list_tasks or notion_search. Give only the properties that change; the others stay. When more than one item fits the request, change none and ask the user which one.

Risk: `write_safe`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | uuid | yes | ID of the item, from a tool result of this run |
| `title` | string, length at least 1, length at most 500 | no |  |
| `due_at` | date or date-time | no | Due date, or timestamp with its UTC offset, in ISO-8601. |
| `due_end_at` | date or date-time | no | End in the same form as due_at. |
| `status` | `To Do`, `Doing`, `Done` | no |  |
| `priority` | `Low`, `Medium`, `High`, `low`, `medium`, `high` | no |  |
| `project` | table | no | Provide exactly one relation id or name, never both. |
| `parent_task` | table | no | Provide exactly one relation id or name, never both. |
| `assignee_user_ids` | list of string, items at most 20 | no |  |
| `smart_list` | `Someday` | no |  |
| `recur_interval` | integer, at least 1 | no |  |
| `recur_unit` | `Day(s)`, `Week(s)`, `Month(s)`, `Month(s) on the First Weekday`, `Month(s) on the Last Weekday`, `Month(s) on the Last Day`, `Year(s)` | no |  |
| `recur_days` | list of `Monday`, `Tuesday`, `Wednesday`, `Thursday`, `Friday`, `Saturday`, `Sunday` | no |  |
| `description` | string, length at most 2000 | no | Optional short summary shown in the Notion Description property. Omit it when the title is sufficient. |
| `clear` | list of `due`, `due_end`, `priority`, `project`, `parent_task`, `assignee_user_ids`, `smart_list`, `recur_interval`, `recur_unit`, `recur_days`, `description` | no | Properties to empty. Do not also give a new value for them. |

## `notion_update_transaction`

Change properties of one existing transaction, such as its amount or category. Find its ID first with notion_query_expenses. Give only the properties that change; the others stay. When more than one item fits the request, change none and ask the user which one.

Risk: `write_safe`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | uuid | yes | ID of the item, from a tool result of this run |
| `title` | string, length at least 1, length at most 500 | no | Transaction title or description |
| `amount` | number, more than 0 | no | Positive transaction amount with at most two decimal places. |
| `date` | date | no | Transaction date (YYYY-MM-DD) |
| `category` | table | no | Category name (e.g. 餐飲, 娛樂) or RelationRef Provide exactly one relation id or name, never both. |
| `account` | table | no | Account name (e.g. 現金, 信用卡) or RelationRef Provide exactly one relation id or name, never both. |
| `type` | `Income`, `Expense` | no |  |
| `clear` | list of `category`, `account` | no | Properties to empty. Do not also give a new value for them. |

## `notion_edit_task_body`

Change the body of one task: replace one passage, or add text at the end. Before a replacement, read the body with notion_get_task in this run and copy `old` from it.

Risk: `write_safe`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | uuid | yes | ID of the item, from a tool result of this run |
| `old` | string, length at least 1, length at most 2000 | no | Exact passage to replace, copied from the body that notion_get_task returned in this run. It must occur only one time in the body. |
| `new` | string, length at most 20000 | no | Markdown that replaces `old`. Separate blocks with an empty line. An empty text removes the passage. |
| `append` | string, length at least 1, length at most 20000 | no | Markdown to add at the end of the body. Separate blocks with an empty line. Give it without `old` and `new`. |

## `notion_delete_task`

Move one task to the trash of Notion. Find the task first and copy its ID, title and due date. Call the tool without asking the user: Premura asks for the approval. It refuses a task that this run changed.

Risk: `destructive`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | uuid | yes | ID of the item, from a tool result of this run |
| `title` | string, length at most 2000 | yes | Present title of the task |
| `due` | string | yes | Present due date, copied as the tool result shows it, with its time and end. Write `none` when the task has no due date. |

## `notion_delete_transaction`

Move one transaction to the trash of Notion. Find it first with notion_query_expenses and copy its ID, title, date and amount. Call the tool without asking the user: Premura asks for the approval. It refuses a transaction that this run changed.

Risk: `destructive`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `id` | uuid | yes | ID of the item, from a tool result of this run |
| `title` | string, length at most 2000 | yes | Present title of the transaction |
| `date` | string | yes | Present date, copied as the tool result shows it |
| `amount` | number | yes | Present amount |

## `notion_get_database_info`

Inspect schema and available property options.

Risk: `read`

| Argument | Type | Required | Description |
| --- | --- | --- | --- |
| `database` | string | no | Database name or alias to inspect ('finance', 'tasks', 'categories', 'projects', 'accounts') |
| `property` | string | no | Optional property name to get options for (e.g. 'Category', 'Status', 'Type', 'Account', 'Project') |
