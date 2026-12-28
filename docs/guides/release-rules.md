# 发布规则

分支、候选和轨道角色的机器可读规定见
[`.github/git-flow.json`](../../.github/git-flow.json)；CI planner 实际读取该配置，
本文定义对应的发布操作、验收和冻结规则。

Allen 于 2026-11-08 确认改为 dev-first：所有完成的修改先经 PR 进入 `dev`，
再从已验证的固定提交发布。本文取代 2026-10-28 的 main-push 发布入口及
2026-10-31 的 release-first 集成要求。旧发布记录保留，不作为继续旧流程的依据。

## 1. 单一集成主线与发布候选

- `dev` 接受完成的 feature、fix、docs、ci、hotfix 与 integration PR；WIP 保持 Draft，
  目标可以改为 dev，但 retarget 不等于已审查或可合并。
- `intg/*` 可以暂时承载有依赖的开发；不再要求先进入长期 `release/v*` 集成分支。
  现存 release/main 的独有功能、修复及祖先历史须在收敛时保留，不以覆盖分支代替合并。
- 产品负责人从检查通过、由 GitHub 自身签名且验签有效的 `dev` 主线提交切出与版本精确对应的
  `release/vX.Y.Z`（例如 `release/v0.5.7`）。RC 分支主要供产品团队做发版前人工检查。
  日常开发继续进入 `dev`，RC 分支不接收功能开发，推送也不触发正式发布。
- 只有经产品负责人确认**必须在当前版本解决的重大功能性 bug** 才进入本次 RC。先提交修复 PR
  并合入 `dev`，再用 `git cherry-pick -x` 回摘到对应的 RC 分支，保留原提交的完整 SHA。
  小的功能性 bug 和功能改进默认只进 `dev`，随下一个小版本发布，不修改当前 RC。
- 由于迭代节奏快，已发版分支原则上不做维护性补丁。后续修复统一向前发下一个小版本，
  保留原版本 tag 和发布记录。
- 正式候选使用完整 40 位提交 SHA。普通候选可选已验证的受保护 `dev` 历史提交，可以落后于 tip。
  仅 stable 可按下文选用受审 RC 分支头。每次回摘都产生新候选，须重新验证、实装和人工检查。
- `v<VERSION>` 是不可变版本锚点，`stable` 是正式分发轨道；不新增名为 `release` 或
  `releases/v<VERSION>` 的发布 tag。GitHub 是候选提交与标签的权威来源，`main` 保留历史角色。

### 版本号规则

- 版本号采用 `X.Y.Z.minor`：
  - `X`：根本变化；
  - `Y`：重大改进与架构变更；
  - `Z`：功能改进；
  - `minor`：小修复；为 `0` 时正式发布可省略（例如 `0.5.6`）。
- 正式版（`stable` 轨道与 `v<VERSION>` tag）只使用纯数字版本号；`internal` 与 `nightly` 轨道附本地段 `+g<短 SHA>`（如 `<VERSION>+g<sha7>`）。

### 受控 RC 分支头

1. 在 `dev` 完成版本与变更日志准备，记录切点 B 的仓库、完整 SHA、检查结果和 GitHub 签名证据。
   由管理员或负责人核准精确分支的创建及更新权限、强推与删除限制、实际生效规则和例外主体。
   验证期间冻结分支头 C，保持到 wheel 成功且回流确认。更新候选需重新审批、冻结和验证。
   `release/v<VERSION>-base` 等近似名称、其他版本和分支的历史提交都不能代替该远端分支头。
2. 回摘已合入 `dev` 第一父历史的修复提交。若来源是双亲合并提交，使用 `git cherry-pick -x -m 1 <SHA>`。
   每步须为单父提交，末行只有一个对应来源的完整 `-x` 标记。工具以来源相对第一父的差异逐步重放，
   比较整棵树。冲突、手改、夹带和空回摘都要退回 `dev` 重新评审。
