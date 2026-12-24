# Harness 生命周期与 Codex carrier 边界清偿设计
当前状态：未实现

## 1. 目标与证据边界

目标是清除地图第 1、2、3、5、6、7、8 行的七条 M4，保持启动、回合、重连、停止、会话恢复和结算行为不变。不得把 `StreamingTurnProcess` 或 `SequentialTurnProcess` 搬进公共端口，也不得新增账本身份或 actor turn 阻塞等待。

以下“实测”指对最新 `origin/dev` 基线 `585046cff86a667997ed38b3496d412ce8ec4a92` 的静态读码；2026-12-24 查核 PR #2256 状态为 `OPEN`（`mergeCommit: null`），静态读取其分支 `d59df3d58b` 的产品 diff。未运行产品、测试或一次性试跑，文件数与 PR 风险为实施估算。下文产品路径均相对 `src/mobe/`，行号属上述 `origin/dev` 基线。

## 2. 当前所有权（静态实测）

共同事实：`runtime/harness/streaming/process.py:164-166` 只有单槽位 I/O 交接队列 `_io_requests`，`:209-222` 的 `TurnRuntime` 持有 FIFO 准入、在途身份与结果发布；`:486-510` 创建 client、发布 `_connecting_client`、进入 `__aenter__` 后发布 `_client` 与 `_ready`，`:782-882` 捕获断连并在 `:858-882` 清连接、判永久启动失败或退避重连，`:435-481` 执行有界优雅停止与强停。四个 headless 适配器均无独立 turn 队列。

| 适配器 | 连接、重连与停止 | 会话引用及恢复 |
|---|---|---|
| Claude | 共同 runtime 管连接/重连；`agent_sdk/__init__.py:851,864-867` 注入进程组强停、确认与 liveness，`:897-902` 读基类 `_lock/_client` 取 `last_ready`，`:909-918` 透传创建观察异常 | `:831-833,892-895,904-906,920-933` 持 `_session_id/_established`，按是否已建立切换 `session_id`/`resume` |
| AGY | 共同 runtime；`agy/process.py:176-184` 读 `_client` 活动，`:186-199` 锁内取 `_client or _connecting_client` 强停与确认 | `:123-124,163-174,201-219` 持初始 `_session_ref` 与 `_last_client`，重连沿用上一 client 的 `session_id` |
| Codex headless | 共同 runtime；`codex/client.py:853,877-890` 注入进程组强停、确认、停止超时与 liveness | `:852,868-875,915-920` 以共享 `_CodexSession` 跨 client 保存 `thread_id` 与 `server_request_methods` |
| Pi | 共同 runtime；`pi/rpc_process.py:185-203` 暴露 `p2_managed` 并对 `_client or _connecting_client` 强停与确认 | `:84-86,180-182,205-241` 持 `_persisted_ref/_session_ref/_last_client`；非绑定持久 ref 首次未 ready 仅换一次新 UUID |
| Codex carrier | `codex/carrier.py:291,352-382` 直接导入并构造 `StreamingTurnProcess` pump、`InteractiveCarrierRuntime` 与 `TurnReportRelay`；`:397-419` 依次 `disconnect`、停全终端观察、停 pump、join 轮询线程、冲刷并 `drain` actor、关 store 与 host | `app/terminals/connector/codex.py:107-121` 校验当前 member launch 绑定与终端存活，`:144-162` 组装启动 carrier，`:174-176,279,311-318` 配合 `codex/interface/member.py:33-55` 核验外部 app-server 与线程；carrier 在 `:333,367-373` 恢复提交与 SQLite journal |

推断仅限：外部 app-server 与 TUI 成对进程的驻留监督仍由 `app/terminals/supervisor` 负责，本设计不改动；未做动态运行验证真实并发时序。静态可见回调次序：client 构造→发布 `_connecting_client`→`__aenter__`（Claude 在此触发 `on_created`）→发布 `_client`/`_ready`；`on_turn_started` 在 `process.py:660-668` 严格早于挂起的 stop/abort `interrupt()`；`on_turn_completed` 在 `:329-362` 的 `drain_results` 中执行。

## 3. 两种形态比较与选择

