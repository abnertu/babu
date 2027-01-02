"""Read and change single pages. The model chooses the page, so the code checks it before each access."""

from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from .client import NotionClient, NotionError
from .mapping import Given, build_properties, compact_id, comparable_text, extract_property_value, same_value
from .names import compact_name
from .relations import name_relations

if TYPE_CHECKING:
    from .schema import NotionSchemaCache

MAX_REMEMBERED_RUNS = 256
# Without it, the model offers to restore the item.
DELETED: dict[str, object] = {"in_trash": True, "note": "Only the user can restore it, in the trash of Notion"}


class ChangedPages:
    """The pages that each recent run changed.

    Only the memory of the process holds them. A restart loses them, and so does the CLI, where `resume` is a new
    process. A delete that waited for its approval then relies on the comparison of the values alone.
    """

    def __init__(self) -> None:
        self._runs: OrderedDict[str, set[str]] = OrderedDict()

    def add(self, run_id: str, page_id: str) -> None:
        self._runs.setdefault(run_id, set()).add(compact_id(page_id))
        self._runs.move_to_end(run_id)
        if len(self._runs) > MAX_REMEMBERED_RUNS:
            self._runs.popitem(last=False)

    def contains(self, run_id: str, page_id: str) -> bool:
        return compact_id(page_id) in self._runs.get(run_id, set())


def _expected_value(present: dict[str, Any], expected: dict[str, Any]) -> bool:
    """Return whether a page holds an expected value. A title can differ in spaces and case."""
    if same_value(present, expected):
        return True

    title, expected_title = (compact_name(comparable_text(prop.get("title") or [])) for prop in (present, expected))

    return bool(title) and title == expected_title


class DataSourcePages:
    """The pages of one data source."""

    def __init__(
        self,
        client: NotionClient,
        data_source_id: str,
        schema_cache: "NotionSchemaCache | None" = None,
        changed: ChangedPages | None = None,
    ) -> None:
        self.client, self.data_source_id, self.schema_cache = client, data_source_id, schema_cache
        self.changed = changed or ChangedPages()

    async def find(self, page_id: str) -> dict[str, Any]:
        """Return a page of this data source. The error for another page holds no value of it."""
        page = await self.client.retrieve_page(page_id)
        parent = page.get("parent", {})
        owned = parent.get("type") == "data_source_id" and compact_id(parent["data_source_id"]) == compact_id(self.data_source_id)
        if not owned or page.get("in_trash"):
            raise NotionError("ITEM_NOT_FOUND", "No item of this kind has this ID, or it is in the trash")

        return page

    async def update(
        self, page: dict[str, Any], properties: dict[str, dict[str, Any]], relations: dict[str, str | None], run_id: str
    ) -> dict[str, object]:
        """Write the properties that differ from the page, and return the old and the new value of each.

        `relations` gives the data source of a relation, so that the result can name its pages.
        """
        present = page["properties"]
        changes = {name: built for name, built in properties.items() if not same_value(present[name], built)}
        if not changes:
            return {"changed": {}, "note": "Nothing was written, because no given value differs from the present one"}

        before = {name: extract_property_value(present[name]) for name in changes}
        # Name the related pages before the write. An error of this read would otherwise hide a completed write.
        related = {
            name: [item["id"] for item in changes[name]["relation"]] for name in relations if "relation" in changes.get(name, {})
        }
        for name in related:
            await name_relations(self.schema_cache, before, name, relations[name])
            await name_relations(self.schema_cache, related, name, relations[name])

        # A write with an unknown result counts too, so the mark comes first.
        self.changed.add(run_id, page["id"])
        written = (await self.client.update_page(page["id"], {"properties": changes}))["properties"]
        after = {name: extract_property_value(written[name]) for name in changes} | related

        return {"changed": {name: {"before": before[name], "after": after[name]} for name in changes}}

    async def edit_body(self, page: dict[str, Any], command: str, arguments: dict[str, object], run_id: str) -> list[str]:
        """Change the body, and return the warnings of Notion about parts that it did not apply."""
        self.changed.add(run_id, page["id"])
        written = await self.client.update_markdown(page["id"], command, arguments)

        return [warning["message"] for warning in written.get("warnings", [])]

    async def delete(self, page_id: str, names: dict[str, str], expected: Given, run_id: str) -> str:
        """Move a page to the trash, if it holds the expected values, and return its title.

        The user approved the values, not the ID.
        """
        if self.changed.contains(run_id, page_id):
            raise NotionError(
                "CHANGED_IN_RUN", "This run changed the item, or tried to. Nothing was deleted. The user can ask for it again"
            )

        page = await self.find(page_id)
        properties, missing = build_properties(names, expected, page)
        different = [argument for argument in missing if names.get(argument) or expected[argument][1] is not None]
        different += [
            argument
            for argument in expected
            if argument not in missing and not _expected_value(page["properties"][names[argument]], properties[names[argument]])
        ]
        if different:
            raise NotionError(
                "ITEM_DIFFERS", f"Nothing was deleted. The item has another value for: {', '.join(different)}. Read it again"
            )

        await self.client.update_page(page["id"], {"in_trash": True})

        return str(extract_property_value(page["properties"][names["title"]]))
