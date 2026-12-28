# 0.5.7 产品验收

在 [Actions](https://github.com/Hyprial/mobe/actions/workflows/project-release.yml) 选择 `project-release`。所有改动先经 PR 进 `dev`。产品测试独立运行，失败不挡日常合入。这个工作流只检查和出报告，不签名、不打标签、不移动轨道，也不自动批准或拦截其他发版工作流。

## 每天怎样跑

| 何时 | 操作 |
|---|---|
| 每天上海时间 08:00 | 默认分支 dev 自动发起全量。按触发时 dev 的第一父链，选最近一条有本仓库成功 push gate 的提交。只查最近 100 次成功推送检查，找不到就停。 |
| 08:15 | 值班人查看 Actions。已有排队或运行记录就沿用。没有当天记录才在 dev 点 Run workflow，选 all。合入当日若已过 08:00，手动首跑。 |
| 研发排查 | 从 dev 手动运行。可填 40 位小写提交，选择 #3175 到 #3182 的单组。每次 PR 合入不会单独启动产品验收。 |
| 候选复验 | 手动填写完整提交、all 和同批构建记录。只有报告写明 `READY_FOR_MANUAL_TEST` 才把这些包交产品做 RC 手测。 |

自动任务和留空提交与构建记录的手动全量使用同一规则。仅在公开的 internal 整批包对应目标提交时复用，并复核构建 ID、文件摘要和 TestFlight 构建号。目标不同则从选中提交单独构建、安装并测试 Mac arm64 wheel，保留七天供排查。单组或指定提交但不填 `manifest` 时只构建诊断包。没有同批包时不要用滚动下载地址补齐。两种诊断都不能签收正式候选。

## 发行人怎样填构建记录

给 `sha` 填目标提交。工具和测试清单来自运行时的 dev。给 `manifest` 填一行 JSON，值为 GitHub Actions 的运行号/尝试号。下面是格式示例，数字须换成本次真实记录。

```json
{"track":"stable","wheels":"101/1","clients":"102/2","ios":"104/1"}
```

- `wheels` 对应 `wheel-release.yml` 的成功暂存，`dry_run=true`。验证五个 wheel、摘要表和实际安装的包。只在这里安装 Mac arm64 版本。
- `clients` 对应 `package-clients.yml` 的已公证 DMG、Windows 和 Linux 包。[0.5.7 发版清单](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8151393280)只要求 iOS 真机验收。桌面包可以不含 APK。若同批附带 APK 或另传 `android` 运行号，仍核对文件、签名和摘要。Android 记录仅供探索。
- `ios` 对应 `testflight.yml`。核对该次准入记录里的打包目标、轨道及上传结果。记录 TestFlight 构建号，仍须另验真机。
- 所有运行须出自本仓库 dev。缺包、过期、换了尝试号、提交不同、摘要不符会中止。请发行人按已有审批规则取包。没有授权不要派发签名或上传。也可填 `internal` 复查完整内测批次。

## 哪些操作必须通过

[产品清单](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8151393280) 保留 239 个编号。全量验收分母为 183，另验同批三人普通协作 `team`。每组的 `partial` 列出部分保留的编号（共 64 项），只验产品确认的操作。每组的 `deferred` 列出整项延期的编号（共 56 项），全量和分组均不派发，也不计入通过、失败或缺测试。其余 119 项按原目标验收。

例如 F27.08 必须验证预览和打开失败不改变已读，成功打开 B 只将 B 标为已读。手动切换延期。F24.05 永久删除延期，下架与保留聊天原文仍在 F24.04 和 F26.02 中验收。

## 开发者怎样加一项

在 [分组单](https://github.com/Hyprial/mobe/milestone/1) 认领编号，按 [#3114](https://github.com/Hyprial/mobe/issues/3114) 的旅程和 [#3139](https://github.com/Hyprial/mobe/issues/3139) 确认的范围写操作、结果和失败恢复断言。把 [product-cases.json](../../contract/e2e/product-cases.json) 中对应的 `test` 从 `null` 改为脚本相对路径，测试与映射一起提 PR。原有测试可写适配器复用。只放文件不会被执行。接入测试无需改范围、校验值或 YAML。

- CLI 和跨端放 `contract/e2e/product/*.py`，浏览器放 `gui/tests/acceptance/product/*.mjs`。文件名用小写字母、数字、连字符或下划线。参见 [F32.01](../../gui/tests/acceptance/product/appearance.mjs)。测试用安装环境的 `MOBE_BIN` 和同批 `MOBE_PRODUCT_PACKAGES`，每次使用独立的临时用户目录。
- 同一脚本每轮执行一次，超时 15 分钟。读取环境变量 `MOBE_PRODUCT_REQUEST` 的 JSON。`cases` 按编号列出必须断言的 `action`、`outcome`、`recovery` 和 `also` 中的附加步骤。只处理收到的编号。团队协作按第 2、7 节另填 `collaboration.test`。
- 在 `MOBE_PRODUCT_RESULTS` 指定的文件写一个 JSON 对象，原样带回 `token`、`sha` 和 `batch`。另写 `results`，每个编号对应各步骤的 `PASS`、`FAIL` 或 `BLOCKED`。完成取证后退出 0。仅退出 0、漏报、重复、跳过、缺设备、超时都不能算通过。不输出凭据、真实对话或设备隐私。
- 当前执行环境是 GitHub 托管 Mac，带真实后台和 Chrome。需要其他系统、真机、外部服务或受控账号的步骤在接入前保留缺口。安装器摘要通过不等于装机或跨端操作通过。
- 全量和单组 3180、3181 在安装阶段用本次测试代码构建回环中继。全量和 3180 还按[设备工具契约](../../contract/identity/device-tools.md)固定的版本、长度和 SHA-256 校验 Magpie。测试工具只放在本轮临时目录 `test-tools`，安装日志记录摘要。准备失败时查看对应警告和受阻步骤。三个隔离账号可在同一台 Mac 上完成入组，换机、双机同步和 iPhone 撤权仍需独立设备实测。

## 结果记录在哪

下载本次 `project-release-运行号-尝试号`。在 `summary.md` 和 `daily.md` 查看已接脚本数和同批通过数，另核脚本是否覆盖约定行为。`verdict.json` 的 `cases` 记录应验编号及范围，全量另含 `team`。`deferred` 单列延期编号和所属模块。缺脚本为 `MISSING`，有脚本但没有本次结果为 `NOT_RUN`，执行受阻为 `BLOCKED`。只有全部必需断言通过才记 `PASS`。

日测有可用的同批包就可以测，受阻和缺包的项目保留在计划里。单组、诊断包或 internal 批次即使自动检查全绿，交 RC 手测结论仍是 `BLOCKED`。完整提交通过 push gate、同批正式构建核验无误、183 项及三人普通协作全部通过，才能得到 `READY_FOR_MANUAL_TEST`。

手测时按 [#3200](https://github.com/Hyprial/mobe/issues/3200) 单列三人普通协作和 [#2103 跨空间文件安全](https://github.com/Hyprial/mobe/issues/2103)。文件清理只使用隔离设备和一次性测试空间。两项均不增加 183 项的分母。未复验文件安全或发现数据丢失风险时，发布负责人须阻止正式发布。

全量运行后，用 `daily.md` 在里程碑新开日测单，附 `identity.json` 和报告链接。产品实测逐项勾选、本人用评论签收。17:00 模块负责人回填问题和复验时间，18:00 产品在 [#3139](https://github.com/Hyprial/mobe/issues/3139) 留日测链接。缺包时只登记未测原因。换包另开单。若延迟的定时任务和手动补跑都出现，只给选定的批次签收。

发布前，发行负责人核对同一提交、同批实装、自动报告和产品签收。失败回 dev 修，重新选择提交，重新全量和手签。范围或平台变化先在 #3139 共同确认，再经 PR 同步清单、校验和分组单。按 [0.5.7 发版交接](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8142230141)，`jjkysy` 与 `ruihuachen-designer` 统筹选版、产品验收和正式发布，与 Allen 同步。签名和发布环境沿用既有审批。候选从通过约定 E2E 的 dev 提交中选择，允许选择破坏性变更合入前的已验证提交。

到计划发布日仍有阻塞时，在 #3139 按编号列明平台、预期与实际、报告或缺陷链接、处理人、修复期限、复验人和下次决策时间。依模块单和日测单逐条核实，原因待查的先指定排查人。

范围变更时，按产品确认逐项复核模块、编号和归属。清单加载和全量报告都会核对 [APPROVED_SCOPE](../../scripts/ci/project_release/catalog.py)。校验值取所有 `模块议题号|编号|full、partial 或 deferred` 行和 `3114|team|team` 行，按字典序排序后用换行符连接，末尾不加换行，对 UTF-8 字节计算 SHA-256。只有产品批准范围变更时才更新校验值和对应回归测试。
