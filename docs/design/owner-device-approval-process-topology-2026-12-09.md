# owner 设备审批与投递重试的本机运维者判定：从 identity binding 改为本 home 受管进程拓扑

当前状态：已由 #511 实现；本机拓扑判定被 [d-agent-acts-as-user](../reference/decisions.md#d-agent-acts-as-user) 取代，只按来源区分，由 #1637 移除

2026-12-09 · 已裁定（协调者 2026-12-09，#511 语义冲突 1 的两次裁定；#511 architecture review 后补本决议）· 负责人：hc 终端后端线（hc-terminal-backend）

本文记录一条安全相关的判定规则为什么改、改成什么、防什么不防什么。术语见 [GLOSSARY](../../GLOSSARY.md) 的「本机运维者判定」「私有 core」「connector」「成员终端」。错误码与文案的后续修正见 [KP-308](../reference/known-problems.md)。

## 1. 范围

daemon 有两类本机请求只接受运维者本人发起，不接受受管 agent 发起：

- 成员投递恢复：投递重试，以及 `memberDeliveries` 的投影（`src/mobe/core/app/application/messaging/inbox_surface/recovery.py`）。
- owner 设备审批：`user.device.approve` 等设备成员关系操作（`src/mobe/core/app/application/wiring/services.py` 的 `_admit_owner_device`）。批准一台设备，就是让它获得 owner 的接收身份，所以这是本文最在意的资产。

两者共用 `src/mobe/core/edge/api/ipc/router.py` 的 `_is_local_operator`。成员终端 attach 的自环保护（`core/app/terminals/members.py` 的 `_check_operator_peer`）只用 connector 判定，不在本文范围。

## 2. 决议

`_is_local_operator` 按下列顺序检查。任一步命中即返回 `False`。设备审批和投递重试据此返回 `CALLER_NOT_AUTHORIZED`。读取 inbox 时，请求仍可成功，响应中省略 `memberDeliveries`。

1. origin 不是 `ipc`，或请求带 `actor`、`sessionRef`、`onBehalfOf`。
2. 读不到 IPC peer 的 pid，或 pid ≤ 1。
3. connector 认定该 peer 属于它持有的成员终端（`owns_peer`）；connector 报错也拒绝。
4. 私有 core 规则：peer 的父链经过本 home 私有 core 报告的进程。实现是 `core/app/terminals/topology.py` 的 `private_core_hosts_peer`：
   - 进程集合取自私有 core 的 `server.status`，即 `pid` 与 `holders[].pid`，每个都带 birth identity 校验，防 pid 复用。
   - 是否被 connector 收养不影响判定。
   - 只看 `hc_core_socket_path(<home>)`，不看 `HC_SOCKET`，所以运维者自己的 hc core 不参与。
   - fail closed：socket 存在而状态读不到、core server 的 pid 认不出、父链 64 步内走不完，都判为受管。
5. 父链经过 daemon 自身，或父链读不到、走不完。

父链走到 pid ≤ 1 而以上都未命中时放行。

**分层**（#511 architecture review 后）：第 4 步由 router 通过端口 `_private_core_hosts_peer` 读取。这个端口由组合根 `DaemonApplication` 在类上绑定为 `terminals.private_core_hosts_peer`。router 不为此 import `core.app`；端口未绑定时第 4 步视为命中，直接拒绝。

### 2.1 Windows 桌面引导期的 daemon 代理（2026-12-15，#900）

首次登录可能需要代理。Windows 的桌面 Shell 启动后，它的父进程可能已经退出。若要求继续追溯到 pid ≤ 1，正常 GUI 也会被拒绝。仅在引导期的 `daemon.proxy.get`、`daemon.proxy.set`、`daemon.proxy.test` 三个请求上，按下列条件识别桌面进程链。

1. 连接通过本机命名管道的访问控制。服务端从已连接的管道取得客户端 pid，单独存放，不填充通用 IPC 的 peer pid。请求参数不能声明进程身份或指定父链终点。
2. 以正在运行的 daemon 的进程映像为基准。客户端和直接父进程必须都运行同一安装目录的 `runtime/python.exe`，再上一级必须是该目录的 `mobe-desktop.exe`。逐级验证存活和创建时间。只匹配文件名、同一用户或来自桌面均不足以放行。
3. 仍执行第 2 节的来源、受管进程、私有 core 和 daemon 自身检查。仅第 5 步的祖先遍历可在到达本桌面 Shell 的实际进程时结束。进程号由系统的 Shell 窗口取得。到达前遇到断链、循环、进程号复用或不可读状态一律拒绝。私有 core 检查不采用这个终点，无法确认时仍拒绝。

这条规则限定了受支持的桌面启动路径。它不能证明用户亲自点击，也不能防御同一用户替换整个安装包。GUI 会话、同源和 CSRF 校验继续生效。未登录配置只影响当前 home 的 daemon 出站设置，自动模式读取系统代理，保存时不写系统配置。设备审批、投递重试、已登录服务和其他平台沿用原判定。

## 3. 为什么不再用 identity binding

dev 上设备审批（user-cell 线 `ad530e4ab`）原来的判定由两部分组成：

- `_identity_binding_operator`：worker 信封与带会话身份的请求算 agent。
- `_interactive_identity_binding_peer`：peer 的 pid 与 birth identity 若匹配一条持久化的交互会话（desired state 的 `interactive_sessions`），算 agent。

