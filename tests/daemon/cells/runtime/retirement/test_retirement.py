"""Exercise the registry and document pass on independent replicated stores."""

import json
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.wiring import _RegistryHolder
from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.documents import CellDocuments
from mobe.core.domain.cells.interface import CELL_PATH_RULES
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.runtime.agents import register_agents
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.runtime.ports import StorageError
from mobe.identity import AgentRegistry, DestroyAgentCommand, org_space_name
from mobe.kernel import LifecycleMutationRequest
from tests.daemon.cells.runtime.cell_runtime_support import (
    ORG,
    runtime,
    write_as_older_release,
)
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node


def path(a):
    return cell_path("agent", a.cell_id, OWNER)


def read(fs, sid, a):
    return decode(fs.read_text(sid, path(a))[0])


def missing(fs, sid, target):
    assert not any(
        row.path == target and not row.deleted
        for row in fs.listdir(sid, "id:root", recursive=True)
    )


def remove(reg, a, reason):
    if reason == "destroyed":
        assert reg.destroy(a.actor, cleanup_reason="destroyed")
    elif reason == "rollback":
        reg.destroy_landing_home(a.actor, expected_entity_token=a.entity_token)
    elif reason == "rotate":
        reg.rotate_secret_authority(a.actor)
    else:
        command = DestroyAgentCommand("remove", a.actor, cleanup_reason=reason)
        assert reg.apply_lifecycle(
            LifecycleMutationRequest("remove", "op:forward:1", "op", None, command)
        )[0].changed


@contextmanager
def open_world(tmp_path):
    owner = Node(OWNER, "origin", path_rules=CELL_PATH_RULES)
    nodes = [owner]
    regs = []
    runtimes = []
    try:
        fs = owner.fs
        sid = fs.create_space(ORG).space_id
        fs.invite(sid, "user:member", "rw")
        member = clone_node(
            owner, sid, "user:member", "reader", path_rules=CELL_PATH_RULES
        )
        nodes.append(member)
        peer = clone_node(owner, sid, OWNER, "second", path_rules=CELL_PATH_RULES)
        nodes.append(peer)
        cluster = Cluster(sid, nodes)
        cluster.settle()

        def registry(name="agents", device="node"):
            r = AgentRegistry(tmp_path / name, owner="owner", machine=device)
            regs.append(r)
            return r

        def start(reg, name="cache", store=fs):
            holder = _RegistryHolder(reg)
            rt, log = runtime(
                tmp_path,
                store,
                name=name,
                agent_holder=holder,
                documents=CellDocuments(store, OWNER),
            )
            runtimes.append(rt)
            return rt, log

        reg = registry()
        rt, log = start(reg)

        def publish(agent, rt=rt):
            register_agents(rt, [agent])
            rt.run_once()
            assert agent.cell_id not in rt.dirty()
            cluster.settle()

        a = reg.create("worker")
        publish(a)
        assert read(peer.fs, sid, a).members
        yield SimpleNamespace(
            fs=fs,
            peer=peer.fs,
            member=member.fs,
            sid=sid,
            reg=reg,
            rt=rt,
            a=a,
            log=log,
            registry=registry,
            start=start,
            publish=publish,
            sync=cluster.settle,
        )
    finally:
        for rt in runtimes:
            rt.close()
        for reg in regs:
            reg.close()
        for node in nodes:
            node.close()


@pytest.fixture
def world(tmp_path):
    with open_world(tmp_path) as opened:
        yield opened


def test_restart_offline_then_compact_only_existing_documents(world, monkeypatch):
    w = world
    a = w.a
    old = read(w.fs, w.sid, a)
    with monkeypatch.context() as m:

        def down(*args, **kw):
            raise StorageError("offline")

        m.setattr(w.fs, "spaces", down)
        w.reg.destroy(a.actor, cleanup_reason="destroyed")
        original = w.reg.cell_cleanups()
        w.rt.close()
        w.reg.close()
        reg = w.registry()
        rt, log = w.start(reg)
        rt.run_once()
        assert read(w.peer, w.sid, a) == old
    new = reg.create(a.actor)
    w.publish(new, rt)
    doc = read(w.peer, w.sid, a)
    assert (
        doc.retired and doc.revision > old.revision and not doc.name and not doc.members
    )
    assert dict(doc.params) == {"agent.device": "node"}
    assert rt.lookup(a.cell_id) == doc
    assert read(w.member, w.sid, a) == doc
    assert not read(w.peer, w.sid, new).retired
    later = w.fs.create_space(org_space_name("group-later")).space_id
    for _ in range(3):
        rt.run_once()
    missing(w.fs, later, path(a))
    assert reg.cell_cleanups() == original and read(w.fs, w.sid, a) == doc
    assert "cell.pass_failed" not in log.names()


