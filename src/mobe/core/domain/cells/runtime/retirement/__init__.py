"""Finish recorded incarnation changes on the cell thread, outside the registry transaction.

The records read in a pass also decide what the ordinary reader may adopt for an
Agent the registry does not hold. A document can arrive after the cleanup of the
same pass looked, so that reader asks here for every document and never relies on
what the cleanup saw. Until the record list has been read, nothing is known and
nothing is adopted. A record that could not be checked holds back its own Agent only.

Every record lives thirty days from the time stored in it, read with the clock that
wrote it; the record itself says when that is over, and the registry asks it again
inside the deleting transaction. After that a retired document is withdrawn like any other. A pass that finds
nothing left of the Agent deletes the local cell and then the record: no pending
withdrawal anywhere, every listed space read, no document of this device in them, and
no remembered copy in a space that is not listed now. A withdrawal and the deletion
never share a pass. A local cell that names another device is a living Agent there
and stays; only the record goes. A time that is missing, zero or ahead of the clock
never expires.

The two last steps never wait for the registry. The check before the local cell goes
runs under the runtime lock, so it only asks a registry lock that is free; the deletion
of the record does the same. A busy registry is no error and no warning: the cell or
the record stays and the next pass comes back.

Before this device leaves an organization, ``Departure`` takes its Agent documents out
of that one space, once and within one time limit. It first marks the space, then waits
for the pass lock, so a pass that was writing has finished and its last document is
seen; later passes do not see the space. With the pass lock it marks the space once
more, because a pass that read its space list before the first mark may have dropped
it. The runtime lock is never held across storage work. Without the pass lock inside
the limit nothing is withdrawn. A document goes only when it is verified, belongs to
this authority and names the device of one of two grants: the registry holds the Agent
now and the local cell, which is not retired, names that device, or a current cleanup
record names it. The grant and the mark are asked again under the runtime lock before
each of the two steps. Records stay. A storage error or a deferred read keeps that
Agent's documents and the others continue; anything else ends the step and reaches the
caller, which leaves anyway. A withdrawal that began and did not finish counts its
Agent as kept.

In a leave nothing waits for the registry longer than the limit of the leave, and
never while the runtime lock is held. Every question is asked without waiting: the list
of records, the check of one record and whether an Agent is registered. A busy registry
is asked again after a short pause, outside the runtime lock, until the limit: for the
list, for each record and for the check before the first step of a document, because
nothing has changed by then. The pause between two questions is the module function
``_pause``, called directly and never through an attribute of the departure: a
same-named attribute is followed to the routine pause by the reachability gate.
Inside a withdrawal that has begun there is no second try:
the document stays, its Agent is counted and the others continue. Without the list
inside the limit nothing is withdrawn. While the membership of the first pass is not
known the holder answers for no record, so every record with a document or a pending
withdrawal here is kept and counted with its own reason. The event names one reason,
the first that applies of ``registry-busy``, ``time-limit``, ``membership-unknown``
and ``storage``.

The leave reads with the writer bindings of the last pass, so it never remembers a
rejection a pass would not make. A full write the pass finished is remembered as usual,
also under the mark: the leave then withdraws it and drops the remembered copy with its
node. While any space is marked a pass finishes no record: a document in that space
was not looked at.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from mobe.core.domain.cells.documents.repair import withdraw_document
from mobe.core.domain.cells.model import CellPermissions, CellScope
from mobe.core.domain.cells.ports import SpaceRef
from mobe.core.runtime.ports import StorageError
from mobe.kernel import canonical_user_uri, subject_cell_id

from ..layout import cell_path
from ..mirror import DocumentDeferred, RemoteCopy, WriterOf

if TYPE_CHECKING:
    from ..holder.copies import AgentCopies

LEAVE_WITHDRAWAL_LIMIT_MS = 5_000
REGISTRY_RETRY_MS = 20
_REASONS = ("registry-busy", "time-limit", "membership-unknown", "storage")


def _pause() -> None:
    time.sleep(REGISTRY_RETRY_MS / 1000)


def _why(reasons: set[str]) -> str:
    return next(reason for reason in _REASONS if reason in reasons)


class Retirement:
    def __init__(self, copies: AgentCopies) -> None:
        self.copies = copies
        self.rt = copies.rt
        self.registry = copies.registry
        self.enabled = callable(getattr(self.registry, "cell_cleanups", None))
        self._warnings: set[tuple[str, str]] = set()
        self._compact: dict[tuple[str, str], tuple[str, str, str]] = {}
        self._other: dict[tuple[str, str], tuple[str, str, str]] = {}
        self._current: dict[str, object] | None = None
        self._due: set[str] = set()

    def adoptable(self, cid: str, found) -> bool:
        """Whether a reader that does not hold this Agent may take the document."""
        if not self.enabled:
            return True
        if self._current is None:
            return False
        if cid not in self._current:
            return True
        record = self._current[cid]
        return record is not None and self._other_device(record, (found,))

    def run(self, writer_of: WriterOf) -> None:
        if not self.enabled:
            return
        previous, self._compact = self._compact, {}
        other, self._other = self._other, {}
        self._current = None
        self._due = set()
        failed = set()

        def warn(cid, sid, error):
            key = (cid, sid)
            if key not in self._warnings and key not in failed:
                self.rt._log(
                    "warn",
                    "cell.cleanup_deferred",
                    cell=cid,
                    space=sid,
                    errorType=type(error).__name__,
                )
            failed.add(key)

        try:
            current = {}
            for record in self.registry.cell_cleanups():
                cid = ""
                try:
                    if (
                        record.reason
                        and canonical_user_uri(record.owner) == self.rt._identity.writer
                    ):
                        cid = subject_cell_id("agent", record.agent_id)
                    if not cid or not self.registry.cleanup_current(record):
                        cid = ""
                        raise StorageError("cleanup-mismatch")
                    current[cid] = record
                except Exception as error:
                    if cid:
                        current[cid] = None
                    warn(record.agent_id, "", error)
            self._current = current
            valid = {cid: record for cid, record in current.items() if record}
            if not valid:
                return
            scope = CellScope.of_org()
            targets = self.copies.write_spaces(scope)
            pending = {
                (cid, sid): (aid, node, version, path)
                for cid, sid, aid, node, version, path in self.rt._cache.withdrawals()
            }
            now = getattr(self.registry, "cleanup_now_ms", None)
            if callable(now):
                at = now()
                self._due = {cid for cid, record in valid.items() if record.expired(at)}
            unfinished = {cid for cid, _ in pending}
            for space in targets:
                sid = space.space_id
                try:
                    listing = self.rt._mirror.agent_listing(space)
                    todo = self._outstanding(
                        sid, listing, valid, pending, previous, other
                    )
                    if not todo:
                        continue
                    batch = self.rt._mirror.agent_documents(
                        space, todo, writer_of, listing=listing
                    )
                except Exception as error:
                    self.copies.deferred.update((cid, sid) for cid in valid)
                    unfinished.update(valid)
                    warn("", sid, error)
                    continue
                for cid in todo:
                    record = valid[cid]
                    key = (cid, sid)
                    try:
                        result = batch.get(cid)
                        if isinstance(result, DocumentDeferred):
                            raise result
                        _, documents, blanks = result or (False, (), [])
                        if documents and self._other_device(record, documents):
                            warn(*key, StorageError("cleanup-mismatch"))
                            if len(documents) == 1 and not documents[0].old_layout:
                                found = documents[0]
                                self._other[key] = (
                                    record.resource_token,
                                    found.node_id,
                                    found.version,
                                )
                            documents = ()
                        if documents:
                            unfinished.add(cid)
                        self._space(
                            record, cid, space, documents, blanks, pending.get(key)
                        )
                    except Exception as error:
                        self.copies.deferred.add(key)
                        unfinished.add(cid)
                        if sid not in self.copies.leaving:
                            warn(*key, error)
            everywhere = self.copies._targets[scope]
            if self.copies.leaving or len(targets) != len(everywhere):
                return
            listed = {space.space_id for space in targets}
            for cid in sorted(self._due - unfinished):
                try:
                    if self.rt._cache.copies(cid).keys() <= listed:
                        self._finish(valid[cid], cid)
                except Exception as error:
                    warn(cid, "", error)
        except Exception as error:
            warn("", "", error)
        finally:
            self._warnings = failed | self._other.keys()

    def _other_device(self, record, documents) -> bool:
        """Release only verified copies of another device to the ordinary reader."""
        return all(
            isinstance(found, RemoteCopy)
            and found.cell.authority == self.rt._authority
            and found.cell.binding.value == record.agent_id
            and isinstance(device := found.cell.param("agent.device"), str)
            and device
            and device != record.machine
            for found in documents
        )

    def _outstanding(self, sid, listing, valid, pending, previous, other) -> set[str]:
        """Only skip reads we verified ourselves. A normal copy version cannot tell
        us which device wrote it or whether the document was already compact.
        """
        current, old = listing
        todo = set()
        for cid, record in valid.items():
            key = cid, sid
            rows = current.get(cid, ())
            if key in pending or cid in old or len(rows) > 1:
                todo.add(cid)
            elif rows:
                stamp = record.resource_token, rows[0].node_id, rows[0].version
                if other.get(key) == stamp:
                    self._other[key] = stamp
                elif (
                    record.reason == "destroyed"
                    and cid not in self._due
                    and previous.get(key) == stamp
                    and self.copies.publication._excluded(record.agent_id, sid, False)
                    is False
                ):
                    self._compact[key] = stamp
                else:
                    todo.add(cid)
        return todo

    def _space(
        self, record, cid: str, space: SpaceRef, documents, blanks, pending
    ) -> None:
        sid = space.space_id
        aid = record.agent_id
        cache = self.rt._cache
        if not documents and not pending:
            return
        excluded = self.copies.publication._excluded(aid, sid, True)
        if excluded is None:
            raise StorageError("publication-deferred")

        def confirm() -> bool:
            with self.rt._lock:
                leaving = sid in self.copies.leaving
            if (
                leaving
                or self.copies.publication._excluded(aid, sid, True) is not excluded
                or not self.registry.cleanup_current(record)
            ):
                raise StorageError("cleanup-mismatch")
            return True

        if pending:
            previous, node, _, path = pending
            if previous != aid:
                raise StorageError("cleanup-mismatch")
            blank = next(
                (b for b in blanks if b.node_id == node and b.path == path), None
            )
            if blank is not None:
                self._erase(cid, sid, node, blank.version, True, confirm)
            else:
                confirm()
                self._forget(cid, sid, node)
        for found in documents:
            if (
                not isinstance(found, RemoteCopy)
                or found.cell.authority != self.rt._authority
                or found.cell.binding.value != aid
                or found.cell.param("agent.device") != record.machine
            ):
                raise StorageError("cleanup-mismatch")
        for found in documents:
            if (
                record.reason == "destroyed"
                and cid not in self._due
                and not excluded
                and not found.old_layout
            ):
                self._retire(space, found, record, confirm)
            else:
                path = cell_path(
                    "agent", cid, None if found.old_layout else self.rt._identity.writer
                )
                confirm()
                cache.begin_withdrawal(
                    cid, sid, aid, found.node_id, found.version, path
                )
                self._erase(cid, sid, found.node_id, found.version, False, confirm)

    def _erase(self, cid, sid, node, version, blank, confirm) -> bool:
        cache = self.rt._cache
        removed = withdraw_document(
            self.rt._mirror._fs,
            sid,
            node,
            version,
            blank=blank,
            record_blank=lambda v: cache.advance_withdrawal(cid, sid, v),
            confirm=confirm,
        )
        if removed:
            self._forget(cid, sid, node)
        return removed

    def _forget(self, cid, sid, node) -> None:
        """The remembered copy goes only with its own node: the other layout keeps its own.
        The journal row goes last, so the next attempt finishes a stop between the two.
        """
        cache = self.rt._cache
        if cache.copies(cid).get(sid, (node,))[0] == node:
            cache.drop_copy(cid, sid)
            self.copies.written.pop((cid, sid), None)
        cache.clear_withdrawal(cid, sid)

    def _finish(self, record, cid: str) -> None:
        """Cell before record: a retired cell without its record has no reason to stay quiet."""
        rt = self.rt
        with rt._lock:
            current = self.registry.cleanup_current(record, wait=False)
            if current is None:
                return
            if not current:
                raise StorageError("cleanup-mismatch")
            local = rt._cells.get(cid)
            if local is not None and local.param("agent.device") == record.machine:
                rt._cache.drop_cell(cid)
                del rt._cells[cid]
                rt._dirty.discard(cid)
                for key in [k for k in self.copies.written if k[0] == cid]:
                    del self.copies.written[key]
                rt._publish(cid)
        self.registry.forget_cleanup(record)

    def _retire(self, space: SpaceRef, found: RemoteCopy, record, confirm) -> None:
        """Remember the written version only with the last check, under the lock. If the
        Agent registered again in between, the next scan must read this document.
        """
        cell = found.cell
        cid = cell.cell_id
        key = (cid, space.space_id)
        local = self.rt.lookup(cid)
        compact = replace(
            cell,
            name="",
            members=(),
            permissions=CellPermissions(),
            params={"agent.device": cell.param("agent.device")},
            retired=True,
        )
        if compact != cell:
            remembered = self.rt._cache.copies(cid).get(space.space_id)
            if (
                local
                and local.retired
                and remembered
                and remembered != (found.node_id, found.version)
            ):
                if self.copies.wait.active(key):
                    self.copies.wait.differing(key)
                    return
                self.rt._log(
                    "warn",
                    "cell.holder_conflict",
                    cell=cid,
                    space=space.space_id,
                    observedRevision=cell.revision,
                )
                self.copies.wait.attempted(key)
            compact = replace(
                compact,
                revision=max(
                    cell.revision + 1,
                    (local.revision + int(not local.retired)) if local else 1,
                ),
                updated_at_ms=self.rt._clock(),
            )
            node, version = self.rt._mirror.write(
                space, compact, (found.node_id, found.version), before_write=confirm
            )
        else:
            node, version = found.node_id, found.version
        confirm()
        self._install(record, local, compact, space.space_id, node, version)

    def _install(self, record, local, compact, sid, node, version) -> None:
        cid = compact.cell_id
        cache = self.rt._cache
        with self.rt._lock:
            if self.rt._cells.get(cid) is not local:
                return
            if not self.registry.cleanup_current(record):
                raise StorageError("cleanup-mismatch")
            if local and local.retired and local.revision >= compact.revision:
                if cache.copies(cid).get(sid) != (node, version):
                    cache.set_copy(cid, sid, node, version)
            else:
                cache.put_with_copy(compact, sid, node, version)
                self.rt._cells[cid] = compact
                self.rt._dirty.discard(cid)
                self.rt._publish(cid)
        self._compact[cid, sid] = record.resource_token, node, version


class Departure:
    """Withdraw this device's Agent documents from a space it is about to leave."""

    def __init__(self, copies: AgentCopies, monotonic_ms: Callable[[], int]) -> None:
        self.copies = copies
        self.rt = copies.rt
        self.registry = copies.registry
        self._now = monotonic_ms

    def run(self, sid: str) -> None:
        rt = self.rt
        deadline = self._now() + LEAVE_WITHDRAWAL_LIMIT_MS
        with rt._lock:
            self.copies.leaving.add(sid)
        wait = (deadline - self._now()) / 1000
        if wait <= 0 or not rt._pass_lock.acquire(timeout=wait):
            self._report(sid, "busy", 0, 0)
            return
        try:
            with rt._lock:
                self.copies.leaving.add(sid)
            withdrawn, kept, reason = self._space(sid, deadline)
        finally:
            rt._pass_lock.release()
        if reason:
            self._report(sid, reason, withdrawn, kept)

    def _report(self, sid: str, reason: str, withdrawn: int, kept: int) -> None:
        self.rt._log(
            "warn",
            "cell.leave_withdrawal_incomplete",
            space=sid,
            reason=reason,
            withdrawn=withdrawn,
            kept=kept,
        )

    def _ask(self, question, deadline: int):
        """The answer of a registry that may be busy, asked again after a pause until the limit.

        The caller holds no runtime lock while it waits here. None: it stayed busy.
        """
        while True:
            answer = question()
            if answer is not None or self._now() >= deadline:
                return answer
            _pause()

    def _space(self, sid: str, deadline: int) -> tuple[int, int, str | None]:
        """Documents withdrawn, Agents kept, and why some were kept, or None."""
        rt = self.rt
        space = next(
            (
                found
                for found in rt._spaces.write_spaces(
                    CellScope.of_org(), rt._identity.writer
                )
                if found.space_id == sid
            ),
            None,
        )
        if space is None:
            return 0, 0, None
        pending = {
            cid: (aid, node, path)
            for cid, at, aid, node, _, path in rt._cache.withdrawals()
            if at == sid
        }
        with rt._lock:
            ours = {
                cid: cell.retired
                for cid, cell in rt._cells.items()
                if cell.kind == "agent" and cell.authority == rt._authority
            }
        listing = rt._mirror.agent_listing(space)
        listed = {
            cid: {str(row.node_id) for layout in listing for row in layout.get(cid, ())}
            for cid in listing[0].keys() | listing[1].keys()
        }
        named = listed.keys() | pending.keys()
        if not named:
            return 0, 0, None
        found = self._records(deadline, named)
        if found is None:
            return 0, len(named & (ours.keys() | pending.keys())), "registry-busy"
        records, held = found
        why = set(held.values())
        kept = len(held)
        living = {cid for cid, retired in ours.items() if not retired}
        todo = (named & (living | records.keys() | pending.keys())) - held.keys()
        if self._now() >= deadline:
            return 0, kept + len(todo), _why(why | {"time-limit"})
        bindings = rt._pass_bindings or {rt._authority: rt._identity.writer}
        batch = (
            rt._mirror.agent_documents(space, set(todo), bindings.get, listing=listing)
            if todo
            else {}
        )
        withdrawn: list[str] = []
        order = sorted(todo)
        for done, cid in enumerate(order):
            if self._now() >= deadline:
                left = kept + len(order) - done
                return len(withdrawn), left, _why(why | {"time-limit"})
            try:
                result = batch.get(cid)
                if isinstance(result, DocumentDeferred):
                    raise result
                _, documents, blanks = result or (False, (), [])
                self._cell(
                    sid,
                    cid,
                    listed.get(cid, set()),
                    documents,
                    blanks,
                    pending.get(cid),
                    records.get(cid),
                    withdrawn,
                    deadline,
                )
            except (StorageError, DocumentDeferred) as error:
                kept += 1
                busy = getattr(error, "code", None) == "registry-busy"
                why.add("registry-busy" if busy else "storage")
        return len(withdrawn), kept, _why(why) if kept else None

    def _records(self, deadline: int, named):
        """Records of the *named* cells and the reason for each whose record stays open.

        None: the registry did not give the list inside the limit. A record stays open
        when the registry stayed busy for it, or while the membership of the first pass
        is not known and the holder therefore answers for no record. A record of a cell
        that is not named, as one with a document in another space only, is passed over:
        the registry is not asked about it.
        """
        if not self.copies.retirement.enabled:
            return {}, {}
        writer = self.rt._identity.writer
        found = self._ask(lambda: self.registry.cell_cleanups(wait=False), deadline)
        if found is None:
            return None
        records: dict[str, object] = {}
        held: dict[str, str] = {}
        for record in found:
            try:
                ours = record.reason and canonical_user_uri(record.owner) == writer
            except ValueError:
                ours = False
            if not ours:
                continue
            cid = subject_cell_id("agent", record.agent_id)
            if cid not in named:
                continue
            if self.copies._lookup(record.agent_id) is None:
                held[cid] = "membership-unknown"
                continue
            current = self._ask(
                lambda: self.registry.cleanup_current(record, wait=False), deadline
            )
            if current is None:
                held[cid] = "registry-busy"
            elif current:
                records[cid] = record
        return records, held

    def _registered(self, aid: str) -> bool | None:
        """Whether the registry holds the Agent now; None while its lock is not free."""
        live = getattr(self.registry, "live", None)
        if not callable(live):
            return self.copies._lookup(aid) is True
        try:
            return live(aid, wait=False)
        except Exception as error:
            self.rt._log(
                "warn", "cell.agent_registry_failed", errorType=type(error).__name__
            )
            return False

    def _grant(self, sid: str, cid: str, aid: str, record):
        """The device a document must name and the check before each step, or None.

        The check takes the runtime lock, asks without waiting and answers None while
        the registry is busy. A retired local cell is no living Agent.
        """
        rt = self.rt
        if record is not None:
            if record.agent_id != aid:
                return None
            device = record.machine

            def allowed() -> bool | None:
                return self.registry.cleanup_current(record, wait=False)

        else:
            local = rt.lookup(cid)
            if (
                local is None
                or local.retired
                or local.authority != rt._authority
                or local.binding.value != aid
            ):
                return None
            device = local.param("agent.device")

            def allowed() -> bool | None:
                return self._registered(aid)

        def check() -> bool | None:
            with rt._lock:
                return allowed() if sid in self.copies.leaving else False

        return device, check

    def _first(self, check, deadline: int) -> bool:
        """Before a withdrawal begins nothing has changed: a busy registry is asked again."""
        answer = self._ask(check, deadline)
        if answer is None:
            raise StorageError("registry-busy")
        return bool(answer)

    @staticmethod
    def _once(check) -> Callable[[], bool]:
        """Inside a withdrawal that has begun a busy registry keeps the document."""

        def confirm() -> bool:
            answer = check()
            if answer is None:
                raise StorageError("registry-busy")
            return bool(answer)

        return confirm

    def _cell(
        self, sid, cid, nodes, documents, blanks, pending, record, withdrawn, deadline
    ) -> None:
        """One journal row per cell and space: a row that stays belongs to its node, which
        may go on with it; a document at another node waits for a later attempt.
        """
        rt = self.rt
        erase = self.copies.retirement._erase
        journal = None
        if pending is not None:
            aid, journal, path = pending
            grant = self._grant(sid, cid, aid, record)
            blank = next(
                (b for b in blanks if b.node_id == journal and b.path == path), None
            )
            if grant is not None and blank is not None:
                if erase(cid, sid, journal, blank.version, True, self._once(grant[1])):
                    withdrawn.append(journal)
                    journal = None
            elif grant is not None and journal not in nodes and self._once(grant[1])():
                self.copies.retirement._forget(cid, sid, journal)
                journal = None
        for found in sorted(documents, key=lambda found: found.node_id != journal):
            if not isinstance(found, RemoteCopy) or found.cell.authority != rt._authority:
                continue
            aid = found.cell.binding.value
            device = found.cell.param("agent.device")
            grant = self._grant(sid, cid, aid, record)
            if (
                grant is None
                or not isinstance(device, str)
                or not device
                or device != grant[0]
            ):
                continue
            confirm = self._once(grant[1])
            if not (self._first(grant[1], deadline) if journal is None else confirm()):
                continue
            if journal is None:
                path = cell_path(
                    "agent", cid, None if found.old_layout else rt._identity.writer
                )
                journal = found.node_id
                rt._cache.begin_withdrawal(cid, sid, aid, journal, found.version, path)
            elif journal != found.node_id:
                raise StorageError("withdrawal-pending")
            if erase(cid, sid, journal, found.version, False, confirm):
                withdrawn.append(journal)
                journal = None
        if journal is not None:
            raise StorageError("withdrawal-pending")
