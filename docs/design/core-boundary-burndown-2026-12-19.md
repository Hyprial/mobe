# core 边界清偿：切片顺序、Rust 端口理由与退出条件

当前状态：部分实现（#1370、#1397、#1405 等切片 PR；未实现：第 3 节各片的账本退出计数尚未全部达到，以实时扫描为准）

#1324 · 设计子议题 #1331 · 2026-12-19 · [决策](../reference/decisions.md#d-core-boundary-order)

[目标模块结构](module-structure-target-2026-12-03.md#4-依赖规则) 定下了 M1–M7。#163 只做了机械搬迁，留下的违规记在 `scripts/ci/module-boundary-baseline.json`。门禁只拦增长，不推动减少。本设计排定清偿顺序，并给每个切片写明账本退出计数。M1（交互端）另由 #431 跟踪，不在本设计内。

## 1. 现状（dev `5a67ab097b`）

计数取自 `check_module_boundaries.py --base-ref 5a67ab097bec6c9ed0511adbb5ffd35a9fb66963 --output <file>` 的实时扫描，与账本一致（growth `{}`）。

| 规则 | 身份数 | 其中字面导入 | 主要来源 |
|---|---|---|---|
| M2 domain 引用 edge、app 或 runtime 实现 | 143 | 91 | `domain.cells` 80、`domain.pac` 36、`domain.messaging` 27 |
| M7 具体实现不在 `core/app` 选择 | 133 | 76 | `domain.pac` 36、`edge.api` 26、`domain.messaging` 20、`runtime.harness` 20 |
| M4 adapters 引用 domain 或 runtime 实现 | 98 | 52 | 全部在 `edge.adapters`，`harness` 50 |
| M3 runtime 引用 domain 实现 | 30 | 17 | `runtime.harness` 24、`runtime.agent` 6 |
| M6 storage 解释领域数据 | 8 | 0 | `edge.adapters.storage` |
| M5 pac 进入 cells 实现 | 4 | 0 | `domain.pac` |
| `reverse-domain` | 6 | — | `kernel.impl.sealed_envelope` → cells 的 user_key 加密类型 |
| `public-face-bypass` | 3,666（3,716 次） | — | 四个遗留转发器 1,348 |

两点读法：

- **M 规则的身份是（规则、来源模块、被禁止的圈）。** 来源模块经任一导入路径（含导入时闭包）到达该圈都算同一身份；只有所有路径都断开，这一行才会消失。`public-face-bypass` 按导入 selector 计身份。本文的数字一律是账本行数（身份），不是导入次数。
- **规则互相重叠。** 来自 domain 的 M7 69 行，与 domain → app 的 M2 69 行，来源和导入完全相同。来自 adapters 的 M7 11 行，与 M4 → app 的 11 行同样一一对应。一次修正同时删两行，所以下文的退出条件写成每片之后的累计账本状态，不按规则分别累加。

## 2. 为什么按 Rust 迁移路径排序

2026-12-18 的 GUI 群聊延迟调查建议在稳定端口后面逐步把 Python 模块换成 Rust，由 `core/app` 的组合根选择实现：

- **S1**：请求目录的批量校验与规范字节，做成契约库加私有薄绑定（`core/edge/api/request_catalog`、`core/edge/api/ipc`）。
- **S2**：会话变更、版本与有界等待组件，放在稳定端口后面。
- **S3**：消息领域的纯投影，再到单写者 handler（`core/domain/messaging`）。

这三步能否落地，取决于组合根是不是唯一选择实现的地方。下面三类违规正好挡住它：

- **M7**：domain、runtime、edge 自己 import `core/app` 的实现，组合根就换不掉它们背后的东西；
- **M2**：domain 引用 edge 或 app，领域实现就绑死在外圈的 Python 上；
- **M3、M4**：runtime 与 adapters 直接引用领域实现，端口的另一侧就不是稳定类型。

因此先按与 S1–S3 的相关度排序，再按规模排序。`public-face-bypass` 不影响能否替换实现，放在后面机械处理。

## 3. 切片与退出条件

每片一个实现子议题。前片未合入时后片的计数可能偏移，以实时扫描为准。

| 片 | 子议题 | 内容 | 本片删除 | 片后累计账本（M2/M3/M4/M5/M6/M7） |
|---|---|---|---|---|
| 1 | #1332 | M7 全部清零。PR 依次是 `edge.api`、`domain.messaging`、`runtime.harness`，再到 pac、cells、adapters、services、agent | M7 133，连带 M2 → app 69、M4 → app 11 | 74 / 30 / 87 / 4 / 8 / 0 |
| 2 | #1333 | `domain.messaging` 余下的 M2；runtime 进入 messaging 实现的 M3 与 M6；`request_catalog`、`ipc`、`domain.messaging` 的 `public-face-bypass` | M2 7、M3 5、M6 1；`public-face-bypass` 131 | 67 / 25 / 87 / 4 / 7 / 0 |
| 3 | #1334 | `edge.adapters` 需要的类型移入 `runtime/ports`，实现由 `core/app` 注入；含此前按决定暂留的 platform rollback 和 storage 行 | M4 87、M6 7 | 67 / 25 / 0 / 4 / 0 / 0 |
| 4 | #1335 | `domain.cells` 的 M2（主要是 `kinds` → `runtime.agent.home` 与 `edge.adapters.storage`）、pac 的 M5、`reverse-domain` | M2 67、M5 4、`reverse-domain` 6 | 0 / 25 / 0 / 0 / 0 / 0 |
| 5 | #1336 | `runtime.harness` 与 `runtime.agent` 的 M3：把所需类型移入 `runtime/ports` | M3 25 | 全部为 0 |
| 6 | #1337 | `public-face-bypass` 按来源模块改为经 `interface` 公共面导入，用 [LibCST 工具](../../scripts/refactor/README.md) | 非转发器来源约 2,190 个（第 2 片已删 131 个） | 非转发器来源为 0，或只剩负责人批准并登记的例外 |
| 7 | #1338 | 导入方迁走后删除 `src/mobe/{identity,daemon,biz,shell}/interface.py` | 以转发器为来源的 1,348 个 | `public-face-bypass` 为 0，或只剩登记例外 |
| 8 | #1357 | `edge.api` 对 `DaemonApplication` 的下划线方法调用（`app._ipc_*` 等）改为带类型的 application port，edge 只按 port 使用 `app`；在 Rust 移植 S1 之前完成，可与第 6 片并行 | 不改账本行数；新增门禁禁止新的下划线调用 | edge 对 `app` 只经 port |

**第 7 片修订（2026-12-20，[决策](../reference/decisions.md#d-forwarder-cli-residue)，取代上表第 7 行的做法与退出条件）**：

- **为什么改**：四个转发器是 CLI 进入 `core` 的唯一通道。账本中全部 50 条 M1 行的 witness 都经过 `mobe.daemon` 或 `mobe.shell`。
  - 试删 `shell/interface.py`，并把其唯一导入方（CLI socialware）改为直接导入 `core.app.upgrade_bootstrap`，会同时触发三项门禁失败：
    - `public-face-bypass` 增长；
    - import ratchet 报 `new-cli-backend-import`；
    - 门禁报 `mobe.shell` 为已登记的公共面却缺失（`missing-public-face`）。
  - D6/M1 规定 CLI 不导入 `core`，只经本机 IPC 与契约，这是[目标结构](module-structure-target-2026-12-03.md)第 8 步。
- **CLI 用到的导出数**（dev `1e24975a49`）：identity 12/428、daemon 125/268、biz 7/31、shell 1/1。
- **第 7 片现在的做法**：把每个转发器收缩到只剩 CLI 在用的导出。
  - 非 CLI 导入方改从所属公共面导入。
  - 删除无人使用的导出：identity 44、daemon 88、biz 4。
  - 按导出逐条剪账本，growth `{}`。
  - 每份 LibCST 清单在开 PR 前由独立 critic 审读。
  - identity 的 PR 开工前查看其他线触及同一公共面的未合 PR，按顺序合入或变基。
- **删除转发器**：等其 CLI 残留清零后进行，另立第 8 步（M1）计划。
  - 出发点是负责人的既有规则：daemon 持有业务逻辑，CLI 只发请求并呈现。
  - CLI 对 core 的使用先改为 daemon 请求；只有真正的线路词汇（类型、错误码）才下移到 kernel 或 shared，逻辑不下移。
  - 删除 `shell`、`biz` 时，需要修改门禁规则数据中的公共面登记，交协调者签核。

**第 1 片修订（2026-12-24，t1rd 裁定，[决策](../reference/decisions.md#d-m7-cli-rows)，取代上表第 1 行的 M7 退出计数）**：

- 第 1 片（#1332）以 M7 剩两行关闭。两行都只因 CLI 而留，转给第 8 步（#2343）：
  - **类型声明**：来源 `mobe.core.edge.api.facade.types`，随 `mobe.daemon` 转发器一起删除。
  - **OrgFS 自建 actor host 的后备**：来源 `mobe.core.edge.adapters.storage.replicated_spaces.composition.vocabulary`。同一处导入还各有一行 M4、M6 和 `public-face-bypass`，一起转。条件是 `mobe org pin-authority` 与 `mobe org migration-status` 不再经 `mobe.daemon` 打开完整的 `OrgFsRuntime`，后备随之删除。
- **类型声明为什么不在第 1 片删**：
  - `src/mobe/core/edge/api/facade/types.py` 只在 `TYPE_CHECKING` 下转出名字，其中来自 `core/app` 的声明产生了这一行。它的唯一使用方是 `mobe.daemon.interface`，而它只剩 CLI 在用。它不产生运行时依赖，不影响 Rust 替换。
  - 试把这些声明移到 `core/app`：可删 93 行，但新增 46 行 `public-face-bypass`，门禁拒绝。规则数据里没有 `core/app` 的公共面，不为一行类型声明修改规则。
- **后备为什么不在第 1 片删**：
  - 它是真实的运行时依赖，但只影响这两个离线命令；daemon 总是注入 host。
  - 试经 `mobe.daemon` 接到 app 组合层：新增 1 行 M1 和 2 行 `public-face-bypass`，门禁拒绝。
  - 在 edge 直接建 host 会违反引擎组合根名单，该名单只允许 `core/app`。
  - 直接去掉后备会让这两个命令失败，因为 `OrgFsRuntime` 构造时就要取 host。
- 在此之前账本保留这两行，M7 不得增加。第 1 片之后各片的 M7 累计计数相应为 2，第 8 步完成后为 0。

第 1 片的做法按被引用的 `core/app` 模块分两类：

- **放错位置的共享词汇，下移到所属模块。** 线上错误码与异常类型（例如 PAC 错误码与 `PacError`）放入 `mobe.error/<领域>.py`（负责人 2026-11-19：异常类型按业务领域移到 `mobe/error/`），因为 CLI 也会导入它们，放进 domain 会产生新的 M1 身份（#1344 的 `app.pac.pac_errors`）。其余词汇包括 `app.identity.impl.identity_slug`、`app.configuration.identity`、`app.correlation.alarm` 的告警类型与纯函数，以及 `app.api` 中与 harness 无关的进程接缝类型。这一类只是搬家，不改行为。
- **真正的实现选择，改由 `core/app` 注入。** 包括 `app.actor_custody`、`app.state_persistence.impl.desired_state_io`、`app.composition.*`、`app.state_db`、`app.inbox_watch`、`app.upgrade`，以及 `edge.api` 引用的 `app.application.*`。只有这一类属于 Rust 端口工作：注入点就是以后切换实现的地方。
- **golden 场景执行器归组合根。** `edge.api.ipc.wire` 直接组合 app 的处理器（继承私有 mixin），因此移到 `core/app/golden/wire.py`，所需 domain 类型经 `domain.messaging` 公共面导入。不把它移出 `src/mobe`：那样只是离开边界与 inbox authority 门禁，耦合仍在。第 8 片的 port 落地后，它可以移到 `contract/wire/golden/`，前提是只依赖该公共 port，不再使用私有 mixin（t1rd 2026-12-19）。

## 4. 与 A1–A8 的对应

规则原文见 [架构边界与依赖规则](architecture-boundaries-2026-12-03.md#4-ci-可执行的架构约束)（PR #135）。M 规则与 A 规则的对应沿用[目标模块结构](module-structure-target-2026-12-03.md#4-依赖规则)的表。

| 片 | 落实的 A 规则 | 说明 |
|---|---|---|
| 1 | A7，连带 A1–A3 | 实现选择收回组合根；共享词汇下移后，领域不再经 `core/app` 间接依赖外圈 |
| 2 | A1、A3、A6，连带 A8 | 消息领域只经公共面被引用；目录与请求路径只依赖契约与公共面，是以后以 Rust 替换实现的前提 |
| 3 | A4、A6 | adapter 只依赖 `runtime/ports` 与 kernel；storage 不解释领域数据 |
| 4 | A1、A2、A5 | cells 不引用 edge 与 runtime 实现；pac 只经地址、消息和公开能力与 cells 协作；kernel 不反向依赖领域 |
| 5 | A1、A4 | Port 用到的类型由 `runtime/ports` 定义，runtime 不引用领域实现 |
| 6、7 | A1 | 跨模块只走公共面；删除遗留转发器后不再有绕过公共面的入口 |

没有任何一片放宽 A1–A8 或目标布局：

- 每片只删账本行，不新增账本行、`allowlist`、lint 例外或公共面之外的入口。
- 下移的词汇进入所属模块的公共面，不在 `core/app` 之外新增实现选择（A7）。
- 错误码的名字与值不变，Daemon Request 契约、事件名与 JSON 键都不改，不泄漏 Engine、Rust ABI、Harness 或 Provider 细节（A8）。若某片必须改已发布字段，先停下另开设计，不在本线内处理。
- 目标布局不变：`kernel/`、`core/{app,engine,domain,runtime,edge}/`、`cli/`、`gui/` 的归属不动，只把放错圈的模块搬回所属圈。

## 5. 每个实现 PR 的规则

- 类型用 `refactor:`，只做保持行为的改动。PR 正文的声明按 [CONTRIBUTING.md](../../CONTRIBUTING.md#设计先行)。
- 账本只删不增，生成方式见 [AGENTS.md「提交与 PR」](../../AGENTS.md#提交与-pr)，不手改。
- 改名、搬迁和 import 重写按 [LibCST 工具链](ast-migration-toolchain-2026-12-03.md#在-pr-中提交机械重放声明) 提交 manifest 与重放声明。
- **搬动模块会换掉 selector。** 遗留转发器按模块路径懒加载导出（例：`identity/interface.py` 指向 `mobe.core.app.pac.pac_errors`）。把模块换到新路径后，原 selector 消失，新路径算新身份，门禁报 `ledger-growth`。转发器条目要改指新所属模块的 `interface` 公共面，并在该面登记符号；不能在旧路径留实现副本。第 1 片第一个 PR 先用一次性试验确认这样改后 growth 为 `{}`，结果写进 PR 正文。
- 不新增 `allowlist`、账本行或 lint 例外，也不新增行内注释。

## 6. 风险

| 风险 | 处理 |
|---|---|
| 搬迁换 selector，账本「增长」 | 见第 5 节：转发器改指新公共面，先做试验 |
| 并行 PR 都改同一份账本 | 按来源模块分派，不按规则分派。别的切片合入后，rebase 并在新 base 上重新生成账本 |
| 字面导入删了，闭包路径还在，行不消失 | 以 `--output` 报告的 `via` 找出剩余路径。M 规则字面导入约占一半，闭包行要追到底 |
| 按调用方 grep 选出的焦点测试，漏掉扫描源码的门禁测试 | 每片的本地门还要跑 `tests/tooling/architecture/lint/`、`tests/integration/native_harnesses/test_native_resident_inventory.py`、与 `post_install_surface.json` 相关的测试 |
| 第 6、7 片耦合 | 1,348 个转发器来源的身份只能随删除消失。删除前要迁走的导入按转发器分别统计为 299/88/12/1 个 src 文件、503/178/24/15 个测试文件（同一文件可能被重复计入）；第 7 片按转发器逐个推进，从 `shell` 与 `biz` 开始 |
| 搬迁改变 worker 子进程的模块路径 | 不写迁移代码。按既有做法在 PR 正文写升级后重启 daemon 的说明 |
| 第 3 片涉及按决定暂留的 platform 行 | 当时的理由是等 `runtime/agent/desired_state` 与 cells 线；本片开工前核实两者在 dev 上的状态，未就绪则把这几行留到最后 |

## 7. 验证

本地门与全量 pytest 的分工见 [AGENTS.md「测试纪律」](../../AGENTS.md#测试纪律)（[d-local-tests](../reference/decisions.md#d-local-tests)）。本线额外要求：模块边界检查的 growth 为 `{}`，焦点测试加上第 6 节所列门禁测试。真实环境场景未跑时报告 UNKNOWN。
