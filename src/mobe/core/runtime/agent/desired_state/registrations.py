"""DesiredStateStore registration cluster: adapters, harness session refs, mailbox role and Zenoh endpoints.

S9 layer F3 (2026-12-09) deleted ``sessions.py`` with the interactive session
claims and pending session-agent effects; the registrations that lived beside
them moved here unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from mobe.kernel import DesiredStateError, HarnessLaunchSpec
from mobe.core.runtime.ports import AdapterSpec, DEFAULT_ADAPTER_PROVIDER
from mobe.core.runtime.agent.desired_state.documents import (
    UNCONFIRMED_END,
    DesiredState,
    MemberLaunchKey,
    StoredLifecycleResource,
    ZenohEndpoints,
    _resource_map,
    _with_external_resource,
    harness_receipt_in_flight,
)


@dataclass(frozen=True, slots=True)
class ReplacedHarness:
    """The row's new resource token, and the resource record the write replaced, if there was one."""

    resource_token: str | None
    previous: StoredLifecycleResource | None


class _DesiredStateRegistrationsMixin:
    """DesiredStateStore cluster; the composing class owns the state."""

    def replace_harness_if_unchanged(
        self,
        expected: HarnessLaunchSpec,
        resource_token: str | None,
        replacement: HarnessLaunchSpec,
        restore: ReplacedHarness | None = None,
    ) -> ReplacedHarness | None:
        """Write ``replacement`` over the row, status included, only while nothing moved it.

        ``None``, and nothing written, when the row or its resource token differs from what the caller read, or an
        operation on it is under way. A stop followed by a start can leave an equal row, so the token counts too.
        ``None`` expects a row with no active resource record, and then any unfinished operation on the member's
        key counts. ``restore`` is the write being undone: its resource record comes back as it was, with its token,
        and where there was none, none is left.
        """

        with self._lock:
            state = self.load()
            harnesses = {MemberLaunchKey(item.member or item.name, item.harness): item for item in state.harnesses}
            key = MemberLaunchKey(expected.member or expected.name, expected.harness)
            resource_id = ("harness", f"harness:{key.harness}:{key.member}")
            resource = _resource_map(state).get(resource_id)
            active = resource if resource is not None and resource.active else None
            if active is not None:
                busy = harness_receipt_in_flight(state, active)
            else:
                busy = any(item.domain == "harness" and item.resource_key == resource_id[1] and not item.completed
                           for item in state.lifecycle_receipts)
            if (harnesses.get(key) != expected or busy
                    or (None if active is None else active.resource_token) != resource_token):
                return None
            harnesses[key] = replacement
            updated = replace(state, harnesses=tuple(harnesses[item] for item in sorted(harnesses)))
            if restore is None:
                updated = _with_external_resource(updated, *resource_id, True, replacement.to_json())
            else:
                resources = dict(_resource_map(updated))
                if restore.previous is None:
                    resources.pop(resource_id, None)
                else:
                    resources[resource_id] = restore.previous
                updated = replace(updated, lifecycle_resources=tuple(resources[item] for item in sorted(resources)))
            self.save(updated)
            after = _resource_map(updated).get(resource_id)
            return ReplacedHarness(None if after is None else after.resource_token, resource)

    def confirm_terminal_end(self, resource_token: str) -> bool:
        """Make the stored end of one terminal program final; a launch since then has another token."""

        with self._lock:
            state = self.load()
            marked = next((item for item in state.lifecycle_resources
                           if item.resource_token == resource_token and UNCONFIRMED_END in item.payload), None)
            if marked is None:
                return False
            payload = {key: value for key, value in marked.payload.items() if key != UNCONFIRMED_END}
            self.save(replace(state, lifecycle_resources=tuple(
                replace(item, payload=payload) if item is marked else item for item in state.lifecycle_resources)))
            return True

    def set_adapter(self, name: str, active: bool) -> DesiredState:
        with self._lock:
            state = self.load()
            adapters = {item.name: item for item in state.adapters}
            if active:
                adapters.setdefault(name, AdapterSpec(DEFAULT_ADAPTER_PROVIDER, name))
            else:
                adapters.pop(name, None)
            updated = replace(state, adapters=tuple(adapters.values()))
            self.save(updated)
            return updated

    def remove_adapter_registration(
        self,
        name: str,
        *,
        expected_spec: AdapterSpec | None,
    ) -> DesiredState:
        """Remove one adapter's desired rows behind an exact compare fence."""

        with self._lock:
            state = self.load()
            current_spec = next((item for item in state.adapters if item.name == name), None)
            if current_spec != expected_spec:
                raise DesiredStateError(
                    f"adapter {name!r} registry changed during removal"
                )
            adapters = tuple(item for item in state.adapters if item.name != name)
            if adapters == state.adapters:
                return state
            updated = replace(state, adapters=adapters)
            self.save(updated)
            return updated

    def restore_adapter_registration(
        self,
        name: str,
        *,
        spec: AdapterSpec | None,
    ) -> DesiredState:
        """Rollback one removal without overwriting a concurrent replacement."""

        with self._lock:
            state = self.load()
            current_spec = next((item for item in state.adapters if item.name == name), None)
            if current_spec == spec:
                return state
            if current_spec is not None:
                raise DesiredStateError(
                    f"adapter {name!r} registry replacement blocks rollback"
                )
            adapters = list(state.adapters)
            if spec is not None:
                if spec.name != name:
                    raise DesiredStateError("adapter registration name mismatch")
                adapters.append(spec)
            updated = replace(
                state,
                adapters=tuple(sorted(adapters, key=lambda item: item.name)),
            )
            self.save(updated)
            return updated

    def sync_harness_session_refs(
        self, refs: Mapping[tuple[str, str, str], str]
    ) -> DesiredState:
        """Persist runtime-learned session refs, touching nothing else.

        Managed harnesses learn their native session/thread id only once the
        connector is up (a Codex thread id after ``thread/start``, a pi
        session id minted at launch, a Claude session id after connect).
        Writing the ref back is what lets a daemon restart resume the
        conversation instead of cold-starting every worker.

        This is deliberately NOT ``upsert_harness``: it rewrites only the
        ``sessionRef`` key of harnesses still present in desired state, so a
        concurrent operator edit (args/cwd via ``agent.start``, which
        replaces the whole spec and thereby clears the ref) can never be
        clobbered by a stale runtime observation.  Harnesses absent from
        desired state are ignored -- a removed worker keeps no residue.
        """

        with self._lock:
            state = self.load()
            changed = False
            harnesses: list[HarnessLaunchSpec] = []
            for spec in state.harnesses:
                ref = refs.get((spec.harness, spec.name, spec.member or spec.name))
                if spec.status != "stopped" and ref is not None and ref != spec.session_ref:
                    spec = replace(spec, session_ref=ref)
                    changed = True
                harnesses.append(spec)
            if not changed:
                return state
            updated = replace(state, harnesses=tuple(harnesses))
            self.save(updated)
            return updated

    def set_mailbox_role(self, enabled: bool) -> DesiredState:
        with self._lock:
            state = self.load()
            updated = replace(state, as_mailbox=enabled)
            self.save(updated)
            return updated

    def update_zenoh_endpoints(
        self,
        *,
        listen: tuple[str, ...] | None = None,
        connect: tuple[str, ...] | None = None,
    ) -> DesiredState:
        """Persist explicit Zenoh endpoints; None leaves that side unchanged.

        Pass an empty tuple to clear one side, for example after tearing down
        a two-machine mesh or to fall back to per-launch environment
        overrides only.
        """

        with self._lock:
            state = self.load()
            updated = replace(
                state,
                zenoh=ZenohEndpoints(
                    listen=state.zenoh.listen if listen is None else listen,
                    connect=state.zenoh.connect if connect is None else connect,
                ),
            )
            self.save(updated)
            return updated
