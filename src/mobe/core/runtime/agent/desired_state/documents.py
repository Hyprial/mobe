"""Desired-state documents: zenoh endpoints and the DesiredState document with its JSON codecs.

S9 layer F3 (2026-12-09) deleted the interactive session and pending
session-agent effect records. The document keeps ``interactiveSessions``
(field deletion is deferred, and older daemons require the array): it must
still be an array on read, its items are ignored, and it is written empty.
A ``pendingSessionAgentEffects`` key is ignored like any unknown key.

Runs without a terminal are gone (#2464, 2026-12-25): ``retired_runs`` reads what
an older document says about them as terminals whose program ended.

``UNCONFIRMED_END`` marks, in the resource record of a stopped terminal launch,
that its program ended by itself and no daemon ran on long enough afterwards to
call that final.  It stands beside the status and is written with it.  Records of
older versions have no mark, and older versions ignore it: such a stop is final.

A connector resume stages the exact confirmed stop and its attempt on the
resource until successful launch or rollback. The inverse stages its own
attempt until the runtime acknowledges shutdown. The receipt alone cannot
distinguish these cases from other starts and removals.
"""

from __future__ import annotations
from mobe.kernel import LifecycleMutationRequest
from mobe.kernel import MutationProvenance
from dataclasses import replace
import uuid

import logging
from dataclasses import dataclass
from typing import Any, Self
from mobe.core.runtime.ports import (
    StoredLifecycleReceipt,
    StoredLifecycleResource,
)
from mobe.kernel import DesiredStateError, HarnessLaunchSpec  # canonical defs (MP-1)
from .services import ServiceConnection, ServiceRegistry
from .bindings import codec as binding_codec
from .bindings.models import Binding, Operation, Cleanup
from .retired_runs import ended_terminals


from mobe.core.runtime.ports import AdapterSpec, split_legacy_launch_rows
from mobe.kernel import DECLARED_HARNESSES, MEMBER_HARNESSES
from mobe.kernel import MemberLaunchKey

SCHEMA_VERSION = 3

UNCONFIRMED_END = "unconfirmedEnd"
CONNECTOR_STOP_ATTEMPT = "connectorStopAttempt"


SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3, 4)


ROLLBACK_GUARD_PROVIDER = "__mobe_desired_state_schema_v1__"


_HARNESSES = DECLARED_HARNESSES


_LOGGER = logging.getLogger("mobe.core.runtime.agent.desired_state")


@dataclass(frozen=True, slots=True)
class ZenohEndpoints:
    """Explicit Zenoh listen/connect endpoints that survive daemon restarts.

    Scouting is deliberately disabled in the transport layer, so two hosts
    only meet when at least one side listens and the other connects to an
    explicit TCP/QUIC/UDP endpoint.  Storing them in desired state is the
    persistent path; environment variables remain the per-launch override.
    """

    listen: tuple[str, ...] = ()
    connect: tuple[str, ...] = ()

    @classmethod
    def from_json(cls, value: object, label: str) -> Self:
        record = _record(value, f"desired state {label}")
        return cls(
            listen=_endpoint_list(record.get("listen"), f"{label}.listen"),
            connect=_endpoint_list(record.get("connect"), f"{label}.connect"),
        )

    def to_json(self) -> dict[str, object]:
        return {
            "listen": list(self.listen),
            "connect": list(self.connect),
        }


