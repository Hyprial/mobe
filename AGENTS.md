# AGENTS.md — mobe (mobe)

面向 AI coding agent 的仓库工作说明。人类贡献者指南见 [CONTRIBUTING.md](CONTRIBUTING.md)；
产品架构见 [README.md](README.md) 与 [docs/design/design.md](docs/design/design.md)。
本文件是仓库工作规则的统一入口；`CLAUDE.md` 仅以 `@AGENTS.md` 导入本文件。
术语以 [GLOSSARY.md](GLOSSARY.md) 为准（写代码、文档、提交信息、契约前先查；新增公开术语先进表）。
实现一个功能时按 [功能实现检查清单](docs/guides/feature-implementation-checklist.md) 逐项核对；
清单只链接各规则的唯一出处，不另写规则。

## 决策

设计或改变行为前，先读 [决策索引](docs/reference/decisions.md)。新增或变更的决定必须在同一 PR 写入该索引。
本文件只保留工作规则。决策历史、替代关系和失效范围统一在索引维护。

## 项目一句话

mobe 是面向 AI agent 与其 harness 的去中心 durable 通信层：daemon 持有 durable inbox
与路由状态（消息与恢复的权威边界），connector 接入 Claude Code / Codex / Pi 等 harness，
adapter 接入 Lark 等外部平台，PAC 负责声明式派单与跟踪（不替 worker 执行）。

## 环境与命令

- Python 3.12+，依赖与命令一律由 **uv** 管理：`uv sync --extra test`、`uv run --with libcst==1.9.0 pytest tests/`、`uv run ruff check .`。
  全套包含 `tests/tooling/refactor`；`--with` 只叠加工具项目已钉定的 LibCST，不修改产品依赖或根锁。
  普通产品焦点测试无需该叠加；工具独立命令见 `scripts/refactor/README.md`。
