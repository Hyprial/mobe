# native 成为唯一的 actor 后端

当前状态：已实现（#1677、#1678、#1679）

2026-12-21 · #1676（父议题 #1540）· 实现：#1677、#1678、#1679 · [决策](../reference/decisions.md#d-native-only-backend) · [实测记录](../notes/native-only-backend-2026-12-21/README.md)

daemon 现在有两个 actor 后端：Rust 的 `native`（`mobe._core.actors`，默认，发布的 wheel 自带）和纯 Python 的 `reference-abi`。本设计删除后者。删除之前，先让 CI 重新验证 native。

## 1. 为什么删除，为什么现在可以

- 产品只交付 native。`reference-abi` 只在显式设置 `MOBE_ACTOR_BACKEND` 时使用，现存使用者全部是测试、验收和脚本。
- 两个后端的线程实现不同：两者都是每个 actor 占一条系统线程（native 见 `crates/mobe-py/src/pump.rs:10-16`），但 `reference-abi` 用的是 Python 线程，native 用的是 Rust 线程，另有固定的 Tokio 线程。并发与空闲优化（#1591）若要同时照顾两者，每项都要做两次、测两次。
- Rust 传输（[zenoh 设计](zenoh-rust-transport-2026-12-20.md)）落地后，没有编译扩展的 daemon 本来就无法通信，纯 Python 后端不再能提供「免编译运行」。
- 实测没有发现只能由 `reference-abi` 覆盖的行为：

| 检查（macOS arm64） | native | reference-abi |
|---|---|---|
| conformance 套件 | 三次均为 423 passed，裁决 PASS | 423 passed，PASS |
| 仍指定 `reference-abi` 的 6 个服务测试文件 | 44 passed | 44 passed |
| actor turn 守卫场景 | 10 个场景的站点、turn 数、丢弃数与右列一致 | 同左 |
| GUI 真实 daemon loopback | 3/3 | 3/3 |

Linux 上的 native conformance 只有 2026-12-04 的一次托管运行为证，当前 dev 在 Linux 上为 UNKNOWN，由切片 1 给出结论。

**代价：**失去一份可独立执行的参照实现。历史上没有记录表明靠比较两个后端发现过 native 缺陷，已发现的缺陷来自套件自身的断言。补偿手段见第 9 节。

## 2. 裁定

1. **先有门，后删除。**切片 1 的 native conformance 作业在 dev 上为绿之前，不删除任何 `reference-abi` 代码。
2. **`MOBE_ACTOR_BACKEND`：**未设置即 native；值为 `native` 时接受；其他任何值（含空串、`reference-abi`、`pykka`）拒绝启动，不回退。
3. **不加 Rust 缓存。**接受 `gui-unit` 增加约 30 秒。
4. **不保留过渡期。**`reference-abi` 不是公开支持的运行方式，删除时不提供弃用警告期，CHANGELOG 写明。

## 3. native conformance 作业（切片 1）

### 3.1 位置与选路

`gate.yml` 新增作业 `native-conformance`，`gate` 汇总作业把它列入 `needs` 并要求 `success`。

`gate` 不接受 `skipped`，所以作业**不能**用作业级 `if` 或触发器 `paths` 选路。作业总是启动，第一步计算是否选中，其余步骤按该输出执行：

- 未选中：打印 `NATIVE_CONFORMANCE_NOT_SELECTED` 并成功结束。这一行表示没有运行，不是 conformance PASS。
- 选中：构建并运行 3.2 的全部步骤，任何一步失败或 BLOCKED，作业失败，`gate` 随之失败。
- 比较基点缺失或 diff 无法计算：按选中处理。

PR 的选中范围：

