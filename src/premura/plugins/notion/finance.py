from collections.abc import Collection
from typing import TYPE_CHECKING, Any

from premura.plugins.notion.schemas.expense import (
    AddExpenseArgs,
    AddTransactionArgs,
    DeleteTransactionArgs,
    TransactionProperties,
    UpdateTransactionArgs,
)
from premura.plugins.notion.schemas.query import QueryExpensesArgs
from premura.plugins.notion.schemas.task import RelationRef
from premura.schemas.common import ToolResult

from .client import NotionClient, NotionError
from .mapping import (
    Given,
    build_properties,
    extract_page_properties,
    filter_body,
    parse_period,
    report_not_saved,
)
from .pages import DELETED, ChangedPages, DataSourcePages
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
        changed: ChangedPages | None = None,
    ) -> None:
        self.client, self.data_source_id = client, data_source_id
        self.properties = dict(properties or {})
        self.resolver = resolver
        self.category_data_source_id = category_data_source_id
        self.account_data_source_id = account_data_source_id
        self.schema_cache = schema_cache
        self.pages = DataSourcePages(client, data_source_id, schema_cache, changed)

    async def _get_properties(self) -> dict[str, str]:
        if self.schema_cache:
            return await self.schema_cache.resolve_finance_properties(self.data_source_id, self.properties)

        fallback = {"title": "Item Name", "amount": "Amount", "date": "Date"}
        fallback.update(self.properties)

        return fallback

    @staticmethod
    def _names(p: dict[str, str]) -> dict[str, str]:
        """Return the property name of each argument."""
        return {"title": "Item Name", "amount": "Amount", "date": "Date"} | p

    async def _reference(
        self, argument: str, reference: RelationRef | None, names: dict[str, str], present: dict[str, Any]
    ) -> tuple[str, Any]:
        """Resolve a reference to a relation, or to an option when the property has no related data source."""
        name = names.get(argument, "")
        # The type of the present page wins over the settings.
        kind = present.get(name, {}).get("type")
        if not reference:
            return kind or "select", None

        target = None if kind == "select" else await self._target(argument, names)
        if not name or (target and not self.resolver):
            return "", reference

        if not target or not self.resolver:
            return "select", reference.name or reference.id

        title = await self.schema_cache.get_title_property_name(target) if self.schema_cache else f"{argument.capitalize()} Name"

        return "relation", [(await self.resolver.resolve(target, title, reference)).id]

    async def _target(self, argument: str, names: dict[str, str]) -> str | None:
        configured = self.category_data_source_id if argument == "category" else self.account_data_source_id
        return await relation_target(self.schema_cache, self.data_source_id, names.get(argument), configured)

    async def _given(
        self,
        args: TransactionProperties,
        names: dict[str, str],
        present: dict[str, Any] | None = None,
        cleared: Collection[str] = (),
    ) -> Given:
        """Return the value of each argument that the call gives or clears."""
        values: Given = {
            "title": ("title", args.title),
            "amount": ("number", args.amount),
            "date": ("date", (args.date, None) if args.date else None),
            "type": ("select", getattr(args, "type", "Expense")),
            "category": await self._reference("category", args.category, names, present or {}),
            "account": await self._reference("account", args.account, names, present or {}),
        }

        return {name: (kind, value) for name, (kind, value) in values.items() if value or name in cleared}

    async def add(self, args: AddExpenseArgs, external_id: str | None = None) -> ToolResult:
        try:
            names = self._names(await self._get_properties())
            given = await self._given(args, names)
            if external_id:
                given["external_id"] = ("rich_text", external_id)

            properties, missing = build_properties(names, given)
            page = await self.client.create_page(self.data_source_id, properties)
            data: dict[str, object] = {
                "expense_id": page.get("id", ""),
                "title": args.title,
                "amount": str(args.amount),
                "date": args.date.isoformat(),
            }
            report_not_saved(data, args.model_dump(exclude_defaults=True), missing)

            return ToolResult.ok(data)
        except NotionError as exc:
            return exc.result()

    async def add_transaction(self, args: AddTransactionArgs) -> ToolResult:
        result = await self.add(args)
        return result

    async def update(self, args: UpdateTransactionArgs, run_id: str) -> ToolResult:
        try:
            page = await self.pages.find(str(args.id))
            names = self._names(await self._get_properties())
            given = await self._given(args, names, page["properties"], args.clear)
            properties, missing = build_properties(names, given, page)
            relations = {
                names[argument]: await self._target(argument, names)
                for argument in ("category", "account")
                if argument in given and argument in names
            }
            data = {"expense_id": page["id"], **await self.pages.update(page, properties, relations, run_id)}
            report_not_saved(data, given, missing)

            return ToolResult.ok(data)
        except NotionError as exc:
            return exc.result()

    async def delete(self, args: DeleteTransactionArgs, run_id: str) -> ToolResult:
        try:
            names = self._names(await self._get_properties())
            expected: Given = {
                "title": ("title", args.title.strip() or None),
                "date": ("date", parse_period(args.date)),
                "amount": ("number", args.amount),
            }
            title = await self.pages.delete(str(args.id), names, expected, run_id)

            return ToolResult.ok(
                {
                    "expense_id": str(args.id),
                    "title": title,
                    "date": args.date,
                    "amount": str(args.amount),
                    **DELETED,
                }
            )
        except NotionError as exc:
            return exc.result()

    async def query(self, args: QueryExpensesArgs) -> ToolResult:
        try:
            p = await self._get_properties()
            body = {"page_size": args.limit, **filter_body(_transaction_filters(args, p))}
            pages = await self.client.query_data_source(self.data_source_id, body)
            category, account = p.get("category"), p.get("account")
            categories, accounts = await self._target("category", p), await self._target("account", p)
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
