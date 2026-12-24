# Decision record (file header; no inline comments by repository rule):
# - ``RegistryTargetHost`` adapts the teleport ``TargetHost`` port to this
#   daemon's agent registry, activation and desired-state store. Receive
#   acknowledges only after the local stopped launch record is durable.
# - ``registry`` is the agent domain's own registry port (the same view the
#   P2 landing uses), so a landed row is observed by the domain projection
#   that ``lifecycle.start`` reads; ``activation_registry`` is the raw
#   registry the activation seam needs for home receipts, as in P2; its
#   config binding is routed back through the domain view so the projection
#   sees the bound config.
# - UNSIGNED LANDING, ONE PLACE: teleport v1 has no peer authentication and
#   lands bundles without source attribution (agent teleport v1, no peer
#   authentication: KP-047 / docs/design/agent-teleport-handoff.md section 6,
#   Allen 2026-11-12).  ``_UNSIGNED_V1`` below is the only production
#   construction of an unsigned landing policy; the signature-gate guard test
#   names this file in an explicit allowlist and asserts the literal occurs
#   exactly once.
# - The landing cwd is always ``<home>/workspace`` under
#   ``<mobe home>/agents/<name>``; the source's cwd is never honoured.
# - ``start_teleport_target`` purges staging (and landing residue) BEFORE it
#   declares the handler: a request can then never meet a half-written
#   operation from a previous daemon.  The empty private staging root is
#   created at the same time, so an idle target has a well-defined root.
"""Registry-backed teleport target host and the startup entry that binds it."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import mobe.core.engine.teleport as _teleport_switch
from mobe.core.app.lifecycle.primitives import RuntimeContextActivation
from mobe.core.engine.teleport.errors import TeleportError
from mobe.core.engine.teleport.staging import StagingReceiver, staging_root
from mobe.core.engine.teleport.target import (
    Landed,
    TargetRoutines,
    TeleportTargetService,
    bind_target_service,
)
from mobe.core.engine.teleport.target.ports import UnpackStream
from mobe.core.engine.transfer.landing.registry import (
    LandingNameTaken,
    land_bundle_into_registry,
)
from mobe.core.edge.adapters.transport.transport import KeySpace, Registration, TransportSession
from mobe.kernel import canonical_user_uri, secure_private_directory

DECLARED_HARNESSES = frozenset({"claude", "codex", "pi"})


def landing_root(
    mobe_home: str | os.PathLike[str],
    state_dir: str | os.PathLike[str] | None = None,
) -> Path:
    base = Path(mobe_home) / "state" if state_dir is None else Path(state_dir)
    return base / "teleport" / "landing"


def _ensure_private_teleport_dir(
    mobe_home: str | os.PathLike[str],
    state_dir: str | os.PathLike[str] | None,
    target: Path,
) -> Path:
    base = Path(mobe_home) / "state" if state_dir is None else Path(state_dir)
    for directory in (base, target.parent, target):
        secure_private_directory(directory, create=True, mode=0o700)
    return target


class _ActivationRegistry:
    """Raw registry reads plus the agent domain's own ``bind_agent_config``.

    Activation binds the landed config; doing that through the raw registry
    would change the durable row behind the agent domain's projection.
    """

    def __init__(self, domain: Any, raw: Any) -> None:
        self._domain = domain
        self._raw = raw

    def bind_agent_config(self, *args: Any, **kwargs: Any) -> Any:
        return self._domain.bind_agent_config(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)


class RegistryTargetHost:
    def __init__(
        self,
        *,
        node_id: str,
        owner: str,
        registry: Any,
        activation_registry: Any | None = None,
        mobe_home: str | os.PathLike[str],
        state_dir: str | os.PathLike[str] | None = None,
        runtime_available: Callable[[str], bool],
        landing_state: Any | None = None,
        environment: Mapping[str, str] | None = None,
        notice_reporter: Callable[[Any], None] | None = None,
    ) -> None:
        self.node_id = node_id
        self.owner = owner
        self.registry = registry
        self._activation_registry = (
            registry
            if activation_registry is None
            else _ActivationRegistry(registry, activation_registry)
        )
        self.mobe_home = Path(mobe_home)
        self.state_dir = None if state_dir is None else Path(state_dir)
        self._runtime_available = runtime_available
        self._landing_state = landing_state
        self._environment = dict(os.environ if environment is None else environment)
        self._notice_reporter = notice_reporter
        self._activations: dict[tuple[str, str], RuntimeContextActivation] = {}
        self._lock = threading.Lock()

    def agent_exists(self, name: str) -> bool:
        return bool(self.registry.exists(name))

    def runtime_supported(self, harness: str) -> bool:
        return harness in DECLARED_HARNESSES and bool(self._runtime_available(harness))

    def land(self, bundle_dir: Path, *, name: str, harness: str) -> Landed:
        home_root = self.mobe_home / "agents"
        cwd = home_root / name / "workspace"
        parent = landing_root(self.mobe_home, self.state_dir)
        try:
            _ensure_private_teleport_dir(self.mobe_home, self.state_dir, parent)
            land_bundle_into_registry(
                bundle_dir,
                registry=self.registry,
                home_root=home_root,
                machine_home=self.mobe_home,
                staging=parent / uuid4().hex,
                granted_by=canonical_user_uri(self.owner),
                expected_actor=name,
                cwd=str(cwd),
                harness=harness,
            )
        except LandingNameTaken as error:
            raise TeleportError("TELEPORT_AGENT_EXISTS", "Agent already exists") from error
        except Exception as error:
            raise TeleportError(
                "TELEPORT_LANDING_FAILED", "Agent home could not be landed"
            ) from error
        row = self.registry.require(name)
        return Landed(
            name=name,
            uri=row.uri,
            entity_token=row.entity_token,
            home=home_root / name,
            cwd=cwd,
            harness=harness,
        )

    def undo_landing(self, landed: Landed) -> None:
        self._activations.pop((landed.name, landed.entity_token), None)
        if self._landing_state is None:
            self.registry.destroy_landing_home(landed.name, expected_entity_token=landed.entity_token)
        else:
            self._landing_state.undo_landing(self.registry, landed)
        self._cleanup_landed_exclusions(landed)

    def _cleanup_landed_exclusions(self, landed: Landed) -> None:
        from mobe.core.domain.cells.kinds.org.network.member_agents.exclusions import (
            OrgAgentExclusionStore,
            exclusions_path,
        )
        from mobe.identity import agent_id_for_entity_token

        path = exclusions_path(self.mobe_home)
        if not os.path.lexists(path):
            return
        agent_id = agent_id_for_entity_token(landed.entity_token)
        OrgAgentExclusionStore(self.mobe_home).remove_all_for_agent(agent_id)

    def activate(self, landed: Landed) -> None:
        activation = self._activation(landed)
        with self._lock:
            self._activations[(landed.name, landed.entity_token)] = activation
        activation.activate(landed.name, landed.entity_token)

    def deactivate(self, landed: Landed) -> None:
        with self._lock:
            activation = self._activations.pop((landed.name, landed.entity_token), None)
        (activation or self._activation(landed)).deactivate(
            landed.name, landed.entity_token
        )

    def save_stopped(self, landed, bundle_dir, request):
        if self._landing_state is None:
            raise TeleportError("TELEPORT_RUNTIME_UNSUPPORTED", "No desired-state authority for landing")
        if (
            getattr(request, "landing_mode", "stopped") == "dormant"
            and not _teleport_switch.terminal_agent_teleport_enabled()
        ):
            raise TeleportError(
                "TELEPORT_RUNTIME_UNSUPPORTED",
                "Terminal agent teleport is not enabled",
            )
        from mobe.core.engine.transfer.archive.bundle import load_manifest
        from mobe.core.engine.teleport.stream.sessions import (
            TRANSCRIPT,
            install_transcript,
            prepare_native_session,
        )

        manifest = load_manifest(bundle_dir)
        expected_refs = (request.session_ref,) if request.session_ref is not None else ()
        if manifest.session_refs != expected_refs or manifest.actor != landed.name:
            raise ValueError("Landed session differs from the bundle manifest")
        if manifest.identity.keys() - {"selection"}:
            raise ValueError("Unexpected launch identity in teleport bundle")
        selection = manifest.identity.get("selection")
        if selection is None and getattr(request, "landing_mode", "stopped") == "dormant":
            prepare_native_session(
                landed.harness, landed.home, landed.cwd, request.session_ref
            )
        spec = self._landing_state.prepare(landed, request, selection)
        if selection is not None:
            install_transcript(spec, landed.home, selection["transcript"])
        if (landed.home / TRANSCRIPT).exists():
            raise ValueError("Unexpected transcript staging file")
        self._landing_state.persist(landed, spec)

    def _activation(self, landed: Landed) -> RuntimeContextActivation:
        return RuntimeContextActivation(
            self._activation_registry,
            harnesses=(landed.harness,),
            tool_profile=None,
            base_environment=self._environment,
            cwd=str(landed.cwd),
            notice_reporter=self._notice_reporter,
        )


@dataclass
class TeleportTargetRuntime:
    service: TeleportTargetService
    receiver: StagingReceiver
    registration: Registration
    _closed: bool = field(default=False, repr=False)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.registration.close()
        finally:
            target = self.service
            target.close()


def start_teleport_target(
    session: TransportSession,
    *,
    host: RegistryTargetHost | Any,
    unpack_stream: UnpackStream,
    mobe_home: str | os.PathLike[str],
    state_dir: str | os.PathLike[str] | None = None,
    routines: TargetRoutines | None = None,
    key_space: KeySpace | None = None,
) -> TeleportTargetRuntime:
    receiver = StagingReceiver(staging_root(mobe_home, state_dir))
    receiver.purge()
    _ensure_private_teleport_dir(mobe_home, state_dir, receiver.root)
    shutil.rmtree(landing_root(mobe_home, state_dir), ignore_errors=True)
    target = TeleportTargetService(
        host=host,
        receiver=receiver,
        unpack_stream=unpack_stream,
        routines=routines,
        key_space=key_space,
    )
    try:
        registration = bind_target_service(session, target, key_space=key_space)
    except BaseException:
        target.close()
        raise
    return TeleportTargetRuntime(service=target, receiver=receiver, registration=registration)
