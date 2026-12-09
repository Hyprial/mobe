# Routine 首轮延迟 1h45m：pac-journal 全量快照占满 routine effect 池（2026-12-09）

- 状态：WIP 现状说明，**本记录不含修复代码**。只描述线上证据、机制与版本差异，供研发评估。
- 触发：新增的 `infra-domain-health-30m` routine 在 07:59:43Z admitted 后 1h45m 未执行（09:45Z 才进入 in-flight，09:49Z 完成），期间后续槽位被跳过。
- 结论：不是 routine 配置或脚本问题。daemon 的 routine effect 池（4 个固定 worker）被 pac-journal 源的全量 PAC 快照持续占满，FIFO 使 scheduled effect 长期得不到执行；首轮虽最终完成，但延迟 1h45m。属产品侧扩展性问题。

## 1. 线上证据（2026-12-09，UTC）

### 1.1 routine 状态

- `infra-domain-health-30m`：07:59:43Z admitted，09:45Z 才进入 in-flight，09:49:17Z work 节点完成（rc=0，7 项全 200/302）；此前 08:29 槽位 `skipped cycle-busy`，08:59 槽位 `skipped daemon-downtime`（重启窗口）。routine 侧 `outcomes` 仍在等拥塞的 `pac.status` effect。
- 手工执行同一检查脚本 rc=0，三个域名 200/302 —— 脚本与目标正常。

### 1.2 effect 队列（只读）

- `routine_effects` 33 行（08:26Z）→ 34 行（08:32Z）→ 33 行（08:36Z）；**全部 attempts=0**；`in_flight` 为空。
- 队头 rowid 自 ~07:00Z 起 90 分钟未动；窗口内只有队尾个别 effect 完成。
- 33 个 pending effect 的构成（08:26Z）：`RoutinePacEffect` 13、`RoutineSourceQueryEffect/pac-journal` 13、`scheduled` 6、`taskwarrior` 1。

### 1.3 线程栈（SIGUSR1，追加到 `~/.hyprial/state/shutdown-stall.log`）

- 08:30Z dump：`*-routine-effect-0..3` 四个 worker **全部**停在
  `FilePacJournal.snapshots` → `subscription.snapshot` → `_requests_and_counts`（SQL 读取）。
- 08:36Z 第二次 dump（同一批线程 ID）：四个 worker 仍在 `snapshots()` 内（两个在 `_structure`，两个在 `_requests_and_counts`）；调度线程在 `queue.get` 正常空转。
- 同一线程 6 分钟后仍在该次扫描里，说明单次全量扫描 wall time ≥6 分钟；栈只能证明仍在扫描循环内，不能区分“单图卡住”还是“逐图推进但极慢”。

### 1.4 快照成本（独立进程只读测量）

- PAC 库：8085 张图，其中 8043 张 `closed_at IS NOT NULL`。
- 单图 `snapshot()` 抽样 25 张：合计 1.10s，平均 ~44ms。
- 估算全量 `snapshots()`：~44ms × 8085 ≈ **355s（约 6 CPU 分钟）/次**；`closed` 判断在 `_structure`、`_requests_and_counts` 之后，已关闭图同样付全价。
- `FilePacJournal.snapshots()` 对每个 pac-journal 源 effect 都会全量扫一遍。

## 2. 机制

1. `FilePacJournal.snapshots()` 遍历 `store.graph_ids()` 返回的每一张图并逐张 `snapshot()`。
2. `graph_ids()` 是 `SELECT graph_id FROM graphs ORDER BY graph_id`，不过滤 `closed_at`。
3. `snapshot()` 先算 `_structure` 与 `_requests_and_counts`，之后才读 `closed_at`；已关闭图照付全价。
4. `query_pac_journal` 随后对 `active is None` 或 `closed is not None` 的快照直接 `continue`——这些快照不产生任何任务，是纯成本。
5. routine effect 池固定 4 个 worker，工作队列 maxsize=4，按 `routine_effects.rowid` FIFO；排在前面的 pac-journal 全量扫描会把 scheduled effect 挡在后面，且每个 routine 有自己的 `_active_routines` 门控，队列位置不是严格预测。

## 2.1 P1/P2 两条（2026-12-09 追加，供研发评估；本 PR 不含修复代码）

### P1 — routine effect 池被 pac-journal 全量快照占满

