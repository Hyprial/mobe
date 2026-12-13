"""Group message and membership blocks in the participant chat space."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from mobe.core.domain.messaging.conversations.groups.model import GroupEntry, ordered
from mobe.core.domain.messaging.conversations.record.blocks import (
    ROOT as GROUPS_ROOT, SUFFIX, append_blocks, read_blocks,
)
from mobe.core.domain.messaging.conversations.record.contracts import RecordUnavailable
from mobe.core.domain.messaging.conversations.record.kinds import (
    BlockOverlays,
    EMPTY_OVERLAYS,
    merge_overlays,
    parse_block_overlays,
)
from mobe.core.runtime.ports import StorageError
from mobe.kernel import ORGFS_CONTENT_PENDING, is_group_id_segment


class GroupPlacement(Protocol):
    """Where a group document is read from and written to."""

    def fs(self) -> Any: ...

    def write_space(self) -> str | None: ...

    def read_fs(self) -> Any: ...

    def read_spaces(self, fs: Any) -> Sequence[str]: ...


def _require_group(group_id: str) -> None:
    if not isinstance(group_id, str) or not is_group_id_segment(group_id):
        raise ValueError(f"not a group conversation id: {group_id!r}")


def _unavailable(error: Exception) -> RecordUnavailable:
    return RecordUnavailable(str(getattr(error, "code", type(error).__name__)))


@dataclass(frozen=True)
class GroupRead:
    entries: tuple[GroupEntry, ...]
    pending: bool
    overlays: BlockOverlays = EMPTY_OVERLAYS


class GroupLog:
    """Appends to and reads group documents over a ``GroupPlacement``."""

    def __init__(self, *, placement: GroupPlacement) -> None:
        self._placement = placement

    def read(self, group_id: str) -> tuple[GroupEntry, ...]:
        """The group's entries by ``(createdAtMs, entryId)``; raises ``RecordUnavailable``."""

        return self.read_status(group_id).entries

    def read_status(self, group_id: str) -> GroupRead:
        """The group's confirmed entries and whether any document content is pending."""

        _require_group(group_id)
        try:
            fs = self._placement.read_fs()
            spaces = tuple(self._placement.read_spaces(fs))
            return self._read_files(fs, spaces, group_id)
        except RecordUnavailable:
            raise
        except Exception as error:  # noqa: BLE001 - any OrgFS failure is an unavailable record
            raise _unavailable(error) from error

    def groups(self) -> tuple[str, ...]:
        """Every group id a readable home has a file for; raises ``RecordUnavailable``."""

        try:
            fs = self._placement.read_fs()
            found = {
                str(node.name).removesuffix(SUFFIX)
                for space in self._placement.read_spaces(fs)
                for node in self._listing(fs, space, GROUPS_ROOT, recursive=False)
                if node.kind == "doc" and node.name.endswith(SUFFIX)
                and is_group_id_segment(node.name.removesuffix(SUFFIX))
            }
        except RecordUnavailable:
            raise
        except Exception as error:  # noqa: BLE001 - any OrgFS failure is an unavailable record
            raise _unavailable(error) from error
        return tuple(sorted(found))

    def append(self, group_id: str, entries: Sequence[GroupEntry]) -> dict[str, GroupEntry]:
        """Append *entries*; every one of them as stored, by entry id."""

        _require_group(group_id)
        if any(entry.conversation_id != group_id for entry in entries):
            raise ValueError(f"every entry must belong to {group_id}")
        if any(GroupEntry.from_line(entry.to_line()) != entry for entry in entries):
            raise ValueError("an entry would not read back from its own line")
        try:
            return self._append(group_id, entries)
        except RecordUnavailable:
            raise
        except Exception as error:  # noqa: BLE001 - any OrgFS failure is an unavailable record
            raise _unavailable(error) from error

    def _append(self, group_id: str, entries: Sequence[GroupEntry]) -> dict[str, GroupEntry]:
        fs = self._placement.fs()
        space = self._placement.write_space()
        if not space:
            raise RecordUnavailable("no-owner-home-space")
        spaces = tuple(dict.fromkeys((*self._placement.read_spaces(fs), space)))
        existing = self._read_files(fs, spaces, group_id)
        if existing.pending:
            raise RecordUnavailable(ORGFS_CONTENT_PENDING)
        present = {entry.entry_id: entry for entry in existing.entries}
        fresh: dict[str, str] = {}
        for entry in entries:
            if entry.entry_id not in present:
                fresh.setdefault(entry.entry_id, entry.to_line().rstrip())
        if fresh:
            stored = append_blocks(fs, space, group_id, fresh)
            for key in fresh:
                item = GroupEntry.from_line(stored[key])
                if item is None or item.conversation_id != group_id or item.entry_id != key:
                    raise RecordUnavailable("invalid-group-block")
                present[key] = item
        return {entry.entry_id: present[entry.entry_id] for entry in entries}

    def _read_files(self, fs: Any, spaces: Sequence[str], group_id: str) -> GroupRead:
        found: list[GroupEntry] = []
        overlay_sets: list[BlockOverlays] = []
        pending = False
        for space in spaces:
            try:
                values = read_blocks(fs, space, group_id)
            except StorageError as error:
                if error.code != ORGFS_CONTENT_PENDING:
                    raise
                pending = True
                continue
            overlay_sets.append(parse_block_overlays(values))
            for key, value in values.items():
                entry = GroupEntry.from_line(value)
                if entry and entry.entry_id == key and entry.conversation_id == group_id:
                    found.append(entry)
        overlays = merge_overlays(overlay_sets) if overlay_sets else EMPTY_OVERLAYS
        return GroupRead(ordered(found), pending, overlays)

    @staticmethod
    def _listing(fs: Any, space: str, path: str, *, recursive: bool) -> tuple[Any, ...]:
        try:
            return tuple(fs.listdir(space, path, recursive=recursive))
        except StorageError as error:
            if error.code == "unknown-doc":
                return ()
            raise


__all__ = ["GROUPS_ROOT", "GroupLog", "GroupPlacement"]
