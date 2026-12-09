# Routine 首轮未执行：pac-journal 全量快照占满 routine effect 池（2026-12-09）

- 状态：WIP 现状说明，**本记录不含修复代码**。只描述线上证据、机制与版本差异，供研发评估。
- 触发：新增的 `infra-domain-health-30m` routine 在 07:59:43Z admitted 后从未执行，后续槽位被跳过。
- 结论：不是 routine 配置或脚本问题。daemon 的 routine effect 池（4 个固定 worker）被 pac-journal 源的全量 PAC 快照持续占满，FIFO 使 scheduled effect 长期得不到执行。属产品侧扩展性问题。

## 1. 线上证据（2026-12-09，UTC）

### 1.1 routine 状态

- `infra-domain-health-30m`：07:59:43Z admitted，`outcomes: (none)`；08:29 槽位 `skipped cycle-busy`，08:59 槽位 `skipped daemon-downtime`（重启窗口）。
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
- 建议方向（未在本 PR 实现，交研发评估）：
  1. 在 SQL 层只取“已激活且未关闭”的图，再逐张 `snapshot()`；
  2. `snapshot()` 对已关闭图在读取结构/请求前短路；
  3. 评估把 pac-journal 源移出与业务 effect 共享的 4-worker 池，或对 open 集快照做缓存。

## 5. 证据位置

- 线程栈：`~/.hyprial/state/shutdown-stall.log`（SIGUSR1 追加块）。
- 队列读数：`~/.hyprial/state/routines.sqlite3` 只读查询（`routine_effects`、`routine_cycles`、`routine_schedule_events`）。
- 成本测量：独立进程对 25 张图计时；PAC 库 8085 图 / 8043 closed。
