# Reproduce alternating space/device contention with controlled no-delta replies.
import runpy
import threading
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

m = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'pools/pools.py'))
Pool, Queue, Devices, support, session, scheduler, wire, home = [
    m[k]
    for k in (
        "Pool",
        "Queue",
        "Devices",
        "support",
        "session",
        "scheduler",
        "wire",
        "home",
    )
]


class Controlled(Devices):
    def query(self, key, payload, **kw):
        pair = self.routes[key]
        t = tickets[pair]
        t.entered.set()
        assert t.release.wait(6)
        return super().query(key, payload, **kw)


tickets = {}
alljobs = []


def exercise(stack, pool, candidate=None):
    stack.callback(pool.close)
    rt = support.open_runtime(home / "node")
    fs = rt.facade
    ids = {x: fs.create_space(x).space_id for x in "ABCDS"}
    dev = Controlled(dict.fromkeys(ids.values(), "P"))
    dev.first = threading.Barrier(1)
    dev.routes.update(
        {wire.KeySpace().orgfs3_sync(ids["S"], peer): (ids["S"], peer) for peer in "QR"}
    )
    tr = session.TransportSessionAuthority(
        dev,
        actor_host_fallback=support.standalone_actor_host_registry,
        scheduler_factory=scheduler,
    )
    stack.callback(tr.close)
    stack.callback(rt.close)
    rt.bind_device_owner_hint(dict.fromkeys("PQR", "user:batch").get)
    rt.bind_transport(tr, supplier_online=lambda peer: peer in "PQR")
    meshes = {x: rt._meshes[k] for x, k in ids.items()}
    for x, mesh in meshes.items():
        assert not mesh._worker_executor._threads
        mesh._worker_executor.shutdown()
        mesh._worker_executor = Queue(pool, ids[x], True)

    def submit(x, peer):
        mesh = meshes[x]
        job = SimpleNamespace(
            entered=threading.Event(), release=threading.Event(), space=x, peer=peer
        )
        alljobs.append(job)
        tickets[ids[x], peer] = job
        before = mesh._worker_futures.copy()
        assert mesh.schedule_sync_from(peer), (x, peer)
        (job.future,) = mesh._worker_futures - before
        return job

    def run(t):
        assert t.entered.wait(2), (t.space, t.peer, t.future.done())

    def finish(t):
        t.release.set()
        t.future.result(timeout=3)
        assert (
            t.peer not in meshes[t.space]._sync_pending
            and t.peer in meshes[t.space]._observations
        )

    try:
        p = [submit("A", "P"), submit("B", "P")]
        for t in p:
            run(t)
        old = submit("S", "P")
        alt = submit("S", "Q")
        run(alt)
        if candidate:
            candidate(pool, ids, dev, p, old, alt, submit, run, finish)
            return
        for i in range(20):
            n = i % 2
            new = submit("CDAB"[i % 4], "P")
            finish(p[n])
            run(new)
            p[n] = new
            nxt = submit("S", "R" if i % 2 == 0 else "Q")
            finish(alt)
            run(nxt)
            alt = nxt
            with pool.cv:
                assert (
                    len(pool.active) == 3
                    and len(pool.pending) == 1
                    and pool.pending[0][:2] == (ids["S"], "P")
                )
            assert (
                not old.entered.is_set()
                and not old.future.done()
                and "P" in meshes["S"]._sync_pending
            )
        print(
            "completed",
            len(dev.replies),
            "old S/P still pending",
            not old.entered.is_set(),
            "pool peak",
            pool.peak,
            "peer peak",
            pool.peer_peak,
            "threads",
            len(pool.workers),
        )
        finish(alt)
        finish(p[0])
        run(old)
        finish(old)
        finish(p[1])
        assert pool.drain()
        assert not pool.failures and len(dev.replies) == len(alljobs) == 44
        print(
            "control completed",
            len(dev.replies),
            "no pending",
            all(not t._sync_pending for t in meshes.values()),
        )
        health = meshes["S"]._supplier_sync_health
        with patch.object(
            health, "admit", return_value=SimpleNamespace(allowed=True, probe_token=42)
        ):
            try:
                meshes["S"].schedule_sync_from("P")
            except AttributeError as exc:
                print(
                    "prototype probe token control",
                    str(exc),
                    "pending",
                    "P" in meshes["S"]._sync_pending,
                )
                assert "P" in meshes["S"]._sync_pending and not pool.pending
                meshes["S"]._sync_pending.discard("P")
            else:
                raise AssertionError("expected prototype classification failure")
    finally:
        for t in alljobs:
            t.release.set()
        assert pool.drain()


if __name__ == '__main__':
    with ExitStack() as stack:
        exercise(stack, Pool(4))
