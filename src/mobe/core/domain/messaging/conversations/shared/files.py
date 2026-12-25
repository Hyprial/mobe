# Where a conversation file is (design conversation-files-2026-12-24):
# - One block document per conversation, ``conversations/<id>.conversation`` in
#   the local author's owner-home space.  The ending differs from the
#   ``.blocks`` records of today, whose readers look for that ending, so the
#   two never meet.  ``SUFFIX`` is the only place that names it.
# - The homes of one author are read as a union and written to the lowest id,
#   the rule of every other record in the owner home.
# - The store is used through the port ``EntryStore`` (``runtime/ports``): there is
#   no way here to write a whole file, and a new entry never decodes the others.
#   ``core/app`` hands the store over with ``Placement``.
"""The conversation files of this device, by conversation and entry key."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import threading
from typing import Any, Protocol

from mobe.core.domain.messaging.conversations.record.contracts import unknown_commit_state
from mobe.core.runtime.ports import EntryChange, EntryStore, StorageError, StoreWatch

ROOT = "conversations"
SUFFIX = ".conversation"


class Placement(Protocol):
    """Where the local author's records live (``OwnerHomePlacement``)."""

    def fs(self) -> EntryStore: ...

    def read_fs(self) -> EntryStore: ...

    def authority(self) -> str: ...

    def read_spaces(self, fs: EntryStore, authority: str) -> tuple[str, ...]: ...

    def write_space(self, authority: str) -> str | None: ...


class ConversationFiles:
    """Entries of conversation files, read and written one key at a time."""

    def __init__(
        self, placement: Placement, changed: Callable[[str, tuple[str, ...] | None], None]
    ) -> None:
        self._placement = placement
        self._changed = changed
        self._lock = threading.Lock()
        self._watches: dict[tuple[int, str], tuple[EntryStore, StoreWatch]] = {}
        self._seen: tuple[EntryStore, tuple[str, ...]] | None = None
        self._version = 0

    def _open(self) -> tuple[EntryStore, tuple[str, ...]]:
        """The store and the home spaces, each watched from its first use."""

        fs = self._placement.read_fs()
        spaces = tuple(sorted(self._placement.read_spaces(fs, self._placement.authority())))
        with self._lock:
            if self._seen is None or self._seen[0] is not fs or self._seen[1] != spaces:
                self._seen = (fs, spaces)
                self._version += 1
            for space in spaces:
                if (id(fs), space) not in self._watches:
                    self._watches[id(fs), space] = (
                        fs, fs.watch(space, f"{ROOT}/*{SUFFIX}", self._notify)
                    )
        return fs, spaces

    def _notify(self, event: EntryChange) -> None:
        name = event.node.path.removeprefix(f"{ROOT}/").removesuffix(SUFFIX)
        self._changed(name, event.entries)

    def authority(self) -> str:
        """The local author, under whom the records of today are filed too."""

        return self._placement.authority()

    def homes(self) -> int:
        """One more each time a different store or set of homes is seen, never going back."""

        self._open()
        with self._lock:
            return self._version

    def names(self) -> list[str]:
        """Every conversation that has a file here."""

        fs, spaces = self._open()
        found: set[str] = set()
        for space in spaces:
            nodes = _present(lambda: fs.listdir(space, ROOT, recursive=False), ())
            found.update(
                node.name.removesuffix(SUFFIX) for node in nodes
                if node.kind == "doc" and node.name.endswith(SUFFIX)
            )
        return sorted(found)

    def keys(self, name: str) -> tuple[str, ...]:
        """All entry keys of a conversation; no value is read."""

        fs, spaces = self._open()
        return tuple(dict.fromkeys(
            key for space in spaces for key in _present(lambda: fs.entry_keys(space, _path(name)), ())
        ))

    def read(self, name: str, keys: Iterable[str]) -> dict[str, str]:
        """The values of the given keys that exist."""

        fs, spaces = self._open()
        wanted = tuple(keys)
        values: dict[str, str] = {}
        for space in reversed(spaces):
            values.update(_present(lambda: fs.read_entries(space, _path(name), wanted), {}))
        return values

    def put(self, name: str, key: str, value: str, *, replace: bool = False) -> None:
        """Save one entry; on return it is on disk."""

        fs = self._placement.fs()
        space = self._placement.write_space(self._placement.authority())
        if space is None:
            raise StorageError("unavailable", {"message": "no home space"})
        self._open()
        try:
            fs.put_entry(space, _path(name), key, value, replace=replace)
        except StorageError as error:
            if error.code != "unknown-doc":
                raise
            _make_root(fs, space)
            fs.put_entry(space, _path(name), key, value, replace=replace)

    def close(self) -> None:
        with self._lock:
            for held in self._watches.values():
                held[1].close()
            self._watches.clear()


def _path(name: str) -> str:
    return f"{ROOT}/{name}{SUFFIX}"


def _present(read: Callable[[], Any], absent: Any) -> Any:
    try:
        return read()
    except StorageError as error:
        if error.code == "unknown-doc":
            return absent
        raise


def _make_root(fs: EntryStore, space: str) -> None:
    try:
        fs.mkdir(space, ROOT)
    except StorageError as error:
        if unknown_commit_state(error) is not None:
            raise StorageError("unavailable") from error
        if error.code != "invalid-argument":
            raise
