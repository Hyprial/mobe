"""The per-request worker-status snapshot and local presence projection."""

from __future__ import annotations

from __future__ import annotations
import contextlib
import time
from mobe.core.edge.adapters.platform.spec import is_adapter_provider
from mobe.core.runtime.ports.interface import same_model_choice
from mobe.core.app.lifecycle.program_check import saved_program_gone_text, settings_refused_text
from collections import defaultdict
from collections.abc import Iterator
from mobe.core.runtime.harness.capabilities import worker_spec
from mobe.core.app.application.model_binding.facts import StartupModels
from mobe.core.app.lifecycle.primitives import session_ref_for
from typing import TYPE_CHECKING
from mobe.core.app.application.messaging.status.restarts import previous_program_text, refused_restart
from mobe.core.runtime.agent.desired_state  import (
    DesiredState,
)
from mobe.kernel import HarnessLaunchSpec, ipc_errors
if TYPE_CHECKING:
    pass



class _WorkerStatusSnapshot:
    """One request's shared view of managed-worker state (ps / agent.list / agent.get).

    The ps storm this replaces: every agent verdict paid one supervisor
    ``status()`` round trip of its own, and ``_canonical_harness_uri``'s
    fallback paid one desired-state load per connector per verdict — N agents
    × M connectors of full loads for a single ps.  Building the two lookup
    tables once per request collapses both to constants, and every row in the
    response then reads the same tables, so one ps is internally consistent
    by construction.  That row consistency is an intentional semantics
    choice, not a side effect of the fix.
    """

    def __init__(
        self,
        *,
        statuses: tuple[dict[str, object], ...],
        running_by_actor: dict[str, bool],
        session_ref_by_actor: dict[str, str | None],
        desired: "DesiredState | None" = None,
        run_states: dict | None = None,
        start_failures: dict | None = None,
    ) -> None:
        self.statuses = statuses
        self.running_by_actor = running_by_actor
        self.session_ref_by_actor = session_ref_by_actor
        # The one desired-state load this request paid (card 259 P1 meets
        # the request snapshot): _actor_status_snapshot reuses it instead of
        # loading a second time.  None when the store had nothing to give.
        self.desired = desired
        self.run_states = run_states or {}
        self.start_failures = start_failures or {}
        self.start_models = StartupModels(desired) if self.start_failures and desired is not None else None


