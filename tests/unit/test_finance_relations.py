from datetime import date

import pytest

from premura.plugins.notion.client import NotionError
from premura.plugins.notion.finance import FinanceService
from premura.plugins.notion.relations import ResolvedRelation
from premura.plugins.notion.schemas.expense import AddExpenseArgs, AddTransactionArgs
from premura.plugins.notion.schemas.query import QueryExpensesArgs


class FakeNotion:
    properties = None

    async def create_page(self, data_source_id, properties, children=None):
        self.properties = properties
        return {"id": "transaction-id"}


class FakeResolver:
    async def resolve(self, data_source_id, title_property, reference):
        return ResolvedRelation(f"{title_property}-id", reference.name or "")


@pytest.mark.asyncio
async def test_expense_writes_category_and_account_relations():
    notion = FakeNotion()
    service = FinanceService(
        notion,
        "transactions",
        {"title": "Item Name", "amount": "Amount", "date": "Date", "type": "Type", "category": "Category", "account": "Account"},
        FakeResolver(),
        "categories",
        "accounts",
    )
    result = await service.add(
        AddExpenseArgs(title="早餐", amount="120", date=date(2026, 9, 15), category={"name": "餐飲"}, account={"name": "現金"})
    )
    assert result.success is True
    assert notion.properties["Category"] == {"relation": [{"id": "Category Name-id"}]}
    assert notion.properties["Account"] == {"relation": [{"id": "Account Name-id"}]}


@pytest.mark.asyncio
async def test_expense_auto_detects_schema_and_accepts_string_relations():
    from premura.plugins.notion.schema import NotionSchemaCache

    class SchemaNotion(FakeNotion):
        async def retrieve_data_source(self, data_source_id):
            if data_source_id == "transactions":
                return {
                    "properties": {
                        "項目": {"type": "title"},
                        "花費": {"type": "number"},
                        "日期": {"type": "date"},
                        "類別": {
                            "type": "relation",
                            "relation": {"data_source_id": "categories-auto"},
                        },
                    }
                }

            if data_source_id == "categories-auto":
                return {"properties": {"分類名稱": {"type": "title"}}}

            return {"properties": {}}

    notion = SchemaNotion()
    cache = NotionSchemaCache(notion)
    service = FinanceService(
        notion,
        "transactions",
        properties={},
        resolver=FakeResolver(),
        schema_cache=cache,
    )
    result = await service.add(AddExpenseArgs(title="午餐", amount="85", date=date(2026, 9, 20), category="餐飲"))
    assert result.success is True
    assert notion.properties["項目"] == {"title": [{"text": {"content": "午餐"}}]}
    assert notion.properties["花費"] == {"number": 85.0}
    assert notion.properties["類別"] == {"relation": [{"id": "分類名稱-id"}]}


class SchemaFinance(FakeNotion):
    """A finance database with a relation or a select property for the category and the account."""

    def __init__(self, kind, pages=(), error=None):
        self.kind, self.pages, self.error, self.body = kind, pages, error, None

    async def retrieve_data_source(self, data_source_id):
        if data_source_id != "transactions":
            return {"properties": {f"{data_source_id} title": {"type": "title"}}}

        properties = {name: {"type": kind} for name, kind in {"Name": "title", "Amount": "number", "Date": "date"}.items()}
        properties["Type"] = {"type": "select"}
        for name in ("Category", "Account"):
            properties[name] = {"type": self.kind, self.kind: {"data_source_id": f"{name}-source"}}

        return {"properties": properties}

    async def create_page(self, data_source_id, properties, children=None):
        if self.error:
            raise self.error

        return await super().create_page(data_source_id, properties, children)

    async def query_data_source(self, data_source_id, body=None):
        if self.error:
            raise self.error

        if data_source_id == "transactions":
            self.body = body
            return list(self.pages)

        title = [{"plain_text": f"{data_source_id} name"}]

        return [{"id": f"{data_source_id}-page", "properties": {f"{data_source_id} title": {"title": title}}}]


def finance(notion, **options):
    from premura.plugins.notion.schema import NotionSchemaCache

    return FinanceService(notion, "transactions", resolver=FakeResolver(), schema_cache=NotionSchemaCache(notion), **options)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["select", "relation"])
async def test_transaction_fills_each_detected_property(kind):
    notion = SchemaFinance(kind)
    args = AddTransactionArgs(
        title="薪水", amount="100", date=date(2026, 9, 20), type="Income", category="工作", account={"id": "bank"}
    )
    result = await finance(notion, properties={"external_id": "Operation"}).add(args, external_id="run:0")
    assert result.data == {"expense_id": "transaction-id", "title": "薪水", "amount": "100", "date": "2026-09-20"}
    related = {
        "select": ({"select": {"name": "工作"}}, {"select": {"name": "bank"}}),
        "relation": (
            {"relation": [{"id": "Category-source title-id"}]},
            {"relation": [{"id": "Account-source title-id"}]},
        ),
    }[kind]
    assert notion.properties == {
        "Name": {"title": [{"text": {"content": "薪水"}}]},
        "Amount": {"number": 100.0},
        "Date": {"date": {"start": "2026-09-20"}},
        "Type": {"select": {"name": "Income"}},
        "Category": related[0],
        "Account": related[1],
        "Operation": {"rich_text": [{"text": {"content": "run:0"}}]},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({}, None),
        ({"type": "Income"}, {"property": "Type", "select": {"equals": "Income"}}),
        (
            {"start_date": date(2026, 9, 1), "end_date": date(2026, 9, 30)},
            {
                "and": [
                    {"property": "Date", "date": {"on_or_after": "2026-09-01"}},
                    {"property": "Date", "date": {"on_or_before": "2026-09-30"}},
                ]
            },
        ),
    ],
)
async def test_expense_query_filters_and_names_its_relations(arguments, expected):
    related = {
        name: {"type": "relation", "relation": [{"id": f"{name}-source-page"}, {"id": "gone"}]}
        for name in ("Category", "Account")
    }
    notion = SchemaFinance("relation", [{"id": "a", "properties": related}, {"id": "b", "properties": {}}])
    result = await finance(notion).query(QueryExpensesArgs(limit=5, **arguments))
    assert notion.body == {"page_size": 5} | ({"filter": expected} if expected else {})
    names = {"Category": ["Category-source name", "gone"], "Account": ["Account-source name", "gone"]}
    assert result.data == {"expenses": [{"id": "a", "url": "", **names}, {"id": "b", "url": ""}], "count": 2}


@pytest.mark.asyncio
async def test_finance_reports_notion_errors_as_results():
    service = finance(SchemaFinance("select", error=NotionError("NOTION_500", "rejected", outcome_unknown=True)))
    added = await service.add(AddExpenseArgs(title="午餐", amount="85", date=date(2026, 9, 20)))
    assert (added.error_code, added.outcome_unknown) == ("NOTION_500", True)
    assert (await service.query(QueryExpensesArgs())).error_code == "NOTION_500"
