# Decisions:
# - Phase D2: runtime-level tests build ``OrgFsRuntime`` nodes on the
#   contract suite's in-process ``FakeNetwork`` (presence ``online_for``,
#   online edges ``observe_for``), the same seam ``StateImpl.connect`` uses.
# - ``Peers`` keeps every node of one test, closes them in reverse order and
#   can close and reopen one node on the same network.
# - The per-network device roster survives peer restarts.
# - ``pull_all`` runs one design §4.3 round between every ordered pair of
#   online nodes, which is what anti-entropy would do eventually.
# - ``reclaim_until`` repeats blob reclaim attempts: one attempt is best
#   effort and defers when the facade, a space or the blob lane is busy, the
#   list is slow or another attempt holds the lock; the daemon's maintenance
#   tries again, so a test waits for the state, not for one attempt.
# - ``pending_reclaims`` reads the pending list again only while the read
#   answers None (busy lane or a list slower than its 50 ms read); the first
#   real answer is returned as it is, so a wrong list still fails at once.
# - ``reopen_and_reclaim`` proves that the start of a reopened runtime made
#   its own reclaim attempt (finished, or logged a deferral after the old
#   runtime closed) before it waits for the bytes and the pending row.
"""In-process network helpers for the state runtime tests."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import time
from typing import Any, TypeVar

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import document_paths
from mobe.core.edge.adapters.storage.replicated_spaces.sync import SyncError

from tests.daemon.orgfs.contracts.support.network import FakeNetwork

T = TypeVar("T")


class Events:
    """A logger that records ``(event, fields)``."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, object]]] = []

    def __call__(self, level: str, event: str, **fields: object) -> None:
        self.seen.append((event, fields))

    def names(self) -> list[str]:
        return [event for event, _fields in self.seen]


class Peer:
    """One ``OrgFsRuntime`` bound to a ``FakeNetwork``."""

    def __init__(
        self,
        network: FakeNetwork,
        root: Path,
        node_id: str,
        author: str,
        *,
        device_owner_hint: Callable[[str], str | None],
        runtime_class: Any = OrgFsRuntime,
    ) -> None:
        self.network = network
        self.runtime_class = runtime_class
        self.state_dir = root / node_id
        self.node_id = node_id
        self.author = author
        self.device_owner_hint = device_owner_hint
        self.events = Events()
        self.runtime: OrgFsRuntime | None = None
        self.open()

    def open(self) -> OrgFsRuntime:
        runtime_kwargs: dict[str, Any] = {
            "logger": self.events,
            "actor_host_factory": lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
        }
        if self.runtime_class is OrgFsRuntime:
            runtime_kwargs["device_owner_hint"] = self.device_owner_hint
        runtime = self.runtime_class(
            self.state_dir,
            node_id=self.node_id,
            author=self.author,
            **runtime_kwargs,
        )
        session = self.network.add_node(self.node_id)
        runtime.bind_transport(
            session,
            supplier_online=self.network.online_for(self.node_id),
            holder_candidates=lambda: self.network.peers_of(self.node_id),
            observe_supplier_online=self.network.observe_for(self.node_id),
        )
        self.runtime = runtime
        return runtime

    @property
    def fs(self) -> Any:
        assert self.runtime is not None
        return self.runtime.facade

    def close(self) -> None:
        runtime, self.runtime = self.runtime, None
        if runtime is not None:
            self.network.forget(self.node_id)
            runtime.close()

    def reopen(self) -> OrgFsRuntime:
        self.close()
        return self.open()

    @property
    def spaces_root(self) -> Path:
        return self.state_dir / "orgfs" / "spaces"

    def content_files(self, space_id: str, doc_id: str) -> list[Path]:
        return [path for path in document_paths(self.spaces_root / space_id, doc_id) if path.exists()]

    def sync(self, space_id: str) -> Any:
        assert self.runtime is not None
        sync = self.runtime._mesh(space_id)  # noqa: SLF001 - the space's SpaceSync
        assert sync is not None
        return sync


