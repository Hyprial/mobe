# 迁移：旧交互会话子系统退役（S9，2026-12-09）

交互 agent（Claude Code、Codex、Pi 的交互终端）自 S5–S8 起由 daemon 以成员终端启动与监督。
S9 删除了此前由 harness 自己向 daemon 登记的旧交互会话子系统。负责人 2026-12-09 逐项批准，
设计见 [hc 终端后端实施计划 S9](../design/hc-terminal-backend-plan-2026-11-27.md)。
没有迁移代码（owner 原则：迁移只写成给 agent 的文档）；按下面的说明处理。

本文随 S9 各层更新：目前写入的是已并入的 A（旧 `session.*` 方法）、B（`session.turn.refresh`）、
C 与 E（冻结的启动方法与交互转无界面的就地切换）、D（CLI 前台启动器与 `agent.runtime-launch.*`）、
F（会话表）、G（Claude 交互的工具策略）、H（错误码、基线与契约文字）与 R29（本机 IPC 调用方分类）。

## 1. 升级前必须做的事

**升级前先让会话 agent 空闲/停止，否则未完成 effect 丢失。**

新版本的 daemon 打开 store 时删除 `interactive_sessions` 与 `pending_session_agent_effects`
两张表，表里尚未完成的会话 agent effect 一并丢弃，不导入、不重放（第 3 节）。在旧版本上：

1. 让每个交互会话 agent 结束当前 turn，进入空闲；
2. 能停止的就停止：由 `mobe agent start` 起的 agent 用旧版本的 `mobe agent stop <名>`
   （或 `mobe agent stop --all`）；自行登记的 harness 会话（Claude Channel、Pi 扩展）退出该 harness；
3. 停止向旧会话派发新工作，让旧 daemon 继续运行并处理剩余 effect。用 SQLite 命令行只读查询这个 home 的状态库：

   ```sh
   state_dir="${HARNESS_STATE_DIR:-${MOBE_HOME:-$HOME/.mobe}/state}"
   sqlite3 -readonly "$state_dir/lifecycle-operations.sqlite3" 'SELECT COUNT(*) FROM pending_session_agent_effects;'
   ```

   输出 `0` 表示该表已排空。若为正数，等待旧 daemon 处理后重查。查询报错时先核对旧 daemon 实际使用的状态目录；报错不能证明队列已排空。
4. 确认计数为 `0` 后停止旧 daemon，在升级前对同一库再执行一次只读查询。若此时仍有待处理行，先用旧版 daemon 排空它们。新版本在删表前发现待处理行会在该状态目录的 `logs/daemon.jsonl` 写一条 `warn`，事件 `desired_state.discarding_session_effects` 中的 `discardCount` 为即将丢弃的行数，`guide` 指向本文。

### 从更早版本升级：中间版本 0.5.5.5

旧版本中把「agent 注册表之前登记的交互会话」补建为 Agent 记录的升级桥
（`_import_legacy_session_agents`）随会话表一起删除。从 agent 注册表之前的版本升级，
须先升到中间版本 **0.5.5.5**，再升本版：

- 0.4.6 起的所有正式发布版本都带 agent 注册表与该升级桥；agent 注册表之前的只有 0.4.6
  之前的内部构建。
