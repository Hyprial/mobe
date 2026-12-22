# ROADMAP.md — 长期目标与发版义务

**这个文件的存在理由:这里的每一条都必须在【协调者失联、worker 失联、消息通道不通】的情况下,仍然被找得到、看得懂、跑得起来。**

任何依赖"某个 agent 记得"的目标,不算目标。写在这里,并且写成**任何人拿到就能执行**的形式。

> 失联韧性作为工作原则（为什么关键信息必须落仓库、如何留证据链）定义在
> [AGENTS.md](AGENTS.md)；本文件只承载目标与义务本身——每条自含触发条件、
> 命令摘要、判据、红线和状态；实测记录归 `docs/notes/roadmap/`（WORM），条目内留指针。
> （原名 GOALS.md，2026-10-01 拆分更名。）

---

## G1 · 发版后必须跑一次含 lark-live 的 E2E

**状态:持续义务,每次 stable 发版后执行(核实 2026-12-21)。** 最近一轮(`0.5.5.5`)部分完成;`0.5.5.6`、`0.5.5.7` 无实测记录。见文末「状态与证据」。

### 为什么(Allen 2026-08-23 亲点)
> "本次两轮升级都没有进行 lark-live 的测试…注意这个任务应该设置为 goal,
> **以免升级到 dev8 后有问题,你联系不上我或者其它 worker**"

⇒ **飞书通道是人和 agent 之间唯一的实时链路。** 如果一次升级把它弄坏了:
- 我(协调者)**发不出告警**;
- 你**下不了指令**;
- 而**验证这条通道的任务本身,不能依赖这条通道来传达** —— 所以它写在这里,不在消息里。

### 什么时候跑
- **每次 stable 发版后**(版本 tag 推送后)都跑一轮,对发版的完整 SHA 跑三条,不能只跑其中一部分;
- 已有轮次:`v0.4.2.dev7` ✅、`0.5.5.5` 🟡;`0.5.5.6`、`0.5.5.7` 无记录(见文末「状态与证据」)。
⚠️ **两条 CI 闸门全绿 ≠ 跑完 G1** —— `e2e-macos-isolated.yml` 里的 E2E-011 停在真人扫码之前(KP-431),扫码部分仍须真实环境实测。

### 怎么跑(照抄即可)
```bash
cd <mobe 检出>
# E2E-004:真实飞书用户 ↔ Python adapter 往返(real_environment_required = True)
uv run --locked --python 3.12 python contract/e2e/run-feishu-roundtrip.py

# E2E-011:Lark App onboarding + 一键授权(real_environment_required = True)
uv run --locked --python 3.12 python contract/e2e/run-lark-app-onboarding.py

# E2E-007:四个 Lark adapter 恢复 online(不需要真实凭据,但同族,一并跑)
uv run --locked --python 3.12 python contract/e2e/run-four-lark-adapters.py
```
CI 闸门是两条只接受 dev 派发的 workflow,输入 `sha` 须是 `origin/dev` 祖先的完整 40 位 SHA:
`e2e-lark-credentialed.yml` 跑 E2E-004,见 [E2E-004 runner 手册](docs/guides/e2e-lark-runner.md);
`e2e-macos-isolated.yml` 跑 E2E-007 与 E2E-011,见 [macOS 隔离 E2E 手册](docs/guides/e2e-macos-runner.md)。
`nightly-auto.yml` 只为 nightly 新候选派发它们;stable 发版后由执行人对发版 SHA 手动派发:
```bash
gh workflow run e2e-lark-credentialed.yml --ref dev -f sha=<发版完整 SHA>
gh workflow run e2e-macos-isolated.yml --ref dev -f sha=<发版完整 SHA>
```

### 通过判据
- **E2E-004**:用户请求到达预期 actor(OnIt 之前);adapter 回复是**带路由头的原生 reply**;
  **OnIt 只在 reply 被接受后才清除**;
- **E2E-011**:环境凭据短路 onboarding(**零次 accounts 端点请求**);非交互式 onboarding 以结构化 `USER_A…` 拒绝;
- **E2E-007**:迁移 dry-run 与 apply **secret-safe**;四个 adapter 启动后 online;`ps` 报四个;desired state 有记录。

