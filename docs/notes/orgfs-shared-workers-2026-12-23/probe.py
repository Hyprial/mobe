"""O3 scheduling experiment. See README.md for isolated runs.

Default: only the state command body moves. Existing lanes still dispatch and wait.
Append --network for the second experiment. One online edge
queues one scheduled sync per space before one write per space. With a single
queue per key the write becomes runnable only when its sync finishes. The wait
for eligibility is on the original dispatch thread, never on a pool worker.
The split version has independent key order in each pool. With one item of each
kind per key, no other serialization is needed. The real transport authority calls
a fake native session which returns no replies after the requested timeout.

O2a bb1b8395d952facebe2e360c037afaa5456cf0ef, src/mobe/core/edge/adapters:
  storage/replicated_spaces/composition/directory.py:229-244,350-365,482-503,
    591-602: startup binds spaces then replays presence. A host edge targets
    every stored space with no other holder hints or with that host listed.
    Binding alone does not initiate a pull. Later announcements can catch up
    skipped spaces (314-327). Membership and shared/local holds still apply.
  composition/directory.py:422-480, composition/state/sync.py:497-530:
    each due tick (60 s +/-20%) scans all, picking one online holder per
    eligible directory/ACL, plus missing content and catalog differences.
    Up to N spaces per peer per pass, not a guarantee of N simultaneous RPCs.
  network/supplier_health.py:44-49,270-327,411-515: one pending job per
    (space,peer), one retry after 250 ms, shared hold after three failures,
    a coalesced rerun can start a second 4.5 s budget. No hard total deadline.
  sync/space.py:395-457: receive applies locally and schedules pulls.
  sync/pull.py:245-265,323-338 and sync/blobs.py:138-209: large replies and
    queued blob fetches use 10 s per chunk, possibly many chunks and holders.
    Candidate discovery also uses 1 s liveliness (composition/state/sync.py:327-339,381-393).
  transport/transport/session_actor.py:360,433-439,548-558,823-841,892-896:
    four data workers. Ordinary queries pass full timeout to native after
    queueing. Caller wait is max(65 s by default, timeout + 5 s) per query.
    The authority is real here, not four sleeps on the write threads.
"""

import os
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
from threading import Barrier, Event, Lock
from time import perf_counter

home = Path(os.environ['MOBE_HOME']).resolve()
assert home.parent == Path(os.environ['TMPDIR']).resolve() and home.parent.name.startswith('.o3.')
assert home.is_dir() and not any(home.iterdir())
assert os.environ['MOBE_NETWORK_ISOLATED'] == '1'
assert not any(k.startswith(('CLAUDE_', 'ANTHROPIC_')) or 'proxy' in k.lower() for k in os.environ)
repo = Path.cwd()
sys.path[:0] = [str(repo / 'src'), str(repo / 'tests/daemon/orgfs/batch_commit')]
support = import_module('support')
assert Path(support.__file__ or '').resolve() == repo / 'tests/daemon/orgfs/batch_commit/support.py'
assert Path(import_module('mobe').__file__ or '').resolve().is_relative_to(repo / 'src')
open_runtime = support.open_runtime
ROUNDS = 6
WINDOW = 1.0


