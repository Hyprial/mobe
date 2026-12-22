# GitHub 分支规则与团队权限

分支规则模板见 `.github/rulesets/`。线上以 GitHub 实际生效的规则为准。
仓库中的 JSON 不会随合并自动应用。团队与初次启用步骤沿用 2026-11-25 的建议稿。

## 在 dev 启用 contributing-rules

已完成。2026-12-21 用 `gh api repos/{owner}/{repo}/rules/branches/dev` 回读：`dev` 要求
`gate`、`no-new-blocking-waits`、`contributing-rules` 三项，`main` 只要求 `gate`，与下方「规则」表一致。
以下是当时的切换顺序，保留作记录，也是回滚时的参考。

2026-12-17 核对时，`dev` 要求 `gate`、`actor-turn-waits`（GitHub Actions，应用 ID 15368；
后改名为 `no-new-blocking-waits`，见下节），`main` 只要求 `gate`。两者均未要求旧名 `pr-hygiene`。

1. 先合入 `contributing-rules.yml`。检查每个开放 PR 的当前 head 是否出现
   `contributing-rules`，列出缺少引用或检查失败的非草稿 PR，通知作者。
   旧 PR 编辑标题或正文会重新检查，存在合并冲突时需先解决冲突。
2. 确认新检查能正常产生后，在现有 `dev` 规则集的必需检查中仅追加
   `contributing-rules`。保留原有检查、来源绑定和其他设置。不要整份导入覆盖，也不改 `main`。
3. 用 `gh api repos/{owner}/{repo}/rules/branches/dev` 回读生效的三项检查。
   若需回滚，先撤销新增的必需项，再回退工作流。

## 阻塞等待检查改名

2026-12-17，PR #1176 合入后，
架构评审（`gh run view 50004701199`）在 PR #1177 的同一头提交上
发布了新旧两个等待状态。核对两者一致后，dev 规则将旧名替换为 `no-new-blocking-waits`，
保留 GitHub Actions 来源绑定（15368）。其他必需项和 main 规则不变。
合入后由 `gate.yml` 的 `actor-turn-audit` 检查账本增长，状态来源仍须是 dev 上的
`architecture-review.yml`。详见 [CI 工作流与必需检查](../reference/ci-workflows.md)。

## 团队与仓库角色

组织里已有三个团队。本文假设它们的 slug 是 `dev`、`prod`、`operator`；若不同，改
`.github/CODEOWNERS` 里的名字。

| 团队 | 仓库角色 | 能做什么 | 不能做什么 |
| --- | --- | --- | --- |
| Dev（开发） | Write | 推分支、开 PR、评审并批准、合并已满足规则的 PR | 直接推 `dev`/`main`、强推、删受保护分支、动版本 tag、改仓库设置 |
| Prod（产品） | Triage | 管理 issue 与 PR 的标签、指派、关闭与重开；评论和评审 | 推代码；其批准不计入必需的批准数 |
| Operator（运营） | Triage | 同上 | 同上 |
| 组织管理员 | Admin | 仓库设置、规则、发布 tag | — |

Triage 角色的评审意见可见，但 GitHub 只把有写权限者的批准计入必需批准数。`CODEOWNERS`
里列出的团队也必须有写权限才会被自动请求评审并生效；Prod 与 Operator 在其中出现的
几条路径（产品文档、指南、README、CHANGELOG）因此只起“通知”的作用。若希望产品对这些
路径的批准具有约束力，需要把 Prod 的角色提到 Write。

## 规则

规则以 ruleset 的形式存放在 `.github/rulesets/`，可在仓库 Settings → Rules → Rulesets →
New ruleset → Import a ruleset 逐个导入。

| 文件 | 对象 | 规则 |
| --- | --- | --- |
| `dev.json` | `dev` | 只能经 PR 合入，常规批准数为 0，有新提交时旧批准失效，评审对话须全部解决，必需检查 `gate`、`no-new-blocking-waits`、`contributing-rules`，禁止强推与删除 |
| `main.json` | `main` | 需要 1 个批准，要求 code owner 批准，必需检查只有 `gate`，其他同上 |
| `version-tags.json` | `v*` tag | 创建、移动、删除都只允许组织管理员（版本 tag 不可变） |
| `track-tags.json` | `stable`、`nightly`、`internal` tag | 创建、移动、删除只允许组织管理员 |

绕过：分支规则只给组织管理员“仅限 PR”的绕过（可以在没有他人批准时合并自己的 PR，
仍不能直接推送）；tag 规则给组织管理员完全绕过。没有给任何团队绕过权。

没有采用的常见规则及原因：

- **要求分支与 `dev` 同步后才能合并**：本仓库合并频率高（切换前约每天 30 个 PR/issue），
  这条会让每个 PR 在合并前反复重跑。
- **要求线性历史**：仓库一直用 merge commit。
- **要求签名提交**：agent 的提交目前没有签名能力。

## 需要先知道的后果

- **`dev` 的常规合并无需另一个账号批准。** `required_approving_review_count` 为 0，
  仍须按 [合入流程](../../CONTRIBUTING.md#提交与-pull-request) 确认当前提交、通过三项必需检查并解决全部评审对话。
  常规合并不使用管理员绕过。只有负责人在该 PR 上书面批准时才可强制合入。
  `main` 仍要求有写权限的其他账号批准。
- **`gate` 是必需检查。** 它由 `.github/workflows/gate.yml` 提供。在该 workflow 合入 `dev`
  且变绿之前导入 `dev.json`，所有 PR 都无法合并。
- 切换时迁来的 PR 分支没有这个 workflow，需要先合入最新的 `dev` 才会产生 `gate` 检查。

## 启用步骤（组织管理员）

1. 团队授权：仓库 Settings → Collaborators and teams，加入 Dev（Write）、Prod（Triage）、
   Operator（Triage）。
2. 默认分支：Settings → General，把默认分支从 `main` 改为 `dev`。
3. 等最小合并门的 PR 合入且 `gate` 在 `dev` 上为绿。
4. 导入 `version-tags.json`、`track-tags.json`（这两个不依赖 `gate`，可以先导）。
5. 新仓库确认各项检查都能产生后再导入分支规则。已有规则集按上面的切换步骤原地更新。
6. Settings → Actions → General：Fork pull request workflows 设为“Require approval for all
   external contributors”；Workflow permissions 设为只读。
7. Settings → Code security：开启 secret scanning 与 push protection。

## 未验证

- 新仓库直接导入模板的结果为 UNKNOWN。
- 团队 slug 是假设的。
- 免费方案下公开仓库对这些规则与绕过设置的支持，以导入时的界面为准。