### ⛔ 红线(违反即视为未完成)
- **绝不打印 `app_secret` / `access_token` / `client_secret`**;
- **不碰生产 Lark App 的配置**;
- E2E-004 / E2E-011 需要真实凭据 —— **凭据缺失时不要自行铸造**,记为 BLOCKED 并写明缺什么。

### 如果失败了,而且联系不上人
1. **不要回滚 tag**(tag 已推送 = autoupdate 已全网生效,回滚制造第二个不一致状态);
2. 把现场留下:`contract/e2e` 的 runner 会保留失败态,**别清理**;
3. 在 `docs/notes/roadmap/` 追加实测记录文件（WORM，只追加不改写），写清:版本、跑了哪几个、哪个失败、失败断言、现场路径;并在本条目的「状态与证据」节更新一行状态与指针;
4. **提一个 PR 把这段写进仓库** —— 那是失联时唯一还能送达的通道。

---

## G2 · daemon upgrade 步骤与 mcp 旧 argv 迁移

**状态:实现中（2026-10-20）。**

触发条件：任何包含「删除顶层 `upgrade`/`mcp` 命令、daemon 升级步骤」的版本合并后。

### 为什么
旧 Claude/agent 会话持久化了 `python -m mobe.cli mcp ...` 的 MCP 配置和
SessionStart/StopFailure hooks。editable/升级切换代码后，活进程内新 spawn 仍用
旧 argv 并 exit 2；旧 launchd/systemd autoupdate 单元调用 `mobe upgrade run`
也会静默失败。迁移必须在删除命令的同一版本执行。

### 执行（照抄）
```bash
# 1. 新版代码生效后执行统一升级步骤（不再由 daemon start 自动执行）
mobe daemon upgrade
# 若 daemon 未运行或只需重跑步骤：
mobe doctor --fix
# 2. 立即 relaunch 全部 agent 会话（旧 hooks/MCP 重连才会换新 argv）
# 3. 直到 legacy 文件与活进程计数都为 0
mobe doctor --json
```
Step1 = `mcp-entry-v1`（精确旧前缀改写 + 活进程只读扫描）；Step2 =
`autoupdate-timer-v1`（精确 autoupdate label；绝不碰 `com.hyprial.daemon`）。
步骤 marker 在 `<state>/upgrade-steps/`，失败不阻启动，doctor/`daemon upgrade
status` 显示 pending，可重试。

### 红线
- 不保留任何旧命令别名；不自动 kill 活进程；
- Step2 只按 exact label 移除 autoupdate timer，不得匹配 daemon 单元；
- 部署批次需 Allen 终端授权；升级后未 relaunch 的会话视为未完成迁移。

---

## G3 · plain daemon stop survivor observation

**状态：计划在 0.5.6 处理。**

`mobe daemon stop` 只等待 teardown receipt；若旧进程仍在退出，命令把 PID
作为 `survivingPid` 事实返回，不等待完整的 process-exit budget。0.5.5 不改变这项
已测量的操作员语义，因为普通调用方约 20 秒的预算不足以覆盖 teardown 加退出等待。

已知缺口：bare operator stop 返回后，目前没有组件读取 `survivingPid` 并继续观察或告警。
0.5.6 的后续工作必须在不延长 operator stop 临界路径的前提下，消费该字段并对真正的
长期 survivor 形成有界观察与可见告警。restart、upgrade 及任何即将启动 replacement
的路径必须继续使用 `require_exit=True`，不得借此放宽。

验收至少覆盖：operator stop 在 teardown 后立即返回 survivor fact；延迟退出不误报；
长期 survivor 可被观察并告警；restart/upgrade 仍要求 exit proof。焦点回归：

```bash
MOBE_NETWORK_ISOLATED=1 uv run --python 3.12 pytest -q \
  tests/daemon/application/supervision/test_daemon_restart_lock.py \
  tests/shell/cli/lifecycle/test_cli_restart.py \
  tests/shell/cli/installation/restart/test_failure_markers.py
```

---

## G4 · dev CI 稳定性闭环与残余问题归属

