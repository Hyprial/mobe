# 07　验证账与复查步骤

当前状态：未实现

这里的状态行指拟议中的统一检查。以下记录实际运行。原始请求没有上传。本次采用可重复的合成对象、既有测试入口和临时观察程序，产物只记命令路径、方法名、场景分类、状态、受控断言与计数。所有通过结论限于指定版本和条件。

**最近复采**　[第 29 篇](29-controls.md)在 `a1610288e` 对照 `276af4724`。全部帮助与 1,352 个请求的分类一致。另记组织网络、真实页面、模拟、独立进程读回和前置失败的复测。

后续批次见[多版本证据](23-observations.md)、[建群](26-recheck.md)、[操作者与拒绝](27-topology.md)及[模拟对照](28-mock.md)。分批通过数有重叠，不跨批累计。

**续查到 `bca7413da`。** [第 26 篇](26-recheck.md)列出新的逐项采样、实际浏览器和同目录构建对照。原测试与仓库外对照分别报告。

最新补样见[版本、命令与运行条件](23-observations.md)和[实际页面与构建](25-screens.md)。包括 #1596 测试文件双后端，浏览器、错误和构建对照。

新增留档按时间阅读 [08](08-delta.md)、[10](10-proof.md)、[11](11-followup.md)、[12](12-updates.md)、[13](13-devices.md)、[14](14-close.md)、[15](15-actions.md)、[16](16-recheck.md)、[17](17-changes.md)、[18](18-journeys.md)、[19](19-controls.md)、[20](20-stream.md)、[21](21-devices.md)、[22](22-invites.md)、[23](23-observations.md)、[24](24-rules.md)。新增的五份逐条观察资料见 [10](10-proof.md)，新一轮全量入口见[命令](latest-cli.csv)和[方法](latest-methods.csv)。同一用例重复运行分别记账。

## 时间、来源与隔离

2026-12-20 至 21 日（上海时间），macOS 26.5.1 arm64，uv 0.12.9，Python 3.12.14，Node 26.8.1，Chromium 159。隔离的源码工作树、各自的本机可编辑安装、原生 actor、单机多进程。未以已安装的日用版本代替源码。首份证据目录日期取首轮。

| 固定提交 | 实际范围 |
| --- | --- |
| `35ad2673f6bbef28e40973ae0535fb840baf0188` | 主样本。全目录、逐方法与逐命令、投影、测试切片、浏览器、门禁和专项读回 |
| `44000b64afd94d16623a79037e1551d0e27dec2f` | 再取开发分支。目录、类型扫描、阶段目录、探针计划与首样本相同。889 次请求按阶段、方法、通道对照，状态与结果码相同。8 份受影响测试文件 275 通过。含组织、首次登录、CLI 和 CI 规则变化 |
| `44016528f1eb08959f0c272754210aa4c043cbba` | 与上轮产品和测试树相同。补 174 例服务和命令接口回归、6 例 ACC 矩阵测试、官方 ACC、动态撤回诊断和冷启动对照 |
| `711da4aa47d75977d9d74d98d5663228db993cc6` | #1533、#1532、#1529、#1499 后重新导出并测量。手机配对和界面有变化。[新结果和跨版本限制](08-delta.md) |
| `b63aab23acd795a59bb9b49587ba88143c5063cd` | #1479 只动 GUI。重跑 GUI 单测、类型分析、架构与路径扫描和浏览器定向用例 |
| `a699792a107839a56789cc1131709b07c42dd097` | #1586、#1578 后重跑入口、变更测试及双驱动浏览器。详见 [16](16-recheck.md)、[18](18-journeys.md) |
| `b281d414f334e35b76f69283f0c2f5b4f53b117d` | #1549 后的 Routine 生命周期、工作流与对照帮助，见 [18](18-journeys.md) |
| `befc4d4714d0c95c9e74ecf16e5b44e2c0392d28` | #1589、#1494 后的全量请求、根及下级帮助、旧组织、按 Agent 查询。见 [17](17-changes.md)、[18](18-journeys.md) |
| `ff835eb0de6a67d9601da5164e9340be4821ceaa` | #1588 会话订阅、完整 GUI 验收和身份切换。见 [19](19-controls.md)、[20](20-stream.md)、[21](21-devices.md) |
| `a512278fd7ea949c7a09f8ffe28123322c58e299` | #1594 申请与等待、289 份帮助、1,352 条请求、错误与页面观察。见 [22](22-invites.md)、[23](23-observations.md)、[24](24-rules.md) |

为每轮设置空 HOME、临时 XDG 路径和短临时目录，逐场景隔离 home、daemon、socket 与浏览器，关闭对等发现、隐式服务安装和日常网络接入。GUI 测试复用 `gui/tests/acceptance/support/{home,daemon,cli,browser}.mjs` 自带的环境和回收。所有合成用户、空间、授权、Agent、文件和代理修改仅在临时环境内。测试替身与本人真实账号没有关系。

