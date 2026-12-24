# 计划：把 `request_http` 与 `http_contract` 迁入 `gui/`（M1 的 GUI host 部分）

> 第 7 节「保留 `serve`」由[浏览器入口只留一层 FastAPI](../reference/decisions.md#d-gui-one-http)（2026-12-23）取代，已随 #2325 生效。

- 日期：2026-12-11
- 状态：2026-12-11 获准并实施（第 12 节三点均已裁定：位置 `gui/request/`，独立入口选 A，`http_contract` 一起迁）
- 取代：#431 中「3 条 M1 `edge` 行」这一层（#431 自 2026-12-08 起为草稿且无人认领）
- 上游：[目标模块结构与迁移](module-structure-target-2026-12-03.md)、[架构边界与依赖规则](architecture-boundaries-2026-12-03.md)、[AST 迁移工具链](ast-migration-toolchain-2026-12-03.md)
- 度量基点：`origin/dev` `80c048c409efe84c2f65cc7e0c0d89e2284dedc9`（一次性探针树，不提交）；分支基点 `e666059adf2ea4aa287345fab026eb80578dcff8`

## 1. 目标

`mobe.gui` 在模块边界账本里的 7 条全部清零，账本只减不增，`mobe.cli` 的条目不变。

| 规则 | 来源 | 目标 | 条数 |
|---|---|---|---|
| `M1/client-core` | `mobe.gui.backend.admission` | `edge` | 1 |
| `M1/client-core` | `mobe.gui.host.__main__` | `edge` | 1 |
| `M1/client-core` | `mobe.gui.host.local` | `edge` | 1 |
| `public-face-bypass` | `mobe.gui.host.local` | `request_http.bootstrap.gui` 的 `LiveHost`、`local_gui_config`、`open_gui_host`、`watch_principal` | 4 |

7 条都指向同一个模块族：`mobe.core.edge.api.request_http`。GUI 会话 host 在自己的进程内提供它（#2822 单一 Python host），所以只要它留在 `core` 下，GUI host 对它的每个导入都是 M1 条目。

## 2. 现状（读码与实测，dev `80c048c409`）

- `request_http`：9 个文件 3262 行（`app.py` 898、`server.py` 958、`config.py` 518、`catalog.py` 401、`errors.py` 142、`__init__.py` 97、`__main__.py` 24、`bootstrap/gui.py` 223）。
- `http_contract`：6 个文件 1459 行（`projection.py` 639、`transport.py` 298、`envelope.py` 267、`__main__.py` 94、`confirmation.py` 83、`__init__.py` 78）。
- 两个包对 `mobe.*` 的全部依赖：`mobe.kernel`（23 个名字）、对方的公共名（`request_http` 从 `http_contract` 取 `confirmation_fields`、`missing_preview_pairs`、`project_catalog`）、`mobe.__version__`。没有其它 `core` 依赖，账本里以它们为来源的行是 0。
- #431 正文列的前置步骤已有两步落在 dev：
  - 方法目录：`catalog.py` 已不导入 daemon 的方法目录。路由只来自 daemon 的 `daemon.catalog` 响应；打包的契约投影只用于一次摘要比对。
  - `GuiRuntimeHost`：已在 `mobe.kernel.impl.ipc.gui_host`，经 `mobe.kernel` 导出。
- 产品侧导入这两个包的只有 GUI host 的 3 个文件：`gui/backend/admission.py`（`CatalogProblem`、`build_view`）、`gui/host/__main__.py`（`StartupRefusal`）、`gui/host/local/__init__.py`（`Rebound`、`RequestHttpServer`、`StartupRefusal` 与上表 4 个名字）。
- `mobe.cli` 不导入这两个包。账本里目标含 `request_http` 的行只有上表 7 条；`mobe.cli` 的 90 条（57 `M1/client-core`、33 `public-face-bypass`）全部指向别的模块。

## 3. 目标位置与依据

位置：`src/mobe/gui/request/request_http/` 与 `src/mobe/gui/request/http_contract/`。

- D6 与 M1：交互端「只依赖共享底座和 Daemon Request 契约」。`request_http` 是 Daemon Request 契约的消费者：它把 daemon 的 catalog 响应投影成 HTTP 路由，`http_contract` 是同一契约的投影与信封。GUI 会话 host 在进程内承载它，所以它属于交互端一侧。
- Q2 的两个选项都不成立或已被否：HTTP 入口回到 daemon 进程与 #2822 的单一 host 相反；「接受 GUI host 依赖 `core/edge/api`」就是现在账本上的 7 条。
- 两个包同走：`request_http` 导入 `http_contract` 的 3 个名字，产品侧只有它导入 `http_contract`。只搬 `request_http` 会留下一条 `gui → core.edge.api.http_contract` 的 M1 边。
- 放在 `gui/request/` 子包而不是 `gui/` 顶层：`gui/` 顶层已有 5 个子包，这两个包是一组（HTTP 请求入口），用一个子包把它们与其余 GUI 代码分开。结构门只数每个目录的直接文件，`request_http` 7 个、`http_contract` 6 个，都在上限内。
- 实测：迁到这个位置后，两个包被归入 client（`gui`）域并受 M1 约束。在新位置加一个 `from mobe.core.app import …`，门报 `M1/client-core: module-boundary`（新模块、既有的 `request_http.app`、`gui.host.local` 三处都报）。

### 3.1 需要确认：设计文档与这个位置不一致

- §6.5 把 `request_http`、`http_contract` 列在 `edge/api`（HTTP 入口属于 System API）。
- §9 Q2 仍是待定问题，两个选项里没有「迁入 `gui/`」。
- #431 正文转述的负责人裁定（2026-12-03，Q2：迁入 `gui/`、不设 M1 例外）没有写进设计文档。
- `request_http/__init__.py` 的文件头已按「迁入 `gui/`」写明下一步（本线 2026-12-08 的层）。

本计划按 `gui/request/` 写。请确认这是负责人裁定的内容；获准后，同一个 PR 修订 §6.5 的那一行、把 Q2 改为已定并写明日期与依据，§8.2 第 8 步保持不变。

## 4. 账本：迁多少、各清多少

在探针树（dev `80c048c409`）上移动两个包并改写引用后，用门自带的 `--write-pruned-baseline` 生成账本：

| | 迁移前 | 迁移后 |
|---|---|---|
| 账本行数 | 4267 | 4260 |
| 移除的行 | | 7（上表全部） |
| 新增的行 | | 0 |
| 逐字节不变的行 | | 4260 |
| `mobe.gui` 的行 | 7 | 0 |
| `mobe.cli` 的行 | 90 | 90 |

剪除后门的结果：`PASS`，0 违规，`growth: {}`。输出的其余行是 `target-drift` 提示，来自 `mobe.cli`、`domain` 等其它线，未改动的 dev 上同样存在。

#431 正文「只做迁移会新增 5 条」是在第 2 节那两步落地之前量的；在当前 dev 上不成立。

## 5. 公共面

- 迁移不改两个包的公共名、`__all__` 与函数签名。
- `mobe.gui.request.request_http`（包）与 `mobe.gui.request.http_contract`（包）在 `gui` 域内。GUI host 继续从它们导入，与迁移前相同的导入语句，只换模块路径。
- 4 个 `bootstrap.gui` 的名字不再需要放上公共面：调用方与被调方同在 `mobe.gui` 域，门只对跨域导入检查公共面。`request_http/__init__.py` 文件头里「这些名字等迁入 `gui/` 后再处理」的说明随迁移改写为现状。
- 边界规则 `scripts/ci/module_boundaries_rules.py` 里这两个名字出现 3 行：
  - 第 90、91 行，`DECLARED_CORE_FACES` 的 `mobe.core.edge.api.http_contract` 与 `mobe.core.edge.api.request_http`：两行都去掉，它们不再是 core 的面。
  - 第 180 行，legacy 归属行，用的是旧名 `mobe.shell.impl.request_http`、`mobe.shell.impl.http_contract`，并已归 `gui`：不改。
- 新位置不设 `interface.py`：两个包沿用现在的 `__init__.py` 作为面，符合「每个子模块 `interface.py` 定义公共面」之前先保持行为不变的迁移方式（§8.1）。

## 6. 提交拆分

### 提交 1：机械搬迁（LibCST，带重放声明）

- `git mv` 两个包到 `src/mobe/gui/request/`。
- 用 `scripts/rename/core_layout.py` 的同一种做法写一份新清单（`{旧模块名: 新模块名}`），重放 import 改写：包内相对导入不变（两个包仍是兄弟）；GUI host 的 3 处相对导入改层级；测试、脚本、`contract/http-request/validate.py` 的绝对导入改前缀。
- 账本用 `check_module_boundaries.py --write-pruned-baseline --base-ref <PR base 完整 SHA>` 生成，不手改。
- 提交 LibCST manifest，PR 正文单独一行 `/architecture-review replay <路径.json>`，`baseline_commit` 填 PR 实际 base。
- 这一提交只含可重放的机械改动。`scripts/rename/core_layout.json` 的历史映射行不改（改了会破坏 #163 的重放）。

### 提交 2：路径写死的脚本与说明（语义改动）

| 文件 | 改动 | 为什么不能放进提交 1 |
|---|---|---|
| `scripts/ci/check_method_registration.py` | `HTTP_APP` 与 `_METHOD_NAME` 的路径改为新位置；`collect()` 原来只扫 `src/mobe/core`，新增扫描根 `src/mobe/gui/request`；两个 HTTP 校验文件不存在时报 `missing-http-validator` 失败 | 现在对不存在的路径静默跳过：迁移后不改它不会报错，只是 HTTP 方法名那部分检查悄悄失效。用旧路径跑这个门仍然 `PASS`，已实测 |
| `scripts/ci/check_unbounded_waits.py:59` | `RuntimeLock` 的模块名 | 字符串里的模块路径 |
| `scripts/ci/module_boundaries_rules.py` | `DECLARED_CORE_FACES` 去掉两个模块 | 规则语义 |
| `.github/workflows/windows-smoke.yml:25` | 路径过滤 | 路径字符串 |
| `AGENTS.md:71`、`contract/http-request/README.md`、`docs/guides/gui-dev-mode.md:582` | `python -m` 入口的路径说明 | 见第 7 节 |
| `gui/tests/daemon-request-host/real-daemon-loopback.test.ts:184` | 子进程参数里的 `-m mobe.core.edge.api.request_http` | 字符串里的模块名，LibCST 不改 TypeScript |
| `request_http/__main__.py:1`、`http_contract/__main__.py:4` 的 docstring | 用法里的 `python -m` 模块名 | 字符串 |
| `contract/wire/daemon-bootstrap-auth.md:235` | 引用的源码路径 `…/request_http/catalog.py:128-142` | 文档路径 |
| `src/mobe/gui/request/request_http/__init__.py` 文件头 | 「等迁入 `gui/`」改为现状 | 决策说明 |
| `tests/tooling/architecture/limits/test_unbounded_waits.py:178` | 测试构造的扫描路径 `src/mobe/core/edge/api/request_http/probe.py`，随 `check_unbounded_waits.py:59` 一起改（同文件第 210 行等处的 import 属提交 1） | 字符串里的路径 |

AGENTS.md（第 30、51、66、98 行）与 `gui-dev-mode.md`（第 26、570、574、801 行）的其余提及只用短名 `request_http`，不改。`request_http/app.py` 里的 `http_contract_digest` 是属性名，不是路径，不改。

### 提交 3：设计文档

- §6.5 那一行、§9 Q2 的状态，见 3.1。

## 7. 需要裁定：独立入口 `python -m mobe.core.edge.api.request_http serve`

> 当时按 A 保留，2026-12-23 改为删除，见文首。

- AGENTS.md 与 `contract/http-request/README.md` 记录它为存在的行为：只服务 `local-operator` 配置，给 `local-gui` 配置时以 `CONFIG_INVALID` 退出 2。
- `tests/integration/request_http/conftest.py`、`test_lifecycle.py`、`tests/daemon/onboarding/gui_forwarding/test_hosted_path_deleted.py` 与 `gui/tests/daemon-request-host/real-daemon-loopback.test.ts` 以子进程或直接调用它。
- 迁移后它的路径变成 `python -m mobe.gui.request.request_http serve`。行为不变。
- 选项：
  - A. 保留，改路径，更新 3 处文档（AGENTS.md、`contract/http-request/README.md`、`gui-dev-mode.md`）与 4 个测试。行为零变化，代价是多改这几个文件。
  - B. 删除。需要先确认没有外部调用方；仓库内只有测试在用。
- 建议 A。删除是行为变化，不属于机械搬迁，应另开 PR。

## 8. 对 contract、生成物与打包的影响

- `contract/` 的字节会变，三处：`contract/http-request/validate.py` 的 import（它导入被移动的 `request_http.errors`）、`contract/http-request/README.md` 里 `python -m` 入口的路径、`contract/wire/daemon-bootstrap-auth.md:235` 引用的源码路径。没有已发布字段的语义变化（JSON 键、诊断字段、事件名、错误码都不变）。PR 正文写 `Contract-Impact:` 一行说明。
- `contract/daemon-request/http-envelope.schema.json` 不改：里面的 3 个模块路径在 `x-mobe-source.classes` 下，是带旧提交号的出处注记，记录的是当时的类位置，没有代码读取它。
- `contract/daemon-request/openapi.json` 不改：22 处描述文字是 `request_http/app.py:_read_params …`，不带包前缀，迁移后仍然成立。
- `gui/src/dev/contract-mock/contract.generated.json` 是声明的生成物，输入不变，输出不变。
- 打包：`pyproject.toml` 是 `packages = ["src/mobe"]` 整包，新位置在包内，wheel 自动带上，不需要改打包配置。安装态 wheel 的验收在 PR 的验证一节里按实测填写。

## 9. 与其它线的重叠

- `mobe.cli`：本计划不动 `src/mobe/cli` 的任何文件，也不动账本里 `mobe.cli` 的行。
- 旧接口清理线（`legacy-methods`）：它正在读 `core/edge/api/request_catalog/registry.py`、`request_catalog/migration.py`、`ipc/router.py`。可能重叠的文件：
  - `scripts/ci/check_method_registration.py`（同一脚本里写死了 `registry.py`、`router.py` 与本次要改的两个路径）。
  - `scripts/ci/module-boundary-baseline.json`、`scripts/ci/module_boundaries_rules.py`。
  - `contract/http-request/validate.py`、`contract/http-request/README.md`。
  - 以字符串形式引用 `mobe.core.edge.api.request_http` 的测试。
  - 2026-12-11 答复：该线不改 `check_method_registration.py`，只删 `legacy-method-baseline.json` 的行；不改 `module_boundaries_rules.py` 与 `mobe.cli` 的账本行；不碰 `contract/http-request/validate.py` 与 README；新增的契约测试不导入 `request_http`。它指出 `collect()` 只扫 `src/mobe/core`，只改两条路径常量不够，提交 2 已加扫描根。谁先合谁不等，后合的 rebase。
- `intg/gui-rework`：已全部在 dev，远端分支不存在。

## 10. 验证计划

机械搬迁后的树（探针，dev `80c048c409`，可导入）上已测：

| 检查 | 结果 |
|---|---|
| 边界门，未剪账本 | FAIL：7 条 `stale-module-boundary`（3 M1 + 4 bypass），无新违规 |
| 边界门，`--write-pruned-baseline` 后 | PASS，0 违规，4260 行，无增长 |
| 已知答案：新位置导入 `core.app` | 3 处都报 `M1/client-core: module-boundary` |
| `check_structural_limits.py` | PASS，`violations: []` |
| `check_import_ratchet.py` | PASS |
| `check_windows_portability.py` | PASS，new=0 |
| `check_network_reachability.py` | rc 0 |
| `check_unbounded_waits.py` | rc 0 |
| `check_inline_comments.py --strict` | 0 行 |
| `ruff check`（`src tests scripts contract`） | 通过 |
| 导入冒烟 | 5 个模块从新位置加载 |
| `check_method_registration.py` | 迁移后 PASS 是假绿，见提交 2 |

在真实分支上要跑，结果写进 PR 正文：

- 直接覆盖改动的测试：`git grep -lE 'request_http|http_contract' -- tests` 得到的 85 个文件（探针树上的一次运行在写本计划时排在一次全量套件之后，结果待填，不预先写结论）。
- `tests/shell/gui/host`、`tests/shell/gui/backend`、`tests/shell/gui/lifecycle`、`tests/shell/gui/startup`、`tests/integration/gui_daemon_first`。
- `tests/tooling/architecture`（含边界门自身的测试）、`tests/tooling/contracts`、`tests/tooling/ci/architecture_review`（重放）。
- 结构、边界（`--base-ref` 传完整 SHA）、import 棘轮、方法登记（带「路径不存在即失败」的已知答案）、inline `--strict`、ruff、Windows 可移植性、network reachability、unbounded waits、actor-turn-waits、contract-impact。
- 全量 `uv run --with libcst==1.9.0 pytest tests/`（改了 `src/mobe/`）。
- 构建一次 wheel 并在隔离环境里启动 `mobe gui`，确认新位置被打进包（安装态验收，实测后填写）。

## 11. 不在范围

- `mobe.cli` 的 90 条账本行与 #431 的其余部分（`mobe doctor`、KP-292、KP-275 等）。
- `mobe.gui.backend.admission` 对 `app`、`domain` 的条目：#431 正文里还列着，但 dev 上已经没有。`gui/backend/admission.py` 现在只导入 `mobe.__version__`、`mobe.kernel` 和 `request_http`，账本里它只剩指向 `edge` 的那 1 行（第 1 节）。
- 删除独立入口（见第 7 节）。
- 两个包内部的拆分、改名或公共面重整。

## 12. 裁定（2026-12-11）

1. §3.1：确认位置为 `gui/request/`，依据是负责人 2026-12-03 对 Q2 的裁定（#431 正文：move `request_http` into `gui/` with no M1 exception）。同一 PR 单独一个提交修订 §6.5 与 §9 Q2。
2. §7：选 A，保留 `serve` 入口并改为新路径，行为不变；删除另议。
3. `http_contract` 与 `request_http` 一起迁。
4. 合并前须有第 10 节 85 个相关测试文件在真实分支上的实测结果。