**状态：搁置（2026-12-21，核实 2026-12-21），尚未验收。负责人 2026-12-21 确认保持搁置（#1636）。** 本仓库没有五次完整 CI 窗口或残余 KP
逐项闭环的记录，不能标 ✅。本条依据的内部 CI（下文第 4 步提到的原生一致性门等）已随迁移退役，
现行 CI 见 [CI 工作流与必需检查](docs/reference/ci-workflows.md)。恢复执行前由负责人按现行 CI 重定范围与判据。

原记录（2026-11-14 执行中）：用户已批准本任务方案并要求持续推进；
归档仓库 #2727 已进入 dev，当时整合基线为
`2a494edccdee0135b0a4dbb6fd7f7cf755b803f0`。旧基线的红绿证据保留其原 SHA，
不能改写为新基线实测。设计见归档仓库 WIP #2764
与 [CI 稳定化设计](docs/design/dev-ci-stability-2026-11-14.md)；
原始现场与追加记录原在 `docs/notes/dev-ci-stability-2026-11-14/`，本仓库无此目录（旧 `docs/notes/` 未随迁移公开，见[迁移记录](docs/guides/github-migration-cutover.md)）。

### 触发与范围

本轮 dev 的 worker crash、daemon 启动无进展、分片 max-time、settlement/help
teardown、freshness/Git 环境依赖、isolated contracts、原生引擎及 3.15t 已触发本目标。
任一未归属失败、缺少完整 CI 终态或残余 KP 缺少决定/owner，目标继续执行；
协调者失联时，接手者从本条、设计、known-problems 和最新 CI job(GitHub Actions,`gh run list`)接续，不重新猜测旧现场。

### 执行步骤与命令摘要

1. 获取最新 dev 完整 SHA；重读 AGENTS/GLOSSARY/known-problems，核对关联 PR 的合入状态。
   每类故障独立短分支和小 PR，目标 dev；保留 base/head、runner/OS/arch/Python、命令、
   同 SHA 样本数、失败数、job URL与原始日志。测试名不是 crash 根因，缺 signal/OOM/栈时写 UNKNOWN。
