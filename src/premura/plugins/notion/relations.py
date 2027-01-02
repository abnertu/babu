from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from premura.plugins.notion.schemas.task import RelationRef
from premura.texts import QUESTIONS

from .client import NotionClient, NotionError
from .names import compact_name, find_similar

if TYPE_CHECKING:
    from .schema import NotionSchemaCache


class RelationResolutionError(NotionError):
    """A name without exactly one page. The text is for the model, and the data fills the question to a person."""

    def __init__(self, code: str, **data: object) -> None:
        super().__init__(code, QUESTIONS[code].of("en", **data), data=data)


@dataclass(frozen=True)
class ResolvedRelation:
    id: str
    name: str


def _title(page: dict[str, Any], property_name: str) -> str:
    value = page.get("properties", {}).get(property_name, {}).get("title", [])
    return "".join(item.get("plain_text", "") for item in value).strip()


class RelationResolver:
    def __init__(self, client: NotionClient, schema_cache: "NotionSchemaCache | None" = None) -> None:
        self.client = client
        self.schema_cache = schema_cache

    async def resolve(self, data_source_id: str, title_property: str | None, reference: RelationRef) -> ResolvedRelation:
        if reference.id:
            return ResolvedRelation(reference.id, reference.id)

        assert reference.name is not None
        if not title_property and self.schema_cache:
            title_property = await self.schema_cache.get_title_property_name(data_source_id)

        prop_name = title_property or "title"
        pages = await self.client.query_data_source(
            data_source_id,
            {"filter": {"property": prop_name, "title": {"equals": reference.name}}, "page_size": 6},
        )
        matches = [(str(page.get("id", "")), _title(page, prop_name)) for page in pages]
        matches = [(page_id, name) for page_id, name in matches if name.casefold() == reference.name.casefold()]
        cut = False
        if not matches:
            pages, cut = await find_similar(self.client, data_source_id, prop_name, reference.name)
            matches = [(str(page.get("id", "")), _title(page, prop_name)) for page in pages]
            matches = [(page_id, name) for page_id, name in matches if compact_name(name) == compact_name(reference.name)]

        # A page that was not read can have the name too.
        if cut and len(matches) < 2:
            raise RelationResolutionError("RELATION_UNCERTAIN", name=reference.name)

        if not matches:
            raise RelationResolutionError("RELATION_NOT_FOUND", name=reference.name)

        if len(matches) > 1:
            raise RelationResolutionError("RELATION_AMBIGUOUS", names=[name for _, name in matches[:5]])

        return ResolvedRelation(*matches[0])


async def relation_target(
    schema_cache: "NotionSchemaCache | None", data_source_id: str, property_name: str | None, configured: str | None
) -> str | None:
    """Return the configured data source of a relation, or the one that the schema names."""
    if configured or not schema_cache or not property_name:
        return configured

    return await schema_cache.get_relation_target_data_source_id(data_source_id, property_name)


async def name_relations(
    schema_cache: "NotionSchemaCache | None", item: dict[str, Any], property_name: str | None, target: str | None
) -> None:
    """Replace the page IDs of a relation in a query result with the page titles."""
    if not schema_cache or not target or property_name not in item:
        return

    page_ids = item[property_name]
    if isinstance(page_ids, list):
        item[property_name] = await schema_cache.resolve_relation_names(target, page_ids)
