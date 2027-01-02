"""Build canonical argument shapes that simple tool templates can display."""

from typing import Any, cast

CONSTRAINTS = (
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "multipleOf",
    "pattern",
)


def tool_parameters(schema: dict[str, Any]) -> dict[str, Any]:
    simplifier = _Simplifier(schema)
    result = cast(dict[str, Any], simplifier.visit(schema))
    if simplifier.retained_reference and "$defs" in schema:
        result["$defs"] = schema["$defs"]

    return result


class _Simplifier:
    """Replace the references of one schema with their targets and simplify each object."""

    def __init__(self, schema: dict[str, Any]) -> None:
        self.schema = schema
        self.retained_reference = False

    def visit(self, value: Any, active: frozenset[str] = frozenset()) -> Any:
        if isinstance(value, list):
            return [self.visit(item, active) for item in value]

        if not isinstance(value, dict):
            return value

        if "$ref" in value:
            return self._expand(value, active)

        # Pydantic derives each title from the name. A property that is named `title` is a schema, not a text.
        kept = {
            key: self.visit(item, active)
            for key, item in value.items()
            if key != "$defs" and not (key == "title" and isinstance(item, str))
        }
        result = _select_declared_type(kept)
        if "const" in result:
            result["enum"] = [result["const"]]

        _describe_constraints(result)
        _show_property_types(result)

        return result

    def _expand(self, value: dict[str, Any], active: frozenset[str]) -> dict[str, Any]:
        reference = value["$ref"]
        if not isinstance(reference, str) or not reference.startswith("#/") or reference in active:
            self.retained_reference = True
            return dict(value)

        target: Any = self.schema
        for component in reference[2:].split("/"):
            target = target[component.replace("~1", "/").replace("~0", "~")]

        expanded = cast(dict[str, Any], self.visit(target, active | {reference}))

        return _merge(expanded, self.visit({key: item for key, item in value.items() if key != "$ref"}, active))


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    result = base | extra
    first, second = base.get("description"), extra.get("description")
    if first and second and first != second:
        result["description"] = f"{second} {first}"

    return result


def _select_declared_type(schema: dict[str, Any]) -> dict[str, Any]:
    """Replace the alternatives with the only one of the type that the schema declares."""
    alternatives = schema.get("anyOf", [])
    if alternatives and schema.get("type"):
        matching = [branch for branch in alternatives if branch.get("type") == schema["type"]]
        if len(matching) == 1:
            return _merge(matching[0], {key: item for key, item in schema.items() if key != "anyOf"})

    return schema


def _describe_constraints(schema: dict[str, Any]) -> None:
    constraints = {key: schema[key] for key in CONSTRAINTS if key in schema}
    if constraints.get("minLength") == 1:
        # A model expects that a text has content, so this limit tells it nothing.
        del constraints["minLength"]

    if not constraints:
        return

    note = "Constraints: " + ", ".join(f"{key} {limit}" for key, limit in constraints.items())
    description = str(schema.get("description", ""))
    if note not in description:
        schema["description"] = (description + " " + note).strip()


def _show_property_types(schema: dict[str, Any]) -> None:
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    for name, field in properties.items():
        if name not in required:
            properties[name] = field = _without_null(field)

        alternatives = field.get("anyOf", [])
        kind = alternatives[0].get("type") if alternatives else None
        if kind is not None and all(branch.get("type") == kind for branch in alternatives):
            field["type"] = kind


def _without_null(field: dict[str, Any]) -> dict[str, Any]:
    """Drop the null alternative of an optional field: the model omits the field instead."""
    alternatives = field.get("anyOf")
    if not alternatives or "default" not in field or field["default"] is not None:
        return field

    nonnull = [branch for branch in alternatives if branch.get("type") != "null"]
    if not nonnull or len(nonnull) == len(alternatives):
        return field

    outer = {key: item for key, item in field.items() if key not in {"anyOf", "default"}}

    return _merge(nonnull[0], outer) if len(nonnull) == 1 else outer | {"anyOf": nonnull}