class _WorkerSnapshotMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    @contextlib.contextmanager
    def _worker_status_snapshot(self) -> Iterator[_WorkerStatusSnapshot]:
        """Install one shared worker-status snapshot for the calling request.

        The liveness ``worker_running`` callback is injected once at
        construction time, so a per-request snapshot cannot be threaded
        through it as an argument — it is swapped behind this handle instead.
        The handle is a thread-local because IPC clients each serve on their
        own thread: one request's tables never leak into a concurrent
        request's verdicts.
        """

        snapshot = self._build_worker_status_snapshot()
        previous = self._current_worker_snapshot()
        self._worker_snapshot_local.current = snapshot
        try:
            yield snapshot
        finally:
            self._worker_snapshot_local.current = previous

    def _cell_run_state_rows(self, *, completed_stops=None):
        domains = getattr(self, "_agent_session_domains", None)
        if domains is None:
            return {}
        actor_registry = getattr(self, "_cell_actor_registry", None)
        return domains.cells.run_states({}, {},
                                        now_ms=time.time_ns() // 1_000_000,
                                        monotonic_ms=time.monotonic_ns() // 1_000_000,
                                        cell_actors=actor_registry, completed_stops=completed_stops)

    def _cell_run_state_field(self, actor):
        snapshot = self._current_worker_snapshot()
        rows = snapshot.run_states if snapshot is not None else self._cell_run_state_rows()
        return {"runState": rows[actor]} if actor in rows else {}

    def _row_member(self, agent) -> str:
        """The member whose refused start the Agent row shows: the entry of its cell, else the Agent's own."""

        entry = self._harness_entry_member(agent)
        return agent.actor if entry in (None, agent.uri) else entry

    def _member_start_failure(self, agent, snapshot, failures):
        """That member's refused start and the stored settings to hold it against; never another member's."""

        member = self._row_member(agent)
        if member == agent.actor:
            return failures.get(agent.uri), None
        desired = snapshot.desired or self.desired_state.load()
        stored = next((spec for spec in desired.harnesses
                       if spec.name == agent.actor and spec.member == member), None)
        return failures.get(self._agent_address(f"{agent.actor}@{member}", agent.owner)), stored

    def _startup_failure_field(self, agent):
        """A refused start first; else the newest of a failed start, a refused restart and a refused restore."""
        cached = getattr(self, "_refused_starts", {})
        token, refusal = cached.get((agent.actor, self._row_member(agent)), (None, None)) if cached else (None, None)
        if refusal is not None and token == agent.entity_token:
            return {"startupFailure": dict(refusal)}
        failed = _WorkerSnapshotMixin._failed_start_field(self, agent)
        snapshot = self._current_worker_snapshot()
        again = refused_restart(self, agent, snapshot)
        if again is not None and (not failed or failed["startupFailure"]["failedAtMs"] <= again["failedAtMs"]):
            failed = {"startupFailure": dict(again)}
        if not self.__dict__.get("_not_restored") or snapshot is None or snapshot.desired is None:
            return failed
        from mobe.core.app.terminals.members import not_restored_failure

        refused = not_restored_failure(self, agent.actor, snapshot.desired, snapshot.running_by_actor)
        if refused is None or failed and failed["startupFailure"]["failedAtMs"] > refused["failedAtMs"]:
            return failed
        return {"startupFailure": refused}

    def _failed_start_field(self, agent):
        snapshot = self._current_worker_snapshot()
        if snapshot is None:
            return {}
        failures = getattr(snapshot, "start_failures", {})
        if not failures:
            return {}
        row, stored = self._member_start_failure(agent, snapshot, failures)
        if row is None:
            return {}
        operation, error, failed_at = row
        target = operation.target
        cwd, harness = ((agent.cwd, agent.preferred_harness or agent.last_harness) if stored is None
                        else (stored.cwd, stored.harness))
        if (operation.observed_entity_token != agent.entity_token
                or (target.harness.cwd, target.harness.harness) != (cwd, harness)
                or snapshot.start_models is None
                or not snapshot.start_models.matches(self, agent, target.harness)):
            return {}
        if target.harness.model_binding is None and not same_model_choice(target.harness, agent, stored):
            return {}
        code = ipc_errors.HARNESS_START_FAILED
        message = "Harness did not become ready; check its configuration."
        if ipc_errors.HARNESS_BINARY_MISSING in error:
            program = target.harness
            code, message = ipc_errors.HARNESS_BINARY_MISSING, f"{program.harness} was not found."
            if "program is gone." in error:
                message = saved_program_gone_text(program.harness, program.name, program.member)
        elif ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED in error:
            code = ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
            message = settings_refused_text("mobe does not pass keys or tokens to a terminal.", target.harness)
        elif ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED in error:
            code = ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED
            message = settings_refused_text("The terminal program cannot use the Agent's model vendor.", target.harness)
        elif (refused := previous_program_text(error)) is not None:
            message = refused
        elif "configured Pi model is unavailable" in error:
            message = "configured Pi model is unavailable; check the selected model configuration"
        return {"startupFailure": {"operationId": operation.operation_id,
                "code": code, "message": message, "failedAtMs": failed_at}}

    def _build_worker_status_snapshot(self) -> _WorkerStatusSnapshot:
        """One supervisor round trip + one desired-state load, as two tables.

        Kind lookup uses the same unambiguous worker resolver as individual
        reads. ``running_by_actor`` scans statuses in order and claims both
        the canonical URI and the bare name;
        ``session_ref_by_actor`` scans harness specs in order and records each
        member's ref, so a later same-name member is not hidden by setdefault.
        """

        report = getattr(self._harnesses, "status", None)
        statuses = report() if callable(report) else ()
        if not isinstance(statuses, tuple | list):
            statuses = ()
        try:
            desired_loaded = self.desired_state.load()
            specs = desired_loaded.harnesses
        except Exception:  # noqa: BLE001 - mirrors _canonical_harness_uri
            desired_loaded = None
            specs = ()
        # Group once to keep snapshot construction linear in fleet size.
        # Adapter metadata must not supply an agent's pinned owner.
        grouped: dict[str, list[HarnessLaunchSpec]] = defaultdict(list)
        for spec in specs:
            grouped[spec.name].append(spec)
        specs_by_name = {
            name: worker_spec(candidates, name) for name, candidates in grouped.items()
        }
        specs_by_status_id = {
            f"{spec.harness}:{spec.member or spec.name}": spec for spec in specs
        }
        running_by_actor: dict[str, bool] = {}
        for status in statuses:
            if not isinstance(status, dict):
                continue
            name = status.get("name")
            if not isinstance(name, str) or not name:
                continue
            if status.get("adapter") is not None or is_adapter_provider(status.get("runtime")):
                continue
            running = bool(status.get("running"))
            status_spec = specs_by_status_id.get(str(status.get("id")))
            running_by_actor.setdefault(
                self._canonical_harness_uri(
                    name, status_spec or specs_by_name.get(name)
                ),
                running,
            )
            running_by_actor.setdefault(name, running)
        read_refs = getattr(self._harnesses, "projected_worker_session_refs", None)
        refs = read_refs() if callable(read_refs) else {}
        session_ref_by_actor: dict[str, str | None] = {}
        for spec in specs:
            session_ref_by_actor[
                self._canonical_harness_uri(spec.name, spec)
            ] = session_ref_for(
                refs,
                harness=spec.harness,
                name=spec.name,
                member=spec.member,
            )
        journal = getattr(self, "_lifecycle_manager", None)
        failures, stops = journal.read_runtime_receipts() if journal is not None else ({}, {})
        return _WorkerStatusSnapshot(
            start_failures=failures,
            statuses=tuple(statuses),
            running_by_actor=running_by_actor,
            session_ref_by_actor=session_ref_by_actor,
            desired=desired_loaded,
            run_states=_WorkerSnapshotMixin._cell_run_state_rows(self, completed_stops=stops),
        )