3. 对 C 单独做托管检查和产品人工复验。常规 Gate 不覆盖 RC 分支推送。记录精确 SHA、tree、
   run、attempt、产品验收结论与有效保护规则。必要检查未触发或证据缺失时标记 BLOCKED，停止发版。
4. 走例外前，通过独立 PR 将 `.github/release-candidates/v<VERSION>.json` 合入受保护的 `dev`。
   评审人核实下列引用属于本仓、原 PR 已合入、重大缺陷获批、检查覆盖 C 且全绿、产品验收与冻结均已确认。
   工具检查记录结构、提交历史、GitHub 切点签名与重放结果。记录中的编号供评审人核实，工具不代替人工审批。

| JSON 字段 | 必填内容 |
| --- | --- |
| `repository`, `tag`, `cut`, `candidate` | `owner/repo`、`v<VERSION>`、B 与 C 的完整小写 SHA |
| `checkedAt`, `signature` | UTC 查询时间（以 `Z` 结尾）及 B 的 GitHub 签名对象。`wasSignedByGitHub` 和 `isValid` 均为布尔真，`state` 为 `VALID`，`verifiedAt` 为 UTC 时间或 `null` |
| `checksRunId`, `reviewCommentId` | C 的托管验证 run ID 和汇总产品结论、检查 attempt、分支保护及冻结证据的议题评论 ID，均为正整数 |
| `picks` | 按回摘顺序排列的数组。每项含来源 `source` 和回摘 `commit` 的完整 SHA、原 PR 号 `pullRequest`、重大缺陷批准评论 ID `approvalCommentId`，两项编号均为正整数 |

仅普通 `dev` 祖先路径可免额外记录。走例外即使 B=C 也须有记录，`picks` 为空数组。
工具从自身的 `dev` 提交读取记录，检查 B 在该提交的第一父历史上，原 stable 是 B 的祖先。
复用例外 stage 时，原工作流提交必须是当前工作流提交的祖先，两处记录逐字节一致，
所有来源都必须在原 stage 时已进入主线。即使后来 C 已回流也须按原 stage 复核。
在原绑定恢复窗口结束前保留记录及只读分支头。分支保护由管理员或负责人另行配置。

## 2. 从候选到正式发布

在 GitHub 默认分支 `dev` 手动派发。记录工具所在的 workflow SHA、候选 SHA 和每次的 run ID。以下命令中的 `SHA` 为已评估的完整提交，`TAG` 为候选的 `v<VERSION>`。每次 dispatch 后到 Actions 读取对应 run，等待它结束再继续。

