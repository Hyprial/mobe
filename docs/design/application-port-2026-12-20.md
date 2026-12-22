# edge.api 的带类型 application port

#1357（父议题 #1324）· 2026-12-20 · [决策](../reference/decisions.md#d-application-port) · 前置设计：[core 边界清偿](core-boundary-burndown-2026-12-19.md)

## 1. 现状（dev `1e24975a49`）

`edge.api`（请求目录与 IPC 层）不导入 `core/app` 的实现，满足 M7。但它通过 `DaemonApplication` 的私有成员使用应用能力，没有类型契约。

对 `src/mobe/core/edge/api` 做 AST 扫描：接收方名为 `app`、`application`、`daemon_app`、`_app`，含 `getattr`/`hasattr` 的常量名。清单见 [盘点](../notes/core-boundary-2026-12-20/application-port-inventory.txt)，结果如下：

- 下划线属性 118 个名字、169 处，其中 19 个是实例属性（存储、客户端、标志），其余是方法。
- 字符串访问 25 个名字、36 处，分两类：
  - 私有名（`_inbox`、`_autoupdate`、`_ipc_org_fetch` 等）；
  - 以 `hasattr` 探测是否存在的公开名（`mobile_*`、`agents`、`onboarding_context`、`daemon_proxy`），即「可选能力」。
- 按请求目录领域分组：agent 23、message 16、adapter 15、conversations 10、mobile 10、org 7、routine 7、workflow 7，其余领域各 1–5 个；跨领域共用的有 `_routine_service`、`_agent_registry`、`_ipc_message_send` 等。

后果：

- edge 依赖一个具体类的私有成员，测试替身只能逐个补同名属性。#1399 的 CI 红即属此类：`SimpleNamespace` 替身缺新方法，经其他产品模块间接触达后报 AttributeError。
- 与 A8（稳定的运行时表面）冲突。
- Rust 移植 S1–S3 要替换应用层，必须先有一份可枚举、带类型的接口。

## 2. 端口放在哪里

按 [目标模块结构](module-structure-target-2026-12-03.md) 的依赖方向（第 68–70 行），`edge/api → domain → runtime/ports ← edge/adapters`，`core/app` 可依赖全部。三个候选：

| 候选 | 判断 |
|---|---|
| `core/runtime/ports/application` | 不采用。runtime ports 位于 domain 之下，只放 Provider/Harness/Storage/Transport 的端口与线路值。application 端口的签名要用 domain 类型（`RoutineSpec`、会话与成员类型等），放进去会出现 `runtime → domain`，与 `domain → runtime/ports` 方向相反。 |
| `core/app/ports`（app 拥有的入站端口） | 不采用。edge 导入 `core/app` 正是 M7 禁止的；`core/app` 目前没有独立的声明面（第 86 行），要放行就得改规则。 |
| **`core/edge/api/ports/`，由使用方拥有** | **采用。** edge.api 本来就可以导入 domain 公共面与 runtime ports；`core/app` 实现这些 Protocol，方向是 `core/app → edge.api` 公共面，原本就允许。不新增任何依赖边，也不改规则。 |

导入方向：

- `edge/api/ports/*` 只导入 domain、runtime ports、kernel 与 shared 的公共面，不导入 `core/app`、`edge/adapters`、`edge/services`。
- `edge/api` 的处理函数只按端口类型使用 `app`。
- `core/app` 的组合根经 `edge.api.interface` 取端口类型，对 `DaemonApplication` 做静态与运行时一致性检查（见第 4 节），不反向导入请求目录实现。

## 3. 端口形状

- **每个领域一个 Protocol**：`AgentPort`、`MessagePort`、`AdapterPort`、`ConversationsPort`、`MobilePort`、`OrgPort`、`RoutinePort`、`WorkflowPort`、`IdentityPort`、`NetworkPort`、`MaintenancePort`、`DaemonStatusPort`。
  - 只有一两个方法的领域并入语义最近的端口，不为每个目录单开一个。
  - 跨领域共用的能力归其所有者领域，例如 routine 服务归 `RoutinePort`，由需要它的目录同时依赖两个端口。
- **公开名字**：去掉前导下划线与 `ipc_` 前缀，按领域命名，例如 `_ipc_message_ack` 变成 `MessagePort.acknowledge_message`。
  - 不与处理函数同名：网络可达性门按短名解析调用，同名会让结果变模糊。
  - 与 `DaemonApplication` 已有公开成员重名时，由该领域的实现 PR 选名，并写进端口模块的文件头。
  - 改名用 LibCST 清单机械重放，含测试中的直接调用。
