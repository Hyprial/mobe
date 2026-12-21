# OrgFS 空间成本：证据

2026-12-21 · 设计：[OrgFS 的线程和登记不随空间数增长](../design/orgfs-space-cost-2026-12-21.md) · 基线 `aed514c46b`

## 限度

- 没有真实 daemon、真实 Zenoh、Rust 传输或第二台设备。传输授权层（`TransportSessionAuthority`）是真的，它下面的会话是模拟的；文件和 fsync 是真的。
- 原型以替换函数的方式运行，不是产品代码。O2 用一层代理让一个登记对应多个原生订阅，因此授权层的准入、代次检查和重放对每个键都生效；增减键没有经过授权层的控制队列，产品要经过。
- 机器繁忙（负载见各表），时间只供同一表内比较。每格运行一次。线程数、登记数和送达数不受负载影响。
- 每次运行都用独立的 `MOBE_HOME`，设 `MOBE_NETWORK_ISOLATED=1`，并去掉 `CLAUDE_*`、`ANTHROPIC_*` 和代理变量。
- 用原生引擎。探针使用的 Python 源码取自 `941bbe0d29`。它与基线之间 `replicated_spaces` 目录没有差异。

## 1. 线程与登记（`probe_authority.py`）

「新增线程」依次为：打开、绑定、各收到一次广播、各同步一次之后的系统线程数，不含传输授权层自己的线程。

| 空间 | 方式 | 负载 | 新增线程 | 登记 | 已绑定 | 绑定 ms |
|---|---|---|---|---|---|---|
| 300 | 今天 | 10.1 | 625 / 633 / 888 / 1143 | 1022 of 1024 | 255 | 461.9 |
| 250 | O3 | 7.9 | 26 / 34 / 39 / 42 | 1003 of 1024 | 250 | 422.9 |
| 250 | O1 O3 | 8.0 | 26 / 33 / 38 / 41 | 1003 of 1024 | 250 | 154.7 |
| 1 | O1 O2 O3 | 17.8 | 26 / 33 / 34 / 35 | 6 of 1024 | 1 | 2.5 |
| 100 | O1 O2 O3 | 17.2 | 26 / 33 / 38 / 41 | 6 of 1024 | 100 | 39.5 |
| 300 | O1 O2 O3 | 17.1 | 26 / 34 / 39 / 42 | 6 of 1024 | 300 | 112.9 |
| 300 | O1 O2a | 16.8 | 625 / 632 / 932 / 1232 | 305 of 1024 | 300 | 187.5 |
| 540 | O1 O2a | 17.5 | 1105 / 1112 / 1623 / 2133 | 514 of 1024 | 510 | 496.5 |
| 300 | O1 O2a O3 | 17.9 | 26 / 34 / 39 / 42 | 305 of 1024 | 300 | 210.0 |

