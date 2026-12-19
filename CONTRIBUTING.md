# Contributing to mobe

感谢你改进 mobe。提交补丁前，请先说明问题、保持改动聚焦，并为行为
变化补上能够先失败再通过的测试。不要把凭据、生产状态或本机私有配置写入提交。

## 开发环境

项目要求 Python 3.12+，依赖和命令由 uv 管理：

```sh
uv sync --extra test
uv run --with libcst==1.9.0 pytest tests/
uv run ruff check .
```

旧独立 GUI（`src/gui`）与旧 Tauri 外壳（`app`）已退场，仓库里不再有；共享网页 UI
以根 `gui/` 为唯一主线。CLI 只公开裸 `mobe gui`
（先 `npm run build`，再由 Python 会话 host 提供 `gui/dist`）和 `mobe gui dev`（Vite 热更新，
Python 会话 host 反向代理 Vite dev server），在包含
`gui/package.json` 的源码 checkout 内运行；`mobe gui dev` 可用 `--gui-home` 或
`MOBE_DEV_GUI_HOME` 指向另一个工作树的 `gui/`。`dev` 等价于 `--with-dev-tools --live-source`
两个独立开关（开发工具层、源码热更新），详见 `docs/guides/gui-dev-mode.md`。它经 admission 接入真实 daemon：会话 host 在自己的进程内提供 `request_http`
（安装态与源码态同由 Python 会话 host 承载，已无 Node host，`mobe gui` 只起一个 Python 子进程），
不恢复旧 Python Web/backend。daemon 是唯一常驻后端：`mobe gui` 在 home 的每种状态下都先确保
daemon（前提：home 目录已存在且为私有，否则先报 `GUI_HOME_NOT_INITIALIZED` / `GUI_HOME_UNSAFE`），关闭 GUI 不停 daemon，登录与登出在原 GUI 进程内换绑 principal。最小原生壳在 `clients/native/`，
打包在 `packaging/clients/`。操作契约见
[docs/guides/gui-dev-mode.md](docs/guides/gui-dev-mode.md)，退场与恢复范围见
[docs/design/gui-retirement-restore-ledger-2026-10-27.md](docs/design/gui-retirement-restore-ledger-2026-10-27.md)。

仓库提供的 [uv 命令 hook](.agents/hooks/README.md) 会避免 agent harness 误用
系统 Python。Claude Code 的项目级配置已经在 [.claude/settings.json](.claude/settings.json)
注册；Codex 的用户级配置片段和适用边界也写在同一份 hook 文档中。请复用这些
入口，不要在贡献中再维护一套等价脚本。

## 测试

- 先运行直接覆盖改动的焦点测试，再运行 `uv run --with libcst==1.9.0 pytest tests/` 全量套件。
  全套包含一次性迁移工具测试；LibCST 的 pin 来自 `scripts/refactor/pyproject.toml`，
  `--with` 为临时工具叠加，不进入产品依赖或根锁文件。
- 交付前运行全仓 `uv run ruff check .`。
- 涉及跨实现协议时，运行 `./contract/run-all.sh --isolated-only`；需要真实环境的
  场景必须明确报告 PASS、FAIL 或 BLOCKED，不能用 skip 代替结论。
- daemon、provider、Lark 和分发链路的选择与证据要求见
  [.agents/skills/mobe-e2e/SKILL.md](.agents/skills/mobe-e2e/SKILL.md)。

测试产生的 home、socket、端口和缓存必须与日常环境隔离。不要读取、改写或清理
生产 daemon、Lark App、凭据与用户级配置。

## 分支模型

人和 agent 共用的机器可读规定位于 [`.github/git-flow.json`](.github/git-flow.json)，
CI planner 实际读取它。参见 [dev-first PR 规则](docs/guides/dev-source-branch-rule.md)
和 [CI 工作流与必需检查](docs/reference/ci-workflows.md)。

| 分支 | 用途 | 接受的 PR 来源 |
| --- | --- | --- |
| `dev` | 唯一集成主线；从已验证的固定 SHA 选择发布候选 | 完成的功能、修复、文档、CI 与集成 PR |
| `intg/<主题>` | 一条工作线的集成分支，由线主维护；层在本地门通过后直接合入，只在里程碑、别的线依赖或发版切点开节点 PR 进 dev | 不逐层收 PR；节点 PR 以 dev 为目标，跑完整 CI 后由协调者合入 |
| `release/v<版本>` | 历史发布线保留祖先；新建时仅承载发布准备 WIP，回流 dev | 不继续接收功能 PR |
| `main` | 保留历史发布祖先；push 不再触发正式发布 | 按发布维护需要处理 |

功能分支命名为 `<type>/<slug>`（如 `feat/…`、`fix/…`、`docs/…`），完成后以 dev 为
目标；WIP retarget 后仍保持 Draft。发布候选必须更新对应版本的 CHANGELOG，并使用
不可变 `v<VERSION>` tag；stable 由正式发布链推进。0.5.5.4 收敛期间 internal 与正式
发布写入保持冻结，详见 [发布规则](docs/guides/release-rules.md) 和
[dev 来源分支规则](docs/guides/dev-source-branch-rule.md)。

## 设计先行

需要设计时，先开一个父 Issue 讨论整个需求。在 GitHub 的 **Sub-issues** 中先挂齐本仓的
设计和实现子议题，各至少一个。每个子议题只选 `design`、`impl` 中的一个标签，可加其他分类标签。
不要用任务列表、正文链接或标签代替原生父子关系。在 `design` 子议题里链接单独的设计 PR，
等它合入 `dev` 再实现。多层改动按依赖顺序通过 `intg/<line>` 集成，按上表在节点开 PR 进 `dev`。

### PR 正文怎么写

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

1. 从目标分支的新 head 建立短分支，保持每个提交可读、可测试。
2. 在 PR 正文说明动机、改动、验证命令和实测结果；未测项显式写 UNKNOWN 或 BLOCKED。
3. 若改变可分发的 agent 操作方式，说明 Skill-Impact，并同步相关 skill。
4. 若改动改变已发布字段（JSON 键、诊断字段、事件名、错误码）的语义，同步
   contract/ 下引用它的文件；确不同步时在 PR 正文写一行
   `Contract-Impact: <为什么这次放行是安全的>`。CI 的 contract-impact 门
   按 PR 自身增量逐字判定（scripts/verify/check_contract_impact.py）。
5. 不自行绕过分支保护，不把 PR 绿等同于合并后目标分支也绿。

GitHub 上的 PR、评审和 CI 操作用 `gh` CLI（`gh pr create`、`gh pr view`、`gh run watch` 等），
分支规则见 [docs/guides/github-branch-rules.md](docs/guides/github-branch-rules.md)；PAC 派单工作流
遵循 [.agents/skills/mobe-workflow/SKILL.md](.agents/skills/mobe-workflow/SKILL.md)。

## 报告安全问题

安全问题不要附带真实凭据或生产数据。请通过维护者指定的私有渠道报告，并只提供
复现所需的最小、已脱敏证据。
