# 五端打包 workflow（WIP）

日期：2026-12-09。状态：WIP，方案草稿，未实施。
范围：macOS、Windows、Linux 三个桌面端与 Android、iOS 两个移动端的安装包，由一个 GitHub Actions workflow 按同一源提交构建。
起点：owner 2026-12-09「准备建立完整的5端打包workflow」。

## 1. 目标

- 一次触发、同一个 40 位源提交，产出五端安装包与一份汇总清单（每个产物的平台、文件名、SHA-256、签名状态、源提交）。
- 每端的打包逻辑仍在 `scripts/build/` 的单一脚本里，workflow 只负责准备工具链、调用脚本、校验与上传；本机手工打包与 CI 打包走同一脚本。
- 先产出「可安装的候选包」（ad hoc / 调试签名，`distributable: no`），正式签名与上架作为后续阶段，各自需要 owner 批准凭据接入。

## 2. 现状（dev @ `538eed529c`）

| 端 | 壳 | 打包脚本 | 产物 | 签名 | CI |
| --- | --- | --- | --- | --- | --- |
| macOS arm64 | `clients/native/src-tauri`（Tauri 桌面壳，内置 PBS Python 运行时，`mobe gui` 子进程） | `scripts/build/package-macos-shell.sh` | `mobe.app` + `.dmg` | 默认 ad hoc；`--developer-id` 走 `packaging/clients/sign_bundle.py` 签名、公证、staple | 无（owner 2026-11-20：只手工打包） |
| Windows x86-64 | 同一桌面壳，`launcher/src/platform/windows.rs` 已有 | 无 | 无 | 无 | 无 |
| Linux x86-64 | 同一桌面壳 | 无（`runtime-lock.json` 已有 `x86_64-unknown-linux-gnu` 运行时，只供 staging 测试） | 无 | 无 | 无 |
| Android arm64 | 同一 Tauri 2.12.3 源，`tauri.android.conf.json`，移动端不跑 daemon，经 Tailcat 连 PC | `scripts/build/package-android-apk.sh` | 签名 APK + `manifest.json` | `MOBE_ANDROID_KEYSTORE` 指定时用它（不存在即失败）；未指定时在输出目录生成本地 PKCS12 keystore 签名 | 无 |
| iOS arm64 | 同上，`tauri.ios.conf.json` | `scripts/build/package-ios-app.sh`（simulator / device） | `Mobe.app` + `manifest.json`，无 `.ipa` | 只 ad hoc（KP-100 签名隔离，拒绝其它身份） | 无 |

另外，`wheel-release.yml` 已在五个原生 runner（macos-15、macos-15-intel、windows-2025、Linux amd64/arm64）构建 mobe wheel，桌面包可以直接消费同一次 wheel 产物。

移动端的已有证据：#430（`intg/core-mobile`）合入了移动核、桥、Tauri 移动壳与打包脚本；五段旅程 live E2E 在 2026-12-07 于隔离双 PC 环境 5/5 PASS（未在最终 rebase 后的 head 上重跑）；iOS 模拟器与 Android 模拟器的 G0 探针 PASS；真机、蜂窝切换、G1–G3 产品闭环均为 UNKNOWN / BLOCKED。

## 3. 与既有裁定的关系（需 owner 确认）

| 既有裁定 | 本方案的影响 |
| --- | --- |
| 2026-11-20「打包不在 CI 做」（`package-macos-shell.sh` 文件头、`packaging/clients/README.md`） | 本方案把打包放进 CI，按 owner 2026-12-09 指示取代；脚本仍可手工运行。 |
| 2026-11-15「没有 Windows 目标」（`packaging/clients/README.md`） | 2026-11-21 已解除「Windows 不排期」；本方案加入 Windows 桌面包。 |
| KP-100 签名隔离：仓库脚本不碰开发者证书 | 候选阶段保持：macOS / iOS 只 ad hoc，Android 用脚本在输出目录生成的本地 keystore。正式签名另开阶段，凭据只在受保护 environment 中注入。 |

## 4. workflow 结构草案

文件：`.github/workflows/package-clients.yml`（名称待定）。

- 触发：`workflow_dispatch`（输入 `sha`、`track`、`platforms`），只允许从 dev 派发，同 `wheel-release.yml` 的 `Require dev dispatch` 做法；不挂在 PR 上，不进 gate。
- 作业：
  1. `wheels`：复用 `wheel-release.yml` 的构建（抽成 reusable workflow，或下载同一 run 的 wheel artifact），桌面三端共用。
  2. `desktop-macos`：`macos-15`，`package-macos-shell.sh`（ad hoc）→ `smoke_bundle.py`。
  3. `desktop-windows`：`windows-2025`，新脚本 `package-windows-shell.ps1`（Tauri `nsis` 或 `msi`，内置 Windows PBS 运行时）。
  4. `desktop-linux`：`ubuntu-24.04`，新脚本 `package-linux-shell.sh`（Tauri `appimage` / `deb`，内置 Linux PBS 运行时）。
  5. `mobile-android`：`ubuntu-24.04` + 固定版本 SDK/NDK/JDK，`package-android-apk.sh arm64`，不传 keystore（脚本在输出目录生成本地 keystore）。
  6. `mobile-ios`：`macos-15`，`package-ios-app.sh`，先 simulator 与 device 两种 `.app`（ad hoc），`.ipa` 待正式签名阶段。
  7. `manifest`：汇总五端 `manifest.json`，生成一份带 SHA-256 的总清单并作为 artifact 上传。
- action 钉 commit SHA，`permissions: contents: read`，候选阶段不引用 secret。

## 5. 分步施工

| 步 | 内容 | 依赖 |
| --- | --- | --- |
| S0 | 本文定稿；owner 确认第 3 节与第 6 节 | — |
| S1 | workflow 骨架 + macOS、Android、iOS 三个已有脚本接入 CI（候选签名），汇总清单 | S0 |
| S2 | Linux 桌面包：运行时锁补 Linux 目标的正式用途、`package-linux-shell.sh`、启动冒烟 | S1 |
| S3 | Windows 桌面包：Windows PBS 运行时锁、`package-windows-shell.ps1`、启动冒烟（托管 runner 证据，非真机） | S1 |
| S4 | 正式签名：macOS Developer ID + 公证、Windows 代码签名、Android 发布 keystore、iOS 发布证书与 `.ipa`；凭据进受保护 environment | owner 批准凭据 |
| S5 | 发布：挂到 GitHub Release / R2，与 wheel 发布同一 track | S4 |

## 6. 待 owner 决定

1. 「5 端」是否就是 macOS arm64、Windows x86-64、Linux x86-64、Android arm64、iOS arm64；是否还要 macOS x86-64、Linux arm64、Android x86_64（模拟器）。
2. Linux 包格式：AppImage、deb，或两者。Windows 包格式：NSIS 还是 MSI。
3. 候选包是否发到 GitHub Release（标 prerelease），还是只留 workflow artifact。
4. 正式签名凭据（Apple Developer ID / App Store、Windows 证书、Android 发布 keystore）由谁提供、何时接入。

## 7. 验收口径

- 每端产物绑定源提交与 SHA-256；源变化后不沿用旧结论。
- 桌面三端：托管 runner 上安装并启动冒烟，记为「GitHub 托管 runner」，不等于真机通过。
- 移动两端：CI 只证明可构建、签名校验通过、包内结构正确；装载与连通沿用模拟器证据，真机记 BLOCKED，直到有设备。
