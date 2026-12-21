# PAC 任务空间：证据

2026-12-21 · 设计：[设备之间的 PAC 进度放进 OrgFS](../design/pac-progress-orgfs-2026-12-21.md) · 基线 `941bbe0d29`

## 限度

- 没有真实 daemon、真实 Zenoh 或第二台设备。双方在同一进程内，用测试中的同步总线相连，文件和 fsync 是真的。
- **第 1 节的总线没有登记上限。**真实的传输授权层只有 1024 个登记，约 255 个空间后抛错（#1802），所以 300 和 1000 个空间的各行今天在真实传输上达不到，只说明增长方式。真实授权层的结果见第 1.1 节。
- 机器繁忙，时间只供同一表内比较。线程数、消息数和 fsync 次数不受负载影响。每格运行一次。
- 每次运行都用独立的 `MOBE_HOME`，设 `MOBE_NETWORK_ISOLATED=1`，并去掉 `CLAUDE_*`、`ANTHROPIC_*` 和代理变量。
- 原生引擎用同一台机器上已有的构建，其 `source_sha256` 为 `2ae0743ac655…`，`crates/mobe-core` 和 `crates/mobe-py` 的最后提交与基线相同。第 1、2、4、5 节和第 4.1 节用原生引擎，第 3、6 节用 `reference-abi`。
- 共用工作线程是以替换函数方式运行的原型，不是产品代码。

## 1. 每个空间的成本（`probe_spaces.py`）

| 引擎与方式 | 空间 | 负载 | 新增系统线程 | 其中 Python 线程 / 内存 MB / 传输登记 | 重启 ms（总 / CPU） | 创建 / 元数据 / 邀请 / 写入，中位 ms | 维护 ms | 移除并清理 ms |
|---|---|---|---|---|---|---|---|---|
| 原生，今天 | 1 | 12.2 | 16 | 12 / 1.6 / 3 | 5.3 / 7.1 | 4.6 / 1.6 / 1.5 / 3.6 | 0.2 | 4.4 / 4.4 / 4.4 |
| 原生，今天 | 100 | 12.3 | 313 | 210 / 22.3 / 300 | 259.3 / 343.0 | 2.6 / 2.1 / 1.0 / 1.9 | 2.0 | 3.9 / 5.3 / 9.2 |
| 原生，今天 | 1000 | 9.3 | 3013 | 2010 / 208.3 / 3000 | 7741.0 / 9586.4 | 2.6 / 9.3 / 1.8 / 3.3 | 16.8 | 10.0 / 10.7 / 13.3 |
| 原生，共用工作线程 | 1 | 13.6 | 24 | 21 / 1.9 / 3 | 3.5 / 4.2 | 4.4 / 1.2 / 1.7 / 2.3 | 0.2 | 3.4 / 3.4 / 3.4 |
| 原生，共用工作线程 | 100 | 13.7 | 24 | 21 / 11.0 / 300 | 157.7 / 189.7 | 2.0 / 1.6 / 0.6 / 1.6 | 1.8 | 2.7 / 3.1 / 21.1 |
| 原生，共用工作线程，只公告一次 | 1000 | 14.0 | 24 | 21 / 91.4 / 3000 | 1272.9 / 1490.3 | 2.1 / 2.9 / 1.3 / 2.7 | 15.2 | 3.2 / 3.9 / 10.5 |
| 原生，只公告一次 | 1000 | 9.7 | 3013 | 2010 / 208.9 / 3000 | 1934.2 / 3054.5 | 2.3 / 4.8 / 1.9 / 2.9 | 16.5 | 4.4 / 5.1 / 37.7 |
| 原生，共用工作线程（接收 2 条） | 1000 | 9.3 | 22 | 19 / 91.5 / 3000 | 6496.5 / 6999.5 | 1.7 / 6.8 / 1.1 / 2.4 | 17.1 | 8.3 / 9.2 / 10.8 |
| reference-abi，今天 | 1 | 14.6 | 未单独计数 | 16 / 1.5 / 3 | 3.8 / 4.3 | 4.0 / 2.2 / 1.5 / 2.3 | 0.1 | 3.4 / 3.4 / 3.4 |
| reference-abi，今天 | 100 | 14.7 | 未单独计数 | 313 / 23.4 / 300 | 226.7 / 315.3 | 2.1 / 3.0 / 0.9 / 2.0 | 1.6 | 3.9 / 4.8 / 6.6 |
| reference-abi，今天 | 300 | 15.1 | 未单独计数 | 913 / 67.5 / 900 | 1040.5 / 1311.5 | 2.2 / 4.4 / 1.2 / 2.2 | 4.1 | 5.2 / 6.8 / 8.2 |
| reference-abi，今天 | 1000 | 14.6 | 未单独计数 | 3013 / 221.1 / 3000 | 7547.7 / 9646.7 | 3.2 / 11.7 / 2.5 / 4.2 | 16.5 | 7.8 / 9.2 / 305.0 |

- `reference-abi` 的 Python 线程数已包含 actor。原生引擎的 actor 线程不是 Python 线程，所以用 `ps -M` 数系统线程。
- 「新增系统线程」的计数状态：已绑定，每个空间收到过自己写入的广播，没有做过同步，所以每个空间 3 条；不含空的运行时已有的线程。
- 本表的共用工作线程一次启动全部线程。之后原型改为按需启动，见第 1.1 节。
- 共用工作线程为状态、接收、同步各 4 条。标明「接收 2 条」的一格是较早的设置，只用于区分两个改动对重启的影响。
- 「只公告一次」对应参数 `once`，1 和 100 两格没有启用。
- 静置 5 s 的 CPU 都不超过 0.03%，不含维护。
- 600 个空间重启时的剖析：公告内容的计算调用了 360000 次，即 600 × 600。

### 1.1 真实的传输授权层（`probe_authority.py`）

真实的 `TransportSessionAuthority`，底层会话为模拟。原生引擎，系统线程数，含进程的固定线程，不含授权层自己的：

| 空间 | 方式 | 负载 | 已打开 | 已绑定 | 各收到一次广播 | 各做过一次同步 | 登记 | 绑定 ms |
|---|---|---|---|---|---|---|---|---|
| 1 | 今天 | 14.3 | 27 | 34 | 35 | 36 | 7 of 1024 | 2.7 |
| 1 | 共用工作线程，按需启动 | 14.3 | 26 | 33 | 34 | 35 | 7 of 1024 | 2.8 |
| 100 | 今天 | 14.3 | 225 | 232 | 332 | 432 | 403 of 1024 | 143.7 |
| 100 | 共用工作线程，按需启动 | 14.3 | 26 | 33 | 37 | 41 | 403 of 1024 | 138.3 |
| 250 | 今天 | 14.3 | 525 | 532 | 782 | 1033 | 1003 of 1024 | 482.5 |
| 250 | 共用工作线程，按需启动 | 14.3 | 26 | 34 | 38 | 42 | 1003 of 1024 | 491.1 |

- 同步线程由重建回调启动，它会重新登记；之后登记数不变，没有泄漏。
- 先由其他部分登记 320 个订阅，再绑定 200 个空间：绑定 175 个后抛出 `transport declaration capacity exhausted`，登记 1022 / 1024。

空间很少时新增的系统线程（`probe_spaces.py`，进程内总线）：

| 空间 | 今天 | 共用工作线程，按需启动 |
|---|---|---|
| 1 | 16 | 15 |
| 2 | 19 | 15 |
| 3 | 22 | 16 |
| 5 | 28 | 16 |

## 2. 一次任务（`probe_task.py`）

毫秒为最小 / 中位 / 最大，7 次。`put` 是发布的消息，`fsync` 是双方合计。加入时的查询没有计数。

```text
create again with the same id: already-exists
both sides write different keys at the same time: 10 of 10 kept, copies equal
{"step": "create+invite", "ms": [6.7, 9.2, 10.4], "counts": {"fsync": 18, "put": 7}}
{"step": "join", "ms": [7.3, 9.6, 13.8], "counts": {"fsync": 12, "put": 2}}
{"step": "request", "ms": [5.1, 5.3, 6.4], "counts": {"fsync": 7, "put": 2}}
{"step": "result", "ms": [4.7, 5.5, 10.1], "counts": {"fsync": 7, "put": 2}}
{"step": "decision", "ms": [4.3, 5.5, 6.1], "counts": {"fsync": 7, "put": 2}}
{"step": "remove member, executor sees it", "ms": [4.3, 4.8, 7.0], "counts": {"fsync": 2, "put": 1}}
{"step": "origin purge", "ms": [2.6, 3.1, 4.1], "counts": {"fsync": 6}}
load1 55.6
```

