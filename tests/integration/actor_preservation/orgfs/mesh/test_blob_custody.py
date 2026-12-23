# Decisions:
# - Phase D, package T2.  This file was the production-entry twin of
#   ``tests/daemon/orgfs/mesh/replication/blobs/test_blobs.py`` and of the
#   R4a/R4b tests in ``.../presence/test_presence.py``.  The six twins that
#   failed on the state runtime are deleted; their daemon-side copies run on
#   ``OrgFsRuntime`` (R4a, R4b, R5 inbound, the large-update fetch once,
#   the failed fetch), and the update-blob queue test is replaced by
#   ``sync/test_lifecycle.py::test_request_blob_queue_is_bounded`` (update
#   blobs are fetched inside the pull round; see the daemon-side file).
# - ``test_round3_r5_zero_length_holder_reply_fails_bounded`` passes on both
#   runtimes and is unchanged.
# - S6 slice A4 (2026-12-22): runs on python, rust, and both mixed python/rust
#   directions through ``open_transport_session``.
"""actor_preserved_orgfs_mesh_rework: blob custody scenarios."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import hashlib
import json
import threading
import pytest
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.adapters.transport.transport import KeySpace
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)

from .support import (
    isolated_orgfs_environment as isolated_orgfs_environment,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@pytest.mark.parametrize(
    ("holder_impl", "receiver_impl"),
    [
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def test_round3_r5_zero_length_holder_reply_fails_bounded(
    tmp_path, holder_impl: str, receiver_impl: str
) -> None:
    """R5: a holder replying length 0 yields bounded blob-unavailable."""

    endpoint = free_endpoint()
    holder_transport = open_transport_session(holder_impl, listen=(endpoint,))
    try:
        receiver_transport = open_transport_session(receiver_impl, connect=(endpoint,))
    except BaseException:
        holder_transport.close()
        raise
    wait_pair_connected(holder_transport, receiver_transport)
    receiver = OrgFsRuntime(
        tmp_path / "receiver", node_id="node-b", author="user:owner", 
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    registration = None
    try:
        digest = hashlib.sha256(b"data").hexdigest()
        response = json.dumps(
            {
                "schemaVersion": 1,
                "type": "orgfs-blob-chunk",
                "digest": digest,
                "offset": 0,
                "length": 0,
                "total": 4,
                "data": "",
            },
            separators=(",", ":"),
        ).encode()
        registration = holder_transport.declare_query_handler(
            KeySpace().orgfs_blob(digest),
            lambda selector, _payload: ((selector, response),),
        )
        space = receiver.facade.create_space("team")
        receiver.bind_transport(
            receiver_transport,
            supplier_online=lambda node: node == "node-a",
            holder_candidates=lambda: ("node-a",),
        )

        outcome: list[object] = []
        finished = threading.Event()

        def fetch() -> None:
            try:
                outcome.append(receiver.fetch_blob(space.space_id, digest))
            except Exception as exc:  # noqa: BLE001 - the assertion inspects it
                outcome.append(exc)
            finally:
                finished.set()

        worker = threading.Thread(target=fetch, daemon=True)
        worker.start()
        assert finished.wait(1.5), "zero-length reply left blob fetch looping"
        worker.join(0.1)
        assert len(outcome) == 1
        assert isinstance(outcome[0], OrgFsError)
        assert outcome[0].code == "blob-unavailable"
    finally:
        receiver.close()
        if registration is not None:
            registration.close()
        receiver_transport.close()
        holder_transport.close()