def burst(fs, keys, callers, pool, count, label):
    original = fs._execute_space_state
    slow = {key: Event() for key in keys[:count]}
    healthy = keys[count:]
    release = Event()
    ready = Barrier(len(healthy) + 1, timeout=6)
    offered = set()
    all_offered = Event()
    active = set()
    guard = Lock()
    payload = label.ljust(4096, 'x')

    def execute(key, cmd):
        with guard:
            assert key not in active
            active.add(key)
        try:
            if key in slow:
                slow[key].set()
                if not release.wait(12):
                    raise TimeoutError('blocked write was not released')
            return original(key, cmd)
        finally:
            with guard:
                active.remove(key)

    def dispatch(key, cmd):
        with guard:
            assert key in keys and key not in offered
            offered.add(key)
            if len(offered) == len(keys):
                all_offered.set()
        if pool is None:
            return execute(key, cmd)
        return pool.submit(execute, key, cmd).result(timeout=15)

    def write(key):
        if key not in slow:
            ready.wait()
        start = perf_counter()
        fs.write_text(key, 'sample.md', payload)
        return (perf_counter() - start) * 1000

    fs._execute_space_state = dispatch
    blocked, normal = [], []
    try:
        blocked = [callers.submit(write, key) for key in slow]
        assert all(event.wait(5) for event in slow.values())
        normal = [callers.submit(write, key) for key in healthy]
        ready.wait()
        assert all_offered.wait(5)
        done, pending = wait(normal, timeout=WINDOW)
        assert not any(f.done() for f in blocked)
        before = [f.result() for f in normal if f in done]
    finally:
        release.set()
        wait(blocked + normal, timeout=10)
        fs._execute_space_state = original
    for f in blocked + normal:
        f.result(timeout=1)
    assert not active
    assert all(fs.read_text(key, 'sample.md')[0] == payload for key in keys)
    return before, [f.result() for f in normal if f in pending]


def probe(n):
    rt = open_runtime(home / f'node-{n}')
    try:
        fs = rt.facade
        keys = [fs.create_space(f's{i}').space_id for i in range(n)]
        for key in keys:
            fs.write_text(key, 'sample.md', 'w' * 4096)
        with ExitStack() as stack:
            callers = stack.enter_context(ThreadPoolExecutor(max_workers=n))
            pools: dict[int, ThreadPoolExecutor | None] = {0: None}
            for width in (4, 5, 8):
                pools[width] = stack.enter_context(ThreadPoolExecutor(max_workers=width))
            for width, pool in pools.items():
                ok, late = burst(fs, keys, callers, pool, 0, f'warm-{width}')
                assert len(ok) == n and not late
            for k in ([1, 4, 8] if n == 16 else [1, 4]):
                widths = [0, 8] if k == 8 else list(pools)
                results = {w: [] for w in widths}
                repeats = 2 if k == 8 else ROUNDS
                for r in range(repeats):
                    order = widths[r % len(widths):] + widths[:r % len(widths)]
                    rotated = keys[r:] + keys[:r]
                    for w in order:
                        ok, late = burst(fs, rotated, callers, pools[w], k, f'{k}-{r}-{w}')
                        assert len(ok) + len(late) == n - k
                        assert len(ok) == (0 if w == k else n - k)
                        results[w].append((ok, late))
                for w, samples in results.items():
                    fast = [x for a, _ in samples for x in a]
                    late = [x for _, b in samples for x in b]
                    maxima = ','.join(f'{max(a):.3f}' if a else '-' for a, _ in samples)
                    worst = f'{max(fast):.3f}' if fast else 'blocked'
                    print(n, k, w or 'today', f'{len(fast)}/{len(fast)+len(late)}', worst,
                          len(late), maxima, flush=True)
    finally:
        rt.close()


class SilentDevice:
    target = 4

    def __init__(self):
        from types import SimpleNamespace
        self.config = SimpleNamespace(connect=())
        self.active = 0
        self.peak = 0
        self.timeouts = []
        self.full = Event()
        self.lock = Lock()

    def subscribe(self, *args):
        return self

    declare_query_handler = declare_queryable = subscribe

    def observe_liveliness(self, *args, history=True):
        return self

    def session_health(self):
        return {'state': 'open'}

    def put(self, *args):
        pass

    def close(self):
        pass

    def query(self, key, payload, *, timeout, **kwargs):
        with self.lock:
            self.timeouts.append(timeout)
            self.active += 1
            self.peak = max(self.peak, self.active)
            if self.active == getattr(self, 'target', 4):
                self.full.set()
        try:
            Event().wait(timeout)
            return []
        finally:
            with self.lock:
                self.active -= 1


