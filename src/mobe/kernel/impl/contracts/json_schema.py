# Decision record (json_schema, 2026-12-11):
# - JSON Schema ``pattern`` is an ECMA-262 regular expression where, without the
#   multiline flag, ``$`` matches only at the end of the string. Python's
#   ``jsonschema`` evaluates ``pattern`` via ``re.search``, where ``$`` also
#   matches before one trailing line feed.
# - ``SchemaValidator`` extends ``Draft202012Validator`` by replacing only the
#   ``pattern`` keyword validator so that unescaped ``$`` anchors outside
#   character classes are rewritten to ``\Z`` before compilation. Search
#   semantics, ``^``, non-string pass-through, flags, and the exact
#   ``ValidationError`` message shape remain identical to the library.
# - Compiled patterns are cached via ``functools.lru_cache``.
"""Product Draft 2020-12 JSON Schema validator with ECMA-262 end-anchor semantics."""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import lru_cache
from typing import Any

from jsonschema import Draft202012Validator, ValidationError, validators

__all__ = [
    "SchemaValidator",
    "compile_ecma_pattern",
    "rewrite_end_anchors",
]


def rewrite_end_anchors(pattern: str) -> str:
    """Rewrite unescaped ``$`` end anchors outside character classes to ``\\Z``."""

    out: list[str] = []
    in_class = False
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "\\":
            if index + 1 < length:
                out.append(pattern[index : index + 2])
                index += 2
            else:
                out.append(char)
                index += 1
            continue
        if in_class:
            out.append(char)
            index += 1
            if char == "]":
                in_class = False
            continue
        if char == "[":
            in_class = True
            out.append(char)
            index += 1
            if index < length and pattern[index] == "^":
                out.append("^")
                index += 1
            if index < length and pattern[index] == "]":
                out.append("]")
                index += 1
            continue
        if char == "$":
            out.append(r"\Z")
            index += 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


@lru_cache(maxsize=1024)
def compile_ecma_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a JSON Schema ``pattern`` with ECMA-262 end-anchor semantics."""

    return re.compile(rewrite_end_anchors(pattern))


def _ecma_pattern(
    validator: Any,
    patrn: str,
    instance: Any,
    schema: Any,
) -> Iterator[ValidationError]:
    if (
        validator.is_type(instance, "string")
        and compile_ecma_pattern(patrn).search(instance) is None
    ):
        yield ValidationError(f"{instance!r} does not match {patrn!r}")


SchemaValidator: Any = validators.extend(
    Draft202012Validator,
    validators={"pattern": _ecma_pattern},
)
SchemaValidator.__name__ = "SchemaValidator"
SchemaValidator.__qualname__ = "SchemaValidator"
