# 架构边界与依赖规则

- 日期：2026-12-03
- 状态：目标架构决议；具体实现以源码、契约和测试证据为准
- 范围：概念架构、模块依赖方向、运行时边界与可自动检查的约束

## 1. 目标

架构图应表达系统的稳定概念、职责边界和允许的依赖方向，而不是把当前代码目录、语言、运行库或第三方组件平铺成架构层。模块内部复杂度由 Deep Module 封装；外部只看到稳定、最小且有语义的接口。

核心原则：

1. **Actor 是计算模型，不是领域边界。** Virtual Actor Model 描述逻辑身份、消息交互和按需承载；它不要求每个领域对象都暴露 Actor Engine 类型，也不把 Engine 的线程、mailbox、监督器或 Rust ABI 变成领域 API。
2. **Cell 是自治主体。** Cell 表达身份、生命周期、成员与可公开能力。Agent、User、Org 是领域类型；其运行实例、执行环境和物理位置不是 Cell 身份本身。
3. **PAC 是协作模型。** PAC Graph 表达任务、依赖、触发、等待和结果证据；PAC 可通过 Cell 的公开地址和 Message 契约委派工作，但不读取或修改 Cell 内部实现。
4. **Graph 是数据抽象，不是单一全局数据库。** Cell 结构、PAC 任务图和其他领域图分别由其领域权威定义、持久化与解释；共享的是稳定引用、版本和必要的 Schema/查询能力。
5. **依赖指向契约。** 领域模块依赖 Runtime 暴露的能力接口；具体 Provider、Harness、传输或存储实现位于接口之后，按端口实现或适配。

## 2. 三种架构视图

### 2.1 概念架构

概念视图回答“系统由什么构成、各自负责什么”。对应 [概念架构图](../assets/brand/architecture.svg)。

- Clients：CLI、GUI、MCP/SDK 与外部 Adapter。
- System API：Daemon Request 等统一访问契约。
- Domain Model：Cell、PAC、Message、Service，以及各自领域 Graph。
- Runtime Contracts：Agent Runtime、Harness Runtime、Provider Port、Storage/Transport 等稳定能力边界。Cell 不另设 Runtime 层：Cell 的规则与持久化属于领域，承载、激活与迁移由 Actor Engine 提供（2026-12-03 裁决，见[目标模块结构](module-structure-target-2026-12-03.md)）。
- Hidden Implementations：Actor Engine、Harness 适配器、Magpie 适配器、SQLite、Zenoh 与 OS 资源。它们不是领域层级，也不应出现在 Cell 的直接依赖图中。

### 2.2 模块依赖视图

模块依赖视图回答“谁可以依赖谁”。依赖方向由上层业务向稳定契约，再由契约适配到实现：

```text
Clients
  └── System API
        └── Domain Services
              ├── Cell ─────────┐
              ├── PAC ──────────┼──> Runtime Contracts
              └── Message ──────┘          ▲
                                           │ implements
                                  Adapters / Infrastructure
```

约束：

- Cell 只能依赖 Cell 自身领域模块和公开 Runtime 契约；不得 import Magpie、具体 Harness SDK、Harness 实现、Rust Engine/ABI 或其内部目录。Agent Cell 的模型调用路径必须是 Cell → Agent Runtime → Provider Port，不允许 Cell 绕过 Agent Runtime 直接访问 Provider Port 的具体实现。
- Harness Runtime 通过稳定的 Harness Port 接入具体 Harness；Cell 不直接构造、启动或控制某个 Harness 实现。
- Agent Runtime 向 Agent Cell 暴露模型能力；Agent Runtime 内部依赖稳定的 Provider Port，由 Provider Adapter 实现。Magpie 是 Provider Adapter/网关的一种具体实现：只有该适配器及 Provider Management 边界直接接触 Magpie 管理 API；Cell 和 PAC 均不感知 Magpie。
- Provider Management（登录、账号、Key、模型目录管理）属于 Provider Adapter/管理边界；模型选择和成员配置属于 mobe 的领域服务。两者通过契约交互。
- PAC 通过 Cell Address、Message 和 Runtime 契约委派任务；不得 import Cell 的实现模块或直接访问 Cell 私有存储。
- Domain Graph 的读写经各自领域权威；禁止为了“统一 Graph”而绕过领域边界直接访问其他领域数据库。
- 依赖注入和具体实现选择放在 composition root；不得让业务模块通过全局单例或隐式 import 发现具体实现。

### 2.3 运行时视图

运行时视图回答“请求如何穿过系统”。它应展示调用链与生命周期，而不是实现语言：

1. CLI/GUI/Adapter 经 System API 提交有身份上下文的请求。
2. 对应领域服务校验规则并提交领域事实。
3. 领域服务调用稳定 Runtime Port，或经 Message/PAC 契约与其他 Cell 协作。
4. Runtime 选择当前 Host 上的执行、模型、存储和网络适配器。
5. 结果、事件或可恢复回执返回领域权威；调用方据此推进业务状态。