- 0.5.5.5 是首个使用 `mobe` 包名与命令的版本，按其[升级说明](../../CHANGELOG.md#0555---2026-12-05)
  建新 home（`~/.mobe` 或 `MOBE_HOME`）、`mobe init`、`mobe login`，在 0.5.5.5 上启动一次
  daemon 后再升本版。旧 home 里的交互会话不随之进入新 home，需要的 agent 在新 home 上重新创建。
- 已在 0.5.5.5 或之后版本上运行过的 home 直接升本版，只需做上面的 1–4 步。

## 2. 删除了什么

- **旧会话方法（A）**：`session.register`、`session.register_guarded`、`session.unregister`、
  `session.heartbeat`、`session.refresh`、`session.turn.started`、`session.turn.ended`
  连同其处理、租约、心跳与出生栅栏删除，不留垫片或别名。只由这些处理产生的键
  （如 `channelStale`、`harnessHandover`、`observationGap`、
  `turnCount`）不再出现；这些方法从未在
  `contract/daemon-request/openapi.json` 中。
- **`session.turn.refresh`（B）**：这一已发布在 `contract/daemon-request/openapi.json` 的方法
  删除，契约已重生。载体改用成员私有入口 `agent.member.turn.refresh`：参数多 `member`，不再有
  `channelLeaseToken`，只有该 launch 绑定的载体能调。GUI 生成客户端与契约 mock 只投影经 HTTP
  暴露的方法，该方法从未经 HTTP 暴露，两者没有变化。
- **载体只剩成员模式（A）**：Claude Channel 必须带 `--member` 与 `--member-relay`；Pi 扩展缺
  `MOBE_PI_MEMBER_CONFIG` 时在加载时拒绝；交互 Codex 载体只由 daemon 的成员终端创建。载体经
  成员私有上报入口（`agent.member.carrier.hello`、`agent.member.turn.*`）向 daemon 报告。
- **CLI 前台启动器（D）**：`mobe agent start claude|codex|pi` 早已发送 `agent.start`，由 daemon
  启动成员终端；CLI 内的三个前台启动器及其会话引用发布、前台等待与环境投影删除。
- **`agent.runtime-launch.{acquire,custody,release}`（D）**：删除。它们是
  `materialize_agent_secret_environment` 的唯一调用者，该函数一并删除；交互成员经授权读取
  agent 库，现行读取路径不核对写入事件与指纹，见 `KP-239`。
- **冻结的启动方法（C）**：`lifecycle.start`、`lifecycle.resume.preflight`、`agent.start.preflight`、
  `agent.resume.restore` 删除，不留别名；这些方法从未在 `contract/daemon-request/openapi.json` 中。
  受管启动只经 `agent.start`（`mobe agent start`），继续某次会话用 `--resume`；daemon 内部仍有一个
  启动漏斗，供 `agent.start`、routine 协调与成员交接共用，不经 wire 暴露。
- **交互转无界面的就地切换（E）**：`replaceInteractive` 只经 `lifecycle.start` 到达 daemon，随之删除
  切换分支、交互承载的 PID/出生栅栏与失败补偿；`agent.binding.replaced` 事件不再产生，
  它独有的 `INTERACTIVE_CARRIER_STOP_FAILED` 在 H 中删除。CLI 的 `--replace-interactive`
  早已以 `INVALID_ARGUMENT` 拒绝，不变。
- **会话表（F）**：`interactive_sessions`、`pending_session_agent_effects`、
  `InteractiveSession`、`desired_state/sessions.py`、SessionActor 包与升级桥
  `_import_legacy_session_agents`。
- **错误码、基线与契约文字（H）**：`INTERACTIVE_CARRIER_STOP_FAILED` 从错误码注册表删除
  （负责人 2026-12-09 批准删除已无产出点的错误码）；它从未出现在
  `contract/daemon-request/openapi.json` 或 GUI 生成客户端中。旧方法名单
  `legacy-method-baseline.json`、`registry-union.json` 与各棘轮基线已在 A–F 各层随删随减，
  H 核对后无需再改。`contract/identity/agent-addressing.md`、`contract/wire/mcp-channel-stale.md`
  与 `docs/reference/proto.md` 第 4 节改写为成员协议。
- **本机 IPC 调用方分类（R29）**：daemon 不再按 peer 进程或交互会话把本机 IPC 调用方分成 agent 与
  运维者。同一 OS 用户下进程号区分不了 agent 自己的 shell 与运维者，agent 的行为由 harness
  工具权限约束。依赖这一分类的本地拒绝删除：读 user agent cell、`agent.cell.update`、adapter
  注册/路由/授权/onboard/身份、`agent.harness-args.set|clear`、成员终端 attach 与删除预览。
  `agent.cell.get` 声明的 `USER_AGENT_IMMUTABLE` 与 `agent.cell.update` 声明的
  `CALLER_NOT_AUTHORIZED` 已无产出点，从这两个方法的契约中删除（错误码本身仍在注册表）。
  daemon worker 仍只能经 `worker.channel.request` 信封调用其固定的 15 个方法；带 `actor` 或
  `sessionRef` 的请求、`local-bootstrap` 与 `local-gui` 面的限制不变。模型密钥相关的三处同类拒绝
  随模型网关改造另行删除（见 KP-130）。

## 3. 新的调用与输出会怎样

| 调用或输出 | 结果 |
|---|---|
| 上面 7 个 `session.*` 方法、`session.turn.refresh`、`agent.runtime-launch.{acquire,custody,release}`、`lifecycle.start`、`lifecycle.resume.preflight`、`agent.start.preflight`、`agent.resume.restore` | `METHOD_NOT_FOUND`（unknown daemon method） |
| `mobe agent start … --replace-interactive` | `INVALID_ARGUMENT`（CLI 早已拒绝，不变） |
| `agent.start` 遇模型网关拒绝准入 | `SERVICE_UNAVAILABLE`（`reason: gateway-unavailable`）或 `TARGET_NOT_FOUND`（`reason: model-not-found`），`phase: admission`；此前 `agent.start` 报 `DAEMON_ERROR`，只有已删的 `lifecycle.start` 返回这两个码 |
| 升级前启动、仍在运行的旧 Claude Channel 连上新 daemon | 心跳与登记都得到 `METHOD_NOT_FOUND`；它不再代表该 agent。成员经 `mobe agent start <harness> --name <名>` 重新起（E2E-010 钉住） |
| 版本与 daemon 不一致的载体（如升级后仍在运行的 Claude 成员） | `agent.member.carrier.hello` 应答 `ready: false`；turn 上报得到 `STALE_SESSION`，Claude Channel 的工具调用得到 `MCP_CHANNEL_STALE`。重启该成员即恢复 |
| `mobe doctor` 的 `mcp-channel-generation` 检查 | 仍在，但读取恒为 `[]` 的 `interactiveSessions`，不再报告任何内容（成员视图里的失配原因见 KP-307，发版后排期） |
| 本机 shell 里的进程（包括 agent 自己的 shell）调用 `agent.cell.get` / `agent.cell.update`、adapter 管理或 `agent.harness-args.set|clear`（R29） | 按运维者处理，不再以 `CALLER_NOT_AUTHORIZED` 或 `USER_AGENT_IMMUTABLE` 拒绝；daemon worker 经信封调用仍为 `METHOD_NOT_FOUND` |
| 成员重新启动后，旧 launch 留下的会话引用 | `SESSION_SUPERSEDED`，旧载体就此停止重试；从未签发过的引用仍为 `STALE_SESSION`，未重新启动的停止成员的引用仍为 `STALE_SESSION` |
| `mobe ps --json` 的 `interactiveSessions` | 键、位置、类型不变，恒为 `[]` |
| `ps` 的 `daemon.ipcStats.sessionActor`、`sessionPersistenceIo` | 键不变，恒为零值；desired-state IO 的其余通道计入 `ipcStats.runtime` |
| daemon 恢复摘要的 `missing_interactive` | 字段名不变，恒为空 |
| desired-state 文档的 `interactiveSessions` | 读取时仍须为数组，元素忽略；写入为空数组 |
| Claude 交互成员的 `PERMISSION_SET` 能力（G） | 由「不支持」改为「降级：经启动参数」。cell 策略写进 TUI 启动设置的 `permissions.allow/deny`：没有确认握手；`allow` 表示 TUI 不再询问，不是上限；策略变化要重启 TUI。Pi、Codex 交互仍不支持；无界面 Claude 仍经 Agent SDK 原生支持 |

已发布的错误码删除一个：`INTERACTIVE_CARRIER_STOP_FAILED`（H），没有新增。R29 只从
`agent.cell.get` 与 `agent.cell.update` 的声明中去掉已无产出点的两个码。

## 4. 已存数据

- 打开 store 时两张旧表被删除（`drop_retired_session_tables`），其中的会话行与未完成的
  会话 agent effect 不迁移、不导出；Agent 注册表、inbox 与成员启动记录不受影响。
- `KP-238`（升级后残留会话行使 `mobe agent config rebind` 返回
  `AGENT_CONFIG_REBIND_NOT_QUIESCENT`）随表删除关闭；E2E-010 在不做旧版 `session.unregister`
  规避的前提下通过。
- 生命周期日志中带非空 session 规格的旧操作行以 `LEGACY_OPERATION_UNSUPPORTED` 失败关闭；
  不带的照常执行。

## 5. 替代

| 以前 | 现在 |
|---|---|
| harness 启动后自己 `session.register` / `heartbeat` | daemon 以成员终端启动交互 agent：`mobe agent start <harness> --name <名>`；继续某次会话用 `--resume <sessionRef>` |
| 载体 `session.turn.*` 上报 turn 边界与当前 turn（`session.turn.refresh`） | 成员私有上报入口 `agent.member.turn.*`（见 `contract/daemon-lifecycle/interactive-turn-refresh.md`） |
| 从 `ps` 的 `interactiveSessions` 看交互 agent | `mobe agent list` |
| 直接调用 `lifecycle.start`（含 `sessionRef`）或先 `lifecycle.resume.preflight` | `agent.start`（`mobe agent start <harness> --name <名> [--resume <sessionRef>]`），一次请求内完成创建、校验与启动 |
| 交互转无界面：`--resume <sid> --replace-interactive` | 先 `mobe agent stop <名>`，再 `mobe agent start <harness> --name <名> --headless --resume <sid> --cwd <原 cwd>`；无界面转交互同理 |
| 交互启动由 CLI 注入 agent 库的全部 secret | 交互成员经授权读取 agent 库；交互启动不接受 grant 与注入 key（`INTERACTIVE_KEY_CONNECTION_UNSUPPORTED`） |