class RecordSubmission:
    def __init__(self, executor):
        self.executor = executor
        self.job = None
        self.end = None

    def submit(self, operation, peer):
        assert self.job is None and peer == 'node-peer'

        def run(node):
            try:
                return operation(node)
            finally:
                self.end = perf_counter()

        self.job = self.executor.submit(run, peer)
        return self.job


def network_probe(n, mode):
    actor = import_module('mobe.core.edge.adapters.transport.transport.session_actor')
    factory = import_module('mobe.core.app.composition.actors').create_generation_scheduler
    peer = 'node-peer'
    width = {'today': n, 'single8': 8, 'split8+4': 4, 'split-cap2': 2}[mode]
    with ExitStack() as stack:
        native = SilentDevice()
        native.target = min(4, width)
        transport = actor.TransportSessionAuthority(
            native, actor_host_fallback=support.standalone_actor_host_registry,
            scheduler_factory=factory,
        )
        stack.callback(transport.close)
        rt = open_runtime(home / f'net-{n}-{mode}')
        stack.callback(rt.close)
        rt.bind_device_owner_hint({peer: 'user:batch'}.get)
        fs = rt.facade
        keys = [fs.create_space(f's{i}').space_id for i in range(n)]
        for key in keys:
            fs.write_text(key, 'sample.md', 'w' * 4096)
        rt.bind_transport(transport, supplier_online=lambda node: node == peer)
        assert set(rt._meshes) == set(keys)
        callers = stack.enter_context(ThreadPoolExecutor(max_workers=n))
        writes = None if mode == 'today' else stack.enter_context(ThreadPoolExecutor(max_workers=8))
        pulls = stack.enter_context(ThreadPoolExecutor(max_workers=4)) if mode.startswith('split') else writes
        capped = Shared(pulls, 'cap2') if mode == 'split-cap2' else None
        jobs = {}
        for key, mesh in rt._meshes.items():
            previous = mesh._worker_executor
            stack.callback(setattr, mesh, '_worker_executor', previous)
            executor = TimedQueue(key, previous, capped) if capped else (pulls or previous)
            jobs[key] = RecordSubmission(executor)
            mesh._worker_executor = jobs[key]
        original = fs._execute_space_state
        stack.callback(setattr, fs, '_execute_space_state', original)
        asked = set()
        ask_lock = Lock()
        waiting = Event()
        real_query = transport.query
        keyspace = import_module('mobe.core.edge.adapters.transport.transport').KeySpace()
        addresses = {keyspace.orgfs3_sync(key, peer): key for key in keys}

        def query(address, *args, **kwargs):
            with ask_lock:
                asked.add(addresses[address])
                if len(asked) == width:
                    waiting.set()
            return real_query(address, *args, **kwargs)

        def dispatch(key, cmd):
            if writes is None:
                return original(key, cmd)
            if mode == 'single8':
                jobs[key].job.result(timeout=30)
            return writes.submit(original, key, cmd).result(timeout=30)

        ready = Barrier(n + 1, timeout=5)
        payload = mode.ljust(4096, 'x')

        def write(key):
            ready.wait()
            start = perf_counter()
            fs.write_text(key, 'sample.md', payload)
            return start, perf_counter()

        transport.query = query
        fs._execute_space_state = dispatch
        effects = rt._supplier_sync_effects(peer)
        assert len(effects) == 1 and set(effects[0].space_ids) == set(keys)
        for key in effects[0].space_ids:
            assert rt._meshes[key].schedule_sync_from(peer)
        assert all(job.job is not None for job in jobs.values())
        assert waiting.wait(1.5) and native.full.wait(1.5)
        with ask_lock:
            initial = set(asked)
        assert len(initial) == width and all(job.end is None for job in jobs.values())
        futures = {key: callers.submit(write, key) for key in keys}
        ready.wait()
        times = {key: future.result(timeout=32) for key, future in futures.items()}
        for job in jobs.values():
            job.job.result(timeout=30)
        assert asked == set(keys) and native.peak == native.target and native.active == 0
        assert all(0 < t <= 2.0 for t in native.timeouts) and max(native.timeouts) == 2.0
        assert all(fs.read_text(key, 'sample.md')[0] == payload for key in keys)
        assert max(start for start, end in times.values()) < min(job.end for job in jobs.values())
        before = sum(end < jobs[key].end for key, (start, end) in times.items())
        assert before == (0 if mode == 'single8' else n)
        ms = {key: (end - start) * 1000 for key, (start, end) in times.items()}
        order = list(effects[0].space_ids)
        print(n, mode, width, native.peak, len(native.timeouts), f'{before}/{n}',
              f'{max(ms[key] for key in initial):.3f}', f'{max(ms.values()):.3f}',
              ','.join(f'{ms[key]:.3f}' for key in order), flush=True)


