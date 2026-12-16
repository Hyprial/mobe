"""Compile one HTTP result filter for the catalog, examples and validated IPC replies."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from . import _plain


_MARKER = "x-mobe-http-forbidden"


@dataclass(frozen=True)
class HttpResultProjection:
    schema: dict[str, Any]
    filter: Callable[[Any], Any]


def _marked(value: Any) -> bool:
    if isinstance(value, Mapping):
        return _MARKER in value or any(_marked(item) for item in value.values())
    return isinstance(value, (tuple, list)) and any(_marked(item) for item in value)


def _compile(schema: dict[str, Any]) -> Callable[[Any], Any]:
    if "anyOf" in schema:
        variants = schema["anyOf"]
        if len(variants) == 2 and {"type": "null"} in variants:
            branch = next(item for item in variants if item != {"type": "null"})
            project = _compile(branch)
            return lambda value: None if value is None else project(value)
    if schema.get("type") == "array" and isinstance(schema.get("items"), dict):
        project = _compile(schema["items"])
        return lambda value: [project(item) for item in value]
    properties = schema.get("properties")
    if (schema.get("type") not in ("object", ["object", "null"], ["null", "object"])
            or not isinstance(properties, dict) or schema.get("additionalProperties") is not False):
        raise ValueError("HTTP result filtering requires closed objects, arrays or nullable objects")
    filters = {}
    for key, field in list(properties.items()):
        if isinstance(field, dict) and field.get(_MARKER) is True:
            del properties[key]
        elif _marked(field):
            filters[key] = _compile(field)
    if "required" in schema:
        schema["required"] = [key for key in schema["required"] if key in properties]

    def select(value):
        if value is None:
            return None
        return {
            key: filters[key](item) if key in filters else item
            for key, item in value.items() if key in properties
        }

    return select


def project_http_result(schema: Mapping[str, Any]) -> HttpResultProjection | None:
    """Only a property of a closed object can opt out of an HTTP success response."""
    if not _marked(schema):
        return None
    public = _plain(schema)
    select = _compile(public)
    if _marked(public):
        raise ValueError("unsupported HTTP result marker location")
    return HttpResultProjection(public, select)
