# 五端打包 workflow

日期：2026-12-09。状态：设计定稿（owner 2026-12-09 已裁定），S1/S2/S3（五端全部启用）与 S4a（macOS 正式签名）已接入。
范围：macOS arm64、Windows x86-64、Linux x86-64、Android arm64、iOS arm64 五端安装包，由一个 GitHub Actions workflow 按同一源提交构建。
起点：owner 2026-12-09「准备建立完整的5端打包workflow」，同日裁定五端范围、包格式、候选包发布方式与签名阶段划分。

## 1. 目标

- 一次触发、同一个 40 位源提交，产出五端安装包与一份汇总清单（每个产物的平台、文件名、SHA-256、签名状态、源提交）。
- 每端的打包逻辑仍在 `scripts/build/` 的单一脚本里，workflow 只负责准备工具链、调用脚本、校验与上传；本机手工打包与 CI 打包走同一脚本。
- 候选阶段产出「可安装的候选包」（ad hoc / 一次性本地测试 keystore，`distributable: no`）并自动发到 GitHub Release（标 `prerelease`，明确说明「未正式签名，仅供测试」）；正式签名与上架作为后续 S4 阶段，凭据到位并经 owner 批准后接入。

## 2. 现状（dev @ `538eed529c`，S1 基线 rebase 至最新 `origin/dev`）

| 端 | 壳 | 打包脚本 | 产物 | 签名 | CI |
| --- | --- | --- | --- | --- | --- |
| macOS arm64 | `clients/native/src-tauri`（Tauri 桌面壳，内置 PBS Python 运行时，`mobe gui` 子进程） | `scripts/build/package-macos-shell.sh` | `mobe.app` + `.dmg`（正式版为 `*_aarch64-signed.dmg`） | 默认 ad hoc；`--developer-id` 走 `packaging/clients/sign_bundle.py` 签名、公证、staple | S1 接入候选 ad hoc（`desktop-macos`）；S4a 接入正式签名与公证（`desktop-macos-signed`，`runs-on: [macos-signing]` + `environment: release-signing`） |
| Windows x86-64 | 同一桌面壳，`launcher/src/platform/windows.rs` 已有（`command.rs` 指向 `runtime/python.exe`，`icons/icon.ico` 已就绪） | `scripts/build/package-windows-shell.ps1`（内置 `runtime-lock.json` 的 `x86_64-pc-windows-msvc` PBS 运行时） | NSIS 安装包（`*-setup.exe`） | S3 候选未正式签名；S4 正式签名 | S3 接入 `package-clients.yml`（复用 `wheels` `windows/amd64` 产物 + 静默安装校验 + `windows-2025` 启动冒烟） |
| Linux x86-64 | 同一桌面壳 | `scripts/build/package-linux-shell.sh`（内置 `runtime-lock.json` 的 `x86_64-unknown-linux-gnu` PBS 运行时） | AppImage + deb | 候选未签名；无平台代码签名要求 | S2 接入 `package-clients.yml`（复用 `wheels` `linux/amd64` 产物 + `xvfb` 启动冒烟） |
| Android arm64 | 同一 Tauri 2.12.3 源，`tauri.android.conf.json`，移动端不跑 daemon，经 Tailcat 连 PC | `scripts/build/package-android-apk.sh` | 签名 APK + `manifest.json` | `MOBE_ANDROID_KEYSTORE` 指定时用它（不存在即失败）；未指定时在输出目录生成本地 PKCS12 keystore 签名 | S1 接入 `package-clients.yml`（候选本地 keystore） |
| iOS arm64 | 同上，`tauri.ios.conf.json` | `scripts/build/package-ios-app.sh`（simulator / device） | `Mobe.app`（zip 归档）+ `manifest.json`，无 `.ipa` | 只 ad hoc（KP-100 签名隔离，拒绝其它身份） | S1 接入 `package-clients.yml`（候选 ad hoc） |

另外，`wheel-release.yml` 已在五个原生 runner（macos-15、macos-15-intel、windows-2025、Linux amd64/arm64）构建 mobe wheel，桌面包可以复用同一构建链路与源提交绑定规则。

移动端的已有证据：#430（`intg/core-mobile`）合入了移动核、桥、Tauri 移动壳与打包脚本；五段旅程 live E2E 在 2026-12-07 于隔离双 PC 环境 5/5 PASS（未在最终 rebase 后的 head 上重跑）；iOS 模拟器与 Android 模拟器的 G0 探针 PASS；真机、蜂窝切换、G1–G3 产品闭环均为 UNKNOWN / BLOCKED。

