# 空闲 daemon 去掉短超时轮询，改为事件唤醒

当前状态：部分实现（#1726；未实现：#1656、#1657 的投递 IO、recipient wake 与远端 workflow 执行、#1658、#1659；远端 workflow 回传[保留 1 s 扫描](#回传保留扫描)）

2026-12-21 · #1655（父议题 #1591）· 实现：#1656、#1657、#1658、#1659 · 决策：[空闲不轮询](../reference/decisions.md#d-idle-event-driven)

负责人已定 #1591 的顺序：先去掉短超时轮询，再合并 effect 池，再让 Rust 引擎把多个 actor 调度到共享线程上。**本文只设计第一项。**后两项各走后续设计 PR，边界见[最后一节](#不在本文内)。

## 结论

- 空闲 CPU 约 3/4 来自 16 组短超时循环，它们合计每秒约醒 477 次（标称值）。改完后每秒不超过 2 次。
- **不能只删超时。**9 组的超时只用来检查关闭标志，或重复检查已有通知的条件。另外 7 组的超时掩盖了漏掉的唤醒，或承担真实的到期工作。其中 6 组必须先有具名的唤醒事件，并各有一条测试证明唤醒来自该事件；远端 workflow 回传（#5）[保留 1 s 扫描](#回传保留扫描)。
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
4. **兜底扫描只在一种情况下保留：**数据可能由 daemon 之外的进程写入，或者还没有证明不会。兜底扫描发现本应由事件送来的行时，计数并记[日志事件](#兜底计数)。扫描结束时若已有通知到达，则不计。测试断言 daemon 内路径上该计数为 0，避免兜底再次掩盖漏唤醒。**唯一例外是 #5：**它保留 1 s 扫描，没有通知，也不计数，见[理由](#回传保留扫描)。
5. **关闭有界：**先停止准入，再 `lane.close(剩余时间)`，定时器随 actor 停止而取消。

无界等待门禁不增加豁免，也不加基线行。门禁只看有没有超时实参，把运行时为 `None` 的变量传进去也能通过。这是漏洞，本设计不使用。

## 超时承担了工作的七个循环

路径都在 `src/mobe/core/` 下。除 #5 外，每个循环都必须先补事件，每行的测试都先失败再通过：用假时钟，不推进时间，只触发「取代它的事件」，断言工作随即执行。到期类事件则把时钟推进到截止时间，断言恰好执行一次。

| # | 循环 | 今天超时掩盖了什么 | 取代它的事件 | 证明唤醒的测试 |
|---|---|---|---|---|
| 1 | routine 分发，`domain/pac/routine/execution/service.py:611,614` | 每 50 ms 重扫 `routine_effects`，补回队列满时丢弃的、开始被拒的、过期代放回的和重试到期的 effect；并清理已删除行的 ID | effect 入队；一个工作结束并释放 routine；effect 归属被释放；registry 提交新的 `available_at_ms` 或删除行；新一代启动；`min(available_at_ms, retry_after)` 定时器 | 队列满时丢弃的 effect 在一个工作结束后执行；告警失败后恰好在 500 ms 截止时间重试 |
| 2 | routine 协调恢复，`…/coordinator/__init__.py:424` | 每 0.2 s 重派全部 `running` 操作。除容量满与重启外，还补一个竞态：工作线程先投递完成、后释放归属，下一步若在释放前被调度就会被拒 | 归属释放后按操作重派；队列释放容量；`retryAfterMs` 定时器；新一代启动时自发一次 | 让完成先于归属释放被处理，释放后下一步立即执行 |
| 3 | 投递 IO ×4，`domain/messaging/inbox/actor/worker.py:130` | 只在空闲时重试 `_unsettled`，而写入 `_unsettled` 时不通知 | `submit`；结算后放行下一项。**不设退避定时器：**未结算的结果留在它的 lane 工作线程上，由 lane 按固定间隔再次提交，[代价与结清规则](#投递重试占线程)见下 | 结算与交接都失败一次，之后没有任何新请求，lane 再次提交后仍完成，并放行同一收件人的下一项；actor 重启后，四个旧批次的消息已过期，仍能投递第五个收件人 |
| 4 | PAC 图投递，`domain/pac/graphs/authority/__init__.py:934` | 每 1 s 重扫 `notifications`，补回没有通知本循环的行和发送失败的行 | 图 authority 提交（已有）；`reactor._deliver` 留下未送达项时通知（新增）；满一页 128 行时继续扫描；**保留 1 s 兜底** | `reactor._deliver` 发送失败后不推进时钟，本循环随即接手，兜底计数为 0；另一个连接写入的行由兜底送出，计数为 1 |
| 5 | 远端 workflow 回传，`domain/messaging/dispatch/remote/__init__.py:162` | 写入 `remote_workflow_outbox` 时没有任何通知，全靠 1 s 扫描 | 无。**保留 1 s 扫描**，它也承担失败行的重试 | 不适用，行为不变 |
| 6 | lifecycle 恢复，`app/lifecycle/lifecycle_coordinator.py:855` | 每 200 ms 扫日志库，补回因容量退回的预留，以及队列满时没有派发的操作 | 启动；新一代启动；操作终结、预留失败或准入失败时释放容量；读库失败用退避定时器 | 容量满时留在日志中的预留，在一个操作终结后立即继续 |
| 7 | route 登记，`app/route_registration/io.py:338` | 每 0.1 s 检查重结算到期项、待重结算标记和排队失败的 native 请求 | native 完成（已有）；写入 `_resettle_pending` 时投递命令；`min(ready_at)` 定时器 | 重结算恰好在 `ready_at` 发生；route 关闭写入的待重结算标记不推进时钟即处理 |

- <a id="投递重试占线程"></a>**#3 的未结算结果占住工作线程。**今天它被放到一边，线程继续处理别的请求。改后，四个未结算的结果会占满四条线程，已排队的其他收件人的请求要等 custody actor 重新接受结果。接受这一代价，但只限 actor 拒收期间：此时继续投递只会产生更多无法记录的结果。**actor 恢复后必须释放这些线程。**定时器也不合适，它要发给的正是此刻拒收的 actor。
- **#3 的旧重试结果，数据库可读即结清。**actor 重启后，新一代总是拒绝旧代的重试结果（outbox 重试与 custody 重试），所以保留它不改变任何事，只会占住一个工作线程。行还在，新一代会自己重发，因此收件人可能收到两次，与现在的交接相同；行已不在，说明该消息已有结论。结清时释放收件人；已在工作线程中等待的旧代请求随后按顺序逐个执行，不再重新检查，与现在的交接相同；有缺行就记一条警告，写明消息 id。数据库读取失败时保留结果，下次重报再读。提交（submit）的结果不走这条：发送方在等答复，由新一代接手并答复。迟到的成功不改写终态。
- **#4 的兜底周期不放宽。**CLI 进程中的 `mobe workflow notify resend` 和 `mobe workflow flag reset`（无 worker 会话绑定时）直接写数据库，daemon 收不到事件。放宽到 30 s 会推迟这些行；1 s 只占每秒 1 次唤醒。
- **#4 的漏通知仍要修。**actor 协调器（`pac/actors/coordinator/{start,stop}.py`）经 `reactor._deliver` 自己发送，失败时不通知投递循环。1c 先用测试列出全部 daemon 内写入点。`app/application/workflows.py` 与远端服务直接构造的 `PacReactor` 是否经过本循环，目前为 UNKNOWN，由这份清单回答。

<a id="回传保留扫描"></a>

### #5 保留 1 s 扫描

远端 workflow 回传保持今天的做法：一个线程每 1 s 扫描一次 `remote_workflow_outbox`，不加通知，不加兜底计数。

- **理由：**它每秒只醒 1 次。去掉这 1 次，需要发送认领、重试表和「提交结果不确定」的等待窗口，代价与收益不相称。两版实现和一版重新设计（#1776）都未通过独立审查。
- **预算：**#4 的兜底每秒 1 次，加上 #5 的扫描每秒 1 次，合计每秒 2 次，正好等于[验收上限](#验收)。所以其余 14 组循环空闲时必须为 0 次。
- **重开条件：**安静主机剖析显示这次扫描对空闲 CPU 有实际影响。

<a id="兜底计数"></a>

### 兜底计数在现场可见

#4 用 daemon 日志事件 `fallback_scan.rows_found`，级别 `info`，组件 `pac`。兜底扫描每次发现应计数的行时记一条，没有发现就不记。

| 字段 | 含义 |
|---|---|
| `loop` | `pac-graph-delivery`（#4） |
| `rows` | 本次扫描发现的行数 |
| `total` | 该循环在本次 daemon 运行中的累计行数 |

- **查看：**`mobe log --event fallback_scan --json`。
- **解读：**`pac-graph-delivery` 在有人用 CLI 重发通知时正常出现；没有 CLI 操作却出现，才是漏通知。
- **为什么选日志：**该循环已持有 daemon 日志入口，`mobe log --event` 已能按名称筛选。`daemon status` 的 `ipcStats.runtime` 只记 CPU 计数，加入行数会混淆含义；新增 status 字段要改请求契约和 GUI 生成物。`log.page` 只列允许的事件名，其余显示为 `other`，其契约不变。
- **测试：**1c 断言：由另一个数据库连接写入一行，日志中恰好一条该事件，`loop` 正确，`rows` 与 `total` 为 1；daemon 内写入则没有该事件。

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
- 远端 workflow 回传的 1 s 扫描（#5），[理由](#回传保留扫描)。
- 低频且近 0 CPU 的循环：owner 回传与群同步 5 s、维护看门狗 5 s、存储健康 30 s。
- 会话记录器每 0.5 s 比较一次 inbox 版本，留作后续。
- 按连接、按 harness 或按操作存在的短等待。它们不在本次普查场景内，成本为 UNKNOWN。
- `daemon.subscribe` hub 的 0.1 s 取消检查只在有订阅者时存在，归 #1540。
- **1 s 维护节拍。**它是有意的周期工作。第一项合入后按安静主机的测量再决定是否处理。

## 切片与顺序

切片之间文件不重叠，测试随各自切片。

| 顺序 | 切片 | 内容 | 前置 | 主要文件 |
|---|---|---|---|---|
| ① | 1b（#1657） | 投递 IO、recipient wake、远端 workflow 执行、状态刷新 | 无；先于 zenoh-rust S5 合入 | `domain/messaging/inbox/actor/worker.py`、`domain/messaging/inbox/links/wake.py`、`domain/messaging/dispatch/remote/__init__.py`、`app/application/messaging/status/refresh.py` |
| ② | 1c（#1658） | PAC 图与 workflow 通知 | 无，可与 1b 并行 | `domain/pac/graphs/authority/__init__.py`、`domain/pac/graphs/reactor.py`、`domain/pac/workflows/runtime/core.py` |
| ③ | 1a（#1656） | routine 四组循环 | #1543 | `domain/pac/routine/execution/{service.py,coordinator/__init__.py,coordinator/generation.py}`、`domain/pac/routine/storage/store.py` |
| ③ | 1d（#1659） | lifecycle 与 route 登记 | #1543 | `app/lifecycle/{atomic_lifecycle_ports,lifecycle_coordinator}.py`、`app/route_registration/io.py` |

- zenoh-rust S4a 改 `messaging/status/views.py`，1b 不碰该文件。
- #1543 改了 1a 与 1d 的三个文件（`service.py`、`store.py`、`lifecycle_coordinator.py`），所以这两片等它合入。

## 测试

除上文六条唤醒测试外，每个切片还要有：

- **空闲计数：**注入计数的等待与时钟，空闲 10 s 内各循环唤醒 0 次；例外是 #4 的兜底扫描与 #5 的扫描，各 10 次。
- **关闭：**有工作在途时关闭，在给定时限内返回，没有遗留线程。
- **顺序（1a、1b）：**同一键严格有序，不同键并行。
- **重启：**拥有方 actor 重启后，不依赖外部事件自行恢复未完成的工作和定时器。

## 验收

在安静主机上按 A-B-B-A 顺序比较，只跑 native 后端（`reference-abi` 已[删除](native-only-actor-backend-2026-12-21.md)），0 与 20 个 Agent，无 harness。macOS 与 Linux 各跑一次。

| 指标 | 通过线 |
|---|---|
| **16 组循环每秒唤醒** | **≤ 2**（今天标称 477）；#4 与 #5 各占 1，其余 14 组为 0 |
| 空闲 CPU | 实现前由安静主机剖析确定，最迟写入切片 1b（#1657）的 PR 正文 |
| 线程数 | 不高于今天 |
| Agent 群消息 N=1 与 N=20 的 p50、p99 | 不高于 A 的 1.05 倍 |
| routine 到期、投递重试、lifecycle 恢复的触发延迟 | 不高于今天 |

唤醒次数是主指标，它基本不随主机负载变化。用测试中的计数等待区分各循环，再用整个进程的上下文切换差值核对（Linux `voluntary_ctxt_switches`，macOS `pti_csw`）。

## 对已合入设计的修订

本 PR 同时修订 [GUI 剩余轮询改为订阅](gui-polls-and-write-locks-2026-12-20.md) §A.3：去掉恢复投影阈值，限定规范化行，联系截止时间不重读行，host 内部订阅不请求 `agents`，目录修订按需运行，并更正 `AgentDirectoryRevision` 的位置。

## 契约与边界

- 新增一个日志事件名 `fallback_scan.rows_found`。1c 在 `contract/daemon-lifecycle/` 登记事件与 `loop` 值，并同步 `docs/reference/logging.md`。除此之外没有公开契约变化，没有 CLI 参数或 skill 变化。
- actor turn 等待账本与无界等待基线不加行。
- lane 经已有端口取得，预计不加模块边界账本行，以门禁结果为准。

## 不在本文内

- **effect 池合并与 actor M:N 调度：**后续各一个设计 PR。已定边界：线程按需增长，上限为今天的线程数；只针对 native，在 `reference-abi` [删除](native-only-actor-backend-2026-12-21.md)之后开始 M:N 调度。
- free-threaded Python 实验排在 zenoh-rust N3 之后。

## UNKNOWN

- 安静主机上的空闲 CPU 与各来源占比。
- 每次定时唤醒约 1.2 ms 的确切原因。
- Windows 上的定时唤醒成本。