- **实例属性不直接暴露**：19 个实例属性（`_inbox`、`_lark_client`、`_autoupdate` 等）优先改成端口上的操作。必须交出对象时，返回类型是 domain 或 runtime ports 的公共类型，不交出 `core/app` 的具体类。
- **可选能力显式化**：以 `hasattr(app, "mobile_expose")` 探测的能力改为端口上带类型的可选成员，例如 `mobile: MobilePort | None`。edge 判断 `is None`，不再探测名字。
- **处理函数只声明最窄的端口**：参数注解写所用领域的端口；需要多个时注解为同时继承这些端口的组合 Protocol。不提供包含全部方法的「上帝端口」给处理函数用。

## 4. 实现与测试替身

- `DaemonApplication` 以公开方法实现端口（结构化子类型，不继承 Protocol）。
  - 原私有方法在改名 PR 中整体改名，不保留私有别名。
  - 组合根放一个模块级类型断言：`_check: AgentPort = cast_app`，形式由第一个实现 PR 选定，静态检查可见。
  - 另有一个测试按 `runtime_checkable` 逐端口断言 `DaemonApplication` 实例满足端口。
- **测试替身**：`tests/support/application_port/{messaging,node,pac}/<领域>.py` 为每个端口提供带类型的替身基类，未覆盖的方法抛 `NotImplementedError` 并写明方法名。
  - 端口新增方法时，替身基类在同一 PR 补上，各测试的替身不再各自补属性。
  - 改到某领域时，该领域的 `SimpleNamespace` app 替身迁到基类。

## 5. 门禁

新增 `scripts/ci/check_application_port.py` 与只减不增的账本 `scripts/ci/application-port-baseline.json`，与模块边界门同一套基点规则：完整 40 位 SHA，与基线分支比较，在同一 PR 里新增违规的同时新增账本行会失败。

在 `src/mobe/core/edge/api` 内，以下都算违规：

1. 对 app 接收方的下划线属性访问（`app._x`），含读、写与调用。
2. 以常量名对 app 接收方调用 `getattr`、`hasattr`、`setattr`、`delattr`，不论名字是否带下划线。
3. 以非常量名对 app 接收方做上述调用，或经 `vars(app)`、`app.__dict__`、`operator.attrgetter` 访问。这一类没有账本额度，直接失败。

app 接收方是以下两种之一：

- 注解为任一端口类型的参数或变量；
- 名为 `app`、`application`、`daemon_app`、`_app`，或作为 `self._app`、`self.app` 的属性。

规则：

- 名字表写在检查器里，扩充只能通过评审。
- 账本以「文件 + 访问名 + 访问方式」为身份、按次数登记。首版由检查器从 dev 生成，等于第 1 节盘点。
- 门禁先于任何迁移合入。检查器自测须覆盖上述每种形式的正例与反例。

## 6. 顺序与退出

| 步 | 内容 | 退出 |
|---|---|---|
| 0 | 本设计 | 合入 |
| 1 | 门禁、账本与检查器自测；不改产品代码 | 账本等于盘点，CI 通过 |
| 2…n | 每个领域一个 PR：定义端口、`DaemonApplication` 公开实现、edge 改用端口注解与公开名、替身基类、测试迁移；账本剪除该领域的行 | 该领域在账本中为 0 |
| 末 | 删除空账本，检查器改为零容忍 | 账本删除，门禁保持 |

- 从调用最少、最独立的领域开始（routine、workflow），以确定改名清单与替身形式；agent 与 message 放在后面。
- 可与 #1324 第 6 片并行，不改模块边界账本的行数。
- 须在 Rust 移植 S1 之前完成。

## 7. 与 A1–A8 的对应

- **A8**：端口就是可枚举、带类型的运行时表面，Rust 移植按端口逐个替换。
- **A7**：具体实现仍只在 `core/app` 选择；edge 只拿到端口，不认识 `DaemonApplication`。
- **A1**：跨模块只经公共面。端口经 `edge.api.interface` 导出，`core/app` 经该面取得。
- **A4**：端口不进 `runtime/ports`，因此不出现 runtime 依赖 domain。

不放宽任何规则：不新增模块边界例外，不改 M1–M7。

## 8. 风险

| 风险 | 处理 |
|---|---|
| 改名波及大量直接调用 `app._ipc_*` 的测试 | 用 LibCST 清单机械重放，PR 正文写 replay 声明；每份清单在 PR 之前由独立 critic 读过 |
| 结构化子类型的漏实现在运行时才暴露 | 组合根类型断言，加逐端口的 `runtime_checkable` 测试 |
| 门禁按接收方名字识别，换个变量名可绕过 | 端口注解是主要识别方式；名字表只收紧不放宽；非常量 `getattr` 一律失败 |
| 与其他线在同一目录文件上冲突 | 每个领域 PR 开工前查看触及同一目录的未合 PR，按顺序合入或变基，不并行撞车 |