- 状况：4 个固定 routine-effect worker 全部停在 pac-journal 源的全量快照扫描；FIFO 使 scheduled routine 的 effect 长期得不到执行。本次 `infra-domain-health-30m` 首轮 admitted 后 1h45m 未执行（09:45Z 才进入 in-flight，09:49Z 完成），期间槽位被 `cycle-busy` / `daemon-downtime` 跳过。
- 证据：SIGUSR1 两次 dump（08:30Z、08:36Z）四个 worker 都在 `FilePacJournal.snapshots()` → `subscription.snapshot()` → `_requests_and_counts` / `_structure`；同一线程 6 分钟后仍在同一次扫描内。PAC 库 8085 张图，8043 张已关闭；单图 `snapshot()` 抽样 ~44ms，全量估算 ~355s/次；已关闭图在 `_structure` / `_requests_and_counts` 之后才判断 `closed_at`，照付全价。
- 证据（研发部复核）：队列 33–34 条 pending；head rowid 21820（pac-journal）08:38→09:09:59Z 未动，attempts=0；当日 admitted 46、cycle-busy skip 355、daemon-downtime skip 15；00:00–09:06 InboxAuthorityTimeout 72 条；RSS 09:09:59Z ~14.7GB（归属 unknown）。`44ms/图、355s/全扫` 是 infra-ops idle 采样（继承，未复核）；按此估算 13 次扫描/4 worker 约 20 分钟应排空，实际 >2h30m 未排空，真实单次成本更高或扫描挂起（unknown which）。
- 机制：`FilePacJournal.snapshots()` 遍历 `store.graph_ids()`（`SELECT graph_id FROM graphs ORDER BY graph_id`，不过滤 `closed_at`）；`query_pac_journal` 随后才对 `active is None` / `closed is not None` 的快照 `continue`——这些快照不产生任务，是纯成本。
- 影响：任何与 pac-journal 源共享该池的 scheduled routine 都可能被饿死；重启只清掉在途快照，积压会按同一机制重建（09:12Z 仍 34 个 pending；09:20Z 队头前进但总数不降）。

### P2 — orgfs open-mesh 等 writer，writer 在 commit 事务内从 rowid 0 重扫 journal

- 状况：`orgfs.lifecycle.wait-timeout` 全部是 `open-mesh`，每次 ~120.0–120.2s，零成功；同一 space 的 writer 在 commit 事务内全量重扫 meta journal，等待方没有超时。更准确的表述是：**一次 commit 卡住 ≥17m57s，期间 open-mesh 全部超时且零成功，但该空间其他写入仍在推进**；不是“永久冻结”。等待已超过 50 分钟无一次成功，等待收益很低。
- 证据（继承自独立取证报告新版，sha256 前缀 `18a156e72c76f593`；旧版 `a2f2fb769469d098` 已作废）：两次 SIGUSR1 dump 间隔 17m57s（09:21:30.3Z → 09:39:27.3Z），`orgfs-space-*-writer-0` 的 14 帧栈完全一致地停在 `membership.py:642 _journal_client_ids`；`space_authority.py:688 _ask`、`_ask@723 commit_many` 同；anti-entropy 线程已结束（0 帧），报告据此判断持锁者是 writer 自己。第二份 dump 为 pid 6929 / 561 threads，0 个 `_drain_pending` 帧。journal 系列：09:39:27 53,480,869,888 B → 09:42:45 53,486,133,248 B（+5.26 MB）→ 09:47:12 53,491,396,608 B → 09:51:33 53,496,664,064 B（mtime 09:51:29Z），仍在增长。截至 09:47Z 全文件累计 34 次 `open-mesh` 超时，零成功；266 条 `orgfs.sync.failed` 全 `supplier-not-member`、125 条 `sync.held` 全 `not-a-member`（独立问题）。
- 证据（infra-ops 实测）：09:35–09:51 切片 12 次 `orgfs.lifecycle.wait-timeout`（与“全文件累计 34 次”是不同窗口，不冲突）；`orgfs.anti_entropy` maintenance 每 ~6 分钟 stall（60–65s）；09:03 以来每分钟 5–28 次 `daemon.reconcile_overrun`；daemon 进程常驻 ~418% CPU。09:30Z 53,470,355,456 B → 09:46Z 53,491,396,608 B 的增量与上面的 09:47:12 读数一致；15 分钟尺度不是零增长。
- 机制：`open-mesh → _ensure_mesh_sync → _create_mesh_sync → OrgFsMesh.__init__ → recovery._initialize_projection_frontiers → queries._writer_seq_watermarks → space_authority.read(793) → _ask(688) → waiter.done.wait()`（无超时）；writer：`journal.commit_many_with_outbox(607) → commit_many(475) → _commit_many_inner(568) → snapshots._meta_frontier_for_commit(261) → membership._project_frontier(662) → _owner_client_ids(595) → _journal_client_ids(642)`，`membership.py:634-643` 在 `in_transaction` 时从 rowid 0 全量重扫。
- 影响：open-mesh 是 harness / agent 生命周期的前置路径之一；本次 9 个离线 harness 的显式启动也失败（harness-start 生命周期 60s 超时），与 open-mesh 120s 超时同窗口。`orgfs.sync.failed` 的 supplier-not-member 是独立问题，即使 open-mesh 修好，同步也不会立刻恢复。
- 两条的共同形状：journal 增长到 ~49.8 GiB 后，串行路径上的 O(journal) 全量扫描成为临界区；P1 在 PAC routine 池，P2 在 orgfs 写事务。两者修的地方不同，可独立验证。

## 3. 版本差异（当前安装版本 vs 最新 dev）

- 当前安装：`hyprial 0.5.5.4+g58a6ab9`，对应 commit `58a6ab99630ea2de0dde07ff50ff77fa246b0ddc`（2026-11-19）。上述四个文件与该 commit 的内容逐字节一致。
- 最新 dev：GitHub 上的 mobe，`17ad7fddd7637afdab1b174160fb3affcf5da3fd`。

