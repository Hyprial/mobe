# 签名凭据：新建、续期与轮换

本页是三轨五端发布所用签名凭据的操作存档，下次续期时照着做。它覆盖：

- 自动轨道（internal、nightly）的 `macos-auto-signing`、`ios-auto-upload` 两个环境；
- stable 的 `release-signing` 环境。

Android 持久密钥见 [Android 持久密钥决策](../reference/decisions.md#d-android-persistent-key)，不在本页。设计依据见 [三轨五端同发设计](../design/internal-five-platform-release-2026-12-20.md) 第 4 节（由 #1486 合入）。

本仓库是公开仓库。本页只写 secret 与变量的**名称**，不写 Team ID、证书 ID、密钥 ID、指纹、人名或邮箱。证书的公开指纹和到期日只登记在 P1 新增的证书登记文件中（见第 5 节）。

## 1. 总则

- 不显示、不打印、不截图、不共享屏幕展示任何 secret 的值，包括 `.p12`、`.p8`、`.mobileprovision` 的内容、它们的 base64、导出密码、Key ID 和 Issuer ID。
- 值只走两条路：
  - 文件 → 管道 → `gh secret set`；
  - 剪贴板 → `pbpaste` → 管道。
- 不用 `--body` 传 secret，它会进 shell 历史。开始前关掉当前终端的历史：

  ```sh
  unset HISTFILE; setopt NO_HIST_SAVE 2>/dev/null; true
  ```

- 只在私有临时目录里操作，结束后删除：

  ```sh
  mkdir -m 700 ~/mobe-signing && cd ~/mobe-signing
  ```

- `gh secret set 名称 --repo <仓库> --env <环境>` 在不带 `--body` 时从标准输入读取值。macOS 的 `base64` 输出单行，正是 workflow 解码所需的格式。
- 证书与密钥由人机协同角色在负责人已登录的浏览器和 Mac 上代办。标 **负责人** 的步骤只能由负责人本人完成，见第 4 节。
- 任何一步报错，或界面与本页不符：停下报告，不要绕开 Apple 或 GitHub 的权限错误。

## 2. 名称一览

| 环境 | 类型 | 名称 | 内容 |
| --- | --- | --- | --- |
| `macos-auto-signing`、`release-signing` | secret | `MACOS_DEVELOPER_ID_P12_BASE64` | Developer ID Application `.p12` 的 base64 |
| 同上 | secret | `MACOS_DEVELOPER_ID_P12_PASSWORD` | 该 `.p12` 的导出密码 |
| 同上 | secret | `APPLE_NOTARY_API_KEY_P8_BASE64` | 公证用 Team API key `.p8` 的 base64 |
| 同上 | secret | `APPLE_NOTARY_API_KEY_ID` | 该 key 的 Key ID |
| 同上 | secret | `APPLE_NOTARY_API_ISSUER_ID` | Team Keys 页的 Issuer ID |
| `ios-auto-upload`、`release-signing` | secret | `IOS_DIST_CERT_P12_BASE64` | Apple Distribution `.p12` 的 base64 |
| 同上 | secret | `IOS_DIST_CERT_PASSWORD` | 该 `.p12` 的导出密码 |
| 同上 | secret | `IOS_APPSTORE_PROFILE_BASE64` | App Store 描述文件的 base64 |
| 同上 | secret | `ASC_API_KEY_P8_BASE64` | TestFlight 上传用 Team API key `.p8` 的 base64 |
| 同上 | secret | `ASC_API_KEY_ID` | 该 key 的 Key ID |
| 同上 | secret | `ASC_API_ISSUER_ID` | Team Keys 页的 Issuer ID |
| `ios-auto-upload`、`release-signing` | variable | `APPLE_TEAM_ID` | Team ID（不是 secret） |
| 同上 | variable | `IOS_APPSTORE_PROFILE_NAME` | 描述文件名：自动轨道为 `mobe CI App Store Auto`，stable 为 `mobe CI App Store` |
| 同上（可选） | variable | `IOS_TESTFLIGHT_GROUP` | 上传后接收构建的内部测试组名；不设时 app 必须恰有一个内部组 |

两个自动环境都只允许 `dev` 分支部署，不设审批人，形状与 `android-candidate` 相同。`release-signing` 保留负责人审批。

## 3. 新建自动轨道凭据（2026-12-20 首次执行）

### 3.0 预检（只读）

```sh
gh auth status
gh api repos/<仓库>/environments --jq '.environments[].name'
gh api repos/<仓库>/environments/android-candidate --jq '{protection_rules, deployment_branch_policy}'
```

### 3.1 Developer ID Application 证书（macOS）

1. **生成 CSR。** 打开钥匙串访问 → 证书助理 → 从证书颁发机构请求证书。
   - 邮箱填团队 Apple ID 的邮箱；
   - 常用名写一个通用名字，例如 `mobe auto-track Developer ID`；
   - 选「存储到磁盘」，密钥 2048 位 RSA。

   私钥会生成在登录钥匙串里。
2. **负责人** 在 developer.apple.com 的 Certificates, IDs & Profiles 中：
   1. Certificates → + → Developer ID Application；
   2. 上传 CSR，下载 `.cer`。

   只有 Account Holder 能新建 Developer ID 证书。当前签发的证书默认挂在 **G2** 中间证书下，页面上不再出现 Profile type 选项。workflow 固定核对的正是 G2 中间证书。
3. 双击 `.cer` 导入，它会与第 1 步的私钥配对。
4. 生成导出密码文件，不会输出任何内容：

   ```sh
   openssl rand -hex 24 | tr -d '\n' > devid.pw && chmod 600 devid.pw
   ```

5. **导出 `.p12`。**
   1. 在钥匙串访问的「我的证书」中，按到期日找到新证书。有效期约 13 个月，新旧证书的到期日可能只差几天到一个月，要逐日核对。
   2. 只选这一行，导出为 `.p12`。
   3. 导出密码用 `pbcopy < devid.pw` 粘贴，粘贴后执行 `pbcopy </dev/null` 清空剪贴板。
   4. **负责人** 导出时 macOS 会要求输入登录钥匙串密码，由负责人本人输入。
6. 核对 `.p12`，只显示主题、到期日和公开指纹：

   ```sh
   /usr/bin/openssl pkcs12 -in devid.p12 -passin file:devid.pw -nokeys 2>/dev/null \
     | /usr/bin/openssl x509 -noout -subject -enddate -fingerprint -sha256
   ```

   主题必须以 `Developer ID Application:` 开头。指纹和到期日记入证书登记（第 5 节）。

### 3.2 Apple Distribution 证书与描述文件（iOS）

1. 按 3.1 的方法生成 CSR，然后在 Certificates → + 中选择 Apple Distribution，上传 CSR 并下载证书。需要 Account Holder 或 Admin。证书有效期 1 年。
2. 按 3.1 第 4 至 6 步导出并核对 `.p12`。主题必须以 `Apple Distribution:` 开头。
3. 新建描述文件：
   1. Profiles → + → Distribution → App Store Connect；
   2. App ID 选 `app.mobe.mobile`，证书**只选新证书**；
   3. 名称写 `mobe CI App Store Auto`，生成后下载。
4. 核对描述文件，只打印名称、到期日和 App ID：

   ```sh
   security cms -D -i <描述文件> > profile.plist
   /usr/libexec/PlistBuddy -c 'Print :Name' -c 'Print :ExpirationDate' -c 'Print :Entitlements:application-identifier' profile.plist
   ```

### 3.3 App Store Connect API key（两把）

位置：App Store Connect → 用户和访问 → 集成 → App Store Connect API → **团队密钥**（Team Keys）。新建团队密钥需要 Account Holder 或 Admin。

- 两把都用**团队密钥**，角色选 **Developer**：
  - Apple 的帮助页写明 Developer 角色可以上传构建；
  - 公证要求使用团队密钥，个人密钥会失败。
- key 名称最多 **30 个字符**。两把分别取：
  - 公证用：`mobe auto-track notary`；
  - 上传用：`mobe auto-track TF upload`。
- `.p8` 只能下载**一次**，下载后放进私有临时目录。
- 若首次 TestFlight 上传因权限失败，换成 App Manager 角色的 key 由协调者决定，执行者不自行提升角色。

### 3.4 建立两个 GitHub 环境

```sh
for env in macos-auto-signing ios-auto-upload; do
  gh api -X PUT repos/<仓库>/environments/$env \
    -F 'deployment_branch_policy[protected_branches]=false' \
    -F 'deployment_branch_policy[custom_branch_policies]=true' --jq .name
  gh api -X POST repos/<仓库>/environments/$env/deployment-branch-policies \
    -f name=dev -f type=branch --jq '{name,type}'
done
```

**负责人** GitHub 在设置页可能要求再次验证（密码或双重认证）。

### 3.5 写入 secret 与变量

文件类的值走管道：

```sh
base64 -i devid.p12 | gh secret set MACOS_DEVELOPER_ID_P12_BASE64 --repo <仓库> --env macos-auto-signing
gh secret set MACOS_DEVELOPER_ID_P12_PASSWORD --repo <仓库> --env macos-auto-signing < devid.pw
```

其余文件类 secret 按第 2 节的表以同样方式写入。

Key ID 与 Issuer ID 先在网页上复制，再经剪贴板写入，写完清空剪贴板：

```sh
pbpaste | tr -d ' \r\n' | gh secret set APPLE_NOTARY_API_KEY_ID --repo <仓库> --env macos-auto-signing; pbcopy </dev/null
```

变量不是 secret，可以直接写入：

```sh
gh variable set IOS_APPSTORE_PROFILE_NAME --repo <仓库> --env ios-auto-upload --body 'mobe CI App Store Auto'
```

`APPLE_TEAM_ID` 同样经剪贴板写入。

### 3.6 核对（只看名称）

```sh
for env in macos-auto-signing ios-auto-upload; do
  gh api repos/<仓库>/environments/$env --jq '{protection_rules, deployment_branch_policy}'
  gh api repos/<仓库>/environments/$env/deployment-branch-policies --jq '.branch_policies[]|{name,type}'
  gh secret list --repo <仓库> --env $env
  gh variable list --repo <仓库> --env $env
done
gh secret list --repo <仓库>
```

要求：

- 两个环境都没有 `required_reviewers`，部署分支只有 `dev`；
- `macos-auto-signing` 有 5 个 secret，`ios-auto-upload` 有 6 个 secret 和 2 个变量；
- 仓库级 secret 中不出现这些名称。

值是否正确，只有第一次真实签名运行才能证明。在那之前结论为 UNKNOWN。

### 3.7 清理

1. 删除新建的两张证书及其私钥。按 SHA-1 用 `security delete-identity -Z` 精确删除（见第 4 节），不要删 stable 的。
2. 删除临时目录和「下载」中的相关文件，并从浏览器下载列表中移除。
3. 执行 `pbcopy </dev/null` 清空剪贴板，然后关闭终端。

APFS/SSD 上没有可靠的安全擦除，`rm` 之后清空废纸篓就是能做到的极限。这也是不保留本地副本的原因之一。

## 4. 实测经验（2026-12-20）

- **Developer ID 有效期约 13 个月，不是 5 年。** 新证书默认挂在 G2 中间证书下，新建页面不再有 Profile type 选项。stable 与自动轨道的证书到期日相近，导出和清理时都要按具体日期区分。
- **API key 名称上限 30 个字符。** 较长的名字会被拒，上传用 key 因此改名为 `mobe auto-track TF upload`。
- **负责人步骤经屏幕对话框交接。** 人机协同角色没有 macOS「辅助功能」权限，不能替负责人点击系统弹窗。需要负责人的步骤，用屏幕上的 `osascript` 对话框请负责人本人操作，例如：

  ```sh
  osascript -e 'display dialog "请输入登录钥匙串密码以导出 .p12，完成后点击继续" buttons {"继续"} default button 1'
  ```

  负责人完成后点「继续」，协同角色再往下做。
- **导出 `.p12` 会要求登录钥匙串密码。** 这个密码只由负责人输入，协同角色不经手。
- **只有 Account Holder 能做的步骤：**
  - 新建 Developer ID 证书；
  - 接受更新后的开发者协议；
  - 新建团队 API key（Admin 也可以）；
  - Apple 账户的双重认证。

  GitHub 设置页的再次验证也由负责人完成。

首次执行记录（2026-12-20，UTC 10:19 至 11:09，各步骤均 PASS）：

- Apple Distribution 证书挂在 Apple WWDR **G3** 中间证书下。今天的 TestFlight 流程不固定这张中间证书；若日后加固定，按 G3 核对。
- 负责人选择**不保留备份**。两张新身份在写入 secret 后即删除；续期或重设时一律新建证书。
- 删除钥匙串身份时，按证书 SHA-1 精确删除，避免误删 stable 的同类证书：

  ```sh
  security delete-identity -Z <SHA-1> ~/Library/Keychains/login.keychain-db
  ```

  删除后，登录钥匙串里会留下两条只有公钥的 CSR 记录。它们无害，可以留着，也可以在钥匙串访问中手动删除。
- 已有的 stable 凭据（公证 key、TestFlight 上传 key、两张证书）均未改动。`release-signing` 只新增了变量 `IOS_APPSTORE_PROFILE_NAME`（值为原描述文件名）。
- 没有撤销任何凭据，也没有派发任何 workflow。值是否正确，要到 P1 的第一次真实运行才能确认。

## 5. 证书登记与到期检查

| 证书 | 环境 | 有效期 |
| --- | --- | --- |
| Developer ID Application（stable） | `release-signing` | 约 13 个月 |
| Developer ID Application（自动轨道） | `macos-auto-signing` | 约 13 个月 |
| Apple Distribution（stable） | `release-signing` | 1 年 |
| Apple Distribution（自动轨道） | `ios-auto-upload` | 1 年 |

具体到期日与指纹只写在证书登记文件中，本页不重复，以免两处不一致。API key 没有到期日。

P1（#1482）新增以下内容（设计第 4.6 节）：

- **证书登记文件。** [`packaging/clients/signing-certificates.json`](../../packaging/clients/signing-certificates.json)，不含 secret，每张证书一行：类型、环境、公开 SHA-256 指纹、`notAfter`。`release-signing` 两行暂无指纹（带 `todo`），下一次 stable 签名或 TestFlight 运行在日志里打印导入证书的指纹后补上。
- **指纹核对。** 签名作业导入证书后，用 `check_signing_cert_expiry.py fingerprint` 核对实际证书的指纹：登记了就必须一致，不一致就停止；该环境暂无登记值时只警告并打印指纹。
- **到期检查。** `scripts/ci/check_signing_cert_expiry.py expiry` 只读登记文件，同一环境同一类证书按最晚的 `notAfter` 判断（续期期间新旧两行并存不会误报）：
  - gate 静态作业和 `nightly-auto.yml` 运行它，距到期不足 60 天或已过期时都只输出警告，PR 不因此变红；
  - `package-clients.yml` 与 `testflight.yml` 的 admit 带 `--fail-on-expired` 只查本次要用的环境，过期即失败，发布在准入阶段停止。
- **上传后交给测试组。** `testflight.yml` 上传后等 App Store Connect 处理完，要求构建的 `usesNonExemptEncryption` 为 false，再交给内部测试组（`IOS_TESTFLIGHT_GROUP` 或唯一的内部组）。TestFlight 仍只做内部测试。
- **ROADMAP 条目。** 在 [ROADMAP.md](../../ROADMAP.md) 中新增一条「签名证书续期」，写明四张证书的到期日、触发条件（60 天警告）和本页第 6 节的步骤。

## 6. 续期与轮换

通用顺序：

1. 新建凭据。
2. 提 PR，在证书登记中**加上**新证书的一行，旧行保留。过渡期内新旧两张证书都能通过指纹核对。
3. PR 合入后，覆盖同名 secret。
4. 由下一次真实运行验证。
5. 提 PR 删除旧证书的登记行，再处理旧凭据。

覆盖同名 secret 用的是第 3.5 节的同一组命令，只是把 `--env` 换成对应环境。旧值会被直接替换，不需要先删除。

### 6.1 Developer ID Application（自动轨道与 stable）

- **新建。** 按 3.1 新建一张证书并导出。
- **覆盖。** 自动轨道写 `macos-auto-signing`，stable 写 `release-signing`。覆盖以下两个 secret：
  - `MACOS_DEVELOPER_ID_P12_BASE64`
  - `MACOS_DEVELOPER_ID_P12_PASSWORD`
- **登记。** 按通用顺序第 2 步，先合入新证书的登记行，再覆盖 secret；否则指纹核对会让签名作业停止。
- **验证：**
  - 自动轨道：等下一次 internal 发布（或在 dev 上派发 `package-clients.yml`，`track=internal`、`signing=formal`、`platforms=macos`），确认签名、公证、staple 和指纹核对都通过。
  - stable：要等一次经负责人审批的正式运行才能验证；在那之前写 UNKNOWN。
- **旧证书：** 例行续期时**不要撤销**，让它自然到期。经安全时间戳签名并公证的 app，在证书到期后仍然有效；撤销则可能影响已经分发的 app。只有怀疑私钥泄漏时才撤销，并且须由负责人决定，同时按设计第 4.5 节处理受影响的版本。

### 6.2 Apple Distribution 与描述文件（自动轨道与 stable）

- **新建。** 按 3.2 新建证书，再**编辑原描述文件**，把证书换成新证书，名称保持不变，然后重新下载。
- **覆盖。** 自动轨道写 `ios-auto-upload`，stable 写 `release-signing`。覆盖以下三个 secret：
  - `IOS_DIST_CERT_P12_BASE64`
  - `IOS_DIST_CERT_PASSWORD`
  - `IOS_APPSTORE_PROFILE_BASE64`

  描述文件名不变，`IOS_APPSTORE_PROFILE_NAME` 也不用改。
- **登记。** 与 6.1 相同。
- **验证：** 下一次 `testflight.yml` 上传成功，并且构建出现在 TestFlight 中。
- **旧证书：** 新证书验证通过后，可以在 Certificates 中撤销旧的 Distribution 证书。撤销前先核对 Apple 当时的说明，确认撤销不影响已在 TestFlight 或 App Store 上的构建。

### 6.3 App Store Connect API key（公证与上传，自动轨道与 stable）

key 没有到期日，只在怀疑泄漏、人员变动或定期轮换时更换。

- **新建。** 按 3.3 新建一把同角色的团队密钥。
- **覆盖：**
  - 公证 key：覆盖 `APPLE_NOTARY_API_KEY_P8_BASE64`、`APPLE_NOTARY_API_KEY_ID`、`APPLE_NOTARY_API_ISSUER_ID`；
  - 上传 key：覆盖 `ASC_API_KEY_P8_BASE64`、`ASC_API_KEY_ID`、`ASC_API_ISSUER_ID`。

  Issuer ID 不随 key 变化，但为了步骤一致，照样覆盖。
- **验证：** 下一次公证或 TestFlight 上传成功。
- **旧 key：** 验证通过后，在 Team Keys 中撤销旧 key，撤销立即生效。撤销前确认没有其他环境仍在使用它：stable 和自动轨道各用各的 key。

### 6.4 续期完成后

- 更新证书登记文件与 ROADMAP 条目中的到期日。
- 在 PR 正文记录：
  - 新旧证书的到期日；
  - 验证用的 run ID；
  - 旧凭据的处理方式（自然到期、已撤销或保留）；
  - 每一步的 PASS / FAIL / BLOCKED。

## 相关文档

- [macOS 签名 secret 配置](macos-signing-secrets.md)：最初的 `release-signing` 配置。
- [iOS TestFlight 内测发布](ios-testflight.md)
- [KP-100](../reference/known-problems.md#kp-100-仓库里的-workflow-条件不是签名凭据的安全边界)：仓库里的条件判断不是安全边界。