| 维度 | A：runtime 持有 process，app 注入 client binding（推荐） | B：app 注入 process factory，adapter 留薄 wrapper |
|---|---|---|
| 状态权威 | turn/连接只在 runtime；会话游标只在 adapter factory | turn 在 runtime，但 wrapper 易再缓存 client/session |
| 连接中停止 | runtime 原子取 connecting/ready 快照，锁外调用窄钩子 | 每层都要转发同一快照，容易只传 ready client |
| 会话恢复 | 保留四种不同语义，不抽象成统一状态机 | 可行，但 wrapper 与 factory 的读取次序需额外约定 |
| 回调次序 | runtime 直接保持现有调用点；process 引用在线程启动前绑定 | 多一层委托，需逐方法证明同序 |
| 文件数（估算） | 最小 Codex 片约 10–13 个产品文件（含端口导出）；四个 headless 完成约 18–22 个 | 均多留 wrapper 文件（+1/+4），且须扩大 process Protocol |
| 结论 | 一处执行权威，端口只描述叶子能力 | 首片略小，但长期保留委托面，不能简化状态 |

选择 A。`StreamingHarnessProcess` 已覆盖 carrier 所需的 running/pid/stop/enqueue/drain/interrupt，复用它注入 pump；不为其增加 adapter 专属方法。

## 4. 精确端口与接线

新增声明放 `core/runtime/ports/harness/streaming.py`，经该包、`runtime/ports/__init__.py` 和 `runtime/ports/interface.py` 导出。类型注解使用既有 `HarnessLaunchSpec`、`ManagedHarnessProcess`、`ProcessLiveness`、`WorkerChannel`、`Logger`、`AdmissionResult` 及 `TurnClient` 和三种观察器。

```python
TurnClientStop = Callable[[TurnClient | None], None]
TurnClientStopped = Callable[[TurnClient | None], bool]
TurnClientBindingFactory = Callable[
    [HarnessLaunchSpec, WorkerChannel | None,
     Callable[[ManagedHarnessProcess], None] | None],
    "TurnClientBinding",
]

@dataclass(slots=True)
class TurnClientBinding:
    client_factory: TurnClientFactory
    label: str
    thread_name: str
    startup_timeout_seconds: float | None = None
    logger: Logger | None = None
    reconnect_delay_seconds: float = 0.25
    reconnect_delay_max_seconds: float = 30.0
    max_delivery_attempts: int = 5
    stop_timeout_seconds: float = 2.0
    force_stop_join_seconds: float = 1.0
    force_stop: TurnClientStop | None = None
    force_stopped: TurnClientStopped | None = None
    liveness: Callable[[], ProcessLiveness] | None = None
    session_ref: Callable[[], str | None] | None = None
    server_request_methods: Callable[[], tuple[str, ...]] | None = None
    bind_process: Callable[[ManagedHarnessProcess], None] | None = None
    on_turn_started: TurnStartedObserver | None = None
    on_turn_completed: TurnCompletedObserver | None = None
    on_turn_failure: Callable[[str], AdmissionResult | None] | None = None

class StartDependency(Protocol):
    def prepare(self, wait_seconds: float) -> bool: ...
    def close(self, timeout: float) -> bool: ...

class TurnClientCreationObserverError(RuntimeError):
    permanent_start_failure = True

    def __init__(self, error: BaseException) -> None:
        super().__init__(str(error))
        self.error = error
```

新类型必要性与删减：（1）`TurnClientBinding`（含上述三个 `Callable` 别名）是唯一新增生命周期值对象，因既有 `TurnClientFactory` 无法承载连接中 client 强停、会话/请求方法游标、liveness 与线程前 `bind_process`；删去冗余 `p2_managed` 字段，因全仓仅 `launcher.py:503` 读它决定是否 `wait_ready`，由 `startup_timeout_seconds=None`（非 P2 Pi 与 carrier pump）直接表达。（2）`StartDependency` 原样上提 #2256 在 `launcher.py` 内的私有 Protocol，使 runtime 与 app 共享契约而不引用 `agent_sdk`。（3）`TurnClientCreationObserverError` 替代私有 `_SdkCreationObserverError`：既有 `HarnessStartError` 只能表达启动失败消息，而 `on_created` 可能抛任意 `BaseException`，须借 `RuntimeError` 子类穿过 `_run()`、凭 `permanent_start_failure = True` 立即结束启动等待（避免落入 30s 退避重试），再由 launcher 原样拆包重抛。

