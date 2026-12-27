# CI 工作流与必需检查

## 合入 dev 前看哪三项

- **`gate`** 汇总静态检查、Python 分片、GUI 和合入审计。看失败子作业的日志定位问题。只编辑 PR 标题或正文不会重跑它。
- **`no-new-blocking-waits`** 检查 actor 处理一次任务时是否新增阻塞等待。PR 的 `gate` 排队时触发架构评审。评审对当前头提交先发布 `pending`，等待检查结束后立即发布结论。模型继续运行时，等待检查可已有结论。出现「需 owner 确认」时，按 [合入流程](../guides/merge-procedure-pr-merge-guard.md) 处理。`actor-turn-audit` 是合入后核验等待账本增长的作业。旧 PR 缺少此状态时，推送新提交或对该 PR 重新运行架构评审。仅编辑正文不会补发此状态。
  - 等待扫描由评审任务用 dev 上的可信代码扫描合并提交。运行时守卫和生成物复现由必需检查 `gate` 核验。
  - 改了 `gate.yml` 的 PR 按[结构比较](../design/gate-review-scope-2026-12-22.md)：只新增普通静态检查或独立任务时走正常路径。
  - 提示 `gate.yml is older than dev` 时，变基并重跑 gate。
  - 提示 `gate protected parts changed by this PR` 时，须由负责人合入。
