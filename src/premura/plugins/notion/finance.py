from typing import TYPE_CHECKING, Any

from premura.plugins.notion.schemas.expense import AddExpenseArgs, AddTransactionArgs
from premura.plugins.notion.schemas.query import QueryExpensesArgs
from premura.plugins.notion.schemas.task import RelationRef
from premura.schemas.common import ToolResult

from .client import NotionClient, NotionError
from .mapping import (
    date_property,
    extract_page_properties,
    filter_body,
    merge,
    number_property,
    relation_property,
    report_not_saved,
    rich_text_property,
    select_property,
    title_property,
)
from .relations import RelationResolver, name_relations, relation_target

if TYPE_CHECKING:
    from .schema import NotionSchemaCache


class FinanceService:
    def __init__(
        self,
        client: NotionClient,
        data_source_id: str,
        properties: dict[str, str] | None = None,
        resolver: RelationResolver | None = None,
        category_data_source_id: str | None = None,
        account_data_source_id: str | None = None,
        schema_cache: "NotionSchemaCache | None" = None,
    ) -> None:
        self.client, self.data_source_id = client, data_source_id
        self.properties = dict(properties or {})
        self.resolver = resolver
        self.category_data_source_id = category_data_source_id
        self.account_data_source_id = account_data_source_id
        self.schema_cache = schema_cache

    async def _get_properties(self) -> dict[str, str]:
        if self.schema_cache:
            return await self.schema_cache.resolve_finance_properties(self.data_source_id, self.properties)

        fallback = {"title": "Item Name", "amount": "Amount", "date": "Date"}
        fallback.update(self.properties)

        return fallback

    async def _reference(
        self, property_name: str, reference: RelationRef, configured: str | None, default_title: str
    ) -> dict[str, object]:
        """Write a reference as a relation, or as an option when the property has no related data source."""
        target = await relation_target(self.schema_cache, self.data_source_id, property_name, configured)
        if not target:
            return select_property(property_name, reference.name or reference.id or "")

        if not self.resolver:
            return {}

        title = await self.schema_cache.get_title_property_name(target) if self.schema_cache else default_title
        related = await self.resolver.resolve(target, title, reference)

        return relation_property(property_name, [related.id])

    async def add(self, args: AddExpenseArgs, external_id: str | None = None) -> ToolResult:
        try:
            p = await self._get_properties()
            properties = merge(
                title_property(p.get("title", "Item Name"), args.title),
                number_property(p.get("amount", "Amount"), args.amount),
                date_property(p.get("date", "Date"), args.date),
            )
            if p.get("type"):
                properties.update(select_property(p["type"], getattr(args, "type", "Expense")))

            if args.category and p.get("category"):
                properties.update(
                    await self._reference(p["category"], args.category, self.category_data_source_id, "Category Name")
                )

            if args.account and p.get("account"):
                properties.update(await self._reference(p["account"], args.account, self.account_data_source_id, "Account Name"))

            if external_id and p.get("external_id"):
                properties.update(rich_text_property(p["external_id"], external_id))

            page = await self.client.create_page(self.data_source_id, properties)
            data: dict[str, object] = {
                "expense_id": page.get("id", ""),
                "title": args.title,
                "amount": str(args.amount),
                "date": args.date.isoformat(),
            }
            requested = args.model_dump(include={"category", "account", "type"}, exclude_defaults=True)
            report_not_saved(data, requested, p, properties)

            return ToolResult.ok(data)
        except NotionError as exc:
            return exc.result()

    async def add_transaction(self, args: AddTransactionArgs) -> ToolResult:
        result = await self.add(args)
        return result

    async def query(self, args: QueryExpensesArgs) -> ToolResult:
        try:
            p = await self._get_properties()
            body = {"page_size": args.limit, **filter_body(_transaction_filters(args, p))}
            pages = await self.client.query_data_source(self.data_source_id, body)
            category, account = p.get("category"), p.get("account")
            categories = await relation_target(self.schema_cache, self.data_source_id, category, self.category_data_source_id)
            accounts = await relation_target(self.schema_cache, self.data_source_id, account, self.account_data_source_id)
            expenses = []
            for page in pages:
                item = extract_page_properties(page)
                await name_relations(self.schema_cache, item, category, categories)
                await name_relations(self.schema_cache, item, account, accounts)
                expenses.append(item)

            return ToolResult.ok({"expenses": expenses, "count": len(expenses)})
        except NotionError as exc:
            return exc.result()


def _transaction_filters(args: QueryExpensesArgs, p: dict[str, str]) -> list[dict[str, Any]]:
    date_prop = p.get("date", "Date")
    filters: list[dict[str, Any]] = []
    if args.start_date:
        filters.append({"property": date_prop, "date": {"on_or_after": args.start_date.isoformat()}})

    if args.end_date:
        filters.append({"property": date_prop, "date": {"on_or_before": args.end_date.isoformat()}})

    if args.type and p.get("type"):
        filters.append({"property": p["type"], "select": {"equals": args.type}})

    return filters