Cell 的逻辑身份不等于某个进程、Harness 或 Host。Runtime 可以重建或迁移承载，但不得改变 Cell 的领域身份和授权语义。

**Harness 与 Agent Cell 的位置（当前设计）。** 当前设计与实现中，Agent Cell 所使用的 Harness 与该 Cell 位于同一台 Host：第 4 步的执行适配器只在当前 Host 上选择，Harness Adapter 在本机启动进程，读取本机工作区与凭据。按本文的边界，Cell 只经 Harness Port 使用 Harness，因此理论上允许由多台机器上的 Harness 共同组成一个 Agent Cell。但当前设计还有缺口（工作区位置、凭据位置、跨网络的回合生命周期、跨账号授权），是否补齐待产品决策，见 #1237。在决策之前，同机是前提，不是可选项。

## 3. 关键依赖关系：Model Provider 与 Harness

正确的抽象关系：

```text
Agent Cell (Domain)
       │ uses
       ▼
Agent Runtime ───────────────────────────┐
       │ uses                            │ uses
       ▼                                 ▼
Model Provider Port               Harness Runtime
       ▲                                 │ uses
       │ implements                      ▼
Provider Adapter (e.g. Magpie)    Harness Port
       │                                 ▲
       ▼                                 │ implements
Upstream Model Providers          Harness Adapters (Claude Code / Codex / Pi / ...)
```

Cell 不直接指向 Model Provider Port 或 Harness Port；两条路径都经 Agent Runtime。

因此：

- Cell 只通过 Agent Runtime 使用“模型能力”，不直接依赖 Provider Port 的实现；Agent Runtime 再通过 Provider Port 调用当前 Provider Adapter。Cell 不知道 Magpie 的包名、HTTP API、配置文件或进程管理方式。
- Agent Runtime 负责解析 Agent 的模型绑定、选择 Provider Adapter，并通过 Harness Runtime 管理执行能力生命周期和错误语义。Harness Runtime 通过 Harness Port 接入具体 Harness Adapter。
- Magpie 可以在 Provider Adapter 边界后被替换或升级，而不要求修改 Cell 领域代码。按照已批准的 Provider/Magpie 设计，Magpie 是目标部署中的必需网关依赖；“可替换”描述的是架构依赖方向，不代表当前设计支持无 Magpie 的模型执行。
- 具体 Harness 可替换；Harness 特有协议与 SDK 限定在 Adapter 内。
- 换 harness 或模型之后能不能接着原来的对话，由 Harness Runtime 和各 Harness Adapter 判断并给出原因。teleport、GUI、CLI 都不自己判断，只显示结果。负责人 2026-12-24：「teleport 设计批准，你做的对，换 harness/model 后能不能继续对话，这是 harness 模块该管的事情，teleport 只管迁移」。本条部分未实现，由 #2713 跟踪。
- 如果实现需要 Cell 直接依赖某个 Adapter，先检查是否缺少 Runtime Port，或 Port 是否泄漏了实现细节。

### 3.1 Agent 搬迁（teleport）

本节部分未实现：现在的 `teleport`、`transfer` 还不符合，差距与分步见 [teleport 改造](agent-teleport-rebuild-2026-12-24.md) 第 6、7 节。

搬迁是同一个 Cell 换一台 Host，单位是 Cell 和它的全部成员：

| 层 | 搬迁时 |
| --- | --- |
| Host：harness 程序、模型账号登录、网关地址、终端和进程、设备身份 | 不搬，用目标设备自己的 |
| Cell：身份、成员、参数、授权、对话、例行任务、密钥、工作区 | 身份不变，只改在哪台 Host |
| Harness：每个成员自己的会话、记忆、设置 | 跟着成员走，由该 harness 的 Adapter 导出和落地 |
| Model：逻辑模型 ID | 只带 ID，由目标设备的 Agent Runtime 经 Provider Port 重新解析 |

- 每一层实现 `core/runtime/ports` 里的同一个搬迁端口。`core/engine/teleport` 只负责顺序、操作记录和失败处理，不知道是哪一层、哪个 harness。
- harness 的数据按成员和 harness 存放，与模型和本机绑定无关。
- 加密分块和收发在 `core/edge/adapters/teleport`；实现由 `core/app/composition` 装配。
- 任何时刻最多一台 Host 持有这个 Cell。

## 4. CI 可执行的架构约束

架构图不仅是说明材料，也应成为可验证的依赖政策。建议将下列规则纳入 architecture CI，采用“新增违规不得增加”的 ratchet 方式，再逐步清理历史债务。

