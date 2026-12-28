# Contributing to mobe

感谢你改进 mobe。提交补丁前，请先说明问题、保持改动聚焦，并为行为
变化补上能够先失败再通过的测试。不要把凭据、生产状态或本机私有配置写入提交。

## 开发环境

项目要求 Python 3.12+ 和 Rust 1.93.1（经 [rustup](https://rustup.rs) 安装），依赖和命令由 uv 管理：

```sh
rustup toolchain install 1.93.1 --profile minimal
MOBE_BUILD_NATIVE=1 uv sync --extra test
uv run --with libcst==1.9.0 pytest tests/
uv run ruff check .
```

daemon 只有 native 一个 actor 后端。启动 daemon、运行 daemon 相关测试或 GUI 验收之前，必须先编译
`mobe._core.actors`；缺少它时 daemon 拒绝启动，不会自动改用别的后端。改动 `crates/` 后重跑第二条命令。
若已删除扩展而 `uv sync` 不重建，运行 `MOBE_BUILD_NATIVE=1 uv sync --reinstall-package mobe`。
只改文档或前端展示代码时可以不编译。

离线开发：联网时先执行一次下面的命令并完成一次 `uv sync`，之后设置 `CARGO_NET_OFFLINE=true` 和
`uv sync --offline` 即可在断网时重建。Rust 工具链本身也须事先装好。

```sh
rustup run 1.93.1 cargo fetch --locked --manifest-path crates/Cargo.toml
```

共享网页 UI 以根 `gui/` 为唯一主线，CLI 只公开 `mobe gui` 与 `mobe gui dev`；daemon 是唯一常驻后端。
启动、开发模式与退役项见 [docs/guides/gui-dev-mode.md](docs/guides/gui-dev-mode.md)，最小原生壳在
`clients/native/`，打包在 `packaging/clients/`。旧 `src/gui`、`app` 的退场与恢复范围见
[docs/design/gui-retirement-restore-ledger-2026-10-27.md](docs/design/gui-retirement-restore-ledger-2026-10-27.md)。

仓库提供的 [uv 命令 hook](.agents/hooks/README.md) 会避免 agent harness 误用
系统 Python。Claude Code 的项目级配置已经在 [.claude/settings.json](.claude/settings.json)
注册；Codex 的用户级配置片段和适用边界也写在同一份 hook 文档中。请复用这些
入口，不要在贡献中再维护一套等价脚本。

## 测试

- 本地先运行直接覆盖改动的焦点测试和静态门；全量 `uv run --with libcst==1.9.0 pytest tests/`
  由 CI 的 pytest 分片执行，Ruff 由 CI 对每个 PR 运行。本地义务与静态门清单见
  [AGENTS.md「测试纪律」](AGENTS.md#测试纪律)。
- 涉及跨实现协议时，运行 `./contract/run-all.sh --isolated-only`；需要真实环境的
  场景必须明确报告 PASS、FAIL 或 BLOCKED，不能用 skip 代替结论。
- daemon、provider、Lark 和分发链路的选择与证据要求见
  [.agents/skills/mobe-e2e/SKILL.md](.agents/skills/mobe-e2e/SKILL.md)。

测试产生的 home、socket、端口和缓存必须与日常环境隔离。不要读取、改写或清理
生产 daemon、Lark App、凭据与用户级配置。

### 隔离运行单条命令或计划

在可信检出中用普通账号、GNU Make、uv 和本地 Python 3.12 运行。先按下文配置宿主检查。`REF` 默认为
`HEAD`，只读取本地提交。运行器记录提交与树，导出一份没有 `.git` 的源码，忽略未提交改动。

```sh
export ISOLATED_PYTHON="$(uv python find --offline 3.12)"
make test-isolated REF=HEAD TIMEOUT=300 CMD='/usr/bin/true'
make test-isolated REF=HEAD TIMEOUT=300 PLAN=/path/to/plan.json
```

`CMD` 按 POSIX 引号拆词，管道、变量展开等需显式调用 `sh -c`。`PLAN` 接受字面参数，多步共用本次
源码与私有环境。步骤名用小写字母、数字和连字符，不能重名。实际退出码与 `expect`（默认 0，范围
0–123）不符时停止。例如下面的计划检查一次预期失败，再检查成功。

```json
{"steps":[{"name":"red","argv":["/usr/bin/false"],"expect":1},{"name":"green","argv":["/usr/bin/true"]}]}
```

- Linux 需要 `/usr/bin/bwrap` 和 `ISOLATED_GUARD`（受信任的站外可执行文件绝对路径）。运行器分别传入
  `before`、`after`，站点程序须只读核对四台受保护 VM 的名称、完整 ID、暂停状态和站点缺席名单，全部
  符合才返回 0。每次还检查根盘至少可用 100 GiB。测试进程在独立 PID 和网络命名空间内运行。
- macOS 需要 `/usr/bin/sandbox-exec`。默认关闭网络和进程派生，只开放工作目录写入与运行所需的只读路径。
  `ISOLATED_PORT` 可单独放行一个预留的非特权回环端口，`ISOLATED_CHILDREN=1` 可允许派生进程。两者
  均要求 `ISOLATED_GUARD`，`before` 与 `after` 检查端口独占等站点条件。开放派生时每步额外调用
  `depart <回执路径> <步骤名>`，核实所有后代离场才能返回 0。只运行已审查的命令，禁止脱离进程组。
- `ISOLATED_INPUTS` 可指向专用、无凭据的离线 tar 包，仅接受普通文件与目录。运行器解到票内只读路径，
  向测试导出该目录为 `ISOLATED_INPUTS`，其 `bin` 在 PATH 最前。不会在线补装依赖。
- `TIMEOUT` 默认 300 秒，范围 15–86400，包括准备、所有步骤及退场，预留 7–30 秒给退场。每阶段单独建
  进程组，超时或残留进程触发 TERM、KILL 和离场检查。运行器超时返回 124，基础设施异常通常返回 125。
  Make 会转换非零退出码。按打印的 `RUN` 路径查 `evidence/result.json` 中的实际退出码与每阶段原始日志。
- 站外设置 `ISOLATED_FINALIZE` 为可信验收程序绝对路径，按顺序接收证据目录和工作目录。先归档日志，
  独立核清进程、锁和适用的挂载、套接字及 VM，再返回 0 授权自动清理 `work`。未配置或未获批准时
  保留现场。事后可设置同一验收程序执行 `make clean-isolated RUN=/path/printed/by/runner`。证据留在
  本票私有目录，按需去敏后再分享，参数和日志中不得写入凭据。

## 分支模型

人和 agent 共用的机器可读规定位于 [`.github/git-flow.json`](.github/git-flow.json)，
CI planner 实际读取它。参见 [dev-first PR 规则](docs/guides/dev-source-branch-rule.md)
和 [CI 工作流与必需检查](docs/reference/ci-workflows.md)。

| 分支 | 用途 | 接受的 PR 来源 |
| --- | --- | --- |
| `dev` | 唯一集成主线；从已验证的固定 SHA 选择发布候选 | 完成的功能、修复、文档、CI 与集成 PR |
| `intg/<主题>` | 一条工作线的集成分支，由线主维护；层在本地门通过后直接合入，在有一段可用的成果或别的线依赖时开节点 PR 进 dev | 不逐层收 PR；节点 PR 以 dev 为目标，跑完整 CI 后按下文「合入」由合并值守合入 |
| `release/v<版本>` | 从 GitHub 签名的 dev 切点做发版前人工检查，仅回摘已进 dev 的本版必修重大缺陷，保留祖先回流 dev | 不接收功能 PR |
| `main` | 保留历史发布祖先；push 不再触发正式发布 | 按发布维护需要处理 |

功能分支命名为 `<type>/<slug>`（如 `feat/…`、`fix/…`、`docs/…`），完成后以 dev 为
目标；WIP retarget 后仍保持 Draft。发布候选必须更新对应版本的 CHANGELOG，并使用
不可变 `v<VERSION>` tag；stable 由正式发布链推进，详见 [发布规则](docs/guides/release-rules.md)。

<a id="merge-when-done"></a>
### 做完就合 dev，版本由产品切分

- **做完就合。** 改动完成、评审通过、检查全绿就合进 `dev`，不等版本，也不为发版停止合入或冻结 `dev`。
- **排期只看依赖和轻重。** 议题、PR、设计和汇报里不写“放到某个版本”，也不替产品决定哪项进哪个版本。
- **版本由产品负责人切分。** 从 `dev` 历史或符合[发布规则](docs/guides/release-rules.md)的受审 RC 分支头选一个完整检查全绿的提交出包，发布说明按选中的提交写。
- **`dev` 随时能出包。** 还不能给用户用的部分，放在默认关闭的开关后面再合，接通并验证后另开 PR 打开。
- **新旧版本会互相连不上的改动，合入前先告诉产品负责人**，并在 PR 正文写明从哪个提交起需要一起升级。

评审、检查，以及签名、凭据和发布的批准要求不变。

## 设计先行

需要设计时，先开一个父 Issue 讨论整个需求。在 GitHub 的 **Sub-issues** 中先挂齐本仓的
设计和实现子议题，各至少一个。每个子议题只选 `design`、`impl` 中的一个标签，可加其他分类标签。
不要用任务列表、正文链接或标签代替原生父子关系。在 `design` 子议题里链接单独的设计 PR，
等它合入 `dev` 再实现。多层改动按依赖顺序通过 `intg/<line>` 集成，按上表在节点开 PR 进 `dev`。

### PR 正文怎么写

正文第一个非空行必须是 `Submitted-by: agent:<URI>`（提交者身份；PR 作者账号可能共用），
`contributing-rules` 检查，格式见 [PR 模板](.github/PULL_REQUEST_TEMPLATE.md)。

进 `dev` 的每个 PR 只推进一个目标，不能直接填父议题。正文末尾写 `Issue: #n`，另起一行写
`Part-of: #n`（还有后续交付）或 `Closes: #n`（最后一次交付），二选一，编号必须相同。
不要在正文或提交中另加自动关闭关键字。引用用本仓实际编号，不要放在引文、注释或代码块里。

例如父议题 #1313 下，设计 PR #1317 只完成 `design` 子议题 #1314：

```text
Issue: #1314
Closes: #1314
```

若 `impl` 子议题 #1315 分两次交付，第一次写：

```text
Design-PR: #1317
Issue: #1315
Part-of: #1315
```

最后一次保留前两行，把第三行换成 `Closes: #1315`。尽早开草稿 PR，写清目标。

### 校验与豁免

`contributing-rules` 在开 PR、推送、重开或编辑标题和正文时核验引用，不判断工作是否拆得合适。
Issue 可已关闭，不能用 PR 编号代替。只改文档且在 `docs/design/` 新增或更新设计文档的是设计 PR，
必须引用 `design` 子议题。其余 PR 对应 `impl`，包括实现时顺带更新设计文档。

- 标题类型为 `feat`、`refactor`、`design-implementation`，或改动 `src/`、`gui/src/`、
  `sidecar/`、`clients/`、`contract/` 的开发 PR 必填 `Design-PR:`，指向已合入 `dev`
  且在 `docs/design/` 新增或更新文档的 PR。
- 纯修复（`fix:`）、测试（`test:`）、CI（`ci:`）、杂务（`chore:`）、纯文档和其他非开发 PR
  免填 `Design-PR:`。免填且未引用设计的非设计 PR（如小修复）可用 `impl` 子议题，也可直接指向
  没有父、没有子、没有这两种标签的普通 Issue；仍须写 `Issue:` 和一行交付声明。
- 按 [Git flow](.github/git-flow.json) 从本仓库 `release/*` 回流 `dev` 的发布准备 PR 全部免填。

**过渡规则**：以 #1320 在 GitHub 的实际合入时间为界。之后创建的 PR 强制执行交付声明、
关闭关键字和子议题规则。此前或同一秒创建的 PR 即使推送、编辑或重开，违反这些新增规则也只警告，
仍须满足原有 `Issue:` 与 `Design-PR:` 要求。仅靠过渡规则放行时，本仓工作流不自动关闭议题；
GitHub 原生关闭关键字仍可能生效。不批量迁移旧议题。

### 合入和进度

`Part-of` 合入不关议题，`Closes` 合入关闭指定目标。所有直接子议题关闭后才关闭父议题，
重开子议题也重开父议题。看板同步按[汇总契约](docs/design/sub-issue-rollup-2026-12-19.md#同步端契约)
判断：全部关闭为 Done；部分已关或有开放 PR（含草稿）为 In progress；否则为 Todo。
这是同步端的约定，本仓自动化只写 GitHub Issue，不直接写看板。

## 提交与 Pull Request

1. 从目标分支的新 head 建立短分支（`<type>/<slug>`，type 用 conventional commit 类型，或 `intg` 等工作分支前缀，全表见
   [hook 说明](.agents/hooks/README.md)），保持每个提交可读、可测试。
2. 在 PR 正文说明动机、改动、验证命令和实测结果；未测项显式写 UNKNOWN 或 BLOCKED。
3. 若改变 agent 操作方式（CLI 命令、参数或 skill），同步相关 skill，并在正文写一行
   `Skill-Impact: updated` 或 `Skill-Impact: not-needed: <理由>`。`contributing-rules` 只提醒，不阻断。
4. 若改动改变已发布字段（JSON 键、诊断字段、事件名、错误码）的语义，同步
   contract/ 下引用它的文件；确不同步时在 PR 正文写一行
   `Contract-Impact: <为什么这次放行是安全的>`。`contributing-rules` 按 PR 自身增量逐字判定
   （scripts/verify/check_contract_impact.py），不满足即红。
5. <a id="changelog"></a>面向用户的改动（使用 CLI、GUI、桌面或手机应用、安装与升级时能察觉的变化）在
   `docs/changelog/next/` 下加一个片段文件 `<名称>.<added|changed|fixed|removed>.md`，写法见
   [说明](docs/changelog/README.md)，不直接改 CHANGELOG.md：写给用户看，
   末尾带 PR 号，如 `（#1459）`。不面向用户的改动不写；改了产品路径但不需要时在正文写
   `Changelog: not-needed: <理由>`。`contributing-rules` 只提醒，不阻断；发版时汇总成版本节。
6. 实现设计或调查文档描述的行为时，在同一 PR 更新该文档的状态行，规则见 [docs/README.md](docs/README.md#status-line)。
7. 进 `dev` 的 PR 在 `gate` 对最新 head 为 success 后，由负责人（或经其授权的协调者）发 ready 评论，再由合并值守
   合入；作者不合自己的 PR。只有签名、凭据和发布相关的 workflow 改动须负责人本人合入。
8. 不自行绕过分支保护，不把 PR 绿等同于合并后目标分支也绿。

GitHub 上的 PR、评审和 CI 操作用 `gh` CLI（`gh pr create`、`gh pr view`、`gh run watch` 等），
分支规则见 [docs/guides/github-branch-rules.md](docs/guides/github-branch-rules.md)；PAC 派单工作流
遵循 [.agents/skills/mobe-workflow/SKILL.md](.agents/skills/mobe-workflow/SKILL.md)。

## 报告安全问题

安全问题不要附带真实凭据或生产数据。请通过维护者指定的私有渠道报告，并只提供
复现所需的最小、已脱敏证据。
