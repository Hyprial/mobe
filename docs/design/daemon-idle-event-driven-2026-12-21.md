# 空闲 daemon 去掉短超时轮询，改为事件唤醒

当前状态：部分实现（#1726；未实现：#1656、#1657 的其余三组循环、#1658、#1659）

2026-12-21 · #1655（父议题 #1591）· 实现：#1656、#1657、#1658、#1659 · 决策：[空闲不轮询](../reference/decisions.md#d-idle-event-driven)

负责人已定 #1591 的顺序：先去掉短超时轮询，再合并 effect 池，再让 Rust 引擎把多个 actor 调度到共享线程上。**本文只设计第一项。**后两项各走后续设计 PR，边界见[最后一节](#不在本文内)。

## 结论

- 空闲 CPU 约 3/4 来自 16 组短超时循环，它们合计每秒约醒 477 次（标称值）。改完后每秒不超过 2 次。
- **不能只删超时。**9 组的超时只用来检查关闭标志，或重复检查已有通知的条件。另外 7 组的超时掩盖了漏掉的唤醒，或承担真实的到期工作。这 7 组必须先有具名的唤醒事件，并各有一条测试证明唤醒来自该事件。
- 本项减少的是 CPU，不减少线程。

## 现状

取自 2026-12-20/21 的线程普查原始数据，重新计算，没有新增测量。条件：`57ca22e4e7`，macOS arm64 28 核，Python 3.12，隔离 home，20 s 窗口，1 分钟 load 45–89，没有运行任何 harness。

| 状态 | 线程 | 空闲 CPU | 16 组轮询循环 |
|---|---:|---:|---:|
| native，0 Agent | 218 | 75.0 % | 58.6 %（占 78 %） |
| native，20 Agent | 275 | 96.8 % | 73.3 %（占 76 %） |
| reference-abi，0 Agent | 202 | 55.0 % | 43.9 %（占 80 %） |
| reference-abi，20 Agent | 259 | 88.3 % | 66.3 %（占 75 %） |

- 主机当时负载很高，绝对值偏高。安静主机上的数值为 UNKNOWN。
- 只做定时等待的 Python 循环每次醒来约用 1.2–1.4 ms CPU，原因未确定。本设计只依赖「醒的次数少，成本就少」。

## 规则

