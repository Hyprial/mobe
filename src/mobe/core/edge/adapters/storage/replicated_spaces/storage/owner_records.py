"""Create-only owner files and their committed OrgFS writer metadata."""

from collections.abc import Iterator
from pathlib import Path

from mobe.core.runtime.ports import StorageError
from mobe.kernel import ipc_errors, read_private_file, secure_private_directory, write_private_file_atomic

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


class PrivateApprovalFiles:
    """Immutable local files corroborating the signed operations in OrgFS."""

    def __init__(self, state_dir: Path) -> None:
        self.directory = state_dir / "owner-device-approvals"

    def files(self) -> Iterator[tuple[str, bytes]]:
        try:
            secure_private_directory(self.directory)
        except FileNotFoundError:
            return
        for path in self.directory.glob("*.json"):
            data, _ = read_private_file(path, max_bytes=65536)
            yield path.name, data

    def create(self, name: str, content: bytes) -> None:
        secure_private_directory(self.directory, create=not self.directory.exists())
        path = self.directory / name
        if not path.exists():
            try:
                write_private_file_atomic(path, content, exclusive=True)
            except (OSError, RuntimeError) as error:
                try:
                    path.stat()
                except FileNotFoundError:
                    raise error from None
                except OSError as inspection_error:
                    raise StorageError(
                        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"}
                    ) from inspection_error
                raise StorageError(
                    ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"}
                ) from error
