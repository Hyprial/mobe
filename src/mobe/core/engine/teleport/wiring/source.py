# Decision record (file header; no inline comments by repository rule):
# - ``source_service(app)`` is the only entry the request handler uses.  It
#   builds one ``AgentTeleportService`` per daemon application and keeps it:
#   the per-agent lock lives in that object, so a second service would let
#   two teleports of one agent run side by side.
# - The host adapter runs the operations of ``source_ops`` for admission, the
#   stop and the non-strict source restart, and ``LifecycleOperation.remove``
#   for the source cleanup.  ``LifecycleOperation.remove`` ends in ``registry.destroy``,
#   which revokes the home receipt and synchronously deletes the home tree
#   (``identity/impl/agents/registry/_records.py`` destroy -> ``cleanup_home``),
#   so no separate home destruction is called; ``remove`` still verifies that
#   the row and the home directory are gone and fails loudly if not.
# - The stopped spec is kept per agent between ``quiesce`` and ``restart`` or
#   ``remove``: after the stop the desired-state entry is gone, so a restart
#   cannot re-resolve it.
# - A terminal agent also has one ``TerminalProof`` per move.
#   ``require_resumable`` opens it with its watch and refuses what could not be
#   proven, before any request leaves this node; ``finish`` closes it, after a
#   dry run and an error too.  Programs that are not proven ended by then are
#   remembered, in memory only, for the next move, because hc may have dropped
#   their rows.
# - ``quiesce`` closes the agent for starts first (``MoveFence``).  ``restart``,
#   ``keep_stopped`` and a successful ``remove`` open it again.  When ``finish``
#   finds it still closed after a stop, the copy here was left behind and may be
#   running on the target, so it stays closed.
# - ``remove`` ends a terminal agent through its recorded launch, so that the
#   member that ran is the one removed.  Stopped rows beside it go first: the
#   removal takes one launch, and a row left behind would be picked up by a new
#   agent with the name.  If a row beside it has recorded a conversation by then,
#   nothing is removed and the copy here stays closed.
# - ``describe`` force-syncs the harness session refs before it reads the
#   launch spec, so the ref sent in ``receive`` is the freshest one; a stopped
#   agent (no managed harness) is described as such and refused by the
#   preflight, not by this adapter.  TUI sessions are no longer resolved:
#   S9 layer F (2026-12-09) deleted the interactive_sessions table.
# - Heavy modules (identity errors excepted) are imported inside methods so the
#   request catalog can import this module without loading the composition.
# - Never exercised against real harness binaries (none on the dev machine):
#   see docs/design/agent-teleport-protocol.md §8.
"""Wire the teleport source ports onto the daemon application."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Sequence
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import mobe.core.engine.teleport as _teleport_switch
from mobe.core.engine.teleport.errors import TeleportError
from mobe.core.engine.teleport.wiring import source_ops
from mobe.core.engine.teleport.wiring.source_proof import Program, TerminalProof
from mobe.core.engine.teleport.source import (
    AgentTeleportService,
    ExportedStream,
    RoutineExport,
    RoutineRef,
    SourceAgent,
    SourceRefusal,
    TeleportLink,
    TeleportRunError,
)
from mobe.identity import AgentError
from mobe.identity import AgentHomeError
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, harden_private_path

SERVICE_ATTRIBUTE = "_teleport_source_service"
WORKDIR_NAME = "teleport-source"
_CREATE_LOCK = threading.Lock()


def _unsupported(message: str) -> TeleportError:
    return TeleportError("TELEPORT_RUNTIME_UNSUPPORTED", message)


@dataclass
class _TerminalMove:
    proof: TerminalProof
    watch: ExitStack
    fenced: bool = False


class AppSourceHost:
    """``SourceHost`` over the daemon application's registry and lifecycle."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._stopped: dict[str, Any] = {}
        self._moves: dict[str, _TerminalMove] = {}
        self._left: dict[str, dict[Program, bool]] = {}

    @property
    def node_id(self) -> str:
        return str(self._app.node_id)

    @property
    def owner(self) -> str:
        return str(self._app.owner)

    def describe(self, agent: str) -> SourceAgent:
        app = self._app
        try:
            record = app.agents.get(agent)
        except AgentError as error:
            raise LookupError(agent) from error
        if record is None:
            raise LookupError(agent)
        if app._harnesses is None:
            raise _unsupported("the harness runtime is not running on this daemon")
        app._harnesses.reconcile_session_refs()
        try:
            target = source_ops.resolve_source_target(
                app.desired_state.load(),
                name=record.actor,
            )
        except source_ops.AdmissionRefusal as error:
            if _teleport_switch.terminal_agent_teleport_enabled():
                raise _unsupported(error.advice(record.actor)) from error
            raise _unsupported(
                f"agent {record.actor!r} runs no managed headless worker on this "
                "node; start it first"
            ) from error
        spec = target.spec
        return SourceAgent(
            name=record.actor,
            uri=record.uri,
            harness=target.harness,
            headless=spec is not None and bool(spec.headless),
            args=() if spec is None else tuple(spec.args),
            session_ref=None if spec is None else spec.session_ref,
            cwd=None if spec is None or not spec.cwd else Path(spec.cwd),
            home=self._home(record.actor),
            adapter_bindings=self._adapter_bindings(record),
        )

    def _adapter_bindings(self, record: Any) -> tuple[str, ...] | None:
        from mobe.core.app.composition.cells import (
            agent_adapter_bindings_or_unknown,
        )

        return agent_adapter_bindings_or_unknown(self._app, record)

    def _home(self, actor: str) -> Path | None:
        try:
            receipt = self._app._agent_registry.home_receipt(actor)
        except AgentHomeError as error:
            if error.category == "not-provisioned":
                return None
            raise _unsupported(f"the home of {actor!r} is unusable") from error
        return Path(receipt.path)

    def _open_move(self, agent: SourceAgent) -> TerminalProof:
        spec = source_ops.desired_spec(self._app, agent.name, agent.harness)
        proof = TerminalProof(
            self._app,
            spec,
            self._left.get(agent.uri),
            source_ops.required_roles(spec),
        )
        watch = ExitStack()
        watch.enter_context(proof.watching())
        self._moves[agent.name] = _TerminalMove(proof, watch)
        return proof

    def _open_fence(self, name: str) -> None:
        move = self._moves[name]
        if move.fenced:
            self._app._teleport_fence().release(name)
            move.fenced = False

    def require_resumable(self, agent: SourceAgent) -> None:
        app = self._app
        if not agent.headless:
            try:
                proof = self._open_move(agent)
            except DaemonRequestError as error:
                raise _unsupported(str(error)) from error
            proof.admit()
            source_ops.refuse_newer_conversation(proof.spec, agent.home)
            source_ops.refuse_unsaved_conversation(proof.spec, agent.home)
        if agent.session_ref is None:
            return
        try:
            spec = source_ops.desired_spec(app, agent.name, agent.harness)
            app._require_resumable_session(spec, agent.session_ref)
        except DaemonRequestError as error:
            raise _unsupported("The saved session could not be resumed") from error

    def quiesce(self, agent: SourceAgent) -> bool:
        app = self._app
        proof = None
        if not agent.headless:
            move = self._moves[agent.name]
            proof = move.proof
            try:
                app._teleport_fence().take(app, agent.name)
            except DaemonRequestError as error:
                raise SourceRefusal(str(error)) from error
            move.fenced = True
        self._stopped[agent.name] = source_ops.desired_spec(
            app, agent.name, agent.harness
        ).to_json()
        spec, stopped = source_ops.quiesce(
            app, agent.name, agent.harness, f"teleport-quiesce:{uuid4().hex}", proof
        )
        self._stopped[agent.name] = spec
        return stopped

    def restart(self, agent: SourceAgent) -> str | None:
        operation_id = f"teleport-resume:{uuid4().hex}"
        if not agent.headless:
            try:
                return source_ops.restart_terminal(
                    self._app, self._moves[agent.name].proof, operation_id
                )
            finally:
                self._open_fence(agent.name)
        spec = self._stopped.get(agent.name)
        if spec is None:
            raise RuntimeError("no stopped launch spec was recorded for this agent")
        source_ops.restart(self._app, spec, operation_id)
        self._stopped.pop(agent.name, None)
        return None

    def keep_stopped(self, agent: SourceAgent) -> str:
        try:
            return source_ops.keep_stopped(self._app, self._moves[agent.name].proof)
        finally:
            self._open_fence(agent.name)

    def finish(self, agent: SourceAgent) -> None:
        move = self._moves.get(agent.name)
        if move is None:
            return
        with suppress(Exception):
            move.watch.close()
        left = move.proof.left()
        if left:
            self._left[agent.uri] = left
        else:
            self._left.pop(agent.uri, None)
        if move.fenced and move.proof.stopping:
            self._app._teleport_fence().keep_closed(self._app, agent.name)
        else:
            self._open_fence(agent.name)
        self._moves.pop(agent.name, None)
        self._stopped.pop(agent.name, None)

    def export_stream(
        self, agent: SourceAgent, *, workdir: Path
    ) -> ExportedStream:
        from mobe.core.engine.teleport.wiring.source_export import (
            export_agent_stream,
        )

        if agent.name not in self._stopped:
            raise RuntimeError("the agent was not stopped before its export")
        spec = HarnessLaunchSpec.from_json(self._stopped[agent.name], "stopped")
        source_ops.refuse_newer_conversation(spec, agent.home)
        binding = self._app._teleport_source_binding(spec)
        return export_agent_stream(self._app, agent, spec=spec, binding=binding, workdir=workdir)

    def remove(self, agent: SourceAgent) -> None:
        from mobe.core.app.lifecycle_manager import LifecycleOperation

        app = self._app
        launch = (
            HarnessLaunchSpec(agent.harness, agent.name, True)
            if agent.headless
            else self._moves[agent.name].proof.spec
        )
        operation_id = f"teleport-remove:{uuid4().hex}"
        if not agent.headless:
            for index, row in enumerate(source_ops.droppable_beside(app, launch)):
                app._run_lifecycle_operation(
                    LifecycleOperation.deactivate(
                        f"{operation_id}:{index}", app._lifecycle_spec(row)
                    )
                )
        app._run_lifecycle_operation(
            LifecycleOperation.remove(operation_id, app._lifecycle_spec(launch))
        )
        if app.agents.get(agent.name) is not None:
            raise RuntimeError(f"agent {agent.name!r} is still registered")
        if agent.home is not None and Path(agent.home).exists():
            raise RuntimeError(f"agent home {agent.home} was not deleted")
        self._stopped.pop(agent.name, None)
        if not agent.headless:
            self._open_fence(agent.name)


