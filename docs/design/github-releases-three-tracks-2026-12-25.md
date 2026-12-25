# GitHub Releases 收敛为 stable（按版本）、nightly、internal 三条发布线（2026-12-25）

状态：已裁定，待实现（2026-12-25；方向见 #3094 负责人裁定，Q1–Q3 由总协调员于 2026-12-25 确认，实现议题 #3095）。本文只改设计文档与决策索引，不改 workflow、脚本或产品代码。

关联：父议题 #1473、设计子议题 #3094、实现子议题 #3095；相关 #1474、#1482、#1484、#1605、#2550。决策索引：[d-github-releases-three-tracks](../reference/decisions.md#d-github-releases-three-tracks)。

本文更新 [三轨五端同发设计](internal-five-platform-release-2026-12-20.md)（[d-five-platform-release](../reference/decisions.md#d-five-platform-release)）中关于 GitHub Releases 载体与 `package-clients.yml` 发布去向的约定；未涉及的构建、签名环境、R2 布局与 iOS TestFlight 规则保持不变。

## 1. 现状与问题（基线 `origin/dev` `214345259c`）

在 2026-12-25 清理前，`Hyprial/mobe` 的 GitHub Releases 页面混有四类条目（共 35 条）：

1. **按提交生成的客户端预发布（14 条）**：`package-clients.yml` 的 `release` 作业每次运行都创建 `clients-<track>-<sha7>`（或 `-candidate`）预发布（标题如 `Mobe Clients internal (ae5bdd1) [macOS Signed]`、`[Candidate - 未正式签名]`），导致 Releases 页面随每日构建持续膨胀，难以按版本或轨道辨识。
2. **重复的 `stable` 滚动条目（1 条）**：`wheel-release.yml` 把稳定版 5 个 CLI wheel 挂在 `stable` Release（`stable (v0.5.6.2)`），而 `release-desktop.yml` 把桌面包挂在 `v0.5.6.2` Release，同一个正式版本拆成两条条目，且 `v0.5.6.2` 缺少 CLI wheel。
3. **两条滚动轨道（2 条）**：`internal`（`internal @ ae5bdd16`）与 `nightly`（`mobe nightly (rolling)`）目前仅挂载 5 个 CLI wheel，不挂载桌面/移动客户端包。
4. **历史正式版与旧测试条目**：`v0.5.5.5`–`v0.5.6.2`（6 条）、空资产的 `v0.5.4`（标题 `Hyprial 0.5.4`）以及 11 条旧桌面测试预发布 `desktop-v0.1.2-test-r5..r14` / `desktop-v0.1.3-test-r15`。

### 消费者核对（只读核对 `origin/dev` 源码）

- **用户侧安装与升级（`install.sh`、`install.ps1`、`mobe daemon upgrade`）**：全部从 `https://dl.hyprial.com/wheel/<track>/SHA256SUMS`（R2）下载，不读取 GitHub Releases 的 `stable` 或 `clients-*`。
- **仓库内 CI 与验证脚本**：
  - 读写 `stable` Release：`scripts/ci/attach_wheel_assets.py`、`scripts/ci/stable_release.py`、`scripts/ci/verify_public_stable.py`、`scripts/ci/desktop_release.py`、`scripts/verify/test-wheel-on-windows.ps1`。
  - 读写 `clients-<track>-<sha7>[-candidate]` Release：`.github/workflows/package-clients.yml`、`scripts/ci/track_release.py`、`scripts/ci/track_manifest.py`、`scripts/ci/desktop_release.py`，及对应单测 `tests/tooling/release/**`。
- **Git tag 轨道指针**：`stable`、`nightly`、`internal` 三个 **git tag** 由 `scripts/ci/release_tracks.py` 与 `scripts/ci/check-release-tracks.py` 作为轨道提交指针使用，必须保留。

## 2. 目标模型：三条发布线规范

GitHub Releases 页面收敛为且仅保留以下三种发布线：

| 发布线 | Git Tag | GitHub Release | Title 规范 | Prerelease | Latest | 资产集合 |
| --- | --- | --- | --- | --- | --- | --- |
| **stable** | `v<VERSION>`（不可变）+ `stable`（仅作 git tag 指针，**不建 Release**） | 每版 1 条：`v<VERSION>` | `v<VERSION>` | `false` | 最新稳定版为 `true` | 5 个 CLI `.whl` + `SHA256SUMS` + 桌面安装包（macOS/Windows/Linux）+ `manifest-*.json` + `clients-manifest.json` + `clients-SHA256SUMS` |
| **nightly** | `nightly`（滚动） | 仅 1 条：`nightly` | `nightly @ <sha8>` | `true` | `false` | 最新提交的 5 个 CLI `.whl` + `SHA256SUMS` + 桌面/移动客户端 + `manifest-*.json` + `clients-manifest.json` + `clients-SHA256SUMS` |
| **internal** | `internal`（滚动） | 仅 1 条：`internal` | `internal @ <sha8>` | `true` | `false` | 同上 |

### 关键约束

- **不再出现按提交命名的 Release**：移除 `clients-<track>-<sha7>`、`clients-<track>-<sha7>-candidate` 与 `[Candidate - 未正式签名]` 条目。
- **候选构建（`signing=candidate`）永不建 Release**：候选包仅以 GitHub Actions workflow artifact（`mobe-clients-<track>-<sha7>-<attempt>`，14 天保留）供内部验证。
- **`stable` 仅保留 git tag 指针**：删除独立的 `stable` GitHub Release 对象，但**绝不删除 `stable` git tag**；从 `v0.5.7` 起，CLI wheel 与桌面客户端资产合并挂在同一 `v<VERSION>` Release 下。

## 3. 资产隔离与校验文件防冲突

将 CLI wheel 与客户端包合并至同一条 GitHub Release 时，二者原先都生成同名校验文件 `SHA256SUMS`，直接合并会产生覆盖与竞态。本设计将两套资产彻底隔离：

1. **校验文件名拆分（Q1 已定）**：
   - CLI wheel 保留 **`SHA256SUMS`**（5 个平台 `.whl` 的校验表，兼容现有 wheel 消费习惯）。
   - 客户端包校验文件改名为 **`clients-SHA256SUMS`**（覆盖安装包、`manifest-*.json`、`clients-manifest.json`，与 `clients-manifest.json` 命名一致；在 `scripts/build/client_packaging_manifest.py` 中统一生成与校验）。
2. **清理边界互不越界**：
   - `scripts/ci/attach_wheel_assets.py` 的过期资产清理仅限 wheel 域（`*.whl`、`SHA256SUMS`、`SHA256SUMS.*`），绝不删除任何客户端资产。
   - 新增/更新的客户端附着逻辑仅管理客户端域（`*.dmg`、`*.exe`、`*.AppImage`、`*.deb`、`*.apk`、`manifest-*.json`、`clients-manifest.json`、`clients-SHA256SUMS`、`clients-SHA256SUMS.*`），绝不删除任何 wheel 资产。

## 4. Workflow 与脚本发布语义

### 4.1 `package-clients.yml` 职责收窄

- 删除 `package-clients.yml` 中的 `release` 作业；该 workflow 只负责构建、签名、单端校验与汇总 `manifest` 作业。
- `manifest` 作业生成 `clients-manifest.json` 与 `clients-SHA256SUMS`，并以 `mobe-clients-<track>-<short_sha>-<attempt>` 上传为 workflow artifact。
- `signing=candidate` 与 `signing=formal` 在此阶段均不写 GitHub Releases。

### 4.2 `internal` 与 `nightly` 滚动发布（`track-release.yml` + `wheel-release.yml`）

- `track-release.yml` 按同一 `SOURCE_SHA` 派发 `wheel-release.yml`（stage）、`package-clients.yml`（`signing=formal`）与 `testflight.yml`。
- `track_release.py` 从成功的 `package-clients` run 下载并核对 artifact `mobe-clients-<track>-<short_sha>-<attempt>`（核对 `clients-SHA256SUMS`、`clients-manifest.json` 与逐文件 sha256），不再读取 `clients-<track>-<sha7>` 预发布 Release。
- `wheel-release.yml` 发布阶段按顺序执行：
  1. 发布 5 个 CLI wheel 到 R2 `wheel/<track>/`；
  2. 将 5 个 CLI wheel + `SHA256SUMS` 附到滚动 Release `<track>`（仅清理 wheel 域旧资产）；
  3. 将经核对的客户端安装包 + `manifest-*.json` + `clients-manifest.json` + `clients-SHA256SUMS` 附到同一滚动 Release `<track>`：先上传新文件并回读校验，再原子切换 `clients-SHA256SUMS` 与 `clients-manifest.json` 指针，随后仅删除不属于当前提交清单的客户端域旧资产；
  4. 统一更新滚动 Release 标题为 `<track> @ <sha8>`（`internal` 与 `nightly` 一致）与包含提交号、版本及校验摘要的说明；
  5. 发布 R2 `release/<track>/<version>/release-manifest.json` 与 `release/<track>.json`。
- 单次运行或单端失败重跑 `package-clients.yml` 时，在整组校验通过并进入发布阶段前，不会修改已公开的 `internal` / `nightly` Release。

### 4.3 `stable` 正式版本发布（`release-tag.yml` + `wheel-release.yml` + `release-desktop.yml`）

1. **`release-tag.yml`**：基于 `dev` 历史创建不可变 tag `v<VERSION>` 与正式 Release `v<VERSION>`（`prerelease=false`，`latest=true`）。
2. **`wheel-release.yml`（`track=stable`）**：
   - 验证 `v<VERSION>` 指向 `SOURCE_SHA` 后，发布 5 个 CLI wheel 到 R2 `wheel/stable/`（并保持 `stable` git tag 指向该提交）；
   - 将 5 个 CLI wheel + `SHA256SUMS` 直接附到 **`v<VERSION>`** Release（不可变语义：同名同字节跳过，同名异字节拒绝，不写 `stable` Release）。
3. **`release-desktop.yml`**：
   - 从 `package-clients.yml`（`track=stable, signing=formal`）的 workflow artifact 读取并校验桌面包、`manifest-*.json`、`clients-manifest.json`、`clients-SHA256SUMS`（不再读 `clients-stable-<sha7>`）；
   - 以不可变语义附到同一 **`v<VERSION>`** Release（支持多平台分批补挂未上传平台；已存在资产同字节跳过、异字节在首次上传前拒绝）；
   - 回读核验后镜像到 R2 `desktop/v<VERSION>/` 与 `release/stable.json`。
4. **同步切换的 CI 与校验脚本（Q2 已定）**：
   - `scripts/ci/stable_release.py`（PyPI 验包）：改为从 `v<VERSION>` Release 读取 5 个 `.whl` 与 `SHA256SUMS`（校验时不因同 Release 下存在客户端域资产而报错）；
   - `scripts/ci/verify_public_stable.py`：GitHub 下载基址由 `/releases/download/stable` 改为 `/releases/download/<tag>`（`v<VERSION>`）；
   - `scripts/ci/desktop_release.py`：stable wheel 核对与桌面包来源均不再依赖 `stable` Release 和 `clients-stable-<sha7>`；
   - `scripts/verify/test-wheel-on-windows.ps1`：稳定版按 `v<VERSION>` 下载 wheel 与 `SHA256SUMS`。

## 5. Manifest 与契约兼容

- `contract/release/track-release.schema.json` 与 `scripts/ci/track_manifest.py`：
  - `parts.clients` 使用 `releaseTag`（值为 `"internal"` 或 `"nightly"`）替代原 `prerelease: "clients-<track>-<sha7>"`，继续保留 `artifactId`、平台列表与逐文件 sha256；
  - 读侧如遇历史 R2 中已发布的旧 manifest，不回写历史不可变对象。
- R2 路径 `wheel/<track>/`、`desktop/v<VERSION>/`、`release/<track>.json` 保持不变，现有安装与自动升级链路零破坏。

## 6. 旧 Release 清理状态与过渡顺序（Q2、Q3 已定）

原则：**不阻塞当前 0.5.7（候选 4）收口**；过渡期保持现有发布链可用，优先推进实现 PR（#3095），待实现合入并验证通一次新的 `internal` 滚动发布后，清理最后的过渡条目。

### 6.1 已完成清理（2026-12-25，删除 Release 条目，保留对应 git tag）

共 **25 条** 历史测试与按提交生成的预发布已执行清理（记录于协调交接记录），`v0.5.4` 标题已统一为 `v0.5.4`：

- 旧桌面测试条目（11 条）：`desktop-v0.1.3-test-r15`、`desktop-v0.1.2-test-r5` 至 `desktop-v0.1.2-test-r14`。
- `clients-internal-*`（10 条）：`clients-internal-32f5d4b`、`304d748`、`7ab55dc`、`84802b5`、`0da9af5`、`ce98c1e`、`bef9607`、`62ba884`、`36d0f8e`、`ae5bdd1`。
- `clients-stable-*`（4 条）：`clients-stable-3f16a55`、`c45ef8a`、`f5bd2a6`、`191ee78`。

清理后 Releases 页面现剩 **10 条**：7 个版本 Release（`v0.5.6.2`、`v0.5.6.1`、`v0.5.6`、`v0.5.5.7`、`v0.5.5.6`、`v0.5.5.5`、`v0.5.4`）+ `stable` 指针（`stable (v0.5.6.2)`）+ `internal` + `nightly`。

> **过渡期风险提示**：在 #3095 实现合入前，后续新的 `internal` / `nightly` 自动发布仍会按现有 `package-clients.yml` 再次生成 `clients-<track>-<sha7>` Release，因此应优先推进 #3095 实现 PR；合入并验通一次新的 `internal` 滚动发布后，一并清理过渡期新生成的 `clients-*`（如有）与 `stable` 指针 Release。

### 6.2 过渡期暂留与最终处置

| 条目 | 过渡期状态 | 改造与验证通过后的最终处置 |
| --- | --- | --- |
| `stable` Release（`stable (v0.5.6.2)`） | **唯一待删的存量过渡项**（供现有 `verify_public_stable.py`、`stable_release.py`、`desktop_release.py` 使用） | 实现 PR（#3095）合入并将相关 CI 脚本切至 `v<VERSION>` 后，**仅删除 `stable` Release 对象，保留 `stable` git tag** |
| 过渡期新生成的 `clients-*`（如有） | #3095 合入前，下一次 `internal`/`nightly` 发布可能再生 | #3095 合入并验通一次新 `internal` 滚动发布后一并清理（删除 Release 条目） |
| `v0.5.6.2` 及更早 `v0.5.5.5`–`v0.5.6.1` | 保留 | **保持历史不动**（不回填 wheel）；自 `v0.5.7` 起统一在 `v<VERSION>` 下合并挂载 CLI wheel 与桌面客户端 |
| `v0.5.4` | 保留（标题已统一为 `v0.5.4`，空资产） | 保留为历史版本 Release 与 tag，不再改动 |

## 7. 验收标准（对应 #3094、#3095）

1. 单测与静态检查覆盖：`client_packaging_manifest.py`、`attach_wheel_assets.py`、`track_release.py`、`track_manifest.py`、`desktop_release.py`、`stable_release.py`、`verify_public_stable.py` 与对应 workflow 结构测试全部通过，包含正反用例（wheel 清理不误删客户端资产、客户端清理不误删 wheel、`signing=candidate` 不写 Release、stable 异字节拒绝）。
2. 真实运行验证：
   - 一次 `track-release.yml`（`internal`）完整通过后，`internal` Release 标题为 `internal @ <sha8>`，同时含 5 个 CLI wheel、`SHA256SUMS`、客户端包、`manifest-*.json`、`clients-manifest.json`、`clients-SHA256SUMS`，且未创建 `clients-internal-<sha7>`。
   - 一次 `stable` 正式发布（自 `v0.5.7` 起）中，`v<VERSION>` Release 同时含 5 个 CLI wheel、`SHA256SUMS` 与桌面客户端资产，`stable` git tag 指向同提交，且无独立 `stable` Release。
3. 清理收口：Releases 页面仅剩 `v<VERSION>`（含标题统一后的 `v0.5.4`）+ 单条 `nightly` + 单条 `internal`，全部清理操作留存审计记录。
