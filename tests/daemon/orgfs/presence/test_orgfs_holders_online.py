"""holders_online regressions: live presence of announced holders, not probe cache.

Decision record (S6 slice A4, 2026-12-22):
- The three loopback tests run on python and rust through
  ``open_transport_session``; ``test_online_holding_peer_is_listed_and_drops_when_offline``
  also covers both mixed python/rust directions.
- ``test_agent_liveliness_is_not_tracked_but_host_is`` calls
  ``_on_peer_liveliness`` directly and never opens a transport session.
"""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import time

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.adapters.transport.transport import KeySpace, TransportSample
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
        except (AssertionError, OrgFsError) as error:
            last_error = error
            time.sleep(0.05)
    if last_error is not None:
        raise last_error
    raise AssertionError("condition did not become true")


def _assert_equal(actual, expected):
    assert actual == expected
    return actual


def _loopback_pair(tmp_path, *, owner_impl: str, peer_impl: str):
    endpoint = free_endpoint()
    owner_transport = open_transport_session(owner_impl, listen=(endpoint,))
    try:
        peer_transport = open_transport_session(peer_impl, connect=(endpoint,))
    except BaseException:
        owner_transport.close()
        raise
    wait_pair_connected(owner_transport, peer_transport)
    device_owners = {"node-owner": "user:owner", "node-peer": "user:peer"}
    owner = OrgFsRuntime(tmp_path / "owner", node_id="node-owner", author="user:owner", device_owner_hint=device_owners.get, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    peer = OrgFsRuntime(tmp_path / "peer", node_id="node-peer", author="user:peer", device_owner_hint=device_owners.get, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    owner.bind_transport(owner_transport, supplier_online=lambda _node: True)
    peer.bind_transport(
        peer_transport,
        supplier_online=lambda _node: True,
        holder_candidates=lambda: ("node-owner",),
    )
    return owner, peer, owner_transport, peer_transport


@pytest.mark.parametrize(
    ("owner_impl", "peer_impl"),
    [
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def test_online_holding_peer_is_listed_and_drops_when_offline(
    tmp_path, owner_impl: str, peer_impl: str
) -> None:
    owner, peer, owner_transport, peer_transport = _loopback_pair(
        tmp_path, owner_impl=owner_impl, peer_impl=peer_impl
    )
    peer_token = peer_transport.declare_liveliness(
        KeySpace().actor_liveliness("node-peer")
    )
    try:
        space = owner.facade.create_space("holders online peer")
        owner.facade.invite(space.space_id, "user:peer", "rw")
        owner._announce_all()
        _eventually(lambda: peer.facade.join(space.space_id))
        peer._announce_all()

        _eventually(
            lambda: _assert_equal(
                "node-peer" in owner.status(space.space_id).holders_online,
                True,
            )
        )

        peer_token.close()

        _eventually(
            lambda: _assert_equal(
                "node-peer" in owner.status(space.space_id).holders_online,
                False,
            )
        )
    finally:
        peer_token.close()
        peer.close()
        owner.close()
        peer_transport.close()
        owner_transport.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_peer_that_never_announced_the_space_is_not_listed(tmp_path, impl: str) -> None:
    owner, peer, owner_transport, peer_transport = _loopback_pair(
        tmp_path, owner_impl=impl, peer_impl=impl
    )
    peer_token = peer_transport.declare_liveliness(KeySpace().actor_liveliness("node-peer"))
    try:
        space = owner.facade.create_space("holders online non-holder")
        owner._announce_all()
        _eventually(lambda: _assert_equal("node-peer" in owner._lively_peers, True))

        status = owner.status(space.space_id)
        assert "node-peer" not in status.holders_online
    finally:
        peer_token.close()
        peer.close()
        owner.close()
        peer_transport.close()
        owner_transport.close()


def test_agent_liveliness_is_not_tracked_but_host_is(tmp_path) -> None:
    """Non-host negative control for the host-only liveliness settlement."""

    owner = OrgFsRuntime(tmp_path / "owner", node_id="node-owner", author="user:owner", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        agent_key = KeySpace().actor_liveliness("agent:owner-lin:machine:worker")
        host_key = KeySpace().actor_liveliness("node-peer")

        owner._on_peer_liveliness(TransportSample(agent_key, b""))
        assert "agent:owner-lin:machine:worker" not in owner._lively_peers

        owner._on_peer_liveliness(TransportSample(host_key, b""))
        assert "node-peer" in owner._lively_peers

        owner._on_peer_liveliness(TransportSample(host_key, b"", kind="delete"))
        assert "node-peer" not in owner._lively_peers
    finally:
        owner.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_late_announce_after_liveliness_delete_does_not_resurrect_peer(
    tmp_path, impl: str
) -> None:
    """An announce applied after the peer's liveliness delete must not make an
    offline peer look online (CI 38513: re-announce raced the delete)."""

    owner, peer, owner_transport, peer_transport = _loopback_pair(
        tmp_path, owner_impl=impl, peer_impl=impl
    )
    peer_token = peer_transport.declare_liveliness(
        KeySpace().actor_liveliness("node-peer")
    )
    try:
        space = owner.facade.create_space("holders online late announce")
        owner.facade.invite(space.space_id, "user:peer", "rw")
        owner._announce_all()
        _eventually(lambda: peer.facade.join(space.space_id))
        peer._announce_all()
        _eventually(
            lambda: _assert_equal(
                "node-peer" in owner.status(space.space_id).holders_online, True
            )
        )

        peer_token.close()
        _eventually(lambda: _assert_equal("node-peer" in owner._lively_peers, False))
        # Model the late announce deterministically: the holder hint comes back
        # after the delete settled, exactly what an in-flight announce does.
        with owner._pending_announces_lock:
            owner._holders.setdefault(space.space_id, set()).add("node-peer")

        assert "node-peer" not in owner.status(space.space_id).holders_online
    finally:
        peer_token.close()
        peer.close()
        owner.close()
        peer_transport.close()
        owner_transport.close()
