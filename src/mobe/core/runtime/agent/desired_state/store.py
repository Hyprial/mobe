"""DesiredStateStore core: load/save, runtime schema gate and the harness lifecycle journal operations."""

from __future__ import annotations
from mobe.core.runtime.agent.desired_state.documents import (
    CONNECTOR_STOP_ATTEMPT,
    UNCONFIRMED_END,
    StoppedHarnessSuperseded,
    _apply_create_resource,
    _apply_delete_resource,
    _check_connector_source,
    _harness_map,
    _new_stored_receipt,
    _receipt_by_attempt,
    _reconcile_resource,
    _resource_map,
    _retained_connector_stop,
    _stage_connector_stop,
    _stored_receipt,
    _with_changed_launch,
    _with_external_resource,
    check_harness_member_owner,
    harness_receipt_in_flight,
)

import sqlite3
import threading
import weakref
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from mobe.core.runtime.agent.desired_state.sqlite  import DesiredStateSqliteShadow
from mobe.kernel import StateDatabase
from mobe.kernel  import (
    MutationProvenance,
    )
from mobe.core.runtime.ports import AgentDirectoryNotice, StoredLifecycleReceipt, ignore_agent_directory_notice
from mobe.kernel import DomainEffectClaim
from mobe.kernel import LifecycleMutationRequest
from mobe.kernel import DesiredStateError, HarnessLaunchSpec  # canonical defs (MP-1)
from mobe.kernel import MemberLaunchKey

from .documents import (
    DesiredState,
    SUPPORTED_SCHEMA_VERSIONS,
)
from .registrations import _DesiredStateRegistrationsMixin
from .store_io import _DesiredStateStoreIoMixin
from .services import ServiceConnection, ServiceGrantOrigin, ServiceRegistry
from .settlements import _HarnessSettlementStoreMixin
from .bindings.store import ModelBindingStore
from .bindings.schema import drop_connection_bindings, migrate_launch_reference


_STORES_BY_DB_PATH: "weakref.WeakValueDictionary[Path, DesiredStateStore]" = (
    weakref.WeakValueDictionary()
)


_STORE_REGISTRY_LOCK = threading.Lock()

# A config-rebind fence is held only across one binding CAS and the read that
# proves it; waiting longer than this means another authority holder is stuck
# and the rebind must fail closed instead of pinning a daemon thread.
_CONFIG_REBIND_FENCE_TIMEOUT_S = 60.0


def _collect_retired_rows(
    db: sqlite3.Connection, *, margin: int, batch: int
) -> tuple[tuple[str, str], ...]:
    rows = db.execute(
        "SELECT r.domain,r.resource_key FROM lifecycle_resources r "
        "WHERE r.domain='harness' AND r.active=0 "
        "AND NOT EXISTS (SELECT 1 FROM lifecycle_receipts x "
        "WHERE x.domain=r.domain AND x.resource_key=r.resource_key) "
        "AND NOT EXISTS (SELECT 1 FROM harnesses h WHERE "
        "r.resource_key='harness:'||h.harness||':'||COALESCE(NULLIF(h.member,''),h.name)) "
        "ORDER BY r.rowid DESC LIMIT ? OFFSET ?",
        (batch, margin),
    ).fetchall()
    keys = tuple((str(row[0]), str(row[1])) for row in rows)
    db.executemany(
        "DELETE FROM lifecycle_resources WHERE domain=? AND resource_key=?", keys
    )
    return keys


def _register_store(store: "DesiredStateStore") -> None:
    key = store.state_db.path.resolve()
    with _STORE_REGISTRY_LOCK:
        existing = _STORES_BY_DB_PATH.get(key)
        if existing is not None and existing is not store and (
            existing.legacy_path != store.legacy_path
        ):
            raise DesiredStateError(
                "two desired-state stores with different documents share one "
                f"state directory ({existing.legacy_path} and {store.legacy_path}); "
                "the SQLite authority is one document per state dir -- give this "
                "store its own state directory"
            )
        _STORES_BY_DB_PATH[key] = store


