# Decision record (file header; no inline comments by repository rule):
# - One move through the real source host, link, chunk staging, bundle, agent
#   registry and target host.  Only the transport is a direct call, and the
#   lifecycle, the binding store and the harness activation are stand-ins.
"""A complete agent move between two temporary homes for the launch folder tests."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.domain.cells.kinds.agent.registry._core import AgentRegistry
from mobe.core.edge.adapters.storage.bundle_stream.interface import unpack_stream
from mobe.core.engine.teleport.source import AgentTeleportService, TeleportLink
from mobe.core.engine.teleport.staging import StagingReceiver
from mobe.core.engine.teleport.target import TeleportTargetService
from mobe.core.engine.teleport.wiring.source import AppSourceHost, AppSourceRoutines
from mobe.core.engine.teleport.wiring.target import RegistryTargetHost
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.core.runtime.agent.interface import LogicalConfiguration
from mobe.core.runtime.ports.interface import binding_directory, claude_project_dir_name
from mobe.kernel import HarnessLaunchSpec

NAME = "w1"
OWNER = "owner-1"
HARNESSES = ("claude", "codex", "pi")
CURRENT = "550e8400-e29b-41d4-a716-446655440000"
OTHER = "6f1c9b3e-52a4-4d0e-9d5c-0b7f6d2a8e11"
OLD_ADDRESS = "http://127.0.0.1:1111"


def conversations(harness: str, cwd: str) -> dict[str, bytes]:
    """The conversation files of one launch folder, the current session included."""

    if harness == "claude":
        project = f"claude/projects/{claude_project_dir_name(cwd)}"
        return {
            f"{project}/{CURRENT}.jsonl": b'{"turn":"current"}\n',
            f"{project}/{OTHER}.jsonl": b'{"turn":"other"}\n',
            f"{project}/{CURRENT}/subagents/agent-1.jsonl": b'{"turn":"subagent"}\n',
            f"{project}/{CURRENT}/tool-results/r1.txt": b"a tool result\n",
            f"claude/projects/-elsewhere/{OTHER}.jsonl": b'{"turn":"elsewhere"}\n',
        }
    if harness == "codex":
        day = "sessions/2026/12/24/rollout-2026-12-24T10-00-0"
        return {
            f"{day}0-{CURRENT}.jsonl": b'{"turn":"current"}\n',
            f"{day}1-{OTHER}.jsonl": b'{"payload":{"source":{"subagent":"review"}}}\n',
            f"archived_sessions/rollout-2026-12-23T10-00-00-{OTHER}.jsonl": b'{"turn":"old"}\n',
        }
    header = {"type": "session", "version": 3, "cwd": cwd}
    return {
        f"sessions/2026-12-24_{ref}.jsonl": json.dumps({**header, "id": ref}).encode() + b'\n{"turn":"%s"}\n' % ref.encode()
        for ref in (CURRENT, OTHER)
    } | {"sessions/broken.jsonl": b"not a header\n"}


def settings(harness: str, model: str) -> dict[str, bytes]:
    values: dict[str, Any] = {
        "claude": {"claude/settings.json": {"model": model, "env": {"ANTHROPIC_BASE_URL": OLD_ADDRESS}}},
        "codex": {"models.json": {"models": [{"slug": model}]}, "config.toml": {"openai_base_url": OLD_ADDRESS}},
        "pi": {
            "agent/settings.json": {"defaultModel": model},
            "agent/models.json": {"providers": {"magpie": {"baseUrl": OLD_ADDRESS}}},
        },
    }[harness]
    return {name: json.dumps(value).encode() for name, value in values.items()}


def tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    }


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o600)
    return path


class RecordingLink(TeleportLink):
    """The real link; it keeps the stream and may change the receive answer."""

    def __init__(self, session: Any) -> None:
        super().__init__(session)
        self.streams: list[bytes] = []
        self.change_reply = lambda reply: reply

    def send(self, target_node, operation_id, path):
        self.streams.append(Path(path).read_bytes())
        return super().send(target_node, operation_id, path)

    def receive(self, target_node, request):
        return self.change_reply(super().receive(target_node, request))


@dataclass
class Move:
    source: Path
    target: Path
    spec: HarnessLaunchSpec
    service: AgentTeleportService
    link: RecordingLink
    registry: AgentRegistry
    landing: Any
    calls: list[Any] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    silent: set[str] = field(default_factory=set)
    on_stop: Any = None
    on_remove: Any = None
    app: Any = None
    grants: list[Any] = field(default_factory=list)

    def run(self, *, dry_run: bool = False) -> dict[str, Any]:
        return self.service.run(NAME, to="node-b", dry_run=dry_run)

    def folder(self, harness: str, model: str) -> Path:
        return binding_directory(_spec(harness, model, self.source), self.source)

    def landed_folder(self, harness: str, model: str) -> Path:
        return binding_directory(_spec(harness, model, self.target, "target"), self.target)

    def fill(self, harness: str, model: str) -> dict[str, bytes]:
        files = conversations(harness, str(self.source / "workspace")) | settings(harness, model)
        for name, data in files.items():
            write(self.folder(harness, model) / name, data)
        return files

    def kinds(self) -> list[Any]:
        return [operation.kind for operation in self.calls]

    def assert_source_kept(self, before: dict[str, bytes]) -> None:
        assert tree(self.source) == before
        assert LifecycleKind.REMOVE not in self.kinds()

    def assert_nothing_landed(self) -> None:
        assert not self.target.exists()
        assert not self.registry.exists(NAME)
        assert self.landing.persisted == []


def _spec(harness: str, model: str | None, home: Path, ref: str = "source") -> HarnessLaunchSpec:
    return HarnessLaunchSpec(
        harness, NAME, True, cwd=str(home / "workspace"), session_ref=CURRENT, model=model,
        model_binding=None if model is None else {"bindingRef": ref, "bindingRevision": 1},
    )


class Landing:
    """The binding store of the target: a new reference and a stopped record."""

    def __init__(self) -> None:
        self.persisted: list[HarnessLaunchSpec] = []
        self.before_placing = lambda home: None

    def prepare(self, landed, request, selection):
        self.before_placing(landed.home)
        assert request.session_ref == CURRENT
        return _spec(landed.harness, selection and selection["model"], landed.home, "target")

    def persist(self, landed, spec):
        self.persisted.append(spec)

    def undo_landing(self, registry, landed):
        registry.destroy_landing_home(landed.name, expected_entity_token=landed.entity_token)


def make_move(tmp_path: Path, harness: str, model: str | None) -> Move:
    source_root, target_root = tmp_path / "source", tmp_path / "target"
    source, target = (root / "agents" / NAME for root in (source_root, target_root))
    for path in (source_root, source_root / "agents", source, source / "workspace", target_root):
        path.mkdir(mode=0o700)
    write(source / "workspace/notes.txt", b"carried\n")
    spec = _spec(harness, model, source)
    active = [spec]
    row = SimpleNamespace(
        actor=NAME, uri="agent://owner-1/node-a/w1", entity_token="tok-1", agent_id="a." + "a" * 26
    )
    known = {NAME: row}
    move: Move

    def lifecycle(operation: Any, **_: Any) -> None:
        move.calls.append(operation)
        if operation.kind is LifecycleKind.DEACTIVATE:
            active.clear()
            if move.on_stop is not None:
                move.on_stop()
        elif operation.kind is LifecycleKind.CREATE:
            active[:] = [operation.target]
        elif operation.kind is LifecycleKind.REMOVE:
            if move.on_remove is not None:
                move.on_remove()
            known.clear()
            shutil.rmtree(source)

    binding = None if model is None else SimpleNamespace(
        agent_id=row.agent_id, member_id=row.uri,
        configuration=LogicalConfiguration(model, harness, "headless", "0" * 64),
    )
    grants: list[Any] = []
    app = SimpleNamespace(
        _agent_session_domains=SimpleNamespace(agent=SimpleNamespace(read_secret_inventory=lambda: grants)),
        node_id="node-a", owner=OWNER, mobe_home=source_root, state_dir=source_root / "state",
        agents=SimpleNamespace(get=known.get, require=known.__getitem__),
        desired_state=SimpleNamespace(load=lambda: DesiredState(harnesses=tuple(active))),
        _harnesses=SimpleNamespace(reconcile_session_refs=dict),
        _agent_registry=SimpleNamespace(home_receipt=lambda _: SimpleNamespace(path=str(source))),
        _routine_service=None, _require_resumable_session=lambda *_: None,
        _lifecycle_spec=lambda value: value, _run_lifecycle_operation=lifecycle,
        _teleport_source_binding=lambda _: binding,
    )
    source_host = AppSourceHost(app)
    source_host._adapter_bindings = lambda _: ()
    registry = AgentRegistry(
        target_root / "agents.sqlite3", owner=OWNER, machine="node-b", mobe_home=target_root
    )
    landing = Landing()
    host = RegistryTargetHost(
        node_id="node-b", owner=OWNER, registry=registry, mobe_home=target_root,
        runtime_available=lambda _: True, landing_state=landing,
    )
    host.activate = host.deactivate = lambda landed: None
    receiving = TeleportTargetService(
        host=host, receiver=StagingReceiver(target_root / "state/teleport/staging"), unpack_stream=unpack_stream
    )

    def query(key: str, payload: bytes, *, timeout: float) -> list[Any]:
        operation = next(part for part in key.split("/") if part in {"prepare", "chunk", "receive", "commit", "abort"})
        move.queries.append(operation)
        answers = receiving.handle_query(key, payload)
        return [] if operation in move.silent else [SimpleNamespace(payload=data) for _, data in answers]

    workdir = tmp_path / "work"
    workdir.mkdir()
    link = RecordingLink(SimpleNamespace(query=query))
    service = AgentTeleportService(
        source_host, AppSourceRoutines(app), link, workdir_root=workdir, new_operation_id=lambda: "op-1"
    )
    move = Move(source, target, spec, service, link, registry, landing, app=app, grants=grants)
    return move