## 3. 加入、事件与清理（`probe_access.py`）

```text
exec-1 joins before the invitation: OrgFsError:not-a-member:not-a-member
exec-1 joins by id, no user step: joined pac | reads: {"state": "open"}
origin-2 joins by id, no user step: joined pac | reads: {"state": "open"}
executor writes 'done': origin events [('modified', 'done')] | executor's own events [('modified', 'done')]
origin cancels: executor events [('modified', 'cancelled')]
at restart origin reads: cancelled
after catch-up origin reads: True | events [('modified', 'late result')]
removed account still holds: {"state": "late result"} | write: OrgFsError:not-a-member:
executor purges its leftover copy: OrgFsError:space-purge-refused:not-local-owner
```

`exec` 是另一个账号，`origin-2` 是派发方账号的第二台设备。

## 4. 卡住的空间与丢失的更新

共用工作线程，本机写入（`probe_stuck.py`）：

```text
0 stuck: 6 of 6 other spaces finished in 2 s, slowest 2.2 ms
1 stuck: 6 of 6 other spaces finished in 2 s, slowest 1.6 ms
2 stuck: 6 of 6 other spaces finished in 2 s, slowest 1.8 ms
3 stuck: 6 of 6 other spaces finished in 2 s, slowest 3.9 ms
4 stuck: 0 of 6 other spaces finished in 2 s
released: 6 of 6 other spaces finished in 2 s, slowest 3.6 ms
```

共用工作线程，远端更新（`probe_lost.py stuck`）。两台设备在同一进程内，共用同一组线程，所以只测到 3 个：

```text
0 stuck at the receiver: 4 of 4 other spaces received a remote update
1 stuck at the receiver: 4 of 4 other spaces received a remote update
2 stuck at the receiver: 4 of 4 other spaces received a remote update
3 stuck at the receiver: 4 of 4 other spaces received a remote update
released: yes, 0 ms
```

接收线程只有 2 条时，卡住 2 个空间就使其他 4 个空间都收不到远端更新，所以改为 4 条。

双方在线，丢掉一次写入的全部更新，之后不再写入；另测大正文（`probe_lost.py lost`，未改动的线程）。`reader` 是缺少更新的一方，`writer` 是写入的一方。写入的一方在自己的下一轮维护中补上，两个方向都是如此，运行两次结果相同。`composition/state/sync.py` 的注释也写明由较新的一方发起。

更正：较早的版本称执行方的维护补不上。那是探针每个情形都把时钟拨回，使维护未到期而没有运行；改用连续的时钟后不再出现。


```text
origin writes, 2 updates dropped | arrives by itself in 1.5 s: NO
   maintenance on the reader only: NO, after 4 pass(es), events []
origin writes, 2 updates dropped | arrives by itself in 1.5 s: NO
   maintenance on the writer only: yes, 7 ms, after 1 pass(es), events ['modified', 'modified']
executor writes, 2 updates dropped | arrives by itself in 1.5 s: NO
   maintenance on the reader only: yes, 8 ms, after 1 pass(es), events ['modified']
executor writes, 2 updates dropped | arrives by itself in 1.5 s: NO
   maintenance on the writer only: yes, 5 ms, after 1 pass(es), events ['modified']
origin writes, 2 updates dropped | arrives by itself in 1.5 s: NO
   maintenance on the reader only: NO, after 4 pass(es), events []
origin writes, 2 updates dropped | arrives by itself in 1.5 s: NO
   maintenance on the writer only: yes, 8 ms, after 1 pass(es), events ['modified', 'modified']
executor writes, 2 updates dropped | arrives by itself in 1.5 s: NO
   maintenance on the reader only: yes, 7 ms, after 1 pass(es), events ['modified']
executor writes, 2 updates dropped | arrives by itself in 1.5 s: NO
   maintenance on the writer only: yes, 8 ms, after 1 pass(es), events ['modified']
text of 256 KiB: write ok, arrives live: yes, 8 ms
   after one maintenance pass: yes, 0 ms
text of 1024 KiB: write ok, arrives live: yes, 29 ms
   after one maintenance pass: yes, 5 ms
text of 2100 KiB: write ok, arrives live: yes, 69 ms
   after one maintenance pass: yes, 10 ms
text of 4000 KiB: write ok, arrives live: yes, 135 ms
   after one maintenance pass: yes, 20 ms
```

### 4.1 结束、连续任务与两个执行方（`probe_end.py`）

`end`：移除成员的通知丢失。派发方还持有空间时，被移除的一方补拉一次就能得知；派发方已清理后得不到答复。所以设计在移除 10 s 后才清理。

```text
removal lost; origin still holds the space | executor sees members ['user:exec', 'user:origin']
  one pull by the executor: sees its removal after 5 ms
removal lost; origin already purged | executor sees members ['user:exec', 'user:origin']
  one pull by the executor: sees its removal NO
```

`many`：派发方一侧，真实的传输授权层，底层会话为模拟。逐个创建、邀请、写入、移除并清理 300 个空间。只有派发方，没有执行方的加入，也没有上面的 10 s。

```text
before registrations 3 OS threads 62 spaces 0
300 tasks in 2.6 s, most registrations 7
after registrations 3 OS threads 62 spaces 0
```

`two`：一个派发方、两个执行方，每次丢掉一次写入的全部更新，三台设备都运行维护，时钟每步前进 72 s。派发方连续丢失时，第二个执行方要等的轮数逐次增加，因为这类补拉按空间退避。写入方或等待方直接补拉一次则立即送到，这是设计中「迟到的答复」的依据。

```text
loss 1, origin-1 wrote: 72 s passes until each device has it {'exec-2': 1, 'exec-1': 1}
loss 1, exec-1 wrote: 72 s passes until each device has it {'origin-1': 1, 'exec-2': 1}
loss 2, origin-1 wrote: 72 s passes until each device has it {'exec-1': 1, 'exec-2': 2}
loss 2, exec-1 wrote: 72 s passes until each device has it {'origin-1': 1, 'exec-2': 1}
loss 3, origin-1 wrote: 72 s passes until each device has it {'exec-1': 1, 'exec-2': 3}
loss 3, exec-1 wrote: 72 s passes until each device has it {'origin-1': 1, 'exec-2': 1}
origin-1 wrote and pulls once from exec-1: arrives after 5 ms
exec-1 wrote and pulls once from origin-1: arrives after 4 ms
```

### 4.2 其他限度

