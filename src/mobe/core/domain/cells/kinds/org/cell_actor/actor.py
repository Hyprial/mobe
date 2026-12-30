# Decision notes (OC2 per-org actor):
# - One actor instance per org (`group="org-cell"`, `key=org`), spawned lazily
#   on the daemon's `ActorHostRegistry.host_for("org-cell")` and stopped when
#   left, deleted, unknown or detached on shutdown.
# - Wraps existing `OrgNetworkService` operations (create, repair, invite, join,
#   leave, remove, delete, network,
#   publish_self, process_leave_requests) without changing external payloads or
#   error codes.
# - Uses non-blocking `actor.tell(...)` plus bounded `Event.wait(timeout=...)`
#   (never `ask`, never unbounded waits) and guards re-entrant calls on the
#   actor's own handler thread.
# - D5 (contract OC0 §3.9): the actor never ensures the org cell. Only
#   `OrgNetworkService.create` does, during a fresh or resumed create; roster,
#   repair, invite and a repeated create on an existing org only look it up,
#   so a legacy org without a cell is never backfilled.
# - A completed `org_delete` retires the owner's org cell by the result's
#   `spaceId`, not by a post-delete ownership snapshot: a `deleted` marker
#   makes the org read as not writable, and `retire_owner_org_cell` only
#   touches the cell keyed by this node's own authority.
# - org_leave spans two turns (KP-213 runtime guard, 2026-12-08): the first
#   validates and persists the confirmed departure as `orgfs-pending`; the
#   departure notice (a sidecar round trip) and the replica discard (blob
#   authority calls, effect lane joins) run on the caller's thread between
#   the turns; the second turn records `complete`. The caller still gets
#   `complete` from one org.leave call.
# - Removal, deletion and leave-request processing take the mailbox seat
#   fence on the caller's thread. Create and applying repair also run there
#   because they share the create lock with deletion. The caller-side lock
#   orders these operations through their actor-owned projection and snapshot
#   updates. Device projection runs in a turn before its journal ack.
# - A join (`org_join`, `org_confirm_join`) runs on the caller's thread between
#   two turns (#2625, 2026-12-25): it waits for a seat, a redial and storage
#   for up to 105 s, and everything else of the organization queued behind it.
#   The first turn builds its service, which must be its own: the join keeps
#   its budget there. The last turn refreshes the snapshot. Then the caller's
#   thread reads once whether the organization is joined, not left and not
#   deleted, under the same account and storage; if storage shows that it is
#   not, the join is reported as failed: with `unknown-space` when the
#   organization is gone, where joining again cannot help, and with
#   `unavailable` when the account or the storage changed. For an organization
#   deleted meanwhile the ordinary departure from a deleted organization cleans
#   up. The read needs no turn, so a last turn that could not run or came too
#   late hides neither a deletion nor a completed join; storage that is closing
#   proves nothing.
# - The account, the login generation and the storage are noted before the
#   service is built, because the service keeps what it was built with. Only a
#   sign-in reserves a new generation; a token refresh writes the old one back.
# - A join that gets the join lock after the daemon began to stop does not run.
# - `_membership_lock` keeps a join apart from another join, a leave, a create
#   and an applying repair of the same organization: a half-done join of the
#   owner's second device looks like an unfinished create. The registry owns
#   it, because a leave replaces the actor while a join may still run. Who
#   does not get it in time has not run and is told so (`unavailable`). A call
#   from the actor's own turn, hosted or not, is refused at once: waiting there
#   would block the turn that the holder of the lock needs.
# - Lock order: create operation file lock, `_membership_lock`,
#   `_mutation_lock`, turn; then, without a turn, the join attempt file lock or
#   the create lock, and the OrgFS lifecycle. Nobody waits for
#   `_membership_lock` in a turn or while holding `_mutation_lock`. Leave
#   processing, removal, deletion, publication and the forwarding reconcile
#   never take it, so whatever a join waits for can finish (KP-370).
# - The handler factory refers to the actor weakly: the engine keeps the record
#   of a stopped cell, with its factory, until it shuts down, and would keep
#   every retired actor and its join lock with it. While the cell runs, its
#   handler is a bound method and holds the actor.
# - `read_login_generation` is imported where it is used: importing it loads the
#   credentials package, which the daemon application must not load (T11).
"""Per-org ``OrgCellActor`` wrapping org membership/network services and roster state."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from weakref import proxy

from mobe.core.domain.cells.kinds.org.cell_actor.sub_org import (
    snapshot_sub_org_status,
)
from mobe.core.domain.cells.kinds.org.cell_actor.sync import (
    OrgCellRoster,
    OrgMemberWrite,
    depart_if_deleted,
    lookup_owner_org_cell,
    org_ownership,
    org_replica_gone,
    read_org_roster,
    remove_owner_org_member_by_uid,
    remove_owner_org_member_by_username,
    retire_owner_org_cell,
    upsert_owner_org_member,
)
from mobe.core.domain.cells.kinds.org.network.binding import is_unknown_org_space
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.kernel import (
    ActorSpec,
    AdmissionResult,
    STATE_AUTHORITY,
    ipc_errors,
    is_agent_id_segment,
    keyed_cell_id,
)

ORG_CELL_ACTOR_GROUP = "org-cell"
DEFAULT_CALL_TIMEOUT_S = 30.0
DEFAULT_STOP_TIMEOUT_S = 5.0


def _tailnet_identity_digest(owner: str, device: Mapping[str, Any]) -> str | None:
    """Match RemovalJournal's targetIdentityDigests with the stored key pair."""
    identity = (owner, device.get("masterPublic"), device.get("serverPublic"))
    if not all(isinstance(value, str) and value for value in identity):
        return None
    return hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class OrgCellActorSnapshot:
    """Immutable state projection for one per-org actor."""

    org: str
    space_id: str | None
    role: str | None
    writable: bool
    retired: bool
    cell_id: str | None = None
    parent_org: str | None = None
    tailnet_id: str | None = None
    out_of_parent_members: tuple[str, ...] = ()
    parent_missing: bool = False