各 adapter 的 `interface` 公共面提供 `make_*_binding`；组合闭包放在 `app/composition/harness_ports.py`（现 630 行，供 daemon 与独立 `HarnessLauncher` 测试共用；不在已满 1000 行上限且目录已满 7 文件的 `app/application/wiring/transport.py` 内堆闭包，`transport.py` 仅单行传入 `Mapping[str, TurnClientBindingFactory]`）。runtime 对每个 spec 仍只 mint 一个 `WorkerChannel`，连同本次 `on_created` 传给 factory；app 用该 channel 构造唯一 complete launch，并将包好 native-auth 的 completed observer、绑定 spec/context 的 failure observer 写入 binding，runtime 不二次 mint 或构造 launch。随后 launcher 构造 `SequentialTurnProcess(harness=spec.harness, binding=...)`，逐片移除四个 process wrapper 导入；进程名、超时、重试上限与日志逐项取自 binding。

为遵守 `streaming/process.py`（现 998/1000 行）的行数门，binding 解包及 `session_ref`、`server_request_methods`、`last_ready`、`read_run_activity` 委托放在 `streaming/base.py`（或 `BaseTurnProcess`），`last_ready` 与 `read_run_activity` 继续在锁内读当前 `_client` 的既有能力而不进 binding。停止时 runtime 在锁内取 `_client or _connecting_client` 快照，锁外调用成对的 `force_stop/force_stopped`（AGY/Pi 操作传入快照，Claude/Codex 操作各自闭包内的 `OwnedProcessGroup`）。当 `bind_process` 非空（Claude 带 `on_created`）时，runtime 在连接线程启动前同步调用它，由 client spawn 触发 `on_created` 且 launcher 不再重复调 `_notify_created`；`bind_process` 为空时仍由 launcher 在 `wait_ready` 前通知。端口不含环境字典、原始凭据、SQLite 句柄、具体基类或 provider 私有错误。

## 5. Claude 准备与 #2256（第 1 行）

M4 禁止跨具体 adapter 导入（`agent_sdk` 不可导入 `claude.runtime` 或 `claude.interface`）。将 `agent_sdk/__init__.py:75-199` 的 `_launch_runtime_context`、`_validate_runtime_context_environment`、`_validated_claude_launch_environment` 迁入同族 `claude/runtime.py`（现 559 行），由 `claude/interface.py` 导出 `prepare_agent_sdk_launch(...) -> tuple[AgentRuntimeContext | None, dict[str, str], dict[str, str]]`，内部继续调用同族 `claude/gateway.py:gateway_environment` 与 `runtime/ports` 的 `claude_provider_environment` 等公共函数。`app/composition/harness_ports.py` 组装零参闭包 `prepare_launch: Callable[[], tuple[AgentRuntimeContext | None, dict[str, str], dict[str, str]]]` 注入 `agent_sdk.interface.make_agent_sdk_binding`：构造 binding 时同步调一次（保留启动期立即拒绝），每次 `IsolatedAgentSdkClient` 构造/重连（`:389-396`）再调一次（保留重连投影校验与 drift 拒绝），彻底断开 `agent_sdk → claude`（清除第 1 行）。

`gh pr view 2256` 实测该 PR 当前仍为 `OPEN`（未合入）。按总计划 A8 排在 #2256 合入后施工：
- H4 只在 #2256 合入后做：把其 `launcher.py` 的 `StartDependency` 移至 `runtime/ports/harness/streaming.py`，app 继续以 `AgentSdkDependency.for_home(...)` 注入 launcher；`prepare_start` 在 Claude headless 启动计时前准备固定 SDK，binding 仅在 dependency ready 后执行，pending 延迟启动、`close_preparation` 与 `daemon.agent_sdk.download_*` 事件原样保留。

## 6. Codex carrier：单一 durable 权威与 `CarrierPort` 接线（第 5、7 行）