- daemon 只有 native 一个 actor 后端：运行 daemon、daemon 测试或 GUI 验收前先装 Rust 1.93.1 并执行
  `MOBE_BUILD_NATIVE=1 uv sync --extra test`；缺少 `mobe._core.actors` 时 daemon 拒绝启动，不回退。
  安装与离线步骤见 [CONTRIBUTING.md「开发环境」](CONTRIBUTING.md#开发环境)。
- **禁止裸跑 `python`/`python3`**（会命中系统解释器、丢锁定依赖）。`.agents/hooks/enforce-uv.py` 只改写简单命令，
  Codex 需手动注册，适用边界见 [hooks 说明](.agents/hooks/README.md)。
- 跨实现契约测试：`./contract/run-all.sh --isolated-only`，按影响在本地运行，CI 不跑。
- 修改产品或测试结构前先执行 `uv run --no-project --python 3.12 python scripts/ci/check_structural_limits.py`
  与 `uv run --no-project --python 3.12 python scripts/ci/check_module_boundaries.py --base-ref <PR base 完整 40 位 SHA>`
  （不带 `--base-ref` 只做一致性检查，发现不了账本加行）。两者都在 `gate` 的 static job 中运行。
- 网页 UI 以根 `gui/` 为唯一主线，CLI 只公开 `mobe gui`（可加 `--with-dev-tools`、`--live-source`）和
  `mobe gui dev`（等于两开关同开）；`start|status|stop|upgrade` 已退役。目标选择、wheel 校验、live source、
  backend driver（未设时为 `daemon`；`contract-mock` 须显式选择，只在源码态可用）、单 Python host 进程、
  启动记录与错误码，唯一出处是 [GUI 启动与开发模式](docs/guides/gui-dev-mode.md)。
- daemon 先行：daemon 是唯一常驻后端，`mobe gui` 先确保 daemon，关闭 GUI 不停 daemon，登录与登出在原进程内
  换绑 principal（见 [gui-dev-mode](docs/guides/gui-dev-mode.md#login-logout-and-the-daemon)）。一个 home 永久绑定
  一个账号，换账号即换 home（见 [账号绑定迁移](docs/guides/migration-account-binding.md)）。
- macOS 原生壳与 CLI 共享脚本安装，只以用户级 `install.json` 为安装权威；启动、安装与初始化顺序见
  [桌面打包说明](packaging/clients/README.md#launch-install-and-initialization-contract)。

## 已知问题

开发或修 bug 前，先查 [docs/reference/known-problems.md](docs/reference/known-problems.md)。已登记且决定“不修 / 待测”的
问题不重复投入；新发现但暂不修的问题按该文件开头的格式登记，状态变化时更新原条目，不删除。

## 测试纪律

- **本地义务**：先跑直接覆盖改动的焦点测试（调用改动的全部测试文件，用 `git grep` 找调用方），再跑静态门
  （结构、模块边界 `--base-ref`、`uv run ruff check .`、inline `--strict`、contract-impact）。全量
  `uv run --with libcst==1.9.0 pytest tests/` 不要求在本地跑，由 CI 的四个 pytest 分片执行；CI 如何选套件见
  `scripts/ci/pytest_impact.py` 文件头，`gate` 对每个 PR 都跑 Ruff。
- GUI 改动另跑适用的 GUI 测试（`npm --prefix gui run test:unit` 及相关浏览器测试）。
- 行为变化必须有先失败再通过的测试；真实环境场景明确报告 PASS / FAIL / BLOCKED，不用 skip 冒充结论，
  未实测项写 UNKNOWN 或 BLOCKED。E2E 细则见 [mobe-e2e](.agents/skills/mobe-e2e/SKILL.md)。
- 测试产生的 home / socket / 端口 / 缓存必须与日常环境隔离（见 [网络隔离](docs/guides/network-isolation.md)）；
  **绝不读取、改写或清理生产 daemon、Lark App、凭据与用户级配置**。
- GUI 的 backend driver 由 launcher 决定，浏览器不能选择、不能自报可信身份；GUI/desktop 不创建第二份 durable inbox、
  业务会话或 turn 权威。unit/build 不能替代真实 backend、浏览器或完整功能等价验收。
- 主测试套件限定 `tests/`；`docs/notes` 与 evidence 中的历史复现不属于主 collector，不改写 WORM。

## GUI 单套界面约束

改 GUI 前读 [单套 GUI 规则](gui/docs/ui-development-standard.zh-CN.md#single-gui)、
[数据请求只有一条路径](gui/docs/ui-development-standard.zh-CN.md#single-request-path) 和
[共享页面入口映射](gui/docs/shared-ui-entry.zh-CN.md)。预览、正式 Web 和原生壳复用同一展示实现；数据只经 daemon request，
mock 数据只来自契约例子与 `gui/contract-mock`。例外清单只减不增，由 `gate` 的 gui-unit 以 PR base 为基线检查。
新增或迁移组件遵循 [前端组件规范](docs/guides/frontend-components.md)，交接按
[UI 交接模板](gui/docs/ui-change-handoff-template.zh-CN.md)。

## 对话正文只有一份

每个对话（含私聊、群和 Agent 对话）是一份成员共写的 Yjs（CRDT）文件，由 conversation 模块统一封装。
所有用到对话的功能只调用它的接口，不自己实现，也不导入它的内部文件。写之前先查
[接口表](docs/design/conversation-files-2026-12-24.md#接口各功能只说要做什么)；表里没有的先提出来补表。
发消息就是写进本机这份文件，由同步带到其他设备；不得新增逐条投递、替发送方选设备、另存正文副本或直接查投递队列的写法。
现有的只减不增，切换完成时清零，由 `gate` 的 `scripts/ci/check_conversation_writes.py` 检查。
检查失败时按提示改写法；确实需要例外，先在议题里说明，不要直接改账本。

## 提交与 PR

- 设计先行、PR 正文的各项声明（`Submitted-by:` 首行、`Issue:` 与 `Part-of:`/`Closes:`、`Design-PR:`、
  `Contract-Impact:`、`Skill-Impact:`、`Changelog:`）、变更片段 `docs/changelog/next/`、设计文档状态行、分支命名、ready 与合入、
  gh CLI 与不绕分支保护，唯一出处是 [CONTRIBUTING.md](CONTRIBUTING.md)。分支规则机器可读版是
  [`.github/git-flow.json`](.github/git-flow.json)。哪些检查阻断、哪些只提醒，见
  [d-ci-rewire](docs/reference/decisions.md#d-ci-rewire)。
- GitHub 上的 PR、评审与 CI 一律用 `gh` CLI（`gh pr create`、`gh pr view`、`gh run watch`）。
  `gh pr create --body`/`--body-file` 不套用 [PR 模板](.github/PULL_REQUEST_TEMPLATE.md)：先复制模板，
  填好再用 `--body-file` 提交，不要删掉其中的节（尤其 `## Architecture` 的五个键）。
- 做完、评审通过、检查全绿就合 dev，不按版本排期，也不为发版冻结 dev；版本由产品负责人从 dev 历史切分，见
  [CONTRIBUTING.md「做完就合 dev」](CONTRIBUTING.md#merge-when-done)。
- 需要分层的改动每条线一个 `intg/<line>` 集成分支，层在本地门通过后由线主直接合入，在有一段可用的
  成果或别的线依赖时开节点 PR 进 dev；操作见 [intg-workflow](.agents/skills/intg-workflow/SKILL.md)。公开 CI（`gate`、
  `contributing-rules`）对 base 为 dev 或 main 的 PR 触发。临时例外 [#3153](https://github.com/Hyprial/mobe/issues/3153)
  仅对 `intg/057-delivery` 开启同两项检查，该线须走 PR 和他人审批，详见[交付分支](docs/reference/ci-workflows.md#delivery-057)。
- 架构评审会读的 PR（改 `src/mobe/`、[声明的生成物](scripts/ci/architecture-review-generated.json) 或其清单，
  或带 replay 声明）正文须有 `## Architecture` 一节，含 `模块与公共面`、`边界账本`、`生成物`、`契约影响`、
  `actor turn 等待` 五个键，各写一行（可写「无」）；格式见 [PR 模板](.github/PULL_REQUEST_TEMPLATE.md)。
  手写 diff 超过 110,000 个序列化字符时不拆分，改按该节审查；评审以节点 PR 的实际 base 计算差异。
- 声明的生成物由同一 PR 的生成器复现，CI 核对字节一致。模块边界账本只能用
  `check_module_boundaries.py --write-pruned-baseline --base-ref <完整 SHA>` 剪除，不手改。
- 改名、搬迁、codemod 等机械改动提交 LibCST manifest，正文单独一行写
  `/architecture-review replay <仓库相对路径.json>`，见 [LibCST 工具链](docs/design/ast-migration-toolchain-2026-12-03.md#在-pr-中提交机械重放声明)。
- 改变 agent 操作方式（CLI 命令、参数或 skill）时同步相关 skill，见下文「Skills 与 hooks」。
- actor turn 阻塞等待账本 `scripts/ci/actor-turn-waits-baseline.json` 只出不进（[d-waits](docs/reference/decisions.md#d-waits)）。
  PR 新增 override 行时，architecture-review 报告与 `no-new-blocking-waits` status 置顶标「需 owner 确认」；
  看到该标记就停下转负责人，确认后才合，步骤见 [合入顺序](docs/guides/merge-procedure-pr-merge-guard.md#建议的合入动作顺序)。
  所有 gh 操作用同一个账号，这是约定，不是技术隔离。

## 失联韧性（第一原则）

本仓库的协作经过 agent 网络（人 → Lark → 协调者 → worker），**消息通道本身就是我们维护的产品**。
因此：任何关键信息——目标、决策、现场、证据——不得只存在于消息通道或某个 agent 的记忆里，
必须落仓库。长期目标与发版义务见 [ROADMAP.md](ROADMAP.md)（每条自含触发条件、执行命令、
红线与实测记录；失联时先读它）。验证三态纪律：BLOCKED 不是 PASS，skip 不是结论。

## 仓库布局纪律

- 产品源码根为 `src/mobe/`；共享网页 UI 为根 `gui/`。最小原生壳位于 `clients/native/`，负责窗口、单实例与监督
  `mobe gui` 子进程，macOS 壳还负责引导与 CLI 共享的脚本安装，并为所选 home 初始化服务。壳不写安装回执，
  不保存服务就绪状态，也不持有 GUI/backend/session/inbox 权威。旧 `src/gui/`、`app/src/` 与 `app/src-tauri/`
  不恢复（[d-legacy-gui](docs/reference/decisions.md#d-legacy-gui)）。
- 文档按 [docs/README.md](docs/README.md) 分桶，证据与复现材料归 `docs/notes/`（WORM，只追加）；脚本按
  [scripts/README.md](scripts/README.md) 分目录。设计与调查文档首行写状态行，规则见 docs/README.md。
- 根目录不新增 md 文件（白名单：README、ROADMAP、CHANGELOG、CONTRIBUTING、LICENSE、AGENTS.md、CLAUDE.md、GLOSSARY.md）。
- Python 源码按 [目标模块结构](docs/design/module-structure-target-2026-12-03.md#3-目标结构) 放在
  `kernel/`、`core/{app,engine,domain,runtime,edge}/`、`cli/` 与 `gui/`；`daemon` 指运行 `core/app` 的进程。
  `identity/daemon/biz/shell` 的 `interface.py` 只是旧公共面的兼容转发，新实现不放回旧包，收缩与删除见
  [d-forwarder-cli-residue](docs/reference/decisions.md#d-forwarder-cli-residue)。`src/mobe/error/` 存放共享线路错误词汇，
  不导入产品模块。CLI 入口是 `mobe.cli:main` 与 `mobe.cli.__main__`；`src/mobe/gui_build_hook.py` 负责 tailcat 与
  wheel 内置 GUI 资源/清单载荷。
- 本机 IPC（unix socket 与 Windows named pipe）一律走 `mobe.kernel.listen_local_ipc` / `connect_local_ipc`；
  平台层 `kernel/impl/manysys/` 之外不得出现 `AF_UNIX`（任何写法）、asyncio/socketserver 的 unix 端点或直接的
  named pipe 调用（`scripts/ci/check_windows_portability.py` W020，零基线）。
- 硬 CI 限制：产品源码根（含 `clients/native`）及 `tests/` 中，每个含代码目录最多 **7 个直接文件**（计入同目录
  文档/数据），每个代码文件最多 **1000 行**；活动 `scripts/`、`contract/`、`sidecar/` 另外执行 1000 行门，`sidecar/`
  中的 Go 包也执行 7 个直接文件门。完整范围、排除项与只出不进的基线见 `scripts/ci/check_structural_limits.py` 文件头。
- 根 `gui/` 的 TypeScript 业务模块由 `index.ts` 定义显式公共面，实现放在 `impl/`；跨 feature 只消费公共入口。
  规则与例外见 [GUI 模块边界](gui/docs/module-boundaries.md)。
- CLI 输出只经 `src/mobe/cli/output`：命令返回 `CliResult(data, render)`（流式为 `CliStream`），不自己
  `print`/`typer.echo`/写 stdout；`--json` 时 stdout 恰好一个 JSON 对象且必带 `ok`，`ok:false` 退出 1；进度、警告、
  确认走 stderr。kernel、core、error 及 identity/daemon/biz 转发壳不导入 typer、click、rich。设计见 [CLI 输出统一](docs/design/cli-output-unification-2026-10-04.md)，门禁见
  `tests/shell/cli/output/test_output_discipline.py`。

## 代码注释纪律

- 禁止新增行内注释；确需说明的代码背景写进文件头（shebang/encoding 之后、第一行代码之前的连续注释块）。
- docstring 保留；`# noqa`、`# type:`、`# pragma`、`// eslint-disable` 等工具指令不算注释。
- 存量注释随开发逐步消除，不要求一次性完成。
- `scripts/ci/check_inline_comments.py` 只看 PR diff 的新增行：`gate` 中只提醒（`::warning`），intg 本地门用
  `--strict` 阻断（[d-comments](docs/reference/decisions.md#d-comments)）。

## Skills 与 hooks

- `skills/mobe/`：公开的操作员 skill，是操作员 CLI 用法的唯一出处。
- `src/mobe/skills/`：随包分发的内置 skill（`mobe-ops` 只写运维细节并链接公开 skill；`mobe-agent` 写 agent 侧协议；
  第三方 skill 见 `THIRD-PARTY.md`）。
- `.agents/skills/mobe-e2e/`：daemon/provider/Lark/分发链路变更的 E2E 场景选择（发版必看，另见 ROADMAP.md）。
- `.agents/skills/mobe-workflow/`：PAC 派单工作流。
- `.agents/skills/intg-workflow/`：分层的线走 `intg/<line>` 集成分支、本地门后合层、节点 PR 进 dev 的流程。
- `.agents/skills/gui-workflow/`：GUI 业务线分工与工作方式；`.agents/skills/gui-style-correctness/`：GUI 样式核对。
- `.agents/hooks/`：uv 改写与分支名提醒两个 hook，Claude / Codex 共用，见该目录 README。

## 登录服务（BetterAuth）的改动放在独立仓库

BetterAuth 服务端（登录、签发、org.request 信箱等）不在本仓库，在内部 Forgejo 仓库
`Infrastructure` 组下的 BetterAuth 服务仓库（仓库名以 `-betterauth` 结尾）。

- 设计需要服务端能力时，先在该仓库查现状（源码、`README.md`、`docs/runbook.md`、已合入 PR），
  不在本仓库凭空设计一个“新服务端”。
- 服务端代码只改该仓库：PR 合入 `dev` 由 CI 自动部署 staging；合入 `main` 由 CI 自动部署生产。
  不涉及 D1 数据库变更的代码改动，可按此流程直接合入推送。
- 涉及 D1 schema 或数据迁移、Worker secret、域名或 DNS 的改动不在自动部署内，按该仓库
  `docs/runbook.md` 的手动流程执行，并先取得 owner 批准。
- 本仓库只放客户端实现与跨仓 wire 契约；契约文档写明对应的服务端仓库路径与 PR。

## 安全

凭据、生产状态、本机私有配置不入库；安全问题走维护者私有渠道，只附最小脱敏证据。
