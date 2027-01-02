import os
import tomllib
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from premura.texts import Language


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


def xdg_directory(variable: str, fallback: str) -> Path:
    value = os.environ.get(variable, "")
    return Path(value) if value and Path(value).is_absolute() else Path.home() / fallback


def config_directory() -> Path:
    return xdg_directory("XDG_CONFIG_HOME", ".config") / "premura"


def state_directory() -> Path:
    return xdg_directory("XDG_STATE_HOME", ".local/state") / "premura"


def default_config_path() -> Path:
    return config_directory() / "config.toml"


class HarnessSettings(StrictModel):
    """The limits and the behavior of a run."""

    timezone: Annotated[str, Field(description="IANA time zone of dates and of the calendar in the prompt.")] = "Asia/Taipei"
    state_dir: Annotated[
        Path,
        Field(
            description="Directory of the SQLite state. It can start with `~`.",
            json_schema_extra={"default_rule": "$XDG_STATE_HOME/premura, or ~/.local/state/premura"},
        ),
    ] = Field(default_factory=state_directory)
    instructions_path: Annotated[
        Path | None, Field(description="UTF-8 file that replaces the bundled response preferences. Premura reads it at startup.")
    ] = None
    language: Annotated[
        Language,
        Field(
            description="Language of the fixed texts that Premura sends to Discord and to the local socket, such as an approval "
            "or an error. It does not change the language of the model. A saved run keeps its text."
        ),
    ] = "en"
    output_conversion: Annotated[
        Literal["s2t", "s2tw", "s2hk"] | None,
        Field(description="OpenCC conversion for each reply sentence that contains Simplified-only characters."),
    ] = None
    instructions_max_bytes: Annotated[int, Field(gt=0, le=1048576, description="Size limit of the preferences file.")] = 32768
    max_model_calls: Annotated[int, Field(gt=0, le=100, description="Model calls of one run.")] = 6
    max_tool_calls: Annotated[int, Field(gt=0, le=100, description="Tool calls of one run.")] = 10
    max_input_chars: Annotated[int, Field(gt=0, le=1000000, description="Size limit of one user message.")] = 16000
    max_context_chars: Annotated[
        int,
        Field(
            gt=0,
            le=1000000,
            description="Size limit of one model request: messages, reasoning and tool definitions. "
            "Session history can fill half of it. The context of the server must hold it and `llm.max_tokens`.",
        ),
    ] = 48000
    max_tool_result_bytes: Annotated[
        int, Field(gt=256, le=1000000, description="Size limit of a tool result for the model. The receipt keeps all of it.")
    ] = 32768
    run_timeout_seconds: Annotated[
        float, Field(gt=0, le=3600, description="Execution time of one run. Time that a run waits for you does not count.")
    ] = 900
    tool_timeout_seconds: Annotated[float, Field(gt=0, le=600, description="Execution time of one tool call.")] = 30
    history_messages: Annotated[
        int, Field(ge=0, le=100, description="Messages of earlier turns that a new run receives. A turn counts as two.")
    ] = 20
    session_ttl_seconds: Annotated[int, Field(gt=0, description="Age limit of the turns in the history.")] = 7200
    approval_ttl_seconds: Annotated[
        int, Field(gt=0, description="Time that an approval request stays valid. A late approval cancels the run.")
    ] = 600

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value

    @field_validator("state_dir", "instructions_path")
    @classmethod
    def expand_path(cls, value: Path | None) -> Path | None:
        return value.expanduser().resolve() if value is not None else None


class LLMSettings(StrictModel):
    """The OpenAI-compatible model server."""

    base_url: Annotated[HttpUrl, Field(description="API root of the server.")] = HttpUrl("http://127.0.0.1:8080/v1")
    # No default: a model name goes stale when the server changes its models.
    model: Annotated[str, Field(min_length=1, description="Model name from the `/v1/models` list of the server.")]
    temperature: Annotated[
        float | None, Field(ge=0, le=2, description="Sampling temperature. Without it, the server decides.")
    ] = None
    max_tokens: Annotated[
        int, Field(gt=0, description="Output limit of one model call, reasoning included. The context must have room for it.")
    ] = 8192
    timeout_seconds: Annotated[
        float, Field(gt=0, description="Time limit of one model call. The first call can also wait for the model to load.")
    ] = 600


class ApplicationConfig(StrictModel):
    """The configuration file."""

    harness: Annotated[HarnessSettings, Field(description="Limits and behavior of a run.")] = Field(
        default_factory=HarnessSettings
    )
    llm: Annotated[LLMSettings, Field(description="Model server.")]
    plugins: Annotated[dict[str, dict[str, Any]], Field(description="Settings of each plugin, by its name.")] = Field(
        default_factory=dict
    )

    @model_validator(mode="before")
    @classmethod
    def report_the_missing_model(cls, value: Any) -> Any:
        """Name llm.model, not llm, when the whole table is missing."""
        return {"llm": {}, **value} if isinstance(value, dict) else value

    @classmethod
    def from_toml(cls, path: Path | None = None) -> "ApplicationConfig":
        with (path or default_config_path()).expanduser().open("rb") as file:
            return cls.model_validate(tomllib.load(file))