class DesiredStateStore(
    _HarnessSettlementStoreMixin,
    _DesiredStateRegistrationsMixin,
    _DesiredStateStoreIoMixin,
):
    directory_notice: AgentDirectoryNotice = staticmethod(ignore_agent_directory_notice)

    @property
    def model_binding_store(self) -> ModelBindingStore:
        return ModelBindingStore(self)

    def __init__(self, legacy_path: Path, state_db: StateDatabase | None = None) -> None:
        """Repair live rows before importing any legacy JSON document."""
        self.legacy_path = Path(legacy_path)
        self.versioned_path = self._import_path(self.legacy_path)
        self._lock = threading.RLock()
        # U0a-2: the shared state database.  Same file the lifecycle journal
        # uses; when the caller (DaemonApplication) passes one instance, the
        # desired-state store and the journal write through the SAME
        # serialized connection owner, so in-process write contention
        # disappears by construction.  ``None`` (every standalone
        # construction, all tests) means: own the derived path.
        # File creation stays lazy: read-only stores leave no new files.
        self.state_db = (
            state_db
            if state_db is not None
            else StateDatabase(self.legacy_path.parent / "lifecycle-operations.sqlite3")
        )
        self._sqlite_shadow = DesiredStateSqliteShadow(self.state_db)
        # The SQLite authority is ONE document per state dir.  Two stores
        # pointing at different documents in the same directory would
        # silently clobber each other's committed state -- refuse loudly.
        _register_store(self)
        self._published_state: DesiredState | None = None
        with self._lock:
            if self.state_db.exists():
                self.state_db.check_supported_version()
            self._sqlite_shadow.migrate_harness_status()
            self._migrate_into_sqlite()
            if self.state_db.exists():
                self._sqlite_shadow.drop_retired_session_tables()
                migrate_launch_reference(self.state_db)
                drop_connection_bindings(self.state_db)
                self._sqlite_shadow.migrate_adapters()
                self._end_retired_runs()

    @classmethod
    def count_connectors(cls, state_dir: Path) -> int:
        """Read the restore fleet from SQLite or an unimported .v1 document."""
        rows = DesiredStateSqliteShadow.count_connectors(state_dir / "lifecycle-operations.sqlite3")
        return rows if rows is not None else cls._count_unimported_connectors(state_dir)

    def harness_spec(
        self, name: str, *, excluding: str | None = None
    ) -> HarnessLaunchSpec | None:
        """One unambiguous worker row by name; adapters never match.

        The file store has no published projection to read from, so this
        reads the document once; the daemon's port serves it from memory.
        """

        from mobe.core.runtime.harness.capabilities import worker_spec

        return worker_spec(self.load().harnesses, name, excluding=excluding)

    def load(self) -> DesiredState:
        """Read the desired state from SQLite (the only storage).

        The document written by the last committed transaction is the
        authority.  ``None`` here means a genuinely fresh home: the
        migration ran at construction and found nothing to import.
        """

        with self._lock:
            document = self._sqlite_shadow.read_document()
            state = (
                DesiredState()
                if document is None
                else DesiredState.from_json(document)
            )
            self._published_state = state
            return state

    def published_state(self) -> DesiredState:
        """Return the state already read or committed by this store owner."""
        with self._lock:
            return self.load() if self._published_state is None else self._published_state

    def _publish_incremental(self, state: DesiredState) -> None:
        with self.state_db.read() as db:
            version = db.execute("SELECT schema_version FROM root_state WHERE id=1").fetchone()
        if version and version[0] >= 4:
            self.load()
        else:
            self._published_state = state
        self.directory_notice()

    def save(self, state: DesiredState) -> None:
        if type(state.schema_version) is not int or state.schema_version not in SUPPORTED_SCHEMA_VERSIONS:
            raise DesiredStateError(
                f"unsupported desired-state schema version {state.schema_version!r}"
            )
        with self._lock:
            payload = state.to_json()
            validated = DesiredState.from_json(payload)
            document = validated.to_json()
            # The SQLite transaction is the only write and the only commit
            # point (U0a-2): a failure here lands nothing; a success is
            # immediately the authority.  No projection, no fallback, no
            # compensation -- one storage, no cross-storage window.
            self._sqlite_shadow.write_document(document)
            self._published_state = validated
            self.directory_notice()

    @contextmanager
    def config_rebind_fence(self) -> Iterator["DesiredStateStore"]:
        """Reserve the desired-state authority across one binding mutation.

        A config rebind proves quiescence and then mutates durable identity
        config. Holding this fence across both turns two separate facts into
        one: every desired-state writer commits either before the proof (and
        the proof is false) or after the mutation (and the proof stays true).
        Reentrant, so the fenced owner may still read or stage state itself.
        The yielded view reads the durable document, not a projection a
        blocked writer may not have published yet.
        """

        if not self._lock.acquire(timeout=_CONFIG_REBIND_FENCE_TIMEOUT_S):
            raise DesiredStateError(
                "desired-state authority stayed reserved; the configuration "
                "rebind quiescence proof cannot be extended"
            )
        try:
            yield self
        finally:
            self._lock.release()

    def set_service_connection(
        self, name: str, local_port: int, grant_origin: ServiceGrantOrigin | None = None,
    ) -> DesiredState:
        connection = ServiceConnection(name, local_port, grant_origin, origin_known=True)
        with self._lock:
            state = self.load()
            connections = {item.name: item for item in state.service_connections}
            connections[connection.name] = connection
            updated = replace(
                state,
                service_connections=tuple(connections[key] for key in sorted(connections)),
            )
            self.save(updated)
            return self.load()

    def remove_service_connection(self, name: str) -> DesiredState:
        if not isinstance(name, str) or not name:
            raise TypeError("service connection name must be a non-empty string")
        with self._lock:
            state = self.load()
            updated = replace(
                state,
                service_connections=tuple(
                    item for item in state.service_connections if item.name != name
                ),
            )
            self.save(updated)
            return self.load()

    def set_service_registry(
        self, cache: Mapping[str, object] | ServiceRegistry | None
    ) -> DesiredState:
        if cache is None:
            registry = None
        elif isinstance(cache, ServiceRegistry):
            registry = cache
        elif isinstance(cache, Mapping):
            registry = ServiceRegistry.from_json(cache)
        else:
            raise TypeError("service registry must be a mapping, ServiceRegistry, or None")
        with self._lock:
            updated = replace(self.load(), service_registry=registry)
            self.save(updated)
            return self.load()

    def require_runtime_schema(self) -> None:
        with self._lock:
            self.save(self.load())

    def apply_harness_lifecycle(
        self,
        request: LifecycleMutationRequest,
        *,
        generation: int | None = None,
        version: int | None = None,
    ) -> tuple[MutationProvenance, bool]:
        """Commit the lifecycle fence and receipt; ensure rows wait for U0b.

        Allen 2026-09-03: ``mobe agent start`` must leave desired-state trace only
        AFTER the process is actually up, so an EnsureHarnessCommand here
        writes the resource fence and the (incomplete) receipt -- the
        idempotency and rollback machinery -- but NOT the harnesses row.
        The row lands in the same save as the receipt completion via
        :meth:`confirm_harness_lifecycle`, called from the start-success
        event.  RemoveHarnessCommand still deletes the row here (a removal
        whose process effect is in flight owns "gone" immediately, exactly
        as before).
        """

        from mobe.core.runtime.harness.runtime.ports  import EnsureHarnessCommand, RemoveHarnessCommand

        payload = request.payload
        if not isinstance(payload, (EnsureHarnessCommand, RemoveHarnessCommand)):
            raise TypeError(f"unsupported Harness lifecycle payload: {type(payload).__name__}")
        harness = payload.spec.harness if isinstance(payload, EnsureHarnessCommand) else payload.harness
        name = payload.spec.name if isinstance(payload, EnsureHarnessCommand) else payload.name
        member = (payload.spec.member or payload.spec.name) if isinstance(payload, EnsureHarnessCommand) else (payload.member or payload.name)
        key = f"harness:{harness}:{member}"
        launch_key = MemberLaunchKey(member, harness)
        with self._lock:
            state = self.published_state()
            check_harness_member_owner(state, launch_key, name)
            replay = _stored_receipt(state, "harness", request, key)
            if replay is not None:
                return replay.provenance, True
            harnesses = _harness_map(state)
            current = harnesses.get(launch_key)
            resources = _resource_map(state)
            resource = resources.get(("harness", key))
            if harness == "external":
                if isinstance(payload, EnsureHarnessCommand) and payload.retained_stopped is not None:
                    _check_connector_source(state, resource, current, payload.spec.connector_version,
                                            status="stopped", expected=request.expected_resource_token)
                if isinstance(payload, RemoveHarnessCommand) and payload.restore_stopped is not None:
                    if current in (None, payload.restore_stopped) and not payload.terminal_absent:
                        raise StoppedHarnessSuperseded("Connector termination is unconfirmed.")
                    resource = state.connector_rollback_source(request)
            handover = isinstance(payload, RemoveHarnessCommand) and payload.retire_observed_harness
            stored_token = resource.resource_token if resource is not None else None
            superseded = handover and stored_token != request.expected_resource_token
            row_active = current is not None
            if not superseded and (resource is None or (
                resource.active != row_active and not harness_receipt_in_flight(state, resource)
            )):
                resource = _reconcile_resource(
                    resource, "harness", key, row_active,
                    {} if current is None else current.to_json(),
                )
            restored_stopped = False
            if isinstance(payload, EnsureHarnessCommand):
                desired = HarnessLaunchSpec.from_json(
                    payload.spec.to_payload(), "lifecycle.harness"
                )
                if payload.retained_stopped is not None:
                    if current != payload.retained_stopped or current.status != "stopped":
                        raise StoppedHarnessSuperseded("The stopped member changed before resume.")
                    resource = replace(resource, active=False)
                changed, created, resource = _apply_create_resource(
                    resource,
                    request.expected_resource_token,
                    desired.to_json(),
                )
                if harness == "external" and created and payload.retained_stopped is not None:
                    resource = _stage_connector_stop(resource, payload.retained_stopped, request.attempt_token)
                # U0b: no harnesses row here.  The row (and its
                # status="running") is written by confirm_harness_lifecycle
                # when the start actually succeeds; a start that never
                # succeeds leaves no trace, by design.
            elif superseded:
                changed, created = False, False
            else:
                changed, created, resource = _apply_delete_resource(
                    resource,
                    resource.resource_token if handover else request.expected_resource_token,
                    {} if current is None else current.to_json(),
                )
                if payload.restore_stopped is not None and (harness != "external" or current is not None):
                    snapshot = payload.restore_stopped
                    if (snapshot.name != name or (snapshot.member or snapshot.name) != member
                            or snapshot.harness != harness or snapshot.status != "stopped"):
                        raise ValueError("stopped snapshot does not identify the removed member")
                    if changed:
                        harnesses[launch_key] = snapshot
                        resource = (_stage_connector_stop(resource, snapshot, request.attempt_token)
                                    if harness == "external" else replace(resource, payload=snapshot.to_json()))
                        restored_stopped = True
                    elif not payload.stop_owned_runtime:
                        raise StoppedHarnessSuperseded("The resumed member is no longer owned by this attempt.")
                    changed, created = True, False
                elif changed and not payload.keep_intent:
                    harnesses.pop(launch_key, None)
            if resource is not None:
                resources[("harness", key)] = resource
            receipt_token = resource.resource_token if resource is not None else request.expected_resource_token
            assert receipt_token is not None
            provenance = MutationProvenance(created, changed, receipt_token)
            receipt = _new_stored_receipt(
                "harness",
                request,
                key,
                provenance,
                completed=False,
                generation=generation,
                version=version,
            )
            updated = replace(
                state,
                harnesses=tuple(harnesses[item] for item in sorted(harnesses)),
                lifecycle_resources=tuple(resources[item] for item in sorted(resources)),
                lifecycle_receipts=(*state.lifecycle_receipts, receipt),
            )
            removed_harness = (
                (harness, name, member)
                if isinstance(payload, RemoveHarnessCommand)
                and changed
                and not payload.keep_intent
                and payload.restore_stopped is None
                else None
            )
            if resource is not None and not restored_stopped and self._sqlite_shadow.upsert_lifecycle_rows(
                resource.to_json(), receipt.to_json(), removed_harness
            ):
                self._publish_incremental(updated)
            else:
                self.save(updated)
            return provenance, False

    def confirm_harness_lifecycle(
        self,
        attempt_token: str,
        resource_token: str,
        spec: HarnessLaunchSpec,
        defer_handover: bool = False,
        *,
        generation: int | None = None,
        version: int | None = None,
    ) -> bool:
        """Complete an ensure receipt and persist the launch that obtained it.

        A cross-harness start stages its launch spec on its fenced resource
        until readiness. Ordinary starts commit their running intent here.
        """

        with self._lock:
            state = self.load()
            found = _receipt_by_attempt(state, "harness", attempt_token)
            if found is None or found.provenance.resource_token != resource_token:
                return False
            harnesses = _harness_map(state)
            if found.completed:
                return True
            key = MemberLaunchKey(spec.member or spec.name, spec.harness)
            resource_key = ("harness", f"harness:{key.harness}:{key.member}")
            resources = _resource_map(state)
            resource = resources.get(resource_key)
            current = harnesses.get(key)
            if (found.resource_key != resource_key[1] or resource is None or not resource.active
                    or resource.resource_token != resource_token
                    or resource.payload.get("name") != spec.name
                    or (current is not None and current.name != spec.name)):
                return False
            running = replace(spec, status="running")
            payload = running.to_json()
            if defer_handover:
                payload['handoverAttempt'] = attempt_token
            else:
                harnesses[key] = running
            resources[resource_key] = replace(resource, payload=payload)
            updated_receipt = replace(
                found,
                completed=True,
                generation=found.generation if generation is None else generation,
                version=found.version if version is None else version,
            )
            self.save(
                replace(
                    state,
                    harnesses=tuple(harnesses[item] for item in sorted(harnesses)),
                    lifecycle_resources=tuple(resources[item] for item in sorted(resources)),
                    lifecycle_receipts=tuple(
                        updated_receipt if item is found else item
                        for item in state.lifecycle_receipts
                    ),
                )
            )
            return True

    def mark_harness_failed(self, harness: str, name: str, member: str | None = None) -> bool:
        """Persist "ran before, did not come back" for an existing row.

        U0b/Allen 2026-09-03: a harness whose last known result was running
        and whose (re)start did not come up is recorded as ``failed`` --
        displayed, never auto-retried. Missing or stopped rows return False.
        An unsuccessful resume must leave the stopped session intact.
        """

        return self._mark_harness_status(harness, name, member, "failed")

    def mark_harness_stopped(self, harness: str, name: str, member: str | None = None) -> bool:
        """Shelve an existing launch row without losing its session reference."""

        return self._mark_harness_status(harness, name, member, "stopped")

    def shelve_terminal_launch(self, spec: HarnessLaunchSpec, resource_token: str) -> bool:
        """Stop only the interactive launch observed before reading its terminal."""
        if spec.headless or spec.status != "running" or not resource_token:
            return False
        return self._mark_harness_status(
            spec.harness, spec.name, spec.member, "stopped", expected=(spec, resource_token)
        )

    def _mark_harness_status(
        self, harness: str, name: str, member: str | None, status: str,
        *, expected: tuple[HarnessLaunchSpec, str] | None = None,
    ) -> bool:
        with self._lock:
            state = self.load()
            harnesses = _harness_map(state)
            key = MemberLaunchKey(member or name, harness)
            current = harnesses.get(key)
            if current is None or current.name != name:
                return False
            if expected is not None:
                observed, token = expected
                resource = _resource_map(state).get(("harness", f"harness:{harness}:{key.member}"))
                if (current != observed or resource is None or not resource.active
                        or resource.resource_token != token or harness_receipt_in_flight(state, resource)):
                    return False
            if current.status == status:
                return True
            if status == "failed" and current.status != "running":
                return False
            harnesses[key] = updated_spec = replace(current, status=status)
            updated = replace(state, harnesses=tuple(harnesses[item] for item in sorted(harnesses)))
            if status == "stopped":
                unconfirmed = {} if expected is None else {UNCONFIRMED_END: True}
                updated = _with_external_resource(
                    updated, "harness", f"harness:{harness}:{key.member}", True, {**updated_spec.to_json(), **unconfirmed})
            self.save(updated)
            return True

    def record_harness_lifecycle_failure(
        self, attempt_token: str, resource_token: str
    ) -> int:
        """Persist one failed internal process effect and return its count."""

        with self._lock:
            state = self.load()
            found = _receipt_by_attempt(state, "harness", attempt_token)
            if (
                found is None
                or found.provenance.resource_token != resource_token
                or found.completed
            ):
                raise ValueError("Harness lifecycle failure receipt mismatch")
            updated_receipt = replace(found, attempts=found.attempts + 1)
            self.save(
                replace(
                    state,
                    lifecycle_receipts=tuple(
                        updated_receipt if item is found else item
                        for item in state.lifecycle_receipts
                    ),
                )
            )
            return updated_receipt.attempts

    def complete_harness_lifecycle(
        self,
        attempt_token: str,
        resource_token: str,
        *,
        generation: int | None = None,
        version: int | None = None,
    ) -> bool:
        with self._lock:
            state = self.load()
            found = _receipt_by_attempt(state, "harness", attempt_token)
            if found is None or found.provenance.resource_token != resource_token:
                return False
            if found.completed:
                return True
            resources = _resource_map(state)
            key = ("harness", found.resource_key)
            retained = _retained_connector_stop(state, found, resources.get(key), compensated=True)
            if retained is not None:
                resources[key] = retained
            completed = replace(
                found, completed=True, generation=found.generation if generation is None else generation,
                version=found.version if version is None else version,
            )
            self.save(replace(
                state, lifecycle_resources=tuple(resources.values()),
                lifecycle_receipts=tuple(completed if item is found else item for item in state.lifecycle_receipts),
            ))
            return True

    def incomplete_harness_lifecycle_resources(self) -> tuple[str, ...]:
        """Resource keys whose process effect still owns retry custody."""

        state = self.load()
        return tuple(
            sorted(
                receipt.resource_key.removeprefix("harness:")
                for receipt in state.lifecycle_receipts
                if receipt.domain == "harness" and not receipt.completed
            )
        )

    def incomplete_harness_lifecycle_receipts(
        self,
    ) -> tuple[StoredLifecycleReceipt, ...]:
        state = self.load()
        return tuple(
            receipt
            for receipt in state.lifecycle_receipts
            if receipt.domain == "harness" and not receipt.completed
        )

    def harness_lifecycle_receipt(
        self, attempt_token: str
    ) -> StoredLifecycleReceipt | None:
        return _receipt_by_attempt(self.load(), "harness", attempt_token)

    def rollback_harness_lifecycle(
        self, attempt_token: str, resource_token: str
    ) -> bool:
        """Rollback only while the committed resource still owns its token."""

        with self._lock:
            state = self.load()
            receipt = _receipt_by_attempt(state, "harness", attempt_token)
            if receipt is None or receipt.provenance.resource_token != resource_token:
                return False
            resources = _resource_map(state)
            resource = resources.get(("harness", receipt.resource_key))
            if resource is None or resource.resource_token != resource_token:
                self.save(
                    replace(
                        state,
                        lifecycle_receipts=tuple(
                            item
                            for item in state.lifecycle_receipts
                            if item is not receipt
                        ),
                    )
                )
                return False
            harnesses = _harness_map(state)
            key = receipt.resource_key.removeprefix("harness:")
            harness, member = key.split(":", 1)
            launch_key = MemberLaunchKey(member, harness)
            if harness == "external" and CONNECTOR_STOP_ATTEMPT in resource.payload:
                if resource.payload[CONNECTOR_STOP_ATTEMPT] == receipt.attempt_token:
                    retained = _retained_connector_stop(state, receipt, resource, compensated=False)
                    resource = retained or replace(resource, active=False)
            elif receipt.provenance.changed:
                if resource.active:
                    current = harnesses.get(launch_key)
                    if current is not None and current.status == "stopped":
                        resource = replace(resource, active=False, payload=current.to_json())
                    else:
                        harnesses.pop(launch_key, None)
                        resource = replace(resource, active=False)
                else:
                    restored = HarnessLaunchSpec.from_json(
                        resource.payload, "lifecycle.rollback.harness"
                    )
                    harnesses[launch_key] = restored
                    resource = replace(resource, active=True)
            resources[("harness", receipt.resource_key)] = resource
            self.save(
                replace(
                    state,
                    harnesses=tuple(harnesses[item] for item in sorted(harnesses)),
                    lifecycle_resources=tuple(
                        resources[item] for item in sorted(resources)
                    ),
                    lifecycle_receipts=tuple(
                        item for item in state.lifecycle_receipts if item is not receipt
                    ),
                )
            )
            return True

    def fail_harness_removal(self, attempt_token: str, resource_token: str) -> bool:
        """Settle a failed stop without undoing the admitted removal intent.

        The receipt AND current resource token authorize this transaction. A
        stale failure may retire its own receipt, never a replacement's row.
        Explicitly delete the row here too: admission's earlier delete is not
        evidence that the row is still absent at terminal settlement.
        """
        with self._lock:
            state = self.load()
            receipt = _receipt_by_attempt(state, "harness", attempt_token)
            if (receipt is None or receipt.completed
                    or receipt.provenance.resource_token != resource_token):
                return False
            resources = _resource_map(state)
            resource = resources.get(("harness", receipt.resource_key))
            owns_resource = (
                receipt.provenance.created_by_operation
                and resource is not None
                and resource.resource_token == resource_token
            )
            harnesses = state.harnesses
            if owns_resource:
                harness, member = receipt.resource_key.removeprefix("harness:").split(":", 1)
                harnesses = tuple(item for item in harnesses
                                 if MemberLaunchKey(item.member or item.name, item.harness)
                                 != MemberLaunchKey(member, harness))
                resources[("harness", receipt.resource_key)] = replace(resource, active=False)
            self.save(replace(
                state,
                harnesses=harnesses,
                lifecycle_resources=tuple(resources[key] for key in sorted(resources)),
                lifecycle_receipts=tuple(item for item in state.lifecycle_receipts
                                         if item is not receipt),
            ))
            return owns_resource

    def lifecycle_effect_claims(self) -> tuple[DomainEffectClaim, ...]:
        """Every durable receipt as a backfill claim (U0c startup input)."""

        return tuple(
            DomainEffectClaim(
                receipt.operation_id,
                receipt.attempt_token,
                receipt.provenance.changed,
                receipt.provenance.created_by_operation,
                receipt.provenance.resource_token,
            )
            for receipt in self.load().attested_receipts()
        )

    def _journal_effect_completed(
        self, operation_id: str, attempt_token: str
    ) -> bool:
        """Whether the shared-db journal already settled this attempt.

        The desired-state tables and the lifecycle journal live in one
        SQLite file (U0a-2), so the receipt expiry can ask the journal
        directly which admissions the backfill left unsettled.
        """

        if not self.state_db.exists():
            return False
        try:
            with self.state_db.read() as db:
                row = db.execute(
                    "SELECT status FROM lifecycle_effects "
                    "WHERE operation_id = ? AND attempt_token = ?",
                    (operation_id, attempt_token),
                ).fetchone()
        except sqlite3.OperationalError:
            # A database that predates the journal (or a read-only home)
            # cannot account for any attempt -- treat as unsettled.
            return False
        return row is not None and str(row[0]) == "completed"

    def expire_interrupted_lifecycle_receipts(self) -> tuple[int, int]:
        """U0c: no lifecycle receipt crosses a daemon generation.

        Allen 2026-09-03: which step of a saga is done only matters in
        memory within one generation, so at startup every durable receipt
        belongs to a dead generation.  The restart compensates from the
        journal -- ``backfill_domain_attested_effects`` has already journaled
        what these receipts attest -- and re-runs from desired-state; it
        never replays an old attempt token.

        Receipts whose journal effect is STILL unsettled after the backfill
        are orphans of a saga the journal no longer knows (lost/legacy
        databases, receipts written outside a saga): the harness domain's
        own rollback undoes those admissions (fence flip + row restore --
        this is also what collects the U0b "ghost receipts" on homes whose
        journal predates them); every other receipt is deleted outright
        (retirement crash windows -- completed-unretired and
        retired-unconfirmed -- and session-domain orphans, whose undo
        without a plan would be guesswork).  Resource fences are otherwise
        NOT touched: they carry the tokens the journal's completed effects
        reference, which is exactly the compensation input the restart is
        about to use.  Unconfirmed ends run again.  Returns ``(rolled_back, deleted)``.
        """

        rolled_back = 0
        with self._lock:
            state = self.load()
            for receipt in state.lifecycle_receipts:
                if receipt.completed or state.provisional_connector(receipt):
                    # A completed effect's undo is compensation's job; a
                    # journal-unaccounted completed receipt is dead weight
                    # (orphan of a lost journal), deleted below.
                    continue
                if self._journal_effect_completed(
                    receipt.operation_id, receipt.attempt_token
                ):
                    continue
                if receipt.domain == "harness" and self.rollback_harness_lifecycle(
                    receipt.attempt_token, receipt.provenance.resource_token
                ):
                    rolled_back += 1
            state = self.load()
            deleted = len(state.lifecycle_receipts)
            expired = state.expire_staged_handovers().with_unconfirmed_ends_running()
            if deleted or expired is not state:
                self.save(replace(expired, lifecycle_receipts=()))
        return rolled_back, deleted

    def retire_lifecycle_receipt(
        self, domain: str, attempt_token: str, resource_token: str
    ) -> bool:
        with self._lock:
            state = self.published_state()
            found = next(
                (
                    item
                    for item in state.lifecycle_receipts
                    if item.domain == domain and item.attempt_token == attempt_token
                ),
                None,
            )
            if (
                found is None
                or found.provenance.resource_token != resource_token
                or not found.completed
            ):
                return False
            if found.retired:
                return True
            receipts = tuple(
                replace(item, retired=True) if item is found else item
                for item in state.lifecycle_receipts
            )
            updated = replace(state, lifecycle_receipts=receipts)
            if self._sqlite_shadow.retire_lifecycle_receipt(
                domain, attempt_token, resource_token
            ):
                self._publish_incremental(updated)
            else:
                self.save(updated)
            return True

    def confirm_lifecycle_receipt_retired(
        self, domain: str, attempt_token: str, resource_token: str
    ) -> bool:
        with self._lock:
            state = self.published_state()
            found = next(
                (
                    item
                    for item in state.lifecycle_receipts
                    if item.domain == domain and item.attempt_token == attempt_token
                ),
                None,
            )
            if found is None:
                return False
            if not found.retired or found.provenance.resource_token != resource_token:
                raise ValueError("lifecycle receipt retirement mismatch")
            updated = replace(
                state,
                lifecycle_receipts=tuple(
                    item for item in state.lifecycle_receipts if item is not found
                ),
            )
            keys: tuple[tuple[str, str], ...] = ()
            if self._sqlite_shadow.has_document():
                with self.state_db.transaction() as db:
                    root = db.execute(
                        "SELECT 1 FROM root_state WHERE id=1"
                    ).fetchone()
                    deleted = (
                        db.execute(
                            "DELETE FROM lifecycle_receipts WHERE domain=? "
                            "AND attempt_token=? AND resource_token=? AND retired=1",
                            (domain, attempt_token, resource_token),
                        )
                        if root is not None
                        else None
                    )
                    keys = (
                        _collect_retired_rows(db, margin=128, batch=4)
                        if deleted is not None and deleted.rowcount == 1
                        else ()
                    )
                persisted = deleted is not None and deleted.rowcount == 1
            else:
                persisted = False
            if persisted:
                removed = set(keys)
                self._publish_incremental(replace(
                    updated,
                    lifecycle_resources=tuple(
                        item for item in updated.lifecycle_resources
                        if (item.domain, item.resource_key) not in removed
                    ),
                ))
            else:
                self.save(updated)
            return True

    def publish_shared_receipt_retirement(
        self, domain: str, attempt_token: str, resource_token: str
    ) -> DesiredState:
        """Publish a receipt deletion committed by the shared journal transaction."""

        with self._lock:
            state = self.published_state()
            receipts = tuple(
                item
                for item in state.lifecycle_receipts
                if not (
                    item.domain == domain
                    and item.attempt_token == attempt_token
                    and item.provenance.resource_token == resource_token
                )
            )
            self._publish_incremental(replace(state, lifecycle_receipts=receipts))
            self.collect_retired_lifecycle_resources()
            return self.published_state()

    def collect_retired_lifecycle_resources(
        self, *, margin: int = 128, batch: int = 4
    ) -> int:
        """Boundedly collect old inactive harness fences with no live owner."""

        if margin < 0 or batch < 1:
            raise ValueError("lifecycle resource cleanup bounds are invalid")
        with self._lock:
            state = self.published_state()
            if not self._sqlite_shadow.has_document():
                return 0
            with self.state_db.transaction() as db:
                keys = _collect_retired_rows(db, margin=margin, batch=batch)
            if keys:
                removed = set(keys)
                self._publish_incremental(replace(
                    state,
                    lifecycle_resources=tuple(
                        item for item in state.lifecycle_resources
                        if (item.domain, item.resource_key) not in removed
                    ),
                ))
            return len(keys)

    def upsert_harness(self, spec: HarnessLaunchSpec, *, require_absent: bool = False) -> DesiredState:
        with self._lock:
            state = self.load()
            harnesses = _harness_map(state)
            # U0b: staging is an intent change, not a result change -- an
            # existing row keeps its last-known-result status (a failed
            # harness stays failed until an explicit start confirms it up);
            # a brand-new row starts at "running" so declared-then-restored
            # staging keeps its pre-U0b behavior.
            key = MemberLaunchKey(spec.member or spec.name, spec.harness)
            check_harness_member_owner(state, key, spec.name)
            previous = harnesses.get(key)
            if require_absent and previous is not None:
                raise ValueError("A launch record already exists for the landed member")
            harnesses[key] = (
                spec if previous is None else replace(spec, status=previous.status)
            )
            updated = replace(
                state,
                harnesses=tuple(
                    sorted(
                        harnesses.values(),
                        key=lambda item: (item.harness, item.name, item.member or item.name),
                    )
                ),
            )
            updated = _with_changed_launch(updated, harnesses[key])
            self.save(updated)
            return updated

    def remove_harness(self, harness: str, name: str, member: str | None = None) -> DesiredState:
        with self._lock:
            state = self.load()
            updated = replace(
                state,
                harnesses=tuple(
                    item
                    for item in state.harnesses
                    if not (
                        item.harness == harness
                        and item.name == name
                        and (member is None or (item.member or item.name) == member)
                    )
                ),
            )
            for previous in state.harnesses:
                previous_member = previous.member or previous.name
                if previous.harness == harness and previous.name == name and member in (None, previous_member):
                    updated = _with_external_resource(
                        updated, "harness", f"harness:{harness}:{previous_member}",
                        False, previous.to_json(),
                    )
            self.save(updated)
            return updated
