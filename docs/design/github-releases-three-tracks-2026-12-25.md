# GitHub Releases 收敛为 stable（按版本）、nightly、internal 三条发布线（2026-12-25）

状态：已裁定，待实现（2026-12-25；方向见 #3094 负责人裁定，Q1–Q3 由总协调员于 2026-12-25 确认，实现议题 #3095）。本文只改设计文档与决策索引，不改 workflow、脚本或产品代码。

关联：父议题 #1473、设计子议题 #3094、实现子议题 #3095；相关 #1474、#1482、#1484、#1605、#2417、#2418、#2550。决策索引：[d-github-releases-three-tracks](../reference/decisions.md#d-github-releases-three-tracks)。

本文更新 [三轨五端同发设计](internal-five-platform-release-2026-12-20.md)（[d-five-platform-release](../reference/decisions.md#d-five-platform-release)）中关于 GitHub Releases 载体与 `package-clients.yml` 发布去向的约定；未涉及的构建、签名环境、R2 布局、Android 持久密钥（[d-android-persistent-key](../reference/decisions.md#d-android-persistent-key)）与 iOS TestFlight 规则（[d-testflight](../reference/decisions.md#d-testflight)、[d-ios-not-blocking](../reference/decisions.md#d-ios-not-blocking)）保持不变。

## 1. 现状与问题（基线 `origin/dev` `214345259c`）

在 2026-12-25 清理前，`Hyprial/mobe` 的 GitHub Releases 页面混有四类条目（共 35 条）：

1. **按提交生成的客户端预发布（14 条）**：`package-clients.yml` 的 `release` 作业每次运行都创建 `clients-<track>-<sha7>`（或 `-candidate`）预发布（标题如 `Mobe Clients internal (ae5bdd1) [macOS Signed]`、`[Candidate - 未正式签名]`），导致 Releases 页面随每日构建持续膨胀，难以按版本或轨道辨识。
2. **重复的 `stable` 滚动条目（1 条）**：`wheel-release.yml` 把稳定版 5 个 CLI wheel 挂在 `stable` Release（`stable (v0.5.6.2)`），而 `release-desktop.yml` 把桌面包挂在 `v0.5.6.2` Release，同一个正式版本拆成两条条目，且 `v0.5.6.2` 缺少 CLI wheel。
3. **两条滚动轨道（2 条）**：`internal`（`internal @ ae5bdd16`）与 `nightly`（`mobe nightly (rolling)`）仅挂载 5 个 CLI wheel，不挂载桌面/移动客户端包。
4. **历史正式版与旧测试条目**：`v0.5.5.5`–`v0.5.6.2`（6 条）、空资产的 `v0.5.4`（原名 `Hyprial 0.5.4`）以及 11 条旧桌面测试预发布 `desktop-v0.1.2-test-r5..r14` / `desktop-v0.1.3-test-r15`。

### 消费者与脚本全量核对（只读核对 `origin/dev` 源码）

- **用户侧安装与升级（`install.sh`、`install.ps1`、`mobe daemon upgrade`）**：全部从 `https://dl.hyprial.com/wheel/<track>/SHA256SUMS`（R2）下载，不读取 GitHub Releases 的 `stable` 或 `clients-*`。
- **仓库内 CI、校验与聚合脚本**：
  - 读写 `stable` Release：`scripts/ci/attach_wheel_assets.py`、`scripts/ci/stable_release.py`、`scripts/ci/verify_public_stable.py`、`scripts/ci/desktop_release.py`、`scripts/verify/test-wheel-on-windows.ps1`。
  - 读写 `clients-<track>-<sha7>[-candidate]` Release：`.github/workflows/package-clients.yml`、`scripts/build/client_packaging_manifest.py`、`scripts/ci/track_release.py`、`scripts/ci/track_manifest.py`、`scripts/ci/desktop_release.py`、`scripts/ci/desktop_mirror.py`（只读目标 `v<VERSION>` 与 `clients-manifest.json`，需适配 `clients-SHA256SUMS`）、以及对应单测 `tests/tooling/release/**` 与本地/运维验证脚本。
- **Git tag 轨道指针**：`stable`、`nightly`、`internal` 三个 **git tag** 由 `scripts/ci/release_tracks.py` 与 `scripts/ci/check-release-tracks.py` 作为轨道提交指针使用，必须保留。

## 2. 目标模型：三条发布线规范

GitHub Releases 页面收敛为且仅保留以下三种发布线：

| 发布线 | Git Tag | GitHub Release | Title 规范 | Prerelease | Latest | 资产集合 |
| --- | --- | --- | --- | --- | --- | --- |
| **stable** | `v<VERSION>`（不可变）+ `stable`（仅作 git tag 指针，**不建 Release**） | 每版 1 条：`v<VERSION>` | `v<VERSION>` | `false` | 仅在全部必选资产验全后标 `true` | 5 个 CLI `.whl` + `SHA256SUMS` + 桌面安装包（macOS/Windows/Linux）+ `manifest-*.json` + `clients-manifest.json` + `clients-SHA256SUMS` |
| **nightly** | `nightly`（滚动） | 仅 1 条：`nightly` | `nightly @ <sha8>` | `true` | `false` | 最新提交的 5 个 CLI `.whl` + `SHA256SUMS` + 桌面/Android 客户端 + `manifest-*.json` + `clients-manifest.json` + `clients-SHA256SUMS` |
| **internal** | `internal`（滚动） | 仅 1 条：`internal` | `internal @ <sha8>` | `true` | `false` | 同上 |

### 关键约束

- **不再出现按提交命名的 Release**：移除 `clients-<track>-<sha7>`、`clients-<track>-<sha7>-candidate` 与 `[Candidate - 未正式签名]` 条目。
- **候选构建（`signing=candidate`）永不建 Release**：候选包仅以 GitHub Actions workflow artifact（`mobe-clients-<track>-<sha7>-<attempt>`，14 天保留）供内部验证。
- **`stable` 仅保留 git tag 指针**：删除独立的 `stable` GitHub Release 对象，但**绝不删除 `stable` git tag**；自 `v0.5.7` 起，CLI wheel 与桌面客户端资产合并挂在同一 `v<VERSION>` Release 下。
- **Android 与 iOS / TestFlight 既定语义不变**：
  - Android：`mobile-android` 继续在 `android-candidate` 环境中用持久密钥签名（[d-android-persistent-key](../reference/decisions.md#d-android-persistent-key)），`internal`/`nightly` 随 `platforms` 纳入滚动 Release 资产；`stable` 是否含 Android 仍服从版本级裁定（如 0.5.7 不含 Android，#2550 独立推进）。
  - iOS / TestFlight：`testflight.yml` 保持独立，继续仅经 TestFlight 分发（[d-testflight](../reference/decisions.md#d-testflight)）；`package-clients.yml::mobile-ios` 的 ad-hoc IPA 永不上传至 GitHub Releases；`internal`/`nightly` 的 iOS 失败不阻塞其他端发布、清单如实记录 iOS 状态（[d-ios-not-blocking](../reference/decisions.md#d-ios-not-blocking)，#2417/#2418）保持不变。

## 3. 资产隔离与校验文件防冲突

将 CLI wheel 与客户端包合并至同一条 GitHub Release 时，二者原先都生成同名校验文件 `SHA256SUMS`。本设计将两套资产按域隔离：

1. **校验文件名拆分（Q1 已定）**：
   - CLI wheel 保留 **`SHA256SUMS`**（5 个平台 `.whl` 的校验表，兼容现有 wheel 消费习惯）。
   - 客户端包校验文件改名为 **`clients-SHA256SUMS`**（覆盖安装包、`manifest-*.json`、`clients-manifest.json`，与 `clients-manifest.json` 命名一致；在 `scripts/build/client_packaging_manifest.py` 中统一生成与校验）。
2. **清理边界互不越界**：
   - `scripts/ci/attach_wheel_assets.py` 的过期资产清理仅限 wheel 域（`*.whl`、`SHA256SUMS`、`SHA256SUMS.*`），绝不删除任何客户端资产。
   - 客户端附着脚本仅管理客户端域（`*.dmg`、`*.exe`、`*.AppImage`、`*.deb`、`*.apk`、`manifest-*.json`、`clients-manifest.json`、`clients-SHA256SUMS`、`clients-SHA256SUMS.*`），绝不删除任何 wheel 资产。

## 4. 产物绑定、重跑复用与写语义

### 4.1 产物强绑定与单端重跑复用（`package-clients.yml`）

- 删除 `package-clients.yml` 中的 `release` 作业；该 workflow 只负责构建、签名、单端校验与汇总 `manifest` 作业。
- `manifest` 作业将以下不可变绑定写入 `clients-manifest.json` 与 artifact 元数据，并以 `mobe-clients-<track>-<short_sha>-<attempt>` 上传为 workflow artifact（同时记录 `runId`、`runAttempt`、`artifactId`）：
  - **精确来源**：40 位 `sourceCommit`、`track`、`expectedVersion`、`runId`、`runAttempt`、`artifactId`；
  - **签名与平台**：`signing`（`formal` 或 `candidate`；任何写入 GitHub Releases 的发布作业**强制拒绝 `signing != formal`**）、请求平台列表与实际产出平台列表；
  - **逐文件实证**：每个实际产出文件的精确文件名、字节大小与 SHA256，且全部逐条核对一致于 `clients-SHA256SUMS` 与各平台 `manifest-<platform>.json`。
- **单端重跑与复用规则**：
  - 某一端失败时，允许在原 `package-clients` run 上执行 `gh run rerun <run_id> --failed`：成功端复用原有构建缓存/产物，失败端重新执行，`manifest` 作业在新的 `runAttempt` 上重新汇总并上传新的 `mobe-clients-<track>-<short_sha>-<attempt>`（拥有新的 `artifactId`）。
  - 编排发布者（`track_release.py`、`wheel-release.yml`、`release-desktop.yml`）恢复或复跑时（如传 `clients_run_id` / `resume_run_id`），**必须按精确三元组 `(runId, runAttempt, artifactId)` 下载并重验全 SHA、`signing=formal`、目标平台全集及逐文件 SHA256**，绝不混用不同 `runAttempt` 的文件，也不信任未校验的旧 attempt。
  - 若 `stable` 同一 `v<VERSION>` 需分批补挂尚缺失平台，每个平台 `manifest-<platform>.json` 均须绑定同一 40 位 `sourceCommit` 与 `signing=formal`；已有平台资产只允许字节完全一致跳过，字节不同则在首次上传前整体拒绝。

### 4.2 `internal` 与 `nightly` 滚动写语义：单提交点、可见中间态、串行写与恢复

GitHub Releases API **不提供跨资产、跨清单的多文件原子事务**，因此本设计**不宣称 GitHub 滚动双清单切换是原子的**，而是以以下四项机制保证一致性与可恢复性：

1. **单轨串行写**：`wheel-release.yml` 的发布作业按轨道加并发锁（`concurrency: release-publish-<track>`，`cancel-in-progress: false`），同一时刻每条滚动轨道最多只有一个发布作业在写 R2 与 GitHub Release。
2. **明确单提交点（Commit Point）**：
   - 轨道级对外权威提交点是 **R2 的 `release/<track>.json` 指针**，它在以下全部步骤完成并读回校验通过之后才最后写入：
     1. R2 `wheel/<track>/` 5 个 wheel + `SHA256SUMS` 写入并回读通过；
     2. GitHub `<track>` Release 的 5 个 wheel（文件名含 `+g<sha7>`，可先落新再切 `SHA256SUMS`）上传校验并切换 `SHA256SUMS`、清理旧 wheel；
     3. GitHub `<track>` Release 的客户端资产（`*.dmg`/`*.exe`/`*.AppImage`/`*.deb`/`*.apk`/`manifest-*.json`）上传校验、更新 `clients-manifest.json` 与 `clients-SHA256SUMS`、清理不属于本次清单的旧客户端资产，并读回核验两套清单全部文件字节一致；
     4. 更新滚动 Release 标题为 `<track> @ <sha8>` 与说明（列明完整 40 位 SHA、版本、绑定 `runId`/`runAttempt`/`artifactId` 与校验摘要）；
     5. 写入不可变的 R2 `release/<track>/<version>/release-manifest.json`，最后写入 `release/<track>.json`。
3. **可见中间态如实说明**：
   - 在第 2 步与第 3 步之间（以及替换同版本同名滚动客户端资产如 `mobe_0.5.6.3_aarch64-signed.dmg` 至更新 `clients-SHA256SUMS`/`clients-manifest.json` 之间），直接访问 GitHub `<track>` Release 的读者可能短暂看到新旧资产交错或双清单指向不同提交的中间态（注：R2 `wheel/<track>/` 与 `release/<track>.json` 的读者不受此 GitHub 窗口影响）。
   - 因此，任何消费 GitHub 滚动 Release 的脚本或读者，必须以各自清单（wheel 认 `SHA256SUMS`，客户端认 `clients-SHA256SUMS` + `clients-manifest.json`）做 SHA256 校验，遇到交错失配时重试而非静默采信。
4. **中断恢复语义（幂等续跑）**：
   - 任意步骤中途失败（网络超时、422/5xx 或限流）时，R2 `release/<track>.json` 与 Release 标题均尚未切到新提交。
   - 恢复方式为**在原绑定清单与原 `(runId, runAttempt, artifactId)` 上重跑同一发布作业**：重跑时先读取当前 Release 资产并逐文件比对 SHA256——与目标一致的文件跳过，残留临时/旧文件清理，补齐未上传文件并重新切换清单、读回校验、更新标题与写 R2 指针；不手工删除或拼凑单端资产。

### 4.3 `stable` 正式版本发布：先查重、验全，再升 `Latest`

1. **`release-tag.yml`**：创建不可变 tag `v<VERSION>` 与正式 Release `v<VERSION>`，初始**强制设置 `--latest=false`**（资产未齐前绝不成为 GitHub `Latest`）。
2. **`wheel-release.yml`（`track=stable`）**：
   - 校验 `v<VERSION>` 指向 40 位 `SOURCE_SHA`，先发布 5 个 CLI wheel 到 R2 `wheel/stable/` 并推进 `stable` git tag；
   - 以不可变查重语义（同字节跳过、异字节在首次上传前拒绝）将 5 个 `.whl` + `SHA256SUMS` 附到 **`v<VERSION>`** Release 并回读校验，不再写 `stable` Release。
3. **`release-desktop.yml`**：
   - 绑定精确 `(runId, runAttempt, artifactId)`、`sourceCommit` 与 `signing=formal` 下载并验签桌面 artifact；
   - 以不可变查重语义将桌面安装包 + `manifest-*.json` + `clients-manifest.json` + `clients-SHA256SUMS` 附到同一 **`v<VERSION>`** Release 并回读校验，再镜像到 R2 `desktop/v<VERSION>/` 与 `release/stable.json`。
4. **验全后再升 `Latest`**：
   - 仅当 `v<VERSION>` Release 同时读回并通过全部必选资产核验（5 个 `.whl` + `SHA256SUMS` + 本版必选桌面包 + `manifest-*.json` + `clients-manifest.json` + `clients-SHA256SUMS`，无多余/冲突/半截资产）后，才执行 `gh release edit v<VERSION> --latest` 升为最新稳定版。
5. **同步切换的 CI 与校验脚本（Q2 已定）**：
   - `scripts/ci/stable_release.py`（PyPI 验包）：从 `v<VERSION>` Release 下载并核验 5 个 `.whl` 与 `SHA256SUMS`，只过滤 wheel 域，不因同 Release 存在客户端域资产报错；
   - `scripts/ci/verify_public_stable.py`：GitHub 基址由 `/releases/download/stable` 改为 `/releases/download/<tag>`（`v<VERSION>`）；
   - `scripts/ci/desktop_release.py`：stable wheel 核对改查 `v<VERSION>`，桌面源改为 `package-clients` 的 bound artifact；
   - `scripts/verify/test-wheel-on-windows.ps1`：稳定版按 `v<VERSION>` 下载 wheel 与 `SHA256SUMS`。

## 5. 兼容策略：旧清单、历史 `v0.5.6.2` 证据与同名校验表区分

1. **旧清单读兼容（`contract/release/track-release.schema.json`、`scripts/ci/track_manifest.py`）**：
   - 新写入的 `release-manifest.json` 中，`parts.clients` 使用 `releaseTag`（值为 `"internal"` 或 `"nightly"`），继续记录 `runId`、`runAttempt`、`artifactId`、`platforms` 与逐文件 sha256；
   - 读侧校验器同时兼容旧格式（仅有 `prerelease: "clients-<track>-<sha7>"` 的已发布历史 R2 manifest）与新格式（`releaseTag`），历史不可变 R2 对象不回写。
2. **`v0.5.6.2` 不回填 wheel 时的可用 wheel 证据**：
   - `v0.5.6.2` 保持历史 Release 不动、不回填 5 个 `.whl`；
   - 在删除旧 `stable` GitHub Release（`stable (v0.5.6.2)`）**之前**，必须将其现有元数据、`SHA256SUMS` 原文与 5 个 `.whl` 校验值/PyPI 对应记录写入 WORM 审计笔记（`docs/notes/`），且 PyPI（`https://pypi.org/pypi/mobe/0.5.6.2/json`，5 平台 wheel + sha256）与 R2 既有记录持续提供可验证的 `0.5.6.2` wheel 来源与校验证据。
3. **历史同名 `SHA256SUMS` 区分规则**：
   - 历史版本（`v<=0.5.6.2`）的 GitHub Release 中，`SHA256SUMS` 记录的是**桌面客户端校验值**（条目为 `.dmg`/`.exe`/`.AppImage`/`.deb`/`.json`），不存在 `clients-SHA256SUMS`；
   - 新结构版本（自 `v0.5.7` 起及改造后的 `internal`/`nightly`）中，`SHA256SUMS` **只记录 5 个 `.whl`**，`clients-SHA256SUMS` 记录客户端资产与清单。
   - 所有读取脚本按规则显式区分：存在 `clients-SHA256SUMS`（或 `SHA256SUMS` 全为 `.whl` 行）才按新双清单结构解析；读取 `SHA256SUMS` 作 wheel 校验时（如 `stable_release.py`、`verify_public_stable.py`），严格校验全部 5 行均为同版本 `.whl`、绝不把历史客户端 `SHA256SUMS` 误认作 wheel 清单（并对旧 `v<=0.5.6.2` 明确拒跑新校验或标注历史布局）。

## 6. 迁移顺序、旧源脚本退场与清理状态（Q2、Q3 已定）

原则：**不阻塞当前 0.5.7（候选 4）收口**；在途运行平稳过渡，**三轨分别独立读回通过后再退出旧路与删除最后的 `stable` 指针 Release**。

### 6.1 已完成清理（2026-12-25，删除 Release 条目，保留对应 git tag）

共 **25 条** 历史测试与按提交生成的预发布已执行清理（记录于协调交接记录），`v0.5.4` 标题已统一为 `v0.5.4`：

- 旧桌面测试条目（11 条）：`desktop-v0.1.3-test-r15`、`desktop-v0.1.2-test-r5` 至 `desktop-v0.1.2-test-r14`。
- `clients-internal-*`（10 条）：`clients-internal-32f5d4b`、`304d748`、`7ab55dc`、`84802b5`、`0da9af5`、`ce98c1e`、`bef9607`、`62ba884`、`36d0f8e`、`ae5bdd1`。
- `clients-stable-*`（4 条）：`clients-stable-3f16a55`、`c45ef8a`、`f5bd2a6`、`191ee78`。

清理后 Releases 页面现剩 **10 条**：7 个版本 Release（`v0.5.6.2`、`v0.5.6.1`、`v0.5.6`、`v0.5.5.7`、`v0.5.5.6`、`v0.5.5.5`、`v0.5.4`）+ `stable` 指针（`stable (v0.5.6.2)`）+ `internal` + `nightly`。

> **过渡期说明**：在 #3095 实现合入前，后续新的 `internal` / `nightly` 自动发布仍会按现有 `package-clients.yml` 再次生成 `clients-<track>-<sha7>` Release，因此应优先推进 #3095 实现 PR；实现合入并按第 6.2 节完成读回验证后，一并清理过渡期新生成的 `clients-*`（如有）与 `stable` 指针 Release。

### 6.2 候选用旧源聚合脚本、在途运行迁移与三轨分步退旧路

1. **在途运行迁移**：合入 #3095 实现 PR 前，确认当前无在途的 `track-release` / `wheel-release` / `package-clients` / `release-desktop` 运行；若有未完结的旧结构 run，先完结或放弃后在新提交上重派，避免新旧 artifact 校验文件名（`SHA256SUMS` vs `clients-SHA256SUMS`）混读。
2. **旧源聚合与验证脚本同步改造**：除主 workflow 外，#3095 须同步盘点并更新所有读 `clients-*` 或 `releases/download/stable` 的脚本（含 `desktop_mirror.py`、`test-wheel-on-windows.ps1`、`tests/tooling/release/**` 以及运维核验脚本如 `verify-release.sh`）。候选验证（`signing=candidate`）统一从 Actions artifact 下载聚合，不再依赖 `-candidate` Release。
3. **三轨分别读回通过后再退旧路**：
   - **第 1 轨 `internal`**：跑通一次新 `track-release.yml`（`internal`），独立读回 `internal` Release（5 个 wheel + `SHA256SUMS` + 桌面/Android 包 + `clients-manifest.json` + `clients-SHA256SUMS`、标题 `internal @ <sha8>`）与 R2 `release/internal.json`，确认未新建 `clients-internal-*`；如有过渡期再生的 `clients-internal-*` 随后清理。
   - **第 2 轨 `nightly`**：跑通一次新 `nightly` 发布并独立读回 `nightly` Release（标题 `nightly @ <sha8>`、双域资产齐备）与 R2 `release/nightly.json`，确认未新建 `clients-nightly-*`；如有过渡期再生的 `clients-nightly-*` 随后清理。
   - **第 3 轨 `stable`**：在 `v0.5.7`（或之后首个新结构正式版）完整跑通 `release-tag`（初始 `latest=false`）→ `wheel-release`（挂 5 wheel 到 `v<VERSION>`）→ `release-desktop`（挂桌面包到 `v<VERSION>` 并镜像 R2）→ 全资产读回通过后升 `Latest` → `stable_release.py` / `verify_public_stable.py` 对 `v<VERSION>` + R2 + PyPI 全绿。
   - **最终退旧路**：完成 `0.5.6.2` `stable` Release 元数据与 wheel 校验值 WORM 归档（`docs/notes/`）且上述三轨全部独立读回通过后，再删除最后的 `stable` 指针 Release（**保留 `stable` git tag**）并关闭过渡兼容开关。

| 条目 | 过渡期状态 | 三轨读回通过后的最终处置 |
| --- | --- | --- |
| `stable` Release（`stable (v0.5.6.2)`） | **唯一待删的存量过渡项** | 先将 0.5.6.2 wheel 证据归档至 `docs/notes/`，待三轨读回通过后**仅删 Release 对象，保留 `stable` git tag** |
| 过渡期新生成的 `clients-*`（如有） | #3095 合入前可能由定时发布再生 | #3095 合入并验通对应轨道读回后清理（删除 Release 条目） |
| `v0.5.6.2` 及 `v0.5.5.5`–`v0.5.6.1` | 保留 | **保持历史不动**（不回填 wheel）；自 `v0.5.7` 起在 `v<VERSION>` 下合并资产 |
| `v0.5.4` | 保留（标题已统一为 `v0.5.4`，空资产） | 保留为历史版本 Release 与 tag，不再改动 |

## 7. 验收标准（对应 #3094、#3095）

1. **单测与静态门禁**：`client_packaging_manifest.py`、`attach_wheel_assets.py`、`track_release.py`、`track_manifest.py`、`desktop_release.py`、`desktop_mirror.py`、`stable_release.py`、`verify_public_stable.py` 与对应 workflow 结构测试全部通过，覆盖：
   - `(runId, runAttempt, artifactId)`、40 位 `sourceCommit`、`signing=formal`、平台集合与逐文件 SHA256 绑定及单端重跑新 attempt 校验；
   - `signing=candidate` 永不写 Release、Release 写入器拒绝 `signing != formal`；
   - wheel 域清理不误删客户端资产、客户端域清理不误删 wheel；
   - 滚动写中断重跑幂等恢复、串行并发锁；
   - `stable` 初始 `latest=false`、异字节拒绝、全资产读回后才升 `Latest`；
   - 旧 manifest（`prerelease` 字段）与新 manifest（`releaseTag` 字段）读兼容、历史 `v<=0.5.6.2` 客户端 `SHA256SUMS` 不被误认作 wheel 清单；
   - Android（持久密钥 / 轨道范围）与 iOS TestFlight（独立上传 / `d-ios-not-blocking`）既定语义未退步。
2. **三轨分别实跑读回**：`internal`、`nightly`、`stable`（自 `v0.5.7` 起）各自独立读回通过，无新增 `clients-*` Release。
3. **收口清理与审计**：归档 `0.5.6.2` `stable` Release wheel 证据至 `docs/notes/`，删除 `stable` 指针 Release（保留 `stable` git tag）与过渡期再生的 `clients-*`（如有）；Releases 页面最终仅剩 `v<VERSION>`（含 `v0.5.4`）+ 单条 `nightly` + 单条 `internal`。