1. 运行 `gh workflow run release-tag.yml --ref dev -f tag="$TAG" -f sha="$SHA" -f dry_run=true`。没有 stage 产物时也可运行。静态门从候选对象读取 VERSION、CHANGELOG，检查 dev 祖先或受控 RC 来源、版本 tag 唯一性和 stable 前进方向。记录该 SHA 的 CI 结果，包括失败、取消及未运行的检查。RC 须按上节另验精确提交。
2. 运行 `gh workflow run wheel-release.yml --ref dev -f track=stable -f sha="$SHA" -f dry_run=true`。要求五个平台全部通过。从 stage 摘要记录 `WHEEL_RUN_ID`、`WHEEL_RUN_ATTEMPT`、聚合 artifact ID、五行 `SHA256SUMS` 和原文件的 SHA-256（`WHEEL_MANIFEST_SHA256`）。产物过期或该 run 的 attempt 变更时，tag 创建前须重新完成候选实装演练，并记录新绑定。
3. 用 `dry_run=true` 派发 `release-install-scripts.yml`，检查四个待上传对象。再运行 `gh workflow run pypi-publish.yml --ref dev -f target=candidate -f tag="$TAG" -f sha="$SHA" -f staged_run_id="$WHEEL_RUN_ID" -f staged_run_attempt="$WHEEL_RUN_ATTEMPT" -f staged_manifest_sha256="$WHEEL_MANIFEST_SHA256" -f dry_run=true`。确认候选演练摘要中的 run、attempt、artifact ID 和摘要与第二步一致，并记录五台宿主的实装结果。
4. 确认上述四个工作流的演练均成功后，以 `dry_run=false` 派发 `release-install-scripts.yml`，等上传与公网字节检查成功。
5. 运行 `gh workflow run release-tag.yml --ref dev -f tag="$TAG" -f sha="$SHA" -f staged_run_id="$WHEEL_RUN_ID" -f staged_run_attempt="$WHEEL_RUN_ATTEMPT" -f staged_manifest_sha256="$WHEEL_MANIFEST_SHA256" -f dry_run=false`。写 tag 前检查指定 run 属于 dev 上成功的 stable wheel 演练、源码与 attempt 匹配，以及固定 artifact 未过期且清单和五个 wheel 的字节吻合。通过后用 release App 在一个带 lease 的 Git push 中创建版本 tag、推进 stable 并为 nightly 保底。已领先的 nightly 保留。版本 Release 提供发布说明，五个 wheel 与清单位于 stable Release。
6. 从正式入口的摘要记录验证过的绑定和显式派发的 wheel publish run ID。发布任务按同一 artifact ID 下载，在 R2 写入和 GitHub 附件写入前各自复核清单摘要与五个 wheel 的内容。等待该 run 成功。若使用 RC 例外，先通过普通 PR 以保留双亲的 merge 将精确候选 C 回流 `dev`，核实合并结果保留后续开发。禁止用 squash、rebase 或仅合入相同补丁代替。确认 C 是新 `dev` 工作流提交的祖先，才可开始正式版本 PyPI 演练、桌面发布或公开读回。回流受阻时暂停后续发行，核实 nightly 的 stable 下限，不移动或重建版本 tag。
7. 运行 `gh workflow run pypi-publish.yml --ref dev -f target=release -f tag="$TAG" -f dry_run=true`。它从 stable Release 下载产物、对照 R2，并在五个宿主隔离安装。通过后以 `dry_run=false` 派发，负责人在 `pypi` environment 审批。上传步骤会核对该环境已配置 Required reviewers，且本次 run 的批准记录指向同一个环境 ID。两项都通过后使用 OIDC 上传这五个 wheel。批准后继续跟踪公网摘要和安装两个 job。
8. 先运行 `gh workflow run release-desktop.yml --ref dev -f tag="$TAG" -f dry_run=true`，核对版本 tag 与 stable 指向同一 dev 提交、正式版本 Release 已存在、同版本五个 stable wheel 的字节与五项清单逐一吻合，且公网清单与 Release 清单完全相同。正式附加另经批准后以 `dry_run=false` 派发；它只派发一次 `package-clients.yml`（`track=stable`、`signing=formal`、`platforms=macos,windows,linux`）。macOS 等待 `release-signing` 审批并完成签名、公证及冒烟；Windows 和 Linux 不签名，Windows EXE 文件名含 `-unsigned-setup.exe`。核对该 run/attempt 的未过期 bundle artifact 与预发布 Release（formal 为 `clients-stable-<sha7>`，candidate 为 `clients-stable-<sha7>-candidate`）的九个附件逐字节一致，再把 macOS DMG、Windows EXE、Linux AppImage 和 `.deb`、三平台清单、`clients-manifest.json` 及 `SHA256SUMS` 附到已有的 `v<VERSION>` Release；不改 tag 或发布说明。已有同名资产只在字节完全相同时跳过；任一同名资产字节不同则在上传前拒绝。已有成功的三平台 packaging run 可传 `-f clients_run_id=<RUN_ID>` 续跑，避免再次消耗公证提交。若 bundle artifact 过期、预发布资产有残留或对应其他 run，则拒绝附加并重新请示，不删除或覆盖正式附件。
   默认 `macos_signing=formal`。仅当负责人明确批准该版本使用未公证的 DMG 时，先在版本 Release 说明中追加 `- The macOS DMG is ad-hoc signed and not notarized.`（保留原发布说明）。演练、正式附加以及使用 `clients_run_id` 恢复时都须显式传 `-f macos_signing=candidate`。该选项仅接受 `signing=candidate` 的三平台打包 run：macOS 为 ad-hoc、不进入 `release-signing`，Windows/Linux 仍未签名（候选打包的 EXE 文件名为 `-setup.exe`，不是正式模式的 `-unsigned-setup.exe`）。附加脚本不会编辑发布说明，不会把签名失败当作候选路径，也不切换或重建任何 tag。
