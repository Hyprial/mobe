# macOS arm64 轮子的备用构建机

状态：设计，协调者 t1rd 2026-12-23 转达负责人已批准；未实现。
依赖[自动补跑设计](release-capacity-retry-2026-12-23.md)（#2154）。

## 范围

先用 GitHub 机器，没分到才用备用机。备用机只构建 internal 与 nightly 发布用的 macOS arm64 轮子。
不跑 PR，不跑 stable，不签名、不公证，不接触任何 secret。桌面 app 与 iOS 仍只用 GitHub 机器，所以这两项分不到机器时，发布仍会停下等补跑。

## 怎样选机器

`build` 的 arm64 一行按尝试次数选：第 1、3 次用 `macos-15`，第 2、4 次用新标签 `release-wheel-macos`。
只有从 dev 派发的 internal 与 nightly 构建才这样选；PR、stable 和其他情况一律用 `macos-15`。
#1955 合入后，这个矩阵搬到共用的 `wheel-build.yml`，它也会在 PR 上运行。本设计在 #1955 之后实现。

**由谁决定。** 只由 `wheel-build.yml` 自己判断，不提供选机器的输入，调用方传不进标签。用备用机必须同时满足：

- `github.repository` 是本仓库的全名；
- `github.event_name` 是 `workflow_dispatch`；
- `github.ref` 是 `refs/heads/dev`；
- 轨道是 internal 或 nightly，且是第 2 或第 4 次尝试。

前三项取自调用方的运行，由 GitHub 填写，调用方改不了。三项缺一不可：dev 是默认分支，定时、评论和 `pull_request_target` 触发的运行，`github.ref` 也是 dev。

2026-12-23 已实测（run 51216458660）：只重跑失败作业时，`runs-on` 和 matrix 中的 `github.run_attempt` 会重新求值，失败的作业换了机器，已成功的没有重跑。

## 怎样回退

- **备用机离线或被占用：** GitHub 会让作业排队最多 24 小时，而 `track_release.py` 约 150 分钟后就放弃。所以补跑工作流每次运行时多看一步：备用标签的作业排队超过 45 分钟仍没有机器，就取消这次 wheel run。
  备用标签上「被取消、没有机器、一步未跑」也算没分到机器，下一次补跑回到 GitHub。
- **在备用机上真实构建失败：** 不自动重试，照旧报告。人工重跑时，次数加一，自然回到 GitHub。
- **停用备用机：** 把这一行改回 `macos-15`。

## 隔离

- 使用组织级 runner 组：只允许本仓库，且只允许 `wheel-build.yml@refs/heads/dev`。做法同 [`macos-e2e`](../guides/e2e-macos-runner.md)。
  **runner 组单独不够。** GitHub 只看作业直接写在哪个工作流文件里（[出处](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/manage-access)），文档没有限制由谁调用。因此推断：任何分支的工作流都能调用 `@dev` 版本并传入自己的参数。这个口子由上面的三项条件堵住；被调用的工作流里，`github` 上下文始终属于调用方（[出处](https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations#github-context)）。
- 在备用机上，检出之前先核对要构建的提交：必须是完整的 40 位 SHA，且经 GitHub 接口确认属于 dev 的历史。不符或查不到就失败，不检出任何代码。
- 使用专用的非管理员账户，账户里不放任何凭据。由负责人在受限组注册。
- 一次只跑一个作业。开始前和结束后都清空工作目录；uv、cargo、Go 的缓存和 `HOME` 都放在 `RUNNER_TEMP` 下。
- 策略测试守住：新标签只出现在这一个作业；四项条件齐全，逐项去掉都会让测试失败；没有选机器的输入；核对提交的步骤排在检出之前，不属于 dev 历史的提交会失败。
- 剩余风险：这台机器产出的轮子会发给用户，它的管理员等同于发布链的一环。`stage` 作业仍在 GitHub 机器上核对五个轮子的结构和版本，但查不出被改过的代码。

## 仍支持 macOS 13

构建时按轮子标签 `macosx_13_0_arm64` 固定最低系统版本，不随构建机变化。`stage` 已对每个轮子核对 tailcat 和 Rust 引擎 `_core` 声明的最低版本，高于标签就失败，备用机的轮子走同一检查。
构建预计只需要 Command Line Tools，不需要完整 Xcode；验收时实测。

## 验收

- 在备用机上从同一提交构建一次，通过上述最低版本检查，并在 GitHub 的 `macos-15` 上安装、运行。
- 启用前以该账户实测：读不到其他用户的家目录和本机的 mobe 数据，不通过就不启用。
- 从非 dev 分支的工作流调用 `@dev` 版本，并重跑到第 2 次：作业必须仍在 GitHub 机器上，备用机没有任何记录。第 1 次本来就用 GitHub 机器，所以必须看第 2 次。
- 演练备用机离线：排队超时后取消，下一次回到 GitHub。
- UNKNOWN：备用机上的实际构建、所需磁盘、在真实 macOS 13 上运行。

## 一并更正

- `gate.yml` 顶部「没有注册自托管 runner」。
- `github-development-migration-2026-11-15.md` 中「公开仓库不挂自托管 runner」，改为「只在受限组内，只给 dev 上指定的工作流」。
- `five-platform-packaging-workflow-2026-12-09.md` 中仍写正式签名用 `macos-signing` 的段落，以及清单里 `runner_scope` 的同名旧值。
