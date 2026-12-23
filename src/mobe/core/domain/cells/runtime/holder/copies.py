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
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from mobe.core.domain.cells.model import Cell, CellError, CellScope
from mobe.core.domain.cells.ports import SpaceRef
from mobe.core.domain.cells.runtime.mirror import (
    ReadResult,
    Rejection,
    RemoteCopy,
    WriterOf,
)
from mobe.core.runtime.ports import StorageError

from . import Action, ConflictWait, decide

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
        self.registry = holder
        self.wait = ConflictWait(monotonic_ms or _milliseconds)
        self.written: dict[tuple[str, str], int] = {}
        self.membership: dict[str, bool | None] = {}
        self.unreadable: set[str] = set()
        self.deferred: set[tuple[str, str]] = set()
        self._targets: dict[CellScope, tuple[SpaceRef, ...]] = {}
        self._repair_unavailable: set[CellScope] = set()

    def begin(self) -> None:
        self.wait.expire()
        self.membership.clear()
        self.unreadable.clear()
        self.deferred.clear()
        self._targets.clear()
        self._repair_unavailable.clear()
        snapshot = getattr(self.registry, "begin_pass", None)
        if snapshot is not None:
            snapshot()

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
        aid = cell.binding.value
        with self.rt._lock:
            if aid in self.membership:
                return self.membership[aid]
            result = self._lookup(aid)
            if result is False:
                result = self._lookup(aid, live=True)
            if result is not False:
                self.membership[aid] = result
                return result
            return (
                cell.retired
                and self.rt._cells.get(cell.cell_id) is cell
                and cell.cell_id in self.rt._dirty
            )

    def _local(self, cell: Cell | None) -> str:
        if cell is None:
            return "none"
        with self.rt._lock:
            dirty = cell.cell_id in self.rt._dirty
        if cell.retired:
            return "retired-unwritten" if dirty else "retired-written"
        return "dirty" if dirty else "clean"

    def action(self, cell: Cell, space: str, state: str) -> Action:
        return decide(
            self.held(cell),
            self._local(cell),
            state,
            self.wait.active((cell.cell_id, space)),
        )

    def write_spaces(self, scope: CellScope) -> tuple[SpaceRef, ...]:
        if scope not in self._targets:
            self._targets[scope] = self.rt._spaces.write_spaces(
                scope, self.rt._identity.writer
            )
        return self._targets[scope]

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
            copies = self.rt._cache.copies(cid) if dirty else {}
            return tuple(
                space
                for space in targets
                if not self.wait.active((cid, space.space_id))
                and (
                    not dirty
                    or space.space_id in copies
                    or (space.space_id, cid) in self.rt._blocked
                )
            )

    def unavailable(self, cid: str, sid: str) -> bool:
        return sid in self.unreadable or (cid, sid) in self.deferred

    def missing(self, cell: Cell, space: str) -> None:
        rt = self.rt
        key = (cell.cell_id, space)
        self.written.pop(key, None)
        with rt._lock:
            if rt._cells.get(cell.cell_id) is not cell:
                return
            rt._cache.put(cell, dirty=True)
            rt._dirty.add(cell.cell_id)
            rt._cache.drop_copy(*key)
        rt.kick()

    def check_missing(self, cell: Cell, space: SpaceRef) -> None:
        sid = space.space_id
        if self.unavailable(cell.cell_id, sid) or self.held(cell) is not True:
            return
        action = self.action(cell, sid, "none")
        if action is Action.A8_RETIRED:
            if sid not in self.rt._cache.copies(cell.cell_id):
                self.missing(cell, sid)
            return
        if action is not Action.A7_REBUILD:
            return
        try:
            present = self.rt._mirror.stat(space, cell.kind, cell.cell_id)
        except Exception:
            self.unreadable.add(sid)
            return
        if present is None:
            self.missing(cell, sid)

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

    def _old(self, space: SpaceRef, found: ReadResult) -> bool:
        if (
            not isinstance(found, RemoteCopy)
            or found.cell.authority != self.rt._authority
        ):
            self.rt._seen[(found.space_id, found.node_id)] = found.version
            return False
        rt = self.rt
        cell = found.cell
        cid, sid = cell.cell_id, space.space_id
        with rt._lock:
            local = rt._cells.get(cid)
            held = self.held(local or cell)
            waiting = self.wait.active((cid, sid))
            action = decide(held, self._local(local), "old", waiting)
            if action is not Action.A17_MIGRATE or held is None:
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
        with rt._lock:
            if rt._cells.get(cid) is not local:
                return False
            if local is None:
                rt._commit_local(cell)
            if current is None:
                self.missing(local or cell, sid)
            if cid in rt._dirty or current != rt._cache.copies(cid).get(sid):
                return local is None
        rt._drop_old(found)
        return False

    def observe(
        self, space: SpaceRef, found: ReadResult, *, intent: Cell | None = None
    ) -> bool:
        sid = space.space_id
        cid = found.cell_id if isinstance(found, Rejection) else found.cell.cell_id
        if self.unavailable(cid, sid):
            return False
        if found.old_layout:
            return self._old(space, found)
        rt = self.rt
        incoming = found.cell if isinstance(found, RemoteCopy) else None
        key = (cid, sid)
        with rt._lock:
            local = rt._cells.get(cid)
            if intent is not None and local is not intent:
                return False
            if local is not None and local.authority != rt._authority:
                return False
            subject = local or incoming
            if subject is None:
                return False
            state = "unverified"
            if incoming is not None and incoming.authority == rt._authority:
                if local is not None and rt._same_content(local, incoming):
                    state = "same"
                else:
                    state = "retired" if incoming.retired else "diff"
            held = self.held(subject)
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
        try:
            self._write(space, winner, (found.node_id, found.version))
        except StorageError as error:
            rt._write_failed(space, winner, error.code)
        except Exception as error:
            rt._write_failed(space, winner, type(error).__name__)
        finally:
            self.wait.attempted(key)
        return True

    def _write(
        self, space: SpaceRef, cell: Cell, expect: tuple[str, str] | None
    ) -> None:
        rt = self.rt
        key = (cell.cell_id, space.space_id)
        node, version = rt._mirror.write(space, cell, expect)
        rt._cache.set_copy(*key, node, version)
        self.written[key] = cell.revision
        rt._unblock(space.space_id, cell.cell_id)

    def flush(self, space: SpaceRef, cell: Cell, writer_of: WriterOf) -> bool:
        rt = self.rt
        sid = space.space_id
        key = (cell.cell_id, sid)
        if self.held(cell) is not True or rt.lookup(cell.cell_id) is not cell:
            return False
        if self.unavailable(cell.cell_id, sid):
            return False
        expect = rt._cache.copies(cell.cell_id).get(sid)
        if expect is not None and self.written.get(key) == cell.revision:
            return self.action(cell, sid, "written") is Action.A12_WRITTEN
        waiting = self.wait.active(key)
        if waiting:
            action = decide(self.held(cell), self._local(cell), "edit", waiting)
            if action is Action.A13_KEEP_EDIT:
                return False
        try:
            rt._mirror.stat(space, cell.kind, cell.cell_id)
        except Exception:
            if self.action(cell, sid, "unreadable") is Action.A14_RETRY:
                self.unreadable.add(sid)
                return False
        try:
            self._write(space, cell, expect)
            return True
        except StorageError as error:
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
        except Exception as error:
            self.unreadable.add(sid)
            return rt._write_failed(space, cell, type(error).__name__)
        if found is None:
            rt._cache.drop_copy(*key)
            return False
        self.observe(space, found, intent=cell)
        return self.written.get(key) == cell.revision
