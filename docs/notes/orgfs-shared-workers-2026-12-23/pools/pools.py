# Isolated scheduling experiment, run from the repository root. No network or daemon.
# Only the state lane's thread creation and the mesh executors change in split mode.
# Fixture keys are full space ids. Display prefixes must resolve uniquely in this run.
import hashlib
import json
import os
import subprocess
import sys
import threading
from collections import Counter
from concurrent.futures import Future, TimeoutError
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

home = Path(os.environ['MOBE_HOME']).resolve()
assert home.parent == Path(os.environ['TMPDIR']).resolve() and home.parent.name.startswith('rg.')
assert home.is_dir() and not any(home.iterdir()) and os.environ['MOBE_NETWORK_ISOLATED'] == '1'
root = Path.cwd()
sys.path[:0] = [str(root / 'src'), str(root / 'tests/daemon/orgfs/batch_commit')]
support = import_module('support')
assert support.__file__ and Path(support.__file__).resolve() == root / 'tests/daemon/orgfs/batch_commit/support.py'
effects = import_module('mobe.core.engine.effects')
assert effects.__file__ and Path(effects.__file__).resolve().is_relative_to(root / 'src')
port = import_module('mobe.core.engine.port.host')
wire = import_module('mobe.core.edge.adapters.transport.transport')
session = import_module('mobe.core.edge.adapters.transport.transport.session_actor')
frames = import_module('mobe.core.edge.adapters.storage.replicated_spaces.sync.frames')
scheduler = import_module('mobe.core.app.composition.actors').create_generation_scheduler


def threads():
    if sys.platform == 'darwin':
        return len(subprocess.check_output(['ps', '-M', str(os.getpid())]).splitlines()) - 1
    return len(list(Path('/proc/self/task').iterdir()))


def until(test):
    deadline = monotonic() + 10
    while not test():
        assert monotonic() < deadline, 'did not drain'
        sleep(0.005)


class Injected(Exception):
    pass


class Pool:
    def __init__(self, width, red=False):
        self.width = width
        self.red = red
        self.cv = threading.Condition()
        self.pending = []
        self.active = {}
        self.workers = []
        self.failures = Counter()
        self.stopping = False
        self.peak = self.peer_peak = 0

    def submit(self, space, peer, fn, *args):
        future = Future()
        with self.cv:
            assert not self.stopping
            self.pending.append((space, peer, fn, args, future))
            demand = len(set(self.active).union(job[0] for job in self.pending))
            if len(self.workers) < min(demand, self.width):
                t = threading.Thread(target=self.run, daemon=True)
                self.workers.append(t)
                t.start()
            self.cv.notify_all()
        return future

    def take(self):
        with self.cv:
            while True:
                for i, job in enumerate(self.pending):
                    space, peer = job[:2]
                    if space in self.active or (peer and list(self.active.values()).count(peer) >= 2):
                        continue
                    self.active[space] = peer
                    self.peak = max(self.peak, len(self.active))
                    if peer:
                        self.peer_peak = max(self.peer_peak, list(self.active.values()).count(peer))
                    return self.pending.pop(i)
                if self.stopping and not self.pending:
                    return None
                self.cv.wait()

    def run(self):
        while (job := self.take()) is not None:
            space, peer, fn, args, future = job
            try:
                value = fn(*args)
            except BaseException as error:
                if self.red:
                    raise
                with self.cv:
                    self.failures[space, type(error).__name__] += 1
                future.set_exception(error)
            else:
                future.set_result(value)
            finally:
                with self.cv:
                    del self.active[space]
                    self.cv.notify_all()

    def drain(self):
        with self.cv:
            return self.cv.wait_for(lambda: not self.active and not self.pending, 5)

    def close(self):
        with self.cv:
            self.stopping = True
            self.cv.notify_all()
        for t in self.workers:
            t.join(5)
            assert not t.is_alive()


class Lane(effects.EffectLane):
    def __init__(self, pool, space, **kwargs):
        self.pool, self.space = pool, space
        stub = SimpleNamespace(Condition=threading.Condition, Event=threading.Event,
                               Thread=lambda **kw: SimpleNamespace(start=lambda: None))
        with patch.object(effects, 'threading', stub):
            super().__init__(**kwargs)
        self._threads = ()

    def submit_reserved(self, request):
        with self._condition:
            new = (request.operation_id, request.generation) not in self._submitted
        admission = super().submit_reserved(request)
        if new and admission.value == 'accepted':
            self.pool.submit(self.space, None, self.turn)
        return admission

    def turn(self):
        self.left = True
        self._run()

    def _take_request(self):
        if not self.left:
            return None
        self.left = False
        with self._condition:
            return self._requests.popleft()

    def close(self, timeout=5):
        self.stop()
        with self._condition:
            return self._condition.wait_for(lambda: not self._pending, timeout)