@pytest.mark.parametrize("reason", ["moved", None, "rollback", "rotate"])
def test_withdrawal_and_return(world, reason):
    w = world
    remove(w.reg, w.a, reason)
    w.rt.run_once()
    w.sync()
    missing(w.peer, w.sid, path(w.a))
    missing(w.member, w.sid, path(w.a))
    assert w.rt.lookup(w.a.cell_id) and w.reg.cell_cleanups()
    returned = w.reg.require("worker") if reason == "rotate" else w.reg.create("worker")
    assert returned.agent_id != w.a.agent_id
    w.publish(returned)
    assert not read(w.peer, w.sid, returned).retired
    missing(w.fs, w.sid, path(w.a))


def test_same_id_cancels_and_revives(world):
    w = world
    w.reg.destroy("worker", cleanup_reason="destroyed")
    w.rt.run_once()
    assert read(w.fs, w.sid, w.a).retired
    same = w.reg.create("worker", entity_token=w.a.entity_token)
    assert not w.reg.cell_cleanups()
    register_agents(w.rt, [same])
    for _ in range(3):
        w.rt.run_once()
    w.sync()
    assert not read(w.peer, w.sid, same).retired
    assert w.log.names() == []


def test_a_destroyed_agent_is_not_revived_from_an_old_snapshot(world):
    w = world
    w.reg.destroy("worker", cleanup_reason="destroyed")
    w.rt.run_once()
    gone = w.rt.lookup(w.a.cell_id)
    assert gone.retired
    with pytest.raises(CellError) as refused:
        register_agents(w.rt, [w.a])
    assert refused.value.code == "not-authority"
    for _ in range(3):
        w.rt.run_once()
    w.sync()
    assert w.rt.lookup(w.a.cell_id) == gone
    assert read(w.peer, w.sid, w.a).retired


@pytest.mark.parametrize("restore", ["empty", "present"])
def test_backup_without_cleanup_never_erases(world, restore):
    w = world
    old = read(w.fs, w.sid, w.a)
    restored = w.registry("backup")
    if restore == "present":
        restored.save(w.a)
    rt, _ = w.start(restored, "restored")
    for _ in range(3):
        rt.run_once()
    assert read(w.fs, w.sid, w.a) == old


@pytest.mark.parametrize("layout", ["old", "excluded", "both"])
def test_layout_and_exclusion(world, layout):
    w = world
    old = cell_path("agent", w.a.cell_id)
    if layout != "excluded":
        write_as_older_release(w.fs, w.sid, old, encode(read(w.fs, w.sid, w.a)), OWNER)
    if layout == "old":
        w.fs.remove(
            w.sid, path(w.a), expect_version=w.fs.stat(w.sid, path(w.a)).version
        )
    if layout == "excluded":
        w.rt._agents.publication.exclusions = lambda aid: (w.sid,)
    w.reg.destroy("worker", cleanup_reason="destroyed")
    for _ in range(2):
        w.rt.run_once()
    w.sync()
    missing(w.peer, w.sid, old)
    if layout == "both":
        assert read(w.peer, w.sid, w.a).retired
    else:
        missing(w.peer, w.sid, path(w.a))