- 重启后的补拉（第 3 节）由手动运行两次维护触发，第一次只启动计时。真实 daemon 重启后，由什么在多久后触发，没有测过。读代码得知：绑定时会重放已知在线的设备，并对每台补拉本机持有的空间（`composition/directory.py` 的 `_supplier_became_online`、`_supplier_sync_effects`）。
- 「同时写不同的键全部保留」是在线测得的，并在 `stale-write` 时重试。离线并发写入按键合并，因为写入只设置有变化的键（`document/blocks.py` 的 `replace_blocks`），没有单独测过。
- 静置 CPU 不含维护。维护每轮遍历每个空间，1000 个空间约 17 ms。
- 共用工作线程原型的已知缺口（共用邮箱容量、一处失败影响全部空间、检出用的线程、按对象编号作键、吞掉异常）由 OrgFS 专项（[#1808](https://github.com/Hyprial/mobe/issues/1808)）处理。
- 设计中「请求、收到、结果、决定」的 8 条消息和 28 次 fsync 没有直接测量，是把每次写入的 2 条消息、7 次 fsync 相加。

## 5. 现有测试

`tests/daemon/orgfs/` 的 document、sync、join、lifecycle、coordinator、commands、presence、state，以及 `tests/daemon/conversations/two_node`，除去在这个环境中无法收集的 `test_first_read_cli.py`：未改动 466 passed，装入 `shared_workers.py`（按需启动）后 466 passed。

原型第一次运行有 3 项失败，原因是它用对象编号作键，而编号被重用；修正后如上。

## 6. 方向确定之前的结果

负责人定方向之前，比较过「继续点对点」与「进度放进一个长期共享的空间」。保留事实，结论已被取代。

一次请求加一次结果，请求正文 4 KB。`today` 是点对点，`files`、`blocks` 是一个长期空间中的两种布局。

| 模式 | 历史 | CPU 中位 ms | 负载 | 次数 |
|---|---|---|---|---|
| `today` | 10 | 19.8 | 11.2 | `{"message_bytes": 11648, "messages": 8, "sqlite_commits": 5}` |
| `blocks` | 10 | 15.5 | 11.2 | `{"commands": 3, "delta.write": 12, "fsyncs": 21, "pending.rename": 3, "update_bytes": 6632, "updates_applied": 6}` |
| `files` | 10 | 17.0 | 11.2 | `{"commands": 3, "delta.write": 12, "fsyncs": 27, "pending.rename": 3, "update_bytes": 6934, "updates_applied": 6}` |
| `today` | 1000 | 19.3 | 11.7 | `{"message_bytes": 11648, "messages": 8, "sqlite_commits": 5}` |
| `blocks` | 1000 | 292.4 | 11.7 | `{"commands": 3, "delta.write": 12, "fsyncs": 21, "pending.rename": 3, "update_bytes": 6639, "updates_applied": 6}` |
| `files` | 1000 | 258.0 | 12.6 | `{"commands": 3, "delta.write": 12, "fsyncs": 27, "pending.rename": 3, "update_bytes": 6948, "updates_applied": 6}` |

- 长期空间的成本随历史增长。每个任务一个空间，就没有这个问题。
- `probe_space.py`：共享空间中，可写成员能改写他人的字段，作者也由写入方自填；只读成员直接发出的更新也被接受。设计把这一点列为不处理。
- 点对点的回传循环改为由写库方发信号后，空闲扫描为 0（`wake_prototype.py`、`probe_wake.py`）。这个循环将随旧通道删除，所以没有采用：

```text
scans in 8 idle seconds, nothing unsettled: 0
20 inline results: {'accepted': 20} | most sends for one request: 1
queued result: (queued) returned after 1.0 s
commit lands after the caller gave up: PacGraphTimeout:PAC_GRAPH_PENDING returned after 1.6 s
control, same without the writer's signal: PacGraphTimeout:PAC_GRAPH_PENDING NOT returned in 5 s
peer away for 4 s: 3 tries, then returned after 0.7 s
writer dies after its commit: PacGraphTimeout:PAC_GRAPH_PENDING returned after 0.7 s
close while asleep: 0.07 s, thread alive: False
```

- 把回传循环整个停掉，`test_pac_remote_workflow.py` 仍然 22 passed。现有测试没有覆盖这个循环。

## 7. 脚本

在仓库根目录运行，`PYTHONPATH` 含 `src` 和仓库根目录，`PROBE_TMP` 指向一个空的临时目录。`probe_spaces.py` 的参数为空间数，后面可加 `shared`、`once`。

<details><summary><code>probe_spaces.py</code></summary>

```python
"""Cost of one OrgFS space per PAC task. Real OrgFsRuntime and files, in-process bus. Usage: probe_spaces.py <spaces>"""
import json, os, resource, statistics, sys, tempfile, threading, time
from pathlib import Path
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from tests.daemon.orgfs.presence.test_orgfs_rebuild_catchup import _Bus, _Presence
N = int(sys.argv[1])
if "shared" in sys.argv:
    sys.path.insert(0, str(Path(__file__).parent)); import shared_workers; shared_workers.install()
N = N; ME, EX = "user:origin", "user:exec"
root = Path(tempfile.mkdtemp(prefix=f"pacspaces{N}-", dir=os.environ["PROBE_TMP"]))
subs = [0]
if "once" in sys.argv:      # announce after the last space instead of after every space
    from mobe.core.edge.adapters.storage.replicated_spaces.sync.space import StateSpaceSync as SpaceSync
    real_announce, seen = SpaceSync.announce, [0]
    def announce(self):
        seen[0] += 1
        if seen[0] % N == 0: real_announce(self)
    SpaceSync.announce = announce
def start(peer=None, bus=None, name="origin-1", author=ME):
    bus = bus or _Bus(); s = bus.session(name)
    for m in ("subscribe", "declare_query_handler"):
        real = getattr(s, m)
        def counted(*a, _r=real, **k): subs[0] += 1; return _r(*a, **k)
        setattr(s, m, counted)
    p = _Presence(s); p.online = {peer} if peer else set()
    r = OrgFsRuntime(root / name, node_id=name, author=author, device_owner_hint={"origin-1": ME, "exec-1": EX}.get,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    r.bind_transport(s, supplier_online=p.supplier_online, holder_candidates=lambda: (peer,) if peer else (), observe_supplier_online=p.observe)
    return bus, r
def timed(f):
    w, c = time.perf_counter(), time.process_time(); v = f()
    return v, 1000 * (time.perf_counter() - w), 1000 * (time.process_time() - c)
def say(k, v): print(json.dumps({"spaces": N, k: v}), flush=True)
def os_threads(): return len(os.popen(f"ps -M {os.getpid()}").read().splitlines()) - 1
def three(x): return [round(f(x), 1) for f in (min, statistics.median, max)]
rss = lambda: round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 1)
say("load1", round(os.getloadavg()[0], 1))
bus, r = start()
base_os = os_threads(); base = threading.active_count(), rss(), subs[0]
rows, ids = [], []
for i in range(N):
    info, a, _ = timed(lambda: r.facade.create_space(f"pac-task-{i}")); sp = info.space_id; ids.append(sp)
    _, b, _ = timed(lambda: r.facade.update_space_meta(sp, {"parentSpaceId": "p"}))
    _, c, _ = timed(lambda: r.facade.invite(sp, EX, "rw"))
    _, d, _ = timed(lambda: r.facade.write_text(sp, "task.json", json.dumps({"text": "t" * 4096}), create_only=True, atomic_json=True))
    rows.append((a, b, c, d))
last = rows[-20:]
say("ms_min_med_max_last20", {k: three([x[i] for x in last]) for i, k in enumerate(("create", "parent", "invite", "write"))})
files = [p for p in (root / "origin-1").rglob("*") if p.is_file()]
say("disk_per_space", {"files": round(len(files) / N, 1), "bytes": round(sum(p.stat().st_size for p in files) / N)})
say("os_threads_added", os_threads() - base_os)
say("threads_rss_registrations_added", [threading.active_count() - base[0], round(rss() - base[1], 1), subs[0] - base[2]])
c0, w0 = time.process_time(), time.perf_counter(); time.sleep(5)
say("idle_cpu_percent_no_maintenance", round(100 * (time.process_time() - c0) / (time.perf_counter() - w0), 2))
r.anti_entropy_tick(0.0)
say("maintenance_ms_wall_cpu", [round(x, 1) for x in timed(lambda: r.anti_entropy_tick(1e6))[1:]])
_, w, c = timed(r.close); say("close_ms", round(w, 1))
subs[0] = 0
(bus, r), w, c = timed(lambda: start("exec-1")); say("restart_ms_wall_cpu", [round(w, 1), round(c, 1)])
assert len(r.facade.spaces()) == N
_, w, c = timed(lambda: [json.loads(r.facade.read_text(s, "task.json")[0]) for s in ids]); say("read_every_task_once_after_restart_ms", round(w, 1))
say("restart_registrations", subs[0])
def purge(s):
    r.facade.remove_member(s, EX); return r.purge_space(s)
out = [timed(lambda s=s: purge(s)) for s in ids[:20]]
say("remove_member_and_purge_ms", three([x[1] for x in out])); say("purged", out[0][0]["purged"]); say("dirs_left", len([p for p in (root / "origin-1").rglob("task*")]))
os._exit(0)
```

</details>

<details><summary><code>probe_authority.py</code></summary>

```python
"""Threads and transport registrations with the real TransportSessionAuthority over a fake native session.

Usage: probe_authority.py <spaces> [shared]
States: opened (loaded, no transport), bound, received (one broadcast each), synced (one sync job each).
"""
import collections, json, os, sys, tempfile, time
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).parent))
if "shared" in sys.argv: import shared_workers; shared_workers.install()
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
row = {"spaces": N, "mode": "shared" if "shared" in sys.argv else "today", "load1": round(os.getloadavg()[0], 1)}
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
for m in ms: m._rebuild_completed()
time.sleep(2); row["synced"] = os_threads() - zero - extra; row["registrations_after_redeclare"] = len(a._callbacks)
row["error"] = error; print(json.dumps(row), flush=True); os._exit(0)
```

</details>

<details><summary><code>shared_workers.py</code></summary>

```python
"""Prototype only: all spaces share a fixed set of workers; order is kept per space.

Three pools, because ingress and sync wait for state. The per-space state actor becomes
one shared actor whose handler never blocks. Installed by replacing functions.
"""
import collections, threading
from concurrent.futures import Future
from mobe.core.engine.effects import EffectLane
from mobe.core.engine.port.contracts import ActorSpec
from mobe.core.engine.port.host import ActorHost
from mobe.core.edge.adapters.storage.replicated_spaces.sync import space as S

WORKERS = {"state": 4, "ingress": 4, "sync": 4}

class Keyed:
    def __init__(self, name, workers):
        self.cv, self.queues, self.ready = threading.Condition(), {}, collections.deque()
        self.name, self.limit, self.started, self.idle = name, workers, 0, 0
    def wake(self):        # under cv: a waiting worker takes it, else start one, up to the limit
        if self.idle >= len(self.ready): self.cv.notify()
        elif self.started < self.limit:
            self.started += 1
            threading.Thread(target=self.run, name=f"orgfs-{self.name}-{self.started}", daemon=True).start()
    def submit(self, key, fn):
        with self.cv:
            q = self.queues.get(key)
            if q is None:
                self.queues[key] = collections.deque([fn]); self.ready.append(key); self.wake()
            else: q.append(fn)
    def run(self):
        while True:
            with self.cv:
                while not self.ready: self.idle += 1; self.cv.wait(); self.idle -= 1
                key = self.ready.popleft(); fn = self.queues[key].popleft()
            try: fn()
            except BaseException: pass
            with self.cv:      # one item per turn, then the back of the line
                if self.queues[key]: self.ready.append(key); self.wake()
                else: del self.queues[key]

pools, guard = {}, threading.Lock()
def pool(name):
    with guard:
        if name not in pools: pools[name] = Keyed(name, WORKERS[name])
        return pools[name]

class SpaceQueue:
    """Stands in for the one-thread executors of SpaceSync."""
    def __init__(self, max_workers, thread_name_prefix):
        self.pool, self.closed = pool("sync" if "sync" in thread_name_prefix else "ingress"), False
    def submit(self, fn, *args):
        if self.closed: raise RuntimeError("closed")
        future = Future()
        def run():
            if not future.set_running_or_notify_cancel(): return
            try: future.set_result(fn(*args))
            except BaseException as error: future.set_exception(error)
        self.pool.submit(id(self), run); return future
    def shutdown(self, wait=True, cancel_futures=False): self.closed = True

class SpaceLane(EffectLane):
    def __init__(self, **k):
        self._one = threading.local(); start = threading.Thread.start
        self._shared = pool("state"); k["workers"] = 1
        try:
            threading.Thread.start = lambda t: None if t.name == f"{k['name']}-0" else start(t)
            super().__init__(**k)
        finally: threading.Thread.start = start
        self._threads = ()
    def submit_reserved(self, request):
        with self._condition: new = (request.operation_id, request.generation) not in self._submitted
        result = super().submit_reserved(request)
        if new and result.value == "accepted": self._shared.submit(id(self), self._turn)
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

<details><summary><code>probe_stuck.py</code></summary>

```python
"""What stuck spaces do to the others when all spaces share 4 state workers."""
import os, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent)); import shared_workers; shared_workers.install()
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
fs = LocalOrgFs(author="user:origin", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
ids = [fs.create_space(f"s{i}").space_id for i in range(12)]
real, stuck, gate = LocalOrgFs._execute_space_operation, set(), threading.Event()
def slow(self, op):
    if getattr(op, "space_id", None) in stuck: gate.wait()
    return real(self, op)
LocalOrgFs._execute_space_operation = slow
def others(k):
    done, threads = [], []
    for s in ids[6:]:
        def one(s=s):
            w = time.perf_counter(); fs.write_text(s, f"k{k}.txt", "v"); done.append(1000 * (time.perf_counter() - w))
        t = threading.Thread(target=one, daemon=True); t.start(); threads.append(t)
    end = time.monotonic() + 2
    for t in threads: t.join(max(0, end - time.monotonic()))
    return f"{len(done)} of 6 other spaces finished in 2 s" + (f", slowest {max(done):.1f} ms" if done else "")
for k in range(5):
    if k:
        stuck.add(ids[k]); threading.Thread(target=lambda s=ids[k]: fs.write_text(s, "a.txt", "v"), daemon=True).start(); time.sleep(0.1)
    print(k, "stuck:", others(k), flush=True)
gate.set(); time.sleep(0.5)
print("released:", others(9), flush=True); os._exit(0)
```

</details>

<details><summary><code>probe_lost.py</code></summary>

```python
"""A lost update with both sides online and no later write; and remote updates while spaces are stuck.

Usage: probe_lost.py lost | stuck
"""
import functools, json, os, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
if sys.argv[1] == "stuck": import shared_workers; shared_workers.install()
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from tests.daemon.orgfs.presence.test_orgfs_rebuild_catchup import _Bus, _Presence
print = functools.partial(print, flush=True)
root = Path(tempfile.mkdtemp(prefix="paclost-", dir=os.environ["PROBE_TMP"]))
OWN = {"origin-1": "user:origin", "exec-1": "user:exec"}; bus = _Bus()
def start(name, peer):
    s = bus.session(name); p = _Presence(s); p.online = {peer}
    r = OrgFsRuntime(root / name, node_id=name, author=OWN[name], device_owner_hint=OWN.get,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    r.bind_transport(s, supplier_online=p.supplier_online, holder_candidates=lambda: (peer,), observe_supplier_online=p.observe)
    return r
o, x = start("origin-1", "exec-1"), start("exec-1", "origin-1")
DOC = "task.blocks"
def read(r, sp): return json.loads(r.facade.read_text(sp, DOC)[0])
def write(r, sp, **keys):
    for _ in range(50):
        try:
            text, v = r.facade.read_text(sp, DOC)
            return r.facade.write_text(sp, DOC, json.dumps({**json.loads(text), **keys}), blocks=True, expect_version=v)
        except Exception as e:
            if getattr(e, "code", "") not in ("stale-write", "content-pending"): raise
            time.sleep(0.02)
def within(f, limit):
    w = time.monotonic()
    while time.monotonic() - w < limit:
        try:
            if f(): return f"yes, {1000 * (time.monotonic() - w):.0f} ms"
        except Exception: pass
        time.sleep(0.005)
    return "NO"
def space():
    sp = o.facade.create_space("pac").space_id; o.facade.invite(sp, "user:exec", "rw")
    o.facade.write_text(sp, DOC, json.dumps({"state": "open"}), create_only=True, blocks=True)
    x.facade.join(sp); assert within(lambda: read(x, sp), 3) != "NO"; time.sleep(0.2); return sp
if sys.argv[1] == "lost":
    now = 1e6      # one clock for the whole run: a tick before the last due time does nothing
    for r in (o, x): r.anti_entropy_tick(now)
    for who, w, r in (("origin", o, x), ("executor", x, o)) * 2:
        for ticking in ("reader", "writer"):
            sp = space(); events = []
            r.facade.watch(sp, DOC, lambda e: events.append(e.kind))
            bus.drop_updates, before = True, bus.dropped; write(w, sp, k="lost"); time.sleep(0.3); bus.drop_updates = False
            print(f"{who} writes, {bus.dropped - before} updates dropped | arrives by itself in 1.5 s:", within(lambda: read(r, sp).get("k") == "lost", 1.5))
            t = r if ticking == "reader" else w; n = 0; got = "NO"
            while got == "NO" and n < 4: n += 1; now += 100; t.anti_entropy_tick(now); got = within(lambda: read(r, sp).get("k") == "lost", 1)
            print(f"   maintenance on the {ticking} only: {got}, after {n} pass(es), events {events}")
    for kib in (256, 1024, 2100, 4000):
        sp = space(); err = None
        try: write(o, sp, text="t" * (kib * 1024))
        except Exception as e: err = getattr(e, "code", repr(e))
        print(f"text of {kib} KiB: write {err or 'ok'}, arrives live:", within(lambda: len(read(x, sp).get("text", "")) == kib * 1024, 2))
        if not err:
            now += 100; x.anti_entropy_tick(now); print("   after one maintenance pass:", within(lambda: len(read(x, sp).get("text", "")) == kib * 1024, 3))
else:
    ids = [space() for _ in range(10)]
    gate, stuck = threading.Event(), set(); real = LocalOrgFs._space_lock
    def held(sp):      # hold the executor's space lock, as a blocked fsync under it would
        with x.facade._space_lock(sp): stuck.add(sp); gate.wait()
    for k in range(4):      # both devices share this process, so a fourth would stop the origin too
        if k:
            sp = ids[k]; threading.Thread(target=held, args=(sp,), daemon=True).start()
            while sp not in stuck: time.sleep(0.01)
            write(o, sp, n="1"); time.sleep(0.3)      # a remote update for the stuck space
        got = []
        for sp in ids[6:]: write(o, sp, **{f"r{k}": "v"})
        for sp in ids[6:]: got.append(within(lambda: read(x, sp).get(f"r{k}") == "v", 1))
        print(f"{k} stuck at the receiver: {sum(g != 'NO' for g in got)} of 4 other spaces received a remote update")
    gate.set(); print("released:", within(lambda: all(read(x, sp).get("r3") == "v" for sp in ids[6:]), 5))
os._exit(0)
```

</details>

<details><summary><code>probe_end.py</code></summary>

```python
"""How a task space ends. Usage: probe_end.py end | many | two

end:  the removal broadcast is lost; what one pull by the removed executor returns, before and after the origin's purge
many: 300 tasks one after another on the origin, with the real transport authority over a fake session
two:  a lost update with two executors, three losses in a row, both sides' maintenance, clock moves forward by 72 s
"""
import functools, json, os, sys, tempfile, time
from pathlib import Path
from types import SimpleNamespace
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from tests.daemon.orgfs.presence.test_orgfs_rebuild_catchup import _Bus, _Presence
print = functools.partial(print, flush=True); mode = sys.argv[1]
root = Path(tempfile.mkdtemp(prefix="pacend-", dir=os.environ["PROBE_TMP"])); bus = _Bus(); DOC = "task.blocks"
OWN = {"origin-1": "user:origin", "exec-1": "user:exec", "exec-2": "user:exec2"}; rt = {}
def make(name):
    return OrgFsRuntime(root / name, node_id=name, author=OWN[name], device_owner_hint=OWN.get,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
def start(name):
    s = bus.session(name); p = _Presence(s); p.online = set(OWN) - {name}; r = make(name)
    r.bind_transport(s, supplier_online=p.supplier_online, holder_candidates=lambda: tuple(n for n in rt if n != name), observe_supplier_online=p.observe)
    rt[name] = r; return r
def read(r, sp): return json.loads(r.facade.read_text(sp, DOC)[0])
def write(r, sp, **keys):
    for _ in range(100):
        try:
            text, v = r.facade.read_text(sp, DOC)
            return r.facade.write_text(sp, DOC, json.dumps({**json.loads(text), **keys}), blocks=True, expect_version=v)
        except Exception as e:
            if getattr(e, "code", "") not in ("stale-write", "content-pending"): raise
            time.sleep(0.01)
def within(f, limit):
    w = time.monotonic()
    while time.monotonic() - w < limit:
        try:
            if f(): return round(1000 * (time.monotonic() - w))
        except Exception: pass
        time.sleep(0.003)
    return None
def create(r, who):
    sp = r.facade.create_space("pac").space_id
    for u in who: r.facade.invite(sp, u, "rw")
    r.facade.write_text(sp, DOC, json.dumps({"state": "open"}), create_only=True, blocks=True); return sp
if mode == "many":
    class Reg:
        def close(self): pass
    class Native:
        config = SimpleNamespace(connect=())
        def __getattr__(s, name): return (lambda *a, **k: Reg()) if name.startswith(("declare", "subscribe", "observe")) else (lambda *a, **k: [])
        def session_health(s): return {"state": "open"}
    def os_threads(): return len(os.popen(f"ps -M {os.getpid()}").read().splitlines()) - 1
    a = TransportSessionAuthority(Native(), actor_host_fallback=standalone_actor_host_registry, scheduler_factory=create_generation_scheduler)
    r = make("origin-1"); r.bind_transport(a); say = lambda tag: print(tag, "registrations", len(a._callbacks), "OS threads", os_threads(), "spaces", len(r.facade.spaces()))
    warm = create(r, ["user:exec"]); r.facade.remove_member(warm, "user:exec"); r.purge_space(warm); time.sleep(0.5); say("before"); peak = 0; w = time.monotonic()
    for i in range(300):
        sp = create(r, ["user:exec"]); write(r, sp, k="v"); peak = max(peak, len(a._callbacks)); r.facade.remove_member(sp, "user:exec"); r.purge_space(sp)
    print("300 tasks in", round(time.monotonic() - w, 1), "s, most registrations", peak); time.sleep(1); say("after")
elif mode == "end":
    o, x = start("origin-1"), start("exec-1")
    for purged in (False, True):
        sp = create(o, ["user:exec"]); x.facade.join(sp); within(lambda: read(x, sp), 3); time.sleep(0.2)
        members = lambda: sorted(m.user for m in x.facade.members(sp))
        bus.drop_updates = True; o.facade.remove_member(sp, "user:exec"); time.sleep(0.2)
        if purged: o.purge_space(sp)
        bus.drop_updates = False
        print("removal lost; origin", "already purged" if purged else "still holds the space", "| executor sees members", members())
        try: x._meshes[sp].schedule_sync_from("origin-1")
        except Exception as e: print("  pull raised", repr(e))
        t = within(lambda: "user:exec" not in members(), 2); print("  one pull by the executor: sees its removal", f"after {t} ms" if t is not None else "NO")
else:
    o, x, y = start("origin-1"), start("exec-1"), start("exec-2"); clock = 1e6
    for r in rt.values(): r.anti_entropy_tick(clock)
    sp = create(o, ["user:exec", "user:exec2"])
    for r in (x, y): r.facade.join(sp); within(lambda: read(r, sp), 3)
    time.sleep(0.3)
    for n in range(1, 4):
        for w in ("origin-1", "exec-1"):
            key = f"{w}-{n}"; bus.drop_updates = True; write(rt[w], sp, **{key: "v"}); time.sleep(0.2); bus.drop_updates = False
            rest = {m for m in rt if m != w}; got = {}
            for k in range(1, 21):
                clock += 72
                for r in rt.values(): r.anti_entropy_tick(clock)
                time.sleep(0.25)
                for m in list(rest):
                    if within(lambda: key in read(rt[m], sp), 0.01) is not None: got[m] = k; rest.discard(m)
                if not rest: break
            print(f"loss {n}, {w} wrote: 72 s passes until each device has it", got, "missing" if rest else "", sorted(rest) or "")
    for w in ("origin-1", "exec-1"):       # the proposed pull by the side that waits, all peers
        key = f"ask-{w}"; bus.drop_updates = True; write(rt[w], sp, **{key: "v"}); time.sleep(0.2); bus.drop_updates = False
        waits = "exec-1" if w == "origin-1" else "origin-1"
        rt[w]._meshes[sp].schedule_sync_from(waits); t = within(lambda: key in read(rt[waits], sp), 2)
        print(f"{w} wrote and pulls once from {waits}: arrives", f"after {t} ms" if t is not None else "NO")
os._exit(0)
```

</details>

<details><summary><code>probe_task.py</code></summary>

```python
"""One remote PAC task through its own space: create, invite, join, request, result, decision, close, clean up.

Real OrgFsRuntime and files on both sides, in-process bus, one key per scalar in one map document.
"""
import functools, json, os, statistics, tempfile, threading, time, uuid
from collections import Counter
from pathlib import Path
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from tests.daemon.orgfs.presence.test_orgfs_rebuild_catchup import _Bus, _Presence
print = functools.partial(print, flush=True)
root = Path(tempfile.mkdtemp(prefix="pactask-", dir=os.environ["PROBE_TMP"]))
OWN = {"origin-1": "user:origin", "exec-1": "user:exec"}
bus, count = _Bus(), Counter()
real_fsync = os.fsync
def fsync(fd): count["fsync"] += 1; return real_fsync(fd)
os.fsync = fsync
def start(name, peer):
    s = bus.session(name)
    for m in ("put", "get"):
        if hasattr(s, m):
            real = getattr(s, m)
            def counted(*a, _r=real, _m=m, **k): count[_m] += 1; return _r(*a, **k)
            setattr(s, m, counted)
    p = _Presence(s); p.online = {peer}
    r = OrgFsRuntime(root / name, node_id=name, author=OWN[name], device_owner_hint=OWN.get,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    r.bind_transport(s, supplier_online=p.supplier_online, holder_candidates=lambda: (peer,), observe_supplier_online=p.observe)
    return r
o, x = start("origin-1", "exec-1"), start("exec-1", "origin-1")
DOC = "task.blocks"
def read(r, sp): return json.loads(r.facade.read_text(sp, DOC)[0])
def write(r, sp, **keys):
    text, version = r.facade.read_text(sp, DOC)
    r.facade.write_text(sp, DOC, json.dumps({**json.loads(text), **{k.replace("__", "/"): v for k, v in keys.items()}}, sort_keys=True), blocks=True, expect_version=version)
def until(f, limit=5):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        try:
            if f(): return
        except Exception as e: last = e
        time.sleep(0.002)
    raise SystemExit("not reached")
def quiet():
    before = None
    while before != dict(count): before = dict(count); time.sleep(0.1)
steps = {}
def step(name, f):
    quiet(); count.clear(); w = time.perf_counter(); v = f(); ms = 1000 * (time.perf_counter() - w); quiet()
    steps.setdefault(name, []).append((ms, dict(count))); return v
for i in range(7):
    sp = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pac-task/{i}"))
    def create():
        o.facade.create_space(f"pac-{i}", space_id=sp); o.facade.update_space_meta(sp, {"kind": "pac-task", "parentSpaceId": "home"})
        o.facade.invite(sp, "user:exec", "rw"); o.facade.write_text(sp, DOC, json.dumps({"state": "open"}), create_only=True, blocks=True)
    step("create+invite", create)
    if i == 0:
        try: o.facade.create_space("pac-0", space_id=sp)
        except Exception as e: print("create again with the same id:", getattr(e, "code", e))
    step("join", lambda: (x.facade.join(sp), until(lambda: read(x, sp)["state"] == "open")))
    step("request", lambda: (write(o, sp, r1__state="open", r1__deadline="1", r1__text="t" * 4096), until(lambda: read(x, sp)["r1/text"])))
    step("result", lambda: (write(x, sp, r1__0__action="complete", r1__0__reason="evidence", r1__0__output="r" * 1024), until(lambda: read(o, sp)["r1/0/action"])))
    step("decision", lambda: (write(o, sp, r1__0__decision="accepted", state="closed"), until(lambda: read(x, sp)["state"] == "closed")))
    if i == 6:
        threads = []
        def many(r, k):
            for n in range(5):
                while True:
                    try: write(r, sp, **{f"{k}__{n}": "v"}); break
                    except Exception as e:
                        if getattr(e, "code", "") not in ("stale-write", "content-pending"): raise
        threads = [threading.Thread(target=many, args=(r, k)) for r, k in ((o, "o"), (x, "x"))]
        [t.start() for t in threads]; [t.join(20) for t in threads]
        until(lambda: read(o, sp) == read(x, sp) and len([k for k in read(o, sp) if k[:2] in ("o/", "x/")]) == 10)
        print("both sides write different keys at the same time: 10 of 10 kept, copies equal")
    def end():
        o.facade.remove_member(sp, "user:exec")
        until(lambda: "user:exec" not in {m.user for m in x.facade.members(sp)})
    step("remove member, executor sees it", end)
    step("origin purge", lambda: o.purge_space(sp))
for k, v in steps.items():
    print(json.dumps({"step": k, "ms": [round(f(a[0] for a in v), 1) for f in (min, statistics.median, max)], "counts": v[-2][1]}))
print("load1", round(os.getloadavg()[0], 1)); os._exit(0)
```

</details>

<details><summary><code>probe_access.py</code></summary>

```python
"""One PAC space per executing account, joined by the daemon from an id. Real OrgFsRuntime, in-process bus."""
import json, os, tempfile, time
from pathlib import Path
import functools; print = functools.partial(print, flush=True)
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from tests.daemon.orgfs.presence.test_orgfs_rebuild_catchup import _Bus, _Presence

root = Path(tempfile.mkdtemp(prefix="pacaccess-", dir=os.environ["PROBE_TMP"]))
OWNERS = {"origin-1": "user:origin", "origin-2": "user:origin", "exec-1": "user:exec"}
bus, rt, pres = _Bus(), {}, {}

def start(name, unresolved=()):
    s = bus.session(name); p = _Presence(s); p.online = {n for n in OWNERS if n != name}
    hint = {n: o for n, o in OWNERS.items() if n not in unresolved}
    r = OrgFsRuntime(root / name, node_id=name, author=OWNERS[name], device_owner_hint=hint.get,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    r.bind_transport(s, supplier_online=p.supplier_online, holder_candidates=lambda: tuple(n for n in rt if n != name), observe_supplier_online=p.observe)
    rt[name], pres[name] = r, p
    return r.facade

def attempt(f):
    try: return f()
    except Exception as e: return f"{type(e).__name__}:{getattr(e, 'code', e)}:{getattr(e, 'details', {}).get('reason', '')}"

def until(f, limit=4):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        v = attempt(f)
        if v and not str(v).startswith("OrgFsError"): return v
        time.sleep(0.02)
    return f"NOT within {limit} s, last: {v}"

fs = {n: start(n) for n in OWNERS}
sp = fs["origin-1"].create_space("pac").space_id
doc = fs["origin-1"].write_text(sp, "graph-1.json", json.dumps({"state": "open"}), create_only=True, atomic_json=True)
def text(n): return fs[n].read_text(sp, "graph-1.json")[0]
print("exec-1 joins before the invitation:", attempt(lambda: fs["exec-1"].join(sp).name))
fs["origin-1"].invite(sp, "user:exec", "rw")
for n in ("exec-1", "origin-2"):
    print(f"{n} joins by id, no user step:", attempt(lambda: "joined " + fs[n].join(sp).name), "| reads:", until(lambda: text(n)) if n != "third-1" else attempt(lambda: text(n)))
seen = {n: [] for n in ("origin-1", "exec-1")}
for n in seen: fs[n].watch(sp, "*", lambda e, n=n: seen[n].append((e.kind, json.loads(text(n))["state"])))
def put(n, state):
    v = fs[n].read_text(sp, "graph-1.json")[1]
    fs[n].write_text(sp, "graph-1.json", json.dumps({"state": state}), expect_version=v, atomic_json=True)
put("exec-1", "done")
until(lambda: json.loads(text("origin-1"))["state"] == "done"); time.sleep(0.3)
print("executor writes 'done': origin events", seen["origin-1"], "| executor's own events", seen["exec-1"])
for v in seen.values(): v.clear()
put("origin-1", "cancelled")
until(lambda: json.loads(text("exec-1"))["state"] == "cancelled"); time.sleep(0.3)
print("origin cancels: executor events", seen["exec-1"])
# a change made while the origin's runtime is down
rt["origin-1"].close(); del rt["origin-1"]
for n in seen: seen[n].clear()
put("exec-1", "late result")
fs["origin-1"] = start("origin-1")
fs["origin-1"].watch(sp, "*", lambda e: seen["origin-1"].append((e.kind, json.loads(text("origin-1"))["state"])))
print("at restart origin reads:", json.loads(text("origin-1"))["state"])
pres["origin-1"].online_edge("exec-1") if hasattr(pres["origin-1"], "online_edge") else None
rt["origin-1"].anti_entropy_tick(0.0); rt["origin-1"].anti_entropy_tick(1e6)
print("after catch-up origin reads:", until(lambda: json.loads(text("origin-1"))["state"] == "late result"), "| events", seen["origin-1"])
fs["origin-1"].remove_member(sp, "user:exec"); time.sleep(0.5)
put("origin-1", "secret after removal"); time.sleep(0.5)
print("removed account still holds:", attempt(lambda: text("exec-1")), "| write:", attempt(lambda: put("exec-1", "x")))
print("executor purges its leftover copy:", attempt(lambda: rt["exec-1"].purge_space(sp)))
os._exit(0)
```

</details>

<details><summary><code>probe_space.py</code></summary>

```python
"""Who can write a PAC-shaped document in a shared OrgFS space. In memory, no daemon, no network."""
import json
from pycrdt import Doc, Map
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.domain.messaging.conversations.record.blocks import update_blocks, read_blocks
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs

ORIGIN, EXEC, OTHER = ("user:%s" % n for n in ("origin", "executor", "other"))
CID = "g.0123456789abcdef0123456789abcdef"
nodes = []

def node(author):
    fs = LocalOrgFs(author=author, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    nodes.append(fs)
    return fs

def content(fs, sp):
    return next(n.doc_id for n in fs.listdir(sp, "", recursive=True) if n.kind == "doc")

def sync(src, dst, sp):
    s, d = src.sync_host(sp), dst.sync_host(sp)
    docs = ["meta", "tree"] + [n.doc_id for n in src.listdir(sp, "", recursive=True) if n.kind == "doc"]
    for doc in docs:
        got = s.read_update(doc, d.read_vectors((doc,)).get(doc) or b"\x00")
        if got:
            d.apply_remote(doc, got[0], got[1], "origin-node")

def world(modes):
    o = node(ORIGIN)
    sp = o.create_space("pac-pair").space_id
    out = [o]
    for user, mode in modes:
        o.invite(sp, user, mode)
    update_blocks(o, sp, CID, lambda v: v.update({"request": "written by origin"}))
    for user, _ in modes:
        fs = node(user)
        fs.begin_join(sp); sync(o, fs, sp); fs.complete_join(sp); sync(o, fs, sp)
        out.append(fs)
    return sp, content(o, sp), out

def raw(fs, sp, doc, change):
    d = Doc(); d.apply_update(fs.sync_host(sp).read_update(doc, b"\x00")[0]); before = d.get_state()
    change(d)
    return d.get_update(before), d.get_state()

def show(name, outcome, *more):
    print(f"{name:66} {type(outcome).__name__} {getattr(outcome, 'code', '')}", *more, flush=True)

def local(fs, sp, key, value):
    try:
        update_blocks(fs, sp, CID, lambda v: v.update({key: value})); return "written"
    except Exception as e:
        return f"{type(e).__name__}:{getattr(e, 'code', e)}"

sp, doc, (o, x, y) = world([(EXEC, "rw"), (OTHER, "rw")])
u, v = raw(y, sp, doc, lambda d: d.get("blocks", type=Map).__setitem__("request", "changed by other"))
show("rw member changes origin's request, seen by executor", x.sync_host(sp).apply_remote(doc, u, v, "other-node"), read_blocks(x, sp, CID)["request"])
def as_executor(d):
    d.get("blocks", type=Map)["result"] = "complete, written by other"; d.get("__orgfs_authors__", type=Map)[EXEC] = True
u, v = raw(y, sp, doc, as_executor)
show("rw member writes a result naming executor as author, seen by origin", o.sync_host(sp).apply_remote(doc, u, v, "other-node"), read_blocks(o, sp, CID)["result"])

sp, doc, (o, x) = world([(EXEC, "ro")])
print(f"{'ro member through the product API':66} {local(x, sp, 'result', 'v')}")
u, v = raw(x, sp, doc, lambda d: d.get("blocks", type=Map).__setitem__("result", "from a read-only member"))
show("ro member's raw update, applied by origin", o.sync_host(sp).apply_remote(doc, u, v, "executor-node"), read_blocks(o, sp, CID).get("result"))

sp, doc, (o, x) = world([(EXEC, "rw")])
u, v = raw(o, sp, doc, lambda d: d.get("blocks", type=Map).__setitem__("bad", 7))
show("control: a value of the wrong type is refused", x.sync_host(sp).apply_remote(doc, u, v, "origin-node"))
for fs in nodes: fs.close() if hasattr(fs, "close") else None
```

</details>

<details><summary><code>probe_cost.py</code></summary>

```python
"""One request and its result: the wire path of today against OrgFS documents.

Both sides run in this process, files in a temp dir, no daemon and no network.
Usage: probe_cost.py <today|files|blocks> <history>
"""
import json, os, statistics, sys, tempfile, time, uuid
from collections import Counter
from pathlib import Path

MODE, HISTORY = sys.argv[1], int(sys.argv[2])
ROUNDS, TEXT = 7, "t" * 4096
root = Path(tempfile.mkdtemp(prefix="pacprobe-", dir=os.environ["PROBE_TMP"]))
count, out = Counter(), []

def measured(step):
    rows = []
    for i in range(ROUNDS):
        count.clear(); w, c = time.perf_counter(), time.process_time()
        step(i)
        rows.append((time.process_time() - c, time.perf_counter() - w, dict(count)))
    assert len({json.dumps({k: v for k, v in r[2].items() if "bytes" not in k}, sort_keys=True) for r in rows[1:]}) == 1, [r[2] for r in rows]
    print(json.dumps({"mode": MODE, "history": HISTORY, "counts": rows[-1][2],
        "cpu_ms": [round(1000 * f(r[0] for r in rows), 1) for f in (min, statistics.median, max)],
        "wall_ms": [round(1000 * f(r[1] for r in rows), 1) for f in (min, statistics.median, max)],
        "load1": round(os.getloadavg()[0], 1)}, sort_keys=True), flush=True)

def today():
    from mobe.core.app.actor_custody import standalone_actor_host_registry
    from mobe.core.domain.messaging.dispatch.remote.wire import encoded
    from mobe.core.domain.pac.storage.store import PacGraphStore
    from tests.daemon.pac.workflows.delivery import test_pac_remote_workflow as t
    host = standalone_actor_host_registry.host_for("probe") if hasattr(standalone_actor_host_registry, "host_for") else standalone_actor_host_registry().host_for("probe")
    mesh = t.Mesh(); put = mesh.put
    def counted(key, payload):
        count["messages"] += 1; count["message_bytes"] += len(payload); put(key, payload)
    mesh.put = counted
    a, b = [t.application(root, n, mesh, host) for n in ("origin", "executor")]
    nodes = [{"id": f"work{i}", "owner": "agent:test:executor:borrowed", "task": TEXT, "timeout": "30m"} for i in range(ROUNDS)]
    t.dispatch((a, b, mesh), nodes=nodes)
    bodies = {k: v["text"] for k, v in b._pac_notification_io.messages.items()}
    grants = [b.remote._lookup(message_id=m) for m in bodies]
    assert len(grants) == ROUNDS, len(grants)
    grant = grants[0]
    store = PacGraphStore(b.remote.database)
    with store.write():
        for i in range(HISTORY):
            g = {**grant, "requestId": f"old-{i}", "messageId": f"workflow-old-{i}"}
            store._db.execute("INSERT INTO remote_workflow_requests VALUES (?,?,?,?,?,?,?,?)", (g["requestId"], f"g{i}", g["nodeId"], g["owner"], g["origin"], g["messageId"], g["deadlineMs"], encoded(g).decode()))
            store._db.execute("INSERT INTO remote_workflow_outbox (request_id,action,reason_ref,result_json,attempt_no) VALUES (?,?,?,?,0)", (g["requestId"], "complete", "evidence", '{"ok":true}'))
    store.close()
    real = PacGraphStore.write
    def write(self):
        count["sqlite_commits"] += 1; return real(self)
    PacGraphStore.write = write
    base = {k: v for k, v in grant.items() if k not in ("origin", "messageId", "effectId", "textDigest", "capability", "features")}
    time.sleep(1.2)
    def step(i):
        g = grants[i]
        request = {k: v for k, v in g.items() if k in base}
        a.remote.send(request, text=bodies[g["messageId"]], idempotency_key=g["effectId"][4:])
        assert b.remote.delivery_current(g["messageId"])["current"]
        assert b.remote.forward("workflow.complete", t.params(g, "evidence:one", "r" * 1024), g["owner"])["returnState"] == "accepted"
    measured(step)
    for app in (a, b): app.remote.close(); app._workflow_service.close()

def orgfs():
    from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
    from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
    from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps
    from mobe.core.edge.adapters.storage.replicated_spaces.state.files import FileStateStore
    fast = [True]
    class Ops(FileOps):
        def before(self, step):
            if "fsync" in step: count["fsyncs"] += 1
            if step == "pending.rename" or step == "delta.write": count[step] += 1
        def fsync(self, fd, step):
            self.before(step)
            if not fast[0]: os.fsync(fd)
        def fsync_dir(self, path, step):
            if fast[0]: self.before(step)
            else: super().fsync_dir(path, step)
    def node(author, name):
        return LocalOrgFs(author=author, node_id=name, store_factory=lambda sid, create: FileStateStore.open(root / name / sid, create=create, ops=Ops()),
            actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    for n in ("origin", "executor"): (root / n).mkdir()
    o, x = node("user:origin", "origin"), node("user:executor", "executor")
    sp = o.create_space("pac-pair").space_id
    o.invite(sp, "user:executor", "rw")
    known = {}
    def sync(src, dst, docs):
        s, d = src.sync_host(sp), dst.sync_host(sp)
        for doc in docs:
            got = s.read_update(doc, d.read_vectors((doc,)).get(doc) or b"\x00")
            if got:
                count["updates_applied"] += 1; count["update_bytes"] += len(got[0])
                r = d.apply_remote(doc, got[0], got[1], src.node_id)
                assert type(r).__name__ == "Accepted", r
    def put(fs, folder, key, value):
        count["commands"] += 1
        text = json.dumps(value, sort_keys=True, separators=(",", ":"))
        if MODE == "files":
            return fs.write_text(sp, f"{folder}-{key}.json", json.dumps({"v": text}), create_only=True, atomic_json=True).doc_id
        path = f"{folder}.blocks"
        if path not in known:
            known[path] = fs.write_text(sp, path, json.dumps({key: text}), create_only=True, blocks=True).doc_id; book[path] = {key: text}
            return known[path]
        book[path][key] = text
        fs.write_text(sp, path, json.dumps(book[path], sort_keys=True, separators=(",", ":")), blocks=True,
            expect_version=next(n.version for n in fs.listdir(sp, "") if n.name == path))
        return known[path]
    book = {}
    req = lambda i: {"requestId": f"r{i}", "graphId": "g" * 32, "nodeId": "work", "deadlineMs": 1, "text": TEXT}
    res = lambda i: {"requestId": f"r{i}", "attempt": 0, "action": "complete", "reasonRef": "evidence:one", "outputText": "r" * 1024}
    dec = lambda i: {"requestId": f"r{i}", "attempt": 0, "returnState": "accepted"}
    if MODE == "files":
        for i in range(HISTORY):
            put(o, "request", i, req(i)); put(o, "result", i, res(i)); put(o, "decision", i, dec(i))
    else:
        for folder, make in (("request", req), ("result", res), ("decision", dec)):
            known[f"{folder}.blocks"] = None
            book[f"{folder}.blocks"] = {str(i): json.dumps(make(i), sort_keys=True, separators=(",", ":")) for i in range(HISTORY)}
            known[f"{folder}.blocks"] = o.write_text(sp, f"{folder}.blocks", json.dumps(book[f"{folder}.blocks"], sort_keys=True, separators=(",", ":")), create_only=True, blocks=True).doc_id
    every = ["meta", "tree"] + [n.doc_id for n in o.listdir(sp, "", recursive=True) if n.kind == "doc"]
    x.begin_join(sp); sync(o, x, every[:2]); x.complete_join(sp); sync(o, x, every)
    fast[0] = False
    def step(i):
        k = f"n{i}"
        sync(o, x, ("tree", put(o, "request", k, req(k))))
        sync(x, o, ("tree", put(x, "result", k, res(k))))
        sync(o, x, ("tree", put(o, "decision", k, dec(k))))
    measured(step)

if MODE == "today":
    today()
else:
    orgfs()
os._exit(0)
```

</details>

<details><summary><code>wake_prototype.py</code></summary>

```python
"""Prototype only: the return scan of today, asleep while nothing is unsettled.

The writer sets ``signal`` in a ``finally``, so a commit that lands after its caller
gave up still signals. The signal only ends the idle wait; the scan that follows is
the 1 s scan of today, unchanged.
"""
import sqlite3, threading
from mobe.core.domain.messaging.dispatch import remote as R
from mobe.core.domain.pac.graphs.authority import generation as G
from mobe.core.domain.pac.storage.store import PacGraphStore

IDLE = 30.0
signals: dict[str, threading.Event] = {}
scans: list[str] = []
SIGNAL_FROM_WRITER = [True]

def signal_of(database):
    return signals.setdefault(str(database), threading.Event())

def pump(self):
    signal = signal_of(self.database)
    unsettled = True
    while True:
        if not unsettled:
            signal.wait(IDLE)
        if self.stopping.wait(1):
            return
        signal.clear()
        scans.append(str(self.database))
        try:
            store = PacGraphStore(self.database, read_only=True)
            try:
                pending = [r[0] for r in store._db.execute(
                    "SELECT request_id FROM remote_workflow_outbox WHERE result_json IS NULL ORDER BY attempted_at,rowid LIMIT 32")]
            finally:
                store.close()
        except (OSError, sqlite3.Error):
            unsettled = True
            continue
        unsettled = bool(pending)
        for request_id in pending:
            if self.stopping.is_set():
                break
            try:
                self._flush(request_id)
            except Exception:
                continue

def install():
    handler, enqueue, prune, close = G._Generation.__call__, R.RemoteWorkflow._enqueue, R.RemoteWorkflow.request_pruned, R.RemoteWorkflow.close_registrations
    def call(self, command):
        try:
            return handler(self, command)
        finally:
            if SIGNAL_FROM_WRITER[0] and type(command).__name__ in ("EnqueueRemoteOutcome", "PruneRemoteRequest"):
                signal_of(self.database).set()
    def direct(original):
        def run(self, *a, **k):
            try:
                return original(self, *a, **k)
            finally:
                if self.graph_authority is None:
                    signal_of(self.database).set()
        return run
    def stop(self):
        close(self); signal_of(self.database).set()
    G._Generation.__call__ = call
    R.RemoteWorkflow._enqueue, R.RemoteWorkflow.request_pruned = direct(enqueue), direct(prune)
    R.RemoteWorkflow.close_registrations = stop
    R.RemoteWorkflow._pump = pump

def pytest_configure(config):
    install()
```

</details>

<details><summary><code>probe_wake.py</code></summary>

```python
"""Checks of wake_prototype against the two-authority harness of the existing tests."""
import os, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import wake_prototype as W
W.install()
from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.domain.pac.graphs.authority import PacGraphAuthority, generation as G
from mobe.core.domain.pac.graphs.reactor import NullSender
from mobe.core.domain.pac.storage.store import PacGraphStore
from tests.daemon.pac.workflows.delivery import test_pac_remote_workflow as t

root = Path(tempfile.mkdtemp(prefix="pacwake-", dir=os.environ["PROBE_TMP"]))
host = standalone_actor_host_registry().host_for("probe")
mesh = t.Mesh(); a, b = [t.application(root, n, mesh, host) for n in ("origin", "executor")]
nodes = [{"id": f"w{i}", "owner": "agent:test:executor:borrowed", "task": "x", "timeout": "30m"} for i in range(30)]
t.dispatch((a, b, mesh), nodes=nodes)
grants = [b.remote._lookup(message_id=m) for m in b._pac_notification_io.messages]
db = str(b.remote.database)
writer = PacGraphAuthority(b.remote.database, NullSender(), actor_host_fallback=standalone_actor_host_registry, call_timeout=0.3)
b.remote.graph_authority = writer
calls = {}
wire = b.remote.wire.call
def counted(target, method, data, **k):
    if method == "outcome": calls[data["grant"]["requestId"]] = calls.get(data["grant"]["requestId"], 0) + 1
    return wire(target, method, data, **({**k, "timeout": 0.2} if mesh.drop else k))
b.remote.wire.call = counted

def settled(g):
    s = PacGraphStore(b.remote.database, read_only=True)
    try:
        row = s._db.execute("SELECT result_json FROM remote_workflow_outbox WHERE request_id=?", (g["requestId"],)).fetchone()
        return bool(row and row[0])
    finally: s.close()

def within(g, limit):
    start = time.monotonic()
    while time.monotonic() - start < limit:
        if settled(g): return f"returned after {time.monotonic() - start:.1f} s"
        time.sleep(0.05)
    return f"NOT returned in {limit} s"

def idle():
    time.sleep(2.3); return W.scans.count(db)

write = G._Generation._write
mode = [None]
def patched(self, command):
    if type(command).__name__ != "EnqueueRemoteOutcome" or mode[0] is None: return write(self, command)
    if mode[0] == "late": time.sleep(0.8)
    result = write(self, command)
    if mode[0] == "exit": mode[0] = None; raise SystemExit("after commit")
    return result
G._Generation._write = patched

def late(g, how):
    mode[0] = how
    try: r = b.remote._enqueue(g, "fail", "evidence", flush=False)
    except BaseException as e: r = f"{type(e).__name__}:{getattr(e, 'code', '')}"
    return r

g = iter(grants)
n = idle(); time.sleep(8); print("scans in 8 idle seconds, nothing unsettled:", W.scans.count(db) - n)
inline = [b.remote.forward("workflow.complete", t.params(x), x["owner"])["returnState"] for x in (next(g) for _ in range(20))]
time.sleep(1.5)
print("20 inline results:", {s: inline.count(s) for s in set(inline)}, "| most sends for one request:", max(calls.values()))
idle(); x = next(g); print("queued result:", late(x, None), within(x, 5))
idle(); x = next(g); print("commit lands after the caller gave up:", late(x, "late"), within(x, 5))
idle(); W.SIGNAL_FROM_WRITER[0] = False; x = next(g); print("control, same without the writer's signal:", late(x, "late"), within(x, 5)); W.SIGNAL_FROM_WRITER[0] = True
writer._wake.set(); signal = W.signal_of(b.remote.database); signal.set()
idle(); mesh.drop = True; x = next(g); late(x, None); time.sleep(4); sent = calls[x["requestId"]]; mesh.drop = False
print(f"peer away for 4 s: {sent} tries, then", within(x, 5))
idle(); x = next(g); print("writer dies after its commit:", late(x, "exit"), within(x, 5))
start = time.monotonic(); idle(); b.remote.graph_authority = None
start = time.monotonic(); b.remote.close(); print(f"close while asleep: {time.monotonic() - start:.2f} s, thread alive: {b.remote.pump.is_alive()}")
sys.stdout.flush(); os._exit(0)
```

</details>
