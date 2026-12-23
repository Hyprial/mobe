# Decisions:
# - Phase D, package T2: ``test_d3_liveliness_flicker_settles_holder_and_fetches_blob``
#   runs on ``OrgFsRuntime`` over loopback Zenoh.  Its hand-written
#   withdraw announce carries ``protocol: 3``, and the forced fetch failure
#   raises the sync package's ``SyncError`` (the state runtime catches that,
#   not the journal's ``StoreError``).  ``test_d5...`` passes on both runtimes
#   and keeps ``OrgFsRuntime``, which package S points at the new runtime.
# - S6 slice A4 (2026-12-22): both loopback tests run on python and rust
#   through ``open_transport_session``;
#   ``test_d3_liveliness_flicker_settles_holder_and_fetches_blob`` also covers
#   both mixed python/rust directions.
"""Loopback coverage for OrgFS holder settlement under liveliness flicker."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import json
import threading
import time

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.sync import SyncError
from mobe.core.edge.adapters.transport.transport import KeySpace
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def isolated_orgfs_environment(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")


def _eventually(action, *, timeout: float = 8.0):
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return action()
        except (OrgFsError, AssertionError) as exc:
            last_error = exc
            time.sleep(0.05)
    if last_error is not None:
        raise last_error
    raise AssertionError("condition did not become true")


def _assert_true(value):
    assert value
    return value


def _assert_equal(actual, expected):
    assert actual == expected
    return actual


@pytest.mark.parametrize(
    ("owner_impl", "reader_impl"),
    [
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def test_d3_liveliness_flicker_settles_holder_and_fetches_blob(
    tmp_path, monkeypatch: pytest.MonkeyPatch, owner_impl: str, reader_impl: str
) -> None:
    """D3: announce after liveliness but before the shared verdict must settle."""

    endpoint = free_endpoint()
    owner_transport = open_transport_session(owner_impl, listen=(endpoint,))
    try:
        reader_transport = open_transport_session(reader_impl, connect=(endpoint,))
    except BaseException:
        owner_transport.close()
        raise
    wait_pair_connected(owner_transport, reader_transport)
    device_owners = {"node-a": "user:owner", "node-b": "user:reader"}
    owner = OrgFsRuntime(tmp_path / "owner", node_id="node-a", author="user:owner", device_owner_hint=device_owners.get, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    events: list[tuple[str, str, dict[str, object]]] = []
    reader = OrgFsRuntime(
        tmp_path / "reader",
        node_id="node-b",
        author="user:reader",
        device_owner_hint=device_owners.get,
        logger=lambda level, event, **fields: events.append((level, event, fields)),
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    owner_token = reader_token = None
    try:
        owner.bind_transport(owner_transport, supplier_online=lambda _node: True)
        live = {"node-a": True}
        reader.bind_transport(
            reader_transport,
            supplier_online=lambda node: live.get(node, False),
        )
        owner_token = owner_transport.declare_liveliness(
            KeySpace().actor_liveliness("node-a")
        )
        reader_token = reader_transport.declare_liveliness(
            KeySpace().actor_liveliness("node-b")
        )

        space = owner.facade.create_space("flicker-blob")
        owner.facade.invite(space.space_id, "user:reader", "rw")
        _eventually(lambda: reader.facade.join(space.space_id))
        _eventually(
            lambda: _assert_true(
                "node-a" in reader._holder_snapshot(space.space_id)
            )
        )

        owner_transport.put(
            KeySpace().orgfs_announce("node-a"),
            json.dumps(
                {
                    "schemaVersion": 1,
                    "type": "orgfs-announce",
                    "protocol": 3,
                    "node": "node-a",
                    "durable": True,
                    "spaces": [],
                }
            ).encode(),
        )
        _eventually(
            lambda: _assert_equal(reader._holder_snapshot(space.space_id), ())
        )

        live["node-a"] = False
        owner_token.close()
        owner_token = None
        blob = b"flicker-blob-content"
        written = owner.facade.write_bytes(space.space_id, "artifact.bin", blob)
        assert written.blob_hash is not None
        assert not reader.blobs.has(written.blob_hash)

        liveliness_processed = threading.Event()
        announce_processed = threading.Event()
        original_liveliness = reader._apply_liveliness_command
        original_announce = reader._apply_announcement_command

        def observe_liveliness(sample):
            try:
                return original_liveliness(sample)
            finally:
                liveliness_processed.set()

        def observe_announce(sample):
            try:
                return original_announce(sample)
            finally:
                announce_processed.set()

        monkeypatch.setattr(reader, "_apply_liveliness_command", observe_liveliness)
        monkeypatch.setattr(reader, "_apply_announcement_command", observe_announce)

        owner_token = owner_transport.declare_liveliness(
            KeySpace().actor_liveliness("node-a")
        )
        assert liveliness_processed.wait(2.0)
        owner._announce_all()
        assert announce_processed.wait(2.0)
        live["node-a"] = True

        _eventually(
            lambda: _assert_true(
                "node-a" in reader._holder_snapshot(space.space_id)
            ),
            timeout=1.0,
        )
        assert reader.fetch_blob(space.space_id, written.blob_hash) == blob
        assert not [item for item in events if item[1].endswith("blob-fetch-failed")]

        reader_mesh = reader._meshes[space.space_id]

        def timed_out_fetch(_supplier, _digest, *, timeout=3.0, size_hint=None):
            del timeout, size_hint
            raise SyncError("blob-unavailable", "blob supplier did not answer")

        monkeypatch.setattr(reader_mesh, "fetch_blob", timed_out_fetch)
        with pytest.raises(OrgFsError, match="blob-unavailable"):
            reader.fetch_blob(space.space_id, "0" * 64)
        assert any(
            level == "warn"
            and event == "orgfs.content.blob-fetch-failed"
            and fields["reason"] == "blob-unavailable"
            and fields["digest"] == "0" * 64
            for level, event, fields in events
        )
    finally:
        reader.close()
        owner.close()
        for registration in (reader_token, owner_token):
            if registration is not None:
                registration.close()
        reader_transport.close()
        owner_transport.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_d5_agent_liveliness_has_no_effect_before_host_syncs_over_loopback(
    tmp_path, monkeypatch: pytest.MonkeyPatch, impl: str
) -> None:
    """D5: only a host token may drive OrgFS announce and sync effects."""

    endpoint = free_endpoint()
    owner_transport = open_transport_session(impl, listen=(endpoint,))
    try:
        reader_transport = open_transport_session(impl, connect=(endpoint,))
    except BaseException:
        owner_transport.close()
        raise
    wait_pair_connected(owner_transport, reader_transport)
    device_owners = {"node-owner": "user:owner", "node-reader": "user:reader"}
    owner = OrgFsRuntime(
        tmp_path / "owner", node_id="node-owner", author="user:owner",
        device_owner_hint=device_owners.get,
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    reader = OrgFsRuntime(
        tmp_path / "reader", node_id="node-reader", author="user:reader",
        device_owner_hint=device_owners.get,
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    agent = "agent:owner@example.com:node-owner:worker"
    agent_key = KeySpace().actor_liveliness(agent)
    host_key = KeySpace().actor_liveliness("node-owner")
    effects_by_key: dict[str, tuple[str, ...]] = {}
    agent_processed = threading.Event()
    host_processed = threading.Event()
    announced: list[bool] = []
    scheduled: list[str] = []
    agent_token = host_token = None
    try:
        owner.bind_transport(owner_transport, supplier_online=lambda _node: True)
        reader.bind_transport(reader_transport, supplier_online=lambda _node: True)
        space = owner.facade.create_space("team")
        owner.facade.invite(space.space_id, "user:reader", "rw")

        # Re-announce on every join attempt: a single announce can beat the
        # reader's announce subscription and is never re-sent, which would fail
        # this setup rather than D5 itself.  That product race is pinned by
        # test_join_recovers_when_create_time_announce_is_lost (80a6e231).
        def announce_and_join():
            owner._announce_all()
            return reader.facade.join(space.space_id)

        _eventually(announce_and_join)
        _eventually(
            lambda: _assert_true(
                "node-owner" in reader._holder_snapshot(space.space_id)
            )
        )

        original_apply = reader._apply_liveliness_command

        def observe_apply(sample):
            effects = original_apply(sample)
            effects_by_key[sample.key] = tuple(effect.action for effect in effects)
            if sample.key == agent_key:
                agent_processed.set()
            elif sample.key == host_key:
                host_processed.set()
            return effects

        monkeypatch.setattr(reader, "_apply_liveliness_command", observe_apply)
        mesh = reader._meshes[space.space_id]
        original_announce = reader._announce_all
        original_schedule = mesh.schedule_sync_from

        def observe_announce() -> None:
            announced.append(True)
            original_announce()

        def observe_schedule(peer: str) -> bool:
            scheduled.append(peer)
            return original_schedule(peer)

        monkeypatch.setattr(reader, "_announce_all", observe_announce)
        monkeypatch.setattr(mesh, "schedule_sync_from", observe_schedule)

        agent_token = owner_transport.declare_liveliness(agent_key)
        assert agent_processed.wait(2.0)
        assert effects_by_key[agent_key] == ()
        assert announced == []
        assert scheduled == []
        assert agent not in reader._lively_peers

        host_token = owner_transport.declare_liveliness(host_key)
        assert host_processed.wait(2.0)
        assert effects_by_key[host_key] == ("announce", "sync")
        _eventually(lambda: _assert_equal(scheduled, ["node-owner"]))
        assert announced == [True]
        assert "node-owner" in reader._lively_peers
    finally:
        reader.close()
        owner.close()
        for registration in (host_token, agent_token):
            if registration is not None:
                registration.close()
        reader_transport.close()
        owner_transport.close()