- `src/mobe/core/engine/`，以及它的公共出口 `src/mobe/kernel/__init__.py`、`src/mobe/kernel/interface.py`；
- `crates/`、`conformance/`、`tests/kernel/actors/port/`；
- 构建输入：`scripts/build/build_native_engine.sh`、`scripts/build/native-engine.epoch`、`src/mobe/cli/packaging/native_engine.py`、`src/mobe/cli/packaging/native_editable.py`、`src/mobe/gui_build_hook.py`、`pyproject.toml`、`uv.lock`；
- ABI 规范及其 clarifications（套件会核对规范文本）；
- `gate.yml`、`nightly-full.yml` 与选路脚本本身。

push 到 dev 或 main 时总是运行。`nightly-full.yml` 增加同样的作业 `nightly-conformance`，总是运行，`nightly-summary` 同时要求它成功。

### 3.2 步骤

```sh
uv sync --locked --python 3.12 --extra test
uv python install 3.14t
rustup toolchain install 1.93.1 --profile minimal
scripts/build/build_native_engine.sh --free-threaded --conformance
scripts/build/build_native_engine.sh --conformance
export MOBE_CONFORMANCE_FT_PYTHON="$(uv python find 3.14t)"
export MOBE_CONFORMANCE_FT_PATH="$PWD/crates/target-ft/stage"
uv run --locked --no-sync pytest conformance/actor_engine --actor-backend=native -q \
    --verdict-json="$RUNNER_TEMP/native-verdict.json"
uv run --locked --no-sync pytest tests/kernel/actors/port -q -rs \
    --junitxml="$RUNNER_TEMP/port.xml"
```

- **必须是 conformance 构建。**普通构建下 `tests/kernel/actors/port` 有 11 项跳过：3 项 keyed pump-start、8 项 timer 与 panic。pytest 分片使用普通构建，因此这 11 项目前在 CI 中从未运行。conformance 构建下实测 83 passed、0 skipped。
- **必须证明真的运行了。**作业读取 JUnit，`skipped` 不为 0 或收集数为 0 即失败。套件裁决必须是 PASS；缺 3.14t 时裁决为 BLOCKED（退出码 7），同样使作业失败。
- conformance 构建只存在于该作业的 runner，不用于 wheel，也不供其他作业使用。

### 3.3 用时

| 依据 | 构建 | 套件 | 作业合计 |
|---|---|---|---|
| 旧的托管作业，ubuntu-latest，2026-12-04，一次 | 39 s（两份扩展） | 60 s | 115 s |
| 本机 macOS，三次，load1 约 70–77 | — | 64–67 s | — |
| 新作业 `native-conformance`，ubuntu-latest，#1742，一次 | 46 s（两份扩展） | 56 s，另加端口测试 17 s | 137 s |

新作业实测 2 分 17 秒，与 pytest 分片并行。同一次运行中 `gui-unit` 为 14 分 39 秒，其中 native 构建步骤 31 秒，最长的 pytest 分片为 23 分 7 秒，所以新作业不延长 `gate` 的运行时间；排队时间不计入。

`mobe-transport` 将与引擎编进同一个扩展，`crates/Cargo.lock` 也会明显变大，届时构建时间会上升，上表与第 2 节的「约 30 秒」都不再适用。该绑定合入 dev 后重测一次；若 `gui-unit` 的 native 步骤超过 90 秒，重新讨论缓存。

2026-12-23 重测（#1610 的 `d91d70ea9b` 一次，对照 dev 两次）：pytest 分片中的引擎构建从 32–34 秒升到 128 秒（只读了分片 1），`native-conformance` 的两份扩展从 43–44 秒升到 243 秒。`gui-unit` 的 native 步骤没有单独读取；它与分片用同一条构建命令。据此 t1rd 裁定改为加 Rust 缓存，这是技术裁定，不是负责人批准：

- 缓存只由 dev 写入，PR 只读；键包含锁文件、工具链和目标平台。
- 发布构建仍不用缓存。
- 用单独的 PR 实现，正文写明加缓存前后的实测时间。

### 3.4 `gui-unit`