class TwoPeers(SilentDevice):
    def __init__(self, keys):
        super().__init__()
        transport = import_module('mobe.core.edge.adapters.transport.transport')
        self.sample = transport.TransportSample
        self.frames = import_module('mobe.core.edge.adapters.storage.replicated_spaces.sync.frames')
        self.healthy = {transport.KeySpace().orgfs3_sync(k, 'node-fast'): k for k in keys}
        self.silent = {transport.KeySpace().orgfs3_sync(k, 'node-slow') for k in keys[:-1]}
        self.replies = []

    def query(self, key, payload, *, timeout, **kwargs):
        if key in self.silent:
            return super().query(key, payload, timeout=timeout, **kwargs)
        space = self.healthy[key]
        req = self.frames.decode_request(payload, space_id=space)
        vectors = dict(req.vectors)
        msg = self.frames.SyncReply(space, req.round, 'node-fast', (), vectors['meta'], vectors['tree'], ())
        with self.lock:
            self.replies.append(space)
        return [self.sample(key, self.frames.encode_reply(msg))]


class Shared:
    def __init__(self, pool, model):
        self.pool = pool
        self.model = model
        self.lock = Lock()
        self.pending = []
        self.running = {}

    def submit(self, key, fn, peer, result):
        with self.lock:
            self.pending.append((key, fn, peer, result))
            self.pump()

    def pump(self):
        while len(self.running) < 4:
            for i, (key, fn, peer, result) in enumerate(self.pending):
                if key in self.running:
                    continue
                if self.model != 'sync4' and list(self.running.values()).count(peer) >= 2:
                    continue
                if self.model == 'fifo2' and any(entry[0] == key for entry in self.pending[:i]):
                    continue
                self.pending.pop(i)
                self.running[key] = peer
                self.pool.submit(self.execute, key, fn, peer, result)
                break
            else:
                return

    def execute(self, key, fn, peer, result):
        try:
            result.set_result(fn(peer))
        except BaseException as exc:
            result.set_exception(exc)
        finally:
            with self.lock:
                del self.running[key]
                self.pump()


class TimedQueue:
    def __init__(self, key, original, shared):
        self.key, self.original, self.shared = key, original, shared
        self.futures = {}

    def submit(self, operation, peer):
        from concurrent.futures import Future

        def timed(node):
            operation(node)
            return perf_counter()

        assert peer not in self.futures
        if self.shared is None:
            future = self.original.submit(timed, peer)
        else:
            future = Future()
            self.shared.submit(self.key, timed, peer, future)
        self.futures[peer] = future
        return future