2. 在隔离 HOME/socket/port/cache 中先复现，再修原因。产品行为变化先红后绿；测试修复
   保留原业务不变量，靠明确完成事件、持久化边界和资源所有权消除竞态。结构门、焦点测试、全量与契约命令
   按 AGENTS [环境与命令](AGENTS.md#环境与命令) 与 [测试纪律](AGENTS.md#测试纪律) 执行；
   C1/跨实现契约修复必须跑完所有段，不能以前序失败遮住后续结果。
3. Sol 独立检查最终 diff/精确 head、关键红绿、负例和禁区；Astra协调跨模块权威边界与
   共享 fixture 的唯一 owner；Terra完成小 PR施工。相关失败必须修复或明确 BLOCKED，
   不把本地通过冒充真实平台 CI。macOS arm64引擎门继续修；Linux arm64只调查、不修、不删，
   待Allen平台决定。既有Linux arm64三连PASS与其他SHA取消/等待分别保留。
4. 合入后固定最终 dev 版本及测试/workflow/依赖/runner配置，在 GitHub Actions 对该冻结ref
   显式触发全量 `nightly-full.yml`(`gh workflow run nightly-full.yml --ref <ref>`)，核对plan为full、全部checks/unit及四个pytest
   shards有终态；同时执行适用的GUI/契约/原生引擎门并保存清单。原计划在内部 CI 的原生一致性
   workflow 上核对各原生平台三次CONFORMANCE PASS；该 workflow 已退役（KP-078），现由 `gate` 的 `native-conformance`
   与 `nightly-full.yml` 在 linux/amd64 上核对；
   3.15t按既有非阻断探针单列结果。重复完整周期五次，任何代码/测试/workflow/依赖/runner配置变化
   后重新建立可比窗口，不用retry覆盖失败，不以branch protection的最小contexts代替全矩阵。
5. 如五次全绿不能取得，按 [known-problems](docs/reference/known-problems.md) 文件头的格式逐项登记，
   明确FAIL/BLOCKED/UNKNOWN与缺失次数；证据只追加，不删除历史失败。完成后更新本条状态，保留证据和PR链。

### 验收判据

- 同一可比最终版本五次完整 CI 全绿，含每次run/job、SHA、矩阵、终态与时长；pending/cancelled/
  skipped不能填PASS，3.15t既有非阻断结果仍须披露；**或**所有残余KP都具备上述六项且owner/决定明确。
- 本地焦点、单分片、一次native三连或强行合入均不等于五次完整CI通过。
- 残余KP不自动关闭required checks，不意味着产品已稳定；完成报告明确采用哪条验收分支。

### 红线与本轮合入授权

- 不新增skip、xfail、自动retry，不放宽业务断言，不无证调高预算，不修改branch protection；
  证据支持的下载/runner/启动预算设计可独立提出，签名、凭据和发布相关的 workflow 仍须负责人合入（见决策 d-workflow-merge）。
- 不修改`gui/`、`src/mobe/gui/`、`clients/`、`packaging/`。external promotion、
  GUI signals、daemon-request-browser、reference代理相关两入口按用户决定随GUI单一启动改造移除，
  本轮不修、不加skip；dev-browser-parity只核#2758已修。crates/conformance引擎门不随旧壳删除。
- 不读改清理生产daemon、凭据、Lark或用户配置；只能结束本例自有进程。真实环境缺失写BLOCKED。
- 用户2026-11-14新增授权：**本任务已由Sol独立验收的小PR，若仅被无关失败阻断，允许主协调者
  强行合入dev。** 这不是跳过相关失败的授权，也不适用于未经本任务验收的其他PR。每次须记录
  精确base/head、被判无关的job与对照证据、局部验收、授权依据、实际merge结果；不修改分支保护，
  合入不涂绿失败。API/权限拒绝仍如实BLOCKED，不能伪报已合入。

### 负责人和当前证据

主协调者负责小PR、合入审计与最终闭环；Astra负责架构/协同，Sol负责独立验收，Terra负责施工。
平台决定由Allen负责；具体残余项由known-problems中的模块/runner责任role承接。
已取得旧基线若干局部候选红绿与独立验收，真实macOS官方依赖获取/三连conformance仍BLOCKED，
新基线五次完整CI窗口尚未建立。本目标继续执行，不能宣告完成。

---

## G5 · 每夜验证 dev 并晋升 nightly

**持续执行，自 2026-12-15 起。** 每天上海时间 00:37，`nightly-auto.yml` 取触发时 dev 的完整 SHA。等于 nightly 时记录 `no new candidate`。有新候选时按[发布规则](docs/guides/release-rules.md#nightly-每日准入与恢复)核对本轮全量测试、E2E-004、macOS 隔离 E2E 和覆盖候选的最新 dev push gate 成败裁决，全部通过才自动晋升并发布 wheel。跳过已取消的 push gate，无裁决时最多等待 45 个一分钟间隔，失败即停止。保留 G1 发版后实测义务。

- 查最近一轮用 `gh run list --workflow nightly-auto.yml --branch dev --limit 5`，再用 `gh run view <RUN_ID>` 核对摘要、候选 SHA 和各子运行 ID。若定时入口已停用，确认原因后恢复该入口，保持单一定时器。
- 演练用 `gh workflow run nightly-auto.yml --ref dev -f dry_run=true`。演练会用专用测试环境实际执行 E2E-004。正式执行传 `dry_run=false`。禁止接入生产凭据或额外 staging 场景。
- 缺证或红灯即停止，记录失败项和运行 ID。标签已移动而发包失败时按发布规则补发，禁止回滚。核验标签、wheel 发布和公网清单后再记 PASS。首次演练见[实测记录](docs/notes/roadmap/nightly-auto-2026-12-15.md)。

---

## G6 · 签名证书到期前续期

**持续执行，自 2026-12-20 起。** Developer ID Application 证书约 13 个月到期，Apple Distribution 证书 1 年到期。证书一过期，对应轨道的签名或 TestFlight 上传就停。到期时间只记在 [`packaging/clients/signing-certificates.json`](packaging/clients/signing-certificates.json)（公开数据：环境、种类、公钥 SHA-256、notAfter），当前四张：

| 环境 | 种类 | 到期（UTC） |
|---|---|---|
| `release-signing`（stable） | Developer ID Application | 2027-12-19 |
| `release-signing`（stable） | Apple Distribution | 2027-12-19 |
| `ios-auto-upload`（internal / nightly） | Apple Distribution | 2027-12-20 10:54 |
| `macos-auto-signing`（internal / nightly） | Developer ID Application | 2028-01-19 10:51 |

- 触发：`gate` 的静态检查和 `nightly-auto.yml` 运行 `scripts/ci/check_signing_cert_expiry.py expiry`，到期前 60 天起打 `Signing certificate expiry` 警告。看到警告即开始续期，不等过期。过期后正式签名和 TestFlight 的 admit 直接失败（`--fail-on-expired`），PR 只警告不变红。
- 本地查看：`uv run --no-project --python 3.12 python scripts/ci/check_signing_cert_expiry.py expiry`。
- 续期按 [签名凭据指南](docs/guides/signing-credentials.md) 第 6 节：先在登记表加新证书一行（新 SHA-256 与 notAfter）并合入，再覆盖对应环境的 secret，核对只看名字，最后删旧行。例行续期不吊销 Developer ID 证书。证书与 secret 由 owner 或人机协同角色在 MacBook 上处理，任何人不得打印或粘贴 secret 值。
- `release-signing` 两行的 SHA-256 暂为空（owner 2026-12-20 裁定）：下一次 stable 签名或 TestFlight 运行在日志里打印导入证书的公钥 SHA-256，照抄补进登记表后才强制比对。
- 红线：不得为让检查通过而改 notAfter；不得把证书、私钥、口令、Team ID 或 API 密钥写进仓库。

---

## G7 · 2027 年 4 月前改用 iOS 27 SDK 构建

**到期 2027-04（Apple 公告的月份，以 App Store Connect 提示为准）；2027-02-01 起执行，不等最后一个月。** 2026-12-20 的 P1 验收运行（`testflight.yml` 运行 50673578519）上传成功，但 App Store Connect 警告：本构建用 iOS 26.2 SDK，自 2027 年 4 月起 iOS / iPadOS app 须用 iOS 27 SDK 或更新版本（Xcode 27 或更新）构建才能上传 App Store Connect。到期后 `testflight.yml` 的上传会被拒，internal、nightly、stable 三个轨道的 TestFlight 同时停。

- 现状：`testflight.yml` 在托管 `macos-15` 镜像上用 `DEVELOPER_DIR: /Applications/Xcode_26.3.app/Contents/Developer` 固定 Xcode 26.3；`package-clients.yml` 的 iOS 候选包也在 `macos-15` 上构建。
- 触发：2027-02-01，或 GitHub 托管 macOS 镜像提供 Xcode 27 正式版时，取先到者。每次发版过本文件时也核对一次。
- 执行：在托管镜像软件清单里确认 Xcode 27 的安装路径（必要时换到提供它的镜像）；改 `testflight.yml` 的 `DEVELOPER_DIR` 与文件头说明、`package-clients.yml` 的 iOS 作业；派发一次 internal 轨道 TestFlight（`ref` 取派发前一刻的 `refs/tags/internal`），确认上传日志不再出现 SDK 警告，build 处理完成并到达内部测试组。
- 通过判据：一次 internal 轨道 TestFlight 运行成功，日志 `xcodebuild -version` 为 Xcode 27.x，App Store Connect 不再给出 SDK 版本警告。
- 红线：不为赶期限关闭上传前的证书核对或出口合规检查；不把描述文件、证书或 API key 写进仓库。

---

## G8 · Auto 权限控制

**待设计，自 2026-12-21 起。** 负责人裁定本机同用户的 Agent 以用户身份行事，系统不区分两者（[d-agent-acts-as-user](docs/reference/decisions.md#d-agent-acts-as-user)）。限制 Agent 能做什么，由以后的 Auto 机制负责，原则是先做功能、后加控制（[d-feature-before-control](docs/reference/decisions.md#d-feature-before-control)）；设计与议题编号待定。

- 触发：负责人启动 Auto 机制时；日期待定。每次发版过本文件时核对是否已启动。
- 执行：先按 [CONTRIBUTING「设计先行」](CONTRIBUTING.md#设计先行)开父议题与设计子议题，查现状用 `gh issue list --search "Auto 权限" --state all`；实现步骤与命令待定。
- 输入：受管 harness 的权限模板（如受管 Claude 的拒绝规则）是这项设计的输入。普通成员不改；主 Agent 已去掉 Claude 拒绝规则与 Codex 沙箱（#1652）。
- 输入（已实测）：主 Agent 的 Codex 无人值守时，危险命令的审批请求一律被 mobe 拒绝，且没有提示，见 [KP-488](docs/reference/known-problems.md)。授权相关的操作统一设计，不只适配 Codex，等产品用户流程（负责人裁定，2026-12-22）。
- 输入（想法，未验证，现在不做原型）：保留 Codex 沙箱，由 mobe 作为 app-server 客户端按命令批准在沙箱外执行。
- 通过判据：待定，由设计写明。
- 红线：设计定稿前，不另加区分本机 Agent 与用户的准入检查；不放宽对远程来源的拒绝；mobe 删除或改动账号前仍先在对话里问用户。
- 实测记录：无。

---

## G9 · 设备记录恢复写整值 JSON

- 触发：能读纯文本与整值 JSON 两种文档的稳定版成为最低支持稳定版时。每次发版过本文件时核对。
- 执行：按 #1735 改 `put_device`，并用当时的最低支持稳定版安装包重跑混合版本测试。
- 红线：条件满足前不写整值。v0.5.6.2 会拒绝整值文档，看不到写入方设备（#1675）。
- 状态：未触发。2026-12-21 起写纯文本，见 [d-device-record-format](docs/reference/decisions.md#d-device-record-format) 与 KP-481。

## 维护规则

- **每次发版必须过一遍本文件**(发版是天然的触发点,不设"定期维护" —— 定期维护的东西一定会烂);
- 一条目标完成后**不要删**:改成 `✅ 已完成(日期)` 并保留一行状态;实测记录归 `docs/notes/roadmap/`（WORM 证据区）,条目内只留状态与证据指针,证据链不断;
- 新增目标必须回答:**"如果所有人都联系不上,拿到这个文件的人能不能执行?"** 答不上就不算写完。

---

## G1 · 状态与证据

✅ **G1 第 1 轮（`v0.4.2.dev7`，2026-08-23）完成**：E2E-004 PASS 16/16（`e2e-macos-credentialed.yml` #505）、
E2E-011 PASS 16/16、E2E-007 PASS 6/6×3（后两者 `e2e-macos-isolated.yml` #497 + 本机隔离复核）。
完整实测记录（含 BLOCKED 误判史、flake 特征、现场路径）：`docs/notes/roadmap/g1-execution-log-2026-08-23.md`（本仓库无此文件，旧 `docs/notes/` 未随迁移公开，见[迁移记录](docs/guides/github-migration-cutover.md)；`e2e-macos-credentialed.yml` 是当时的内部闸门）。

🟡 **G1 第 2 轮（已发布 `0.5.5.5` 的发版后 E2E，`5a4a15dd`，2026-12-07）部分完成，未完成** —— E2E-007 PASS（5/5）、E2E-011 PASS（16/16）、
E2E-004 BLOCKED（无 `lark-cli` 与专用 E2E App 凭据，未借用他人凭据，0/16 执行）。BLOCKED 不是 PASS；
两条闸门未派发，仅 Linux x86_64 本机隔离实测。记录：[docs/notes/roadmap/g1-execution-log-2026-12-07.md](docs/notes/roadmap/g1-execution-log-2026-12-07.md)。

> ⚠️ 给下一个执行的人 —— **两条闸门,别混为一谈**(核实 2026-12-21):
> - **`e2e-macos-isolated.yml`**(免凭据,dev 派发)只跑 **E2E-007 / E2E-011**;
> - **`e2e-lark-credentialed.yml`**(要真凭据,dev 派发)只跑 **E2E-004**。
> - 旧内部闸门里的 001/002/003/005/010 与 006/008/012/013/014 未迁移,目前没有 CI 跑它们。
>
> ⇒ **G1 三条分布在两条闸门上。** 想确认 G1,两条闸门在**同一个发版完整 SHA 上**都要绿;
> 手动补跑时**先确认隔离**(`MOBE_HOME` / `HARNESS_STATE_DIR` / 端口 / accounts stub),
> 否则 E2E-007 会把四个 Lark adapter 起到生产 daemon 上。
