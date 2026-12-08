"""Create-only owner files and their committed OrgFS writer metadata."""

from collections.abc import Iterator

from mobe.core.runtime.ports.interface import OwnerFileSnapshot
from ..api import OrgFs, OrgFsError


class OrgFsDeviceRecordStore:
    def __init__(self, fs: OrgFs) -> None:
        self._fs = fs

    @property
    def author(self) -> str | None:
        return getattr(self._fs, "author", None)

    def _read(self, space_id: str, node_id: str) -> OwnerFileSnapshot:
        row = self._fs.read_text_snapshot(space_id, f"id:{node_id}", include_recorded_authors=True)
        return OwnerFileSnapshot(row.node.path, row.content, row.node.modified_by, row.recorded_authors)

    def files(self, space_id: str, prefix: str) -> Iterator[tuple[str, OwnerFileSnapshot]]:
        for node in self._fs.listdir(space_id, ""):
            if node.name.startswith(prefix):
                yield node.name, self._read(space_id, node.node_id)

    def create_or_read(
        self, space_id: str, name: str, content: str,
    ) -> Iterator[OwnerFileSnapshot] | None:
        try:
            self._fs.write_text(space_id, name, content, create_only=True)
        except OrgFsError as error:
            if error.code not in {"stale-write", "ambiguous-path"}:
                raise
            copies = self._fs.resolve(space_id, name)
            if not copies:
                raise
            return (self._read(space_id, node.node_id) for node in copies)
        return None