在运行 GUI 单元套件之前增加与 pytest 分片相同的构建步骤（普通构建）。分片中该步骤 24 次采样为 23–33 秒。没有它，切片 2 把 loopback 测试改用 native 后会因缺少扩展而失败。

2026-11-15 曾加过同样的步骤并因成本撤回（`4c69e9815e`、`44c753a814`）。这次不同：之后不再有免编译的后端可用。

### 3.5 需要一并修改的策略测试

`tests/support/ci_download/gate_scope_policy.py` 固定了 nightly 汇总作业的 `needs` 集合；`tests/tooling/ci/gate/test_gate_summary_truth_table.py` 固定了 `gate` 的上游作业。两者与 `tests/tooling/ci/gate/nightly/test_nightly_full_workflow.py`、`docs/reference/ci-native-conformance-routing.md`（改写为现行作业）在切片 1 内同步。

## 4. 每个使用者从哪里得到 native

`create_engine` 缺少扩展时拒绝启动，不回退。所以改用 native 之前，每个使用者都要先有扩展：

| 使用者 | 运行位置 | 扩展来源 | 切片 |
|---|---|---|---|
| `tests/` 中 6 个服务测试、turn 守卫、E2E-034 编排测试 | pytest 分片、nightly | 已有构建步骤：凡有测试且不是 `docs-only` 的分片都会编译 | 2 |
| GUI loopback 测试 | `gui-unit` | 切片 1 新增步骤 | 1，然后 2 |
| GUI 浏览器验收 `gui/tests/acceptance` | 人工运行，没有 workflow 执行 | 贡献者按第 7 节编译 | 2 |
| `contract/e2e` 中的浏览器与组织脚本 | 本地；staging 用到的部分由 `staging-acceptance.yml` 运行 | 本地按第 7 节；该 workflow 已编译 | 2 |
| `scripts/ci/desktop_visual/source-gui.sh` | `desktop-visual.yml`（定时） | 使用 `contract-mock`，不应创建引擎。切片 2 先删除变量并手动触发一次确认；若确实需要引擎，则在该 workflow 加构建步骤 | 2 |
| `make accept-gui`、`make debug-gui` | 本地 Docker | 见第 5 节 | 2 |

## 5. `MOBE_BUILD_SKIP_NATIVE` 与两个容器入口

**现状：两个入口的镜像都没有引擎。**`Dockerfile.gui-acceptance` 与 `Dockerfile.gui-live` 以 `MOBE_BUILD_SKIP_NATIVE=1` 安装，入口脚本使用 `daemon` 驱动且不指定后端，于是 daemon 取默认值 native。

- 已实测：用没有扩展的源码和入口脚本的环境变量启动 `daemon run`，退出码 1，输出 `actor backend 'native' cannot use mobe._core.actors: the compiled extension is not importable … fail closed without falling back`。同一份源码指定 `reference-abi` 可以启动，说明失败只来自缺少扩展。
- 未实测：完整镜像。构建在下载依赖时受网络限制未完成，记为 BLOCKED。「两个 `make` 入口不可用」因此是推断，依据是上一条和 Dockerfile 内容。

这是 native 成为默认值时留下的既有问题，不是本次删除造成的。

**裁定：**

- **修复两个入口，在切片 2。**镜像增加固定 Rust 1.93.1 的构建阶段，编译并暂存扩展；构建上下文加入 `crates/` 与所需脚本；删除 `MOBE_BUILD_SKIP_NATIVE=1`。镜像构建末尾导入 `mobe._core.actors` 作为检查。`docs/guides/gui-acceptance.md` 同步。
- **不**用设置 `MOBE_ACTOR_BACKEND=reference-abi` 作临时修补，它会在切片 3 失效。
- **保留 `MOBE_BUILD_SKIP_NATIVE`，范围收窄为只构建、不运行 daemon 的打包测试**（例如 tailcat wheel 与升级流程测试）。由此产生的 wheel 仍不得发布，也不能启动 daemon。`docs/guides/wheel-distribution.md` 写明这一点。

