# iOS TestFlight 内测发布

mobe 的 iOS 应用不上架 App Store，只经 TestFlight 内部测试分发到 owner 与受邀内部测试者的 iPhone。
上传由受保护的工作流 [`testflight.yml`](../../.github/workflows/testflight.yml) 完成：选定一个 dev 提交，
构建 App Store 归档，用 Apple Distribution 证书手动签名，再以 App Store Connect API key 上传。
决策记录见 [决策索引](../reference/decisions.md) 中的 TestFlight 条目。

## 前提（一次性）

在 App Store Connect 与 Apple Developer 中准备好：

- App ID `app.mobe.mobile` 与 App Store Connect 里的 iOS app 记录。
- 一把 App Store Connect API key（Team key，角色 App Manager）。它只用于上传认证，不做云端签名。
- 一张 Apple Distribution 证书，导出为带私钥的 `.p12`，导出密码为单行。
- 一份 App Store Connect 类型的描述文件，bundle ID `app.mobe.mobile`，绑定上面那张证书。名称由环境变量
  `IOS_APPSTORE_PROFILE_NAME` 给出（stable 为 `mobe CI App Store`，internal / nightly 为 `mobe CI App Store Auto`），
  经 `MOBE_IOS_PROFILE_NAME` 传给 `scripts/build/ios-package/app-store.sh` 的 ExportOptions；本地构建不设时默认 `mobe CI App Store`。
  应用用钥匙串保存设备密钥，归档按 `<Team ID>.app.mobe.mobile` 声明 `keychain-access-groups`；
  App Store 描述文件默认包含 `<Team ID>.*` 钥匙串组，无需在 App ID 上另开能力。

stable 用仓库 `release-signing` 环境，internal / nightly 用 `ios-auto-upload` 环境（另一张证书、另一把 key，
名称相同，见[签名凭据指南](signing-credentials.md)）。每个环境中存放（名称不能改，缺任何一项，工作流第一步就失败并列出缺项）：

| 类型 | 名称 | 内容 |
| --- | --- | --- |
| secret | `ASC_API_KEY_P8_BASE64` | API key `.p8` 文件的 base64 |
| secret | `ASC_API_KEY_ID` | API key 的 Key ID |
| secret | `ASC_API_ISSUER_ID` | Issuer ID |
| secret | `IOS_DIST_CERT_P12_BASE64` | Apple Distribution `.p12` 的 base64 |
| secret | `IOS_DIST_CERT_PASSWORD` | `.p12` 导出密码 |
| secret | `IOS_APPSTORE_PROFILE_BASE64` | `mobe CI App Store` 描述文件（`.mobileprovision`）的 base64 |
| variable | `APPLE_TEAM_ID` | 10 位 Team ID |
| variable | `IOS_APPSTORE_PROFILE_NAME` | 该环境描述文件的名称 |
| variable（可选） | `IOS_TESTFLIGHT_GROUP` | 接收构建的内部测试组名；不设时 app 必须恰有一个内部组 |

直接从文件写入，不要把内容打印到终端或贴进聊天，例如
`base64 -i <文件> | gh secret set <名称> --env release-signing`。写完删除本地副本。

## iOS SDK 门禁（ITMS-90725）

TestFlight、`mobile-guard.yml` 的无凭据归档与 `package-clients.yml` 的 iOS 候选包统一使用 GitHub 托管 `xcode-27`，固定正式版 `Xcode_27.2.app`。编译 SDK 和设备最低运行版本不同；最低部署目标仍是 iOS 16.0。

`app-store` 打包检查 `Mobe.xcarchive/Products/Applications/Mobe.app`：`Info.plist` 的 `DTSDKName` 必须是 `iphoneos27.0` 或更新的设备 SDK，`DTXcode` 必须不小于 `2700`，且主可执行文件的 `LC_BUILD_VERSION` 必须声明 iOS 设备平台和同一 SDK 版本。缺字段、SDK 太旧或二者不一致都会使打包和上传门禁失败。`manifest.json` 的 `appStoreSdk` 与构建日志记录 `DTSDKName`、`DTSDKBuild`、`DTXcode`、`DTXcodeBuild` 和 `machOSdkVersion`；作业另记 `xcodebuild -version`。