class Peers:
    """Every node of one test on one network."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.network = FakeNetwork()
        self.nodes: list[Peer] = []
        self.device_owners: dict[str, str] = {}

    def add(
        self, node_id: str, author: str, *, runtime_class: Any = OrgFsRuntime,
    ) -> Peer:
        self.network.add_node(node_id)
        self.device_owners[node_id] = author
        peer = Peer(
            self.network,
            self.root,
            node_id,
            author,
            device_owner_hint=self.device_owners.get,
            runtime_class=runtime_class,
        )
        self.nodes.append(peer)
        return peer

    def disconnect(self, peer: Peer) -> None:
        self.network.partition(peer.node_id)

    def reconnect(self, peer: Peer) -> None:
        self.network.heal(peer.node_id)

    def pull_all(self, space_id: str) -> int:
        """One pull round between every ordered pair of reachable nodes."""

        accepted = 0
        for requester in self.nodes:
            if requester.runtime is None:
                continue
            for supplier in self.nodes:
                if supplier is requester or supplier.runtime is None:
                    continue
                if not self.network.reachable(requester.node_id, supplier.node_id):
                    continue
                try:
                    accepted += requester.sync(space_id).sync_from(supplier.node_id)
                except SyncError:
                    continue
        return accepted

    def close(self) -> None:
        for peer in reversed(self.nodes):
            peer.close()


def eventually(action: Callable[[], T], *, timeout: float = 10.0) -> T:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return action()
        except (AssertionError, OrgFsError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def holds(action: Callable[[], object], *, duration: float = 1.0) -> None:
    deadline = time.monotonic() + duration
    while True:
        action()
        if time.monotonic() >= deadline:
            return
        time.sleep(0.02)


def reclaim_until(
    runtime: Any,
    wanted: Callable[[], bool],
    *,
    attempt: Callable[[], object] | None = None,
    reasons: list[str] | None = None,
    timeout: float = 5.0,
) -> None:
    """Repeat reclaim attempts until ``wanted()``; ``reasons`` collects each deferral."""

    seen = [] if reasons is None else reasons
    logger = runtime.logger

    def record(level: str, event: str, **fields: object) -> None:
        if event == "orgfs.blob.reclaim-deferred":
            seen.append(str(fields.get("reason")))
        if logger is not None:
            logger(level, event, **fields)

    runtime.logger = record
    try:
        deadline = time.monotonic() + timeout
        while True:
            (attempt or runtime._retry_blob_reclaims)()  # noqa: SLF001
            if wanted():
                return
            if time.monotonic() >= deadline:
                last = seen[-1] if seen else "none logged (another attempt held the lock, or nothing was pending)"
                raise AssertionError(f"reclaim did not reach the wanted state in {timeout} s; last deferral: {last}")
            time.sleep(0.02)
    finally:
        runtime.logger = logger


def create_listed_space(runtime: Any, name: str, *, timeout: float = 5.0) -> str:
    """Create a space and wait until its ID is written to the list of local spaces.

    The write waits for the disk, and until it has finished no content is deleted. A test that then makes
    one single reclaim attempt, or closes the runtime at once, would depend on the speed of the disk.
    """

    space_id = runtime.facade.create_space(name).space_id
    known = runtime._known_spaces  # noqa: SLF001
    deadline = time.monotonic() + timeout
    while True:
        runtime._register_spaces()  # noqa: SLF001
        if not known.pending and known._write is None:  # noqa: SLF001
            break
        if time.monotonic() >= deadline:
            raise AssertionError(f"the list of local spaces was not written in {timeout} s; waiting: {sorted(known.pending)}")
        time.sleep(0.005)
    assert space_id in (runtime.blobs.known_space_ids(timeout=1.0) or ())
    return space_id


def pending_reclaims(blobs: Any, *, timeout: float = 5.0) -> tuple[str, ...]:
    """The first real answer of ``blobs.reclaim_candidates()``; None only means busy."""

    deadline = time.monotonic() + timeout
    while True:
        pending = blobs.reclaim_candidates()
        if pending is not None:
            return pending
        if time.monotonic() >= deadline:
            raise AssertionError(f"the pending reclaim list stayed busy for {timeout} s")
        time.sleep(0.02)


def reopen_and_reclaim(peer: Peer, path: Path) -> OrgFsRuntime:
    """Reopen ``peer``, require the start's own reclaim attempt, then wait until ``path`` and its row are gone."""

    peer.close()
    mark = len(peer.events.seen)
    runtime = peer.open()
    done = not path.exists() and pending_reclaims(runtime.blobs) == ()
    deferred = any(event == "orgfs.blob.reclaim-deferred" for event, _fields in peer.events.seen[mark:])
    if not (done or deferred):
        raise AssertionError("the reopened runtime's start neither finished the pending reclaim nor logged a deferral")
    reclaim_until(runtime, lambda: not path.exists() and pending_reclaims(runtime.blobs) == ())
    return runtime


def text(fs: Any, space_id: str, ref: str) -> str:
    return fs.read_text(space_id, ref)[0]


def tree(fs: Any, space_id: str) -> tuple[tuple[str, str, str], ...]:
    return tuple((node.node_id, node.path, node.kind) for node in fs.listdir(space_id, "", recursive=True))


def snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        str(path.relative_to(root)): (path.read_bytes() if path.is_file() else None)
        for path in sorted(root.rglob("*"))
    }


def json_bytes(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()


__all__ = [
    "Events",
    "Peer",
    "Peers",
    "eventually",
    "holds",
    "json_bytes",
    "pending_reclaims",
    "reclaim_until",
    "reopen_and_reclaim",
    "snapshot",
    "text",
    "tree",
]
