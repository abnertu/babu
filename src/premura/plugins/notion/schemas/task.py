from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BeforeValidator, Field, field_validator, model_validator

from premura.plugins.notion.mapping import parse_moment, parse_period
from premura.schemas.common import StrictModel


def _check_period(value: str) -> str:
    parse_period(value)
    return value


# The approval shows this text, so it stays as the model wrote it.
ShownDate = Annotated[str, AfterValidator(_check_period)]


def _read_moment(value: object) -> date | None:
    # Pydantic reads a timestamp at midnight as a date, so the form of the text decides.
    if value is None or isinstance(value, date):
        return value

    if not isinstance(value, str):
        raise ValueError("a date or timestamp is an ISO-8601 text")

    return parse_moment(value)


Moment = Annotated[date | datetime | None, BeforeValidator(_read_moment)]


class ItemArgs(StrictModel):
    # The ID becomes a part of a URL, so only a UUID passes.
    id: UUID = Field(description="ID of the item, from a tool result of this run")


class RelationRef(StrictModel):
    """Provide exactly one relation id or name, never both."""

    id: str | None = Field(default=None, min_length=1)
    name: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="before")
    @classmethod
    def coerce_reference(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned:
                raise ValueError("relation reference must not be empty")

            return {"name": cleaned}

        if isinstance(value, dict):
            cleaned_dict = dict(value)
            if "name" in cleaned_dict and isinstance(cleaned_dict["name"], str):
                cleaned_name = cleaned_dict["name"].strip()
                cleaned_dict["name"] = cleaned_name or None

            if "id" in cleaned_dict and isinstance(cleaned_dict["id"], str):
                cleaned_id = cleaned_dict["id"].strip()
                cleaned_dict["id"] = cleaned_id or None

            return cleaned_dict

        return value

    @classmethod
    def from_name(cls, name: str) -> "RelationRef":
        return cls(name=name)

    @model_validator(mode="after")
    def exactly_one_reference(self) -> "RelationRef":
        if (self.id is None) == (self.name is None):
            raise ValueError("exactly one of id or name is required")

        return self


@dataclass(frozen=True)
class Schedule:
    """The dates and the recurrence of a task."""

    start: date | None
    end: date | None
    interval: int | None
    unit: str | None
    days: list[str]

    def error(self, touched: set[str]) -> str | None:
        """Return the first broken rule about one of the touched arguments."""
        dates = {"due_at", "due_end_at"}
        recurs_daily = self.interval == 1 and self.unit in {None, "Day(s)"}
        rules = (
            (dates, self.end is not None and self.start is None, "due_at is required when due_end_at is set"),
            # The docs of Notion do not say that it takes a mix.
            (
                dates,
                self.end is not None and isinstance(self.start, datetime) != isinstance(self.end, datetime),
                "due_at and due_end_at must both be dates or both be timestamps. Give both",
            ),
            (dates, _ends_before(self.start, self.end), "due_end_at must not be before due_at"),
            (
                {"due_at", "recur_interval"},
                self.interval is not None and self.start is None,
                "due_at is required for recurring tasks",
            ),
            (
                {"recur_interval", "recur_unit", "recur_days"},
                bool(self.days) and not recurs_daily,
                "recur_days requires a one-day recurrence",
            ),
        )

        return next((message for arguments, broken, message in rules if broken and arguments & touched), None)


def _ends_before(start: date | None, end: date | None) -> bool:
    if start is None or end is None:
        return False

    if isinstance(start, datetime) and isinstance(end, datetime):
        # Notion reads a timestamp without an offset as UTC.
        first, last = (value if value.tzinfo else value.replace(tzinfo=UTC) for value in (start, end))
        return last < first

    # Another rule reports a mix of a date and a timestamp.
    return not isinstance(start, datetime) and not isinstance(end, datetime) and end < start


class TaskProperties(StrictModel):
    """The properties that a creation and an update can write."""

    title: str | None = Field(default=None, min_length=1, max_length=500)
    due_at: Moment = Field(default=None, description="Due date, or timestamp with its UTC offset, in ISO-8601.")
    due_end_at: Moment = Field(default=None, description="End in the same form as due_at.")
    status: Literal["To Do", "Doing", "Done"] | None = None
    priority: Literal["Low", "Medium", "High", "low", "medium", "high"] | None = None
    project: RelationRef | None = None
    parent_task: RelationRef | None = None
    assignee_user_ids: list[str] = Field(default_factory=list, max_length=20)
    smart_list: Literal["Someday"] | None = None
    recur_interval: int | None = Field(default=None, ge=1)
    recur_unit: (
        Literal[
            "Day(s)",
            "Week(s)",
            "Month(s)",
            "Month(s) on the First Weekday",
            "Month(s) on the Last Weekday",
            "Month(s) on the Last Day",
            "Year(s)",
        ]
        | None
    ) = None
    recur_days: list[Literal["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]] = Field(
        default_factory=list
    )
    description: str | None = Field(
        default=None,
        max_length=2000,
        description="Optional short summary shown in the Notion Description property. Omit it when the title is sufficient.",
    )

    @field_validator("due_at", "due_end_at")
    @classmethod
    def timestamp_must_have_an_offset(cls, value: date | datetime | None) -> date | datetime | None:
        # Notion reads a timestamp without an offset as UTC, which moves the time of the user.
        if isinstance(value, datetime) and value.tzinfo is None:
            raise ValueError("a timestamp needs its UTC offset")

        return value

    @field_validator("title")
    @classmethod
    def title_must_have_content(cls, value: str | None) -> str | None:
        if value is None:
            return None

        value = value.strip()
        if not value:
            raise ValueError("title must not be empty")

        return value

    @field_validator("description")
    @classmethod
    def description_must_have_content(cls, value: str | None) -> str | None:
        if value is None:
            return None

        value = value.strip()
        if not value:
            raise ValueError("description must not be empty")

        return value


class CreateTaskArgs(TaskProperties):
    title: str = Field(min_length=1, max_length=500)
    body: str | None = Field(
        default=None,
        max_length=20000,
        description="Full task details in Markdown. This becomes the Notion page body.",
    )

    @model_validator(mode="after")
    def validate_dates_and_recurrence(self) -> "CreateTaskArgs":
        schedule = Schedule(self.due_at, self.due_end_at, self.recur_interval, self.recur_unit, list(self.recur_days))
        if error := schedule.error(self.model_fields_set):
            raise ValueError(error)

        return self


class UpdateTaskArgs(TaskProperties, ItemArgs):
    clear: list[
        Literal[
            "due",
            "due_end",
            "priority",
            "project",
            "parent_task",
            "assignee_user_ids",
            "smart_list",
            "recur_interval",
            "recur_unit",
            "recur_days",
            "description",
        ]
    ] = Field(default_factory=list, description="Properties to empty. Do not also give a new value for them.")

    def cleared(self) -> set[str]:
        """Return the arguments whose properties become empty."""
        dates = {"due": {"due_at", "due_end_at"}, "due_end": {"due_end_at"}}

        return set().union(*(dates.get(name, {name}) for name in self.clear))

    def given(self) -> set[str]:
        """Return the arguments with a new value."""
        return {name for name in TaskProperties.model_fields if getattr(self, name)}

    @model_validator(mode="after")
    def validate_clear(self) -> "UpdateTaskArgs":
        if both := self.cleared() & self.given():
            raise ValueError(f"both cleared and set: {', '.join(sorted(both))}")

        return self


class EditTaskBodyArgs(ItemArgs):
    # No approval guards an edit, so this limit keeps one call from removing a whole body.
    old: str | None = Field(
        default=None,
        min_length=1,
        max_length=2000,
        description="Exact passage to replace, copied from the body that notion_get_task returned in this run. "
        "It must occur only one time in the body.",
    )
    new: str | None = Field(
        default=None,
        max_length=20000,
        description="Markdown that replaces `old`. Separate blocks with an empty line. An empty text removes the passage.",
    )
    append: str | None = Field(
        default=None,
        min_length=1,
        max_length=20000,
        description="Markdown to add at the end of the body. Separate blocks with an empty line. Give it without `old` and `new`.",
    )

    @model_validator(mode="after")
    def validate_command(self) -> "EditTaskBodyArgs":
        replaces = self.old is not None and self.new is not None
        appends = self.append is not None
        if replaces == appends or (self.old is None) != (self.new is None):
            raise ValueError("give either old and new, or append")

        return self


class DeleteTaskArgs(ItemArgs):
    title: str = Field(max_length=2000, description="Present title of the task")
    # The model sees only the text type. With a null beside it, a small model also wrote "None" and an empty text.
    due: ShownDate | None = Field(
        description="Present due date, copied as the tool result shows it, with its time and end. "
        "Write `none` when the task has no due date.",
        json_schema_extra={"type": "string"},
    )

    @field_validator("due", mode="before")
    @classmethod
    def word_for_no_date(cls, value: object) -> object:
        return None if isinstance(value, str) and value.casefold() in {"", "none", "null"} else value
