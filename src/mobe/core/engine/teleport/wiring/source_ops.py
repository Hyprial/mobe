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
# - A terminal agent moves only with exactly one launch row, whatever harness,
#   member or status the rows have.  ``resolve_source_target`` checks it, so it
#   holds in the preflight and again after the fence is taken, before the stop.
#   ``AppSourceHost.remove`` checks once more.
# - ``refuse_other_conversations`` runs before anything is stopped and again
#   before the export: losing a conversation is worse than a refusal.  The
#   bundle leaves out all of ``model-launch`` but the recorded conversation, and
#   the source home is deleted.
# - Known limit: other conversations of a launch without a binding travel with
#   the home, but no launch there names them.  Pi refuses one whose header names
#   a directory that is missing on the target; only the recorded Pi conversation
#   gets the new directory.  Claude and Codex look them up by id (not tried).
# - ``refuse_unsaved_conversation`` is for Pi only.  Pi writes its file with the
#   first turn, and a start with the recorded reference is refused without that
#   file, so a stop before it would leave an agent that cannot start here.
# - The restore marker lets a message start a stopped agent.  ``quiesce`` clears
#   it for a terminal agent after the last check before the stop, never earlier:
#   a move refused with the agent untouched leaves the marker as it was.
# - ``restart_terminal`` launches again only when the agent ran before and every
#   known program is proven ended; a second program beside the first would
#   write the same session.  That launch is the one operation the start fence
#   lets pass.  Otherwise, and when the launch fails, the row is
#   put back stopped, so the session reference is not lost, and the returned
#   note tells the user what is left and what to do.  Nothing is written when
#   the attempt was refused before its stop, or when the stop was rejected
#   and never took the row: that agent still runs as before.
"""Source-side host operations of an agent teleport."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from shlex import quote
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

    rows = rows_named(state, name)
    harness_matches = [
        spec
        for spec in rows
        if spec.harness in DECLARED_HARNESSES
        and (harness is None or spec.harness == harness)
    ]
    if (
        len(rows) > 1
        and _teleport_switch.terminal_agent_teleport_enabled()
        and any(not spec.headless for spec in harness_matches)
    ):
        launches = ", ".join(
            f"{row.harness} (session {row.session_ref or 'not recorded'})" for row in rows
        )
        raise SourceRefusal(
            f"agent {name!r} has more than one launch here: {launches}. A move carries "
            "one and could delete the others, so this agent cannot be moved now."
        )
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


def refuse_other_conversations(spec: HarnessLaunchSpec, home: Path | None) -> None:
    """Refuse a terminal agent whose move would delete a conversation it does not carry."""

    from mobe.core.engine.teleport.stream.sessions import other_transcripts

    if spec.headless or home is None:
        return
    try:
        others = other_transcripts(spec, Path(home))
    except (OSError, ValueError) as error:
        raise SourceRefusal(
            f"the saved conversations of agent {spec.name!r} could not be checked"
        ) from error
    if others:
        raise SourceRefusal(
            f"agent {spec.name!r} has other conversations that the move would delete: "
            f"{', '.join(str(path) for path in others)}. Only the recorded one "
            f"({spec.session_ref or 'none'}) moves. Copy these files elsewhere first, "
            "remove them here, then retry"
        )


def required_roles(spec: HarnessLaunchSpec) -> tuple[str, ...]:
    """The programs that must be live, and therefore known, before a stop."""

    return ("tui", "app-server") if spec.harness == "codex" else ("tui",)


def refuse_unsaved_conversation(spec: HarnessLaunchSpec, home: Path | None) -> None:
    """Refuse a Pi terminal agent that has not saved its conversation yet."""

    from mobe.core.engine.teleport.stream.sessions import pi_conversation_saved
    from mobe.core.engine.transfer.archive.session_files import SessionFileError

    if spec.headless or spec.harness != "pi" or home is None:
        return
    try:
        saved = pi_conversation_saved(spec, Path(home))
    except (OSError, ValueError, SessionFileError) as error:
        raise SourceRefusal(
            f"the saved conversation of agent {spec.name!r} could not be checked"
        ) from error
    if not saved:
        raise SourceRefusal(
            f"agent {spec.name!r} has no saved conversation yet, so there is nothing "
            "to move; say something to it first, then retry, or start a new agent "
            "on the other machine"
        )


def _clear_restore_marker(app: Any, name: str) -> None:
    agent = app.agents.require(name)
    app.agents.clear_restore_disposition(
        agent.actor, expected_entity_token=agent.entity_token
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
        if proof is not None:
            if not proof.covers(spec):
                raise SourceRefusal(
                    f"the launch of agent {name!r} changed while its move was "
                    "prepared; retry"
                )
            proof.spec = spec
            proof.admit()
            _clear_restore_marker(app, name)
            proof.stopping = True
        elif not spec.headless:
            raise RuntimeError("a terminal agent needs a proof before its stop")
        app._run_lifecycle_operation(
            LifecycleOperation.deactivate(operation_id, app._lifecycle_spec(spec))
        )

    def prove(spec: HarnessLaunchSpec) -> dict[str, bool]:
        if proof is None:
            return {"quiescent": True}
        return {"quiescent": proof.wait(source_proof.TERMINAL_QUIESCE_SECONDS)}

    quiescence = quiesce_agent(
        resolve_spec=lambda: desired_spec(app, name, harness),
        sync_session_refs=app._harnesses.reconcile_session_refs,
        deactivate=stop,
        prove_quiescence=prove,
    )
    return quiescence.spec.to_json(), quiescence.quiescent


def restart(
    app: Any,
    spec_json: Any,
    operation_id: str,
    announce: Callable[[Any], None] = lambda _operation: None,
) -> None:
    """Put the stopped worker back exactly as it was."""

    from mobe.core.app.lifecycle_manager import LifecycleOperation

    spec = HarnessLaunchSpec.from_json(spec_json, "spec")
    operation = LifecycleOperation.create(operation_id, app._lifecycle_spec(spec))
    announce(operation)
    app._run_lifecycle_operation(operation)


def _put_back(app: Any, spec: HarnessLaunchSpec) -> str:
    """Keep a stopped launch and return the command that starts it."""

    try:
        kept = bool(app._teleport_put_back(spec))
    except Exception:
        kept = False
    command = start_command(spec)
    if not kept and spec.session_ref:
        command = f"{command[:-1]} --resume {quote(spec.session_ref)}`"
    return command


def restart_terminal(app: Any, proof: TerminalProof, operation_id: str) -> str:
    """Put a terminal agent back; return what the user must know, or nothing."""

    if not proof.stopping:
        return ""
    spec = proof.spec
    if spec.status == "running" and proof.settled():
        let_pass = partial(app._teleport_fence().let_pass, spec.name)
        try:
            restart(app, spec.to_json(), operation_id, let_pass)
        except Exception:
            command = _put_back(app, spec)
            return f"the source agent could not be restarted; start it with {command}"
        return ""
    if any(proof.covers(row) for row in rows_named(app.desired_state.load(), spec.name)):
        return ""
    command = _put_back(app, spec)
    if spec.status != "running" and proof.settled():
        return (
            f"the agent was not started again, because it was already {spec.status} "
            f"before the move; start it with {command}"
        )
    left = proof.open_programs()
    why = (
        proof.explain(left)
        if left
        else "not every program it had is proven ended; check that none is left"
    )
    return f"the agent was not started again: {why}, then start it with {command}"


def rows_named(state: Any, name: str) -> list[HarnessLaunchSpec]:
    """Every launch row of the agent."""

    return [row for row in state.harnesses if row.name == name]


def keep_stopped(app: Any, proof: TerminalProof) -> str:
    """Leave the agent stopped with its session; return the command that starts it."""

    return _put_back(app, proof.spec)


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