## 6. native 上的 GUI 验收（删除的前置条件）

- **命令**（先按第 7 节编译，再从仓库根目录运行）：

  ```sh
  npm --prefix gui ci
  npm --prefix gui run build
  env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
    MOBE_ACCEPTANCE_ACTOR_BACKEND=native npm --prefix gui run test:acceptance
  ```

- **谁：**切片 2（#1678）的实现者，在 macOS 上运行，需要 Chrome。不设定时 workflow。
- **用时：**单个真实 daemon 文件在高负载主机上用了 4–7 分钟，全套按文件串行，**估计**超过 1 小时。
- **何时：**切片 2 的代码完成后、请求合入前，在该 PR 的 head 上运行一次全部 29 个 `*.acceptance.mjs`。此后若 PR 又改动 `src/mobe/` 或 `gui/`，重跑受影响的文件。
- **失败怎么归因：**在同一提交、相近负载下以 `reference-abi` 重跑失败的文件，两种后端交替，各至少 4 次。
  - 两边以同一断言失败，失败率相近：既有问题，登记 Issue 或 known-problems，不阻塞删除。
  - 两边都失败但断言不同：不能算作同一问题。在安静主机上重跑，或查明原因后再归类。
  - 只在 native 失败，或 native 的失败率明显更高：native 缺陷，阻塞切片 3，直到修复。
- **放行条件：**每个文件都有结论，且只能是 PASS、上述「既有问题」，或写明原因并经线主接受的 BLOCKED。跳过、未运行或 UNKNOWN 不放行。
- **记录：**逐文件结果、提交 SHA、平台与负载写入 `docs/notes/`，切片 3 的 PR 链接它。

归因需要两个后端都在，所以这一步必须先于切片 3。

**试跑：**只运行了 `chat/chat-daemon.acceptance.mjs`，4 项测试中，两种后端都是 2 项通过、同样的 2 项失败。daemon 重启一项随后单独交替重跑，native 4/4 通过，reference-abi 2/4 通过，且后者复现了 native 首次失败的同一断言（重启后 `targets` 返回 503），因此不是 native 特有的问题。另一项（1:1 主流程）两边断言不同，尚未归因。两项失败登记在 #1695，切片 2 按上述规则处理。

`MOBE_ACCEPTANCE_ACTOR_BACKEND` 在切片 2 保留、默认值改为 native，供归因使用；切片 3 将它删除。验收 README 中引用已删除的 `gate-gui.yml` 的段落在切片 2 改写。

## 7. 贡献者环境（切片 1 写入）

从 fresh checkout 直接 `uv sync --extra test` 不会编译扩展，默认后端因此不可用。以前可以用 `reference-abi` 绕开，以后不行。

`CONTRIBUTING.md`「开发环境」的命令块改为：