唯一持久化权威仍是每个 member 世代目录下的 `carrier.sqlite3`，由同一 `CodexInteractiveCarrier` 独占唯一 `CodexCarrierStore`；daemon durable inbox 仍为消息结算唯一权威。不增设内存账本、第二 store，也不经端口传递 SQLite 连接；schema、`summary-v1`/`inbox-batch-v1` 标记、事务与恢复语义均不变。

将 `runtime/harness/carrier/{codex_carrier_store,codex_carrier_support,codex_recovery,interactive_carrier_runtime}.py` 整体迁为 `edge/adapters/harness/codex/carrier_runtime/{store,relay,recovery,runtime}.py` 并删除旧目录，不留 `runtime → edge` 转发。`INJECTION_FORMAT` 随 `store.py`、`IpcCarrierPort/HintPort` 随 `relay.py` 留在 Codex adapter 内；`CarrierCommand` 变体、effects、阶段常量与 `CarrierDeliverySnapshot` 均为 Codex 内部状态机词汇，不跨界。

`runtime/ports/harness/carrier.py`（使 `runtime/ports/harness/` 达 7/7 直接文件上限，不再加同级文件）仅承接 `contract.py` 既有的 `CarrierPort`、`SettleOutcome(acked, kept, deferred)` 与 `settle_injected(port, message_ids, *, already=())`：现有 `runtime/ports` 无中立结算循环，而 `test_carrier_contract.py:231-234` 钉住 `CarrierPort` 四方法集合，故原样迁移、不新增第二套结算接口。

`CarrierPort` 四个方法的实现与接线现状（静态实测，重排后保持不变）：生产代码中无单一类同时实现四方法，自 S9 移除 `session.turn.*` 后拆为两路——
1. `settle_hint(message_id: str) -> SettleHint` 与 `ack(message_id: str) -> bool`：由 `IpcCarrierPort` 及子类 `HintPort`（原 `codex_carrier_support.py:32-64`，遇 `MESSAGE_ACK_UNAVAILABLE` 记录 `ack_unavailable` 并返回 `False` 以驱动 `STATUS_UNKNOWN`）实现；`codex/settlement.py:295-297` 每轮结算构造 `HintPort` 传给只调这两项的 `settle_injected`。
2. `turn_started(report_id: str, *, delivery_id: str = "") -> None` 与 `turn_ended(report_id: str, *, status: str, delivery_id: str = "") -> None`：由 `codex/observation/member.py:9,80-85` 的 `MemberTurnChannel` 实现；`create_member_carrier`（`codex/carrier.py:259`）构造后在 `:375-382` 作为 `port` 注入只调这两项的 `TurnReportRelay`。
3. **app 接线**：`CodexInteractiveCarrier._signed`（`carrier.py:517-520`）实测为恒等空包装（返回 `extra or {}`），并非参数签名；授权与会话围栏由 `app/terminals/connector/codex.py` 的 `_DaemonCarrier.start()`（`:144-162`）注入两个进程内受围栏回调完成——`worker_request=_BoundSubmissionPort(self).request`（`:71-92,130-136`，校验非跨 member 占用、限制参数为 `{"messageId"}`，经 `_verify()` 核实当前 launch 后用 `WorkerBinding` 信封调 `app.dispatch_worker_relay`，供 `HintPort` 使用）与 `report_request=self.report`（`:102-104,123-128`，经 `_verify()` 调 `edge.api.invoke_member_report` 落到 runtime `MemberCarrierReports`，供 `MemberTurnChannel` 使用）。跨 `runtime/ports` 结算与 pump 边界的业务值仅为 `TurnClientBinding`、`HarnessDelivery/HarnessResult`、message/report/delivery id、`SettleHint`、回合状态与 `SettleOutcome`。

pump 改由 app 组装：`create_member_carrier` 返回未挂 pump 的 carrier 及其 `TurnClientBinding`（`startup_timeout_seconds=None`），`_DaemonCarrier.start()` 从 `mobe.core.runtime.harness` 公共面构造 `SequentialTurnProcess`，经 `carrier.attach_pump(pump: StreamingHarnessProcess)` 单次注入后再 `carrier.start()`；未 attach 即 start 或重复 attach 立即抛 `RuntimeError`。停止与冲刷顺序保持 `carrier.py:397-419`。

## 7. 行为钉住与缺失测试

