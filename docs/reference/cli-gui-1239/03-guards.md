# 03　仓库已有的检查能发现什么

当前状态：未实现

状态指新增的能力对账方案。现有检查大多能验证同一层的完整性。#1239 想知道的是用户能不能从另一个入口获得同一结果，跨层之间仍缺一份明确约定。

**验证连续使用。** [A33 的四版对照](31-model.md)保留了 CI 首次失败、开发分支复现及候选独立取样。只看当前目录、帮助、静态客户端和一次 API 调用，发现不了停机重启后原页面仍不可用。已有集成测试能发现这类失败。建议把失败的请求顺序和对应用户旅程纳入报告，同时标注候选是否已进目标分支。

**近期复跑。** 在 2c0c52b31 和 93b2b7bc4 各执行 15 项现有检查。每次 14 项退出 0。GUI 请求架构检查仍报 KP-434 对应的 28 条，与 befc4d471 的完整输出相同，含标题行的 SHA-256 为 `afb8edd4a0b8d423d000304f5bd77eb46084cd0f4aa599e373fd5234d4bc48c5`。未调基线。

**本轮实测提醒。** [主 Agent 和服务授权](30-main.md)给出三种典型样本。新增预览和执行时，契约、模拟和 SDK 同时具备仍可能没有前台操作。已有方法输入输出不变时，也可能漏列某台设备收到的共享。架构审查因缺文件内容而提前退出时，要把材料不全、规则命中、未执行分列。

**复核范围补充**　[32 项追查](29-controls.md)发现两个原有检查盲点。路由管理组件的独立测试可以全绿，实际页面只见选择器。组织导入成功时即使有发布调用，发布标志仍可为假。建议分别核对正式页面能否到达、最终由谁提交、提交后如何重读。

补充[同一批真实方法上的规则对照](24-rules.md)。可从[逐项表](rules.csv)反查如果只靠方法声明、名称或直接调用会错过哪个功能。

**无需改方法名的三个例子**　正确的请求名照样会漏掉多组织等待、错误码被统一处理及断流恢复。参阅 [M101](20-stream.md) 和 [M154](22-invites.md)。[同一套受控验收](19-controls.md)还出现了浏览器测试通过而汇总器仍按旧总数报错的情况。推荐连同检查器自己的输入与期望一并留档。

[A21 与 A22](17-changes.md) 是两种相反的误判。方法和调用都在，网页仍可能丢掉用户要看的迁移提示。清单绝大多数行换了位置，可执行路径却没有减少。前者需要看用户眼前的结果，后者要先对齐路径再比较。