````markdown
项目要求 Python 3.12+ 和 Rust 1.93.1（经 [rustup](https://rustup.rs) 安装），依赖和命令由 uv 管理：

```sh
rustup toolchain install 1.93.1 --profile minimal
MOBE_BUILD_NATIVE=1 uv sync --extra test
uv run --with libcst==1.9.0 pytest tests/
uv run ruff check .
```

daemon 只有 native 一个 actor 后端。启动 daemon、运行 daemon 相关测试或 GUI 验收之前，必须先编译
`mobe._core.actors`；缺少它时 daemon 拒绝启动，没有纯 Python 的替代。改动 `crates/` 后重跑第二条命令。
若已删除扩展而 `uv sync` 不重建，运行 `MOBE_BUILD_NATIVE=1 uv sync --reinstall-package mobe`。
只改文档或前端展示代码时可以不编译。

离线开发：联网时先执行一次下面的命令并完成一次 `uv sync`，之后设置 `CARGO_NET_OFFLINE=true` 和
`uv sync --offline` 即可在断网时重建。Rust 工具链本身也须事先装好。

```sh
rustup run 1.93.1 cargo fetch --locked --manifest-path crates/Cargo.toml
```
````

`AGENTS.md`「环境与命令」第一条之后加一条：

```markdown
- daemon 只有 native 一个 actor 后端：运行 daemon、daemon 测试或 GUI 验收前先装 Rust 1.93.1 并执行
  `MOBE_BUILD_NATIVE=1 uv sync --extra test`；缺少 `mobe._core.actors` 时 daemon 拒绝启动，不回退。
  安装与离线步骤见 [CONTRIBUTING.md「开发环境」](CONTRIBUTING.md#开发环境)。
```

在切片 3 合入前，「只有 native 一个后端」写作「默认且即将唯一的后端是 native」，由切片 3 改成最终措辞。

离线步骤已实测：空的 cargo 缓存先 `cargo fetch`，再关闭代理并以离线方式执行 `uv sync`，30 秒完成编译与安装，扩展可导入。

## 8. 切片

### 切片 1（#1677）：CI 与环境说明

第 3 节与第 7 节。选路脚本放 `scripts/ci/`，附测试。

验收：新作业在 PR 与合入后的 dev push 上为绿；日志显示 conformance PASS，port 测试 0 skipped；各有一个反例证明「未运行」「跳过」「BLOCKED」会使作业失败；`gui-unit` 能导入扩展。

### 切片 2（#1678）：使用者改用 native

依赖切片 1。

- `tests/`：`daemon/service_connect/recovery/test_auto_port.py`，`daemon/service_grants/` 下 `consumer/test_ownership.py`、`consumer/test_startup_expiry.py`、`pending_devices/test_pending_devices.py`、`requests/test_grant_origin_status.py`、`requests/test_origin_key_name.py`，`tooling/ci/actor_turn_waits/guard_scenarios.py`，`integration/e2e/harness/diagnostics/e2e034/agent_run/test_agent_run_orchestration.py`。
- `gui/tests/`：`daemon-request-host/real-daemon-loopback.test.ts`，`acceptance/support/home.mjs`、`acceptance/latency/run.mjs`、`acceptance/README.md`。
- `contract/e2e/`：`_gui_browser/session.py`、`_org_network_membership_gui_bridge.py`、`run-org-admission-description.py` 只是透传该变量，删除透传；`32-org-switch-browser.md` 改写说明。
- `scripts/ci/desktop_visual/source-gui.sh`；第 5 节的 Docker 文件与指南。

验收：以上文件不再设置 `MOBE_ACTOR_BACKEND`；焦点测试通过；第 6 节的验收有完整记录。

### 切片 3（#1679）：删除

依赖切片 1 的作业在 dev 上为绿，以及第 6 节放行。

- 删除产品实现：`src/mobe/core/engine/backends/` 下 `reference_abi.py`、`_reference_engine.py`、`_reference_pools.py`。
- 删除套件中的同名三个文件与 `cases/meta/test_reference_twin_parity.py`。`backends/__init__.py` 中的 Python trampoline 仍被用例使用，保留。
- 删除 `tests/kernel/actors/port/test_reference_wait_lifecycle.py`。
- `port/config.py`、`port/engine.py`：按第 2 节只接受 native。沿用 `UnknownActorBackendError`，消息写明变量名、收到的值、「native 是唯一的 actor 后端」和「取消设置该变量」。
- 套件的 `--actor-backend` 默认值改为 `native`；README、`conftest.py`、`cases/keyed/test_key.py`、`cases/lifecycle/test_free.py`、`cases/meta/test_import_closure.py` 同步。
- 修改仍提到该后端的测试：`test_port_backend_selection.py`、`test_port_keyed_actors.py`、`test_unbounded_waits.py`、`test_actor_boundary_gate.py`、`tests/daemon/sessions/actors/domains/conftest.py`；清理 `abi.py`、`native.py` 文件头。
- 文档：ABI 规范中把 `reference-abi` 当作现行参照或必跑作业的段落、`ROADMAP.md` 的对应步骤、本文与决策行的状态。
- CHANGELOG `[Next]` 一行：`MOBE_ACTOR_BACKEND` 只接受 `native`，其他值拒绝启动。

验收：

- 先失败后通过的测试：`reference-abi`、`pykka`、空串均被拒绝且消息含变量名；未设置与 `native` 可用。
- 真实 `daemon run` 带 `MOBE_ACTOR_BACKEND=reference-abi` 时，在提供服务前以非零码退出并输出该消息。
- native conformance PASS，port 测试 0 skipped。
- 残留检查：

  ```sh
  git grep -nE 'reference[-_]abi|_reference_(engine|pools)|MOBE_ACCEPTANCE_ACTOR_BACKEND' -- . \
    ':!docs/notes' ':!docs/evidence' ':!docs/design' ':!docs/reference' ':!CHANGELOG.md'
  git grep -n 'MOBE_ACTOR_BACKEND' -- . \
    ':!docs/notes' ':!docs/evidence' ':!docs/design' ':!docs/reference' ':!CHANGELOG.md'
  ```

  第一条只允许命中「拒绝旧值」的测试；第二条另外只允许命中 `src/mobe/core/engine/port/` 及其测试。`docs/design` 与 `docs/reference` 中作为历史测量条件或旧问题证据的文字保留，其余由评审逐条核对。

**回滚：**切片 1、2 可单独回退。切片 3 整体回退即恢复该后端，其间没有持久数据格式变化。

## 9. 与其他工作的顺序

| 工作 | 共享文件 | 顺序 |
|---|---|---|
| #1591 切片 2b（线程池） | `tests/tooling/architecture/limits/test_unbounded_waits.py` | 2b 若先合入，切片 3 变基后只删 reference 相关的表；切片 3 若先合入，2b 不再需要为该后端登记等待。两者不同时处于合入队列 |
| #1591 切片 3a（M:N 调度）、3.14t | `crates/`、`conformance/`、引擎端口 | 在切片 3 之后开始，只实现、只测 native |
| #1610（zenoh 节点 PR） | `gate.yml`、`crates/` | `gate.yml` 改动位于不同作业，后合入者变基。它修改 `crates/`，会触发新作业；合入后按 3.3 重测用时 |
| #1648（pyright 端口检查） | `gate.yml` 的 static 作业 | 已合入，切片 1 以其后的 dev 为基线 |
| #1661（空闲 daemon 设计，已合入） | 该文的验收与后续边界 | 本 PR 改为只针对 native；文中 reference-abi 的历史测量保留 |

**后续，不在本设计内：**为引擎增加基于模型的测试，用一份小的纯 Python 状态模型对随机命令序列核对邮箱、监督与 drain 语义，弥补失去的独立参照。它可选，建议与 M:N 调度（3a）一起做，届时调度改动最需要它。

## 10. 未测与限制

- Linux 上的 native conformance：PASS，423 passed，端口测试 83 passed、0 skipped（#1742 的 `native-conformance`，一次）。
- 完整 GUI 验收在 native 上：没有发现只在 native 上稳定失败的文件。23 个文件首次通过；5 个在两种后端和 dev 上以相同错误失败（#1806）；`lark-unbind` 失败一次后重跑 4/4 通过，原因 UNKNOWN。见[记录](../notes/native-gui-acceptance-1678-2026-12-21/README.md)。
- 两个 GUI 容器镜像：在 macOS arm64 的 Docker 上构建并启动，GUI 健康检查返回 200，容器内能导入引擎（切片 2，各一次）。
- 本机测量时主机负载高，只用于判断通过与否及量级，不用于比较两个后端的快慢。交替运行也未得到稳定的快慢结论。