## 3. 与既有裁定的关系（owner 2026-12-09 已确认）

| 既有裁定 | 本方案的影响 |
| --- | --- |
| 2026-11-20「打包不在 CI 做」（`package-macos-shell.sh` 文件头、`packaging/clients/README.md`） | 已由 owner 2026-12-09 裁定取代：五端候选打包接入 `.github/workflows/package-clients.yml`；手工脚本仍可本机运行。合入 dev 前需同步更新旧的 CI 策略白名单测试（见第 4 节）。 |
| 2026-11-15「没有 Windows 目标」（`packaging/clients/README.md`） | 2026-11-21 已解除「Windows 不排期」，owner 2026-12-09 已确认纳入 Windows x86-64（NSIS）桌面包（S3 启用）。 |
| KP-100 签名隔离：仓库脚本不碰开发者证书 | 候选阶段严格保持：macOS / iOS 只 ad hoc，Android 用脚本在输出目录生成的本地一次性 keystore（且私钥不上传），workflow 不引用任何 secret。正式签名留待 S4，凭据只在受保护 environment 中注入。 |

## 4. workflow 结构

文件：`.github/workflows/package-clients.yml`。

- 触发：
  - 仅 `workflow_dispatch`（输入 `sha`、`track`、`platforms`、`signing`；`platforms` 默认 `all`，`signing` 默认 `candidate`），只允许从 `refs/heads/dev` 派发，沿用 `wheel-release.yml` 的 dev 派发校验并与 `gate_scope_policy.py` 的发布授权模型对齐；不挂在 PR 上，不进 gate。
- 签名开关（`inputs.signing`）：
  - `candidate`（默认）：macOS / iOS 仅 ad hoc，Linux 未签名，Android 仅输出目录临时本地 keystore，不引用任何 secret。
  - `formal`（S4a 起支持 macOS 正式签名）：macOS 切换到 `desktop-macos-signed`（不跑 ad hoc `desktop-macos`），在专用 `[macos-signing]` runner（不含 `self-hosted`）与受审批保护的 `environment: release-signing` 中解锁 `/Users/mobe-release-ci/signing.keychain-db`（secret `MACOS_SIGNING_KEYCHAIN_PASSWORD` 仅限解锁步骤 `env`），调用 `package-macos-shell.sh --developer-id --discover-identity --notary-profile mobe-notary --source-sha "$SOURCE_SHA"`，核对 Team ID `X477ZWLC8H`，退出时（`if: always()`）上锁并恢复用户 keychain 搜索列表；其它平台（Linux / Android / iOS）仍构建候选包并在总清单与 Release 说明中按平台逐项标明签名状态。
