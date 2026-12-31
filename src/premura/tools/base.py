from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from premura.harness.models import ExecutionContext
from premura.llm.models import ToolDefinition
from premura.schemas.common import ToolResult

from .schema import tool_parameters


class ToolRisk(StrEnum):
    READ = "read"
    WRITE_SAFE = "write_safe"
    WRITE_SENSITIVE = "write_sensitive"
    DESTRUCTIVE = "destructive"


ToolHandler = Callable[[Any, ExecutionContext], Awaitable[ToolResult]]


class RegisteredTool:
    def __init__(
        self, name: str, description: str, schema: type[BaseModel], handler: ToolHandler, risk: ToolRisk, binding: str = ""
    ) -> None:
        self.name, self.description, self.schema = name, description, schema
        self.handler, self.risk, self.binding = handler, risk, binding

    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            parameters=tool_parameters(self.schema.model_json_schema()),
        )

    def validate(self, arguments: dict[str, Any]) -> BaseModel:
        return self.schema.model_validate(arguments)