**身份很重要。** 表内“绑定态”表示 `tests.support.gui_home` 准备了合成 owner、OIDC settings 和 home binding，daemon 完成恢复。浏览器夹具还显式提供 `MOBE_USER_ID`。这不保证所有要求可信 UID 的方法能用。服务身份的对照组取消该环境覆盖，保留相同的合成 settings。引导态没有用户。这三种都不代表真实登录服务已经验证。

## 哪些命令可以复跑

只在专门的临时工作树和无生产资料的测试账号执行。示例从固定提交根目录起步。不要覆盖已有文件，也不要把真实的 home 传给测试。下列为仓库入口和等价步骤，临时计数观察器没有装入产品。

```sh
git rev-parse HEAD
uv sync --locked --extra test
bash scripts/build/build_native_engine.sh
npm --prefix gui ci --ignore-scripts --no-audit --no-fund
npm --prefix gui run build
uv run python scripts/verify/check_cli_help_inventory.py
uv run python scripts/verify/dump_daemon_openapi.py --check
uv run python scripts/verify/dump_daemon_request_declarations.py --check
npm --prefix gui run client:reference:check
uv run python scripts/ci/check_request_contracts.py --base-ref HEAD^ --base-branch dev
node scripts/ci/check_gui_request_architecture.mjs --base-ref HEAD^
```

完整的 [15 项门禁命令](../../notes/cli-gui-1239-2026-12-20/gates.csv)含每次退出码。最后一个检查为已知失败，应独立执行和收集，不能让其余验证消失。脚本及生成器的 `--write` 不在本次检查范围内。Go 侧车相关测试另行在隔离构建环境使用仓库 `sidecar/mobe-tailcat` 下的 `./cmd/mobe-tailcat` 和 `./cmd/mobe-tailcat-labrelay`，以 `go build -mod=readonly` 编译到临时目录，仅为本次测试提供程序路径。

```sh
uv run pytest -q tests/daemon/ipc tests/daemon/contract_mock
uv run pytest -q tests/shell/cli
uv run pytest -q tests/shell/request_http tests/integration/request_http
uv run pytest -q tests/daemon/ipc/platform/test_tty_handoff.py tests/daemon/ipc/cost/test_runtime_cpu_accounting.py
uv run pytest -q tests/shell/upgrades/test_atomic_install.py
uv run pytest -q tests/tooling/verification/acceptance/test_gui_unavailable_matrix.py
npm --prefix gui run test:unit
MOBE_ACCEPTANCE_ACTOR_BACKEND=native MOBE_ACCEPTANCE_DRIVERS=daemon,contract-mock npm --prefix gui run test:acceptance
uv run python scripts/verify/gui_wiring_acceptance.py --all --evidence "$TMPDIR/isolated-acc.json"
```

这些是入口示例。取[批次表](../../notes/cli-gui-1239-2026-12-20/runs.csv)的文件列按 ` / ` 拆开，可按原批次交给 `uv run --no-sync python -m pytest -q --tb=short`，逐批独立临时目录。批次有重叠时按测试节点去重。未运行整个仓库的全量 pytest。首轮按大批跑遇到进程线程资源上限，改为分批。中断批次没有作为通过结果重复计算。

## 实测覆盖

### 命令

- 取运行命令树与清单双向校验。将每条路径作为独立 argv，追加 `--help`，核对退出码和用法行。288/288。有正文的帮助不算功能测试。
- [独立进程](../../notes/cli-gui-1239-2026-12-20/cli-runs.csv)覆盖 208 个命令，299 次中 `ok=true` 153 次、false 144 次、无可解析顶层字段 2 次。使用同一合成步骤，独立进程被动观察调用再跑一次，退出、结果与分类相同。命中 140 条命令的 157 个不同“命令、方法”组合。
- [补测](../../notes/cli-gui-1239-2026-12-20/cli-supplement.csv)41 次，26 次返回真、15 次返回假。补传有效类型和独立读回，含导入导出、回收恢复、内置模板、授权、撤销与错误路径。两批合并可见 150 个命令进入 170 种请求组合。每次调用和受影响对象必须分清主辅。见[读回账](../../notes/cli-gui-1239-2026-12-20/readbacks.csv)。
- 独立进程至少取得一次 `ok=true` 的命令有 94 个。另从通过的 pytest 用例中观察到 167 个命令进入 CliRunner（与前者重叠）。并集覆盖 232 个动作的调用，含 24 个仅有 CliRunner 的保守样本。按“有至少一次独立成功或用例内正常退出”合并为 190 个，余 42 个只见非零、拒绝或非成功结果。正常退出可能是无操作、读取或替身，不代表完整产品成功。
- 观察器仅记公开名称与静态调用来源，不持有参数值。`CliRunner` 的进程内替身、解析拒绝、系统服务模拟等不与独立 CLI 混算。知识点示例见[自启冷启动](06-autostart.md)和 [A09](02-findings.md)。

