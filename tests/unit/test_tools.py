from datetime import date

import pytest

from premura.harness.models import ExecutionContext
from premura.plugins.notion.schemas.expense import AddExpenseArgs
from premura.plugins.notion.schemas.task import CreateTaskArgs
from premura.tools.base import RegisteredTool, ToolRisk
from premura.tools.executor import ToolExecutor
from premura.tools.policy import Policy
from premura.tools.registry import ToolRegistry

CONTEXT = ExecutionContext("local:1", "test", "run", "operation")


@pytest.mark.asyncio
async def test_unknown_tool_is_rejected():
    executor = ToolExecutor(ToolRegistry(), Policy())
    result = await executor.execute("delete_notion_database", {}, CONTEXT)
    assert result.error_code == "UNKNOWN_TOOL"


@pytest.mark.asyncio
async def test_invalid_arguments_do_not_execute():
    called = False

    async def handler(_, context):
        nonlocal called
        called = True

        return None

    registry = ToolRegistry()
    registry.register(RegisteredTool("task", "", CreateTaskArgs, handler, ToolRisk.WRITE_SAFE))
    result = await ToolExecutor(registry, Policy()).execute("task", {"title": ""}, CONTEXT)
    assert result.error_code == "INVALID_ARGUMENTS"
    assert not called


@pytest.mark.asyncio
async def test_sensitive_tools_require_confirmation():
    async def handler(_, context):
        from premura.schemas.common import ToolResult

        return ToolResult.ok()

    registry = ToolRegistry()
    registry.register(RegisteredTool("expense", "", AddExpenseArgs, handler, ToolRisk.WRITE_SENSITIVE))
    args = {"title": "午餐", "amount": 120, "date": date.today().isoformat()}
    result = await ToolExecutor(registry, Policy()).execute("expense", args, CONTEXT)
    assert result.error_code == "CONFIRMATION_REQUIRED"


@pytest.mark.asyncio
async def test_get_database_info_tool_execution():
    from premura.plugins.notion.schemas.query import GetDatabaseInfoArgs

    async def handler(args, context):
        from premura.schemas.common import ToolResult

        return ToolResult.ok({"options": ["餐飲", "娛樂"]})

    registry = ToolRegistry()
    registry.register(
        RegisteredTool(
            "notion_get_database_info",
            "Inspect database",
            GetDatabaseInfoArgs,
            handler,
            ToolRisk.READ,
        )
    )
    result = await ToolExecutor(registry, Policy()).execute(
        "notion_get_database_info", {"database": "finance", "property": "Category"}, CONTEXT
    )
    assert result.success is True
    assert result.data["options"] == ["餐飲", "娛樂"]


def test_tool_parameters_are_flat_and_describe_their_constraints():
    from premura.tools.schema import tool_parameters

    color = {"type": "string", "enum": ["red", "blue"], "description": "A color."}
    nullable = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}
    schema = {
        "$defs": {"Color": color, "a/b~c": {"type": "string", "const": "fixed"}},
        "type": "object",
        "properties": {
            "color": {"$ref": "#/$defs/Color", "description": "Paint."},
            "escaped": {"$ref": "#/$defs/a~1b~0c"},
            "amount": {
                "type": "number",
                "anyOf": [{"type": "number", "exclusiveMinimum": 0}, {"type": "string", "pattern": "^x$"}],
                "description": "Price.",
            },
            "note": {"anyOf": [{"type": "string", "maxLength": 5}, {"type": "null"}], "default": None, "title": "Note"},
            "due": {
                "anyOf": [{"type": "string", "format": "date"}, {"type": "string", "format": "date-time"}, {"type": "null"}],
                "default": None,
            },
            "mixed": {"anyOf": [{"type": "integer"}, {"type": "string"}, {"type": "null"}], "default": None},
            "nothing": {"anyOf": [{"type": "null"}], "default": None},
            "required_nullable": nullable,
            "tags": {"type": "array", "items": {"$ref": "#/$defs/Color"}, "maxItems": 2},
        },
        "required": ["color", "required_nullable"],
    }
    assert tool_parameters(schema) == {
        "type": "object",
        "properties": {
            "color": {"type": "string", "enum": ["red", "blue"], "description": "Paint. A color."},
            "escaped": {"type": "string", "const": "fixed", "enum": ["fixed"]},
            "amount": {"type": "number", "exclusiveMinimum": 0, "description": 'Price. Constraints: {"exclusiveMinimum": 0}'},
            "note": {"type": "string", "maxLength": 5, "description": 'Constraints: {"maxLength": 5}', "title": "Note"},
            "due": {
                "type": "string",
                "anyOf": [
                    {"type": "string", "format": "date", "description": 'Constraints: {"format": "date"}'},
                    {"type": "string", "format": "date-time", "description": 'Constraints: {"format": "date-time"}'},
                ],
            },
            "mixed": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
            "nothing": {"type": "null", "anyOf": [{"type": "null"}], "default": None},
            "required_nullable": nullable,
            "tags": {"type": "array", "items": color, "maxItems": 2, "description": 'Constraints: {"maxItems": 2}'},
        },
        "required": ["color", "required_nullable"],
    }


def test_tool_parameters_keep_the_definitions_of_a_recursive_reference():
    from premura.tools.schema import tool_parameters

    node = {"type": "object", "properties": {"next": {"$ref": "#/$defs/Node"}}}
    assert tool_parameters({"$defs": {"Node": node}, "$ref": "#/$defs/Node"}) == {**node, "$defs": {"Node": node}}