已有回归（均在 `origin/dev` 核实存在）：Codex `app_server/session/test_idle_recovery.py::test_idle_restart_then_first_turn_and_resume`；AGY `agy/test_acp_process.py::test_process_reconnects_after_mid_turn_crash_and_resumes_session` 与 `test_process_read_run_activity_delegates_to_client`；Pi `rpc/process/protocol/test_protocol.py::test_session_ref_is_stable_across_client_reconnects`、`delivery/test_delivery.py::test_mid_turn_crash_reconnects_and_retries_the_head_delivery` 及 `ownership/` 的 force-stopped 组；Claude `agent_sdk/test_agent_sdk_force_stop.py`。carrier 有 `carrier/headless/test_keep_recovery.py`、`carrier/test_codex_turn_report_relay.py`、`carrier/test_carrier_contract.py`、`carrier/test_carrier_boundaries.py`、`codex/test_codex_carrier_settlement.py`、`interactive/test_codex_carrier_replay.py` 及 `codex/whole_terminal/`。#2256 另含 `agent_sdk/dependency/` 测试集。

每片先在旧实现补齐并通过下列缺失测试，再做搬迁（旧实现若失败则单独报告，不在边界 PR 改行为）：
1. 共用 fake client 卡在 `__aenter__` 时调 `stop()`：必须命中 `_connecting_client`，确认先 `False` 后 `True`，不触发 `_ready`/`on_turn_started`，在既有停止预算内退出。
2. `bind_process` 先于连接线程；Claude `on_created` 见同一 process/pid，抛异常时经 `TurnClientCreationObserverError` 立即结算启动并原样穿透（不退避重试）；`on_turn_started`→挂起 `interrupt`→`drain_results` 完成回调次序不变。
3. Codex 在 `_client=None` 重连窗仍读同一 `thread_id`/`server_request_methods`；AGY 从 `_last_client` 恢复；Pi 持久 ref 仅一次 fresh fallback；Claude 构造时与每次重连均调用 `prepare_launch`。
4. #2256 合入后 dependency pending 时不调 binding/不建 client，ready 后才计时启动；未合入树不断言该项。
5. carrier 未 `attach_pump` 即 `start` 或重复 `attach_pump` 抛错；重启仅读同一 `carrier.sqlite3`，turn report 顺序、keep/defer/ack、`STATUS_UNKNOWN` 与 `stop()` drain 不变。
6. 改写直接读私有 `_client/_force_stop` 的旧测试为公共行为断言；独立构造 `HarnessLauncher` 的测试改接 `harness_ports` 公共组装辅助；H5 同步更新钉死旧路径的 `test_actor_engine_holding_gate.py`、`test_carrier_boundaries.py` 与 `resident_metadata`。每片跑全调用方、冷 import、结构门、模块边界 `--base-ref <40位SHA>`（`growth={}`）与 actor-turn-waits。

## 8. PR 切分、故障观测与回滚

| PR | 清行 | 主要产品文件范围 | 风险与先钉测试 |
|---|---|---|---|
| H1 | 6（M4 −1） | `runtime/ports/harness/streaming.py`（及 `ports` 导出）、`runtime/harness/{__init__.py,streaming/base.py,streaming/process.py,runtime/launcher.py}`、`app/composition/harness_ports.py`、`app/application/wiring/transport.py`、`edge/adapters/harness/codex/{client.py,__init__.py,interface/__init__.py}` | 中（首个组合闭环，留意 `transport.py`/`process.py` 千行上限）；第 7 节 1–3 的 Codex 项及 Codex 全套 |
| H2 | 3（−1） | `edge/adapters/harness/agy/{process.py,__init__.py,interface.py}`、`app/composition/harness_ports.py`、`launcher.py` | 低（`_connecting_client` 强停、`read_run_activity`）；第 7 节 1、3 的 AGY 项及 AGY 全套 |
| H3 | 8（−1） | `edge/adapters/harness/pi/{rpc_process.py,interface/__init__.py}`、`runtime/harness/__init__.py`、`app/composition/harness_ports.py`、`launcher.py` | 中（一次 fresh fallback、非 P2 `startup_timeout_seconds=None`）；Pi RPC/connections 全套 |
| H4 | 1、2（−2） | `edge/adapters/harness/claude/{runtime,interface}.py`、`edge/adapters/harness/agent_sdk/{__init__,interface}.py`、`runtime/ports/harness/streaming.py`、`app/composition/harness_ports.py`、`launcher.py`、`runtime/harness/__init__.py` | 中高（`prepare_launch` 双时机校验、`on_created` 原异常、#2256 `StartDependency`）；第 7 节 2–4 及 SDK/dependency 全套 |
| H5 | 5、7（−2） | `runtime/ports/harness/carrier.py`（及导出）、删 `runtime/harness/carrier/*`、新增 `edge/adapters/harness/codex/carrier_runtime/{__init__,store,relay,recovery,runtime}.py`、`codex/{carrier,settlement,interface/__init__}.py`、`app/terminals/connector/codex.py` | 高（durable journal 恢复与 `stop()` 冲刷次序）；第 7 节 5–6 及 carrier/interactive/member 全套 |

