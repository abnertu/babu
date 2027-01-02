from typing import TYPE_CHECKING, Any

from premura.plugins.notion.schemas.query import SearchNotionArgs
from premura.schemas.common import ToolResult

from .client import NotionClient, NotionError
from .names import compact_name, find_similar

if TYPE_CHECKING:
    from .schema import NotionSchemaCache


class NotionSearchService:
    def __init__(
        self,
        client: NotionClient,
        sources: dict[str, tuple[str, str | None]],
        schema_cache: "NotionSchemaCache | None" = None,
    ) -> None:
        self.client = client
        self.sources = sources
        self.schema_cache = schema_cache

    async def _resolve_source(self, alias: str) -> tuple[str, str | None] | None:
        if alias in self.sources:
            return self.sources[alias]

        if not self.schema_cache:
            return None

        tasks_ds = self.sources.get("tasks", (None,))[0]
        finance_ds = self.sources.get("transactions", (None,))[0]
        if alias == "categories" and finance_ds:
            target_ds = await self.schema_cache.get_relation_target_data_source_id(finance_ds, "Category")
            if target_ds:
                self.sources["categories"] = (target_ds, None)
                return self.sources["categories"]

        if alias == "accounts" and finance_ds:
            target_ds = await self.schema_cache.get_relation_target_data_source_id(finance_ds, "Account")
            if target_ds:
                self.sources["accounts"] = (target_ds, None)
                return self.sources["accounts"]

        if alias == "projects" and tasks_ds:
            target_ds = await self.schema_cache.get_relation_target_data_source_id(tasks_ds, "Project")
            if target_ds:
                self.sources["projects"] = (target_ds, None)
                return self.sources["projects"]

        return None

    async def search(self, args: SearchNotionArgs) -> ToolResult:
        aliases: list[str]
        if args.database:
            aliases = [args.database]
        else:
            for rel_alias in ("categories", "accounts", "projects"):
                await self._resolve_source(rel_alias)

            aliases = list(self.sources)

        results: list[dict[str, object]] = []
        cut = False
        try:
            # The second round costs more requests, so it runs only when no title holds the query as written.
            for read in (self._exact, self._similar):
                for alias in aliases:
                    found, more = await read(alias, args)
                    results.extend(found)
                    cut = cut or more
                    if len(results) >= args.limit:
                        return ToolResult.ok({"results": results[: args.limit], "count": args.limit})

                if results:
                    break

            data: dict[str, object] = {"results": results, "count": len(results)}
            if cut:
                data["incomplete"] = "Too many titles are similar to check each one. Search for the title as Notion shows it"

            return ToolResult.ok(data)
        except NotionError as exc:
            return exc.result()

    async def _source(self, alias: str) -> tuple[str, str] | None:
        """Return the data source and its title property."""
        source = await self._resolve_source(alias)
        if not source:
            return None

        data_source_id, title_property = source
        if not title_property and self.schema_cache:
            title_property = await self.schema_cache.get_title_property_name(data_source_id)

        return data_source_id, title_property or "title"

    async def _exact(self, alias: str, args: SearchNotionArgs) -> tuple[list[dict[str, object]], bool]:
        if not (source := await self._source(alias)):
            return [], False

        query = {"filter": {"property": source[1], "title": {"contains": args.query}}, "page_size": args.limit}
        pages = await self.client.query_data_source(source[0], query)

        return [_result(alias, page, source[1]) for page in pages], False

    async def _similar(self, alias: str, args: SearchNotionArgs) -> tuple[list[dict[str, object]], bool]:
        if not (source := await self._source(alias)):
            return [], False

        pages, cut = await find_similar(self.client, *source, args.query)
        found = [_result(alias, page, source[1]) for page in pages]

        return [item for item in found if compact_name(args.query) in compact_name(str(item["title"]))], cut


def _result(alias: str, page: dict[str, Any], title_property: str) -> dict[str, object]:
    title_items = page.get("properties", {}).get(title_property, {}).get("title", [])
    title = "".join(item.get("plain_text", "") for item in title_items)

    return {"database": alias, "id": page.get("id", ""), "title": title, "url": page.get("url", "")}
