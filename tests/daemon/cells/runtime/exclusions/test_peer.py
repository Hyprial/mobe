"""Separate stores of one account, with a peer still using the generic merge."""

from collections import Counter
from contextlib import ExitStack

from mobe.core.domain.cells.documents import CellDocuments

import pytest

from mobe.core.domain.cells.interface import CELL_PATH_RULES
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.runtime.ports import StorageError
from mobe.identity import org_space_name
from tests.daemon.cells.runtime.cell_runtime_support import ORG, runtime
from tests.daemon.cells.runtime.holder.test_rows import CID, SPEC
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node

from .test_publication import Holder


def test_two_devices_with_legacy_reader_and_two_organizations(tmp_path):
    with ExitStack() as stack:
        owner = Node(OWNER, "primary", path_rules=CELL_PATH_RULES)
        stack.callback(owner.close)
        sid = owner.fs.create_space(org_space_name(ORG)).space_id
        peer = clone_node(owner, sid, OWNER, "peer", path_rules=CELL_PATH_RULES)
        stack.callback(peer.close)
        cluster = Cluster(sid, [owner, peer])
        other = owner.fs.create_space(org_space_name("group-other")).space_id
        policy = Holder()
        holder, log = runtime(tmp_path, owner.fs, agent_holder=policy)
        stack.callback(holder.close)
        reader, peer_log = runtime(tmp_path, peer.fs, name="reader.sqlite3")
        stack.callback(reader.close)
        path = cell_path("agent", CID, OWNER)
        c = holder.ensure(SPEC)
        holder.run_once()
        cluster.settle()
        reader.run_once()
        assert reader.lookup(CID) == c
        before = owner.fs.stat(other, path).version
        policy.excluded.add(sid)
        holder.run_once()
        cluster.settle()
        reader.run_once()
        cluster.settle()
        for fs in (owner.fs, peer.fs):
            with pytest.raises(StorageError):
                fs.stat(sid, path)
        assert owner.fs.stat(other, path).version == before
        assert not reader.dirty()
        policy.excluded.clear()
        edit = holder.update(CID, name="visible again")
        for _ in range(3):
            holder.run_once()
            cluster.settle()
            reader.run_once()
        assert reader.lookup(CID) == edit and not holder.dirty()
        assert "cell.document_rejected" not in peer_log.names()
        assert "cell.pass_failed" not in log.names() + peer_log.names()


def test_hour_of_older_device_repair(tmp_path, monkeypatch):
    with ExitStack() as stack:
        owner = Node(OWNER, "primary", path_rules=CELL_PATH_RULES)
        stack.callback(owner.close)
        sid = owner.fs.create_space(org_space_name(ORG)).space_id
        peer = clone_node(owner, sid, OWNER, "peer", path_rules=CELL_PATH_RULES)
        stack.callback(peer.close)
        cluster = Cluster(sid, [owner, peer])
        other = owner.fs.create_space(org_space_name("group-other")).space_id
        policy = Holder()
        now = 0

        def device(node, name, registry):
            rt, log = runtime(
                tmp_path,
                node.fs,
                name=name,
                agent_holder=registry,
                monotonic_ms=lambda: now * 1000,
                documents=CellDocuments(node.fs, OWNER, monotonic=lambda: now),
            )
            stack.callback(rt.close)
            return rt, log

        holder, log = device(owner, "primary.db", policy)
        older, old_log = device(peer, "older.db", None)
        cell = holder.ensure(SPEC)
        holder.run_once()
        cluster.settle()
        older.run_once()
        assert older.lookup(CID) == cell
        path = cell_path("agent", CID, OWNER)
        before = owner.fs.stat(other, path).version
        counts = Counter()

        def track(fs, label):
            write = fs.write_text

            def record(space, node, content, **kwargs):
                result = write(space, node, content, **kwargs)
                counts[label if space == sid else "other"] += 1
                return result

            monkeypatch.setattr(fs, "write_text", record)

        track(owner.fs, "holder")
        track(peer.fs, "older")
        policy.excluded.add(sid)
        for now in range(0, 3600, 5):
            holder.run_once()
            if not now:
                with pytest.raises(StorageError):
                    owner.fs.stat(sid, path)
            cluster.deliver()
            older.run_once()
            cluster.deliver()
            if not now:
                assert owner.fs.stat(sid, path)
        print(
            f"hour holder={counts['holder']} older={counts['older']} other={counts['other']}"
        )
        assert "cell.pass_failed" not in log.names() + old_log.names()
        assert owner.fs.stat(other, path).version == before and not counts["other"]
        assert 1 < counts["older"] <= counts["holder"] < 30
        policy.excluded.clear()
        holder.run_once()
        holder.run_once()
        assert owner.fs.stat(sid, path)
        policy.excluded.add(sid)
        holder.run_once()
        with pytest.raises(StorageError):
            owner.fs.stat(sid, path)
