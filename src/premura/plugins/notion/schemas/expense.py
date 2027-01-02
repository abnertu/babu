import datetime as dt
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from premura.schemas.common import StrictModel

from .task import ItemArgs, RelationRef, ShownDate

TransactionType = Literal["Income", "Expense"]


Title = Annotated[str, Field(min_length=1, max_length=500, description="Transaction title or description")]
Amount = Annotated[
    Decimal,
    Field(
        gt=0,
        max_digits=12,
        decimal_places=2,
        description="Positive transaction amount with at most two decimal places.",
        json_schema_extra={"type": "number"},
    ),
]
TransactionDate = Annotated[dt.date, Field(description="Transaction date (YYYY-MM-DD)")]


class TransactionProperties(StrictModel):
    """The properties that a creation and an update can write."""

    title: Title | None = None
    amount: Amount | None = None
    date: TransactionDate | None = None
    category: RelationRef | None = Field(default=None, description="Category name (e.g. 餐飲, 娛樂) or RelationRef")
    account: RelationRef | None = Field(default=None, description="Account name (e.g. 現金, 信用卡) or RelationRef")

    @field_validator("title")
    @classmethod
    def title_must_have_content(cls, value: str | None) -> str | None:
        if value is None:
            return None

        value = value.strip()
        if not value:
            raise ValueError("title must not be empty")

        return value


class AddExpenseArgs(TransactionProperties):
    title: Title
    amount: Amount
    date: TransactionDate


class AddTransactionArgs(AddExpenseArgs):
    type: TransactionType = "Expense"


class UpdateTransactionArgs(TransactionProperties, ItemArgs):
    type: TransactionType | None = None
    clear: list[Literal["category", "account"]] = Field(
        default_factory=list, description="Properties to empty. Do not also give a new value for them."
    )

    @model_validator(mode="after")
    def validate_clear(self) -> "UpdateTransactionArgs":
        if both := [name for name in self.clear if getattr(self, name)]:
            raise ValueError(f"both cleared and set: {', '.join(both)}")

        return self


class DeleteTransactionArgs(ItemArgs):
    title: str = Field(max_length=2000, description="Present title of the transaction")
    date: ShownDate = Field(description="Present date, copied as the tool result shows it")
    amount: Decimal = Field(description="Present amount", json_schema_extra={"type": "number"})
