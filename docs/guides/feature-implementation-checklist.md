# 功能实现检查清单

当前状态：已由 #1514 实现

实现一个功能时按顺序逐项核对。本清单只列出要做的事和规则的唯一出处，不复述规则；规则改动只改出处，
清单里的链接不变。出处之间有冲突时，以决策索引为准，并在同一 PR 修正出处。

## 1. 开工前

- [ ] 查 [决策索引](../reference/decisions.md)：这个行为有没有现行决定、已退役的旧决定或待定问题。
- [ ] 查 [已知问题](../reference/known-problems.md)：有没有已登记、决定“不修 / 待测”的同类问题。
- [ ] 查 [GLOSSARY.md](../../GLOSSARY.md)：用到的术语有没有既定说法；新公开术语在同一 PR 进表。
- [ ] 找对应的用户旅程，写法与范围见 [用户旅程](../design/user-journey/README.md)。
- [ ] 需要设计时，按 [设计先行](../../CONTRIBUTING.md#设计先行) 挂齐父议题与 `design`、`impl` 子议题，设计 PR 合入后再实现。
- [ ] 需要分层或多人协作时，按 [intg-workflow](../../.agents/skills/intg-workflow/SKILL.md) 开集成分支。
- [ ] 从 `dev` 的新 head 建分支，命名见 [CONTRIBUTING.md「提交与 Pull Request」](../../CONTRIBUTING.md#提交与-pull-request)。

## 2. 写代码时

- [ ] 业务逻辑放在 daemon，CLI 与 GUI 只发请求和呈现：[d-gui-scoped](../reference/decisions.md#d-gui-scoped) 与
      [目标模块结构](../design/module-structure-target-2026-12-03.md#3-目标结构)。
- [ ] Python 模块位置、公共面与边界：[AGENTS.md「仓库布局纪律」](../../AGENTS.md#仓库布局纪律)。
- [ ] CLI 输出与 `--json` 形状：[CLI 输出统一](../design/cli-output-unification-2026-10-04.md)。
- [ ] 改了已发布字段（JSON 键、诊断字段、事件名、错误码）：同步 `contract/`，见
      [contract/README.md](../../contract/README.md)。
- [ ] GUI：[单套 GUI](../../gui/docs/ui-development-standard.zh-CN.md#single-gui)、
      [数据请求只有一条路径](../../gui/docs/ui-development-standard.zh-CN.md#single-request-path)、
      [共享页面入口映射](../../gui/docs/shared-ui-entry.zh-CN.md)、[前端组件规范](frontend-components.md)、
      [GUI 模块边界](../../gui/docs/module-boundaries.md)、[启动与开发模式](gui-dev-mode.md)。
- [ ] 本机 IPC、平台分支与 Windows 可移植性：[AGENTS.md「仓库布局纪律」](../../AGENTS.md#仓库布局纪律) 与
      [PR 模板 Checklist](../../.github/PULL_REQUEST_TEMPLATE.md)。
- [ ] 不新增行内注释：[AGENTS.md「代码注释纪律」](../../AGENTS.md#代码注释纪律)。
- [ ] 不读、不改生产 daemon、凭据与用户级配置：[AGENTS.md「测试纪律」](../../AGENTS.md#测试纪律)。
- [ ] 登录服务端能力在独立仓库：[AGENTS.md「登录服务」](../../AGENTS.md#登录服务betterauth的改动放在独立仓库)。

## 3. 测试

- [ ] 行为变化有先失败再通过的测试，测试环境与日常环境隔离：[AGENTS.md「测试纪律」](../../AGENTS.md#测试纪律)。
- [ ] 本地跑焦点测试与静态门（结构、模块边界 `--base-ref`、Ruff、inline `--strict`、contract-impact），
      全量 pytest 交给 CI：同上。
- [ ] GUI 改动跑适用的 GUI 测试；改了真实链路（daemon、模型服务、Lark、分发）按
      [mobe-e2e](../../.agents/skills/mobe-e2e/SKILL.md) 选场景。
- [ ] 结果写 PASS / FAIL / BLOCKED，未测写 UNKNOWN，skip 不算结论。

## 4. 同一 PR 里要一起改的

- [ ] 新决定或变更的决定：[决策索引](../reference/decisions.md)。
- [ ] 新术语：[GLOSSARY.md](../../GLOSSARY.md)。
- [ ] CLI 命令或参数变了：同步 [公开 skill](../../skills/mobe/SKILL.md)（操作员命令的唯一出处），运维细节变了再同步
      `src/mobe/skills/mobe-ops`（[d-skills-home](../reference/decisions.md#d-skills-home)）。
- [ ] 功能改变了用户旅程：按 [用户旅程](../design/user-journey/README.md) 的规则更新。
- [ ] 面向用户的改动：在 `docs/changelog/next/` 加一个片段文件，见 [CONTRIBUTING.md 第 5 条](../../CONTRIBUTING.md#changelog)。
- [ ] 实现了设计或调查文档中的行为：更新该文档的 [状态行](../README.md#status-line)。
- [ ] 新发现但暂不修的问题：登记 [已知问题](../reference/known-problems.md)。

## 5. 开 PR 与合入

- [ ] 正文按 [PR 模板](../../.github/PULL_REQUEST_TEMPLATE.md) 和
      [CONTRIBUTING.md「PR 正文怎么写」](../../CONTRIBUTING.md#pr-正文怎么写)：`Submitted-by:` 首行，`Issue:` 与
      `Part-of:`/`Closes:`，需要时 `Design-PR:`，以及 `Skill-Impact:`、`Contract-Impact:`、`Changelog:` 声明。
- [ ] 改 `src/mobe/` 或声明的生成物时写 `## Architecture` 一节：[AGENTS.md「提交与 PR」](../../AGENTS.md#提交与-pr)。
- [ ] 推送后看 `gate` 与 `contributing-rules`；哪些检查阻断、哪些只提醒，见
      [d-ci-rewire](../reference/decisions.md#d-ci-rewire)。
- [ ] `gate` 对最新 head 为 success 后等 ready 评论，由合并值守合入：
      [CONTRIBUTING.md「提交与 Pull Request」](../../CONTRIBUTING.md#提交与-pull-request)；看到「需 owner 确认」时停下，
      见 [合入顺序](merge-procedure-pr-merge-guard.md#建议的合入动作顺序)。
