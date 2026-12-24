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
#   tags non-headless rows as ``ENTRYPOINT_TERMINAL`` and ``desired_spec``
#   admits claude/codex/pi terminal rows (``agy`` remains refused).  The proof
#   that a terminal member ended lives in ``source_proof``.
# - ``refuse_newer_conversation`` runs before anything is stopped and again
#   before the export: losing a conversation is worse than a refusal.
# - ``restart_terminal`` launches again only when the agent ran before and every
#   known program is proven ended; a second program beside the first would
#   write the same session.  Otherwise, and when the launch fails, the row is
#   put back stopped, so the session reference is not lost, and the returned
#   note tells the user what is left and what to do.  Nothing is written when
#   the attempt was refused before its stop, or when the stop was rejected
#   and never took the row: that agent still runs as before.
"""Source-side host operations of an agent teleport."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mobe.core.engine.teleport as _teleport_switch
from mobe.core.engine.teleport.source import SourceRefusal
from mobe.core.engine.teleport.wiring import source_proof
from mobe.core.engine.teleport.wiring.source_proof import TerminalProof, start_command
from mobe.kernel import HarnessLaunchSpec

ENTRYPOINT_HEADLESS = "headless"
ENTRYPOINT_TERMINAL = "terminal"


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


def refuse_newer_conversation(spec: HarnessLaunchSpec, home: Path | None) -> None:
    """Refuse a terminal agent whose newest conversation is not the recorded one."""

    from mobe.core.engine.teleport.stream.sessions import newer_transcript
    from mobe.core.engine.transfer.archive.session_files import SessionFileError

    if spec.headless or spec.model_binding is None or home is None:
        return
    try:
        newer = newer_transcript(spec, Path(home))
    except (OSError, ValueError, SessionFileError) as error:
        raise SourceRefusal(
            f"the saved conversations of agent {spec.name!r} could not be checked"
        ) from error
    if newer is None:
        return
    raise SourceRefusal(
        f"agent {spec.name!r} has a newer conversation ({newer.name}) than the "
        f"recorded one ({spec.session_ref}); the move carries only the recorded "
        "one, and the newer one would be deleted. Copy what you still need from "
        "it, open the recorded conversation again in the agent's terminal, "
        "continue it there, then retry"
    )


def quiesce(
    app: Any,
    name: str,
    harness: str | None,
    operation_id: str,
    proof: TerminalProof | None = None,
) -> tuple[Any, bool]:
    """Stop the worker after syncing its session ref; return its spec and the proof."""

    from mobe.core.app.lifecycle.primitives import quiesce_agent
    from mobe.core.app.lifecycle_manager import LifecycleOperation

    def stop(spec: HarnessLaunchSpec) -> None:
        if not spec.headless:
            if proof is None:
                raise RuntimeError("a terminal agent needs a proof before its stop")
            proof.spec = spec
            proof.admit()
            proof.stopping = True
        app._run_lifecycle_operation(
            LifecycleOperation.deactivate(operation_id, app._lifecycle_spec(spec))
        )

    def prove(spec: HarnessLaunchSpec) -> dict[str, bool]:
        if spec.headless:
            return {"quiescent": True}
        return {
            "quiescent": proof is not None
            and proof.wait(source_proof.TERMINAL_QUIESCE_SECONDS)
        }

    with nullcontext() if proof is None else proof.watching():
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
    app._run_lifecycle_operation(
        LifecycleOperation.create(operation_id, app._lifecycle_spec(spec))
    )


def restart_terminal(app: Any, proof: TerminalProof, operation_id: str) -> str:
    """Put a terminal agent back; return what the user must know, or nothing."""

    if not proof.stopping:
        return ""
    spec = proof.spec
    if spec.status == "running" and proof.settled():
        try:
            restart(app, spec.to_json(), operation_id)
        except Exception:
            app._teleport_put_back(spec)
            raise
        return ""
    if not app._teleport_put_back(spec):
        return ""
    left = ", ".join(str(pid) for pid, _ in proof.open_programs())
    what = (
        f"a program of it may still be running on this node (process {left})"
        if left
        else "not every program it had is proven ended"
    )
    return (
        f"the agent was not started again, because {what}; its session is kept. "
        "Check that none of its programs is left, then start it with "
        f"{start_command(spec)}"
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