@pytest.mark.parametrize("fault", ["device", "token", "active", "unreadable", "read"])
def test_bad_agent_repeats_without_stopping_others(world, monkeypatch, fault):
    w = world
    other = w.reg.create("other")
    w.publish(other)
    doc = read(w.fs, w.sid, w.a)
    if fault == "device":
        doc = replace(doc, params={"agent.device": "second"})
        w.fs.write_text(
            w.sid,
            path(w.a),
            encode(doc),
            expect_version=w.fs.stat(w.sid, path(w.a)).version,
        )
    w.reg.destroy("worker", cleanup_reason="destroyed")
    w.reg.destroy("other", cleanup_reason="destroyed")
    if fault == "token":
        with w.reg._db:
            w.reg._db.execute(
                "UPDATE lifecycle_resources SET payload=json_set(payload,'$.entityToken',?) WHERE resource_key=?",
                (other.entity_token, "agent-cell-cleanup:" + w.a.agent_id),
            )
    if fault == "active":
        row = w.reg._db.execute(
            "SELECT * FROM lifecycle_resources WHERE resource_key=?",
            ("agent-cell-cleanup:" + w.a.agent_id,),
        ).fetchone()
        w.reg.save(w.a)
        with w.reg._db:
            w.reg._db.execute(
                "INSERT INTO lifecycle_resources VALUES(?,?,?,?)", tuple(row)
            )
    if fault == "unreadable":
        orig = w.fs.read_text_snapshot
        target = "id:" + w.fs.stat(w.sid, path(w.a)).node_id

        def broken(sid, ref, *args, **kw):
            if ref == target:
                raise StorageError("offline")
            return orig(sid, ref, *args, **kw)

        monkeypatch.setattr(w.fs, "read_text_snapshot", broken)
    if fault == "read":
        original = w.reg.cleanup_current

        def fail(record):
            if record.agent_id == w.a.agent_id:
                raise OSError
            return original(record)

        monkeypatch.setattr(w.reg, "cleanup_current", fail)
    for _ in range(3):
        w.rt.run_once()
    w.sync()
    assert read(w.peer, w.sid, w.a) == doc
    assert read(w.peer, w.sid, other).retired
    assert w.log.names().count("cell.cleanup_deferred") == 1
    assert "cell.pass_failed" not in w.log.names()


def test_interrupted_blank_and_resume(world, monkeypatch):
    w = world
    remove(w.reg, w.a, "moved")
    with monkeypatch.context() as m:

        def fail(*args, **kwargs):
            raise StorageError("offline")

        m.setattr(w.fs, "remove", fail)
        w.rt.run_once()
        assert json.loads(w.fs.read_text(w.sid, path(w.a))[0]) == {}
        assert w.rt._cache.withdrawals()
    w.rt.close()
    rt, _ = w.start(w.reg)
    rt.run_once()
    w.sync()
    missing(w.peer, w.sid, path(w.a))
    assert not rt._cache.withdrawals()


def test_registration_between_blank_and_remove(world, monkeypatch):
    w = world
    remove(w.reg, w.a, "moved")
    orig = w.fs.write_text

    def take_over(*args, **kwargs):
        assert not w.rt._lock._is_owned() and not w.reg._db.in_transaction
        assert kwargs["expect_version"]
        result = orig(*args, **kwargs)
        w.reg.save(w.a)
        return result

    with monkeypatch.context() as m:
        m.setattr(w.fs, "write_text", take_over)
        w.rt.run_once()
    assert not w.reg.cell_cleanups()
    assert json.loads(w.fs.read_text(w.sid, path(w.a))[0]) == {}
    for _ in range(2):
        w.rt.run_once()
    w.sync()
    assert read(w.member, w.sid, w.a).members and not w.rt._cache.withdrawals()
    assert w.log.names() == ["cell.cleanup_deferred"]


def test_copied_home_and_other_device(world):
    w = world
    second = w.registry("second", "second")
    b = second.create("other")
    peer, _ = w.start(second, "second-cache", w.peer)
    w.publish(b, peer)
    copied = w.registry("copy")
    copied.save(w.a)
    rt, log = w.start(copied, "copy-cache", w.peer)
    w.publish(w.a, rt)
    w.reg.destroy("worker", cleanup_reason="destroyed")
    w.rt.run_once()
    w.sync()
    assert read(w.peer, w.sid, w.a).retired
    for _ in range(3):
        rt.run_once()
    w.sync()
    assert not read(w.fs, w.sid, w.a).retired
    assert "cell.holder_conflict" in log.names()
    assert read(w.fs, w.sid, b).param("agent.device") == "second"