### IPC 与网页直连

[275 行原始对账](../../notes/cli-gui-1239-2026-12-20/transport-35ad2673.csv)按方法合并两种环境，每个非空结果有一条实际请求。引导态 IPC 273 次、HTTP 165 次，服务夹具 IPC 274 次、HTTP 177 次，共 889 次。两种环境的 IPC 并集 275/275，服务夹具 HTTP 177/177。分别有 4、2、45、37 次收到结果包。正常包、业务拒绝、请求未派发、未调用分列。探测按以下步骤最小化副作用。

1. 对引导 home 等待 `ping` 报 bootstrap。对准备好的 home 等待恢复完成，创建一个合成对象用于查询。用 `daemon.catalog` 获取方法目录，开真实 GUI，记录会话目录和可调用状态。主样本两个 GUI 会话各列 165 个方法，引导态 11 个可调，服务夹具 163 个可调。另 12 个声明占位未列出。
2. 对 275 个名字分组。174 个负向（未知字段、缺参、空目标等），63 个查询，22 个不存在对象，12 个占位，另有引导限定、流、只演算和过期 epoch 各一条。优先使用无副作用条件。`autoupdate.trigger` 仅在引导态确认不可调用后检查拒绝。`shutdown` 仅在服务态用不匹配的 epoch，`outbox.prune` 只演算。流单列。没有批量提交契约里的成功写入样例。
3. 经现有 IPC 工具在本机隔离 socket 上调用。通过真实浏览器同源会话发起第二轮 HTTP 请求，按当前绑定、视图、代次和请求要求处理，记录状态和简短分类。引导态未在会话中列出的占位跳过，服务态直接核查这些拒绝。结束后再读 `ping` 与运行阶段。直连试探从页面操作统计中排除。
4. 若干读请求也会做预检或访问配置，缺对象、未授权和无外部服务均不当作业务成功。预期拒绝要核对拒绝位置、目标和无副作用，单看错误码只能报告所见。

### 契约样例、业务用例与浏览器

- [逐例结果](../../notes/cli-gui-1239-2026-12-20/examples.csv)覆盖 194 个方法、846 条命名样例。按 HTTP requestBody / 200 response 的实际投影校验 774 条，其余 72 条按 IPC 校验。预期非法入参必须真的不合法，错误码与 data 依其声明核对。另使用仓库唯一 Contract Mock 逐个点名 774 条 HTTP 示例，校验响应封装、预期错误或流帧。结果均符合该校验。刻意按未投影 IPC 重算，保留 T03 用来检验误报。
- [通过用例与方法的关联](../../notes/cli-gui-1239-2026-12-20/test-index.csv)使用临时 pytest 观察器和 CPython 监测，按用例和入口去重。190 个方法在通过的用例中见注册表返回，含 daemon 应用和测试替身。68 个方法观察到 HTTP 返回，其中 55 个见 200。子进程内未附观察器、动态调用、提前返回可能漏计。首轮 81 批、1,089 份测试文件、15,324 个去重用例。汇总 15,307 passed、3 failed、1 skipped、2 xfailed、12 errors。清理报错也会出现在已通过的用例，不能把各类相加当作独立用例数。见[例外及复跑](../../notes/cli-gui-1239-2026-12-20/test-exceptions.csv)。
- GUI 单测 3,882 通过、13 跳过。[浏览器逐文件](../../notes/cli-gui-1239-2026-12-20/browser.csv)覆盖 28 份验收文件，按驱动分为真实 daemon 25 批和 mock 10 批。前者 55 通过、10 失败、1 跳过，后者 24 通过、1 失败。Node 含父子项。另有驱动过滤日志 14 和 12 行。按 Playwright 浏览器发出请求计 1,654 和 525 次，含初始化与轮询。真实驱动见 53 个不同方法。另行操作代理、冲突处理、维护与删除后并集 59。失败脚本已发请求仍计“见过”，不能据此判定任务成功。
- 在 `35ad2673f` 还从 `gui/` 无观察器运行官方双驱动浏览器集，69 项中 66 通过、3 失败、0 跳过。两项为 U01 的两种宽度，一项为 U02。与逐文件轮次有重叠，不能合计。
- 官方 ACC 在 `44016528f` 退出 1。ACC-1 真实登录 BLOCKED，ACC-2 组织、ACC-3 Agent、ACC-4 会话、ACC-5 设备和平台按 runner 通过，ACC-6 失败。通过范围服从各自夹具，不含真实组织、Provider 和 IM 的全部场景。诊断及复跑见 [U01–U10](02-findings.md)。

外部服务、真实账户、跨物理机、系统服务安装卸载、真正升级和手机真机都没有由这轮结果证明。操作系统测试替身通过不能证明登录后真的自启。请求成功也不能证明业务已回执、已持久化或另一台设备已收到。