class Queue:
    def __init__(self, pool, space, sync):
        self.pool, self.space, self.sync = pool, space, sync
        self.closed = False

    def submit(self, fn, arg):
        assert not self.closed
        peer = arg if self.sync and fn.__name__ != '_run_blob_request' else None
        return self.pool.submit(self.space, peer, fn, arg)

    def shutdown(self, **kwargs):
        self.closed = True


class Devices:
    config = SimpleNamespace(connect=())

    def __init__(self, peers):
        self.routes = {wire.KeySpace().orgfs3_sync(k, p): (k, p) for k, p in peers.items()}
        self.replies = []
        self.first = threading.Barrier(min(4, len(peers)), timeout=5)
        self.lock = threading.Lock()

    def subscribe(self, *args, **kwargs):
        return self

    declare_query_handler = declare_queryable = observe_liveliness = subscribe

    def session_health(self):
        return {'state': 'open'}

    def put(self, *args):
        pass

    def close(self):
        pass

    def query(self, key, payload, **kwargs):
        space, peer = self.routes[key]
        req = frames.decode_request(payload, space_id=space)
        vectors = dict(req.vectors)
        with self.lock:
            self.replies.append(space)
            join = len(self.replies) <= self.first.parties
        if join:
            self.first.wait()
        reply = frames.SyncReply(space, req.round, peer, (), vectors['meta'], vectors['tree'], ())
        return [wire.TransportSample(key, frames.encode_reply(reply))]


def exercise(rt, keys, peers, devices, text):
    fs = rt.facade
    for k in keys:
        fs.write_text(k, 'sample.md', text)
        assert fs.read_text(k, 'sample.md')[0] == text
    barrier = threading.Barrier(min(8, len(keys)), timeout=5)
    original = {}
    received = []

    def receiver(k, fn, join):
        def run(payload):
            if join:
                barrier.wait()
            fn(payload)
            received.append(k)
        return run

    for i, k in enumerate(keys):
        mesh = rt._meshes[k]
        original[k] = mesh._receive_update
        mesh._receive_update = receiver(k, original[k], i < barrier.parties)
        vector = mesh.host.read_vectors(('meta',))['meta']
        msg = frames.UpdateFrame(k, peers[k], 'meta', vector, None)
        mesh._admit_update(wire.TransportSample(wire.KeySpace().orgfs3_update(k), frames.encode_update(msg)))
    until(lambda: all(rt._meshes[k].idle() for k in keys))
    assert sorted(received) == sorted(keys)
    start = len(devices.replies)
    for k in keys:
        mesh = rt._meshes[k]
        mesh._receive_update = original[k]
        assert peers[k] in mesh._known_peers and not mesh.rejected_updates
        assert mesh.schedule_sync_from(peers[k])
    until(lambda: all(rt._meshes[k].idle() for k in keys))
    assert sorted(devices.replies[start:]) == sorted(keys)
    assert all(peers[k] in rt._meshes[k]._observations for k in keys)


def fault(pool, key, peer, label, healthy):
    before = tuple(pool.workers)
    assert len(before) == pool.width
    crashes = []
    real_hook = threading.excepthook

    def hook(args):
        if args.exc_type is Injected:
            crashes.append(args.thread)
        else:
            real_hook(args)

    def fail():
        raise Injected('job')

    with patch.object(threading, 'excepthook', hook):
        jobs = [pool.submit(key, peer, fail) for _ in range(pool.width + 1)]
        try:
            jobs[-1].exception(timeout=2)
        except TimeoutError:
            until(lambda: all(not t.is_alive() for t in before))
            print('FAIL', label, 'submitted', len(jobs), 'escaped', len(crashes), 'settled',
                  sum(f.done() for f in jobs), 'alive', sum(t.is_alive() for t in before))
            assert len(crashes) == pool.width and len(pool.pending) == 1
            return False
    assert pool.drain() and not crashes and all(type(f.exception()) is Injected for f in jobs)
    assert pool.failures == {(key, 'Injected'): len(jobs)}
    healthy()
    assert pool.drain() and tuple(pool.workers) == before and all(t.is_alive() for t in before)
    print('PASS', label, 'one-space errors', len(jobs), 'settled', len(jobs),
          'original workers alive', len(before), 'other spaces write/read/receive/sync 2/2')
    return True