验证工具链改动时，先在 `mobile-guard.yml` 跑无凭据的模拟器启动与归档检查，不需要派发 TestFlight。`mobile-ios-evidence` 分开保存 `simulator-manifest.json` 和 `app-store-manifest.json`。核对 `app-store-Info.plist` 的 SHA-256 和四个 SDK 字段，再与 `app-store-sdk.json` 中同一归档的主 Mach-O SHA-256、`LC_BUILD_VERSION` 摘录、实际 Xcode 版本和源提交 SHA 交叉验证。归档会重新签名，不能用原打包 manifest 中归档前的可执行文件哈希代替。涉及发布 workflow 的 PR 由负责人本人最终合入。无凭据检查通过不代表 App Store Connect 已接受上传。

## 派发一次构建

1. 经发布授权后，选一个已在 dev 上且包含 SDK 核验脚本的提交，取完整 40 位小写 SHA。
2. 在 dev 上派发：

   ```sh
   gh workflow run testflight.yml --ref dev -f ref=<完整 SHA> -f track=stable
   ```

   internal / nightly 传 `-f track=internal` 或 `-f track=nightly`，`ref` 必须正是该 track tag 指向的提交。
3. stable 的 `release-signing` 环境需要审批，由 owner 在 Actions 页面批准；`ios-auto-upload` 不设审批。
4. `admit` 校验 SHA 是派发提交的祖先（internal / nightly 还要等于 track tag），登记表里该环境的证书已过期即失败，并计算版本：版本号取该提交 `VERSION` 的前三段（如 `0.5.6.3` → `0.5.6`），
   构建号为 `run_number.run_attempt`，每次运行和重跑都严格递增。
5. `upload` 构建并通过 SDK 门禁，才导入证书；把证书的公钥 SHA-256 与 `packaging/clients/signing-certificates.json` 比对后，签名、上传；
   随后等 App Store Connect 处理完，要求构建的 `usesNonExemptEncryption` 为 false（不会停在 Missing Compliance，
   见决定 `d-ios-export-compliance`），再交给内部测试组：组设了“可访问所有构建”就不再写入，否则把构建加入该组。
   结束时无论成败都删除临时钥匙串、描述文件、`.p8` 与导出目录。
   工作流不上传任何 artifact，IPA 只发给 Apple。

上传成功后，App Store Connect 处理通常需要几分钟到半小时，之后构建出现在 TestFlight 页。
若构建显示「缺少出口合规证明」，由 owner 在该构建页回答加密问题；回答前测试者无法安装。

## 添加内部测试者

1. App Store Connect → 用户和访问：被邀请者须是团队成员（任一角色均可）。
2. 应用 → TestFlight → 内部测试 → 选择或新建群组（如 `mobe 内测`），打开自动分发，可让新构建自动推给群组。
3. 在群组中添加测试者。对方在 iPhone 安装 TestFlight 应用，用同一 Apple 账户接受邀请后即可安装。
4. 内部测试最多 100 人，无需 Beta 审核；工作流上传的构建标记为仅限内部测试，不会进入外部测试。

## 证书与描述文件的年度续期

Apple Distribution 证书有效期一年，描述文件随证书失效。到期后 `prepare_app_store_credentials`
步骤会报「not a valid Apple Distribution identity」。续期步骤：

1. 到期前在 Apple Developer → Certificates 新建 Apple Distribution 证书，导出带私钥的 `.p12`。
2. 在 Profiles 中编辑 `mobe CI App Store`，改选新证书后重新生成并下载（名称保持不变）。
3. 用新文件更新 `IOS_DIST_CERT_P12_BASE64`、`IOS_DIST_CERT_PASSWORD` 与 `IOS_APPSTORE_PROFILE_BASE64`。
4. 派发一次构建验证，再吊销旧证书。

每次运行的日志会打印描述文件的到期时间，便于提前安排续期。API key 不会过期，泄露或成员变动时在
App Store Connect 吊销并重新生成，更新三个 `ASC_API_*` secret。