@dataclass(frozen=True, slots=True)
class DesiredState:
    """Per-machine reconciliation target for one daemon.

    Adapter bindings live only in agent cell documents (I6-4).  The retired
    ``channelPins`` key of older documents is neither read nor written back
    (F1b); like any unknown key it is ignored.
    """

    schema_version: int = SCHEMA_VERSION
    as_mailbox: bool = False
    harnesses: tuple[HarnessLaunchSpec, ...] = ()
    adapters: tuple[AdapterSpec, ...] = ()
    lifecycle_resources: tuple[StoredLifecycleResource, ...] = ()
    lifecycle_receipts: tuple[StoredLifecycleReceipt, ...] = ()
    deprecated_shared_channels: tuple[str, ...] = ()
    zenoh: ZenohEndpoints = ZenohEndpoints()
    service_connections: tuple[ServiceConnection, ...] = ()
    service_registry: ServiceRegistry | None = None
    model_bindings: tuple[Binding, ...] = ()
    model_binding_operations: tuple[Operation, ...] = ()
    model_agent_lifecycle: tuple[Cleanup, ...] = ()

    def __post_init__(self) -> None:
        if any(spec.harness not in MEMBER_HARNESSES for spec in self.harnesses):
            raise DesiredStateError("desired harnesses must contain declared worker kinds only")
        if any(not isinstance(spec, AdapterSpec) for spec in self.adapters):
            raise DesiredStateError("desired adapters must contain AdapterSpec records")

    def connector_rollback_source(self, request) -> StoredLifecycleResource:
        """Check the original resource before terminal I/O and at the mutation."""
        command = request.payload
        stopped = command.restore_stopped
        key = MemberLaunchKey(command.member or command.name, "external")
        current = _harness_map(self).get(key)
        resource = _resource_map(self).get(("harness", f"harness:external:{key.member}"))
        if (not stopped or stopped.status != "stopped" or stopped.harness != "external"
                or stopped.name != command.name or (stopped.member or stopped.name) != key.member
                or (current is not None and current.name != command.name) or resource is None):
            raise StoppedHarnessSuperseded("The connector no longer belongs to this member.")
        if current in (None, stopped) or command.terminal_absent:
            operation, _, ordinal = (command.expected_launch_attempt or "").rpartition(":forward:")
            if (not ordinal.isdecimal() or not operation or operation != request.operation_id
                    or request.attempt_token != f"{operation}:compensation:{ordinal}"):
                raise StoppedHarnessSuperseded("The connector rollback belongs to another attempt.")
        if current is None:
            current = replace(stopped, status="running")
        if current == stopped:
            attempt = command.expected_launch_attempt if resource.active else request.attempt_token
            if (not attempt or not command.expected_launch_attempt
                    or resource.resource_token != request.expected_resource_token
                    or resource.payload != {**stopped.to_json(), CONNECTOR_STOP_ATTEMPT: attempt}
                    or harness_receipt_in_flight(self, resource)):
                raise StoppedHarnessSuperseded("The pending connector stop changed.")
            return replace(resource, active=True)
        _check_connector_source(self, resource, current, stopped.connector_version,
                                status="running", expected=request.expected_resource_token)
        return resource

    def connector_stop_pending(self, name: str) -> bool:
        return any(r.domain == "harness" and r.resource_key == f"harness:external:{name}"
                   and CONNECTOR_STOP_ATTEMPT in r.payload for r in self.lifecycle_resources)

    def confirmed_connector_stop(self, stopped, token, forward, inverse, *, running=None, first=False) -> Self | None:
        """Build a candidate for compare-and-save, contingent on checking hc at this version."""
        key = f"harness:external:{stopped.member or stopped.name}"
        resource = _resource_map(self).get(("harness", key))
        if (stopped.status != "stopped" or stopped.harness != "external" or not token
                or resource is None or resource.resource_token != token
                or any(r.domain == "harness" and r.resource_key == key and not r.completed
                       for r in self.lifecycle_receipts)):
            return None
        state = self
        if running is not None:
            if (running not in self.harnesses or running.harness != "external" or running.name != stopped.name
                    or (running.member or running.name) != (stopped.member or stopped.name)
                    or running.status != "running" or running.connector_version != stopped.connector_version
                    or not resource.active or resource.payload != running.to_json()):
                return None
            state = replace(self, harnesses=tuple(stopped if r == running else r for r in self.harnesses))
        elif first and not any((r.member or r.name) == (stopped.member or stopped.name) for r in self.harnesses):
            if not resource.active or resource.payload != replace(stopped, status="running").to_json():
                return None
            return _with_external_resource(state, "harness", key, False, {})
        elif (stopped not in self.harnesses
              or resource.payload != {**stopped.to_json(), CONNECTOR_STOP_ATTEMPT: forward if resource.active else inverse}):
            return None
        return _with_external_resource(state, "harness", key, True, stopped.to_json())

    def provisional_connector(self, receipt: StoredLifecycleReceipt) -> bool:
        return (receipt.domain == "harness" and receipt.resource_key.startswith("harness:external:")
                and self.connector_stop_pending(receipt.resource_key.removeprefix("harness:external:")))

    def attested_receipts(self):
        """A staged connector removal without a stop result cannot attest an inverse."""
        for receipt in self.lifecycle_receipts:
            if (not receipt.completed and not receipt.provenance.created_by_operation
                    and self.provisional_connector(receipt)):
                continue
            yield receipt

    def harnesses_to_stop(self) -> tuple[HarnessLaunchSpec, ...]:
        """Include launched handover candidates that have not yet earned recovery."""
        rows = {MemberLaunchKey(row.member or row.name, row.harness): row for row in self.harnesses}
        for resource in self.lifecycle_resources:
            if resource.domain == 'harness' and resource.active and resource.payload.get('handoverAttempt'):
                candidate = HarnessLaunchSpec.from_json(resource.payload, 'handover.harness')
                rows[MemberLaunchKey(candidate.member or candidate.name, candidate.harness)] = candidate
        return tuple(rows.values())

    def expire_staged_handovers(self) -> Self:
        staged = [resource for resource in self.lifecycle_resources
                  if resource.domain == "harness" and "handoverAttempt" in resource.payload]
        if not staged:
            return self
        rows = {f"harness:{row.harness}:{row.member or row.name}": row for row in self.harnesses}
        resources = _resource_map(self)
        for resource in staged:
            row = rows.get(resource.resource_key)
            resources[("harness", resource.resource_key)] = replace(
                resource, active=resource.active and row is not None,
                payload={} if row is None else row.to_json(),
            )
        return replace(self, lifecycle_resources=tuple(resources[key] for key in sorted(resources)))

    def with_unconfirmed_ends_running(self) -> Self:
        """Take back each "stopped" whose program ended by itself and that no daemon confirmed since."""
        state = self
        rows = {f"harness:{row.harness}:{row.member or row.name}": row for row in self.harnesses}
        for resource in self.lifecycle_resources:
            row = rows.get(resource.resource_key)
            if (resource.domain != "harness" or not resource.active or row is None or row.status != "stopped"
                    or resource.payload.get(UNCONFIRMED_END) is not True):
                continue
            running = replace(row, status="running")
            state = _with_external_resource(
                replace(state, harnesses=tuple(running if item is row else item for item in state.harnesses)),
                "harness", resource.resource_key, True, running.to_json(),
            )
        return state

    def confirmed_member_handover(
        self, name: str, member: str, harness: str, attempt_token: str,
        resource_token: str, sources: tuple[tuple[str, str | None], ...],
    ) -> Self | None:
        resources = _resource_map(self)
        target_key = ("harness", f"harness:{harness}:{member}")
        target = resources.get(target_key)
        if (target is None or not target.active or target.resource_token != resource_token
                or target.payload.get("handoverAttempt") != attempt_token):
            return None
        winner = HarnessLaunchSpec.from_json(target.payload, "handover.harness")
        if (winner.name, winner.member or winner.name, winner.harness) != (name, member, harness):
            return None
        rows = {MemberLaunchKey(row.member or row.name, row.harness): row for row in self.harnesses}
        observed = dict(sources)
        for key, row in rows.items():
            if key.member != member or key.harness == harness or row.name != name:
                continue
            resource_key = ("harness", f"harness:{key.harness}:{member}")
            resource = resources.get(resource_key)
            token = resource.resource_token if resource is not None else None
            if key.harness not in observed or token != observed[key.harness]:
                return None
            stopped = replace(row, status="stopped")
            rows[key] = stopped
            if resource is not None:
                resources[resource_key] = replace(resource, payload=stopped.to_json())
        rows[MemberLaunchKey(member, harness)] = winner
        resources[target_key] = replace(target, payload=winner.to_json())
        return replace(self, harnesses=tuple(rows[key] for key in sorted(rows)),
                       lifecycle_resources=tuple(resources[key] for key in sorted(resources)))

    @classmethod
    def from_json(cls, value: object) -> Self:
        record = ended_terminals(_record(value, "desired state"))
        version = record.get("schemaVersion")
        if type(version) is not int or version not in SUPPORTED_SCHEMA_VERSIONS:
            raise DesiredStateError(
                f"unsupported desired-state schema version {version!r}"
            )
        harnesses = record.get("providers")
        sessions = record.get("interactiveSessions")
        if not isinstance(harnesses, list) or not isinstance(sessions, list):
            raise DesiredStateError(
                "desired-state schema v1 requires providers and interactiveSessions arrays"
            )
        as_mailbox = record.get("asMailbox", False)
        if not isinstance(as_mailbox, bool):
            raise DesiredStateError("desired state asMailbox must be a boolean")
        raw_adapters = record.get("adapters", [])
        if not isinstance(raw_adapters, list):
            raise DesiredStateError("desired state adapters must be an array")
        if version < SCHEMA_VERSION:
            harnesses, migrated = split_legacy_launch_rows(harnesses)
            raw_adapters = [*raw_adapters, *migrated]
        parsed_adapters = tuple(AdapterSpec.from_json(item) for item in raw_adapters)
        if len({item.name for item in parsed_adapters}) != len(parsed_adapters):
            raise DesiredStateError("desired state contains duplicate adapters")
        parsed_harnesses = tuple(
            HarnessLaunchSpec.from_json(item, f"providers[{index}]")
            for index, item in enumerate(harnesses)
        )
        if version < 4 and any(item.model_binding is not None for item in parsed_harnesses):
            raise DesiredStateError("model binding launch references require schema 4")
        harness_keys = [
            MemberLaunchKey(item.member or item.name, item.harness)
            for item in parsed_harnesses
        ]
        if len(set(harness_keys)) != len(harness_keys):
            raise DesiredStateError(
                "desired state contains duplicate managed harnesses"
            )
        raw_resources = record.get("lifecycleResources", [])
        raw_receipts = record.get("lifecycleReceipts", [])
        if not isinstance(raw_resources, list) or not isinstance(raw_receipts, list):
            raise DesiredStateError(
                "desired state lifecycleResources/lifecycleReceipts must be arrays"
            )
        lifecycle_resources = tuple(
            StoredLifecycleResource.from_json(item) for item in raw_resources
        )
        lifecycle_receipts = tuple(
            StoredLifecycleReceipt.from_json(item) for item in raw_receipts
        )
        resource_ids = [
            (item.domain, item.resource_key) for item in lifecycle_resources
        ]
        receipt_ids = [
            (item.domain, item.attempt_token) for item in lifecycle_receipts
        ]
        if len(set(resource_ids)) != len(resource_ids):
            raise DesiredStateError("desired state contains duplicate lifecycle resources")
        if len(set(receipt_ids)) != len(receipt_ids):
            raise DesiredStateError("desired state contains duplicate lifecycle receipts")
        # "legacyConversationPins" (TS-era conversation pins) is retired: the
        # Python side never had a writer, production carried an empty map, and
        # nothing reads it.  A file that still contains the key parses fine --
        # unknown keys are ignored -- and the key is simply not written back.
        deprecated_channels = record.get("deprecatedSharedChannels", [])
        if not isinstance(deprecated_channels, list) or any(
            not isinstance(item, str) or not item for item in deprecated_channels
        ):
            raise DesiredStateError(
                "desired state deprecatedSharedChannels must be an array of non-empty strings"
            )
        if len(set(deprecated_channels)) != len(deprecated_channels):
            raise DesiredStateError(
                "desired state contains duplicate deprecated shared channels"
            )
        raw_zenoh = record.get("zenoh")
        zenoh = (
            ZenohEndpoints()
            if raw_zenoh is None
            else ZenohEndpoints.from_json(raw_zenoh, "zenoh")
        )
        raw_connections = record.get("serviceConnections", [])
        if not isinstance(raw_connections, list):
            raise DesiredStateError("desired state serviceConnections must be an array")
        service_connections = tuple(
            ServiceConnection.from_json(item, f"serviceConnections[{index}]")
            for index, item in enumerate(raw_connections)
        )
        if len({item.name for item in service_connections}) != len(service_connections):
            raise DesiredStateError("desired state contains duplicate service connections")
        raw_registry = record.get("serviceRegistry")
        service_registry = None if raw_registry is None else ServiceRegistry.from_json(raw_registry)
        bindings, operations, cleanup = binding_codec.parse(record)
        return cls(
            schema_version=max(version, SCHEMA_VERSION),
            as_mailbox=as_mailbox,
            harnesses=parsed_harnesses,
            adapters=parsed_adapters,
            lifecycle_resources=lifecycle_resources,
            lifecycle_receipts=lifecycle_receipts,
            deprecated_shared_channels=tuple(sorted(deprecated_channels)),
            zenoh=zenoh,
            service_connections=service_connections,
            service_registry=service_registry,
            model_bindings=bindings,
            model_binding_operations=operations,
            model_agent_lifecycle=cleanup,
        )

    def to_json(self) -> dict[str, object]:
        if self.schema_version < 4 and (self.model_bindings or self.model_binding_operations or self.model_agent_lifecycle or any(item.model_binding is not None for item in self.harnesses)):
            raise DesiredStateError("model bindings require schema 4")
        return {
            "schemaVersion": max(self.schema_version, SCHEMA_VERSION),
            **(binding_codec.project(self.model_bindings, self.model_binding_operations, self.model_agent_lifecycle) if self.schema_version == 4 else {}),
            "asMailbox": self.as_mailbox,
            "providers": [item.to_json() for item in self.harnesses],
            "adapters": [item.to_json() for item in self.adapters],
            "interactiveSessions": [],
            **(
                {
                    "lifecycleResources": [
                        item.to_json() for item in self.lifecycle_resources
                    ]
                }
                if self.lifecycle_resources
                else {}
            ),
            **(
                {
                    "lifecycleReceipts": [
                        item.to_json() for item in self.lifecycle_receipts
                    ]
                }
                if self.lifecycle_receipts
                else {}
            ),
            "deprecatedSharedChannels": list(self.deprecated_shared_channels),
            "zenoh": self.zenoh.to_json(),
            **(
                {"serviceConnections": [item.to_json() for item in self.service_connections]}
                if self.service_connections else {}
            ),
            **(
                {"serviceRegistry": self.service_registry.to_json()}
                if self.service_registry is not None else {}
            ),
        }