- **`contributing-rules`** 核验提交身份、适用的架构说明和[设计与讨论引用](../../CONTRIBUTING.md#设计先行)。补齐正文并保存即可重查。若只改了目标分支，推送新提交或关闭再重开 PR 以触发两套工作流。

表中必需项指分支规则直接要求的检查。`main` 只要求 `gate`。合入前可用
`gh pr checks <编号> --required` 查看实际结果，规则变更顺序见[分支规则](../guides/github-branch-rules.md)。

<a id="delivery-057"></a>
## 0.5.7 交付分支

仅 `intg/057-delivery` 临时启用两项 PR 检查（[#3153](https://github.com/Hyprial/mobe/issues/3153)）。
从最新交付提交建短分支，只挑本任务的修改。交付线须包含基线 `5fcb7136c98062f93937beb51e89a64ff8a55561`。
在 PR 末尾按 [CONTRIBUTING](../../CONTRIBUTING.md#设计先行) 引用 [0.5.7](https://github.com/Hyprial/mobe/milestone/1)
里的具体任务。发版总表 #3139 不能代替任务。保留设计要求，禁止合并提交，落后时用 rebase 后重测。
仅变更目标分支时须重开 PR 或推送新提交。只变更 Issue 的里程碑时须重跑 `contributing-rules`。

审批人合入前复核任务仍在本版、差异只含获准的修复、结果对应最新提交。检查无法判断需求是否满足。
确认两项检查均已在该线实际返回后再设为必需。该线不推进下载轨道，不自动关闭任务。
结束时先移除该线必需检查，再撤回本项临时配置。正式候选仍须满足[发版规则](../guides/release-rules.md)。

## 工作流清单

共 28 个。文件名链接到触发条件和具体路径。定时均为每日 UTC 时间。「派发」指
`workflow_dispatch`，可由人或获准的工作流发起。最后一栏列出按工作流名、文件名或运行名
触发、查验或选路的工作流和脚本，省略测试夹具及注释。「无」表示没有找到这样的调用方。

| 工作流 | 用途 | 触发条件 | 必需检查 | 按名称依赖它的工作流或脚本 |
| --- | --- | --- | --- | --- |
| [gate.yml](../../.github/workflows/gate.yml) | 检查代码和测试，汇总合入结果 | 目标为 dev、main、intg/057-delivery 的 PR 新建、推送、重开，或推送至 dev、main | dev、main 和交付分支的 `gate` | `architecture-review.yml` 监听 `requested`，`internal-track.yml` 监听 `completed`。另有 `pytest_impact.py`、`nightly_auto.py`、`nightly_promote.py` |
| [architecture-review.yml](../../.github/workflows/architecture-review.yml) | 对 PR 头提交发布阻塞等待判定和独立的架构评审结果 | PR 的 `gate` 排队，或在 dev 派发。PR 新评论中的 `/architecture-review accept` 仅处理可解释的架构意见 | dev 的阻塞等待状态，见上文。评审作业本身不在必需项中 | `gate.yml` 的 `actor-turn-audit` 经 `actor_turn_audit.py` 查验运行来源 |
| [contributing-rules.yml](../../.github/workflows/contributing-rules.yml) | 核验 PR 标题、正文和引用 | 目标为 dev、main、intg/057-delivery 的 PR 新建、推送、重开或编辑标题、正文 | dev 和交付分支的 `contributing-rules` | 无 |
| [sub-issue-merge.yml](../../.github/workflows/sub-issue-merge.yml) | 只读通知，不检出 PR 代码 | 目标 dev 的 PR 关闭，仅合入时执行 | 否 | `sub-issue-rollup.yml` 监听 `Sub-issue merge`，`sub_issue_rollup.py` 核对路径、PR 编号和合并提交 |
| [sub-issue-rollup.yml](../../.github/workflows/sub-issue-rollup.yml) | 从 dev 核实最终交付，关闭目标并按所有直接子议题汇总父议题 | 合入通知完成，或 Issue 关闭、重开 | 否 | 无 |
| [feedback-dispatch.yml](../../.github/workflows/feedback-dispatch.yml) | 转发反馈变动，独立于议题关闭逻辑 | Issue 变动、新评论或本仓 PR 状态及正文变动 | 否 | 无 |
| [desktop-visual.yml](../../.github/workflows/desktop-visual.yml) | 在 macOS 检查桌面 WebView 显示并保存证据 | 19:37 或派发，限 dev | 否 | 无 |
| [magpie-accounts.yml](../../.github/workflows/magpie-accounts.yml) | 检查 Magpie 账号接入只执行创建操作 | PR 涉及账号适配、接口、检查器或工作流，不限目标分支。也可派发 | 否 | 无 |
| [mobile-guard.yml](../../.github/workflows/mobile-guard.yml) | 检查移动端边界、单测及 Android 和 iOS 未签名打包 | dev、main 的移动端、GUI、原生及相关构建路径 PR，20:17 或派发 | 否 | 无 |
| [windows-smoke.yml](../../.github/workflows/windows-smoke.yml) | 构建 wheel，在 Windows x64、ARM 上检查安装与运行 | dev、main 的相关平台、应用、打包路径 PR 或推送，也可派发 | 否 | 无 |
| [windows-suite.yml](../../.github/workflows/windows-suite.yml) | 分层运行 Windows 测试并汇总平台结果 | 19:00 或派发 | 否 | 无 |
| [staging-oidc-e2e.yml](../../.github/workflows/staging-oidc-e2e.yml) | 验证预发布环境的 OIDC 登录 | dev 派发 | 否 | 无 |
| [staging-org-network-e2e.yml](../../.github/workflows/staging-org-network-e2e.yml) | 验证预发布环境的组织网络 | dev 派发 | 否 | 无 |
| [staging-user-dm-e2e.yml](../../.github/workflows/staging-user-dm-e2e.yml) | 验证预发布环境的用户私聊 | dev 派发 | 否 | 无 |
| [internal-track.yml](../../.github/workflows/internal-track.yml) | 把 internal 轨道推进到验证过的提交 | 本仓库 dev 推送的 `gate` 成功完成 | 否 | 无 |
| [internal-publish.yml](../../.github/workflows/internal-publish.yml) | 按 internal 轨道单独派发 wheel 发布 | 派发，限 dev | 否 | 无 |
| [nightly-auto.yml](../../.github/workflows/nightly-auto.yml) | 对同一提交安排全量、Lark 和 macOS 验证，核对 dev gate 后申请推进 nightly | 16:37 或派发，限 dev | 否 | 无 |
| [nightly-full.yml](../../.github/workflows/nightly-full.yml) | 对指定 dev 提交运行全量静态检查和 Python 测试 | 派发 | 否 | `nightly-auto.yml` 经 `nightly_auto.py` 派发，`nightly_promote.py` 核验证据，`pytest_impact.py` 识别路径 |
| [e2e-lark-credentialed.yml](../../.github/workflows/e2e-lark-credentialed.yml) | 用凭据验证 Lark 端到端场景 E2E-004 | dev 派发，指定提交 | 否 | `nightly-auto.yml` 经 `nightly_auto.py` 派发，`nightly_promote.py` 核验证据 |
| [e2e-macos-isolated.yml](../../.github/workflows/e2e-macos-isolated.yml) | 在隔离 macOS 环境验证 E2E-007、E2E-011 的无凭据部分 | dev 派发，指定提交 | 否 | `nightly-auto.yml` 经 `nightly_auto.py` 派发，`nightly_promote.py` 核验证据 |
| [release-nightly-promote.yml](../../.github/workflows/release-nightly-promote.yml) | 核对同一提交的证据，推进 nightly 并派发 `track-release.yml` | dev 派发 | 否 | `nightly-auto.yml` 经 `nightly_auto.py` 派发并核对 |
| [release-tag.yml](../../.github/workflows/release-tag.yml) | 校验候选提交及预演产物，创建版本标签和发布记录，再派发 wheel 发布 | dev 派发 | 否 | `.github/git-flow.json` 与 `git-flow.mjs` 指定入口，`cancel-queue-plan.py` 默认排除 |
| [wheel-release.yml](../../.github/workflows/wheel-release.yml) | 构建、暂存或发布各轨道的 wheel | dev 派发 | 否 | `release-tag.yml`、`internal_publish.py`、`track_release.py` 派发，`wheel_release_run.py` 核验，`ci-plan.mjs`、`audit_actor_rustify_ci.py`、`cancel-queue-plan.py` 识别路径或名称 |
| [pypi-publish.yml](../../.github/workflows/pypi-publish.yml) | 验证候选包、发布至 PyPI 并检查公开安装 | dev 派发 | 否 | 无 |
| [package-clients.yml](../../.github/workflows/package-clients.yml) | 构建所选桌面和移动客户端并汇总产物清单 | dev 派发 | 否 | `release-desktop.yml` 经 `desktop_release.py` 派发或核对已有运行 |
| [testflight.yml](../../.github/workflows/testflight.yml) | 构建所选 dev 提交的 iOS 应用，签名后上传到 TestFlight 内部测试，见 [iOS TestFlight 指南](../guides/ios-testflight.md) | dev 派发，需 `release-signing` 审批 | 否 | 无 |
| [release-desktop.yml](../../.github/workflows/release-desktop.yml) | 按版本核验、附加并镜像桌面安装包 | dev 派发 | 否 | 无 |
| [release-install-scripts.yml](../../.github/workflows/release-install-scripts.yml) | 校验、发布并回查安装脚本 | dev 派发 | 否 | 无 |
