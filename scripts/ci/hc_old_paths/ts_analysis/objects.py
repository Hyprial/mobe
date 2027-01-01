"""Object shapes and shallow aliases for the TypeScript guard.

An unshared conditional rebind can update the same accumulator even if it
has sources. Taking a reference to it or registering a view invalidates reuse.
Track all definite keys until they first become optional, including explicit
undefined. Beyond that, revisit only values that can change when absent.

A shallow spread exposes children taken from a referenced object. Conditional
joins keep those shared children and existing alias links as sources. Writes
through a merged child mark its possible sources and their merged views, and
writes to a source also mark its views. Deletes through a merged alias preserve
possible fields. Direct shallow copies retain identity and exact deletes. A
replacement of a spread key selects a new child independently of earlier links.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from weakref import WeakSet


@dataclass(eq=False, repr=False)
class ObjectValue:
    fields: dict[str, str | ObjectValue | None] = field(default_factory=dict)
    unknown_keys: bool = False
    scope: int = 0
    revisit_fields: set[str] | None = None
    optional_fields: set[str] = field(default_factory=set)
    sources: tuple[ObjectValue, ...] = ()
    views: WeakSet[ObjectValue] | None = field(default=None, init=False)
    shared: bool = field(default=False, init=False)

    def share(self) -> None:
        self.shared = True
        self.revisit_fields = None

    def add_source(self, source: ObjectValue) -> None:
        if source in self.sources:
            return
        self.sources += (source,)
        source.share()
        if source.views is None:
            source.views = WeakSet()
        source.views.add(self)

    def obscure_fields(self) -> None:
        self.fields = dict.fromkeys(self.fields)
        self.unknown_keys = True

    def spread(self, spread: ObjectValue | None) -> None:
        previous = self.fields
        if spread is None or spread.unknown_keys:
            self.obscure_fields()
        if spread is None:
            return
        for key, value in spread.fields.items():
            if spread.shared and isinstance(value, ObjectValue):
                value.share()
            if key not in spread.optional_fields:
                self.optional_fields.discard(key)
            elif key not in previous:
                self.optional_fields.add(key)
            elif (old := previous[key]) != value:
                value = merge_objects(old, value, self.scope, depth=1)
            self.fields[key] = value


def merge_objects(
    before: str | ObjectValue | None, after: str | ObjectValue | None, scope: int, depth: int = 0,
) -> ObjectValue | None:
    if before is after:
        return before if isinstance(before, ObjectValue) else None
    sources = tuple(value for value in (before, after) if isinstance(value, ObjectValue))
    if depth > 12 or not sources:
        return None
    left = before if isinstance(before, ObjectValue) else ObjectValue(unknown_keys=True)
    right = after if isinstance(after, ObjectValue) else ObjectValue(unknown_keys=True)
    accumulator = left.revisit_fields if depth == 0 else None
    if accumulator is not None:
        fields, optional, keys = left.fields, left.optional_fields, accumulator
    else:
        fields, optional, keys = {}, set(), left.fields.keys()
    revisit = set()
    for key in keys | right.fields.keys():
        if key not in left.fields or key not in right.fields or key in left.optional_fields or key in right.optional_fields:
            optional.add(key)
        old, new = left.fields.get(key), right.fields.get(key)
        if depth and left.shared and isinstance(old, ObjectValue):
            old.share()
        if depth and right.shared and isinstance(new, ObjectValue):
            new.share()
        value = old if old == new else merge_objects(old, new, scope, depth + 1)
        fields[key] = value
        may_change_when_absent = value is not None and (
            old == new or isinstance(old, ObjectValue) and isinstance(new, ObjectValue)
        )
        if key not in optional or may_change_when_absent:
            revisit.add(key)
    unknown_keys = left.unknown_keys or right.unknown_keys
    if accumulator is not None:
        result = left
        result.revisit_fields = revisit
        result.unknown_keys = unknown_keys
    else:
        result = ObjectValue(fields, unknown_keys, scope, revisit, optional)
    for source in sources:
        if source is not result and (source.sources or source.views or (depth and source.shared)):
            result.add_source(source)
    return result


def property_write_targets(receiver: ObjectValue) -> dict[ObjectValue, bool]:
    """Map receivers to whether the write reaches them through a possible alias."""
    targets = {receiver: bool(receiver.sources)}
    pending = list(receiver.sources)
    while pending:
        target = pending.pop()
        if target not in targets:
            targets[target] = True
            pending.extend(target.sources)
    pending = list(targets)
    while pending:
        for view in pending.pop().views or ():
            if view not in targets:
                targets[view] = True
                pending.append(view)
    return targets
