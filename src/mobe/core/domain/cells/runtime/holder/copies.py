"""Apply the holder table to Agent copies on the pass thread.

Only the cache carries work across restarts. A copy version may suppress a
future scan, so record it after the local commit. An outstanding correction
is then retried by the ordinary dirty flush. The runtime lock protects the
identity check and the local commit, never an organization write.
A pending first write needs no repair until a document blocks it. Tending
an empty path would start the repair delay before the first create attempt.
Legacy reads never supply current-path copy versions. A newly confirmed
holder checks current content before removing a legacy document because a
previous read-only pass may have adopted a newer legacy revision.
The pass snapshot of membership never authorizes a write to a document. The
Agent may move to another device of the owner during the pass. That device
then owns the node at the shared path. One live check serves adoption,
every full write, every repair and every step of a withdrawal, with or
without a local cell. A full write asks it once the version it writes over is
known, or once the path is known to be empty: before the writer's directory
is made and again before the document. Unconfirmed, nothing is written, no
copy is recorded and the cell stays dirty.
A retired cell holds the Agent only until it is written, so nothing withdraws
its copies afterwards. In an excluded space such a cell therefore reads its
documents in flush and withdraws each verified one first. A document it
cannot verify stays as it is and does not hold the cell back.
A space this device is leaving is marked in ``leaving`` before the leave withdraws
its documents there. The mark is set and last read under the runtime lock. It hides
the space from the targets of a pass, makes every copy there unavailable and fails
the live check, so a pass that already chose its targets stops at its last check
without a warning, a conflict or a delay. The leave clears the mark; a pass also
drops it once the space is no longer listed, whoever removed the local copy.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from mobe.core.domain.cells.model import Cell, CellError, CellScope
from mobe.core.domain.cells.ports import SpaceRef
from mobe.core.domain.cells.runtime.mirror import (
    DocumentDeferred,
    ReadResult,
    Rejection,
    RemoteCopy,
    WriterOf,
)
from mobe.core.runtime.ports import StorageError

from . import Action, ConflictWait, decide
from .publication import Row
from .withdrawal import Publication

if TYPE_CHECKING:
    from mobe.core.domain.cells.runtime.service import CellRuntime


def _milliseconds() -> int:
    return time.monotonic_ns() // 1_000_000


class AgentCopies:
    def __init__(
        self,
        runtime: CellRuntime,
        holder: Callable[[str], bool | None],
        monotonic_ms: Callable[[], int] | None,
    ) -> None:
        self.rt = runtime
        from ..retirement import Departure, Retirement

        self.registry = holder
        self.retirement = Retirement(self)
        self.publication = Publication(self)
        self.wait = ConflictWait(monotonic_ms or _milliseconds)
        self.written: dict[tuple[str, str], int] = {}
        self.membership: dict[str, bool | None] = {}
        self.unreadable: set[str] = set()
        self.deferred: set[tuple[str, str]] = set()
        self._read_failures: set[tuple[str, str]] = set()
        self._previous_failures: set[tuple[str, str]] = set()
        self._targets: dict[CellScope, tuple[SpaceRef, ...]] = {}
        self._repair_unavailable: set[CellScope] = set()
        self.leaving: set[str] = set()
        self.departure = Departure(self, monotonic_ms or _milliseconds)

    def begin(self) -> None:
        self.wait.expire()
        self.membership.clear()
        self.unreadable.clear()
        self.deferred.clear()
        self._previous_failures, self._read_failures = self._read_failures, set()
        self._targets.clear()
        self._repair_unavailable.clear()
        snapshot = getattr(self.registry, "begin_pass", None)
        if snapshot is not None:
            snapshot()
        self.publication.begin()
        if self.leaving:
            self._drop_unlisted_marks()

    def _drop_unlisted_marks(self) -> None:
        scope = CellScope.of_org()
        try:
            listed = self.rt._spaces.write_spaces(scope, self.rt._identity.writer)
        except Exception:
            return
        self._targets[scope] = listed
        with self.rt._lock:
            self.leaving.intersection_update({space.space_id for space in listed})

    def _lookup(self, aid: str, *, live: bool = False) -> bool | None:
        lookup = (
            getattr(self.registry, "live", self.registry) if live else self.registry
        )
        try:
            return lookup(aid)
        except Exception as error:
            self.rt._log(
                "warn", "cell.agent_registry_failed", errorType=type(error).__name__
            )
            return None

    def require(self, aid: str) -> None:
        action = decide(self._lookup(aid, live=True), "none", "none", False)
        if action is Action.A1_DEFER:
            raise CellError("registry-unavailable")
        if action is Action.A2_EMPTY:
            raise CellError("not-authority")
        if action is not Action.A5_CREATE:
            raise CellError("registry-unavailable")

    def held(self, cell: Cell) -> bool | None:
        return self.membership_for(cell.binding.value, cell)

    def membership_for(self, aid: str, cell: Cell | None) -> bool | None:
        with self.rt._lock:
            if aid in self.membership:
                return self.membership[aid]
            result = self._lookup(aid)
            if result is False:
                result = self._lookup(aid, live=True)
            if result is not False:
                self.membership[aid] = result
                return result
            return self._pending_retirement(cell)

    def _pending_retirement(self, cell: Cell | None) -> bool:
        return (
            not self.retirement.enabled
            and cell is not None
            and cell.retired
            and self.rt._cells.get(cell.cell_id) is cell
            and cell.cell_id in self.rt._dirty
        )

    def _membership_matches(self, cell: Cell, sid: str, held: bool) -> bool:
        """Under the runtime lock, veto a stale row without choosing another one."""
        return self._live_membership(cell.binding.value, cell, cell.cell_id, sid, held)

    def _live_membership(
        self, aid: str, cell: Cell | None, cid: str, sid: str, held: bool
    ) -> bool:
        if sid in self.leaving:
            return False
        current = self._lookup(aid, live=True)
        if current is False:
            current = self._pending_retirement(cell)
        if current is held:
            return True
        self.deferred.add((cid, sid))
        return False

    def still_holder(self, aid: str, cid: str, sid: str) -> bool:
        """Confirm the holder live before a document changes, even without a local cell."""
        with self.rt._lock:
            return self._live_membership(aid, self.rt._cells.get(cid), cid, sid, True)

    def _local(self, cell: Cell | None) -> str:
        if cell is None:
            return "none"
        with self.rt._lock:
            dirty = cell.cell_id in self.rt._dirty
        if cell.retired:
            return "retired-unwritten" if dirty else "retired-written"
        return "dirty" if dirty else "clean"

    def write_spaces(self, scope: CellScope) -> tuple[SpaceRef, ...]:
        if scope not in self._targets:
            self._targets[scope] = self.rt._spaces.write_spaces(
                scope, self.rt._identity.writer
            )
        targets = self._targets[scope]
        if not self.leaving:
            return targets
        with self.rt._lock:
            leaving = frozenset(self.leaving)
        return tuple(space for space in targets if space.space_id not in leaving)

    def repair_spaces(self, cell: Cell) -> tuple[SpaceRef, ...]:
        action = decide(self.held(cell), self._local(cell), "unverified", False)
        if action is not Action.A15_REPAIR or cell.scope in self._repair_unavailable:
            return ()
        try:
            targets = self.write_spaces(cell.scope)
        except Exception:
            self._repair_unavailable.add(cell.scope)
            return ()
        cid = cell.cell_id
        with self.rt._lock:
            dirty = cid in self.rt._dirty
            blocked = {s.space_id for s in targets if (s.space_id, cid) in self.rt._blocked}
        copies = self.rt._cache.copies(cid) if dirty else {}
        return tuple(
            space for space in targets
            if (not dirty or space.space_id in copies or space.space_id in blocked)
            and not self.unavailable(cid, space.space_id)
            and not self.wait.active((cid, space.space_id))
            and self.publication.row(cell, space.space_id, "unverified") is Row.B11
        )

    def allow_repair(self, cell: Cell, sid: str) -> bool:
        """Only a changed document needs a live check after the shared listing."""
        row = self.publication.row(cell, sid, "unverified", live=True)
        return row is Row.B11 and self.still_holder(cell.binding.value, cell.cell_id, sid)

    def unchanged(self, cell: Cell, sid: str) -> bool:
        return self.publication.row(cell, sid, "present") in (Row.B2, Row.B7)

    def can_clean(self, cell: Cell, spaces: tuple[SpaceRef, ...]) -> bool:
        copies = self.rt._cache.copies(cell.cell_id)
        for space in spaces:
            sid = space.space_id
            if self.unavailable(cell.cell_id, sid):
                return False
            row = self.publication.row(cell, sid, "missing")
            if row is Row.B5:
                continue
            if row is not Row.B8 or (not cell.retired and sid not in copies):
                return False
        return True

    def unavailable(self, cid: str, sid: str) -> bool:
        return (
            sid in self.leaving
            or sid in self.unreadable
            or (cid, sid) in self.deferred
        )

    def missing(self, cell: Cell, space: str, *, drop: bool = True) -> None:
        rt = self.rt
        with rt._lock:
            if rt._cells.get(cell.cell_id) is not cell:
                return
            if not self._membership_matches(cell, space, True):
                return
            self._mark_missing(cell, space, drop=drop)
        rt.kick()

    def _mark_missing(self, cell: Cell, space: str, *, drop: bool) -> None:
        """Apply a missing copy after identity and membership checks under the lock."""
        if cell.retired:
            return
        key = (cell.cell_id, space)
        self.written.pop(key, None)
        self.rt._cache.put(cell, dirty=True)
        self.rt._dirty.add(cell.cell_id)
        if drop:
            self.rt._cache.drop_copy(*key)

    def check_missing(self, cell: Cell, space: SpaceRef) -> None:
        sid = space.space_id
        if self.unavailable(cell.cell_id, sid) or self.held(cell) is not True:
            return
        row = self.publication.row(cell, sid, "missing")
        if row is Row.B5:
            self._excluded_ready(space, cell)
            return
        if row is not Row.B8:
            return
        action = decide(True, self._local(cell), "none", False)
        if action is not Action.A7_REBUILD:
            return
        try:
            present = self.rt._mirror.stat(space, cell.kind, cell.cell_id)
        except Exception:
            self.unreadable.add(sid)
            return
        if present is None:
            self.missing(cell, sid)

    def _stat_failed(self, cell: Cell, sid: str) -> None:
        row = self.publication.row(cell, sid, "unreadable")
        if row is Row.B13 and decide(True, self._local(cell), "unreadable", False) is Action.A14_RETRY:
            self.unreadable.add(sid)
        elif row in (Row.A1, Row.B1, Row.B10):
            self.deferred.add((cell.cell_id, sid))

    def defer_read(self, cid: str, sid: str, error_type: str) -> None:
        """Warn once across flush and scan until a pass without this failure."""
        key = cid, sid
        self.deferred.add(key)
        if key not in self._read_failures and key not in self._previous_failures:
            self.rt._log(
                "warn",
                "cell.scan_failed",
                space=sid,
                kind="agent",
                cell=cid,
                errorType=error_type,
            )
        self._read_failures.add(key)

    def _excluded_ready(
        self, space: SpaceRef, cell: Cell, writer_of: WriterOf | None = None
    ) -> bool:
        """A failed listing blocks flush, and so does a retiring cell's verified copy."""
        rt = self.rt
        cid, sid = cell.cell_id, space.space_id
        found: tuple[ReadResult, ...] = ()
        try:
            if writer_of is not None and cell.retired:
                present, found = rt._mirror.documents(space, cid, writer_of)
            else:
                present = rt._mirror.stat(space, cell.kind, cid) is not None
        except DocumentDeferred as error:
            self.defer_read(cid, sid, str(error))
            return False
        except Exception:
            self._stat_failed(cell, sid)
            return False
        self.written.pop((cid, sid), None)
        if not present and sid in rt._cache.copies(cid):
            rt._cache.drop_copy(cid, sid)
        verified = [
            copy for copy in found
            if isinstance(copy, RemoteCopy) and copy.cell.authority == rt._authority
        ]
        for copy in verified:
            self.publication.withdraw(space, copy)
        return not verified

    def _read_only(self, found: RemoteCopy, local: Cell | None) -> bool:
        rt = self.rt
        incoming = found.cell
        if local is None:
            return rt._install(found, dropped=None)
        dirty = incoming.cell_id in rt._dirty
        if incoming.revision > local.revision or (
            incoming.revision == local.revision
            and (dirty or rt._outranks(incoming, local))
        ):
            return rt._install(found, dropped=local if dirty else None)
        return False

    def _old(self, space: SpaceRef, found: RemoteCopy, held: bool) -> bool:
        rt = self.rt
        cell = found.cell
        cid, sid = cell.cell_id, space.space_id
        with rt._lock:
            local = rt._cells.get(cid)
            if not self._membership_matches(local or cell, sid, held):
                return False
            waiting = self.wait.active((cid, sid))
            action = decide(held, self._local(local), "old", waiting)
            if action is not Action.A17_MIGRATE:
                return False
            if local is not None and local.authority != cell.authority:
                return False
            if not held:
                return self._read_only(found, local)
            if waiting or (local is None and cell.retired):
                return False
        try:
            current = rt._mirror.stat(space, cell.kind, cid)
        except Exception:
            return False
        if current is not None and local is not None:
            try:
                copy = rt._mirror.read(space, cell.kind, cid, (rt._pass_bindings or {}).get)
            except Exception:
                return False
            if not isinstance(copy, RemoteCopy) or copy.cell.authority != cell.authority:
                return False
            if copy.cell.revision < local.revision or not rt._same_content(local, copy.cell):
                return self.observe(space, copy, intent=local)
        if self.publication.row(cell, sid, "present", True, live=True) is not Row.B9:
            return False
        with rt._lock:
            if rt._cells.get(cid) is not local:
                return False
            if not self._membership_matches(local or cell, sid, held):
                return False
            if local is None:
                rt._commit_local(cell)
            if current is None:
                self._mark_missing(local or cell, sid, drop=True)
                rt.kick()
            if cid in rt._dirty or current != rt._cache.copies(cid).get(sid):
                return local is None
        rt._drop_old(found, lambda: self.still_holder(cell.binding.value, cid, sid))
        return False

    def observe(
        self, space: SpaceRef, found: ReadResult, *, intent: Cell | None = None
    ) -> bool:
        sid = space.space_id
        cid = found.cell_id if isinstance(found, Rejection) else found.cell.cell_id
        if self.unavailable(cid, sid):
            return False
        rt = self.rt
        incoming = found.cell if isinstance(found, RemoteCopy) else None
        verified = incoming is not None and incoming.authority == rt._authority
        if found.old_layout and not verified:
            rt._seen[(found.space_id, found.node_id)] = found.version
            return False
        subject = rt.lookup(cid) or incoming
        if subject is None:
            return False
        status = "present" if verified else "unverified"
        row = self.publication.row(subject, sid, status, found.old_layout)
        if row in (Row.B7, Row.B9, Row.B11):
            row = self.publication.row(subject, sid, status, found.old_layout, live=True)
        if row is Row.B4 and isinstance(found, RemoteCopy):
            with rt._lock:
                if not self._membership_matches(rt._cells.get(cid) or subject, sid, True):
                    return False
            self.publication.withdraw(space, found)
            return False
        if row not in (Row.B2, Row.B7, Row.B9, Row.B11):
            return False
        held = row is not Row.B2
        if not held and not self.retirement.adoptable(cid, found):
            return False
        if found.old_layout and isinstance(found, RemoteCopy):
            return self._old(space, found, held)
        key = (cid, sid)
        with rt._lock:
            local = rt._cells.get(cid)
            if intent is not None and local is not intent:
                return False
            if local is not None and local.authority != rt._authority:
                return False
            if not self._membership_matches(local or subject, sid, held):
                return False
            state = "unverified"
            if verified:
                if local is not None and rt._same_content(local, incoming):
                    state = "same"
                else:
                    state = "retired" if incoming.retired else "diff"
            waiting = self.wait.active(key)
            action = decide(held, self._local(local), state, waiting)
            if action in (Action.A1_DEFER, Action.A5_CREATE):
                return False
            if state != "same" or incoming.retired:
                self.written.pop(key, None)
            if action is Action.A11_WAIT:
                self.wait.differing(key)
                return False
            if action is Action.A16_IGNORE:
                return False
            if action is Action.A15_REPAIR:
                if local is not None and not waiting:
                    rt._untrusted_at(sid, cid, found)
                return False
            if not isinstance(found, RemoteCopy):
                return False
            changed = False
            if action in (Action.A3_READ, Action.A6_ADOPT):
                changed = rt._install(found, dropped=None)
            elif action is Action.A4_MERGE:
                changed = self._read_only(found, local)
            elif action is Action.A9_MATCH:
                if waiting:
                    return False
                match = replace(
                    local,
                    revision=max(local.revision, incoming.revision),
                    updated_at_ms=max(local.updated_at_ms, incoming.updated_at_ms),
                )
                behind = incoming.revision < match.revision
                if behind or match != local:
                    rt._cache.put(match, dirty=behind or cid in rt._dirty)
                if match != local:
                    rt._cells[cid] = match
                    rt._publish(cid)
                    changed = True
                if behind:
                    rt._dirty.add(cid)
                    self.written.pop(key, None)
                    rt.kick()
                else:
                    self.written[key] = match.revision
            elif action is Action.A10_CORRECT:
                winner = local
                if local.revision <= incoming.revision:
                    winner = replace(
                        local, revision=incoming.revision + 1, updated_at_ms=rt._clock()
                    )
                rt._commit_local(winner)
                self.written.pop(key, None)
            else:
                return False
            rt._cache.set_copy(cid, sid, found.node_id, found.version)
        if action is not Action.A10_CORRECT:
            rt._unblock(sid, cid)
            return changed
        rt._log(
            "warn",
            "cell.holder_conflict",
            cell=cid,
            space=sid,
            observedRevision=incoming.revision,
        )
        marked = False
        try:
            self._write(space, winner, (found.node_id, found.version))
            targets = self.write_spaces(winner.scope)
            if len(targets) == 1 and targets[0].space_id == sid and self.can_clean(winner, targets):
                rt._finish_write(winner)
        except StorageError as error:
            if error.code != "publication-deferred":
                rt._write_failed(space, winner, error.code)
            else:
                marked = sid in self.leaving
        except Exception as error:
            rt._write_failed(space, winner, type(error).__name__)
        finally:
            if not marked:
                self.wait.attempted(key)
        return True

    def _write(
        self, space: SpaceRef, cell: Cell, expect: tuple[str, str] | None
    ) -> None:
        rt = self.rt
        key = (cell.cell_id, space.space_id)

        if cell.retired and (expect is None or self.retirement.enabled):
            raise StorageError("publication-deferred")

        def confirm() -> None:
            if not self.still_holder(cell.binding.value, *key):
                raise StorageError("publication-deferred")

        def before_write() -> None:
            row = self.publication.row(
                cell, space.space_id, "present" if expect else "missing", live=True
            )
            if row not in (Row.B7, Row.B8):
                raise StorageError("publication-deferred")
            confirm()

        node, version = rt._mirror.write(
            space, cell, expect, before_write=before_write, before_directory=confirm
        )
        row = self.publication.row(cell, space.space_id, "present", live=True)
        if row is Row.B4 and self.still_holder(cell.binding.value, *key):
            self.publication.withdraw(space, RemoteCopy(cell, space.space_id, node, version))
        if row is not Row.B7:
            raise StorageError("publication-deferred")
        rt._cache.set_copy(*key, node, version)
        self.written[key] = cell.revision
        rt._unblock(space.space_id, cell.cell_id)

    def flush(self, space: SpaceRef, cell: Cell, writer_of: WriterOf) -> bool:
        rt = self.rt
        sid = space.space_id
        key = (cell.cell_id, sid)
        held = self.held(cell)
        if held is not True or rt.lookup(cell.cell_id) is not cell:
            return False
        if self.unavailable(cell.cell_id, sid):
            return False
        row = self.publication.row(cell, sid, "missing")
        if row is Row.B5:
            return self._excluded_ready(space, cell, writer_of)
        if row is not Row.B8:
            return False
        expect = rt._cache.copies(cell.cell_id).get(sid)
        written = expect is not None and self.written.get(key) == cell.revision
        waiting = self.wait.active(key)
        if waiting and not written:
            action = decide(held, self._local(cell), "edit", waiting)
            if action is Action.A13_KEEP_EDIT:
                return False
        try:
            current = rt._mirror.stat(space, cell.kind, cell.cell_id)
        except Exception:
            self._stat_failed(cell, sid)
            return False
        if written:
            if current == expect:
                return decide(held, self._local(cell), "written", waiting) is Action.A12_WRITTEN
            if current is not None or waiting:
                return False
            self.written.pop(key, None)
        if current is None and cell.retired:
            return True
        if current is None:
            try:
                if rt._mirror.legacy_blank(space, cell.cell_id):
                    return False
            except Exception as error:
                self.deferred.add(key)
                rt._log("warn", "cell.legacy_read_failed", space=sid, cell=cell.cell_id,
                        errorType=type(error).__name__)
                return False
        try:
            self._write(space, cell, expect)
            return True
        except StorageError as error:
            if error.code == "publication-deferred":
                return False
            collision = expect is None and error.code in {
                "ambiguous-path",
                "already-exists",
            }
            if not collision and error.code not in {
                "stale-write",
                "unknown-doc",
                "not-found",
            }:
                return rt._write_failed(space, cell, error.code)
        except Exception as error:
            return rt._write_failed(space, cell, type(error).__name__)
        self.written.pop(key, None)
        try:
            found = rt._mirror.read(space, cell.kind, cell.cell_id, writer_of)
        except DocumentDeferred as error:
            self.defer_read(cell.cell_id, sid, str(error))
            return False
        except Exception as error:
            self.unreadable.add(sid)
            return rt._write_failed(space, cell, type(error).__name__)
        if found is None:
            rt._cache.drop_copy(*key)
            return False
        self.observe(space, found, intent=cell)
        return self.written.get(key) == cell.revision


def leave_agent_space(
    runtime: CellRuntime, space_id: str, *, finished: bool = False
) -> None:
    """Withdraw before a leave, or with *finished* end it so that passes publish again."""
    copies = runtime._agents
    if copies is None:
        return
    if not finished:
        copies.departure.run(space_id)
        return
    with runtime._lock:
        copies.leaving.discard(space_id)
    runtime.kick()
