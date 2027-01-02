"""The messages of the socket: JSON-RPC 2.0 in lines, and a subset of version 1 of the Agent Client Protocol (ACP)."""

import json
from enum import IntEnum
from typing import Annotated, Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

PROTOCOL_VERSION = 1
# The size of a line with its newline, in both directions.
LINE_BYTES = 1024 * 1024
# JSON writes a control character in six bytes, so a chunk of this size fits in a line.
CHUNK_BYTES = 128 * 1024
ALLOW_ONCE = "allow-once"
AWAITS_INPUT = "premura/awaitsInput"
TIMEOUT_SECONDS = "premura/timeoutSeconds"
PERMISSION_OPTIONS = [
    {"optionId": ALLOW_ONCE, "name": "Allow once", "kind": "allow_once"},
    {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"},
]


class ErrorCode(IntEnum):
    PARSE = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL = -32603
    UNKNOWN_SESSION = -32002


class RpcError(Exception):
    """An error response. The message is for the user."""

    def __init__(self, code: ErrorCode, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class Call(NamedTuple):
    """A request, or a notification without an ID."""

    method: str
    params: Any
    id: int | None


class Response(NamedTuple):
    """An answer to a request of Premura. An error has no result."""

    id: Any
    result: Any


class Params(BaseModel):
    """ACP adds fields without a new version, so an unknown field is no error."""

    model_config = ConfigDict(strict=True, hide_input_in_errors=True, alias_generator=to_camel)


class InitializeParams(Params):
    protocol_version: int


class NewSessionParams(Params):
    cwd: Annotated[str, Field(pattern="^/")]
    mcp_servers: Annotated[list[Any], Field(max_length=0)]


class SessionParams(Params):
    session_id: str


class TextBlock(Params):
    type: Literal["text"]
    text: str


class PromptParams(SessionParams):
    prompt: list[TextBlock]


def parse[P: Params](model: type[P], params: Any) -> P:
    try:
        return model.model_validate(params)
    except ValidationError as exc:
        place = ".".join(str(part) for part in exc.errors()[0]["loc"]) or "params"
        raise RpcError(ErrorCode.INVALID_PARAMS, f"Missing or wrong parameter: {place}") from None


def decode(line: bytes) -> Call | Response:
    """Read a line. An error here has no request ID to answer to."""
    try:
        message = json.loads(line.decode())
    except (ValueError, RecursionError):
        raise RpcError(ErrorCode.PARSE, "The line is no JSON in UTF-8") from None

    if isinstance(message, dict) and message.get("jsonrpc") == "2.0":
        if "method" not in message and "id" in message:
            return Response(message["id"], message.get("result"))

        # A bool is an int in Python.
        if isinstance(message.get("method"), str) and ("id" not in message or type(message["id"]) is int):
            return Call(message["method"], message.get("params"), message.get("id"))

    raise RpcError(ErrorCode.INVALID_REQUEST, "The line is no valid JSON-RPC message")


def encode(**fields: Any) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **fields}, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def encode_error(request_id: int | None, error: RpcError) -> bytes:
    body: dict[str, Any] = {"code": int(error.code), "message": error.message}
    if error.data is not None:
        body["data"] = error.data

    return encode(id=request_id, error=body)


def encode_update(session_id: str, kind: str, **fields: Any) -> bytes:
    return encode(method="session/update", params={"sessionId": session_id, "update": {"sessionUpdate": kind, **fields}})


def allows(result: Any) -> bool:
    """Return whether the answer to a permission request is the approval. Each other answer is a rejection."""
    outcome = result.get("outcome") if isinstance(result, dict) else None

    return isinstance(outcome, dict) and outcome.get("outcome") == "selected" and outcome.get("optionId") == ALLOW_ONCE


def chunks(text: str) -> list[str]:
    """Split a text at the size limit of a chunk, between two characters."""
    raw, parts, start = text.encode(), [], 0
    while len(raw) - start > CHUNK_BYTES:
        end = start + CHUNK_BYTES
        # A byte 10xxxxxx continues a character.
        while raw[end] & 0xC0 == 0x80:
            end -= 1

        parts.append(raw[start:end].decode())
        start = end

    return [*parts, raw[start:].decode()]
