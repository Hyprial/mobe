"""Gate Agent publication and recover the two storage operations of withdrawal.

Pending rows carry the Agent ID because an excluded first observation must
never install a local cell. The node, rather than its current path occupant,
is the subject of recovery. A newer version requires fresh verification.
A version read during the pass proves nothing about who holds the Agent now.
Each journal change, blank and removal follows a live holder check made after
the version is known. Without that confirmation the pass leaves the node, the
journal and the copy record as they are. The last policy read is storage I/O
as well, so the check is repeated after it and before the journal row goes.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from mobe.core.domain.cells.model import Cell, CellScope
from mobe.core.domain.cells.ports import SpaceRef
from mobe.core.runtime.ports import StorageError

from ..layout import cell_path
from ..mirror import RemoteCopy, WithdrawalBlank
from .publication import Row, choose

if TYPE_CHECKING:
    from .copies import AgentCopies


class Publication:
    def __init__(self, copies: AgentCopies) -> None:
        self.copies = copies
        self.rt = copies.rt
        registry = copies.registry
        self.carried = getattr(registry, "carried", lambda _: False)
        self.exclusions = getattr(registry, "excluded_spaces", lambda _: ())

        self.snapshot = getattr(registry, "exclusion_snapshot", None)
        self._blocked: set[str] = set()
        self._outage = False
        self._landing: dict[str, bool | None] = {}
        self._spaces: dict[str, set[str]] = {}
        self._loaded = False
        self._failed = False
        self._failed_agents: set[str] = set()

    def begin(self) -> None:
        """Load lazily so non-holders and carried Agents never need settings."""
        self._landing.clear()
        self._spaces.clear()
        self._loaded = False
        self._failed = False
        self._failed_agents.clear()
        self.resume()

    def finish(self) -> None:
        """A successful lookup for a different Agent cannot prove recovery."""
        if self._outage and not self._failed and not self._failed_agents:
            if self._loaded or self._spaces:
                self._outage = False
                self.rt._log("info", "cell.agent_exclusions_recovered")

    def _carried(self, cid: str, aid: str, live: bool) -> bool | None:
        if live or aid not in self._landing:
            try:
                self._landing[aid] = self.carried(aid)
            except Exception:
                self._landing[aid] = None
            if self._landing[aid] is False:
                self._blocked.discard(cid)
            elif cid not in self._blocked:
                self._blocked.add(cid)
                self.rt._log(
                    "warn",
                    "cell.agent_landing_pending",
                    cell=cid,
                    reason="carried-exclusions",
                )
        return self._landing[aid]

    def _excluded(self, aid: str, sid: str, live: bool) -> bool | None:
        if self._failed or aid in self._failed_agents:
            return None
        try:
            if self.snapshot is not None and not self._loaded:
                self._spaces = self.snapshot()
                self._loaded = True
            if live or (self.snapshot is None and aid not in self._spaces):
                self._spaces[aid] = set(self.exclusions(aid))
        except Exception as error:
            if self.snapshot is not None and not self._loaded:
                self._failed = True
            else:
                self._failed_agents.add(aid)
            if not self._outage:
                self._outage = True
                self.rt._log(
                    "warn",
                    "cell.agent_exclusions_failed",
                    errorType=type(error).__name__,
                )
            return None
        return sid in self._spaces.get(aid, ())

    def row(
        self, cell: Cell, sid: str, copy: str, old: bool = False, *, live: bool = False
    ) -> Row:
        return self._row(
            self.copies.held(cell),
            cell.binding.value,
            cell.cell_id,
            sid,
            copy,
            old,
            live=live,
        )

    def _row(
        self,
        held: bool | None,
        aid: str,
        cid: str,
        sid: str,
        copy: str,
        old: bool,
        *,
        live: bool = False,
    ) -> Row:
        carried = excluded = None
        if held:
            carried, excluded = self._policy(cid, aid, sid, live=live)
        pending = (
            excluded is not None
            and copy != "finished"
            and bool(self.rt._cache.pending_withdrawal(cid, sid))
        )
        return choose(held, carried, excluded, pending, old, copy)

    def _policy(
        self, cid: str, aid: str, sid: str, *, live: bool
    ) -> tuple[bool | None, bool | None]:
        carried = self._carried(cid, aid, False)
        if carried is not False:
            return carried, None
        excluded = self._excluded(aid, sid, False)
        if not live or excluded is None:
            return carried, excluded
        carried = self._carried(cid, aid, True)
        return carried, self._excluded(aid, sid, True) if carried is False else None

    def resume(self) -> None:
        pending = self.rt._cache.withdrawals()
        if not pending:
            return
        try:
            targets = {
                s.space_id: s for s in self.copies.write_spaces(CellScope.of_org())
            }
        except Exception:
            return
        for cid, sid, aid, node, version, path in pending:
            space = targets.get(sid)
            if space is None:
                continue
            cell = self.rt.lookup(cid)
            held = self.copies.membership_for(aid, cell)
            if self._row(held, aid, cid, sid, "present", False) is Row.B3:
                self._run(space, cid, aid, node, version, path, resume=True)

    def recover(self, space: SpaceRef, blank: WithdrawalBlank) -> None:
        cid, sid = blank.cell_id, space.space_id
        if self.copies.unavailable(cid, sid):
            return
        cell = self.rt.lookup(cid)
        if cell is not None:
            if cell.kind != "agent" or cell.authority != self.rt._authority:
                return
            aid = cell.binding.value
        else:
            lookup = getattr(self.copies.registry, "agent_for_cell", None)
            try:
                aid = lookup(cid) if lookup is not None else None
            except Exception as error:
                self.copies.defer_read(cid, sid, type(error).__name__)
                return
        if aid is None or self.copies.membership_for(aid, cell) is not True:
            return
        self._run(
            space,
            cid,
            aid,
            blank.node_id,
            blank.version,
            blank.path,
            resume=False,
            blank=True,
        )

    def withdraw(self, space: SpaceRef, found: RemoteCopy) -> None:
        cell = found.cell
        self._run(
            space,
            cell.cell_id,
            cell.binding.value,
            found.node_id,
            found.version,
            cell_path(
                "agent",
                cell.cell_id,
                None if found.old_layout else self.rt._identity.writer,
            ),
            resume=False,
        )

    def _run(
        self,
        space: SpaceRef,
        cid: str,
        aid: str,
        node: str,
        version: str,
        path: str,
        *,
        resume: bool,
        blank: bool = False,
    ) -> None:
        sid = space.space_id
        key = cid, sid
        self.copies.deferred.add(key)
        self.copies.written.pop(key, None)
        try:
            cache = self.rt._cache
            held = partial(self.copies.still_holder, aid, cid, sid)
            if not resume:
                if space not in self.copies.write_spaces(CellScope.of_org()):
                    return
                row = self._row(True, aid, cid, sid, "present", False, live=True)
                if row is not Row.B4 and not (blank and row is Row.B7):
                    return
                if not held():
                    return
                cache.begin_withdrawal(cid, sid, aid, node, version, path)
            removed = self._erase(
                space, cid, aid, node, version, path, resume, blank, held
            )
            if removed is None or not held():
                return
            cache.drop_copy(cid, sid)
            if not removed:
                cache.clear_withdrawal(cid, sid)
                self.rt.kick()
                return
            result = self._row(True, aid, cid, sid, "finished", False, live=True)
            if result not in (Row.B5, Row.B6) or not held():
                return
            cell = self.rt.lookup(cid)
            if cell is not None and result is Row.B6:
                self.copies.missing(cell, sid, drop=False)
            cache.clear_withdrawal(cid, sid)
            self.rt._unblock(sid, cid)
        except Exception as error:
            self.rt._log(
                "warn",
                "cell.withdrawal_failed",
                space=sid,
                cell=cid,
                errorType=type(error).__name__,
            )

    def _erase(
        self,
        space: SpaceRef,
        cid: str,
        aid: str,
        node: str,
        version: str,
        expected_path: str,
        resume: bool,
        blank: bool,
        held: Callable[[], bool],
    ) -> bool | None:
        """True completes removal, False releases without removal, None keeps the intent."""
        from mobe.core.domain.cells.documents.repair import withdraw_document

        mirror = self.rt._mirror
        fs = mirror._fs
        sid = space.space_id
        try:
            if resume:
                old = expected_path == cell_path("agent", cid)
                if not old and expected_path != cell_path(
                    "agent", cid, self.rt._identity.writer
                ):
                    return False
                blanks: list[WithdrawalBlank] = []
                copy = mirror._read_node(
                    space,
                    "agent",
                    node,
                    cid,
                    (self.rt._pass_bindings or {}).get,
                    blanks,
                    old=old,
                    strict=True,
                )
                _, excluded = self._policy(cid, aid, sid, live=True)
                if excluded is None:
                    return None
                blank = bool(blanks)
                if blank:
                    version = blanks[0].version
                elif (
                    excluded
                    and isinstance(copy, RemoteCopy)
                    and copy.cell.authority == self.rt._authority
                ):
                    version = copy.version
                else:
                    return False
            if not withdraw_document(
                fs,
                sid,
                node,
                version,
                blank=blank,
                record_blank=lambda v: self.rt._cache.advance_withdrawal(cid, sid, v),
                confirm=held,
            ):
                return None
        except StorageError as error:
            if error.code not in ("unknown-doc", "not-found"):
                raise
        return True