| 区域 | 结论 | 依据 |
| --- | --- | --- |
| pac-journal 全量快照 | **相同** | `FilePacJournal.snapshots()` 仍遍历 `store.graph_ids()`；`graph_ids()` 仍不过滤。`17ad7fddd7` |
| routine 执行池 4 worker | **相同** | 仍是 `range(4)` + `Queue(maxsize=4)`，`_active_routines` 门控逻辑相同；仅线程名从 `hyprial-routine-effect-*` 改为 `mobe-routine-effect-*`。`17ad7fddd7` |
| closed 判断 | **相同** | `snapshot()` 仍在读 `closed_at` 之前执行 `_structure` 与 `_requests_and_counts`。`17ad7fddd7` |
| 代码布局 | **已重构** | `src/hyprial/...` → `src/mobe/core/...`，包名 `hyprial` → `mobe`；上述三处逻辑未变。`17ad7fddd7` |

总体：该问题在最新 dev **未修复、也未针对此行为重构**。

## 4. 影响与处置现状

- 任何与 pac-journal 源共享该池的 scheduled routine 都可能被饿死（本次是 owner 新增的域名巡检）。
- 不是全死锁：个别廉价 effect 在 worker 释放间隙仍能执行；但重度拥塞可持续数小时。
- 重启 daemon 只清掉当前在途快照，积压会随下一轮 pac-journal 源重新形成。2026-12-09 08:42Z 重启后，09:12Z 队列仍为 34 个 pending、队头未动、本 routine 的 effect 仍未执行。
- 09:20Z 重启后组成：34 = 13 pac-journal + 14 pac.status + 1 pac.start（本 routine）+ 5 scheduled + 1 taskwarrior；队头 21830（在前进）、队尾 21870、本 routine 的 effect 前面还有 23 个。组成与重启前几乎一致，说明积压是按同一机制重建的，不是重启残留。
- 重启进程本身没有反复失败：08:42:48 起来后一直存活，09:03:00 单次 `daemon.ready`；没有 `daemon.start.failed` / `backoff`。启动较慢（actor-runtime 阶段 ~17m40s），并有一次 `harness.recovery.failed`（declared=43，降级启动后由 reconcile 重试），属启动恢复慢，不是重启循环。
- 09:45Z 本 routine 的首轮终于进入 in-flight；09:49:17Z work 节点完成，脚本 rc=0，7 项全 200/302。routine 侧的 `pac.status` effect 21895 仍排在拥塞的 effect 池后面，`outcomes` 暂时仍为空；工作本身已完成。
- 11:10Z 第二轮完成（10:29:27Z admitted，11:09:27Z 才派发，延迟约 40 分钟，rc=0 全绿）；随后 11:29:18Z 第三槽位仍 `skipped cycle-busy`：10:29 周期的 `pac.status` effect 21961 仍 pending、attempts=0，前面还有 26 条（14 source.query + 12 pac.status）。11:30Z 队列共 32 条 = 18 source.query + 14 pac.status，队头 attempts=0。即 routine 自己的工作节点完成后，仍要等 status effect 落账才能关闭周期——积压按同一机制持续重建。
- 09:39Z owner 要求显式启动 9 个离线 harness。09:41–09:45 第一批失败：两次 harness-start 生命周期超时（66s / 80s），另一个因 cwd 缺失立即失败；其余 6 个未继续盲试。09:51Z owner 决定“等 OrgFS 恢复再说”，不再尝试；等 OrgFS 恢复后再起。harness-start 与 open-mesh 120s 超时同窗口，属 P2 的影响面。
- 建议方向（未在本 PR 实现，交研发评估）：
  1. 在 SQL 层只取“已激活且未关闭”的图，再逐张 `snapshot()`；
  2. `snapshot()` 对已关闭图在读取结构/请求前短路；
  3. 评估把 pac-journal 源移出与业务 effect 共享的 4-worker 池，或对 open 集快照做缓存。

## 5. 证据位置

- 线程栈：`~/.hyprial/state/shutdown-stall.log`（SIGUSR1 追加块）。
- 队列读数：`~/.hyprial/state/routines.sqlite3` 只读查询（`routine_effects`、`routine_cycles`、`routine_schedule_events`）。
- 成本测量：独立进程对 25 张图计时；PAC 库 8085 图 / 8043 closed。
- orgfs 取证：独立报告新版（sha256 前缀 `18a156e72c76f593`，290 行；旧版 `a2f2fb769469d098` 已作废）；P2 的两次 dump、writer 栈、journal 系列、34 次全文件 open-mesh 超时继承自该报告，正文已用“继承”标注。
- daemon 读数：`~/.hyprial/state/logs/daemon.jsonl` 只读过滤（`orgfs.lifecycle.wait-timeout`、`daemon.maintenance.stalled`、`daemon.reconcile_overrun`、`daemon.cpu.owner_over_budget`）。
- routine 首轮结果：2026-12-09T09:49:17Z 全绿（7 项 200/302，rc=0）；上一行也是 OK，未发恢复通知。