9. 正式附件回读通过后，同一工作流将四个安装器、四份构建清单和 `SHA256SUMS` 原样镜像到 `https://dl.hyprial.com/desktop/v<VERSION>/`。同名镜像不可覆盖；逐件匿名回读，以原始字节核对大小与 SHA-256。再写入并匿名回读 `release/changelog.json`，最后写入并回读首页的发布指针 `release/stable.json`。两份清单只服务 stable，不由 nightly/internal 更新。`stable.json` 记录版本、提交、安装入口、四个安装器的签名状态及当前版本的原始 Markdown；历史清单从该版本 tag 的 `CHANGELOG.md` 提取已发布的稳定版章节，按数字版本倒序。契约见 [stable](../../contract/release/stable.schema.json) 和 [changelog](../../contract/release/changelog.schema.json)。
   已有完整版本 Release 时，发布负责人可用 `gh workflow run release-desktop.yml --ref dev -f tag="$TAG" -f dry_run=false -f mirror_only=true` 补发或续跑镜像；若该版本为候选签名，再加 `-f macos_signing=candidate`。该入口与 `clients_run_id` 互斥，保留 stable 晋升和 wheel 检查，不派发打包、不附加或改写 GitHub 资产。不完整或损坏的正式附件不能用此入口恢复。
10. 任一服务部分写入时记录 FAIL 和已成功的对象。清单提升作业失败后停止自动续跑。人工确认版本 tag、stable 和发生失败的目标轨道仍指向原候选（以适用的 ref 为准），核对待提升清单引用的对象齐全且逐个摘要相符，并确认原绑定产物仍可取得，再批准续跑。tag 创建后，在原 run 上使用 **Re-run failed jobs**（`gh run rerun <RUN_ID> --failed`），保留原候选和产物绑定。禁止重跑整个流程、重建 wheel 或删除重建版本 tag。PyPI 已发布文件不能替换，修订字节需要新版本。

`internal` 由 `internal-track.yml` 经 `scripts/ci/internal_track.py` 在 dev push gate 全绿后自动快进，只前进不回拨；internal 由 `track-release.yml` 每日一次（UTC 15:50）五端同发，取当时的 internal SHA，已发布则直接结束；`internal-publish.yml` 只保留手动派发，单独发布 wheel。手动构建 internal、nightly 使用 `+g<sha7>`，发布时使用各自 stage 摘要中的 run、attempt 和清单摘要。

### internal 与 nightly 的五端发布（track-release，P2，暂只手动派发）

`track-release.yml` 把一个轨道当前指向的提交在五端同发，并用一份发布清单判定整体成败（设计见 [三轨五端发布](../design/internal-five-platform-release-2026-12-20.md)，契约见 [清单](../../contract/release/track-release.schema.json) 与 [指针](../../contract/release/track-pointer.schema.json)）。负责人 2026-12-21 放行自动发布：internal 由它自己的定时（UTC 15:50）触发；nightly 没有单独的定时，由 `release-nightly-promote.yml` 在推进标签后派发。这两种都是正式发布（`dry_run=false`）；手动派发默认 `dry_run=true`。同一天不要再手动派发 `internal-publish.yml`：它先发布 wheel 后，本编排器会拒绝该提交。