def fairness(n, model):
    actor = import_module('mobe.core.edge.adapters.transport.transport.session_actor')
    factory = import_module('mobe.core.app.composition.actors').create_generation_scheduler
    fast, slow = 'node-fast', 'node-slow'
    with ExitStack() as stack:
        rt = open_runtime(home / f'fair-{n}-{model}')
        fs = rt.facade
        keys = [fs.create_space(f's{i}').space_id for i in range(n + 1)]
        native = TwoPeers(keys)
        transport = actor.TransportSessionAuthority(
            native, actor_host_fallback=support.standalone_actor_host_registry,
            scheduler_factory=factory,
        )
        stack.callback(transport.close)
        stack.callback(rt.close)
        rt.bind_device_owner_hint({slow: 'user:slow', fast: 'user:batch'}.get)
        for key in keys[:-1]:
            fs.invite(key, 'user:slow', 'rw')
        rt.bind_transport(transport, supplier_online=lambda node: node in (fast, slow))
        assert set(rt._meshes) == set(keys)
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=4)) if model != 'today' else None
        native.target = 4 if model in ('today', 'sync4') else 2
        shared = Shared(pool, model) if pool else None
        queues = {}
        for key, mesh in rt._meshes.items():
            original = mesh._worker_executor
            stack.callback(setattr, mesh, '_worker_executor', original)
            queues[key] = TimedQueue(key, original, shared)
            mesh._worker_executor = queues[key]
        assert not rt._meshes[keys[-1]].schedule_sync_from(slow)
        asked, ready, lock = set(), Event(), Lock()
        real_query = transport.query

        def query(key, *args, **kwargs):
            if key in native.silent:
                with lock:
                    asked.add(key)
                    if len(asked) == (native.target if shared else n):
                        ready.set()
            return real_query(key, *args, **kwargs)

        transport.query = query
        for key in keys[:-1]:
            assert rt._meshes[key].schedule_sync_from(slow)
        assert ready.wait(1) and native.full.wait(1)
        start = perf_counter()
        for key in [keys[-1], *keys[:-1]]:
            assert rt._meshes[key].schedule_sync_from(fast)
        ends = [queues[key].futures[fast].result(timeout=30) for key in keys]
        for key in keys[:-1]:
            queues[key].futures[slow].result(timeout=30)
        assert sorted(native.replies) == sorted(keys) and asked == native.silent
        assert all(fast in m._observations and slow not in m._observations for m in rt._meshes.values())
        assert all(0 < t <= 2 for t in native.timeouts) and native.peak == native.target
        ms = [(end - start) * 1000 for end in ends]
        print(n, model, native.peak, len(native.timeouts), len(native.replies),
              f'{ms[-1]:.3f}', f'{max(ms[:-1]):.3f}', ','.join(f'{x:.3f}' for x in ms[:-1]), flush=True)


started = perf_counter()
if sys.argv[1:] in (['--fair'], ['--cap'], ['--fifo']):
    print('O2a scheduled sync, silent peer first, then healthy peer in one other and all shared spaces')
    print('N model peak_silent attempts_silent successes_fast other_ms shared_max_ms shared_ms_in_order')
    models = {'--fair': ('today', 'sync4'), '--cap': ('cap2',), '--fifo': ('fifo2',)}
    for size in ((16,) if sys.argv[1] == '--fifo' else (4, 12, 16)):
        for model in models[sys.argv[1]]:
            fairness(size, model)
elif sys.argv[1:] in (['--network'], ['--network-cap']):
    print('O2a scheduled sync to one silent peer; actual transport authority, fake native timeout; 4096 B per space')
    print('N model asking_at_write native_peak attempts writes_before_own_sync_ended max_initial_ms max_all_ms writes_ms_in_sync_submission_order')
    for size in (12, 16):
        for model in (('split-cap2',) if sys.argv[1] == '--network-cap' else ('today', 'single8', 'split8+4')):
            network_probe(size, model)
else:
    assert len(sys.argv) == 1
    print('O2a file-backed write_text; 4096 B overwrite; one concurrent call/space; slow gates before state body')
    print('Dispatch to fixed pool or directly on current lane; wait up to 1 s after all requests reach dispatch')
    print('N slow workers completed_before_release max_ms recovered_after_release per_burst_max_ms')
    for size in (7, 12, 16):
        probe(size)
print(f'PASS all gate, completion and content checks; elapsed_s={perf_counter() - started:.2f}')
