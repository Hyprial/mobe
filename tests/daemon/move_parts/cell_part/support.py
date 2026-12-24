"""Two devices with real registries, and an agent whose Cell is on the first one."""

import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from mobe.core.app.composition.harness_homes import harness_homes
from mobe.core.domain.cells.kinds.agent.registry._core import AgentRegistry
from mobe.core.domain.cells.model import Cell, CellBinding, CellMember, CellPermissions, CellScope
from mobe.core.domain.cells.move import CellMovePart
from mobe.core.runtime.agent.interface import DesiredStateStore, ModelMovePart
from mobe.core.runtime.harness.move import HarnessMovePart
from mobe.core.runtime.ports.interface import MovingCell
from tests.daemon.cells.runtime.cell_runtime_support import ALICE

KEY, LOGIN = "synthetic-key-0123456789", "synthetic-login-0123456789"


def device(root, name):
    home = root / name
    home.mkdir(mode=0o700)
    registry = AgentRegistry(root / f"{name}.sqlite3", owner="alice", machine=name, mobe_home=home)
    others = HarnessMovePart(harness_homes(), {}, Path("/no-such-home"), lambda spec: False), ModelMovePart(DesiredStateStore(root / f"{name}.json"), lambda: ())
    documents = {}
    return SimpleNamespace(home=home, registry=registry, documents=documents, others=others,
                           part=CellMovePart(home, registry, documents.get, others))


def document(agent, **changes):
    return replace(Cell(
        cell_id=agent.cell_id, kind="agent", authority=ALICE, scope=CellScope.of_org(),
        binding=CellBinding.subject(agent.agent_id), name=agent.actor, revision=7,
        members=(CellMember(agent.uri, "harness"), CellMember("helper", "harness"), CellMember("chat", "adapter")),
        permissions=CellPermissions.of(read=["*"], write=[agent.uri, "user:alice"]),
        params={
            "agent.device": agent.machine, "cell.entry": agent.uri, "cell.failOpen": agent.uri, "note": f"not {agent.uri} alone",
            "cell.members": {agent.uri: {"kind": "pi", "model": "group/work"}, "helper": {"kind": "claude"}},
            "cell.connections": [{"from": agent.uri, "on": ["done"], "to": "helper"},
                                 {"from": "helper", "on": ["done"], "to": agent.uri}],
        }), **changes)


def devices(root):
    root = root.resolve()
    old, new = device(root, "old"), device(root, "new")
    agent = old.registry.create("worker", cwd=str(old.home / "agents/worker/workspace"))
    old.documents[agent.cell_id] = document(agent)
    home = old.home / "agents/worker"
    arriving = new.home / "agents/worker"
    arriving.mkdir(parents=True, mode=0o700)
    address = agent.uri.replace(":old:", ":new:")
    return SimpleNamespace(
        old=old, new=new, agent=agent, address=address,
        source=MovingCell(home, (), agent_id=agent.agent_id, cell_id=agent.cell_id),
        target=MovingCell(arriving, (), moved=((str(home), str(arriving)),), arriving=True, addresses=((agent.uri, address),),
                          agent_id=agent.agent_id, cell_id=agent.cell_id))


def write(home, name, text="{}\n"):
    path = home / name
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(text)
    path.chmod(0o600)
    return path


def move(pair):
    pair.new.part.land(pair.target, pair.old.part.export(pair.source))


def everything(root):
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file() and not path.is_symlink()}


UNREADABLE = not hasattr(os, "geteuid") or os.geteuid() == 0