| 规则 | 静态检查目标 | 失败条件 |
| --- | --- | --- |
| A1 Domain → Contract | Cell/PAC/Message 只依赖公开接口包 | import 其他领域的 impl/private 模块 |
| A2 No Provider Leakage | Cell/PAC 不依赖 Magpie 或 Provider SDK；Agent Cell 只依赖 Agent Runtime | 领域目录出现 Magpie/Provider 实现 import，或 Agent Cell 绕过 Agent Runtime |
| A3 No Harness Leakage | Cell/PAC 不依赖 Claude/Codex/Pi 等具体 Harness SDK | 领域目录直接 import Harness 实现或 SDK |
| A4 Port Implementation | Provider/Harness 实现只依赖其 Port 与允许的基础设施 | Adapter 反向 import Cell/PAC 实现 |
| A5 PAC Isolation | PAC 只通过 Cell Address/Message/公开能力协作 | PAC 直接访问 Cell 私有状态、私有存储或实现模块 |
| A6 Graph Ownership | 领域 Graph 只由对应领域权威读写 | 跨域绕过接口直接访问数据库/表/文件 |
| A7 Composition Root | 具体实现选择集中在 composition root | 领域模块隐式实例化或全局发现实现 |
| A8 Stable Runtime Surface | 对外 API（Daemon Request 契约）不泄漏 Rust ABI、Engine、mailbox、线程或第三方类型，也不暴露 Harness/Provider 的实现细节：原生目录与文件路径、启动环境变量、凭据位置，以及以具体 Harness 或 Provider 命名的错误码；Harness 相关失败用中性错误码加 `harness` 字段表达 | 领域契约出现实现专属类型；契约 schema 或错误码出现上述实现细节 |
| A9 Teleport Isolation | `core/engine/teleport` 只依赖 kernel 和 Runtime 端口 | 出现具体 harness 的名字，或 import `edge/adapters`、`core/app`、`core/domain`；重新建立 `core/engine/transfer` |
| A10 GUI | GUI 经页面契约访问 daemon，网页宿主只减不增 | 新增 Web 框架导入、应用或路由登记，或 `mobe.core` 新增对 `mobe.gui` 的依赖 |

检查应以 Python AST/import graph、包边界规则和必要的文本/配置扫描实现；文本扫描只作补充，不能替代语义 import 检查。每条规则应有允许列表、反例测试和明确的例外到期条件。对现存违规先建立基线，不应把历史债务误报为本次新增回归。

### A10 GUI 与 daemon 的依赖方向

GUI 通过 daemon 的页面契约发起操作。daemon 核对身份、阶段、方法和结果，客户端只处理展示与传输。原生桥连接本机 IPC 或复用已配对通道。禁止再建 HTTP 转发层，也禁止 `mobe.core` 依赖 `mobe.gui`。升级流程现有的 GUI 启动与终止引用在切换时一起移出。组织文件共享网页独立运行，正常的出站 HTTP 客户端仍可用。

`scripts/ci/check_module_boundaries.py --base-ref <完整提交 SHA>` 以 CI 事件的基线为上限。对 `src/mobe` 的 Python 源码和类型存根按路径分别比较以下各项的出现次数。

- FastAPI、Starlette、Uvicorn 的导入目标，细到导入的成员。
- 应用、路由器和路由的构造与登记，包括装饰器、显式注册、挂载和 WebSocket。
- `mobe.core` 到 `mobe.gui` 的导入，含相对导入和扫描器能静态解析的动态导入。

新增、改挂另一条路径、复制到另一个模块都会报 A10。删除项不会为别处腾出额度。每次合入后，下一次比较自动采用缩小的基线。检查不执行产品代码，反射或运行时生成的路由仍需人工评审。现有例外到[桌面切换](desktop-direct-2026-12-24.md)为止。切换后保留零基线检查。

## 5. 图示与实现细节的取舍

**应该出现在概念架构图中：**

- Actor / Virtual Actor Model、Cell、Graph、PAC、Message。
- System API、CLI、GUI、Daemon 等系统入口。
- Agent Runtime、Harness Runtime、Provider Port 等稳定系统能力边界。
- 领域之间通过何种公开契约协作，以及依赖方向。

**默认隐藏在 Deep Module 中：**

- Rust crate、PyO3/ABI、Tokio、线程、mailbox、scheduler、supervision 的具体实现。
- Magpie 的部署方式、内部 API、凭证库和路由实现。
- Claude Code、Codex、Pi 等 Harness 的 SDK 与协议细节。
- SQLite 表、文件布局、Zenoh session、Tailcat sidecar 等具体基础设施实现。

当需要讨论某一项实现、部署或故障恢复时，再用独立的模块设计图或运行时序图展开；不要将这些细节塞回概念架构图。

## 6. 证据状态

本文定义目标边界和 CI 规则，不声称所有当前实现已经符合这些规则。实现状态必须由对应源码、测试、架构检查和运行证据单独确认。尤其 Provider/Magpie 目标关系应以 Provider Port 契约和对应实现审计为准，不能仅凭架构图推断已完成迁移。

## 7. 相关设计记录

- [原始架构设计记录](design.md)
- [目标模块结构与迁移](module-structure-target-2026-12-03.md)
- [Actor 资源与 Runtime 目标设计](actor-rustify-target-architecture-2026-10-24.md)
- [Provider / Magpie 目标设计（PR #97 固定提交）](https://github.com/Hyprial/mobe/blob/de958a94ce92b86db5fd1d3bf64a8e1c271b9933/docs/design/provider-magpie-2026-11-27.md)