合入顺序为 H1、H2、H3、H4、H5；H4 的前提没满足时先不做，H5 仍排在最后。各片串行合入、每次仅改本片 adapter 与必要公共接线，并用 `check_module_boundaries.py --write-pruned-baseline --base-ref <完整SHA>` 生成账本（连带剪除 `launcher.py` 与各 adapter 对应的 `public-face-bypass` 行，严禁手改账本或新增任何规则身份/actor turn 等待）。

潜在故障、观测信号与回退：（1）连接中 `stop()` 漏停子进程→`stop()` 超时抛 `RuntimeError`、孤儿进程回收与 `liveness` 异常；（2）重连丢会话或双 mint channel→`worker.session_ref.lost`、`STALE_SESSION` 或会话意外新建；（3）Claude `on_created` 异常被吞入退避或重连漏验 drift→启动卡满超时后报 `worker.start.failed`；（4）carrier `attach_pump`/`stop()` 次序错乱致报告或结算丢失→`worker.carrier.error`、`worker.carrier.settlement.*`、`worker.carrier.recovery_summary` 及 actor host 关闭失败；（5）触碰 1000 行 / 7 文件上限或路径门测试→本地静态门直接阻断。上线观测还沿用 `worker.turn.*` 与 #2256 的 `daemon.agent_sdk.download_*`，严禁记录环境变量、凭据或消息正文。回退一律按单 PR 原子 `git revert`，不设双写或特性开关；H1–H4 无持久状态变化，H5 不改 SQLite schema，revert 后原路径直接续读同一 `carrier.sqlite3`。

## 9. 排除项与 t1rd 裁定

排除：其他 adapter 和 Python/DSH 路径、并发 turn 改造、actor host 重构、SDK/模型版本变化、provider 凭据存储、daemon/GUI 契约、carrier schema/结算规则、主动告警或自动重试、真实 staging 验收，以及地图第 4 行和其他 M4/M6。也不改 #2256 的产品语义。

t1rd 于 2026-12-24 裁定（不是负责人批准）：

1. **形态**：采用 A，runtime 持有进程，适配器只交出 `TurnClientBinding`。
2. **会话权威**：会话引用留在各适配器的 factory，不收进 runtime。
3. **carrier 归位**：四个实现整体归 Codex 适配器，`carrier.sqlite3` 与表结构不变。
4. **内部兼容面**：逐片删除进程包装类和 runtime 的惰性导出，不留转发。
5. **依赖顺序**：H4 在 #2256 合入之后做。

附加条件：

- **H4 另有一个前提**：负责人在问能否去掉 Claude Agent SDK 这一层，可能会做试验。结论出来前不开 H4，其余照排。
- **H1 做完先停**：报净增减行数和 `TurnClientBinding` 实际用到的字段；没有调用方用到的字段删掉，不为后面几片预留。第 4 节的字段表因此是上限，不是清单。净增明显超出估算时，先报再做 H2。
- **H5 单独一片、最后做**，并增加两条用例：旧版本写入的 `carrier.sqlite3` 由新版本接着恢复；回退后旧版本能续读。文件由真实旧代码写出。
- 补测试时暴露的旧失败（如 #2407 那一类）单独报告，不在边界 PR 里改行为。
- 不挤占稳定版相关工作的 CI 和测试机。

本文未做运行时、真实 harness 或持久化重放验证。