class AppSourceRoutines:
    """``SourceRoutines`` over the daemon's routine service."""

    def __init__(self, app: Any) -> None:
        self._app = app

    def _service(self) -> Any:
        service = self._app._routine_service
        if service is None:
            raise RuntimeError("the routine runtime is not available on this daemon")
        return service

    def executed_by(self, agent_uri: str) -> list[RoutineRef]:
        if self._app._routine_service is None:
            return []
        listed = self._service().list_executed_by(agent=agent_uri)["routines"]
        return [RoutineRef(item["name"], bool(item["enabled"])) for item in listed]

    def export(self, name: str) -> RoutineExport:
        row = self._service().export(name=name)
        return RoutineExport(row["name"], row["yaml"], bool(row["enabled"]))

    def pause(self, name: str) -> None:
        self._service().pause(name=name)

    def resume(self, name: str) -> None:
        self._service().resume(name=name)

    def wait_drained(self, names: Sequence[str], timeout: float) -> list[str]:
        return self._service().wait_in_flight_drained(
            names=names, timeout_seconds=timeout
        )

    def remove(self, name: str) -> None:
        self._service().remove(name=name)


def _prepare_workdir_root(root: Path) -> None:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    harden_private_path(root, mode=0o700)
    for leftover in root.iterdir():
        if leftover.is_dir() and not leftover.is_symlink():
            shutil.rmtree(leftover, ignore_errors=True)
        else:
            leftover.unlink(missing_ok=True)


def source_service(app: Any) -> AgentTeleportService:
    """The application's one teleport source service, built on first use."""

    with _CREATE_LOCK:
        service = getattr(app, SERVICE_ATTRIBUTE, None)
        if service is not None:
            return service
        session = app._transport
        if session is None:
            raise TeleportRunError(
                "TELEPORT_WRONG_TARGET",
                "this daemon has no transport session, so no other node can be reached",
            )
        root = Path(app.state_dir) / WORKDIR_NAME
        _prepare_workdir_root(root)
        service = AgentTeleportService(
            AppSourceHost(app),
            AppSourceRoutines(app),
            TeleportLink(session),
            workdir_root=root,
            new_operation_id=lambda: f"teleport-{uuid4().hex}",
        )
        setattr(app, SERVICE_ATTRIBUTE, service)
        return service