@dataclass(slots=True)
class _RunCommand:
    fn: Callable[[], Any]
    done: threading.Event = field(default_factory=threading.Event)
    outcome: Any = None
    error: BaseException | None = None


class _TurnNotRun(OrgNetworkError):
    """The command was refused or dropped, so its turn never ran."""


class OrgCellActor:
    """Serialized state owner for one organization on this daemon node."""

    def __init__(
        self,
        *,
        org: str,
        app: Any,
        service_factory: Callable[[], Any],
        actor_host: Any = None,
        call_timeout_s: float = DEFAULT_CALL_TIMEOUT_S,
        stop_timeout_s: float = DEFAULT_STOP_TIMEOUT_S,
        membership_lock: threading.Lock | None = None,
    ) -> None:
        self._org = org
        self._app = app
        self._service_factory = service_factory
        self._actor_host = actor_host
        self._call_timeout_s = call_timeout_s
        self._stop_timeout_s = stop_timeout_s
        self._guard = threading.RLock()
        self._fallback_lock = threading.RLock()
        self._mutation_lock = threading.Lock()
        self._membership_lock = threading.Lock() if membership_lock is None else membership_lock
        self._running_thread_id: int | None = None
        self._active_calls = 0
        self._closed = False
        self._retired = False
        self._cell: Any = None
        self._snapshot = self._build_snapshot(retired=False)
        if actor_host is not None:
            self._spawn()

    @property
    def org(self) -> str:
        return self._org

    def snapshot(self) -> OrgCellActorSnapshot:
        with self._guard:
            if self._snapshot.parent_org is not None:
                self._snapshot = self._build_snapshot(retired=self._retired)
            return self._snapshot

    def _spawn(self) -> None:
        spec = ActorSpec(
            name=f"{ORG_CELL_ACTOR_GROUP}-{self._org}",
            handler_factory=lambda self=proxy(self): self._receive,
            undelivered_sink=self._settle_undelivered,
            mailbox_capacity=128,
            supervision_profile=STATE_AUTHORITY,
            group=ORG_CELL_ACTOR_GROUP,
            key=self._org,
        )
        self._cell = self._actor_host.spawn(spec)

    def _receive(self, message: object) -> None:
        if not isinstance(message, _RunCommand):
            return
        self._running_thread_id = threading.get_ident()
        try:
            message.outcome = message.fn()
        except BaseException as exc:  # noqa: BLE001 - propagated to caller
            message.error = exc
        finally:
            self._running_thread_id = None
            message.done.set()

    @staticmethod
    def _settle_undelivered(message: object, reason: str) -> None:
        if isinstance(message, _RunCommand):
            message.error = _TurnNotRun(
                "unavailable", f"org cell actor could not deliver command: {reason}",
            )
            message.done.set()

    def _dispatch(self, fn: Callable[[], Any]) -> Any:
        with self._guard:
            if self._closed:
                raise self._closed_error()
            if self._running_thread_id == threading.get_ident():
                return fn()
            cell = self._cell
            self._active_calls += 1
        try:
            if cell is None:
                with self._fallback_lock:
                    self._running_thread_id = threading.get_ident()
                    try:
                        return fn()
                    finally:
                        self._running_thread_id = None
            return self._run_command(cell, fn)
        finally:
            with self._guard:
                self._active_calls -= 1

    def _closed_error(self) -> OrgNetworkError:
        return _TurnNotRun("unavailable", f"org cell actor for {self._org!r} is closed")

    def _timeout_error(self) -> OrgNetworkError:
        return OrgNetworkError(
            ipc_errors.ORG_ACTOR_TIMEOUT,
            f"org cell actor for {self._org!r} did not respond in time",
            {"org": self._org, "timeoutSeconds": self._call_timeout_s},
        )

    @contextmanager
    def _serialize_mutation(self) -> Iterator[None]:
        if not self._mutation_lock.acquire(timeout=self._call_timeout_s):
            raise self._timeout_error()
        try:
            yield
        finally:
            self._mutation_lock.release()

    @contextmanager
    def _serialize_membership(self) -> Iterator[None]:
        """Hold the join lock; a call from the actor's own turn is refused."""
        if self._running_thread_id == threading.get_ident():
            raise OrgNetworkError(
                "unavailable",
                "a join, leave or create cannot start inside the organization's own turn; "
                "this request did not run",
            )
        if not self._membership_lock.acquire(timeout=self._call_timeout_s):
            raise OrgNetworkError(
                "unavailable",
                "another join, leave or create of this organization is still running; "
                "this request did not run, try again when it has finished",
            )
        try:
            yield
        finally:
            self._membership_lock.release()

    def _run_command(self, cell: Any, fn: Callable[[], Any]) -> Any:
        cmd = _RunCommand(fn=fn)
        admission = cell.tell(cmd)
        if admission is AdmissionResult.CLOSED:
            raise self._closed_error()
        if admission is AdmissionResult.OVERLOADED:
            raise _TurnNotRun(
                "ORG_ACTOR_BUSY",
                f"org cell actor mailbox for {self._org!r} is full",
                {"org": self._org},
            )
        if not cmd.done.wait(timeout=self._call_timeout_s):
            raise self._timeout_error()
        if cmd.error is not None:
            raise cmd.error
        return cmd.outcome

    def _build_snapshot(self, *, retired: bool) -> OrgCellActorSnapshot:
        ownership = org_ownership(self._app, self._org)
        cell_id: str | None = None
        if (
            ownership.writable
            and ownership.space_id is not None
            and ownership.authority is not None
        ):
            cell_id = keyed_cell_id("org", ownership.authority, ownership.space_id)
        parent_org, tailnet_id, parent_missing, out_of_parent = (
            snapshot_sub_org_status(
                self._app,
                org=self._org,
                space_id=ownership.space_id,
                writable=ownership.writable and not retired,
            )
        )
        return OrgCellActorSnapshot(
            org=self._org,
            space_id=ownership.space_id,
            role=ownership.role,
            writable=ownership.writable and not retired,
            retired=retired,
            cell_id=cell_id,
            parent_org=parent_org,
            tailnet_id=tailnet_id,
            out_of_parent_members=out_of_parent,
            parent_missing=parent_missing,
        )

    def _refresh_snapshot(self, *, retired: bool | None = None) -> OrgCellActorSnapshot:
        with self._guard:
            effective_retired = self._retired if retired is None else retired
            self._retired = effective_retired
            self._snapshot = self._build_snapshot(retired=effective_retired)
            return self._snapshot

    def _require_writable(self, *, target_space_id: str | None = None) -> OrgCellActorSnapshot:
        snapshot = self._refresh_snapshot()
        if target_space_id is not None and snapshot.space_id is None:
            raise OrgNetworkError(
                "unknown-space", "organization directory is unavailable", {"spaceId": target_space_id}
            )
        if not snapshot.writable or snapshot.space_id is None:
            raise OrgNetworkError(
                "ORG_ACTION_NOT_AUTHORIZED",
                f"org {self._org!r} member roster is read-only on this machine",
                {"org": self._org, "role": snapshot.role},
            )
        self._service_factory().require_roster_write_authority(
            self._org, snapshot.space_id
        )
        return snapshot

    def roster(self) -> OrgCellRoster:
        def _op() -> OrgCellRoster:
            snapshot = self._refresh_snapshot()
            service = self._service_factory()
            store = getattr(service, "_store", None)
            return read_org_roster(
                self._app,
                org=self._org,
                space_id=snapshot.space_id,
                role=snapshot.role,
                writable=snapshot.writable,
                store=store,
            )

        return self._dispatch(_op)

    def upsert_member(self, member: OrgMemberWrite) -> Any:
        def _op() -> Any:
            snapshot = self._require_writable()
            assert snapshot.space_id is not None
            cell = upsert_owner_org_member(
                self._app,
                org=self._org,
                space_id=snapshot.space_id,
                member=member,
            )
            self._refresh_snapshot()
            return cell

        return self._dispatch(_op)

    def remove_member(self, uid_ref: str) -> Any:
        def _op() -> Any:
            snapshot = self._require_writable()
            assert snapshot.space_id is not None
            cell = remove_owner_org_member_by_uid(
                self._app,
                org=self._org,
                space_id=snapshot.space_id,
                uid_ref=uid_ref,
            )
            self._refresh_snapshot()
            return cell

        return self._dispatch(_op)

    def org_create_prepare(
        self,
        *,
        parent: str | None = None,
        reserve_uuid: bool = True,
        claim_op: Any = "ordinary",
        verified_default_org_id: str | None = None,
        initial_name: str | None = None,
        requested_space_id: str | None = None,
    ) -> Any:
        def _op() -> Any:
            return self._service_factory().prepare_create_claim(
                self._org,
                parent=parent,
                reserve_uuid=reserve_uuid,
                claim_op=claim_op,
                verified_default_org_id=verified_default_org_id,
                initial_name=initial_name,
                requested_space_id=requested_space_id,
            )

        with self._serialize_membership():
            return self._dispatch(_op)

    def org_create_abort_unallocated(
        self, expected_space_id: str | None = None
    ) -> bool:
        def _op() -> bool:
            return self._service_factory().abort_unallocated_create_intent(
                self._org, expected_space_id
            )

        return self._dispatch(_op)

    def org_create(
        self,
        *,
        parent: str | None = None,
        claimed_space_id: str | None = None,
        initial_name: str | None = None,
    ) -> dict[str, Any]:
        with self._serialize_membership(), self._serialize_mutation():
            service = self._dispatch(self._service_factory)
            kwargs: dict[str, Any] = {}
            if parent is not None:
                kwargs["parent"] = parent
            if claimed_space_id is not None:
                kwargs["claimed_space_id"] = claimed_space_id
            if initial_name is not None:
                kwargs["initial_name"] = initial_name
            result = service.create(self._org, **kwargs)
            self._dispatch(lambda: self._refresh_snapshot(retired=False))
            return result

    def org_rename(self, space_id: str, name: str) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            from mobe.core.domain.cells.kinds.org.network.rename import rename_org

            snapshot = self._require_writable(target_space_id=space_id)
            if snapshot.space_id != space_id:
                raise OrgNetworkError(
                    ipc_errors.INVALID_ARGUMENT,
                    "spaceId does not match the organization actor",
                )
            return rename_org(self._service_factory(), self._org, space_id, name)

        return self._dispatch(_op)

    def org_repair(self, *, apply: bool = False) -> dict[str, Any]:
        if apply:
            with self._serialize_membership(), self._serialize_mutation():
                service = self._dispatch(self._service_factory)
                result = service.repair(self._org, apply=True)
                self._dispatch(lambda: self._refresh_snapshot(retired=False))
                return result

        def _op() -> dict[str, Any]:
            result = self._service_factory().repair(self._org, apply=False)
            self._refresh_snapshot(retired=False)
            return result

        return self._dispatch(_op)

    def org_invite(self) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            result = self._service_factory().invite(self._org)
            self._refresh_snapshot()
            return result

        return self._dispatch(_op)

    def org_request_policy_prepare(self, accept: bool | None) -> Any:
        def _op() -> Any:
            return self._service_factory().prepare_request_policy_set(self._org, accept)

        return self._dispatch(_op)

    def org_request_policy_commit(
        self, accept: bool | None, *, issuer: str | None = None, mailbox_id: str | None = None,
        plan: Any = None,
    ) -> dict[str, Any] | None:
        def _op() -> dict[str, Any] | None:
            result = self._service_factory().commit_request_policy_set(
                self._org, accept, issuer=issuer, mailbox_id=mailbox_id, plan=plan
            )
            self._refresh_snapshot()
            return result

        return self._dispatch(_op)

    def org_confirm_join(self, app, checked):
        from ..network.join import execute_join

        return self._run_join(
            lambda service: execute_join(service, checked.link, checked=(app, checked))
        )

    def org_join(self, link: str) -> dict[str, Any]:
        return self._run_join(lambda service: service.join(link))

    def _run_join(self, join: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
        """Join on the caller's thread; see the header for the locks and the last turn."""
        with self._serialize_membership():
            stopping = getattr(self._app, "stop_event", None)
            if stopping is not None and stopping.is_set():
                raise OrgNetworkError("unavailable", "the daemon is stopping; the join did not run")
            serving = self._serving_identity()
            service = self._dispatch(self._service_factory)
            result = join(service)
            try:
                self._dispatch(lambda: self._refresh_snapshot(retired=False))
            except _TurnNotRun:
                self._refresh_snapshot(retired=False)
            except OrgNetworkError as error:
                if error.code != ipc_errors.ORG_ACTOR_TIMEOUT:
                    raise
            if self._serving_changed(serving):
                raise OrgNetworkError(
                    "unavailable",
                    "the account or the storage of this device changed during the join",
                )
            space_id = result.get("spaceId")
            if isinstance(space_id, str) and org_replica_gone(self._app, self._org, space_id):
                depart_if_deleted(service, self._org)
                raise OrgNetworkError(
                    "unknown-space",
                    "the organization was deleted, or this device was removed from it, "
                    "during the join; ask its owner",
                    {"spaceId": space_id},
                )
            return result

    def _serving_identity(self) -> tuple[Any, Any, int | None]:
        """The account and device, the storage, and the generation of the sign-in."""
        from mobe.identity import read_login_generation

        home = getattr(self._app, "mobe_home", None)
        return (
            (getattr(self._app, "owner", None), getattr(self._app, "node_id", None)),
            getattr(self._app, "_orgfs_runtime", None),
            None if home is None else read_login_generation(Path(home)),
        )

    def _serving_changed(self, before: tuple[Any, Any, int | None]) -> bool:
        """Storage released by a close is not a change; a sign-out or a new sign-in is."""
        account, storage, generation = self._serving_identity()
        return (
            account != before[0]
            or (storage is not None and before[1] is not None and storage is not before[1])
            or generation != before[2]
        )

    def org_leave(
        self,
        *,
        confirmed: bool = False,
        operation_id: str | None = None,
        device_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        def _prepare() -> dict[str, Any]:
            result = self._service_factory().leave_prepare(
                self._org,
                confirmed=confirmed,
                operation_id=operation_id,
                device_ids=device_ids,
            )
            if result.get("phase") != "orgfs-pending":
                self._refresh_snapshot(retired=result.get("phase") == "complete")
            return result

        with self._serialize_membership():
            result = self._dispatch(_prepare)
            if result.get("phase") != "orgfs-pending":
                return result
            operation = result["operationId"]
            self._service_factory().leave_settle(self._org, operation)

            def _complete() -> dict[str, Any]:
                receipt = self._service_factory().leave_complete(self._org, operation)
                self._refresh_snapshot(retired=True)
                return receipt

            return self._dispatch(_complete)

    def org_remove(
        self,
        user: str,
        *,
        confirmed: bool = False,
        operation_id: str | None = None,
        device_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        def _complete(result: dict[str, Any]) -> None:
            snapshot = self._refresh_snapshot()
            space_id = result.get("spaceId") or snapshot.space_id
            if (
                result.get("phase") == "complete"
                and result.get("membershipAction") != "preserved"
                and snapshot.writable
                and isinstance(space_id, str)
                and space_id
            ):
                remove_owner_org_member_by_username(
                    self._app,
                    org=self._org,
                    space_id=space_id,
                    username=user,
                )
                self._refresh_snapshot()

        with self._serialize_mutation():
            snapshot, service = self._dispatch(
                lambda: (self._refresh_snapshot(), self._service_factory())
            )
            result = service.remove(
                self._org,
                user,
                confirmed=confirmed,
                operation_id=operation_id,
                device_ids=device_ids,
                project_devices=self._project_revoked_roster_devices if snapshot.writable else None,
            )
            self._dispatch(lambda: _complete(result))
            return result

    def _project_revoked_roster_devices(self, space_id: str, receipt: Mapping[str, Any]) -> None:
        self._dispatch(lambda: self._remove_revoked_roster_devices(space_id, receipt))

    def _remove_revoked_roster_devices(self, space_id: str, receipt: Mapping[str, Any]) -> None:
        """Remove device proofs matched to the completed Tailnet operation."""
        digests = set(receipt["targetIdentityDigests"].values()) - {None}
        if not digests:
            return
        runtime = self._app.current_cell_runtime()
        cell = lookup_owner_org_cell(self._app, org=self._org, space_id=space_id)
        if runtime is None or cell is None:
            raise OrgNetworkError("ORG_NETWORK_ERROR", f"owner Cell unavailable for {self._org}")

        username = receipt["owner"]
        members = dict(cell.param("org.members") or {})
        for uid_ref, entry in members.items():
            if entry["username"] != username:
                continue
            devices = entry["devices"]
            remaining = [
                device for device in devices
                if _tailnet_identity_digest(username, device) not in digests
            ]
            if len(remaining) != len(devices):
                members[uid_ref] = {**entry, "devices": remaining}
                runtime.update(
                    cell.cell_id,
                    params={**cell.params, "org.members": members},
                    expect_revision=cell.revision,
                )
            return

    def org_delete(
        self,
        *,
        confirmed: bool = False,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        def _complete(result: dict[str, Any]) -> None:
            space_id = result.get("spaceId")
            if result.get("phase") == "complete" and isinstance(space_id, str) and space_id:
                retire_owner_org_cell(self._app, org=self._org, space_id=space_id)
            self._refresh_snapshot(retired=result.get("phase") == "complete")

        with self._serialize_mutation():
            service = self._dispatch(self._service_factory)
            result = service.delete(self._org, confirmed=confirmed, operation_id=operation_id)
            self._dispatch(lambda: _complete(result))
            return result

    def org_network(self, *, claim_missing: Callable[[], bool] | None = None) -> dict[str, Any]:
        caller = threading.get_ident()

        def _op() -> dict[str, Any]:
            try:
                result = self._service_factory().network(self._org)
            except Exception as error:
                if claim_missing is not None and caller != threading.get_ident() and is_unknown_org_space(error, self._org):
                    self._fence_missing_network(claim_missing)
                raise
            self._refresh_snapshot()
            return result

        return self._dispatch(_op)

    def _fence_missing_network(self, claim: Callable[[], bool]) -> None:
        """Fence the last borrow while its rejected network command still owns the executor."""
        with self._guard:
            if self._closed or self._active_calls != 1 or self._cell is None:
                return
            if self._running_thread_id == threading.get_ident() and not self._cell.snapshot().queued and claim():
                self._closed = True

    def org_publish_self(self) -> bool:
        def _op() -> bool:
            service = self._service_factory()
            published = bool(service._publish_into(self._org))
            self._refresh_snapshot()
            return published

        return self._dispatch(_op)

    def sync_removed_member(self, username: str) -> None:
        def _op() -> None:
            snapshot = self._refresh_snapshot()
            if snapshot.writable and snapshot.space_id is not None and username:
                remove_owner_org_member_by_username(
                    self._app,
                    org=self._org,
                    space_id=snapshot.space_id,
                    username=username,
                )
            self._refresh_snapshot()

        self._dispatch(_op)

    def org_process_leave_requests(self) -> dict[str, Any]:
        def _complete(result: dict[str, Any]) -> None:
            snapshot = self._refresh_snapshot()
            if snapshot.writable and snapshot.space_id is not None:
                for item in result.get("processed", []):
                    if item.get("org") == self._org:
                        remove_owner_org_member_by_username(
                            self._app,
                            org=self._org,
                            space_id=snapshot.space_id,
                            username=str(item.get("user") or ""),
                        )
            self._refresh_snapshot()

        with self._serialize_mutation():
            service = self._dispatch(self._service_factory)
            result = service.process_leave_requests(self._org)
            self._dispatch(lambda: _complete(result))
            return result

    def _local_exclusion_store(
        self, *, expected_space_id: str | None = None,
    ) -> tuple[OrgCellActorSnapshot, Any]:
        from mobe.core.domain.cells.kinds.org.network.member_agents.exclusions import (
            OrgAgentExclusionStore,
        )

        snapshot = self._refresh_snapshot()
        if expected_space_id is not None and (
            snapshot.space_id != expected_space_id or snapshot.role is None or snapshot.retired
        ):
            raise OrgNetworkError(ipc_errors.ORG_SPACE_NOT_JOINED, "Organization membership is not active.")
        if snapshot.space_id is None:
            raise OrgNetworkError(
                "unknown-space",
                f"org {self._org!r} space is unavailable",
                {"org": self._org},
            )
        home = getattr(self._app, "mobe_home", None)
        if not home:
            raise OrgNetworkError(
                "unavailable",
                f"mobe_home is unavailable for org {self._org!r}",
                {"org": self._org},
            )
        return snapshot, OrgAgentExclusionStore(Path(home))

    def _republish_member_agents_best_effort(self) -> None:
        if (
            callable(getattr(self._app, "_require_orgfs_runtime", None))
            and getattr(self._app, "agents", None) is not None
            and getattr(self._app, "owner", None)
            and getattr(self._app, "node_id", None)
        ):
            from mobe.core.domain.cells.kinds.org.network.member_agents import publish_for_app

            publish_for_app(self._app, [self._org])

    def exclude_agent(
        self, agent_id: str, *, expected_space_id: str | None = None, actor: str | None = None,
    ) -> dict[str, Any]:
        """Add ``(agent_id, directorySpace)`` to local exclusions."""
        return self._change_agent_exclusion(agent_id, True, expected_space_id, actor)

    def include_agent(
        self, agent_id: str, *, expected_space_id: str | None = None, actor: str | None = None,
        management_check: Callable[[], AbstractContextManager[None]] | None = None,
    ) -> dict[str, Any]:
        """Remove ``(agent_id, directorySpace)`` from local exclusions."""
        return self._change_agent_exclusion(agent_id, False, expected_space_id, actor, management_check)

    def _change_agent_exclusion(
        self, agent_id: str, excluded: bool, expected_space_id: str | None, actor: str | None,
        management_check: Callable[[], AbstractContextManager[None]] | None = None,
    ) -> dict[str, Any]:
        from mobe.core.domain.cells.kinds.org.network.member_agents.exclusions import OrgAgentExclusionSyncError

        def notify() -> None:
            registrar = getattr(self._app, "_agent_cell_registrar", None)
            if registrar is not None:
                registrar.exclusions_changed(agent_id)

        def _op() -> dict[str, Any]:
            if not isinstance(agent_id, str) or not is_agent_id_segment(agent_id):
                raise OrgNetworkError(
                    ipc_errors.INVALID_ARGUMENT,
                    f"invalid agent id {agent_id!r}",
                    {"org": self._org, "agentId": agent_id},
                )
            snapshot, store = self._local_exclusion_store(expected_space_id=expected_space_id)
            assert snapshot.space_id is not None
            if actor is not None and store.carried(actor):
                raise OrgNetworkError(ipc_errors.SERVICE_UNAVAILABLE, "Carried Agent settings are awaiting adoption.")
            try:
                if excluded:
                    changed = store.exclude(agent_id, snapshot.space_id)
                elif management_check is None:
                    changed = store.include(agent_id, snapshot.space_id)
                else:
                    def authorize() -> AbstractContextManager[None]:
                        current = org_ownership(self._app, self._org)
                        if self._retired or not current.writable or current.space_id != expected_space_id:
                            raise OrgNetworkError(ipc_errors.CALLER_NOT_AUTHORIZED, "Organization ownership changed.")
                        return management_check()

                    changed = store.include(agent_id, snapshot.space_id, authorize=authorize)
            except OrgAgentExclusionSyncError:
                notify()
                raise
            if changed:
                notify()
            return {
                "org": self._org,
                "spaceId": snapshot.space_id,
                "agentId": agent_id,
                "excluded": excluded,
                "changed": changed,
            }

        result = self._dispatch(_op)
        if expected_space_id is None:
            self._republish_member_agents_best_effort()
        return result

    def agent_exclusions(self, *, expected_space_id: str | None = None) -> tuple[str, ...]:
        """Return sorted agent ids excluded locally from this org."""

        def _op() -> tuple[str, ...]:
            snapshot, store = self._local_exclusion_store(expected_space_id=expected_space_id)
            assert snapshot.space_id is not None
            return tuple(sorted(store.excluded_agent_ids(snapshot.space_id)))

        return self._dispatch(_op)

    def agent_excluded(self, agent_id: str) -> bool:
        """Whether ``agent_id`` is excluded locally from this org."""

        def _op() -> bool:
            if not isinstance(agent_id, str) or not is_agent_id_segment(agent_id):
                raise OrgNetworkError(
                    ipc_errors.INVALID_ARGUMENT,
                    f"invalid agent id {agent_id!r}",
                    {"org": self._org, "agentId": agent_id},
                )
            snapshot, store = self._local_exclusion_store()
            assert snapshot.space_id is not None
            return store.is_excluded(agent_id, snapshot.space_id)

        return self._dispatch(_op)

    def begin_idle_retirement(self) -> bool:
        """Close admission for maintenance only while no command owns this actor."""
        with self._guard:
            if self._active_calls:
                return False
            if self._cell is not None:
                snapshot = self._cell.snapshot()
                if snapshot.queued or snapshot.in_flight:
                    return False
            self._closed = True
            return True

    def close(self) -> bool:
        with self._guard:
            self._closed = True
            cell = self._cell
        if cell is None:
            return True
        if not cell.drain(timeout=self._stop_timeout_s).complete:
            return False
        with self._guard:
            self._cell = None
        return True


__all__ = [
    "DEFAULT_CALL_TIMEOUT_S",
    "DEFAULT_STOP_TIMEOUT_S",
    "ORG_CELL_ACTOR_GROUP",
    "OrgCellActor",
    "OrgCellActorSnapshot",
]
