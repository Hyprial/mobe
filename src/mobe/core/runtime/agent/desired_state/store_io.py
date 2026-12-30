# Decision record (W1E-2, 2026-11-21):
# - _atomic_json_write relies on tempfile.mkstemp (0o600 on POSIX) plus the
#   outer state_dir gate and process umask instead of redundant os.chmod.
"""DesiredStateStore storage IO cluster: sqlite import migration and atomic JSON document IO."""

from __future__ import annotations

from .documents import DesiredState
from .retired_runs import remember_replaced_sessions
import json
import os
import tempfile
import time
from pathlib import Path
from mobe.kernel import DesiredStateError  # canonical defs (MP-1)

class _DesiredStateStoreIoMixin:
    """DesiredStateStore cluster; the composing class owns the state."""

    def _migrate_into_sqlite(self) -> None:
        """Absorb a pre-SQLite home -- Allen's ruling, one rule:

        At construction: if the canonical ``.v1`` document exists, import
        it in ONE transaction (replace-all; re-importing the same data is
        lossless, so this is idempotent) and then archive the file as
        ``.v1.migrated-<ts>`` (kept, not deleted).  If it does not exist,
        do nothing.

        Two properties here are pinned, not decoration (mobe-developer
        review):

        - The import reads ONLY the ``.v1`` file; ``desired-state.json``
          is never looked at.  On every real upgraded machine that file
          holds the migration.py poison pill (marker
          ``__mobe_desired_state_schema_v1__``) -- reading it would import
          a harness named "rollback-blocked".
        - The archive rename is FATAL on failure (nothing catches it).
          Re-import being lossless relies on the .v1 being gone once
          imported: a rename failure left in place would make the next
          start replace newer SQLite state with the stale document,
          silently.  A crash between the commit and the rename is the
          benign variant -- the next start re-imports the same data and
          the rename succeeds.
        """

        if not self.versioned_path.exists():
            return
        original, state = self._read_import_document(self.versioned_path)
        self._sqlite_shadow.write_document(state.to_json(), migration_backup=original)
        self.versioned_path.rename(self._archive_path(self.versioned_path))

    def _end_retired_runs(self) -> None:
        """Rewrite the rows of runs without a terminal once.

        Reading them converted is not enough: lifecycle admission writes single
        rows, so an old unfinished receipt would stay in the database.
        """

        if remember_replaced_sessions(self.state_db):
            self.save(self.load())

    @classmethod
    def _count_unimported_connectors(cls, state_dir: Path) -> int:
        path = cls._import_path(state_dir / "desired-state.json")
        if not path.exists():
            return 0
        _, state = cls._read_import_document(path)
        return len(state.harnesses) + len(state.adapters)

    @staticmethod
    def _import_path(legacy_path: Path) -> Path:
        """Find the canonical import document, never the retired marker."""
        return Path(f"{legacy_path}.v1")

    @classmethod
    def _read_import_document(cls, path: Path) -> tuple[dict[str, object], DesiredState]:
        """Read and validate a canonical ``.v1`` document without importing it."""
        raw = cls._read_json(path)
        try:
            state = DesiredState.from_json(raw)
        except DesiredStateError as error:
            raise DesiredStateError(f"cannot import desired state from {path}: {error}") from error
        assert isinstance(raw, dict)
        return raw, state

    @staticmethod
    def _archive_path(path: Path) -> Path:
        stamp = int(time.time())
        candidate = Path(f"{path}.migrated-{stamp}")
        counter = 0
        while candidate.exists():
            counter += 1
            candidate = Path(f"{path}.migrated-{stamp}-{counter}")
        return candidate

    @staticmethod
    def _read_json(path: Path) -> object:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise DesiredStateError(
                f"cannot read desired state {path}: {error}"
            ) from error

    @staticmethod
    def _atomic_json_write(path: Path, value: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(value, stream, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