def _record(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise DesiredStateError(f"{label} must be an object")
    return value


def _string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise DesiredStateError(f"{label} must be a non-empty string")
    return value


def _endpoint_list(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item for item in value
    ):
        raise DesiredStateError(f"{label} must be an array of non-empty strings")
    if len(set(value)) != len(value):
        raise DesiredStateError(f"{label} contains duplicate endpoints")
    return tuple(value)


def _harness_map(state: DesiredState) -> dict[MemberLaunchKey, HarnessLaunchSpec]:
    return {MemberLaunchKey(row.member or row.name, row.harness): row for row in state.harnesses}


def _resource_map(
    state: DesiredState,
) -> dict[tuple[str, str], StoredLifecycleResource]:
    return {
        (item.domain, item.resource_key): item for item in state.lifecycle_resources
    }

class HarnessMemberOwnerConflict(DesiredStateError):
    """The existing member/harness slot belongs to a different Agent."""


class StoppedHarnessSuperseded(DesiredStateError):
    """The stopped member intent or its resume was superseded."""


def check_harness_member_owner(state: DesiredState, key: MemberLaunchKey, name: str) -> None:
    resource_key = f"harness:{key.harness}:{key.member}"
    occupied = any(
        item.harness == key.harness and (item.member or item.name) == key.member and item.name != name
        for item in state.harnesses
    )
    if not occupied:
        resource = _resource_map(state).get(("harness", resource_key))
        occupied = (
            resource is not None and resource.payload.get("name") not in (None, name)
            and harness_receipt_in_flight(state, resource)
        )
    if occupied:
        raise HarnessMemberOwnerConflict("The harness member is occupied by another Agent.")


def harness_receipt_in_flight(state: DesiredState, resource: StoredLifecycleResource) -> bool:
    if resource.active and resource.payload.get("handoverAttempt"):
        return True
    return any(
        item.domain == "harness" and item.resource_key == resource.resource_key
        and item.provenance.resource_token == resource.resource_token and not item.completed
        for item in state.lifecycle_receipts
    )


def _check_connector_source(
    state: DesiredState, resource: StoredLifecycleResource | None, current: HarnessLaunchSpec | None,
    version: str | None, *, status: str, expected: str | None,
) -> None:
    """Check the stop being resumed or the launch being compensated before any reconciliation."""
    if (current is None or current.status != status or current.connector_version != version
            or resource is None or not resource.active or resource.payload != current.to_json()
            or expected != (resource.resource_token if status == "running" else None)
            or harness_receipt_in_flight(state, resource)):
        raise StoppedHarnessSuperseded("The connector launch changed before the operation.")


def _stage_connector_stop(
    resource: StoredLifecycleResource, stopped: HarnessLaunchSpec, attempt: str,
) -> StoredLifecycleResource:
    """Do not confuse a pending resume or its inverse with an ordinary removal."""
    return replace(resource, payload={**stopped.to_json(), CONNECTOR_STOP_ATTEMPT: attempt})


def _retained_connector_stop(
    state: DesiredState, receipt: StoredLifecycleReceipt, resource: StoredLifecycleResource | None,
    *, compensated: bool,
) -> StoredLifecycleResource | None:
    """Only a failed start or its completed inverse can hand the exact stop back."""
    owner = receipt.provenance
    if (receipt.completed or not owner.changed or resource is None
            or resource.resource_token != owner.resource_token
            or resource.payload.get(CONNECTOR_STOP_ATTEMPT) != receipt.attempt_token):
        return None
    if compensated:
        if owner.created_by_operation or resource.active or receipt.expected_resource_token != owner.resource_token:
            return None
    elif not owner.created_by_operation or not resource.active or receipt.expected_resource_token is not None:
        return None
    if any(item.domain == "harness" and item.resource_key == receipt.resource_key
           and not item.completed and item is not receipt for item in state.lifecycle_receipts):
        return None
    for row in state.harnesses:
        if (row.harness == "external" and row.status == "stopped"
                and receipt.resource_key == f"harness:external:{row.member or row.name}"
                and resource.payload == {**row.to_json(), CONNECTOR_STOP_ATTEMPT: receipt.attempt_token}):
            return _reconcile_resource(None, "harness", receipt.resource_key, True, row.to_json())
    return None


def _with_external_resource(
    state: DesiredState,
    domain: str,
    key: str,
    active: bool,
    payload: dict[str, object],
) -> DesiredState:
    resources = _resource_map(state)
    resources[(domain, key)] = _reconcile_resource(
        resources.get((domain, key)), domain, key, active, payload
    )
    return replace(
        state,
        lifecycle_resources=tuple(resources[item] for item in sorted(resources)),
    )

def _with_changed_launch(state: DesiredState, spec: HarnessLaunchSpec) -> DesiredState:
    """Record the changed saved launch *spec*.

    An end that is not final yet keeps its mark, and its token too: the clock
    that makes the end final knows it by that token.
    """
    key = f"harness:{spec.harness}:{spec.member or spec.name}"
    payload = spec.to_json()
    ended = _resource_map(state).get(("harness", key))
    if spec.status != "stopped" or ended is None or not ended.active or UNCONFIRMED_END not in ended.payload:
        return _with_external_resource(state, "harness", key, True, payload)
    marked = replace(ended, payload={**payload, UNCONFIRMED_END: ended.payload[UNCONFIRMED_END]})
    return replace(state, lifecycle_resources=tuple(
        marked if item is ended else item for item in state.lifecycle_resources))


def _reconcile_resource(
    resource: StoredLifecycleResource | None,
    domain: str,
    key: str,
    active: bool,
    payload: dict[str, object],
) -> StoredLifecycleResource:
    """Fence mutations performed through a non-lifecycle domain command."""

    if resource is not None and resource.active == active and (
        not active or resource.payload == payload
    ):
        return resource
    return StoredLifecycleResource(domain, key, uuid.uuid4().hex, active, payload)

def _apply_create_resource(
    resource: StoredLifecycleResource,
    expected: str | None,
    payload: dict[str, object],
) -> tuple[bool, bool, StoredLifecycleResource]:
    if expected is None:
        if resource.active:
            return False, False, resource
        created = replace(
            resource,
            resource_token=uuid.uuid4().hex,
            active=True,
            payload=payload,
        )
        return True, True, created
    if resource.active or resource.resource_token != expected:
        return False, False, resource
    restored = replace(resource, active=True, payload=resource.payload or payload)
    return True, True, restored

def _apply_delete_resource(
    resource: StoredLifecycleResource,
    expected: str | None,
    payload: dict[str, object],
) -> tuple[bool, bool, StoredLifecycleResource]:
    if not resource.active:
        return False, False, resource
    if expected is not None and resource.resource_token != expected:
        return False, False, resource
    deleted = replace(resource, active=False, payload=payload or resource.payload)
    return True, True, deleted

def _stored_receipt(
    state: DesiredState,
    domain: str,
    request: LifecycleMutationRequest,
    resource_key: str,
) -> StoredLifecycleReceipt | None:
    receipt = next(
        (
            item
            for item in state.lifecycle_receipts
            if item.domain == domain and item.attempt_token == request.attempt_token
        ),
        None,
    )
    if receipt is None:
        return None
    if (
        receipt.operation_id != request.operation_id
        or receipt.resource_key != resource_key
        or receipt.expected_resource_token != request.expected_resource_token
        or receipt.expected_entity_token != request.expected_entity_token
    ):
        raise ValueError("lifecycle attempt token was reused")
    return receipt

def _receipt_by_attempt(
    state: DesiredState, domain: str, attempt_token: str
) -> StoredLifecycleReceipt | None:
    return next(
        (
            item
            for item in state.lifecycle_receipts
            if item.domain == domain and item.attempt_token == attempt_token
        ),
        None,
    )

def _new_stored_receipt(
    domain: str,
    request: LifecycleMutationRequest,
    resource_key: str,
    provenance: MutationProvenance,
    *,
    completed: bool = True,
    generation: int | None = None,
    version: int | None = None,
) -> StoredLifecycleReceipt:
    return StoredLifecycleReceipt(
        domain=domain,
        attempt_token=request.attempt_token,
        operation_id=request.operation_id,
        resource_key=resource_key,
        expected_resource_token=request.expected_resource_token,
        expected_entity_token=request.expected_entity_token,
        provenance=provenance,
        completed=completed,
        correlation_id=request.correlation_id,
        generation=generation,
        version=version,
    )
