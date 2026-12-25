"""The target service over two real loopback transport sessions.

prepare, receive, commit and abort travel as raw protocol-encoded queries; the
stream is sent with the slice 2 ``send_stream``.  The target binds
``handle_query`` itself, because the bound handler refuses while teleport is
rebuilt.  Ports are dynamic and peer discovery is disabled, so the test never
reaches a daily daemon; every query carries a bounded timeout.

Decision record (S6 slice A3, 2026-12-22):
- ``mesh`` runs on python, rust, and both mixed python/rust directions through
  ``open_transport_session``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import time

import pytest

from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)

from ..support import teleport
from .support import (
    AGENT,
    CHUNK,
    NODE,
    SESSION,
    TARGET_URI,
    key,
    make_service,
    packed_bundle,
    prepare_request,
    protocol,
    receive_request,
)

QUERY_TIMEOUT = 10.0


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@pytest.fixture(
    scope="module",
    params=[
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def mesh(
    request: pytest.FixtureRequest, tmp_path_factory, _warm_native_transport
) -> Iterator[tuple[TransportSessionAuthority, TransportSessionAuthority]]:
    source_impl, target_impl = request.param
    patcher = pytest.MonkeyPatch()
    base = tmp_path_factory.mktemp("teleport-target-mesh")
    patcher.setenv("MOBE_HOME", str(base / "home"))
    patcher.setenv("HARNESS_STATE_DIR", str(base / "state"))
    patcher.setenv("MOBE_PEER_DISCOVERY", "0")
    patcher.delenv("MOBE_TRANSPORT_IMPL", raising=False)
    endpoint = free_endpoint()
    target_transport = open_transport_session(target_impl, listen=(endpoint,))
    try:
        source_transport = open_transport_session(source_impl, connect=(endpoint,))
    except BaseException:
        target_transport.close()
        patcher.undo()
        raise
    try:
        wait_pair_connected(target_transport, source_transport)
        yield source_transport, target_transport
    finally:
        source_transport.close()
        target_transport.close()
        patcher.undo()


@pytest.fixture
def bound(mesh, tmp_path: Path):
    source, target_transport = mesh
    service, host, receiver = make_service(tmp_path)
    registration = target_transport.declare_query_handler(
        KeySpace().agent_teleport_all(NODE), service.handle_query
    )
    try:
        _wait_until_served(source)
        yield source, service, host, receiver
    finally:
        registration.close()
        service.close()


def _wait_until_served(source: TransportSessionAuthority) -> None:
    p = protocol()
    payload = p.encode_abort_request(p.AbortRequest(operation_id="warmup"))
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if source.query(key("abort", "warmup"), payload, timeout=1.0):
            return
        time.sleep(0.1)
    raise AssertionError("target query handler never became reachable")


def _ask(source: TransportSessionAuthority, op: str, operation_id: str, payload: bytes) -> bytes:
    k = key(op, operation_id)
    samples = source.query(k, payload, timeout=QUERY_TIMEOUT)
    assert len(samples) == 1
    assert samples[0].key == k
    return samples[0].payload


def test_prepare_chunks_receive_commit_over_zenoh(bound, tmp_path: Path) -> None:
    p = protocol()
    source, service, host, receiver = bound
    packed = packed_bundle(tmp_path)
    assert packed.total > CHUNK

    prepared = p.decode_prepare_reply(
        _ask(source, "prepare", "op-z", p.encode_prepare_request(prepare_request("op-z")))
    )
    assert prepared.target_node == NODE

    sent = teleport().send_stream(
        source,
        target_node=NODE,
        operation_id="op-z",
        source=packed.path,
        chunk_bytes=CHUNK,
        timeout=QUERY_TIMEOUT,
    )
    assert sent.persisted == packed.total
    assert sent.stream_sha256 == packed.sha256
    assert service.state("op-z") == "staging"

    received = p.decode_receive_reply(
        _ask(
            source,
            "receive",
            "op-z",
            p.encode_receive_request(receive_request("op-z", packed)),
        )
    )
    assert received.agent_uri == TARGET_URI
    assert received.session_ref == SESSION
    assert host.calls == ["land", "activate", "save_stopped"]
    assert host.stopped == {AGENT}

    committed = p.decode_commit_reply(
        _ask(source, "commit", "op-z", p.encode_commit_request(p.CommitRequest(operation_id="op-z")))
    )
    assert committed.routines == ()
    assert service.state("op-z") == "committed"
    assert not (Path(receiver.root) / "op-z").exists()


def test_refusal_travels_as_error_reply_over_zenoh(bound) -> None:
    p = protocol()
    source, service, host, _receiver = bound
    host.existing.add(AGENT)
    payload = _ask(source, "prepare", "op-e", p.encode_prepare_request(prepare_request("op-e")))
    with pytest.raises(teleport().TeleportError) as refused:
        p.decode_prepare_reply(payload)
    assert refused.value.code == "TELEPORT_AGENT_EXISTS"
    assert service.state("op-e") is None