1. 先演练：`gh workflow run track-release.yml --ref dev -f track=internal -f dry_run=true`。它只派发 wheel 的 stage，不派发 `package-clients` 或 `testflight`，因为这两个 run 会占用预发布 tag 和 TestFlight 构建号。
2. 正式运行（`dry_run=false`）由负责人批准后派发。`build` 作业派发 wheel stage、`package-clients`（`platforms=macos,windows,linux,android`、`signing=formal`）与 `testflight`，等三者结束后写清单，并把清单作为 artifact 上传（失败也上传）。三者都成功时，`commit` 作业派发 wheel-release 的发布，同时绑定 stage 与清单（`release_manifest=<run>:<artifact>:<sha256>`）。由 wheel-release 的发布作业依次写 wheel、`release/<track>/<version>/release-manifest.json`（不可覆盖）、`release/<track>.json`，三者写入前都要求轨道仍指向该提交。
3. 失败的处置：在同一个 track-release run 上重跑失败作业。`build` 重跑时读上一次 attempt 的清单，成功的部分保留，失败的子 run 在原 run 上重跑失败作业，不会单独为某一端重新派发；也可以新派发并传 `-f resume_run_id=<RUN_ID>`。`commit` 失败时只重跑 `commit`，不会再派发任何一端。
4. 准入会拒绝：stable（P7 之前）；该版本的清单已公开（视为已发布，直接结束）；公开 wheel 已是同一提交、但来自本次无法绑定的 run（手动派发 `internal-publish` 或 `wheel-release` 发布的）。GAP 3（负责人 2026-12-21 批准）：internal 当前所指之外的提交仍可签名、上传、发布与续跑，前提是同时满足三条：它是 internal 当前提交的祖先；它有一次 dev push 的 `gate.yml` 成功运行；已公开的 internal wheel 不比它新。nightly 与 stable 仍要求完全相等。规则在 `scripts/ci/internal_lag.py`，由 `package-clients` 与 `testflight` 的 admit（为查询 gate 运行持有 `actions: read`）及 `publish_wheels.require_current_track` 共用。

### Nightly 每日准入与恢复

2026-12-15 起，`nightly-auto.yml` 接管原 `nightly-full.yml` 的定时入口，取代 D7。每天 UTC 16:37（上海次日 00:37）在默认分支 dev 触发，实际启动时间受排队影响。全链串行排队，不取消进行中的运行。

1. 记录触发事件的完整 `github.sha`，核实它仍在 dev 历史中。若它等于 nightly 标签指向的提交，摘要写 `no new candidate`，到此结束。
2. 在 dev 上为同一 SHA 派发 `nightly-full.yml`、[E2E-004](e2e-lark-runner.md) 和 [macOS 隔离 E2E](e2e-macos-runner.md)，并行等待。即使 dev 已前进，静态检查和四个分片也检出指定提交。E2E-004 在已有的 dev 专用 `lark-e2e` 环境内使用测试凭据，无需人工审批。编排作业只有 `contents: read` 和 `actions: write`，不接触测试凭据、发布密钥或 staging。
3. 逐个核对本轮返回的 run ID、仓库、工作流、dev 分支、事件、被测 SHA 和成功结论。按新到旧检查 dev push gate，只取提交包含候选且结论为 `success` 或 `failure` 的第一条。跳过取消、进行中及无裁决的记录。若尚无覆盖候选的裁决，编排器每分钟复查，最多等待 45 个间隔。遇到覆盖候选的失败立即停止，不等待下一次成功。四项全 PASS 才派发 `release-nightly-promote.yml`，传入 SHA、本轮三项 ID 和 `dry_run=false`。准入作业按同一规则即时复核最新裁决和本轮三项运行。三项派发中任一取消、缺证、等待超时、读取失败或红灯均停止晋升，摘要记录失败项，禁止用同一 SHA 的旧绿灯替代。
4. 只有晋升作业使用 release App 令牌写标签。保留 stable 保底、只快进和 lease 检查。按读回的 nightly SHA 派发 `wheel-release.yml`，先 stage，再绑定产物发布。检查晋升摘要、发布 run 和公网清单，标签本身只能证明 Git 指针状态。

