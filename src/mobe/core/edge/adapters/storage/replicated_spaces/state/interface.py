# Decision record (C1 state store, 2026-11-25):
# - Frozen surface of docs/design/orgfs-minimal-design-2026-11-25.md section 2.6:
#   ``Batch`` and the ``StateStore`` Protocol are copied from the design text;
#   the only additions are the compaction thresholds (section 2.3, decision 1 of
#   2026-10-29), the doc ids of the two directory documents, the new error code
#   string and the in-process failure type ``StateStoreBroken``.
# - ``ORGFS_LAYOUT_UNSUPPORTED`` is registered in the frozen wire code table
#   (``mobe/error/codes.py``, phase D P0) and re-exported from here so the
#   package's callers keep one import site.
# - ``StateStoreBroken`` is not a wire error: it says a commit failed after its
#   batch became durable (or a rollback failed), so the in-process view of the
#   files can no longer be trusted until the store is reopened and recovery runs.
# Decision record (#1550, design gui-polls-and-write-locks §B.5.1):
# - ``commit`` leaves in three ways.  A normal return: saved.
#   ``CommitNotWritten``: proven that nothing of the batch was left behind, the
#   store stays usable; ``__cause__`` is the failure.  Anything else: the store
#   is disabled and must be reopened.
# - ``interrupted`` is what a disabled store knows of the batch it was given;
#   ``recovered_digest`` names the batch a reopened store redid.  A batch is
#   saved when it was fully applied or when it is the one that was redone.  No
#   redo does not prove that nothing was saved.
"""Public types of the OrgFS state store (design section 2.6)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from mobe.error.codes import ORGFS_LAYOUT_UNSUPPORTED as ORGFS_LAYOUT_UNSUPPORTED

META_DOC_ID = "meta"
TREE_DOC_ID = "tree"
DIRECTORY_DOC_IDS = (META_DOC_ID, TREE_DOC_ID)

COMPACTION_RECORDS = 500
COMPACTION_BYTES = 1024 * 1024

LAYOUT_VERSION = 3
MIGRATION_GUIDE = "docs/guides/migration-orgfs-minimal.md"


@dataclass(frozen=True, slots=True)
class Batch:
    """One atomic write: ordered appends, then permanent content deletions."""

    appends: tuple[tuple[str, bytes], ...] = ()
    deletes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Interrupted:
    """The batch a disabled store was given, and whether all of it was applied.

    ``digest`` is empty for a batch that is never redone (a single append).
    """

    digest: str
    applied: bool


class CommitNotWritten(Exception):
    """Nothing of the batch was written; the failure is ``__cause__``."""


class StateStoreBroken(RuntimeError):
    """The store must be reopened before it can be used again."""


@runtime_checkable
class StateStore(Protocol):
    """Durable per-document Yjs state of one space."""

    space_id: str
    recovered_batch: bool
    recovered_digest: str | None
    interrupted: Interrupted | None

    def load(self, doc_id: str) -> bytes | None: ...

    def commit(self, batch: Batch) -> None: ...

    def needs_compaction(self, doc_id: str) -> bool: ...

    def has_records(self, doc_id: str) -> bool: ...

    def compact(self, doc_id: str, state: bytes | None = None) -> None: ...

    def close(self) -> None: ...