1. **工作线程不自己等。**执行阻塞工作的线程改用现有的 `ActorHost.effect_lane`，由它停在已有的无超时等待上。
2. **到期工作只用一个指向下一个截止时间的定时器**，用引擎的 `send_after` 发给拥有方 actor。没有到期项就没有定时器。actor 重启后旧代定时器失效（TMR-02），新一代的 handler 工厂必须重新装定时器。
3. **每个被删掉的超时，都写明取代它的事件。**写不出来就不删。
4. **兜底扫描只在一种情况下保留：**数据可能由 daemon 之外的进程写入，或者还没有证明不会。兜底扫描发现本应由事件送来的行时，计数并记[日志事件](#兜底计数)。扫描结束时若已有通知到达，则不计。测试断言 daemon 内路径上该计数为 0，避免兜底再次掩盖漏唤醒。
5. **关闭有界：**先停止准入，再 `lane.close(剩余时间)`，定时器随 actor 停止而取消。

唯一例外：#5 远端 workflow 回传不用 lane、actor 和引擎定时器，见[一个线程的回传循环](#回传循环)。

无界等待门禁不增加豁免，也不加基线行。门禁只看有没有超时实参，把运行时为 `None` 的变量传进去也能通过。这是漏洞，本设计不使用。

## 七个必须先补事件的循环

路径都在 `src/mobe/core/` 下。每行的测试都先失败再通过：用假时钟，不推进时间，只触发「取代它的事件」，断言工作随即执行。到期类事件则把时钟推进到截止时间，断言恰好执行一次。

| # | 循环 | 今天超时掩盖了什么 | 取代它的事件 | 证明唤醒的测试 |
|---|---|---|---|---|
| 1 | routine 分发，`domain/pac/routine/execution/service.py:611,614` | 每 50 ms 重扫 `routine_effects`，补回队列满时丢弃的、开始被拒的、过期代放回的和重试到期的 effect；并清理已删除行的 ID | effect 入队；一个工作结束并释放 routine；effect 归属被释放；registry 提交新的 `available_at_ms` 或删除行；新一代启动；`min(available_at_ms, retry_after)` 定时器 | 队列满时丢弃的 effect 在一个工作结束后执行；告警失败后恰好在 500 ms 截止时间重试 |
| 2 | routine 协调恢复，`…/coordinator/__init__.py:424` | 每 0.2 s 重派全部 `running` 操作。除容量满与重启外，还补一个竞态：工作线程先投递完成、后释放归属，下一步若在释放前被调度就会被拒 | 归属释放后按操作重派；队列释放容量；`retryAfterMs` 定时器；新一代启动时自发一次 | 让完成先于归属释放被处理，释放后下一步立即执行 |
| 3 | 投递 IO ×4，`domain/messaging/inbox/actor/worker.py:130` | 只在空闲时重试 `_unsettled`，而写入 `_unsettled` 时不通知 | `submit`；结算后放行下一项；`_unsettled` 由空变为非空时装退避定时器 | 结算与交接都失败一次，之后没有任何新请求，仍在退避截止时间完成，并放行同一收件人的下一项 |
| 4 | PAC 图投递，`domain/pac/graphs/authority/__init__.py:934` | 每 1 s 重扫 `notifications`，补回没有通知本循环的行和发送失败的行 | 图 authority 提交（已有）；`reactor._deliver` 留下未送达项时通知（新增）；满一页 128 行时继续扫描；**保留 1 s 兜底** | `reactor._deliver` 发送失败后不推进时钟，本循环随即接手，兜底计数为 0；另一个连接写入的行由兜底送出，计数为 1 |
| 5 | 远端 workflow 回传，`domain/messaging/dispatch/remote/__init__.py:162` | 写入 `remote_workflow_outbox` 时没有任何通知，全靠 1 s 扫描 | 写事务提交后，由远端服务自己通知；最早的重试时刻；启动时扫描一次；**30 s 兜底**。见[回传循环](#回传循环) | 两个写入口（入队结果、清理过期请求）各写一行，不推进时钟即回传，兜底计数为 0 |
| 6 | lifecycle 恢复，`app/lifecycle/lifecycle_coordinator.py:855` | 每 200 ms 扫日志库，补回因容量退回的预留，以及队列满时没有派发的操作 | 启动；新一代启动；操作终结、预留失败或准入失败时释放容量；读库失败用退避定时器 | 容量满时留在日志中的预留，在一个操作终结后立即继续 |
| 7 | route 登记，`app/route_registration/io.py:338` | 每 0.1 s 检查重结算到期项、待重结算标记和排队失败的 native 请求 | native 完成（已有）；写入 `_resettle_pending` 时投递命令；`min(ready_at)` 定时器 | 重结算恰好在 `ready_at` 发生；route 关闭写入的待重结算标记不推进时钟即处理 |

- **#4 的兜底周期不放宽。**CLI 进程中的 `mobe workflow notify resend` 和 `mobe workflow flag reset`（无 worker 会话绑定时）直接写数据库，daemon 收不到事件。放宽到 30 s 会推迟这些行；1 s 只占每秒 1 次唤醒。
- **#4 的漏通知仍要修。**actor 协调器（`pac/actors/coordinator/{start,stop}.py`）经 `reactor._deliver` 自己发送，失败时不通知投递循环。1c 先用测试列出全部 daemon 内写入点。`app/application/workflows.py` 与远端服务直接构造的 `PacReactor` 是否经过本循环，目前为 UNKNOWN，由这份清单回答。
- **#5 的写入口。**写入者只有远端服务与图 authority，两者都只由 daemon 构造；迁移只改表结构，其余出现表名之处只读。实现 PR 带一条测试，按表名检查 `src/`、`sidecar/`、`crates/`、`clients/`，出现新的写入文件就失败。这是文本检查，不是完备证明，所以按规则 4 仍保留兜底，但放宽到 30 s。

<a id="回传循环"></a>

### 一个线程的回传循环（#5）

**为什么是例外。**按规则 1、2 实现的版本两次独立审查都未通过。它把状态分散在 lane、actor 定时器、代数和重试表里，每补一处就多一种交错。这个循环只有一个工作线程，也只有一个截止时间。一把锁下的条件等待就够，线程数与今天相同（1 条）。规则 3 不变；规则 5 改为：置关闭标志、通知、在时限内 `join`。

**等待。**线程等在一个条件变量上，直到收到通知或到达下一个截止时间。没有固定间隔的轮询。等待始终带有限超时，最长 30 s，所以无界等待门禁不变，也不加豁免。醒来先看状态：有公告或截止已到才扫描，否则只重算截止时间再等。

**下一个截止时间**在扫描结束后计算，取下列各项中最早的一个，已经过去的立即执行。全部用单调时钟：

| 情形 | 截止时间 |
|---|---|
| 有未结算的发送 | 该次发送**结束**后 1 s |
| 有写入结果不确定 | 扫描结束后 1 s，直到「写入返回时刻 + 30 s」为止 |
| 一页 32 行已满 | 本次有行结算则立即，否则扫描结束后 1 s |
| 读库失败，或扫描异常结束 | 扫描结束后 1 s |
| 其余 | 扫描结束后 30 s（兜底） |

**写入的三种结果**

- **确定被拒：**没有提交。不公告，不改截止时间。
- **已提交：**不在本次调用内发送的，写入后公告。内联发送的不公告，由认领结束时登记的截止时间接手；提交后、认领前出错时仍要公告。
- **不确定：**`PAC_GRAPH_PENDING`，或提交前抛出的非 `PacError`。图 authority 可能稍后才提交，且没有提交信号。公告，并打开上表的 30 s 窗口。

**每行每秒最多发送一次。**循环与内联调用在发送前，都按 `(request_id, attempt_no)` 原子认领。「在途」「未到期」的判断和占用在同一次持锁内完成。

1. 先读行。已有最终结果就直接返回，不需要认领。
2. 认领。在途或未到期时回答 `pending`：不发送，也不改截止时间。
3. 认领后重读该行。已有结果，或 `attempt_no` 已变，就释放认领且不留截止时间，再从第 1 步开始。这挡住「读行之后、认领之前，别人已经结算」。
4. 发送。结束时在同一把锁内释放：已结算则删除该项，否则登记「现在 + 1 s」并通知线程重算。

- 修正后的 expansion 有新的 `attempt_no`，因此立即可发，不受旧的一次影响。
- 认领只在内存中。daemon 重启后全部未结算的行立即重发一次，与今天相同。
- 每次扫描开始时删除已到期的项，它们与「没有登记」等价，所以不会累积，也不会空转。
- 读库、写库和远端调用都不持锁。

**未到期的行挡不住新行。**扫描按 `attempted_at, rowid` 取一页，从未尝试过的行是 0，排在所有已尝试的行之前。所以即使一整页都是未到期的重试，新行仍在页首。例外是登记尝试时间本身失败：图 authority 过载时，这些行的 `attempted_at` 仍为 0，会排在更新的行之前。此时新行同样登记不了，也就发送不了；满页每 1 s 续扫，过载解除后依次送出。

**兜底计数。**一行只有同时满足下列条件才计入 `rows_found`：

- 本次扫描由 30 s 兜底触发。启动、公告、重试、不确定窗口和失败后的扫描都不计。
- 读库期间没有写入在进行，读完时也没有待处理的公告。写入在提交前登记，在公告之后才注销，所以两者之间没有空隙。
- 该行从未尝试过（`attempted_at` 为 0）。

这条规则宁可漏记，不误记。有对端离线时，扫描都由重试触发，此时外部写入的行照常回传，但不计数。已经结束的内联写入不影响计数。

**关闭。**置标志后不再接受新的认领；`wire` 停止时唤醒在途的远端调用。超时返回 `False`，线程在当前一次发送结束后自行退出，不需要第二次关闭。

**独立于 authority。**远端 workflow authority 崩溃或被隔离时，重试照常进行。循环体捕获包括 `SystemExit` 在内的异常，按扫描失败处理，线程不退出。

**测试。**两轮审查的十项发现各有一条测试。计时的各项用假时钟，不等真实时间；写入相关的各项对「直接写库」和「经图 authority」各跑一次：

| 发现 | 断言 |
|---|---|
| 一轮 1：被拒的写入引发重发 | 忙碌的对端，内联一次后冲突十次：共发送 1 次，截止时间不变。另一请求的新写入不提前重发旧行 |
| 一轮 2：计数漏报与误报 | 内联结算 A 后，另一连接写入 B：30 s 时 B 回传并计 1。公告丢失一次：计 1。已公告的扫描抛 `SystemExit`：1 s 后回传，计 0 |
| 一轮 3：authority 被隔离 | 四次崩溃隔离后，等待中的行仍重试并回传 |
| 一轮 4：wake 关闭 | 不属本循环，已在 #1767 修复并有测试；本循环的同类要求见「关闭」 |
| 一轮 5：路径分隔符 | 写入口检查用 `as_posix()` 比较，并以 `PureWindowsPath` 验证 |
| 二轮 1：相同请求重放；检查与占用之间的竞态 | 0.25 s 时重放十次：共发送 1 次，截止仍为 1 s。在扫描选中该行之后、认领之前插入一次内联发送：共 1 次 |
| 二轮 2：定时器自身重启后停摆 | 没有可重启的部件。改测循环体任一步抛一次异常：不靠新写入，1 s 后继续 |
| 二轮 3：修正后的 expansion 被误记 | 旧的一次仍在途时提交修正：修正立即发送一次，计 0，旧的结束不影响它 |
| 二轮 4：不确定窗口被压短 | 15 行的重试互相错开时，窗口仍持续满 30 s；窗口内迟交的行在 1 s 内回传，计 0 |
| 二轮 5：同页慢行拖住已到期的行 | A 立即失败，B 用 4 s 失败：B 结束后立即重发 A，B 在其结束 1 s 后重发 |

另加：空 outbox 在启动扫描后 10 s 内唤醒 0 次；对端离线时发送间隔不小于 1 s；工作在途时关闭有界，放行后线程自行退出；线程数不高于今天。

**已知限度。**图 authority 在写入返回 30 s 之后才提交的行，由兜底送出并计 1。一页中多个对端都超时时，扫描按行顺序等待，新行排在当前一页之后，与今天相同。

<a id="兜底计数"></a>

### 兜底计数在现场可见

#4 与 #5 用同一个 daemon 日志事件 `fallback_scan.rows_found`，级别 `info`，组件 `pac`。兜底扫描每次发现应计数的行时记一条，没有发现就不记。

| 字段 | 含义 |
|---|---|
| `loop` | `pac-graph-delivery`（#4）或 `pac-remote-outcomes`（#5） |
| `rows` | 本次扫描发现的行数 |
| `total` | 该循环在本次 daemon 运行中的累计行数 |

- **查看：**`mobe log --event fallback_scan --json`。
- **解读：**`pac-remote-outcomes` 出现一条，原因只有三种：漏通知、daemon 之外的写入者，或图 authority 在报告不确定 30 s 之后才提交。`pac-graph-delivery` 在有人用 CLI 重发通知时正常出现；没有 CLI 操作却出现，才是漏通知。
- **为什么选日志：**两个循环都已持有 daemon 日志入口，`mobe log --event` 已能按名称筛选。`daemon status` 的 `ipcStats.runtime` 只记 CPU 计数，加入行数会混淆含义；新增 status 字段要改请求契约和 GUI 生成物。`log.page` 只列允许的事件名，其余显示为 `other`，其契约不变。
- **测试：**1b 与 1c 各断言一次：由另一个数据库连接写入一行，日志中恰好一条该事件，`loop` 正确，`rows` 与 `total` 为 1；daemon 内写入则没有该事件。

## 其余九组循环

| 循环 | 位置 | 标称次数/秒 | 超时今天的作用 | 改为 |
|---|---|---:|---|---|
| routine 执行 ×4 | `domain/pac/routine/execution/service.py:648` | 80 | 检查关闭 | lane |
| routine 协调执行 ×4 | `…/coordinator/__init__.py:254` | 80 | 检查关闭 | lane |
| recipient wake | `domain/messaging/inbox/links/wake.py:188` | 20 | 冗余，状态变化都已通知 | lane，`workers=1` |
| 状态刷新 ×4 | `app/application/messaging/status/refresh.py:122` | 40 | 检查关闭 | lane |
| PAC actor 执行 ×4 | `domain/pac/graphs/authority/__init__.py:483` | 40 | 检查关闭 | lane |
| 远端 workflow 执行 ×2 | `domain/messaging/dispatch/remote/__init__.py:636` | 20 | 检查关闭 | lane |
| workflow 通知 ×2 | `domain/pac/workflows/runtime/core.py:163` | 10 | 检查关闭 | lane；队列满时丢弃的项今天由上游节拍补发，保持不变 |
| lifecycle 端口 ×2 | `app/lifecycle/atomic_lifecycle_ports.py:122` | 20 | 冗余，`drain` 已放入 `None` | lane |

lifecycle 端口的两组线程（harness 与 agent）共用一处代码，所以九组线程对应表中八行，16 组对应 15 处代码。前面七个循环的标称次数依次为 20、5、80、1、1、50、10；投递 IO 的四条线程同样改为 lane。

- **按键顺序。**投递 IO（按收件人）与 routine（按 routine）今天在取任务时保证「同一键一次一个、先来先做」。多线程 lane 不保证同键互斥，所以排队移到提交侧：拥有方在锁内只把键空闲的最早一项交给 lane，结算时再放行下一项。被别的键挡住的较早请求，仍然挡住同一收件人的后续请求。
- **单线程循环。**#1、#2、#4、#6 改为由拥有方 actor 收事件和定时器，扫描数据库与发送放进一条 `workers=1` 的 lane，同时最多排一次扫描。扫描期间到达的事件会再触发一次扫描，不会丢失。
- **route 登记。**`_run` 独占 `_custody`、`_active_routes` 等状态，改为一个串行 actor。它的 turn 不得阻塞。`_settle` 与 `_complete_native` 是否满足为 UNKNOWN，1d 先核对；不满足时把阻塞部分放进 lane，不新增 turn 内等待。

## 不改的等待

- 定时到真实截止时间的等待：重试泵、org 请求轮询。
- 低频且近 0 CPU 的循环：owner 回传与群同步 5 s、维护看门狗 5 s、存储健康 30 s。
- 会话记录器每 0.5 s 比较一次 inbox 版本，留作后续。
- 按连接、按 harness 或按操作存在的短等待。它们不在本次普查场景内，成本为 UNKNOWN。
- `daemon.subscribe` hub 的 0.1 s 取消检查只在有订阅者时存在，归 #1540。
- **1 s 维护节拍。**它是有意的周期工作。第一项合入后按安静主机的测量再决定是否处理。

## 切片与顺序

切片之间文件不重叠，测试随各自切片。

| 顺序 | 切片 | 内容 | 前置 | 主要文件 |
|---|---|---|---|---|
| ① | 1b（#1657） | 投递 IO、recipient wake、远端 workflow、状态刷新 | 无；先于 zenoh-rust S5 合入 | `domain/messaging/inbox/actor/worker.py`、`domain/messaging/inbox/links/wake.py`、`domain/messaging/dispatch/remote/__init__.py`、`app/application/messaging/status/refresh.py` |
| ② | 1c（#1658） | PAC 图与 workflow 通知 | 无，可与 1b 并行 | `domain/pac/graphs/authority/__init__.py`、`domain/pac/graphs/reactor.py`、`domain/pac/workflows/runtime/core.py` |
| ③ | 1a（#1656） | routine 四组循环 | #1543 | `domain/pac/routine/execution/{service.py,coordinator/__init__.py,coordinator/generation.py}`、`domain/pac/routine/storage/store.py` |
| ③ | 1d（#1659） | lifecycle 与 route 登记 | #1543 | `app/lifecycle/{atomic_lifecycle_ports,lifecycle_coordinator}.py`、`app/route_registration/io.py` |

- zenoh-rust S4a 改 `messaging/status/views.py`，1b 不碰该文件。
- #1543 改了 1a 与 1d 的三个文件（`service.py`、`store.py`、`lifecycle_coordinator.py`），所以这两片等它合入。

## 测试

除上文七条唤醒测试外，每个切片还要有：

- **空闲计数：**注入计数的等待与时钟，空闲 10 s 内各循环唤醒 0 次；#4 只有兜底扫描，10 次；#5 在空 outbox 下 0 次。
- **关闭：**有工作在途时关闭，在给定时限内返回，没有遗留线程。
- **顺序（1a、1b）：**同一键严格有序，不同键并行。
- **重启：**拥有方 actor 重启后，不依赖外部事件自行恢复未完成的工作和定时器。#5 没有拥有方 actor，对应的测试见[回传循环](#回传循环)。

## 验收

在安静主机上按 A-B-B-A 顺序比较，只跑 native 后端（`reference-abi` 将[删除](native-only-actor-backend-2026-12-21.md)），0 与 20 个 Agent，无 harness。macOS 与 Linux 各跑一次。

| 指标 | 通过线 |
|---|---|
| **16 组循环每秒唤醒** | **≤ 2**（今天标称 477） |
| 空闲 CPU | 实现前由安静主机剖析确定，最迟写入切片 1b（#1657）的 PR 正文 |
| 线程数 | 不高于今天 |
| Agent 群消息 N=1 与 N=20 的 p50、p99 | 不高于 A 的 1.05 倍 |
| routine 到期、投递重试、lifecycle 恢复的触发延迟 | 不高于今天 |

唤醒次数是主指标，它基本不随主机负载变化。用测试中的计数等待区分各循环，再用整个进程的上下文切换差值核对（Linux `voluntary_ctxt_switches`，macOS `pti_csw`）。

## 对已合入设计的修订

本 PR 同时修订 [GUI 剩余轮询改为订阅](gui-polls-and-write-locks-2026-12-20.md) §A.3：去掉恢复投影阈值，限定规范化行，联系截止时间不重读行，host 内部订阅不请求 `agents`，目录修订按需运行，并更正 `AgentDirectoryRevision` 的位置。

## 契约与边界

- 新增一个日志事件名 `fallback_scan.rows_found`。1b 与 1c 中先合入者在 `contract/daemon-lifecycle/` 登记事件与两个 `loop` 值，并同步 `docs/reference/logging.md`；后合入者核对。除此之外没有公开契约变化，没有 CLI 参数或 skill 变化。
- actor turn 等待账本与无界等待基线不加行。
- lane 经已有端口取得，预计不加模块边界账本行，以门禁结果为准。

## 不在本文内

- **effect 池合并与 actor M:N 调度：**后续各一个设计 PR。已定边界：线程按需增长，上限为今天的线程数；只针对 native，在 `reference-abi` [删除](native-only-actor-backend-2026-12-21.md)之后开始 M:N 调度。
- free-threaded Python 实验排在 zenoh-rust N3 之后。

## UNKNOWN

- 安静主机上的空闲 CPU 与各来源占比。
- 每次定时唤醒约 1.2 ms 的确切原因。
- Windows 上的定时唤醒成本。
