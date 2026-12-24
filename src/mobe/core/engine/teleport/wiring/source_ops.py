# Decision record (file header; no inline comments by repository rule):
# - The source adapter checks desired state, stops the agent, and records
#   launch identity in the bundle. Admission failures surface through
#   ``TELEPORT_RUNTIME_UNSUPPORTED``.
# - A name is resolved against the managed harness table.  The
#   interactive_sessions table it was also checked against is deleted
#   (S9 layer F, 2026-12-09), so a CLI-hosted interactive session can no
#   longer speak for a name.
# - The restart is deliberately not strict: it restores the operator's
#   pre-teleport state on the machine where the session files never left, so
#   a dead session ref degrades to the ordinary cold-start fallback.
# - Heavy modules are imported inside the functions so the request catalog can
#   import the wiring package without loading the composition.
# - When ``TERMINAL_AGENT_TELEPORT_ENABLED`` is on, ``resolve_source_target``
#   tags non-headless rows as ``ENTRYPOINT_TERMINAL``, ``desired_spec`` admits
#   claude/codex/pi terminal rows (``agy`` remains refused), and ``quiesce``
#   stops any remaining member terminal roles cleanly and fails closed unless
#   this teleport observed the member's terminals from ``hc`` core and proved
#   every observed live program exited by OS PID and non-empty birth identity
#   (any probe error other than ``ProcessLookupError`` or any missing birth
#   identity is treated as not ended; an unreachable ``hc`` core never counts
#   as gone unless this teleport already observed the member's terminals and
#   every observed program ended by PID and birth identity, because stored
#   ``status == "stopped"`` rows are written before or without proving OS PID
#   and birth-identity exit).  On refusal, ``restart`` restores an already
#   ``stopped`` terminal row via ``desired_state.upsert_harness`` without
#   starting a live terminal so the source remains resumable and usable.
"""Source-side host operations of an agent teleport."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import mobe.core.engine.teleport as _teleport_switch
from mobe.core.runtime.ports.interface import MemberTerminalKey, TerminalEvidence
from mobe.kernel import (
    HarnessLaunchSpec,
    probe_process,
    process_birth_identity,
    process_exited_unreaped,
)

ENTRYPOINT_HEADLESS = "headless"
ENTRYPOINT_TERMINAL = "terminal"
TERMINAL_QUIESCE_SECONDS = 15.0
TERMINAL_QUIESCE_POLL_SECONDS = 0.05


class AdmissionRefusal(ValueError):
    """A name that cannot be admitted for teleport; the text says why."""


@dataclass(frozen=True, slots=True)
class SourceTarget:
    """The one desired-state table that spoke for a name."""

    name: str
    harness: str
    entrypoint: str
    spec: HarnessLaunchSpec | None = None


def resolve_source_target(
    state: Any,
    *,
    name: str,
    harness: str | None = None,
) -> SourceTarget:
    """Resolve ``name`` in the harness table; fail loudly on an ambiguity."""

    from mobe.core.runtime.harness.capabilities import DECLARED_HARNESSES

    harness_matches = [
        spec
        for spec in state.harnesses
        if spec.name == name
        and spec.harness in DECLARED_HARNESSES
        and (harness is None or spec.harness == harness)
    ]
    if len(harness_matches) > 1:
        raise AdmissionRefusal(
            f"more than one managed harness named {name!r}; "
            "pass --harness to disambiguate"
        )
    if harness_matches:
        spec = harness_matches[0]
        entrypoint = (
            ENTRYPOINT_TERMINAL
            if not spec.headless and _teleport_switch.terminal_agent_teleport_enabled()
            else ENTRYPOINT_HEADLESS
        )
        return SourceTarget(name, spec.harness, entrypoint, spec)
    raise AdmissionRefusal(
        f"no managed harness named {name!r} in desired state"
    )


def desired_spec(app: Any, name: str, harness: str | None) -> HarnessLaunchSpec:
    """The launch spec that speaks for ``name``."""

    from mobe.core.runtime.harness import is_streaming_spec
    from mobe.core.engine.transfer.archive.session_files import (
        TRANSFERABLE_HARNESSES,
    )
    from mobe.kernel import DaemonRequestError, ipc_errors

    try:
        target = resolve_source_target(
            app.desired_state.load(),
            name=name,
            harness=harness,
        )
    except AdmissionRefusal as error:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
    spec = target.spec
    if (
        target.entrypoint == ENTRYPOINT_TERMINAL
        and _teleport_switch.terminal_agent_teleport_enabled()
        and spec is not None
        and not spec.headless
    ):
        if spec.harness not in TRANSFERABLE_HARNESSES:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                f"{spec.harness} workers cannot be teleported: only pi, codex, "
                "and claude workers can",
            )
        return spec
    if target.entrypoint != ENTRYPOINT_HEADLESS or spec is None:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"{target.harness}:{target.name} is an interactive session; "
            "only managed headless workers can be teleported",
        )
    if spec.harness not in TRANSFERABLE_HARNESSES:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"{spec.harness} workers cannot be teleported: only pi, codex, "
            "and claude headless workers can",
        )
    if not is_streaming_spec(spec):
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"{spec.harness}:{spec.name} is not a streaming headless "
            "worker; only streaming workers carry a resumable sessionRef",
        )
    return spec


@dataclass
class _TerminalQuiesceState:
    saw_snapshot: bool = False
    confirmed_empty: bool = False
    unverifiable: bool = False
    unverified_refs: set[str] = field(default_factory=set)
    tracked_pids: dict[int, str | None] = field(default_factory=dict)


def _terminal_supervisor(app: Any) -> Any | None:
    supervisor = getattr(app, "_member_terminal_supervisor", None)
    if supervisor is not None:
        return supervisor
    connector = getattr(app, "_member_terminal_connector", None)
    supervisor_for = getattr(connector, "supervisor_for", None)
    if callable(supervisor_for):
        try:
            return supervisor_for(app)
        except Exception:
            return None
    return None


def _snapshot_member_roles(
    supervisor: Any | None,
    keys: tuple[MemberTerminalKey, ...] | None,
) -> tuple[Any, ...] | None:
    if supervisor is None or keys is None:
        return None
    if getattr(supervisor, "running", True) is False:
        return None
    try:
        return supervisor.member_roles_snapshot(keys)
    except Exception:
        return None


def _program_ended(pid: int, birth_marker: str | None) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    if not isinstance(birth_marker, str) or not birth_marker.strip():
        return False
    try:
        probe_process(pid)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    try:
        current_birth = process_birth_identity(pid)
    except OSError:
        return False
    if not isinstance(current_birth, str) or not current_birth.strip():
        return False
    if current_birth != birth_marker:
        return True
    try:
        return bool(process_exited_unreaped(pid, birth_marker))
    except OSError:
        return False


def _observe_rows(rows: tuple[Any, ...], state: _TerminalQuiesceState) -> None:
    state.saw_snapshot = True
    present_refs = {str(getattr(row, "ref", "")) for row in rows}
    state.unverified_refs.intersection_update(present_refs)
    if not rows:
        state.confirmed_empty = True
        return
    state.confirmed_empty = False
    for row in rows:
        ref = str(getattr(row, "ref", ""))
        evidence = getattr(row, "evidence", TerminalEvidence.UNKNOWN)
        if evidence is TerminalEvidence.LIVE:
            state.unverified_refs.discard(ref)
            pid = getattr(row, "process_pid", None)
            if type(pid) is not int or pid <= 0:
                state.unverifiable = True
            elif pid not in state.tracked_pids:
                try:
                    marker = process_birth_identity(pid)
                except OSError:
                    marker = None
                state.tracked_pids[pid] = marker
        elif evidence is TerminalEvidence.PROGRAM_ENDED:
            state.unverified_refs.discard(ref)
        else:
            state.unverified_refs.add(ref)


def _member_keys(
    app: Any, spec: HarnessLaunchSpec
) -> tuple[MemberTerminalKey, ...] | None:
    agents = getattr(app, "agents", None)
    getter = getattr(agents, "get", None)
    agent = getter(spec.name) if callable(getter) else None
    agent_id = getattr(agent, "agent_id", None)
    if not isinstance(agent_id, str) or not agent_id:
        return None
    member = spec.member or spec.name
    return (
        MemberTerminalKey(agent_id, member, "tui"),
        MemberTerminalKey(agent_id, member, "app-server"),
    )


def _quiesce_terminal_member(
    app: Any,
    spec: HarnessLaunchSpec,
    state: _TerminalQuiesceState,
) -> bool:
    supervisor = _terminal_supervisor(app)
    keys = _member_keys(app, spec) if supervisor is not None else None
    if supervisor is None or keys is None:
        return False
    deadline = time.monotonic() + TERMINAL_QUIESCE_SECONDS
    while True:
        rows = _snapshot_member_roles(supervisor, keys)
        if rows is None:
            terminals_gone = state.confirmed_empty or (
                state.saw_snapshot
                and not state.unverifiable
                and not state.unverified_refs
            )
        else:
            _observe_rows(rows, state)
            terminals_gone = not rows
            if rows and not any(
                row.evidence is TerminalEvidence.UNKNOWN for row in rows
            ):
                for row in rows:
                    if row.evidence is not TerminalEvidence.ABSENT:
                        try:
                            supervisor.stop_member_terminal(
                                row,
                                ended_only=row.evidence
                                is TerminalEvidence.PROGRAM_ENDED,
                            )
                        except Exception:
                            break
        if (
            not state.unverifiable
            and not state.unverified_refs
            and terminals_gone
            and all(
                _program_ended(pid, marker)
                for pid, marker in state.tracked_pids.items()
            )
        ):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(TERMINAL_QUIESCE_POLL_SECONDS)


def quiesce(app: Any, name: str, harness: str | None, operation_id: str) -> tuple[Any, bool]:
    """Stop the worker after syncing its session ref; return its spec and the proof."""

    from mobe.core.app.lifecycle.primitives import quiesce_agent
    from mobe.core.app.lifecycle_manager import LifecycleOperation

    state = _TerminalQuiesceState()

    def stop(spec: HarnessLaunchSpec) -> None:
        if not spec.headless:
            supervisor = _terminal_supervisor(app)
            keys = _member_keys(app, spec) if supervisor is not None else None
            rows = _snapshot_member_roles(supervisor, keys)
            if rows is not None:
                _observe_rows(rows, state)
        app._run_lifecycle_operation(
            LifecycleOperation.deactivate(operation_id, app._lifecycle_spec(spec))
        )

    def prove(spec: HarnessLaunchSpec) -> dict[str, bool]:
        if spec.headless:
            return {"quiescent": True}
        return {"quiescent": _quiesce_terminal_member(app, spec, state)}

    quiescence = quiesce_agent(
        resolve_spec=lambda: desired_spec(app, name, harness),
        sync_session_refs=app._harnesses.reconcile_session_refs,
        deactivate=stop,
        prove_quiescence=prove,
    )
    return quiescence.spec.to_json(), quiescence.quiescent


def restart(app: Any, spec_json: Any, operation_id: str) -> None:
    """Put the stopped worker back exactly as it was."""

    from mobe.core.app.lifecycle_manager import LifecycleOperation

    spec = HarnessLaunchSpec.from_json(spec_json, "spec")
    if (
        _teleport_switch.terminal_agent_teleport_enabled()
        and not spec.headless
        and spec.status == "stopped"
    ):
        app.desired_state.upsert_harness(spec)
        return
    app._run_lifecycle_operation(
        LifecycleOperation.create(operation_id, app._lifecycle_spec(spec))
    )


def launch_wiring_identity(agent: object, harness: str) -> dict[str, object]:
    """The source registry row's launch wiring, as the bundle's identity bag.

    The model vendor, model and preferred harness live only in the source
    daemon's SQLite, and a landed row without them cannot be resolved into a
    launch.  Absent values are omitted.  ``harness`` is the teleport's own
    harness, never the row's ``preferredHarness``: an agent may legally have
    swapped harnesses, and the landing-side gate must not refuse it.
    """

    if not isinstance(agent, dict):
        return {}
    provider = agent.get("provider")
    model = agent.get("model")
    launch: dict[str, object] = {}
    if isinstance(provider, str) and provider:
        launch["provider"] = provider
    if isinstance(model, str) and model:
        launch["model"] = model
    if launch and isinstance(harness, str) and harness:
        launch["harness"] = harness
    return {"launch": launch} if launch else {}