[复核 #1578 和 #1586](16-recheck.md)　常规 GUI 单测、构建时的当前树检查、另行用基线比较的脚本是三种不同保证。下表中的“本轮另执行”指调研手动运行。

后续复核另见[升级说明和 skill](12-updates.md)、[手机确认责任](13-devices.md)、[现有检查不易区分的三类文档差异](14-close.md)。仅比较方法集合无法捕捉新的本人确认要求。

产品侧还有一层预防。[旅程、蓝图和验收示例](../../design/user-journey/agent-config/blueprint.md)按步骤分别列主 Agent、GUI、CLI、手机、错误与确认。这解决了“哪种呈现有必要”的输入问题。当前命令清单、缺口行和正在运行的入口不会互相校正。例见[AC-G8](09-journey.md)，可读预览、可独立取预览和可执行删除需要分别验证。

## 先还原一次漏检

`mobe daemon service uninstall` 作为公开命令出现在 CLI 清单中，方法注册表没有对应的卸载动作，OpenAPI 无需为它生成路径，GUI 因而也没有漏掉一个“必需生成”的客户端方法。页面没有写绕行请求、没有自制假数据，GUI 路径和 mock 门均通过。本次在账户、设备、服务更新页都未找到用户入口。只要没有人先声明“本机主人应该在某个入口控制自启”，现有工具都无法判断缺少开关是否违反需求。

反方向也成立。`daemon.restart` 有契约、生成客户端和示例，但真实会话不向用户提供可调用的方法。把客户端方法数当功能数会把这个缺口抹去。再看 `agent.destroy`，旧矩阵认为缺口还在，真实用户路径已能预览、取消、确认并由 IPC 验证对象删除。旧账会重复派工。

## 规则来源与证据

路径从仓库根开始。工作流定位以 `711da4aa4` 为准。区别四件事——写了规则、存在脚本、该事件选择了检查、检查验证了目标行为。这四者不能互相代替。

| 防线 | 实际入口和范围 | 能发现的错误 | 仍会漏掉 |
| --- | --- | --- | --- |
| 产品与架构裁定 | [decisions](../decisions.md) 中 `d-gui-scoped`、`d-skills-home`、`d-ci-rewire`。[GUI 规范](../../../gui/docs/ui-development-standard.zh-CN.md) | 评审时可否决第二套 UI、跳过 daemon、未同步操作说明等方向 | 缺写的一条用户需求没有可执行规则 |
| 开工检查 | [功能检查清单](../../guides/feature-implementation-checklist.md) 第 1–5 节、[GUI 工作 skill](../../../.agents/skills/gui-workflow/SKILL.md)、[E2E skill](../../../.agents/skills/mobe-e2e/SKILL.md) | 引导开发者核查设计、旧问题、接口、真实链路、未测项和验收人 | 依赖执行者读到、理解并在每次 PR 中执行。一个命令多分支可被总勾选掩盖 |
| 需求与交接 | [业务矩阵](../../../gui/docs/business-lines/README.zh-CN.md)、[共享入口](../../../gui/docs/shared-ui-entry.zh-CN.md)、[交接模板](../../../gui/docs/ui-change-handoff-template.zh-CN.md)、[用户旅程](../../design/user-journey/README.md) | 缺页面责任人、真实/预览不一致、主线与异常分支关系。旅程中可跟踪同一对象、相同收件人与回执 | 文档时态不同。设计中的待决定、原型、已实现易混。旧矩阵见 D01、D05。适合提供意图，不能当最新运行证据 |
| 操作说明 | [公开 skill](../../../skills/mobe/SKILL.md) 与 `src/mobe/skills/mobe-ops`。`.github/workflows/contributing-rules.yml` 124–后续步骤 | 公开命令用法、运维边界与维护提醒。检查契约影响声明，Skill-Impact 提醒 | 合法理由、无前缀简写和真实缺失需人区分。声明存在不能证明命令示例正确 |
| CLI 注册清单 | [check_cli_help_inventory.py](../../../scripts/verify/check_cli_help_inventory.py) 及 `tests/tooling/ci/planning/test_ci_cli_help_inventory.py` | 命令、帮助、参数树相对已检入 JSON 的漂移。本轮另跑 288 个帮助入口 | 无法判断参数是否被执行分支遵守、隐式兼容路径、GUI 是否有对等选择。A02/A03 为例 |
| daemon 注册与投影 | `registry.verify`、[check_request_contracts.py](../../../scripts/ci/check_request_contracts.py)、`dump_daemon_openapi.py` 与 `dump_daemon_request_declarations.py` | 名字、绑定、结构、契约与分发声明同步，导入与注册约束。存在基线与种子限制 | 本机命令不在全集内。声明占位、合法布尔结果被 CLI 拒绝、业务校验例外、调用主体不对 |
| 生成物与架构评审 | [architecture_review.py](../../../scripts/ci/architecture_review.py) 约 75–84、136–160、229 起，`.github/workflows/architecture-review.yml` | 对落入规则的生成组检查输入变化和可信再生成，包含 CLI、OpenAPI、declarations、GUI client。架构评审可追问职责与设计 | 未新增文件或 UI 完全没做时，生成物仍可能正确。按事件和路径触发，不保证每个样例或界面动作被执行 |
| 线协议差异 | [check_contract_impact.py](../../../scripts/verify/check_contract_impact.py)、`contract/daemon-request/`、`tests/daemon/ipc/contracts/` | 已发布名字的代码变动应同步契约或给出声明，测试覆盖约束、示例与选定流程 | 删除无调用者代码也可能命中文字。合法声明不能证明结果形状、错误解释和入口一致 |
| GUI 单一路径 | `.github/workflows/gate.yml` 466–476，`check_gui_request_paths.mjs`、`check_gui_mock_source.mjs` 与各自 selftest | 请求原语放错位置、额外客户端、绕行、自建 mock 或扩充现有例外 | 从未发请求的页面、未挂载组件、落空按钮、遗漏参数。路径干净可与缺功能同时成立 |
| GUI 构建、单测和浏览器 | 同文件 478–492，motion、WebView、构建、单测、长文和弹层。本轮另执行 `client:reference:check`、`check:module-boundaries`、`check_gui_unavailable_copy.mjs` | 构建与客户端漂移、布局及可达性样本、部分按钮和不可用说明 | 长文和弹层测试不能证明每个用户动作都被服务器接纳。复用同一份假数据的单测与被测代码可同时过时 |
| 手机 | `.github/workflows/mobile-guard.yml` 26–40、109–113，`check_mobile_gui_boundary.mjs` + selftest | 对 dev/main 的相应 PR 路径比较本机与手机准入边界，另有手动/定时路径 | 桌面生成二维码、手机读取和授权通过需不同环境。桌面多 4 条 HTTP 不等于手机增加 4 个调用权限 |
| 架构边界 | `check_daemon_request_architecture.py` 与 [check_gui_request_architecture.mjs](../../../scripts/ci/check_gui_request_architecture.mjs) | IPC 越界、浏览器持久化、循环请求、单点多请求、基线变化 | 无法单靠次数判断业务是必须分两步还是多发。GUI 检查仍有 KP-434 |
| 真实链路 | [gui_wiring_acceptance.py](../../../scripts/verify/gui_wiring_acceptance.py)、`gui/tests/acceptance/`、`contract/e2e/` | 合成 home 内真实进程、请求与 DOM、重启、断回复重查、隔离驱动的选定场景 | 环境、文字断言和身份夹具会影响结论。ACC-1 的外部身份、手机和真 IM 不能由模拟或单测补足 |

## 本次实际运行

[15 个入口和命令](../../notes/cli-gui-1239-2026-12-20/gates.csv)在两份快照中各有 14 个退出 0，另一个退出 1。`--list` 只证明 runner 能列计划。比较参数 `HEAD^` 指各次采样的父提交，用于本地可重复观察，不能替代线上 PR 确切 base。未把本地调用写成托管必跑项。后续采样见[差分](08-delta.md)。

- [GUI 架构检查明细](../../notes/cli-gui-1239-2026-12-20/architecture.csv)共 28 行。8 条原始诊断中有 2 条读写主题偏好、5 条一处发多请求、1 条循环请求。另有 7 条新增、1 条数量增长、4 条账本失效、8 条相对基线增长。类别有重叠。主题偏好和第二份业务状态的风险不同。逐处核实用途，保留原账。
- 在 `.github/workflows` 查找脚本名，未见直接调用 GUI 请求架构扫描、`gui_wiring_acceptance.py --all` 或本次跨面联查的常规步骤。与 [KP-434](../known-problems.md) 对照。部分工具通过测试、其他脚本或生成物检查间接运行。PR 显示 gate 成功，不能据此证明这里的脚本全部成功。
- 正文声明、提交作者、关联 issue、设计先行和生成物审查都有价值，但它们分别检查“是否交代”“合法输入是否能复现”。没有哪一条能由一组绿灯推出“用户能找到并完成目标”。这正是新增对账要补的空白。

## 最小增量

保留现有生成器、运行时准入、业务矩阵的分工和 E2E。只增加可审阅的用户意图与入口关系、差异计算和能回指测试的证据。CI 负责稳定的结构判断和反例，协调者负责查找遗漏、复现、跟踪和提请决定。两者读取同一份记录，避免再造第二个过时清单。