在本分支上这条路走不通，原因有三：

1. **R29 删除了按 identity binding 区分 agent 与运维者的本机拒绝。** 本机 IPC 的原则改为不区分 agent 与运维者，只保留按进程拓扑的保护。
2. **S9 F 层删除了 `interactive_sessions` 表。** `_interactive_identity_binding_peer` 没有可匹配的行，已恒为 `False`。旧判定剩下的只有 connector 检查和 daemon 祖先检查。
3. **hc 成员本来就不在那张表里。** 成员终端由私有 core 的 holder 创建，不是 daemon 的子进程。实测（Linux，hc 0.1.22，隔离 home）中成员程序的父链是 holder → `systemd --user`，不经过 daemon。daemon 能知道的成员进程只有 connector 收养的那些。

identity binding 无法扩展到下面三种情形，因为 daemon 没有任何把这些进程绑定到身份的记录：

- **B connector 为空**：例如 daemon 重启后还没有接管终端。
- **C 没有 connector**：例如 connector 尚未装配，或已在停机中拆掉。
- **D 私有 core 中有未被收养的终端**。

这三种情形下，只有私有 core 自己报告的 server/holder 进程能把成员认出来。只用 connector 判定时，同一实测里 B、C、D 三种都被放行，所以加了第 4 步。

## 4. 威胁模型

**防的对象**：本 home 私有 core 托管的成员终端，以及其中由模型输出或外部输入驱动的进程（shell、工具、子进程）。它们与运维者同一 uid，能访问同一个 daemon IPC socket，可能被提示注入诱导去批准设备或触发重复投递。

**防住的**：从受管成员终端内部（含未收养的终端、daemon 刚重启尚未接管时）以及从 daemon 的子进程发起的设备审批与投递重试。

**不防的**（按 R29 接受的残余风险）：

- 在私有 core 之外运行的 agent，与运维者不可区分，会被放行。例如运维者在自己的 hc 里起的 agent，或普通 shell 里的 agent。
- 父链只反映检查当时的托管关系。拓扑判定无法证明同 uid 调用方的身份，也无法隔离该 uid 对 home 的文件访问。KP-308 跟踪拒绝码 `CALLER_NOT_AUTHORIZED` 与这项保护实际语义的差异。

**fail closed 的代价**：私有 core 已停止但 socket 残留时，设备审批与投递重试都会被拒，直到 daemon 重新起私有 core 或 socket 被清理（KP-308「影响」）。这是有意的取舍：宁可让运维者重试，也不在读不到托管关系时放行。

## 5. 与私有 core 祖先规则的关系

第 4 步就是私有 core 祖先规则。它与第 3 步、第 5 步各管一段：

| 规则 | 覆盖 | 依赖 |
|---|---|---|
| connector 持有（第 3 步） | 已收养的成员终端（A） | connector 已装配且已收养 |
| 私有 core 祖先（第 4 步） | 私有 core 托管的全部进程，含 B、C、D | 私有 core 的 `server.status` 与 birth identity |
| daemon 祖先（第 5 步） | daemon 自己的子孙进程 | 无 |

第 4 步只认本 home 的私有 core，与「私有 core 与用户日常使用的 hc core 互不可见」（GLOSSARY）一致。运维者自己的 hc core 托管的进程照常放行，见 E2。

## 6. 测试对应

用例在 `tests/daemon/cells/user/devices/test_operator_topology.py`。进程树是真实的，且脱离 pytest 进程，所以 daemon 祖先检查不会让用例意外通过或失败；只有 core 的状态应答来自 fake hc server。每个用例同时断言投递重试与设备审批两道门。

| 情形 | 期望 | 用例 |
|---|---|---|
| A 已登记成员（connector 持有） | 拒绝 | `test_agent_hosted_by_the_private_core_is_refused[registered]` |
| B connector 为空 | 拒绝 | `…[connector-empty]` |
| C 没有 connector | 拒绝 | `…[no-connector]` |
| D 私有 core 中未收养的终端 | 拒绝 | `…[unadopted]` |
| E hc 之外的运维者 | 放行 | `test_operator_outside_this_homes_private_core_is_admitted[outside-hc]` |
| E2 运维者自己的 hc core（`HC_SOCKET` 指向它） | 放行 | `…[own-hc-core]` |
| 私有 core 状态读不到 / socket 残留 | 拒绝 | `test_unreadable_private_core_status_fails_closed` |
| 私有 core 停止且 socket 已清理 | 放行 | 同上，最后一个断言 |
| 端口未绑定 | 拒绝 | `test_unbound_topology_port_fails_closed` |
| 组合根绑定端口，router 不 import `core.app.interface`/`core.app.terminals` | — | `test_the_application_binds_the_topology_port_the_router_reads` |

去掉第 4 步时，前七个用例为 4 failed、3 passed（B、C、D 与 fail closed 四例红）；加上后全绿。同一组 A–E、E2 加私有 core 停止后的运维者，已在真实私有 core 上实测符合期望（KP-308「依据」）。

## 7. 影响与后续

- user-cell 线的设备审批（`ad530e4ab`）的判定从 identity binding 改为本文规则。hc 托管的成员即使未被收养，也不能批准设备。
- 错误码与文案：发版后按 KP-308 改为如实的码，并同步 `contract/`。本文不改契约。
- 成员终端 attach 是否也采用第 4 步，不在本文决定。
