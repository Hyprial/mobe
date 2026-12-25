"""OrgContextMesh pub/sub and broadcast query tests over real loopback sessions.

Decision record (S6 slice A3, 2026-12-22):
- ``test_real_zenoh_sessions_publish_and_query_on_isolated_port`` runs on
  python, rust, and both mixed python/rust directions through
  ``open_transport_session``.
- ``test_real_zenoh_broadcast_query_collects_each_concrete_node`` runs on
  python, rust, and a mixed python/rust 3-node topology.
"""

from __future__ import annotations

from pathlib import Path
import time

import pytest

from mobe.core.domain.cells.kinds.org.document import parse_document
from mobe.core.domain.cells.kinds.org.mesh import OrgContextMesh
from mobe.core.domain.cells.kinds.org.store import OrgContextStore
from tests.support.actor_hosts import new_actor_host
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


def _document(version: int = 7, *, title: str = "Live Zenoh organization"):
    return parse_document(
        f"""# {title}

```yaml
meta:
  version: {version}
  issued_at: 2026-08-16
  publisher: alicesmith
lines: []
members: []
routing: []
norms:
  autonomy: [任务域内自治]
  escalation: 超域必须升级
  etiquette: 先引荐再委派
residents: []
```
"""
    )


@pytest.mark.parametrize(
    ("source_impl", "receiver_impl"),
    [
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def test_real_zenoh_sessions_publish_and_query_on_isolated_port(
    tmp_path: Path, source_impl: str, receiver_impl: str
) -> None:
    endpoint = free_endpoint()
    source_transport = open_transport_session(source_impl, listen=(endpoint,))
    try:
        receiver_transport = open_transport_session(receiver_impl, connect=(endpoint,))
    except BaseException:
        source_transport.close()
        raise
    wait_pair_connected(source_transport, receiver_transport)
    source_store = OrgContextStore(tmp_path / "source")
    receiver_store = OrgContextStore(tmp_path / "receiver")
    source_store.adopt(_document())
    source = OrgContextMesh(source_transport, source_store, "source-node", actor_host=new_actor_host())
    receiver = OrgContextMesh(receiver_transport, receiver_store, "receiver-node", actor_host=new_actor_host())
    try:
        time.sleep(0.5)
        assert source.publish_accepted() is True
        deadline = time.monotonic() + 3.0
        while not receiver_store.list_pending():
            if time.monotonic() >= deadline:
                raise AssertionError("org-context announcement did not reach peer")
            time.sleep(0.05)

        result = receiver.fetch(
            source="source-node",
            allowed_sources={"source-node"},
            timeout=2.0,
        )

        assert result.response_count == 1
        assert len(result.staged) == 1
        assert receiver_store.list_pending()[0].version == 7
        assert receiver_store.load_accepted() is None
    finally:
        receiver.close()
        source.close()
        receiver_transport.close()
        source_transport.close()


@pytest.mark.parametrize(
    ("a_impl", "b_impl", "receiver_impl"),
    [
        ("python", "python", "python"),
        ("rust", "rust", "rust"),
        ("python", "rust", "rust"),
    ],
    ids=["python", "rust", "mixed-python-rust"],
)
def test_real_zenoh_broadcast_query_collects_each_concrete_node(
    tmp_path: Path, a_impl: str, b_impl: str, receiver_impl: str
) -> None:
    endpoint_a = free_endpoint()
    endpoint_b = free_endpoint()
    source_a_transport = open_transport_session(a_impl, listen=(endpoint_a,))
    try:
        source_b_transport = open_transport_session(b_impl, listen=(endpoint_b,))
    except BaseException:
        source_a_transport.close()
        raise
    try:
        receiver_transport = open_transport_session(
            receiver_impl, connect=(endpoint_a, endpoint_b)
        )
    except BaseException:
        source_b_transport.close()
        source_a_transport.close()
        raise
    wait_pair_connected(source_a_transport, receiver_transport)
    wait_pair_connected(source_b_transport, receiver_transport)
    source_a_store = OrgContextStore(tmp_path / "source-a")
    source_b_store = OrgContextStore(tmp_path / "source-b")
    receiver_store = OrgContextStore(tmp_path / "receiver")
    source_a_store.adopt(_document(7, title="Source A"))
    source_b_store.adopt(_document(8, title="Source B"))
    source_a = OrgContextMesh(source_a_transport, source_a_store, "source-a", actor_host=new_actor_host())
    source_b = OrgContextMesh(source_b_transport, source_b_store, "source-b", actor_host=new_actor_host())
    receiver = OrgContextMesh(receiver_transport, receiver_store, "receiver", actor_host=new_actor_host())
    try:
        time.sleep(0.5)

        result = receiver.fetch(
            allowed_sources={"source-a", "source-b"},
            timeout=2.0,
        )

        assert result.response_count == 2
        assert {record.source for record in result.staged} == {
            "source-a",
            "source-b",
        }
        assert {record.version for record in receiver_store.list_pending()} == {7, 8}
        assert receiver_store.load_accepted() is None
    finally:
        receiver.close()
        source_b.close()
        source_a.close()
        receiver_transport.close()
        source_b_transport.close()
        source_a_transport.close()