- 作业：
  1. `admit`：`ubuntu-24.04`，校验 `workflow_dispatch` 且 ref 为 `refs/heads/dev`、源提交 40 位 SHA（须为当前 `dev` 祖先）、`platforms` 子集与 `signing`（`candidate` / `formal`），解析版本号与各端开关（含 `run_macos_signed`；`signing=formal` 且仅选 macOS 时跳过 `wheels`）。
  2. `wheels`：复用 `wheel-release.yml` 的原生构建与安装冒烟方式（不改 `wheel-release.yml`，避免触碰其 `workflow_dispatch`-only 权限门禁）。现已覆盖全部三个桌面端原生 wheel：`darwin/arm64`（`macos-15`）、`windows/amd64`（`windows-2025`）与 `linux/amd64`（`ubuntu-24.04` + `manylinux2014`）。
  3. `desktop-macos`：`macos-15`（`signing == 'candidate'`），调用 `scripts/build/package-macos-shell.sh --source-sha "$SOURCE_SHA" --out "$RUNNER_TEMP/macos-out"`（ad hoc，含 `verify_staged`、`verify_bundle`、`smoke_sigterm`、`smoke_kill9` 与 `collect`），补发标准化 `manifest.json`（`--mode candidate`）并上传候选产物。
  4. `desktop-macos-signed`：`[macos-signing]` + `environment: release-signing`（`workflow_dispatch` + `refs/heads/dev` + `signing == 'formal'`），无 `persist-credentials`、无缓存、不上传钥匙串/证书。记录原用户 keychain 搜索列表 → 用 `MACOS_SIGNING_KEYCHAIN_PASSWORD` 解锁 `/Users/mobe-release-ci/signing.keychain-db` 并加入搜索列表 → 调用 `package-macos-shell.sh --developer-id --discover-identity --notary-profile mobe-notary --source-sha "$SOURCE_SHA" --out "$RUNNER_TEMP/macos-out"` → 校验签名 `.dmg` 的 `TeamIdentifier == X477ZWLC8H` → 运行 `emit-macos --mode formal` 写入 `distributable: "yes"` 与公证 submission id → 上传 `client-macos-arm64` → `if: always()` 上锁 keychain 并恢复原搜索列表。
  5. `desktop-windows`：`windows-2025`（`pwsh`，原生命令逐条检查 `$LASTEXITCODE`），下载 `wheels` 的 `client-wheel-windows-amd64`，调用 `scripts/build/package-windows-shell.ps1 -SourceSha $env:SOURCE_SHA -Wheel <whl> -Out <out>`（Tauri `nsis`，内置 `x86_64-pc-windows-msvc` PBS 运行时，`/S /D=<dir>` 静默安装后 `verify_runtime.py` 核对字节一致 + `smoke_windows_bundle.py` 启动/单实例/强杀与重启冒烟），补发标准化 `manifest.json`（`emit-windows`）并上传候选产物。
  6. `desktop-linux`：`ubuntu-24.04`，下载 `wheels` 的 `client-wheel-linux-amd64`，调用 `scripts/build/package-linux-shell.sh --source-sha "$SOURCE_SHA" --wheel <whl> --out "$RUNNER_TEMP/linux-out"`（Tauri `appimage,deb`，内置 `x86_64-unknown-linux-gnu` PBS 运行时，双格式 `verify_runtime.py` 校验 + `dbus-run-session -- xvfb-run -a` 启动冒烟），补发标准化 `manifest.json` 并上传候选产物。
  7. `mobile-android`：`ubuntu-24.04` + runner 预装 SDK/NDK/JDK（缺 `android-34` / `build-tools;34.0.0` 时经 `sdkmanager` 补齐），调用 `scripts/build/package-android-apk.sh arm64`，不传 `MOBE_ANDROID_KEYSTORE`（本地临时 keystore 仅留工作目录，绝不上传 `.p12`），输出 APK、标准化 `manifest.json`、验签/DEX 日志与 `SHA256SUMS`。
     修订（2026-12-20，owner 裁定，[决策](../reference/decisions.md#d-android-persistent-key)）：改用持久签名密钥。作业在不设审批的 `android-candidate` 环境运行，先 `--build-only` 构建，只在签名一步解码密钥并以 `--sign-staged` 签名、核验固定证书 SHA-256，`always()` 清理；上文「不引用任何 secret」对 Android 不再成立。旧候选包需卸载一次（KP-473）。
  8. `mobile-ios`：`macos-15`，调用 `scripts/build/package-ios-app.sh simulator` 与 `device`（仅 ad hoc），用 `ditto` 分别打包为 `.app.zip` 单文件，输出标准化 `manifest.json`、`codesign`/`otool` 日志与 `SHA256SUMS`（`.ipa` 留待 S4 正式签名）。
  9. `manifest`：`ubuntu-24.04`，下载本次 run 所有已启用端的产物与 `manifest.json`（macOS 接受 `desktop-macos` 或 `desktop-macos-signed` 二选一），逐文件重算并核对 SHA-256 与 `sourceCommit`，生成总清单 `clients-manifest.json`（含逐平台 `signing.byPlatform`）与根级 `SHA256SUMS`，归集发布包 artifact。
  10. `release`：`ubuntu-24.04`，`if: github.ref == 'refs/heads/dev'`（全 workflow 仅 `workflow_dispatch`），单独申请 `permissions: { contents: write }`（其余作业与顶层均 `contents: read`）。校验 `SHA256SUMS` 后用 `client_packaging_manifest.py render-release-notes` 生成按平台标注签名状态的发布说明，通过 `gh release create --prerelease`（重复触发同 tag 时验证为 prerelease 后更新）发布 `clients-<track>-<shortsha>`。
- 安全与门禁：所有外部 action 钉 40 位 commit SHA；顶层 `permissions: { contents: read }`；仅 `release` 持 `contents: write`；不用 `pull_request` / `pull_request_target`；任何作业不标 `self-hosted`。策略门禁白名单仅对 `package-clients.yml` 的最小面开口：`tests/support/ci_download/gate_scope_policy.py`（登记 `release` 的 `contents: write` 授权与 `desktop-macos-signed` 的 `[macos-signing]` / `release-signing` 独占约束）、`tests/support/ci_download/runners.py`（登记 `macos-signing` 为主机 runner，PR workflow 不可用）、`tests/tooling/ci/tailcat_wheel/test_wheel_builds_record_public_remote.py`（`DECLARED` 登记为 `publish`）、`tests/tooling/release/shell/signing/test_signing_only_by_switch.py`（仅允许 `package-clients.yml::desktop-macos-signed` 传 `--developer-id`、引用 `MACOS_SIGNING_KEYCHAIN_PASSWORD` 与做 unlock/lock/search-list 操作，其余作业与所有其它 workflow 保持全禁，所有 workflow 仍严禁直接调 `sign_bundle`）。

## 5. 分步施工

| 步 | 内容 | 依赖 |
| --- | --- | --- |
| S0 | 本文定稿；owner 确认第 3 节与第 6 节（已完成，2026-12-09） | — |
| S1 | workflow 骨架 + macOS、Android、iOS 三个已有脚本接入 CI（候选签名）、Windows/Linux 占位（`if: false`）、汇总清单、候选包自动发 GitHub Release（prerelease） | S0 |
| S2 | Linux 桌面包（AppImage + deb）：运行时锁补 Linux 目标的正式用途、`package-linux-shell.sh`、启动冒烟、启用 `desktop-linux` | S1 |
| S3 | Windows 桌面包（NSIS，**已接入**，2026-12-09）：`runtime-lock.json` 补 `x86_64-pc-windows-msvc`（PBS 20261110）、`stage_runtime.py` / `verify_runtime.py` / `launcher/src/command.rs` 支持 Windows PBS 布局与 `icon.ico`、`package-windows-shell.ps1` + `smoke_windows_bundle.py`、`wheels` 加 `windows-2025`、启用 `desktop-windows` 与 `emit-windows` | S1 |
| S4a | macOS 正式签名与公证（**已接入**，2026-12-09）：打开 `inputs.signing=formal` 分支，新增 `desktop-macos-signed`（`runs-on: [macos-signing]`、`environment: release-signing`、独立 keychain `/Users/mobe-release-ci/signing.keychain-db`、公证 profile `mobe-notary`、Team ID `X477ZWLC8H`），`emit-macos --mode formal` 记录 `distributable: yes` 与公证 submission id，Release 说明逐平台标注签名状态；待合入 `dev` 后首次审批试跑 | owner 批准、communicator runner 就绪（已完成） |
| S4b–d | 其余三端正式签名（**待证书**）：Windows 代码签名（Authenticode / EV）、Android 发布 keystore、iOS 发布证书与 `.ipa`；凭据到位后各自进受保护 environment 接入 | Windows / Android / iOS 正式证书到位 |
| S5 | 候选包自动发 GitHub Release（prerelease，已随 S1 落地）；正式 macOS 签名版的发布编排已由 `release-desktop.yml` 接入（2026-12-12）：先要求同版本 stable wheel 与公网清单可见且 wheel 字节逐项吻合，再以 formal run/attempt 的未过期 bundle artifact 绑定预发布的四个对象，核对签名清单后把 DMG 和三个清单附到不可变 `v<VERSION>` Release；不另写 R2。真实签名、公证和正式附加仍待逐次批准试跑 | S1（候选 prerelease）/ S4（正式版） |

## 6. owner 2026-12-09 已决定

1. **五端范围**：macOS arm64、Windows x86-64、Linux x86-64、Android arm64、iOS arm64，不加其它架构（不含 macOS x86-64、Linux arm64、Android x86_64 模拟器产物）。
2. **桌面包格式**：Linux 出 AppImage + deb（Tauri 同一次 bundle）；Windows 出 NSIS（Tauri 默认、免管理员按用户安装）。
3. **候选包发布**：候选包自动发到 GitHub Release，标 `prerelease`，tag 形如 `clients-<track>-<shortsha>-candidate`（2026-12-21 起候选包带 `-candidate` 后缀，正式签名为 `clients-<track>-<shortsha>`），说明中写明「未正式签名，仅供测试」。
4. **正式签名与凭据**：当前凭据未齐备（Apple 证书已有，待本地 macOS runner 协调；Android 与 Windows 证书尚无）。本阶段（S1–S3）一律只做候选签名且不引用任何 secret；在 workflow 与设计稿中保留 `signing` 输入（默认 `candidate`，预留 `formal` 给 S4）。

## 7. 验收口径

- 每端产物绑定源提交与 SHA-256；源变化后不沿用旧结论。
- 桌面三端：托管 runner 上安装并启动冒烟，记为「GitHub 托管 runner」，不等于真机通过。
- 移动两端：CI 只证明可构建、签名校验通过、包内结构正确；装载与连通沿用模拟器证据，真机记 BLOCKED，直到有设备。
