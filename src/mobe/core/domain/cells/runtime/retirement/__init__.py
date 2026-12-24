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
"""

from __future__ import annotations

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
            targets = self.copies.write_spaces(CellScope.of_org())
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
                        warn(*key, error)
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
            if self.copies.publication._excluded(
                aid, sid, True
            ) is not excluded or not self.registry.cleanup_current(record):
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

    def _erase(self, cid, sid, node, version, blank, confirm):
        cache = self.rt._cache
        if withdraw_document(
            self.rt._mirror._fs,
            sid,
            node,
            version,
            blank=blank,
            record_blank=lambda v: cache.advance_withdrawal(cid, sid, v),
            confirm=confirm,
        ):
            self._forget(cid, sid, node)

    def _forget(self, cid, sid, node) -> None:
        """The remembered copy goes only with its own node: the other layout keeps its own."""
        cache = self.rt._cache
        cache.clear_withdrawal(cid, sid)
        if cache.copies(cid).get(sid, (node,))[0] == node:
            cache.drop_copy(cid, sid)
            self.copies.written.pop((cid, sid), None)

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
