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
#   stops any remaining member terminal roles cleanly and waits within a
#   bounded window until both the terminal observation is gone and every
#   observed member program PID has exited before reporting quiescent.
"""Source-side host operations of an agent teleport."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mobe.core.engine.teleport as _teleport_switch
from mobe.core.runtime.ports.interface import MemberTerminalKey, TerminalEvidence
from mobe.kernel import (
    HarnessLaunchSpec,
    connect_local_ipc,
    hc_core_socket_path,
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


def _socket_alive(path: Path) -> bool:
    try:
        stream = connect_local_ipc(path, 1.0)
    except (OSError, TimeoutError):
        return False
    try:
        stream.close()
    except OSError:
        pass
    return True


def _active_terminal_supervisor(app: Any) -> Any | None:
    supervisor = getattr(app, "_member_terminal_supervisor", None)
    if supervisor is not None:
        return supervisor
    mobe_home = getattr(app, "mobe_home", None)
    if mobe_home is None or not _socket_alive(hc_core_socket_path(Path(mobe_home))):
        return None
    connector = getattr(app, "_member_terminal_connector", None)
    supervisor_for = getattr(connector, "supervisor_for", None)
    if callable(supervisor_for):
        return supervisor_for(app)
    return None


def _supervisor_reachable(supervisor: Any) -> bool:
    if hasattr(supervisor, "_socket"):
        return _socket_alive(Path(supervisor._socket))
    return bool(getattr(supervisor, "running", True))


def _program_ended(pid: int, birth_marker: str | None) -> bool:
    try:
        probe_process(pid)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    except OSError:
        return True
    if process_exited_unreaped(pid):
        return True
    if birth_marker is not None:
        current_birth = process_birth_identity(pid)
        if current_birth is not None and current_birth != birth_marker:
            return True
    return False


def _record_pids(
    rows: tuple[Any, ...] | None, tracked: dict[int, str | None]
) -> None:
    for row in rows or ():
        pid = getattr(row, "process_pid", None)
        if isinstance(pid, int) and pid > 0 and pid not in tracked:
            tracked[pid] = process_birth_identity(pid)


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
    tracked_pids: dict[int, str | None],
) -> bool:
    supervisor = _active_terminal_supervisor(app)
    keys = _member_keys(app, spec) if supervisor is not None else None
    if supervisor is not None and keys is None:
        return False
    deadline = time.monotonic() + TERMINAL_QUIESCE_SECONDS
    while True:
        terminals_gone = True
        if supervisor is not None and keys is not None and _supervisor_reachable(supervisor):
            rows = supervisor.member_roles_snapshot(keys)
            if rows is None:
                terminals_gone = not _supervisor_reachable(supervisor)
            elif rows:
                terminals_gone = False
                _record_pids(rows, tracked_pids)
                if not any(row.evidence is TerminalEvidence.UNKNOWN for row in rows):
                    for row in rows:
                        if row.evidence is not TerminalEvidence.ABSENT:
                            supervisor.stop_member_terminal(
                                row,
                                ended_only=row.evidence is TerminalEvidence.PROGRAM_ENDED,
                            )
        if terminals_gone and all(
            _program_ended(pid, marker) for pid, marker in tracked_pids.items()
        ):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(TERMINAL_QUIESCE_POLL_SECONDS)


def quiesce(app: Any, name: str, harness: str | None, operation_id: str) -> tuple[Any, bool]:
    """Stop the worker after syncing its session ref; return its spec and the proof."""

    from mobe.core.app.lifecycle.primitives import quiesce_agent
    from mobe.core.app.lifecycle_manager import LifecycleOperation

    tracked_pids: dict[int, str | None] = {}

    def stop(spec: HarnessLaunchSpec) -> None:
        if not spec.headless:
            supervisor = _active_terminal_supervisor(app)
            keys = _member_keys(app, spec) if supervisor is not None else None
            if supervisor is not None and keys is not None and _supervisor_reachable(supervisor):
                _record_pids(supervisor.member_roles_snapshot(keys), tracked_pids)
        app._run_lifecycle_operation(
            LifecycleOperation.deactivate(operation_id, app._lifecycle_spec(spec))
        )

    def prove(spec: HarnessLaunchSpec) -> dict[str, bool]:
        if spec.headless:
            return {"quiescent": True}
        return {"quiescent": _quiesce_terminal_member(app, spec, tracked_pids)}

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
    if not spec.headless and spec.status == "stopped":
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