- 今天 300 个空间的一行以 `transport declaration capacity exhausted` 结束。1、100、250 个空间时今天为 36、432、1033 条线程，7、403、1003 个登记，见 [PAC 任务空间的证据](https://github.com/Hyprial/mobe/pull/1799)第 1.1 节。1、2、3、5 个空间的线程数和 1000 个空间的重启用时也在那里。
- `O2a` 只合并两个查询处理函数，不做第二次登记，每个空间剩一个更新订阅；`O2` 再把更新订阅合为一个登记。540 个空间的一行以 `transport callback registration capacity exhausted` 结束。
- O2 之后的 6 个登记是：公告、在线状态、目录的重建回调，以及更新订阅、同步查询、文件块查询。

## 2. 重建前后（`probe_rebuild.py`）

另一台设备向每个空间各发一次更新，再各查询一次。「正确送达」指恰好一次，且到达对应的空间。

| 方式 | 空间 | 时刻 | 正确送达 / 多余 | 查询有答复 | 登记 |
|---|---|---|---|---|---|
| 今天，去掉第二次登记 | 200 | 绑定后 | 200 / 0 | 200 | 803 |
| 今天，去掉第二次登记 | 200 | 第一次重建后 | 200 / 0 | 200 | 803 |
| 今天，去掉第二次登记 | 200 | 第二次重建后 | 200 / 0 | 200 | 803 |
| O1 O2 O3 | 300 | 绑定后 | 300 / 0 | 300 | 6 |
| O1 O2 O3 | 300 | 第一次重建后 | 300 / 0 | 300 | 6 |
| O1 O2 O3 | 300 | 第二次重建后 | 300 / 0 | 300 | 6 |
| 今天，去掉第二次登记 | 200 | 绑定后 | 200 / 0 | 200 | 803 |
| 今天，去掉第二次登记 | 200 | 重放失败后立即 | 1 / 0 | 0 | 803 |
| 今天，去掉第二次登记 | 200 | 第一次重建后 | 200 / 0 | 200 | 803 |
| 今天，去掉第二次登记 | 200 | 第二次重建后 | 200 / 0 | 200 | 803 |
| O1 O2 O3 | 300 | 绑定后 | 300 / 0 | 300 | 6 |
| O1 O2 O3 | 300 | 重放失败后立即 | 300 / 0 | 0 | 6 |
| O1 O2 O3 | 300 | 第一次重建后 | 300 / 0 | 300 | 6 |
| O1 O2 O3 | 300 | 第二次重建后 | 300 / 0 | 300 | 6 |
| O1 O2a | 300 | 绑定后 | 300 / 0 | 300 | 305 |
| O1 O2a | 300 | 第一次重建后 | 300 / 0 | 300 | 305 |
| O1 O2a | 300 | 第二次重建后 | 300 / 0 | 300 | 305 |

- 「重放失败」的各行：第一次重建时，一个查询处理函数的重放被故意拒绝，授权层的重建操作因此报错。授权层约 1 s 后自己重试，下一行是 1.5 s 后的结果。
- 保留第二次登记时也测过：200 个空间全部再登记一次，今天用 87、109 ms，`O1 O3` 用 105、105 ms。
- 第二次登记的一个早先版本在重建回调中直接登记，传输操作超时（`remains accepted`）：回调在授权层的 actor turn 内运行，而登记要等同一个 actor。删除第二次登记后，这个问题不再存在。

## 3. 更新突发（`probe_burst.py`）

4 条线程尽快送入，每个更新 2 KB。「拒收」会触发一次传输恢复。

| 登记方式 | 空间 | 更新 | 负载 | 送入用时 ms | 送达 | 拒收 |
|---|---|---|---|---|---|---|
| 每空间一个 | 300 | 300 | 12.3 | 6 | 300 | 0 |
| 每空间一个 | 300 | 1200 | 12.3 | 22 | 1200 | 0 |
| 每空间一个 | 300 | 10000 | 11.9 | 180 | 10000 | 0 |
| 每空间一个 | 1 | 1200 | 11.9 | 25 | 1200 | 0 |
| 共用一个 | 300 | 300 | 11.9 | 7 | 300 | 0 |
| 共用一个 | 300 | 1200 | 11.5 | 26 | 1200 | 0 |
| 共用一个 | 300 | 10000 | 11.5 | 250 | 10000 | 0 |
| 共用一个 | 1 | 1200 | 11.5 | 31 | 1200 | 0 |

回调只计数。产品的回调把更新放进该空间的队列，工作量相近，没有单独测过。

## 4. 查询排队（`probe_busy.py`）

节点的查询调度器是真的（排队上限见「共用」，4 条线程）。单个处理函数的排队上限（`QueryIoOwner`，128）在探针中模拟。`mixed`：空间 A 收到 200 或 400 个各需 50 ms 的查询，其间另 20 个空间各问一次。`storm`：同时询问 300 个空间，各需 1 ms。两种场景中，另一个不属于 OrgFS 的处理函数都穿插收到 20 个查询。

| 场景 | 处理函数 | 每空间上限 | 每处理函数上限 / 共用 | A：答复 / `busy` / 丢弃 | 其他空间：答复 / 丢弃 | 其他功能丢弃 | 其他空间最慢 ms |
|---|---|---|---|---|---|---|---|
| mixed 200 | 每空间 | 无 | 128 / 256 | 128 / 0 / 72 | 20 / 0 | 0 | 1815.0 |
| mixed 400 | 每空间 | 无 | 128 / 256 | 128 / 0 / 272 | 20 / 0 | 0 | 1800.6 |
| mixed 200 | 每节点 | 2 | 128 / 256 | 2 / 115 / 83 | 11 / 9 | 0 | 18.8 |
| mixed 200 | 每节点 | 2 | 256 / 256 | 2 / 198 / 0 | 20 / 0 | 0 | 30.2 |
| mixed 400 | 每节点 | 2 | 256 / 256 | 2 / 254 / 144 | 11 / 9 | 9 | 19.3 |
| mixed 200 | 每节点 | 2 | 256 / 512 | 2 / 198 / 0 | 20 / 0 | 0 | 31.4 |
| mixed 400 | 每节点 | 2 | 256 / 512 | 2 / 242 / 156 | 12 / 8 | 0 | 19.8 |
| storm | 每空间 | 无 | 128 / 256 | 0 / 0 / 0 | 244 / 56 | 4 | 95.5 |
| storm | 每节点 | 2 | 128 / 256 | 0 / 0 / 0 | 128 / 172 | 0 | 52.4 |
| storm | 每节点 | 2 | 256 / 256 | 0 / 0 / 0 | 244 / 56 | 4 | 97.4 |
| storm | 每节点 | 2 | 256 / 512 | 0 / 0 / 0 | 256 / 44 | 0 | 104.2 |

对方怎样看待丢弃和 `busy`，由读代码得出：没有答复时为 `no-holder-online`（`sync/pull.py:258-259`），它是唯一按整台设备计数的错误码，三次后暂停（`network/supplier_health.py:32,234-243`）；其他错误码，包括不认识的，只计入这个空间。

## 5. 写入延迟与池的大小（`probe_latency.py`）

64 个空间，4 KB 写入，持续 6 s，真实文件。只装入 O3。

| 每池线程 | 同时写入 | 负载 | 每秒写入 | p50 ms | p99 ms | 最慢 ms |
|---|---|---|---|---|---|---|
| 今天 | 8 | 9.6 | 638 | 12.1 | 23.2 | 53.3 |
| 2 | 8 | 10.0 | 785 | 9.7 | 19.7 | 78.3 |
| 4 | 8 | 10.0 | 723 | 10.5 | 23.5 | 61.6 |
| 8 | 8 | 9.8 | 725 | 10.4 | 20.4 | 118.3 |
| 今天 | 32 | 9.7 | 775 | 36.2 | 98.2 | 168.8 |
| 2 | 32 | 10.3 | 863 | 30.5 | 111.7 | 222.4 |
| 4 | 32 | 10.7 | 846 | 31.7 | 99.7 | 176.8 |
| 8 | 32 | 11.5 | 633 | 43.5 | 127.7 | 206.4 |

差别在单次运行的波动之内，不能用来选择大小。

## 6. 卡住的空间（`probe_stuck.py`）

状态池 4 条，备用最多 32 条，时限 2 s。所列数目的空间在同一时刻卡住，0.1 s 后向另外 6 个空间各写一次（最多等 14 s），然后再写一次（最多等 3 s），放开之后再写一次。每行一个进程。第一行的 0 用来对照。

```text
0 stuck, load 14.5: first writes 6 of 6, slowest 6.2 ms; workers 4; next writes 6 of 6, slowest 2.1 ms; after release 6 of 6, slowest 2.8 ms, workers 4
4 stuck, load 14.7: first writes 6 of 6, slowest 1908.9 ms; workers 8; next writes 6 of 6, slowest 2.4 ms; after release 6 of 6, slowest 3.4 ms, workers 4
8 stuck, load 14.7: first writes 6 of 6, slowest 3916.7 ms; workers 13; next writes 6 of 6, slowest 5.1 ms; after release 6 of 6, slowest 1.9 ms, workers 4
16 stuck, load 14.7: first writes 6 of 6, slowest 5936.5 ms; workers 25; next writes 6 of 6, slowest 5.4 ms; after release 6 of 6, slowest 2.4 ms, workers 4
32 stuck, load 14.9: first writes 6 of 6, slowest 7953.2 ms; workers 36; next writes 6 of 6, slowest 2.0 ms; after release 6 of 6, slowest 3.0 ms, workers 4
35 stuck, load 14.7: first writes 6 of 6, slowest 7933.8 ms; workers 36; next writes 6 of 6, slowest 2.2 ms; after release 6 of 6, slowest 3.0 ms, workers 4
36 stuck, load 14.5: first writes 0 of 6; workers 36; next writes 0 of 6; after release 6 of 6, slowest 3.5 ms, workers 4
```

第一版的备用线程一没有工作就退出，4 个空间卡住时，之后的写入又等了 2 s。改为不计入超时的线程后，之后的写入不再等待。

只测了本地写入。接收和同步在原型中的做法（把等待中的空间暂停）与设计不同，没有测远端更新。

## 7. 现有测试

`tests/daemon/orgfs/` 的 document、sync、join、lifecycle、coordinator、commands、presence、state，以及 `tests/daemon/conversations/two_node`，除去在这个环境中无法收集的 `test_first_read_cli.py`：装入 `O1 O2 O3` 后 465 passed，1 failed（分两部分运行）。失败的是 `test_rebuild_redeclares_lost_handlers_and_subscriptions`，它检查被删除的第二次登记，所用的替身没有授权层的重放。保留第二次登记时（`ORGFS_REDECLARE=1` 的早先版本）466 项全部通过。

## 8. 脚本

`PYTHONPATH` 含 `src`、仓库根目录和脚本目录，`PROBE_TMP` 指向一个空的临时目录。`ORGFS_LINE` 选择装入哪些部分；测试用 `-p line` 装入。

<details><summary><code>line.py</code></summary>

```python
"""Installs the prototypes named in ORGFS_LINE, for example "O1 O2 O3"."""
import os
def install():
    on = os.environ.get("ORGFS_LINE", "O1 O2 O3").split()
    if "O3" in on: import pools; pools.install()
    if "O2" in on or "O2a" in on: import node_level; node_level.GROUP = "O2" in on; node_level.install()
    if "O1" in on:
        from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime as R
        bind, announce = R.bind_transport, R._announce_all
        def once(self, *a, **k):
            self._binding = True
            try: result = bind(self, *a, **k)
            finally: self._binding = False
            announce(self); return result
        R.bind_transport = once
        R._announce_all = lambda self: None if getattr(self, "_binding", False) else announce(self)
def pytest_configure(config): install()
```

</details>

<details><summary><code>keyed.py</code></summary>

```python
"""Prototype O3: keyed work on a bounded pool. Replaces ``Keyed`` of pools.py.

- a worker that has been in one job for STUCK seconds does not count: workers start when a space waits, none is idle
  and fewer than ``limit`` others exist (or, to catch up in few steps, fewer than there are stuck ones);
- at most ``limit`` + SPARE in total; a worker that finds no work ends when more than ``limit`` others exist.
  One one-shot timer for the next worker that passes the time limit, no interval;
- work of a space whose state job is stuck is parked in the other pools and does not hold their workers.
"""
import collections, os, threading, time
STUCK, SPARE = float(os.environ.get("ORGFS_STUCK", 2.0)), 32
state_running, parked, tags = {}, {}, threading.Lock()     # tag -> start of its state job; tag -> [release]
class Keyed:
    def __init__(self, name, workers):
        self.cv, self.queues, self.ready = threading.Condition(), {}, collections.deque()
        self.name, self.limit, self.count, self.started, self.idle, self.busy, self.timer = name, workers, 0, 0, 0, {}, None
    def start(self):
        self.started += 1; self.count += 1
        threading.Thread(target=self.run, name=f"orgfs-{self.name}-{self.count}", daemon=True).start()
    def stuck(self): return sum(time.monotonic() - s >= STUCK for s in self.busy.values())
    def wake(self):                              # called with the lock held
        fresh = 0                                # started here, not yet at work
        while self.idle + fresh < len(self.ready):
            stuck = self.stuck()
            if self.started - stuck >= max(self.limit, stuck) or self.started >= self.limit + SPARE: break
            self.start(); fresh += 1
        if fresh == 0 and self.idle: self.cv.notify()
        if self.idle + fresh < len(self.ready) and self.timer is None and self.started < self.limit + SPARE:
            now = time.monotonic(); due = [s + STUCK - now for s in self.busy.values() if now - s < STUCK]
            self.timer = threading.Timer(min(due, default=STUCK) + 0.005, self.late); self.timer.daemon = True; self.timer.start()
    def late(self):
        with self.cv:
            self.timer = None
            if self.ready: self.wake()
    def submit(self, key, fn, tag=None):
        with self.cv:
            q = self.queues.get(key)
            if q is None: self.queues[key] = collections.deque([(fn, tag)]); self.ready.append(key); self.wake()
            else: q.append((fn, tag))
    def again(self, key):
        with self.cv: self.ready.append(key); self.wake()
    def run(self):
        me = threading.get_ident()
        while True:
            with self.cv:
                while not self.ready:
                    if self.started - self.stuck() > self.limit: self.started -= 1; return
                    self.idle += 1; self.cv.wait(); self.idle -= 1
                key = self.ready.popleft(); fn, tag = self.queues[key][0]
                if self.name != "state" and tag:
                    with tags:
                        if time.monotonic() - state_running.get(tag, time.monotonic()) >= STUCK:
                            parked.setdefault(tag, []).append(lambda k=key: self.again(k)); continue
                self.queues[key].popleft(); self.busy[me] = time.monotonic()
                if self.ready: self.wake()
            if self.name == "state":
                with tags: state_running[tag] = time.monotonic()
            try: fn()
            except BaseException: pass
            if self.name == "state":
                with tags: state_running.pop(tag, None); release = parked.pop(tag, [])
                for go in release: go()
            with self.cv:
                del self.busy[me]
                if self.queues[key]: self.ready.append(key); self.wake()
                else: del self.queues[key]
```

</details>

<details><summary><code>pools.py</code></summary>

```python
"""Prototype only: all spaces share a fixed set of workers; order is kept per space.

Three pools, because ingress and sync wait for state. The per-space state actor becomes
one shared actor whose handler never blocks. Installed by replacing functions.
"""
import collections, os, threading
from concurrent.futures import Future
from mobe.core.engine.effects import EffectLane
from mobe.core.engine.port.contracts import ActorSpec
from mobe.core.engine.port.host import ActorHost
from mobe.core.edge.adapters.storage.replicated_spaces.sync import space as S

N = int(os.environ.get("ORGFS_WORKERS", 4)); WORKERS = {"state": N, "ingress": N, "sync": N}

from keyed import Keyed

pools, guard = {}, threading.Lock()
def pool(name):
    with guard:
        if name not in pools: pools[name] = Keyed(name, WORKERS[name])
        return pools[name]

class SpaceQueue:
    """Stands in for the one-thread executors of SpaceSync."""
    def __init__(self, max_workers, thread_name_prefix):
        self.tag = thread_name_prefix[-12:]; self.pool, self.closed = pool("sync" if "sync" in thread_name_prefix else "ingress"), False
    def submit(self, fn, *args):
        if self.closed: raise RuntimeError("closed")
        future = Future()
        def run():
            if not future.set_running_or_notify_cancel(): return
            try: future.set_result(fn(*args))
            except BaseException as error: future.set_exception(error)
        self.pool.submit(id(self), run, self.tag); return future
    def shutdown(self, wait=True, cancel_futures=False): self.closed = True

class SpaceLane(EffectLane):
    def __init__(self, **k):
        self._tag = k["name"][len("orgfs-space-"):][:12]; self._one = threading.local(); start = threading.Thread.start
        self._shared = pool("state"); k["workers"] = 1
        try:
            threading.Thread.start = lambda t: None if t.name == f"{k['name']}-0" else start(t)
            super().__init__(**k)
        finally: threading.Thread.start = start
        self._threads = ()
    def submit_reserved(self, request):
        with self._condition: new = (request.operation_id, request.generation) not in self._submitted
        result = super().submit_reserved(request)
        if new and result.value == "accepted": self._shared.submit(id(self), self._turn, self._tag)
        return result
    def _turn(self): self._one.left = 1; self._run()
    def _take_request(self):
        if not self._one.left: return None
        self._one.left = 0
        with self._condition: return self._requests.popleft() if self._requests else None
    def close(self, timeout=5.0):
        with self._condition:
            self._closed = True
            return self._condition.wait_for(lambda: not self._pending, timeout)

class SpaceCell:
    def __init__(self, shared, spec): self.shared, self.handler, self.open = shared, spec.handler_factory(), True
    def tell(self, command):
        from mobe.core.engine.port.contracts import AdmissionResult
        return self.shared.tell((self, command)) if self.open else AdmissionResult.CLOSED
    def snapshot(self): return self.shared.snapshot()
    def stop(self, timeout=1.0): self.open = False; return True

def handle(message):
    cell, command = message
    if cell.open: cell.handler(command)

actors = {}  # keeps the host alive too, so its id is not reused
spawn, lane = ActorHost.spawn, ActorHost.effect_lane
def shared_spawn(self, spec):
    if not spec.name.startswith("orgfs-space-"): return spawn(self, spec)
    with guard:
        shared = actors.get(id(self), (None,))[0]
        if shared is None:
            shared = spawn(self, ActorSpec("orgfs-spaces-state", lambda: handle, mailbox_capacity=4096, supervision_profile="state_authority")); actors[id(self)] = (shared, self)
    return SpaceCell(shared, spec)
def shared_lane(self, **k):
    if not k["name"].startswith("orgfs-space-"): return lane(self, **k)
    return SpaceLane(cpu_accounting=self._config.cpu_accounting, **k)
def install(): ActorHost.spawn, ActorHost.effect_lane, S.ThreadPoolExecutor = shared_spawn, shared_lane, SpaceQueue
def pytest_configure(config): install()
```

</details>

<details><summary><code>node_level.py</code></summary>

```python
"""Prototype O2: per node one sync handler, one blob handler, one rebuild hook, and one registration that holds one
native subscription per held space. Wire keys do not change."""
import json, os, threading, time
from mobe.core.edge.adapters.storage.replicated_spaces.sync import space as S
from mobe.core.edge.adapters.storage.replicated_spaces.sync.blobs import blob_wildcard
from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import encode_error
from mobe.core.edge.adapters.transport.transport import session_actor as A
REDECLARE = os.environ.get("ORGFS_REDECLARE") == "1"   # the authority declares everything again by itself
GROUP = True                                              # False: O2a, one update registration per space
PER_SPACE = 2; Sync = S.StateSpaceSync
class Proxy:
    """Lets one declaration of the authority stand for many native subscriptions, so its admission and generation
    fence and its replay after a rebuild apply to every key. In the product this is a new declaration kind."""
    def __init__(self, native): self.__dict__.update(native=native, groups={})
    def __getattr__(self, name): return getattr(self.native, name)
    def subscribe(self, key, callback):
        return self.groups[key].bind(callback) if key in self.groups else self.native.subscribe(key, callback)
class Group:
    def __init__(self, authority):
        if not isinstance(authority._native, Proxy): authority._native = Proxy(authority._native)
        self.a, self.name, self.calls, self.native, self.observed, self.lock = authority, f"group:{id(self)}", {}, {}, None, threading.RLock()
        authority._native.groups[self.name] = self; self.token = authority._declare("subscribe", self.name, self.deliver)
    def bind(self, observed):                 # called at declaration and again at every replay
        with self.lock:
            old, self.native, self.observed = self.native, {}, observed
            for r in old.values(): r.close()
            for key in self.calls: self.native[key] = self.a._native.native.subscribe(key, observed)
        return self
    def close(self): pass
    def add(self, key, callback):
        with self.lock: self.calls[key] = callback; self.native[key] = self.a._native.native.subscribe(key, self.observed)
    def deliver(self, sample):
        f = self.calls.get(str(sample.key))
        if f: f(sample)
    def remove(self, key):
        with self.lock:
            self.calls.pop(key, None); r = self.native.pop(key, None)
            if r: r.close()
class Router:
    def __init__(self, sync):
        self.session, self.keys, self.node = sync.session, sync._keys, sync.node_id
        self.spaces, self.running, self.guard, self.regs, self.busy = {}, {}, threading.Lock(), [], 0
        self.group = Group(self.session) if GROUP and isinstance(self.session, A.TransportSessionAuthority) else None
    def handlers(self, blobs):
        pattern = self.keys.orgfs3_sync("SPACE", self.node).replace("SPACE", "*")
        self.regs.append(self.session.declare_query_handler(pattern, lambda k, p: self.sync(k, p)))
        if blobs: self.regs.append(self.session.declare_query_handler(blob_wildcard(self.keys), lambda k, p: self.blob(k, p)))
    def open(self, blobs):
        self.handlers(blobs)
        hook = getattr(self.session, "on_rebuild_complete", None) if REDECLARE else None
        self.stop = hook(self.rebuilt) if callable(hook) else None
    def rebuilt(self):        # runs in the actor turn of the transport: hand over, never declare here
        s = next(iter(self.spaces.values()), None); s and s._submit_worker(lambda _k: self.redeclare(), "rebuild")
    def redeclare(self, wait=1.0):
        s = next(iter(self.spaces.values()), None)
        while True:            # the new pair first, then the old one is closed: a failure leaves the old one answering
            old, self.regs = self.regs, []
            try: self.handlers(True); break
            except Exception as error:
                for r in self.regs: r.close()
                self.regs = old
                if s: s._log("warn", "orgfs.sync.redeclare-failed", detail=str(error), retryIn=wait)
                time.sleep(wait); wait = min(60.0, 2 * wait)
        for r in old:
            try: r.close()
            except Exception: pass
        if self.group is None:
            for x in list(self.spaces.values()): x._sub.close(); x._sub = self.session.subscribe(self.keys.orgfs3_update(x.space_id), x._admit_update)
        if s: s._log("info", "orgfs.sync.redeclared", spaces=len(self.spaces))
    def by_key(self, selector):      # the space is a segment of the key; a bad payload still reaches its space
        head, tail = self.keys.orgfs3_sync("SPACE", self.node).split("SPACE"); key = str(selector).split("?")[0]
        return key[len(head):len(key) - len(tail)] if key.startswith(head) and key.endswith(tail) else None
    def by_payload(self, payload):   # the blob key has no space
        try: return json.loads(bytes(payload or b"{}"))["spaceId"]
        except Exception: return None
    def route(self, selector, payload, name, missing, space):
        with self.guard:
            target = self.spaces.get(space); n = self.running.get(space, 0)
            if target is not None:
                if n >= PER_SPACE: self.busy += 1; return ((selector, encode_error(space_id=space, round=self.round(payload), supplier=self.node, code="busy", message="space is busy")),)
                self.running[space] = n + 1
        if target is None: return missing(selector, payload)
        try: return tuple(getattr(target, name)(selector, payload))
        finally:
            with self.guard: self.running[space] -= 1
    def round(self, payload):
        try: return str(json.loads(bytes(payload)).get("round", ""))
        except Exception: return ""
    def sync(self, selector, payload): return self.route(selector, payload, "_handle_sync", lambda *_: (), self.by_key(selector))
    def blob(self, selector, payload):
        any_space = next(iter(self.spaces.values()), None)
        return self.route(selector, payload, "_handle_blob", (lambda s, p: tuple(any_space._handle_blob(s, p))) if any_space else (lambda *_: ()), self.by_payload(payload))
routers, lock = {}, threading.Lock()
class Sub:
    def __init__(self, router, sync): self.router, self.sync = router, sync
    def close(self):
        r, s = self.router, self.sync; key = r.keys.orgfs3_update(s.space_id)
        if r.group: r.group.remove(key)
        else: s._sub.close()
        with lock:
            if r.spaces.get(s.space_id) is s: del r.spaces[s.space_id]
def declare(self):
    with lock:
        r = routers.get((id(self.session), self.node_id)); fresh = r is None
        if fresh: r = routers[(id(self.session), self.node_id)] = Router(self)
        r.spaces[self.space_id] = self
        if fresh: r.open(self.blob_store is not None)
    key = self._keys.orgfs3_update(self.space_id)
    if r.group: r.group.add(key, self._admit_update)
    else: self._sub = self.session.subscribe(key, self._admit_update)
    return [Sub(r, self)]
def install():
    Sync._declare = declare; init = Sync.__init__
    class NoHook:       # the per-space hook is not registered; the router has one
        def __init__(self, s): self.__dict__["s"] = s
        def __getattr__(self, n):
            if n == "on_rebuild_complete": raise AttributeError(n)
            return getattr(self.s, n)
    def patched(self, *a, **k): init(self, *a, **k)
    Sync.__init__ = patched
    src_hook = S.getattr if hasattr(S, "getattr") else getattr
    S.getattr = lambda o, n, *d: None if n == "on_rebuild_complete" else src_hook(o, n, *d)
```

</details>

<details><summary><code>probe_authority.py</code></summary>

```python
"""Threads and transport registrations with the real TransportSessionAuthority over a fake native session.

Usage: probe_authority.py <spaces> ["O1 O2 O3"]
States: opened (loaded, no transport), bound, received (one broadcast each), synced (one sync job each).
"""
import collections, json, os, sys, tempfile, time
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).parent))
if len(sys.argv) > 2: os.environ["ORGFS_LINE"] = sys.argv[2]; import line; line.install()
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.adapters.transport.transport import TransportSample
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
N = int(sys.argv[1]); root = Path(tempfile.mkdtemp(prefix=f"pacauth{N}-", dir=os.environ["PROBE_TMP"]))
class Reg:
    def close(self): pass
class Native:
    config = SimpleNamespace(connect=())
    def subscribe(s, k, c): return Reg()
    def observe_liveliness(s, k, c, history=True): return Reg()
    def declare_queryable(s, k, h): return Reg()
    def declare_query_handler(s, k, h): return Reg()
    def put(s, k, p): pass
    def get_liveliness(s, k, timeout=1.0): return []
    def session_health(s): return {"state": "open"}
    def close(s): pass
def start():
    return OrgFsRuntime(root / "a", node_id="origin-1", author="user:origin", device_owner_hint={"origin-1": "user:origin"}.get,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
def os_threads(): return len(os.popen(f"ps -M {os.getpid()}").read().splitlines()) - 1
r = start()
for i in range(N):
    sp = r.facade.create_space(f"pac-{i}").space_id
    r.facade.write_text(sp, "task.blocks", json.dumps({"state": "open"}), create_only=True, blocks=True)
r.close(); time.sleep(0.5); zero = os_threads()
row = {"spaces": N, "mode": sys.argv[2] if len(sys.argv) > 2 else "today", "load1": round(os.getloadavg()[0], 1)}
r = start(); time.sleep(0.3); row["opened"] = os_threads() - zero
a = TransportSessionAuthority(Native(), actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
alone = os_threads(); error = None; t = time.perf_counter()
try: r.bind_transport(a)
except BaseException as e: error = f"{type(e).__name__}: {e}"
row["bind_ms"] = round(1000 * (time.perf_counter() - t), 1); time.sleep(0.3)
extra = alone - zero - row["opened"]        # threads of the transport authority itself
row["bound"] = os_threads() - zero - extra; row["registrations"] = f"{len(a._callbacks)} of {a._declaration_capacity}"
ms = list(r._meshes.values()); row["spaces_bound"] = len(ms)
for m in ms: m._admit_update(TransportSample("k", b"x"))
time.sleep(1); row["received"] = os_threads() - zero - extra
for m in ms: m._submit_worker(lambda _k: None, "x")
time.sleep(2); row["synced"] = os_threads() - zero - extra; row["error"] = error; print(json.dumps(row), flush=True); os._exit(0)
```

</details>

<details><summary><code>probe_rebuild.py</code></summary>

```python
"""Updates, queries and registrations before and after a rebuild, real TransportSessionAuthority over an in-memory bus.
Usage: probe_rebuild.py <spaces> <"-"|"O1 O3"|"O1 O2 O3"> [fail]. fail: the first re-declaration of a query handler
fails. ORGFS_REDECLARE=0 with mode "-" also switches off the re-declaration of today."""
import collections, json, os, sys, tempfile, time
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).parent))
if sys.argv[2] != "-": os.environ["ORGFS_LINE"] = sys.argv[2]; import line; line.install()
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.sync import space as S
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.core.edge.adapters.transport.transport.session_actor import RefreshCallbacks, TransportSessionAuthority
from tests.daemon.orgfs.presence.test_orgfs_rebuild_catchup import _Bus, _Registration, _Session
got, events, fail = collections.Counter(), collections.Counter(), [0]
OFF = "O2" in sys.argv[2] or os.environ.get("ORGFS_REDECLARE") == "0"
if OFF: S.StateSpaceSync._rebuild_completed = lambda self: None
S.StateSpaceSync._admit_update = lambda self, sample: got.update([(self.space_id, str(sample.key))])
class Native(_Session):
    config = SimpleNamespace(connect=())
    def observe_liveliness(s, k, c, history=True): return _Registration(lambda: None)
    def get_liveliness(s, k, timeout=1.0): return []
    def session_health(s): return {"state": "open"}
    def close(s): pass
    def declare_query_handler(s, k, h):
        if fail[0]: fail[0] -= 1; raise RuntimeError("declaration refused")
        return super().declare_query_handler(k, h)
bus = _Bus(); keys = KeySpace(); N = int(sys.argv[1])
a = TransportSessionAuthority(Native(bus, "n1"), actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
r = OrgFsRuntime(Path(tempfile.mkdtemp(prefix="orgreb-", dir=os.environ["PROBE_TMP"])) / "a", node_id="n1", author="user:a", device_owner_hint={"n1": "user:a"}.get,
    logger=lambda level, event, **f: events.update([event]), actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
ids = [r.facade.create_space(f"s{i}").space_id for i in range(N)]; r.bind_transport(a); peer = bus.session("peer")
def check(tag):
    got.clear()
    for s in ids: peer.put(keys.orgfs3_update(s), b"x")
    time.sleep(0.5); right = sum(got[(s, keys.orgfs3_update(s))] == 1 for s in ids)
    answered = sum(bool(peer.query(keys.orgfs3_sync(s, "n1"), b"{}")) for s in ids)
    print(json.dumps({"mode": sys.argv[2], "spaces": N, "at": tag, "load1": round(os.getloadavg()[0], 1), "updates_once_at_the_right_space": right, "stray": sum(got.values()) - right,
        "sync_answered": answered, "registrations": len(a._callbacks), "redeclared": events["orgfs.sync.redeclared"], "failed": events["orgfs.sync.redeclare-failed"]}), flush=True)
check("bound")
for n in range(2):
    if n == 0 and "fail" in sys.argv: fail[0] = 1
    try: a._call(RefreshCallbacks())
    except Exception as e: print("the rebuild itself reports:", type(e).__name__, e, flush=True)
    if n == 0 and "fail" in sys.argv: check("just after the failure"); time.sleep(1.5)
    time.sleep(0.5); check(f"rebuild {n + 1}")
os._exit(0)
```

</details>

<details><summary><code>probe_burst.py</code></summary>

```python
"""Update bursts through the real transport authority: one registration per space, or one for all.
Usage: probe_burst.py <own|one> <spaces> <samples>. 4 native lanes deliver as fast as they can."""
import json, os, sys, threading, time
from types import SimpleNamespace
from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
mode, N, M = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]); native = {}
class Reg:
    def close(self): pass
class Native:
    config = SimpleNamespace(connect=())
    def subscribe(s, k, c): native[k] = c; return Reg()
    def session_health(s): return {"state": "open"}
    def close(s): pass
a = TransportSessionAuthority(Native(), actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
got, guard = [0], threading.Lock()
def callback(sample):
    with guard: got[0] += 1
keys = [f"u/{i}" for i in range(N)]
if mode == "own": [a.subscribe(k, callback) for k in keys]
else:
    a.subscribe(keys[0], callback); one = native[keys[0]]
    for k in keys: native[k] = one
body = b"x" * 2048
def lane(n):
    for i in range(n, M, 4):
        k = keys[i % N]; native[k](SimpleNamespace(key=k, payload=body, kind="put"))
t = time.perf_counter(); ts = [threading.Thread(target=lane, args=(n,)) for n in range(4)]; [x.start() for x in ts]; [x.join() for x in ts]
sent = time.perf_counter() - t; time.sleep(0.6)
print(json.dumps({"mode": mode, "spaces": N, "samples": M, "load1": round(os.getloadavg()[0], 1), "sent_ms": round(1000 * sent), "delivered": got[0], "refused": a._rejected, "recovery_needed": a._generation_rejected}), flush=True); os._exit(0)
```

</details>

<details><summary><code>probe_busy.py</code></summary>

```python
"""One busy space against the others behind one node-level query handler, with the real query dispatcher (256 + 4 workers).
Usage: probe_busy.py <limit per space> <outstanding per handler> <mixed|storm> <shared queue> <queries for A>. The per-handler limit is modelled, the
dispatcher is real. mixed: space A gets that many queries of 50 ms, 20 other spaces ask once each in between.
In both, a handler that is not OrgFS gets 20 queries of 1 ms in between. storm: one device comes online and asks 300 spaces at once, 1 ms each. limit 0 and "own": one handler per space, as today."""
import json, os, sys, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent)); import node_level as N
from mobe.core.edge.adapters.transport.transport import query_actor as Q
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.core.edge.adapters.transport.transport.zenoh.dispatchers import _QueryDispatcher
N.PER_SPACE = int(sys.argv[1]) or 10**6; keys = KeySpace()
class Session: pass
class Sync:
    def __init__(s, space, slow): s.space_id, s.node_id, s.session, s._keys, s.slow = space, "n1", Session(), keys, slow
    def _handle_sync(s, selector, payload): time.sleep(0.05 if s.slow else 0.001); return ((selector, b"ok"),)
r = N.Router(Sync("A", True)); COUNT = int(sys.argv[5]); STORM = sys.argv[3] == "storm"; r.spaces = {"A": Sync("A", True), **{f"B{i}": Sync(f"B{i}", False) for i in range(300)}}
d = _QueryDispatcher(int(sys.argv[4])); done, dropped, guard = {}, [], threading.Lock()
class Query:
    def __init__(s, space): s.space, s.selector, s.payload, s.at = space, keys.orgfs3_sync(space, "n1"), json.dumps({"spaceId": space, "round": "1"}).encode(), time.perf_counter()
    def drop(s):
        with guard:
            if s not in done: dropped.append(s.space)
def answer(q):
    out = r.sync(q.selector, q.payload)
    with guard: done[q] = (1000 * (time.perf_counter() - q.at), b"busy" in out[0][1])
plain = [0]
def ask_plain():
    q = Query("B0")
    def run(q):
        time.sleep(0.001)
        with guard: plain[0] += 1
    d.submit("status", run, q, q)
CAP = int(sys.argv[2]); OWN = sys.argv[1] == "0"; import collections; live = collections.Counter()              # QueryIoOwner: at most 128 outstanding for one handler
def ask(space):
    q = Query(space)
    with guard:
        if live[space if OWN else 0] >= CAP: dropped.append(space); return
        live[space if OWN else 0] += 1
    def run(q):
        try: answer(q)
        finally:
            with guard: live[space if OWN else 0] -= 1
    d.submit("sync", run, q, q)
if STORM:
    for i in range(300):
        ask(f"B{i}")
        if i % 15 == 14: ask_plain()
else:
    for i in range(COUNT):
        ask("A")
        if i % (COUNT // 20) == COUNT // 20 - 1: ask(f"B{i // (COUNT // 20)}"); ask_plain()
time.sleep(3); b = [v[0] for q, v in done.items() if q.space != "A"]
print(json.dumps({"case": sys.argv[3], "handler": "per space" if OWN else "per node", "per_space": None if OWN else N.PER_SPACE, "per_handler": CAP, "shared": int(sys.argv[4]), "A_queries": COUNT, "plain_answered": plain[0], "plain_dropped": 20 - plain[0], "A_answered": sum(1 for q, v in done.items() if q.space == "A" and not v[1]), "A_busy": sum(v[1] for v in done.values()), "A_dropped": dropped.count("A"), "others_answered": len(b), "others_dropped": (300 if STORM else 20) - len(b), "others_slowest_ms": round(max(b), 1) if b else None}), flush=True); os._exit(0)
```

</details>

<details><summary><code>probe_latency.py</code></summary>

```python
"""Write latency against pool size. Usage: probe_latency.py <today|N> <writers>. 64 spaces, 4 KB writes, 6 s, real files."""
import json, os, random, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
if sys.argv[1] != "today": os.environ.update(ORGFS_WORKERS=sys.argv[1], ORGFS_LINE="O3"); import line; line.install()
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
root = Path(tempfile.mkdtemp(prefix="orglat-", dir=os.environ["PROBE_TMP"])); W = int(sys.argv[2])
r = OrgFsRuntime(root / "a", node_id="n1", author="user:a", device_owner_hint={"n1": "user:a"}.get,
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
ids = [r.facade.create_space(f"s{i}").space_id for i in range(64)]; took, end = [], time.monotonic() + 6
def writer(w):
    rnd, n = random.Random(w), 0
    while time.monotonic() < end:
        n += 1; t = time.perf_counter(); r.facade.write_text(rnd.choice(ids), f"w{w}-{n % 8}.txt", f"{n}" + "x" * 4096); took.append(1000 * (time.perf_counter() - t))
ts = [threading.Thread(target=writer, args=(w,)) for w in range(W)]
[t.start() for t in ts]; [t.join() for t in ts]; took.sort(); q = lambda p: round(took[int(p * (len(took) - 1))], 1)
print(json.dumps({"workers": sys.argv[1], "writers": W, "load1": round(os.getloadavg()[0], 1), "writes_per_s": round(len(took) / 6), "p50": q(.5), "p99": q(.99), "max": q(1)}), flush=True); os._exit(0)
```

</details>

<details><summary><code>probe_stuck.py</code></summary>

```python
"""What stuck spaces do to the others when all spaces share 4 state workers and up to 32 spares.
Usage: probe_stuck.py <stuck>. That many spaces get stuck at the same moment; then 6 other spaces write once each."""
import os, sys, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent)); os.environ["ORGFS_LINE"] = "O3"; import line; line.install()
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
K = int(sys.argv[1]); LIMIT = 14
fs = LocalOrgFs(author="user:origin", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
ids = [fs.create_space(f"s{i}").space_id for i in range(K + 6)]
real, stuck, gate = LocalOrgFs._execute_space_operation, set(ids[:K]), threading.Event()
def slow(self, op):
    if getattr(op, "space_id", None) in stuck: gate.wait()
    return real(self, op)
LocalOrgFs._execute_space_operation = slow
def workers(): return sum(t.name.startswith("orgfs-state-") for t in threading.enumerate())
def others(tag, limit):
    done, threads = [], []
    for s in ids[K:]:
        def one(s=s):
            w = time.perf_counter(); fs.write_text(s, f"{tag}.txt", "v"); done.append(1000 * (time.perf_counter() - w))
        t = threading.Thread(target=one, daemon=True); t.start(); threads.append(t)
    end = time.monotonic() + limit
    for t in threads: t.join(max(0, end - time.monotonic()))
    return f"{len(done)} of 6" + (f", slowest {max(done):.1f} ms" if done else "")
for s in stuck: threading.Thread(target=lambda s=s: fs.write_text(s, "a.txt", "v"), daemon=True).start()
time.sleep(0.1); first = others("first", LIMIT); held = workers(); again = others("again", 3)
gate.set(); time.sleep(1); print(f"{K} stuck, load {os.getloadavg()[0]:.1f}: first writes {first}; workers {held}; next writes {again}; after release {others('after', 3)}, workers {workers()}", flush=True); os._exit(0)
```

</details>

## 9. 今天的公告次数和登记计数

基线代码，真实的传输授权层，底层会话为模拟。「报告」是 `projection().registrations`，「实际」是授权层判断是否已满所用的数，多出的是重建回调。

| 空间 | 登记上限 | 公告次数 | 绑定的空间 | 报告 | 实际 | 结果 |
|---|---|---|---|---|---|---|
| 100 | 1024 | 100 | 100 | 302 | 403 | 能启动 |
| 30 | 100 | 24 | 24 | 74 | 98 | 启动失败：`transport declaration capacity exhausted` |

## 10. 独立审查中的测量

审查者在自己的隔离工作树上运行，没有重跑全部脚本。与本文有关的结果：

- 原型的第一次节点级登记失败后，两个空间都已绑定并公告，但没有任何查询处理函数，授权层重建后也没有。设计 §2 因此改由目录管理这两项登记。
- 依次删除最后两个空间后，公告的长度为 2、1，没有 0，直到关闭才发出空列表。
- 一个卡住的空间积下 32 笔写入，或 32 个空间各一笔，并且挂有同步时，另一个空间的第一笔写入被拒绝：`resource-exhausted: orgfs post-commit effect lane is overloaded`。今天的代码也是这样。
- 用另一个连接锁住文件块引用的 SQLite 库 2.3 s，普通的 `write_bytes` 一直占着空间的状态线程，放开后成功。
- 只计 OrgFS 自己的登记时，446 个空间用 448 个回调登记，510 个空间用满 512 个。第 1 节中 540 个空间的一行在 510 个时停止，当时启动已中断，少一个目录的重建回调。
- 重跑第 3、4 节的三种负载，结果与表中一致，时间略有不同。