若 wheel stage 失败，晋升器只在所有异常作业都因 GitHub 未分配托管 runner 而取消时自动恢复。它核对该次尝试的完整作业列表、未启动状态和 GitHub 失败注解，只在原 run 上重跑失败作业，最多追加三次。任何测试失败、人工取消、证据不明或尝试编号异常都会停止发布。成功后按最终尝试的 run ID、attempt、artifact ID 和 `SHA256SUMS` 摘要绑定全部五个 wheel，不再推进标签。仅晋升器的 publish 作业增加 `checks: read` 用于读取注解。

维护者用 `gh workflow run nightly-auto.yml --ref dev -f dry_run=true` 演练，默认值为 true。演练会运行三项真实检查和准入，跳过写标签和发包。显式传 `dry_run=false` 可执行完整链路。单独运行 `nightly-full.yml` 仍可按选定 ref 验证全量，不触发晋升。

若标签已移动但发包失败，保留失败 run ID，先排查在途发布和目标清单。确认可恢复后用 `gh workflow run release-nightly-promote.yml --ref dev -f sha="$SHA" -f dry_run=true` 查询原候选。直接派发未指定证据 ID 时查历史证据，必须核读四项结论，`NOT-READY` 也可能以零退出。核实后将该命令的 `dry_run` 改为 false 补发。禁止回滚标签。历史见 [KP-256](../reference/known-problems.md#kp-256-track-推进缺自动化internal-与-nightly-只能手工推进)。

### 0.5.5.5 短时安装器维护窗口

负责人于 2026-12-06 批准使用短时安装器维护窗口，但实际生产发布仍须另行批准。本节只规定获批窗口内的操作与证据；当前集成不执行也不授权任何生产写入。新旧包名严格隔离，旧包名与新 `mobe` 的 wheel、清单和备份不得改名混入另一套分发。

1. 上述四个工作流演练与五平台构建全部通过后，在任何生产写入前，下载并备份当前公网 `install.sh`、`install.ps1` 及各自 `.sha256` companion，以及旧 stable 的完整 wheel 集和 `SHA256SUMS`。两脚本及 companion 均须匿名公网 HTTP 200，并与备份逐字节核对；逐文件记录来源、字节数与 SHA-256，核验旧清单引用的文件齐全且摘要相符。恢复材料不完整、任一对象不可读或校验不符即停止。
2. 先发布新安装器，匿名回读并逐字节核对脚本和校验文件。随后才能按已记录的固定完整候选 SHA 执行正式 tag 与 wheel 流程。新脚本已公开而新 stable wheel/清单尚未同时就绪时，shell 与 PowerShell 安装入口预期失败并停止，不得回退到旧包、旧清单或其他轨道。
3. 2026-12-06 的只读核对确认 stable、nightly、internal 三轨均仍使用旧包名。切 stable 后，在 nightly/internal 各自的 R2 清单完成独立更新前，新脚本仍会拒绝安装这两轨。Git nightly 保底只移动 Git 指针，不更新 R2；不得承诺这两轨在 stable 维护窗口结束时即恢复，须分别记录其实际清单与实装状态。
4. 记录维护窗口的 UTC 起止、每次公网字节核对，以及 shell 和 PowerShell 的实装命令、平台、版本与 PASS/FAIL/BLOCKED；未执行写 UNKNOWN，不以本地夹具代替公网实装。
5. 不可变版本 tag 创建前若须中止，可用已核验备份恢复旧安装器与旧 stable 状态，并再次公开核对。tag 创建后保留现场，按第 2 节的人工核对和失败作业续跑规则处理，禁止自行回滚 stable 或删除、重建 tag。

### PyPI stable 与占位包

公网 PyPI 项目 `mobe` 通过 OpenID Connect 信任本仓库的 `.github/workflows/pypi-publish.yml`，不保存 API token；上传由 `pypi` environment 的负责人审批控制。正式分发只发布 stable wheel，以标签 `v<VERSION>` 去掉开头 `v` 后的完整 PEP 440 `<VERSION>` 为版本，首发为 `0.5.5.5`。锁定 `mobe==0.5.5.5` 时，缺少兼容 wheel 就会因没有匹配的分发而失败；无版本约束时，解析器可能回退到仍可选的占位包 `0.0.0`。首发不 yank 占位包。

yank 后，解析器通常跳过该版本，精确锁定时仍可能选中。已上传的分发文件名即使删除也不能复用；更正已发布内容须发布新的补丁版本。详见 [PyPI 正式发版：只发 stable](../design/pypi-release-stable-2026-12-03.md)。

PyPI 索引安装时，如未自动执行 Lark 用户授权检查，手动运行 `mobe adapter user-auth check`。精确锁定安装版本后，升级时显式改为目标版本的约束。uv 工具安装用 `uv tool install --upgrade "mobe==<目标版本>"`，pip 安装在原环境中用 `pip install --upgrade "mobe==<目标版本>"`。

### PyPI 占位包发布记录

| 版本 | 来源 SHA | workflow run | UTC 时间 | 结果 |
| --- | --- | --- | --- | --- |
| `0.0.0` 占位包（dry run） | `04540630f0a34f487af9ef632dd2b01ca62b7871` | `47131465340` | 2026-12-03T14:51Z | PASS |
| `0.0.0` 占位包（上传） | `04540630f0a34f487af9ef632dd2b01ca62b7871` | `47131650153` | 2026-12-03T14:52Z | PASS：`pypi.org/pypi/mobe/json` 列出 `mobe-0.0.0-py3-none-any.whl` 与 `mobe-0.0.0.tar.gz`；从公网安装后 `mobe` 退出码 1 |

## 3. 不变量与分发一致性

- `v*` 不可变；已存在不能覆盖、删除重建或借重跑替换内容。
- stable 只接受现有 stable 的后代。首次切换 dev-first 时必须保留旧 main/stable
  的祖先历史；相同文件树或 cherry-pick 等价不能替代祖先关系。
- 每个轨道保留单一 writer，使用 lease 防并发覆盖；可移动 tag 绝不先删再建。
- wheel 构建使用显式 source SHA，并在对象/清单写入前复核远端轨道仍指向它。
  发布串行、`cancel-in-progress: false`；不取消自动发布，除非 Allen 明确批准。
- Actions token 推 tag 不触发下一条 workflow，因此显式 dispatch 及启动回读必须保留。
  HTTP 204 不代表任务启动，任务启动不代表完成。
- stable 使用无本地版本段的五个 `cp312-abi3` wheel；GitHub Release、R2 与 PyPI 逐文件计算的 SHA-256 必须相同。wheel 内 `release.json` 中的 `sourceCommit` 与不可变版本 tag 指向同一提交，`sourceRemote` 为公开仓库。
- 正式桌面附件只在同版本的 stable wheel、GitHub 五项清单和公网清单吻合后附加。`release-desktop.yml` 将三个平台的附件和清单绑定同一成功 run/attempt，默认核验 macOS 的 Developer ID/Team ID、公证与 staple 记录；显式 `macos_signing=candidate` 时核验 ad-hoc 签名记录及版本 Release 的未公证说明。两条路径均核验 Windows、Linux 的未签名记录。附加后逐项回读文件名、大小、摘要与字节。同名不同字节绝不覆盖。
- 四段桌面发布版本 `X.Y.Z.N` 在附件文件名、清单和 Release tag 中保留完整版本。Tauri 的 SemVer 主版本为 `X.Y.Z`：macOS 的 `CFBundleVersion` 写 `X.Y.Z.N`；Windows 用 `X.Y.Z` 编译原生应用，仅向 NSIS 打包阶段传 `X.Y.Z+N`，生成数值 `VIProductVersion`（`X.Y.Z.N`）；Linux 的原生包版本仍为 `X.Y.Z`。三段版本的原生版本设置不变。
- 临时轨道的 `+g<sha7>` 标识来源。提交的新旧使用 Git 祖先关系判断。

## 4. 0.5.5.4 发布前的边界

当前状态：历史记录（核实 2026-12-21）。0.5.5.4 收敛期的冻结已结束：其后已发布
`v0.5.5.5`、`v0.5.5.6`、`v0.5.5.7`，nightly 自 2026-12-15 由 `nightly-auto.yml` 自动晋升
（见上文 [Nightly 每日准入与恢复](#nightly-每日准入与恢复)）。下文保留当时的边界作记录。

冻结的候选必须完成 Python/Go/GUI/契约及相关真实 E2E 验证，不能用某个 PR 的绿
替代合并结果。Rust native engine 随候选进入后，五平台 wheel 需要各自可运行的
构建工具链和真实构建记录，不能假设 Tailcat 的交叉编译能力等于 native engine
也支持跨宿主构建；缺平台为 BLOCKED，不能编造 runner label 或省略平台。

UUID P4 寻址和 PAC schema 迁移为单向升级。`daemon upgrade`/自动升级不会在 P4
前自动备份；保留迁移后的数据直接运行旧版本不受支持。解除 internal 冻结之前就须
明确备份、验证过的恢复步骤和升级安排，不能等 stable 发布时才处理。
详见 0.5.5.4 CHANGELOG 的 Upgrade notes、发布检查模板及 ROADMAP 的真实 Lark 义务。

## 5. 操作员验收清单

每次记录版本、源仓完整 SHA、track、workflow run ID、UTC 时间和 PASS/FAIL/BLOCKED。
以下检查均为只读；未测项写 UNKNOWN/BLOCKED，不用 skip 代替结论。

1. 执行 `uv run --no-project --python 3.12 python scripts/ci/check-release-tracks.py <VERSION>`，核对 stable 等于版本 tag，nightly 等于它或领先。
2. 记录 GitHub 与 R2 两份相同的 SHA256SUMS，并确认文件的 SHA-256 等于候选演练绑定中的摘要。用 PyPI 版本 JSON 获取文件下载地址，匿名下载三处共 15 份文件，逐文件名计算并比对五个摘要。把候选与 stage 绑定、各 workflow SHA、run ID/attempt、五行清单及验证结果写入本页发布记录。
3. 分别记录五台原生宿主的 R2 和 PyPI 公网安装结果，核对 `mobe version --json` 的 `packageVersion`。R2 入口应写安装回执。PyPI 入口的 `mobe daemon upgrade` 应提示 `uv tool upgrade mobe`。已精确锁定的工具按上节显式改约束。
4. 记录 `release-desktop.yml` 的 admit 与 publish run、三平台 `package-clients.yml` run/attempt、bundle artifact ID、`release-signing` 审批和预发布 Release；逐项核对版本 Release 上四个安装器、四份 JSON 清单及 `SHA256SUMS` 的名字、大小和摘要。另在真机记录各平台的安装与首次启动验收，以及 macOS DMG 的 Gatekeeper 和 staple 验收；编排成功不代替真机结果。
5. 验收结束后再次核对指针。候选变化或公网文件缺失时重新采样，如实记 FAIL/BLOCKED。

## 0.5.5.5 发布记录

当前为发布准备阶段。正式候选 SHA、Actions run、五个 wheel 摘要与公网验收结果待实测。开发与门禁记录见[阶段记录](release-0.5.5.5-preparation.md)。本版本按负责人决定接受候选 CI 红；发布记录须保留失败检查及其来源，五平台实装和三方一致性仍逐项验收。
