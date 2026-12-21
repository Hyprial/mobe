# 三轨五端同发与 install.sh 安装桌面 app（2026-12-20）

状态：已裁定（2026-12-20）。签名环境与三轨范围见第 2 节；其余各题负责人全部采用本文的推荐（第 10 节）。Windows 暂不签名（没有签名服务商），P6 延后。本文只是设计，不改 workflow、脚本或产品代码。

关联：#1473（internal 同步发布五端；设计子议题 #1481，实现子议题 #1482）、#1474（macOS 上 install.sh 同时安装 mobe.app；设计子议题 #1483，实现子议题 #1484）。决策索引：[d-five-platform-release](../reference/decisions.md#d-five-platform-release)。

本文扩展以下设计，不取代：[五端打包 workflow](five-platform-packaging-workflow-2026-12-09.md)（构建与候选签名）、[macOS DMG 离线种子](macos-dmg-offline-seed.md)（app 首开安装）、[发布规则](../guides/release-rules.md)（stable 正式发布流程）、[iOS 只经 TestFlight](../reference/decisions.md#d-testflight) 与 [Android 持久密钥](../reference/decisions.md#d-android-persistent-key)。与它们冲突的地方在各节写明。

## 1. 现状（dev `36b4467dcc`，只读核对）

### 1.1 “五”有三种含义

- `wheel-release.yml` 构建 **五个 wheel**（五个宿主平台的 CLI），发布到 R2 的 `wheel/<track>/` 和 GitHub Release。
- `package-clients.yml` 构建 **五个端**：macOS DMG、Windows NSIS 安装包、Linux AppImage 和 deb、Android APK、iOS app。它为三个桌面端**另行构建三个 wheel**，作为桌面包的内嵌种子。同一个 SHA 下，DMG 里的 wheel 与 R2 上的 wheel 字节不同。
- #1473 所说的五端是 Linux、macOS、Windows、Android、iOS 五个用户端，每个桌面端又包括 CLI wheel 和桌面包两件。

### 1.2 各端今天的发布路径

| 端 | 构建 | 签名 | 发布到 | 谁触发 |
| --- | --- | --- | --- | --- |
| CLI wheel（五个） | `wheel-release.yml` stage | 无 | R2 `wheel/<track>/` + GitHub Release | internal：`internal-publish.yml` 每日 UTC 15:50；nightly：`release-nightly-promote.yml`；stable：人工 |
| macOS DMG | `package-clients.yml` | `signing=candidate` 为 ad-hoc；`signing=formal` 用 Developer ID 签名、公证，在需审批的 `release-signing` 环境中 | `clients-<track>-<sha7>` 预发布 Release（candidate 为 `clients-<track>-<sha7>-candidate`）；stable 由 `release-desktop.yml` 附到 `v<VERSION>` 并镜像到 `dl.hyprial.com/desktop/v<VERSION>/` | 人工 |
| Windows / Linux 桌面包 | `package-clients.yml` | 不签名（仓库没有 Windows 代码签名证书，五端设计的 S4b 待证书） | 同上 | 人工 |
| Android APK | `package-clients.yml::mobile-android` | 持久密钥，在不设审批的 `android-candidate` 环境中签名 | `clients-<track>-<sha7>` 预发布 Release（candidate 为 `-candidate` 后缀） | 人工 |
| iOS | `package-clients.yml::mobile-ios` 只出 ad-hoc 包；TestFlight 上传由独立的 `testflight.yml` 完成 | `testflight.yml::upload` 在 `release-signing` 环境中 | TestFlight「mobe 内测」群组自动分发 | 人工 |

### 1.3 与 #1473、#1474 相关的事实

- run 50594893371 的派发参数是 `platforms=android`，其余端是按请求跳过，不是缺陷。它说明的问题是：没有一个入口会把五端一起派发。
- `package-clients.yml` 的 `release` 作业以 `gh release upload --clobber` 覆盖同名预发布资产；artifact 名、iOS 构建号（`run_number.run_attempt`）和 Android versionCode（`run_number*100+run_attempt`）都随 attempt 变化。
- DMG 内嵌的 `bootstrap-manifest.json` 固定写 `"track": "stable"`（`scripts/build/package-macos-shell.sh` 的 `write_bootstrap_manifest`，`client_packaging_manifest.py` 拒绝其他值）。internal DMG 如果在没有 CLI 的机器上首开，会写下 stable 轨道的回执，之后按 stable 升级。
- 原生壳的启动约定（`packaging/clients/README.md`「Launch, install and initialization contract」）规定：已有有效回执时，使用回执里的解释器，**即使已安装版本与 DMG 不同**。app 与 CLI 版本漂移因此是允许的状态，不是错误。
- app 首开运行内嵌的 `install.sh --local-seed`。#1474 给 install.sh 加的“安装 app”步骤在该模式下必须不运行，否则 app 会尝试安装自身。
- macOS bundle 的 `CFBundleShortVersionString` 是 `X.Y.Z`，`CFBundleVersion` 是 `X.Y.Z.N`，都不含 `+g<sha7>`。只看 Info.plist 无法区分两个 internal 构建。bundle 内的 `bootstrap-manifest.json` 记有 `sourceCommit`。
- 用 curl 下载的文件没有 `com.apple.quarantine` 属性，Gatekeeper 不会在首次打开时检查。install.sh 自己做的校验是唯一的检查。
- `internal-publish.yml` 是 `gate_scope_policy.release_grant_allowed` 中唯一登记的定时派发例外（定时触发、持有 `actions: write`、不使用 secret）。

## 2. 负责人裁定（2026-12-20，经协调者转达，并记录在 #1473）

1. internal、nightly、stable 三个轨道都五端同发。
2. internal 与 nightly 的签名**不需要负责人审批**，按 workflow 规则自动发布。为它们设计一个只允许 dev、不设审批的签名环境（与 `android-candidate` 同类），覆盖 macOS 签名与公证、Android 签名和 TestFlight 上传（Windows 签名按第 10 节裁定暂不做，P6 延后）。
3. stable 保留人工、经审批的正式发布。

“每次审批还是不设审批”不再是待选问题。下文第 4 节只设计环境的形状和风险控制。

同日负责人第二次裁定：五端同步发布的方案全部采用本文的推荐；证书与密钥由人机协同角色在负责人已登录的浏览器中代办，需要负责人本人的步骤（双重认证、Account Holder 权限）由负责人完成。

## 3. 问题一：总入口与编排

### 选项

- **A. 一个 workflow 用 `workflow_call` 调用各端。** 五端在同一个 run 里，原生支持 Re-run failed jobs。代价：`testflight.yml`、`wheel-release.yml` 都是以 dispatch 为单位设计的（stage 与 publish 靠 run ID、attempt、清单摘要四个输入绑定），改成可调用需要重写这些绑定，并改动 `release_grant_allowed`、`test_app_store_upload.py` 中“只能 dispatch”的固定约束。重跑失败作业会让整个 run 的 attempt 加一，所有带 attempt 的 artifact 名一起变化。
- **B. 派发并等待的编排器（推荐）。** 新编排器按同一个 SHA 派发现有的 `wheel-release`（stage）、`package-clients`（四端：macOS、Windows、Linux、Android）和 `testflight`，逐个读回 run ID 并等待，最后写一份清单。每端保留自己的 run，失败时只重跑该端的 run。模式与 `internal-publish.yml`、`nightly-auto.yml` 相同，`actions: write` 例外沿用已登记的形状。
- **C. 全部并入 `package-clients.yml`。** 把 TestFlight 上传和 R2 发布都搬进一个 workflow。该文件已有 1115 行，接近 1000 行门的处理方式需要拆分；签名、上传和发布集中在一个文件，策略测试最难写。

### 推荐：B

把 `internal-publish.yml` 演进为按轨道参数化的编排器（暂名 `track-release.yml`，内部脚本放在 `scripts/ci/`）：

- internal：每日定时，取当时的 internal SHA（与今天相同的节流理由）。
- nightly：`release-nightly-promote.yml` 写完 nightly 标签后派发它，取代今天直接派发 `wheel-release`。
- stable：`release-desktop.yml` 在版本 tag 与 stable 晋升后派发它（见第 8 节）。

编排器自己不持有任何 secret，只有 `contents: read` 和 `actions: write`。

### 同一个 SHA、一份清单、整体成败

1. **准入。** 读回轨道指针，SHA 必须等于该轨道当前指向（internal 与 nightly 复用 wheel-release 的 `require_current_track`）。以 `version`（`<VERSION>+g<sha7>`，stable 为 `<VERSION>`）为键，若该版本的清单已是 `complete`，到此结束。
2. **构建与各端发布。** 并行派发四路：`wheel-release`（只 stage）、`package-clients`（`platforms=macos,windows,linux,android`）、`testflight`。各端的产物先写入**按版本寻址、不可覆盖**的位置：
   - 桌面包：R2 `desktop/<track>/<version>/`（第 5 节），同名不同字节拒绝；
   - Android：`clients-<track>-<sha7>` 预发布 Release，`--clobber` 改为与 `release-desktop.yml` 相同的规则（同字节跳过，不同字节拒绝）；
   - iOS：TestFlight 上传本身不可撤回，构建号写入清单。
3. **提交点。** 只有五端都成功，编排器才执行最后一步：
   - 用 stage 绑定派发 `wheel-release` 的 publish，更新 `wheel/<track>/SHA256SUMS`；
   - 写入 `release/<track>/<version>/release-manifest.json`，再写指针 `release/<track>.json`。

   wheel 指针最后前进，所以 install.sh 读到的 CLI 版本一定已有对应的 DMG。
4. **清单内容。** 字段包括：`track`、`sourceCommit`（完整 40 位）、`version`；每端的 workflow 名、run ID、attempt、artifact ID、产物文件名、大小、SHA-256、签名记录（Team ID、公证状态、证书指纹、Authenticode 主体）、平台版本（iOS `CFBundleVersion`、Android versionCode）；整体 `status`。契约放 `contract/release/track-release.schema.json`。

“整体成败”指的是状态，不是原子写入。移动端的发布一旦发生就无法撤回：TestFlight 构建会分发给群组，预发布 Release 公开可见。所以在提交点之前，任何一端失败都会把清单标为 `incomplete` 并列出失败端；wheel 与 `release/<track>.json` 都不前进，CLI 用户与 install.sh 看不到这个版本。

### 失败与只重跑一端

- 编排器的输入允许 `resume=<version>`。它读取 R2 上该版本的 `incomplete` 清单，已成功的端保留原 run、attempt、artifact ID，不重新派发。
- 失败端只在原 run 上 `gh run rerun <RUN_ID> --failed`，attempt 加一，清单记录新 attempt。不为单个端重新派发（2026-12-21 裁定）：`package-clients` 的预发布不可改写，单端 run 的 `SHA256SUMS` 与 `clients-manifest.json` 会与已发布的不同而被拒绝；有端失败的 run 不发布预发布（`manifest` 作业被跳过），所以在原 run 上重跑总是可行。
- 重跑会改变的东西：artifact 名、iOS 构建号、Android versionCode。这三者本来就要求严格递增，重跑不破坏升级。TestFlight 的上传是 `upload` 作业的最后一步；若上传成功而之后的记录步骤失败，重跑会再上传一个更高的构建，清单记录最后一次。
- artifact 保留 14 天。超过期限的 `incomplete` 版本不再续跑，等下一个 SHA。

### wheel 字节统一（建议随第二阶段做）

让 `package-clients.yml` 的桌面作业接受 `wheel-release` 的 stage 绑定（run ID、attempt、artifact ID、清单摘要），直接用那三份 wheel 作为内嵌种子，不再自己构建。这样一个版本的每个平台只有一份 wheel 摘要，doctor 和清单都能按字节比对。已裁定：作为 P2b，在 P2 之后做。

## 4. 问题二：internal / nightly 的自动签名环境（已裁定，设计形状）

### 4.1 每端一个环境，还是一个合并的环境

- **A. 一个合并环境**（例如 `auto-signing`），四端的凭据都放在里面。配置最少；但任何一个用到它的作业，都能读到其他三端的 secret（GitHub 按环境下发 secret，不按作业或步骤下发）。
- **B. 每端一个环境（推荐）。** 保留 `android-candidate`，新增：
  - `macos-auto-signing`：Developer ID 证书、证书密码、公证用 API key；
  - `windows-auto-signing`：Windows 签名身份，形态见 4.3。已裁定暂不建立（Windows 暂不签名，P6 延后）；
  - `ios-auto-upload`：Apple Distribution 证书、App Store 描述文件、上传用 API key。

  每个作业只声明自己那一个环境，一个作业被利用时只暴露一端的凭据。

### 4.2 每个环境共同的限制

- **部署分支策略：只允许 `dev`。** 选「Selected branches」，只填 `dev`，不允许 tag，不设审批人，与 `android-candidate` 相同。
- **触发与 ref：** 只能是 `workflow_dispatch`，`github.ref == refs/heads/dev`，没有 `pull_request*` 触发（现有 admit 作业的检查保留）。
- **源提交：** `source_sha` 必须在 dev 历史中，并且等于所请求轨道的当前指针（internal 或 nightly 的 tag）。对不上就拒绝，所以 dev 上任意一个未晋升的提交都不会被签名。
- **哪些 workflow 可以用：** 只有 `package-clients.yml` 的 `desktop-macos-signed`、`mobile-android`，以及 `testflight.yml::upload`（Windows 暂不签名）。GitHub 环境本身不能限定 workflow 文件，所以这条由策略测试固定：P1 实现为 `gate_scope_policy.py` 只许 `desktop-macos-signed` 与 `testflight.yml::upload` 以 admit 输出 `signing_environment` 选环境，其他作业提到三个签名环境之一即失败；admit 的轨道到环境映射由测试固定。
- **凭据只到用它的那一步。** 沿用现有做法：先在不持有凭据的情况下构建；只在签名步骤解出凭据，放到 `RUNNER_TEMP` 下的临时 keychain 或 600 权限文件；`always()` 清理；签名之后再做验证和冒烟。
- **并发与频率：** 编排器以 `(track, version)` 去重，已 `complete` 的版本不再签名；每个轨道每天最多一次自动发布（internal 定时一次，nightly 随晋升一次），公证提交量因此有上限。

### 4.3 各端的签名身份

- **macOS。** 为自动轨道另申请一张 Developer ID Application 证书，并另建一个公证用 API key，都放在 `macos-auto-signing`。stable 继续用 `release-signing` 里原有的证书和 key。两张证书属于同一个 Team ID，Gatekeeper 和 install.sh 的 Team ID 校验对两者一视同仁。自动轨道的凭据泄漏时，只撤销这一张证书和这一个 key，不影响 stable 的签名链。Apple 对同一团队 Developer ID 证书的数量上限，以及撤销证书对已发布 app 的影响，在实施时按 Apple 当时的规则核对；本文不预设。
- **Windows。** 仓库今天没有代码签名证书（五端设计的 S4b）。现行行业规则要求代码签名私钥保存在硬件或云端 HSM 中，因此 CI 签名应使用云端签名服务。推荐用 OIDC 联合身份，联合凭据的 subject 绑定 `repo:<org>/<repo>:environment:windows-auto-signing`：只有在这个环境里运行的作业才能换到签名令牌，环境里不存放长期 secret。负责人 2026-12-20 裁定：Windows 暂不签名（没有签名服务商），P6 延后。Windows 安装包继续作为未签名包随五端发布，不阻塞五端整体，清单逐端记录签名状态。日后选定服务商时，按本段的云端签名 + OIDC 形态另行设计。
- **Android。** 不变，继续用 `android-candidate` 与持久密钥（KP-473）。stable 的 Android 是否换用单独的发布密钥属于第 8 节。
- **iOS。** 为 `ios-auto-upload` 另建一个 App Store Connect API key，取能上传构建的最低角色（具体角色在实施时按 Apple 当时的权限表核对）。Apple Distribution 证书与描述文件已裁定另申请一张，并另建描述文件 `mobe CI App Store Auto`，原因与 macOS 相同。该环境只用于 TestFlight 内部测试；提交 App Store 审核不在本设计范围内。

### 4.4 环境中的 secret 与变量名

新环境沿用 `release-signing` 里已有的 secret 名，workflow 只需按轨道切换 `environment:`，取值步骤不变。值由人机协同角色按 P1 操作手册写入，不进入仓库、终端输出或对话。

| 环境 | 类型 | 名称 | 内容 |
| --- | --- | --- | --- |
| `macos-auto-signing` | secret | `MACOS_DEVELOPER_ID_P12_BASE64` | 自动轨道 Developer ID Application `.p12` 的 base64 |
| `macos-auto-signing` | secret | `MACOS_DEVELOPER_ID_P12_PASSWORD` | 该 `.p12` 的导出密码 |
| `macos-auto-signing` | secret | `APPLE_NOTARY_API_KEY_P8_BASE64` | 公证用 Team API key `.p8` 的 base64 |
| `macos-auto-signing` | secret | `APPLE_NOTARY_API_KEY_ID` | 该 key 的 Key ID |
| `macos-auto-signing` | secret | `APPLE_NOTARY_API_ISSUER_ID` | Team Keys 页的 Issuer ID |
| `ios-auto-upload` | secret | `IOS_DIST_CERT_P12_BASE64` | 自动轨道 Apple Distribution `.p12` 的 base64 |
| `ios-auto-upload` | secret | `IOS_DIST_CERT_PASSWORD` | 该 `.p12` 的导出密码 |
| `ios-auto-upload` | secret | `IOS_APPSTORE_PROFILE_BASE64` | 绑定该证书的 App Store 描述文件的 base64 |
| `ios-auto-upload` | secret | `ASC_API_KEY_P8_BASE64` | 上传用 Team API key `.p8` 的 base64 |
| `ios-auto-upload` | secret | `ASC_API_KEY_ID` | 该 key 的 Key ID |
| `ios-auto-upload` | secret | `ASC_API_ISSUER_ID` | Team Keys 页的 Issuer ID |
| `ios-auto-upload` | variable | `APPLE_TEAM_ID` | Apple Developer Team ID（不是 secret） |
| `ios-auto-upload` | variable | `IOS_APPSTORE_PROFILE_NAME` | 新描述文件的名称：`mobe CI App Store Auto` |

`IOS_APPSTORE_PROFILE_NAME` 是新增的变量。今天的描述文件名 `mobe CI App Store` 写死在 `scripts/build/ios-package/app-store.sh` 和 `testflight.yml` 中；P1 要改为从变量读取，`release-signing` 中设同名变量，值为原名称。`windows-auto-signing` 在服务商选定后另行设计，不存放长期 secret。

### 4.5 剩余风险与控制

- **核心风险：** 任何进入 dev 并被晋升到 internal 或 nightly 的提交，会在一天之内被自动签名、公证，并分发到内测用户；其中也包括 workflow 文件本身。真正的边界在仓库之外：dev 的分支保护（必须经 PR、必须过 CI），以及谁能合入 dev。KP-100 的结论仍然成立：仓库里的条件判断与策略测试只防误开启，不是安全边界。这一点要写进 KP-100 的状态更新。
- **dev 的 workflow 改动：** 建议在 GitHub ruleset 中，对 `.github/workflows/**`、`scripts/build/**` 和 `packaging/clients/sign_bundle.py` 要求 CODEOWNERS 审查。本仓库的 gh 操作共用同一个 owner 账号，这条在技术上不能区分审查人，只是一道约定上的关口，这里如实写明。
- **检测：** 每次自动签名都在清单里记录证书指纹、Team ID、公证提交 ID 和 Authenticode 主体。编排器核对它们等于仓库里登记的期望值，不等就在提交点之前停止。负责人可以定期对照 Apple 的公证历史与清单，找出不在清单里的提交。
- **处置：** 写一份轮换手册（新增到 `docs/guides/macos-signing-secrets.md` 与 `ios-testflight.md`）：撤销自动轨道证书和 key、清空环境 secret、在 R2 上把受影响版本的清单标为 `revoked`、install.sh 拒绝安装 `revoked` 版本。

### 4.6 证书到期与续期提醒

Apple 现在签发的 Developer ID Application 证书有效期约 13 个月，不是过去的 5 年（P1 实测，2026-12-20）。Apple Distribution 证书有效期为 1 年。证书到期后，签名作业会失败；对应轨道的自动发布在签名一步停止。

| 证书 | 所在环境 | 到期日 |
| --- | --- | --- |
| Developer ID Application（stable） | `release-signing` | 2027-12-19 |
| Developer ID Application（internal / nightly） | `macos-auto-signing` | 2028-01-19 |
| Apple Distribution（stable） | `release-signing` | 2027-12-19 |
| Apple Distribution（internal / nightly） | `ios-auto-upload` | 2027-12-20 |

API key 没有到期日，不在此列。P1 的实施范围包括以下四项：

1. **登记文件。** 在仓库里提交一份不含 secret 的证书登记，每张签名证书一行：类型、所在环境、公开的 SHA-256 指纹和到期日（`notAfter`）。
2. **指纹核对。** 签名作业导入证书后，核对实际证书的指纹与登记一致，不一致就停止。这样登记不会与环境里的 secret 脱节，并与 4.5 的检测共用同一份数据。
3. **到期检查。** 新增脚本 `scripts/ci/check_signing_cert_expiry.py`。它只读登记文件，不使用 secret，在 gate 的静态作业和 `nightly-auto.yml` 的摘要中运行：
   - 距到期不足 60 天时输出 `::warning::`；
   - 已过期时输出 `::error::`，让自动发布在准入阶段就带明确原因停止，而不是在签名作业中失败。
4. **ROADMAP 条目。** 写入上表四张证书的到期日、触发条件（上述 60 天警告）、续期步骤（按 P1 操作手册重新申请、导出、写入环境、更新登记），以及续期后如何验证。

## 5. 问题三：桌面包放在哪里，install.sh 怎样找到它

### 选项

- **A. R2，`dl.hyprial.com/desktop/<track>/<version>/`（推荐）。** 与 wheel 同源，install.sh 用同一种下载与 SHA256SUMS 校验方式。版本目录不可覆盖，与第 3 节的提交点配合。
- **B. GitHub 预发布 Release（`clients-<track>-<sha7>`，今天已有）。** 可浏览，但 install.sh 要解析 GitHub API 或拼资产 URL，还要处理 API 限流；`--clobber` 的改写风险见第 3 节。
- **C. Actions artifact。** 需要登录才能下载，14 天过期，不适合安装。

### 推荐：A 为安装来源，B 保留为可浏览记录

- 目录：`desktop/<track>/<version>/`，其中有四个安装包、各端清单和 `SHA256SUMS`。`<version>` 里的 `+` 在 URL 中写作 `%2B`，与 install.sh 对 wheel 名的处理相同。
- stable 现有的 `desktop/v<VERSION>/` 和 `release/stable.json` 不变；stable 另外写一份 `desktop/stable/<VERSION>/`，让三个轨道使用同一条查找规则。
- 保留期：internal 与 nightly 只保留最近 N 个版本（推荐 N=14），清理由编排器在提交点之后进行，且不删除当前指针指向的版本。stable 永久保留。

### install.sh 的查找规则

1. 先按现有流程选中并安装 wheel，得到 `version`（wheel 文件名中的版本）。
2. 读取 `${base}/desktop/${track}/${encoded_version}/SHA256SUMS`，只接受恰好一行文件名匹配 `mobe_<version>_aarch64*.dmg` 的记录（具体文件名模式在实现时与 `client_packaging_manifest.py` 的命名一同固定，写进契约）。
3. HTTP 404 时 CLI 安装仍然成功：打印「该版本没有桌面 app，已跳过」，回执记 `app.status=missing`，退出码 0。按第 3 节的发布顺序，这种情况只会在发布出错时出现；它不应该拖垮 CLI 安装。

## 6. #1474：install.sh 安装桌面 app

### 6.1 macOS

**何时运行：**

- 在线模式，`Darwin:arm64`，未设置 `MOBE_NO_APP=1`，也没有传 `--no-app`。
- `--local-seed` 模式下**永不运行**：那是 app 自己的首开安装，再装 app 就是安装自身。
- Intel Mac 没有对应的 DMG，打印说明后跳过。

**步骤：**

1. 下载 DMG 到安装器的临时目录，按 `SHA256SUMS` 核对 SHA-256。
2. `hdiutil attach -nobrowse -readonly -noautoopen -mountpoint <tmp>`，要求卷内恰好一个 `mobe.app`，`trap` 中 detach。
3. 校验，全部通过才继续：
   - `codesign --verify --deep --strict` 通过；
   - `codesign -dv` 的 TeamIdentifier 等于 install.sh 中写死的期望 Team ID；
   - `spctl --assess --type execute` 接受；
   - `xcrun stapler validate`，或在缺 xcrun 时检查 bundle 内的 staple 票据。

   ad-hoc 签名的候选 DMG 一律拒绝。按第 2 节的裁定，三个轨道的 DMG 都经 Developer ID 签名并公证。因为 curl 下载的 DMG 不带隔离属性，这一步是唯一的签名检查，不能省。
4. 选择目标位置：
   - 已有 `mobe.app` 时，就地替换它所在的那一份（`/Applications` 或 `~/Applications`）；
   - 没有时，`/Applications` 当前用户可写就用它，否则创建并使用 `~/Applications`；
   - 不调用 sudo。
5. 判断是否需要替换。比较的是 bundle 内记录的 `sourceCommit` 与版本，不是 Info.plist 的三段版本：
   - 与刚安装的 CLI 相同，就跳过，这一步是幂等的；
   - 不同，就替换。目标是 app 与 CLI 一致。在切换到较旧的轨道时这会降级，与 CLI 的 `uv tool install --force` 行为一致。
6. app 正在运行时不覆盖（检查 `<目标>/mobe.app/Contents/MacOS/` 下的进程）。打印「mobe.app 正在运行，未替换；退出后重新运行安装命令即可」，回执记 `app.status=deferred`，退出码 0。
7. 替换过程：
   1. 用 `ditto` 复制到同一卷上的 `<目标>/.mobe.app.new.<随机>`；
   2. 对副本重做 `codesign --verify`；
   3. 把旧 app 移到 `.mobe.app.old.<随机>`，把新 app 移入，再删除旧的。

   任一步失败都恢复旧 app，删除临时目录。
8. 不自动启动 app，打印 `open -a mobe` 提示。

**回执：** `install.json` 增加 `app` 块，字段为 `status`（`installed`、`unchanged`、`deferred`、`missing`、`skipped`、`failed`）、`path`、`version`、`sourceCommit`、`dmg_sha256`、`team_id`。实施前核对原生壳读取回执时容忍新增字段；契约随同 PR 更新。

**app 安装失败不改变 CLI 的结果：** CLI 已装好并写了回执，app 步骤失败只打印原因、回执记 `failed`，退出码非 0。已裁定为非 0，让自动化看得到。

**随之要改的打包件：**

- `bootstrap-manifest.json` 的 `track` 跟随打包轨道，不再固定为 stable。internal DMG 单独首开时，写下的回执是 internal。
- 在 Info.plist 中加 `MobeSourceCommit`、`MobeReleaseVersion`、`MobeTrack` 三个键，让 install.sh 和 doctor 不必解析 bundle 内部的 JSON。

### 6.2 Windows

- **选项 A：** `install.ps1` 下载 NSIS 安装包，校验 SHA-256，并要求 `Get-AuthenticodeSignature` 为 `Valid` 且主体等于期望值，再以静默参数执行按用户安装。开始菜单快捷方式由 NSIS 安装包创建（Tauri NSIS 的默认行为，实施时实测确认）。
- **选项 B：** 暂不安装。
- **推荐：** 先 B，Windows 签名到位后做 A。原因是从脚本静默执行未签名的安装包等于绕过 SmartScreen，校验也只剩 SHA-256。在那之前，`install.ps1` 打印一行桌面 app 的下载位置，并且不运行它。

### 6.3 Linux

- **选项 A：** 把 AppImage 放到 `~/.local/share/mobe/app/`，写入 `~/.local/share/applications/mobe.desktop` 和图标，不需要 root。
- **选项 B：** 安装 deb，需要 root，不做。
- **选项 C：** 不安装。
- **推荐：** A，只在检测到图形会话（`XDG_CURRENT_DESKTOP` 或 `WAYLAND_DISPLAY`/`DISPLAY`）时运行，服务器默认跳过。退出变量与 macOS 相同。
- Linux 包不签名，校验只有 SHA-256，这一点在输出中写明。AppImage 依赖 FUSE，没有 FUSE 的系统打印说明并跳过。

## 7. `mobe doctor` 报告 app 与 CLI 版本是否一致

新增检查 `app_cli_version`，放在 `src/mobe/cli/commands/doctor/checks/app_version.py`。该目录现有 6 个文件，加上它正好 7 个，到达目录文件数上限；之后再加检查需要先拆目录。

- **数据来源：** 回执的 `app` 块，以及各平台的标准位置：
  - macOS：`/Applications/mobe.app` 与 `~/Applications/mobe.app`，读取 Info.plist 中的新键；旧包没有这些键时读 bundle 内的 `bootstrap-manifest.json`；
  - Windows：按用户安装目录；
  - Linux：第 6.3 节的 AppImage 路径。
- **比较对象：** 当前 CLI 的包版本与 wheel 内 `release.json` 的 `sourceCommit`。
- **结果：**
  - 一致：`ok`；
  - 不一致：`warn`，给出两边的版本和提交，并提示重新运行对应轨道的安装命令。不判为失败，因为原生壳的约定允许漂移；
  - 没有 app：`info`；
  - 发现多份 app：`warn`。
- 这是对本机安装文件的只读检查，不涉及 daemon 状态，与现有的 tailcat sidecar 检查同类，放在 CLI 的 doctor 中不违反「daemon 持有业务逻辑」。

## 8. stable 也五端同发（已裁定，设计形状）

- **流程：** `release-desktop.yml` 在 tag 与 stable 晋升之后，用 `track=stable` 派发同一个编排器。审批仍在人工入口上：`release-tag.yml`、`pypi` 环境、`release-desktop.yml` 的派发，以及 `release-signing`。stable 的 macOS 签名继续在 `release-signing` 中、使用 stable 自己的证书。
- **wheel：** stable 的 wheel 已经在 tag 前发布，编排器对 stable 跳过 wheel 的提交点。stable 的提交点是 `release/stable.json`（今天已由 `release-desktop.yml` 写入），推迟到五端都完成后再写。
- **iOS：** stable 的 iOS 仍是上传 TestFlight（已裁定：同一个内测群组）。[d-testflight](../reference/decisions.md#d-testflight)「iOS 只经 TestFlight 内部测试」不变；提交 App Store 上架是另一个决定，不在本设计范围内。
- **Android：** APK 附到 `v<VERSION>` Release，并镜像到 `desktop/stable/<VERSION>/`。已裁定沿用持久候选密钥：换密钥会让所有设备再卸载一次（KP-473）。
- **改动：** 发布规则第 2 节第 8、9 步要随之改写，新增 Android 与 iOS 两端的核对和真机验收项。这些在实施 PR 中修改，本 PR 不改。

## 9. 分阶段计划与实现议题

| 阶段 | 内容 | 依赖 | 拟建 impl 子议题 |
| --- | --- | --- | --- |
| P1 | 建立 `macos-auto-signing`、`ios-auto-upload`（负责人在 GitHub 设置中操作，另申请证书与 key）；`package-clients.yml` 允许 internal/nightly 使用 `signing=formal` 并走新环境；`testflight.yml` 按轨道选择环境，描述文件名改由 `IOS_APPSTORE_PROFILE_NAME` 变量提供；扩展签名策略测试；更新 KP-100；证书登记、指纹核对、到期检查（提前 60 天警告）与 ROADMAP 续期条目（4.6） | 本设计合入 | #1473：自动轨道签名环境与策略固定 |
| P2 | 编排器 `track-release.yml`（由 `internal-publish.yml` 演进）、清单契约、提交点顺序、按端续跑；`release` 作业去掉 `--clobber`；nightly 晋升改派编排器；`bootstrap-manifest.json` 的 track 跟随打包轨道 | P1 | #1473：三轨五端编排器与发布清单 |
| P2b | 桌面包复用 wheel-release 的 stage wheel（可选） | P2 | #1473：桌面包种子与 R2 wheel 字节统一 |
| P3 | R2 `desktop/<track>/<version>/` 写入与保留期；Info.plist 三个新键；install.sh 在 macOS 上安装 app；回执 `app` 块与契约 | P2 | #1474：install.sh 在 macOS 安装 mobe.app |
| P4 | doctor `app_cli_version` 检查 | P3 | #1474：doctor 报告 app 与 CLI 版本 |
| P5 | Linux AppImage 与 `.desktop`；Windows 在签名到位后按 6.2 选项 A 安装 | P3；Windows 另依赖签名证书（BLOCKED） | #1474：Windows 与 Linux 桌面 app 安装 |
| P6 | Windows 云端签名接入 `windows-auto-signing`（OIDC）。已裁定延后：Windows 暂不签名 | 负责人日后选定签名服务 | 暂不建议题 |
| P7 | stable 五端：`release-desktop.yml` 派发编排器、发布规则改写、真机验收项 | P2 | #1473：stable 五端同发 |

每个实现 PR 都按 `Design-PR` 引用本设计，并按 AGENTS.md 跑焦点测试与静态门。真实签名、公证、TestFlight 上传和真机安装在实施时逐项报告 PASS / FAIL / BLOCKED，编排成功不代替真机结果。

## 10. 负责人裁定（2026-12-20：全部采用推荐）

| 题 | 裁定（采用的推荐） | 未采用的备选 |
| --- | --- | --- |
| 编排方式 | B 派发并等待的编排器 | A `workflow_call`；C 并入 `package-clients` |
| 签名环境的划分 | 每端一个环境 | 一个合并环境 |
| 自动轨道是否另用一套 Apple 凭据 | 另申请 Developer ID 证书、Apple Distribution 证书与描述文件、公证 key、上传 key | 与 stable 共用 |
| Windows 签名 | 已裁定：Windows 暂不签名（没有服务商），P6 延后 | 云端签名 + OIDC |
| 桌面包安装来源 | R2 `desktop/<track>/<version>/` | GitHub 预发布 Release |
| wheel 已前进但没有 DMG | CLI 成功、跳过 app、退出码 0 | 整体失败 |
| app 安装失败的退出码 | 非 0 | 0 |
| 已有 app 版本不同 | 与 CLI 不一致即替换（可能降级） | 只升不降 |
| Windows app 安装 | 签名到位后再做 | 现在就装未签名安装包 |
| Linux app 安装 | AppImage + `.desktop`，仅图形会话 | 不做 |
| internal / nightly 保留版本数 | 14 | 其他数值 |
| stable iOS 群组 | 同一个内测群组 | 另建 stable 群组 |
| stable Android 密钥 | 沿用持久候选密钥 | 另建发布密钥 |
| 桌面包 wheel 字节统一 | 随 P2 之后的 P2b | 放进 P2 第一版 |

## 11. 未验证项

- 本文对 GitHub 环境、Apple 证书与 API key 角色、Tauri NSIS 默认行为的描述，均未在本 PR 中实测：UNKNOWN，各实施阶段实测后补记。
- `package-clients.yml` 以 `track=internal`、`signing=formal` 的组合今天能通过 admit，但没有运行过：UNKNOWN。
- Windows 签名：按裁定暂不签名，P6 延后；Windows app 安装（6.2 选项 A）等签名到位后再做。
