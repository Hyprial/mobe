# 0.5.7 产品验收

在 [Actions](https://github.com/Hyprial/mobe/actions/workflows/project-release.yml) 选择 `project-release`。所有改动先经 PR 进 `dev`。产品测试独立运行，失败不挡日常合入。这个工作流只检查和出报告，不签名、不打标签、不移动轨道，也不自动批准或拦截其他发版工作流。

## 每天怎样跑

| 何时 | 操作 |
|---|---|
| 每天上海时间 08:00 | 默认分支 dev 自动发起全量。按触发时 dev 的第一父链，选最近一条有本仓库成功 push gate 的提交。只查最近 100 次成功推送检查，找不到就停。启用内网双机后，同一次全量自动检查预留和提交，见[双机日测](#双机日测)。 |
| 08:15 | 值班人查看 Actions。已有排队或运行记录就沿用。没有当天记录才在 dev 点 Run workflow，选 all。合入当日若已过 08:00，手动首跑。 |
| 研发排查 | 从 dev 手动运行。可填 40 位小写提交，选择 #3175 到 #3182 的单组。每次 PR 合入不会单独启动产品验收。 |
| 候选复验 | 手动填写完整提交、all 和同批构建记录。只有报告写明 `READY_FOR_MANUAL_TEST` 才把这些包交产品做 RC 手测。 |

自动任务和留空提交与构建记录的手动全量都只复用与目标提交一致的 internal 整批包，并复核构建 ID、文件摘要和 TestFlight 构建号。目标不同则从选中提交构建诊断包。托管 Mac 使用 Mac arm64 wheel，保留七天供排查。内网双机使用同一轮的多平台 wheel。单组或指定提交但不填 `manifest` 时只构建诊断包。没有同批包时不要用滚动下载地址补齐。诊断包不能签收正式候选。

## 发行人怎样填构建记录

给 `sha` 填目标提交。工具和测试清单来自运行时的 dev。给 `manifest` 填一行 JSON，值为 GitHub Actions 的运行号/尝试号。下面是格式示例，数字须换成本次真实记录。

```json
{"track":"stable","wheels":"101/1","clients":"102/2","ios":"104/1"}
```

- `wheels` 对应 `wheel-release.yml` 的成功暂存，`dry_run=true`。验证五个 wheel、摘要表和实际安装的包。控制端安装 Mac arm64 版本，内网双机按各自平台选包。
- `clients` 对应 `package-clients.yml` 的已公证 DMG、Windows 和 Linux 包。[0.5.7 发版清单](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8151393280)只要求 iOS 真机验收。桌面包可以不含 APK。若同批附带 APK 或另传 `android` 运行号，仍核对文件、签名和摘要。Android 记录仅供探索。
- `ios` 对应 `testflight.yml`。核对该次准入记录里的打包目标、轨道及上传结果。记录 TestFlight 构建号，仍须另验真机。
- 所有运行须出自本仓库 dev。缺包、过期、换了尝试号、提交不同、摘要不符会中止。请发行人按已有审批规则取包。没有授权不要派发签名或上传。也可填 `internal` 复查完整内测批次。

## 哪些操作必须通过

[产品清单](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8151393280) 保留 239 个编号。全量验收分母为 183，另验同批三人普通协作 `team`。每组的 `partial` 列出部分保留的编号（共 64 项），只验产品确认的操作。每组的 `deferred` 列出整项延期的编号（共 56 项），全量和分组均不派发，也不计入通过、失败或缺测试。其余 119 项按原目标验收。

例如 F27.08 必须验证预览和打开失败不改变已读，成功打开 B 只将 B 标为已读。手动切换延期。F24.05 永久删除延期，下架与保留聊天原文仍在 F24.04 和 F26.02 中验收。

## 开发者怎样加一项

在 [分组单](https://github.com/Hyprial/mobe/milestone/1) 认领编号，按 [#3114](https://github.com/Hyprial/mobe/issues/3114) 的旅程和 [#3139](https://github.com/Hyprial/mobe/issues/3139) 确认的范围写操作、结果和失败恢复断言。把 [product-cases.json](../../contract/e2e/product-cases.json) 中对应的 `test` 从 `null` 改为脚本相对路径，测试与映射一起提 PR。原有测试可写适配器复用。只放文件不会被执行。接入测试无需改范围、校验值或 YAML。

- CLI 和跨端放 `contract/e2e/product/*.py`，浏览器放 `gui/tests/acceptance/product/*.mjs`。文件名用小写字母、数字、连字符或下划线。参见 [F32.01](../../gui/tests/acceptance/product/appearance.mjs)。测试用安装环境的 `MOBE_BIN` 和同批 `MOBE_PRODUCT_PACKAGES`，每次使用独立的临时用户目录。
- 单机阶段在同一台 Mac 上最多四路并行。每个脚本使用独立的 `HOME`、`TMPDIR`、请求和结果文件。需要监听端口时请动态分配。所有脚本共用同一份已核验的安装包，请勿改写包、工具或仓库。三人协作有脚本时优先启动。空出一路就派下一个脚本，单个超时仍为 15 分钟。
- 同一路径每轮只执行一次。读取环境变量 `MOBE_PRODUCT_REQUEST` 的 JSON。`cases` 按编号列出必须断言的 `action`、`outcome`、`recovery` 和 `also` 中的附加步骤。只处理收到的编号。团队协作按第 2、7 节另填 `collaboration.test`。
- 在 `MOBE_PRODUCT_RESULTS` 指定的文件写一个 JSON 对象，原样带回 `token`、`sha` 和 `batch`。另写 `results`，每个编号对应各步骤的 `PASS`、`FAIL` 或 `BLOCKED`。完成取证后退出 0。仅退出 0、漏报、重复、跳过、缺设备、超时都不能算通过。不输出凭据、真实对话或设备隐私。
- 默认使用 GitHub 托管 Mac，带真实后台和 Chrome。下文的内网双机诊断另支持 Linux。需要真机、外部服务或受控账号的步骤在接入前保留缺口。安装器摘要通过不等于装机或跨端操作通过。
- 全量和单组 3176、3177、3180、3181 在安装阶段用本次测试代码构建回环中继，Go 缓存仅在本轮复用。全量和单组 3175、3178、3179、3180 用已装 wheel 的版本锁和安装逻辑准备 `test-tools/hc`，并安装隔离的 `tools/bin/pi`。测试脚本从本轮 `MOBE_PRODUCT_PACKAGES` 取用。全量和单组 3175、3179、3180 按[设备工具契约](../../contract/identity/device-tools.md)核对 Magpie 的 SHA-256。准备失败时查看警告和受阻步骤。三个隔离账号可在同一台 Mac 上完成入组，换机、双机同步和 iPhone 撤权仍需独立设备实测。

## 结果记录在哪

在 `acceptance` 的 `Run registered product tests with four parallel workers` 步骤看进度。`Starting` 表示派发，`Finished 23/52` 表示 52 个脚本已结束 23 个，包括失败和受阻。每分钟列出仍在跑的路径、编号和已用秒数。一个脚本可以负责多个编号。单机脚本登记数只说明有入口，最终覆盖还要核对必需的双机入口。

单机阶段每完成一个脚本就更新结果和耗时。进入双机前上传 `product-single-运行号-尝试号`，保留七天，含清单、包身份、单机结果与 `timings.json`。作业摘要列出最慢的十个脚本。中断时这份记录可能只含部分结果，仅供定位，不能用来签收。

仅诊断附件上传失败时，工作流告警并继续核验正式交接。单机运行、交接准备或正式交接附件上传失败时，双机作业不会启动。临时目录创建或回收失败时，停止派发新脚本，收齐已派发的结果并保留已证实的失败。受影响脚本不能记为通过，剩余脚本记为未跑，整批受阻。

下载本次 `project-release-运行号-尝试号`。在 `summary.md` 和 `daily.md` 查看已接脚本数和同批通过数，另核脚本是否覆盖约定行为。`verdict.json` 的 `cases` 记录应验编号及范围，全量另含 `team`。`deferred` 单列延期编号和所属模块。缺脚本为 `MISSING`，有脚本但没有本次结果为 `NOT_RUN`，执行受阻为 `BLOCKED`。只有全部必需断言通过才记 `PASS`。

日测有可用的同批包就可以测，受阻和缺包的项目保留在计划里。单组、诊断包或 internal 批次即使自动检查全绿，交 RC 手测结论仍是 `BLOCKED`。完整提交通过 push gate、同批正式构建核验无误、183 项及三人普通协作全部通过，才能得到 `READY_FOR_MANUAL_TEST`。

手测时按 [#3200](https://github.com/Hyprial/mobe/issues/3200) 单列三人普通协作和 [#2103 跨空间文件安全](https://github.com/Hyprial/mobe/issues/2103)。文件清理只使用隔离设备和一次性测试空间。两项均不增加 183 项的分母。未复验文件安全或发现数据丢失风险时，发布负责人须阻止正式发布。

全量运行后，用 `daily.md` 在里程碑新开日测单，附 `identity.json` 和报告链接。产品实测逐项勾选、本人用评论签收。17:00 模块负责人回填问题和复验时间，18:00 产品在 [#3139](https://github.com/Hyprial/mobe/issues/3139) 留日测链接。缺包时只登记未测原因。换包另开单。若延迟的定时任务和手动补跑都出现，只给选定的批次签收。

发布前，发行负责人核对同一提交、同批实装、自动报告和产品签收。失败回 dev 修，重新选择提交，重新全量和手签。范围或平台变化先在 #3139 共同确认，再经 PR 同步清单、校验和分组单。按 [0.5.7 发版交接](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8142230141)，`jjkysy` 与 `ruihuachen-designer` 统筹选版、产品验收和正式发布，与 Allen 同步。签名和发布环境沿用既有审批。候选从通过约定 E2E 的 dev 提交中选择，允许选择破坏性变更合入前的已验证提交。

到计划发布日仍有阻塞时，在 #3139 按编号列明平台、预期与实际、报告或缺陷链接、处理人、修复期限、复验人和下次决策时间。依模块单和日测单逐条核实，原因待查的先指定排查人。

范围变更时，按产品确认逐项复核模块、编号和归属。清单加载和全量报告都会核对 [APPROVED_SCOPE](../../scripts/ci/project_release/catalog.py)。校验值取所有 `模块议题号|编号|full、partial 或 deferred` 行和 `3114|team|team` 行，按字典序排序后用换行符连接，末尾不加换行，对 UTF-8 字节计算 SHA-256。只有产品批准范围变更时才更新校验值和对应回归测试。

### 如何核实一个通过的编号

1. 打开 `summary.md`，按运行号、尝试号、测试提交和受测提交定位当次脚本与产品。点击编号所在行的入口，查看当时运行的代码。核对实装 CLI 摘要、同批 DMG、后台包集和 TestFlight 构建号。只有制品记录的端仍需实测。
2. 逐项表的自动结论含双机结果。单机栏只看本机断言。单机脚本超时或跳过时，按编号查同批附件的 `results.json`。双机表另列 A、B 两端回执和双机原因。三人协作单列，核对桌面入组、问答、撤权和手机接续。
3. `action`、`outcome`、`recovery` 仅表示脚本报告的操作、结果和恢复。Python 入口可以调用多个端，浏览器入口也不能代替 DMG 原生窗口。模块需要区分步骤时，在现有 `also` 逐项登记，例如 `browser.first-open`。脚本须对每个名字返回独立的实测结果，前置条件不足填 `BLOCKED`，避免用重试覆盖首次失败。
4. 在[产品日测看板](https://github.com/orgs/Hyprial/projects/2/views/2)按 [#3139 第四节](https://github.com/Hyprial/mobe/issues/3139) 和 [#3114 原型](https://github.com/Hyprial/mobe/issues/3114) 分端记录，保留未验证的步骤。界面、交互或结果有出入时，在原模块的缺陷单附上两端的版本、首次失败、修复 PR 和同批复验记录。

[12 月 30 日反查](https://github.com/Hyprial/mobe/issues/3189#issuecomment-8219159771)中的四个例子说明了如何拆分证据。

| 编号 | 需分别复验的操作 |
|---|---|
| [F01.03](https://github.com/Hyprial/mobe/issues/3432) | 浏览器重开、从应用图标重开、退出后重开、登录失效后重开。分别核对原目录与账号。 |
| [F02.02](https://github.com/Hyprial/mobe/issues/3428) | 安装版与浏览器版分别核对欢迎页标题、字重、唯一入口、登录与重试。 |
| [F18.01](https://github.com/Hyprial/mobe/issues/3376) | 保存后重开，再编辑已有目录并取消，核实原值保留、目录未共享。 |
| [F24.01](https://github.com/Hyprial/mobe/issues/3462) | 发布后先从卡片、列表和详情首次读取同一帖，再单独验证重复确认和失去权限。 |

## 公共测试环境

| 环境 | 启动条件 | 证明什么 |
|---|---|---|
| 本机三个账号 | 全量时用已实装的 CLI 运行 E2E-033 的登录和邀请阶段 | 临时签发服务、回环中继、三个独立账号和设备目录能完成入组、核对名册和清理。结果见 `identity.json` 的 `local_sessions`，不能给 `team` 加分。 |
| 同账号双机 | 有双机脚本的全量或分组，或手动选 #3176、#3181、#3182 验证装机 | 默认用两台托管 Mac。已获准的内网任务用独立的 Mac 和 Linux，各自安装同批原生包。缺脚本、缺设备或证据不一致均不能放行。 |
| iPhone | #3182 按同批 TestFlight 构建另验 | 云主机只能验证电脑端。F30.06、F30.08 还要核对同一部真机。 |

每轮由 `acceptance` 选择提交和安装包并执行普通脚本。有双机任务时，托管作业 `devices` 或内网作业 `managed` 在两端核对实装版本、提交和摘要，再等待双方安装完成。每端只跑自己的角色。`aggregate` 只合并同一运行、尝试、清单和批次的结果。某端丢失、超时或取消仍保留已测出的失败。查看 `verdict.json` 的 `devices` 和 `device_packages` 核对装机，逐项看 `single` 和 `paired.roles`。单机失败不能被双机通过覆盖。

### 双机日测

环境负责人完成[两端准备](#手动检查内网-mac-和-linux)，并将下述检查接到受管环境的上线和回收流程后，才启用仓库 Actions 变量 `MOBE_PRODUCT_DAILY_PAIR=enabled`。只需启用一次。每天由原有 08:00 全量自动调用，无需点按钮、发评论或再跑单组。

1. 环境管理端在两个专用、一次性的非管理员运行环境和单向映射都通过本地自检后，执行下方的 `publish`。命令核对组织组 5 `product-pair` 仅允许本仓库 dev 上的本工作流、两台不同系统的运行机同时在线空闲、角色标签唯一。只向仓库变量 `MOBE_PRODUCT_PAIR_READY_AT` 写入 UTC 秒数。管理端需能读专用组、写本仓库变量。管理凭据不得交给运行机和工作流。
2. 等待日测期间，管理端每次确认两台仍可用时刷新预留，建议间隔五分钟。准入时只接受最近 30 分钟的预留和已通过 push gate 的定时事件提交。两端由本轮独占，不能在排队或执行期间拆给其他任务。交接和运行机启动时再次检查，预留两小时失效。运行机上线后仍需保障在线，预留时间无法证明主机一直可用。
3. 若已发布同一提交的完整 internal 包，核对清单摘要后复用。否则在本次运行调用 `wheel-build.yml`，五个平台各自验证并上传一份 `wheel-part-*`。定时上传仅限本仓 dev 的 `project-release.yml` 首次尝试，使用事件提交和 internal 构建参数。普通 PR 只验证构建，不上传。控制端核对本次准入时间、运行号、提交、五份文件和摘要后再分发，诊断包不发布。普通测试完成后，只向内网下发已登记的电脑双机项 F06.05、F26.04、F27.02。F30.06、F30.08 和三人协作中的手机步骤仍需真机证据。
4. 未取得预留、事件提交未通过或双机构建失败时，保留托管 Mac 的单机测试和报告，双机受阻。已选定的包校验失败则停止，不换包。自动调用仅限定时首轮，重跑不能沿用旧预留或拼接旧结果。人工诊断和自动日测共用一个内网排队位置。
5. 管理端在本轮领取后停止对外报告空闲。失去就绪条件、任务结束、取消或超时，均撤回预留并核对离场。待作业停止后按下节断开映射、撤销授权、回收两端环境。需要停用双机日测时，关闭 `MOBE_PRODUCT_DAILY_PAIR` 并检查在途任务。下一轮恢复托管 Mac。

```sh
# 仅在环境管理端使用。无参数只检查，不改仓库。
uv run --no-project --python 3.12 python scripts/ops/product_pair.py
# 上线自检和空闲状态检查通过时调用
uv run --no-project --python 3.12 python scripts/ops/product_pair.py publish
# 撤回预留时调用，不影响已领取的任务
uv run --no-project --python 3.12 python scripts/ops/product_pair.py withdraw
```

### 手动检查内网 Mac 和 Linux

只在排查 #3176 或 #3181 时勾选 `managed_pair`。默认关闭。普通手动任务仍使用托管 Mac。PR、评论、提交都不会占用内网设备。手动选项只诊断一个模块，不产生 RC 签收记录。

**环境负责人先准备两台独立运行机**

1. 在组织专用的 runner group 里，限制到 `Hyprial/mobe/.github/workflows/project-release.yml@refs/heads/dev`。A 只用标签 `product-pair-macos`，B 只用 `product-pair-linux`。使用每轮新建、用完回收的隔离环境和普通用户，限 arm64 或 x86_64。禁止接入通用 PR、签名或日常办公环境。预装 macOS 的系统 Chrome，Linux 的 `/usr/bin/google-chrome`、`/usr/bin/chromium`、`/usr/bin/chromium-browser` 三选一。两端须能取得 Actions 依赖、Python 3.12、Node 24 和本轮包，A 还需 Go。
2. 在 A 启动下方的配对服务。每端的服务与对应 runner 应能通过同一回环接口通信。服务授权由独立的测试组织和专用环境账号管理。运行机的作业用户不能读取授权账号、登录目录或密钥。不要借用被测包的临时组织来建立这条通路。

   ```sh
   uv run --no-project --python 3.12 python -m scripts.ci.project_release.lab.switch --bind 127.0.0.1 --port 9443
   ```

3. 用已经批准的 sidecar 映射把 A 的配对服务只授权给 B。下面的命令由环境负责人在作业外执行。先把 `LAB_ORG`、`LAB_DEVICE_B` 换成专用组织及 B 的 `owner/deviceId`，选择未使用的服务端口。A 保存返回的授权 ID，供撤销使用。

   A 端

   ```sh
   mobe org service expose 19443 --target tcp:127.0.0.1:9443 --proxy-protocol none
   mobe org service grant 19443 --org "$LAB_ORG" --device "$LAB_DEVICE_B" --name product-pair --protocol tcp
   ```

   B 端

   ```sh
   mobe org service connect product-pair --json
   ```

4. 看到 B 的 `service.state` 为 `listening` 后，在 A 的 runner 进程环境设置 `MOBE_PRODUCT_LAB_PORT=9443`，B 设置成该端返回的 `service.localPort`。两者均限 1024 到 65535。作业只连 `127.0.0.1`，不用仓库的 `MOBE_PRODUCT_LAB_ENDPOINT`。仅需手动诊断时，在确认两端都能接单后启用 `MOBE_PRODUCT_MANAGED_PAIR=enabled`。此开关与自动日测分开。不要把内网地址、设备信息或身份材料填进 GitHub。

**研发值班人手动运行**

在 Actions 选择 `dev`、模块和 40 位小写 SHA，勾选 `managed_pair`。也可在 `PRODUCT_SHA` 已设为目标提交时执行下方命令。控制端提交和目标提交均须通过本仓库的 dev push gate，目标须在控制端历史内。先查 #3181 的 F26.04 和 F27.02，或用 #3176 检查环境。缺双机脚本时只做前置验证。

```sh
gh workflow run project-release.yml --repo Hyprial/mobe --ref dev -f suite=3181 -f sha="$PRODUCT_SHA" -f managed_pair=true
```

- 留空 `manifest` 时复用 `wheel-build.yml` 在托管机上构建同一次尝试的五个平台 wheel。控制端检查整套包和每个文件的来源，记录为 `diagnostic`，不发布。也可按上文传入已核准的完整 `internal` 或 `stable` 构建记录。作业不调用签名和发布流程。
- `acceptance` 仍用托管 Mac 运行普通测试。`managed (A)`、`managed (B)` 各自安装对应系统和 CPU 的包，再按下节步骤建立临时测试账号、组织和中继。核对 `verdict.json` 的 `device_packages` 和每个编号的 `paired.roles`。同一批次的 Mac 和 Linux 文件摘要不同，两端都要能在这一批的 `parts.wheels.files` 中查到。缺证据不能通过，原失败保留。
- 准入报错时先查仓库开关、模块和两次 gate。排队时先查两个专用标签的运行机是否同时在线。重试须选 **Re-run all jobs**。停用时移除仓库开关，待在途任务结束，B 断开 `mobe org service disconnect product-pair`，A 执行 `mobe org service revoke "$LAB_GRANT_ID" --org "$LAB_ORG"` 和 `mobe org service unexpose 19443`。核实 B 映射关闭，停止配对服务、回收两端运行环境。

### 双机测试的准备和清理

全量只为已登记的电脑双机脚本启动以下步骤。配置好测试网络后，手动选择 #3176 或 #3181 可在双机脚本登记前核验账号、名册、中继与清理。查看 A、B 作业的 `preflight` 日志，缺脚本项仍报 `MISSING`。日测时间、提交选择、单机脚本、手机取证和发布审批不变。

1. 托管双机从此步开始，内网双机完成上节配置后从第 3 步开始。环境负责人在隔离测试网准备一台两端都能经已获准路径连接的主机。仅在这个网络内，用当前仓库运行下方命令。示例中的地址换成分配的私网 IPv4。服务只配对两个主动连入的连接，不能选择转发目的地。它不提供组网能力，不要把监听端口暴露到公网。

   ```sh
   uv run --no-project --python 3.12 python -m scripts.ci.project_release.lab.switch --bind 10.0.0.8 --port 9443
   ```

2. 在仓库 Actions Variables 中把 `MOBE_PRODUCT_LAB_ENDPOINT` 设为两台运行机都可达的非敏感 `主机名:端口`（1024 至 65535）。此值可能出现在 Actions 日志中，不填凭据、私密地址或 URL。没有合适的访问路径时保持未设置。已有按下节约定提供的专用目录可继续使用。没有入口也没有目录时，已登记的电脑双机脚本报告 `BLOCKED`，不借用登录。未登记仍报 `MISSING`。
3. 先在 `dev` 选择目标提交和要检查的模块。两个 `devices` 作业各自生成临时证书，只交换本次尝试的公有证书。两端核对批次、角色和证书，使用双向 TLS。登录和测试中继只监听回环。A 为每项建立临时签发服务、两个合成账号和一个专用中继。B 通过加密连接使用其中的成员账号独立登录。双方核对同账号、不同设备和独立发信人。无需 staging 账号，也不导出登录目录。
4. 两端就绪后才把临时目录交给业务脚本。F06.05 只准备已入组的设备，不代做重开邀请。F26.04、F27.02 各建两个空群，允许系统入群提示。环境不预填消息、动态、已读位置或撤权结果。默认个人空间不一致时，F27.02 保留真实失败，否则报告 `personal-space` 受阻。禁止用手工加入个人空间的对照代替默认同步。
5. 复核 `verdict.json` 中相应编号的 `paired.roles` 和双端观测结果。安装、连通或入组只说明前置条件，不计为验收通过。从连接前到双方确认后台退出、服务停止、控制连接正常关闭，设备作业始终禁止启动下一项。交换完成消息时断线、服务检查报错或清理中断，均停止本轮后续准备并让设备作业失败。某端停止出错或退出超时时，该端撤下目录索引，保留仅本用户可读的设备目录供临时运行机回收，停止后续准备。只上传本次已核验的回执。密钥清理失败仍须上传已有回执。汇总保留实际失败，禁止放行。关闭自动准备时移除变量，待在途作业结束后停止隔离网络上的配对服务。

### 如何接入双机脚本

原编号的 `test` 继续保留。在清单顶层 `paired` 填该编号独用的另一条脚本路径，目录与普通脚本相同。两种脚本都登记才计入该编号的覆盖数。F06.05 核对同账号重开邀请，F26.04 先核对同帖可达，F27.02 须分别验证个人空间同步、后台与原窗口。F30.06 和 F30.08 验证撤销甲不影响乙，离线页切机不在本次范围内。具体操作以各分工单为准。

1. 从 `MOBE_PRODUCT_REQUEST` 读取原字段和 `pair`。A 收到 `role`、`session` 和一次性的 `marker`。B 只收到 `role` 和 `session`。需真机的两项还会收到 `requirePhone: true`。两端的临时 `HOME` 独立。A 将标记放入真实测试操作，B 只从产品取回标记，执行约定动作，A 通过产品观察结果。双方的执行时段须重叠。不能用会话号、预置值、文件传递或等待固定秒数代替观测。
2. 仍按原格式输出 `token`、`sha`、`batch` 和 `results`。通过时另写 `pair` 对象，含原 `role`、`session` 以及 `account`、`device`、`observation`。需真机时另加 `phone`。四者依次从实测的稳定账号 ID、电脑设备 ID、实际读到的完整标记、iPhone 设备 ID 得出。每个值计算 `sha256((session + "\0" + 字段名 + "\0" + 原值).encode("utf-8")).hexdigest()`，不裁剪。两端账号、操作和手机摘要必须相同，电脑设备摘要必须不同。不回传原值或登录材料。
3. 云主机启动并不提供跨机网络。只有已获准的隔离环境才能提供本次设备和测试组织。从各端本地的 `MOBE_PRODUCT_PACKAGES/device-lab/<session>/<role>/scope.json` 核对本次 `role`、`session`、`org` 和 `groups`。只用指定的组织和群，未提供时不得搜索日常登录或其他目录。
   - `groups` 是两端同序的 `conversationId` 字符串数组。F27.02 用两个不同的会话，F26.04 用两个不同的群依次验证主动退群和被移除。不同用例独立建群。
   - 测试环境在该文件另写 `labId`（本端每个场景独立随机生成的 24 位小写十六进制串）。会话号很长，不能用作 macOS 后台的目录名。测试环境在系统 `/tmp` 解析后的真实目录下新建 `mobe-lab-<labId>`，先启动后台，结束时先停后台再清理。两端不需要共用路径。
   - 公共作业校验后把这个短目录以 `MOBE_PRODUCT_DEVICE_ROOT` 交给该端脚本。使用其下的 `member/`，独立发信人仅在 A 端的 `sender/`，F26.04 和 F27.02 的 A 端必须提供发信人。每个角色目录有 `home/`、`state/daemon.sock` 和本端的 `scope.json`。后者只含 `role`、`session`、`actor`，其中 `actor` 为 `member` 或 `sender`。例如 A 端成员用 `MOBE_HOME=$MOBE_PRODUCT_DEVICE_ROOT/member/home` 和 `HARNESS_STATE_DIR=$MOBE_PRODUCT_DEVICE_ROOT/member/state`。
   - 从 `device-lab/` 起的目录及短目录只允许当前用户访问（目录 0700，文件 0600），禁止软链接。缺目录、会话错配、目录不私有或缺本地套接字时公共作业直接记为 `BLOCKED`，不启动该端业务脚本。脚本仍须通过产品核实登录、设备、个人空间和群。自动准备只用本次的合成账号和隔离中继。回环中继、登录或群消息送达均不能证明跨机同步。
4. 缺前置条件时，已失败的断言仍报 `FAIL`，其余未能执行的断言报 `BLOCKED`，退出 0。可返回下例中的 `pair` 说明受阻原因。允许的原因码为 `account`、`personal-space`、`device`、`sender`、`groups`、`relay`、`phone`、`not-observed`。不要上传原始标记、账号、正文、测试目录或网络地址。

```json
{
  "token": "<本端 token>",
  "sha": "<原 sha>",
  "batch": "<原 batch>",
  "results": {"F27.02": {"action": "BLOCKED", "outcome": "BLOCKED", "recovery": "BLOCKED"}},
  "pair": {"role": "B", "session": "<原 session>", "blocked": "relay"}
}
```