def probe(mode, n):
    split = mode != 'today'
    with ExitStack() as stack:
        write, sync = Pool(8, mode == 'red-write'), Pool(4, mode == 'red-sync')
        stack.callback(write.close)
        stack.callback(sync.close)
        rt = support.open_runtime(home / 'node')
        fs = rt.facade
        keys = [fs.create_space(f's{i}').space_id for i in range(n)]
        peers = {k: f'node-{i % 2}' for i, k in enumerate(keys)}
        devices = Devices(peers)
        transport = session.TransportSessionAuthority(
            devices, actor_host_fallback=support.standalone_actor_host_registry, scheduler_factory=scheduler)
        stack.callback(transport.close)
        stack.callback(rt.close)
        rt.bind_device_owner_hint(dict.fromkeys(peers.values(), 'user:batch').get)
        rt.bind_transport(transport, supplier_online=lambda p: p in peers.values())
        assert set(rt._meshes) == set(keys) and not set(keys).intersection(fs._space_state_owners)
        if split:
            names = {f'orgfs-space-{k[:12]}-state-work': k for k in keys}
            assert len(names) == n

            def lane(**kwargs):
                key = names.get(kwargs['name'])
                return Lane(write, key, **kwargs) if key else effects.EffectLane(**kwargs)

            stack.enter_context(patch.object(port, 'EffectLane', lane))
            for k, mesh in rt._meshes.items():
                for executor in (mesh._worker_executor, mesh._ingress_executor):
                    assert not executor._threads
                    executor.shutdown()
                mesh._worker_executor = Queue(sync, k, True)
                mesh._ingress_executor = Queue(write, k, False)
        sleep(0.15)
        base = threads()
        exercise(rt, keys, peers, devices, 'w' * 4096)
        assert write.drain() and sync.drain()
        owners = [fs._space_state_owners[k] for k in keys]
        assert len({id(o.runtime) for o in owners}) == n
        workers = [t for o in owners for t in o.effects._threads]
        ingress = [t for m in rt._meshes.values() for t in getattr(m._ingress_executor, '_threads', ())]
        background = [t for m in rt._meshes.values() for t in getattr(m._worker_executor, '_threads', ())]
        workers += write.workers
        background += sync.workers
        assert all(t.is_alive() for t in workers + ingress + background)
        sleep(0.15)
        total = threads()
        print(mode, n, 'write/read/receive/sync', len(devices.replies), 'actors', len(owners),
              'write', len(workers), 'ingress', len(ingress), 'sync', len(background),
              'OS before/after/delta', base, total, total - base)
        assert total - base == n + len(workers) + len(ingress) + len(background)
        if split:
            assert (write.peak, sync.peak, sync.peer_peak) == (min(n, 8), min(n, 4), min(n, 2))
        if mode.startswith('red') or mode == 'green':
            for label, pool, peer in [('write', write, None), ('sync', sync, peers[keys[0]])]:
                if mode in ('green', 'red-' + label):
                    if not fault(pool, keys[0], peer, label,
                                 lambda: exercise(rt, keys[1:3], peers, devices, label)):
                        return False
        assert not write.failures and not sync.failures or mode == 'green'
    return True


if __name__ == '__main__':
    initial = threads()
    ok = probe(sys.argv[1], int(sys.argv[2]))
    sleep(0.2)
    delta = threads() - initial
    assert delta == 0, delta
    loaded = import_module('mobe._core.actors').__file__
    assert loaded
    module = Path(loaded).resolve()
    assert module.parent == root / 'src/mobe/_core'
    stamp = json.loads(module.with_name('actors.stamp.json').read_text())
    digest = import_module('mobe.cli.packaging.native_engine').source_digest(root)
    assert hashlib.sha256(module.read_bytes()).hexdigest() == stamp['module_sha256']
    print('after close delta', delta, 'native', stamp['module_sha256'][:12],
          'built from', stamp['source_sha256'][:12], 'checkout sources', digest[:12])
    sys.exit(0 if ok else 3)
