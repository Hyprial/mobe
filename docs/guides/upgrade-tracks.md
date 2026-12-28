# mobe 三通道升级轨道

发布规则唯一事实源：[发布规则](release-rules.md)（Allen 2026-10-28，0.5.5.2 起执行）。
本文保留客户端行为与历史；历史裁定不覆盖最新发布规则。

## 历史：2026-10-26 发版裁定（当时取代手工 stable / main-pointer 规则）

Allen 原话：

> 发版逻辑有问题，我们此前规定是这样的，每当版本号有变动，比如说此次从 0.5.5 发展到 0.5.5.1，那么这个版本号变动是要推送到 Stable 这个 track 的。
> Internal track 永远都不变动版本号，它仅仅是跟随这个 Dev 的 Head ，dev 上最新是什么版本，它就是什么版本。
> 然后 Nightly 理论上是每天晚上要跑一次 E2E，E2E 通过之后，那么就更新版本。如果说目前这个 E2E 的测试还没有办法每次都通过，那么就一直跟随 Stable 版本就可以了。
> 请根据这个逻辑修改 release CI，Stable 和 nightly 落后的版本手动推送，0.5.5.1 发布要检测是否更新到了 stable track 和 nightly track

2026-10-26 人工补齐记录（研发负责人提供，非本改动的实测）：此前 stable
停在 `3c79d6163`（0.5.0，10-05），nightly 停在 `bbe80d440`（0.4.6，09-30）。
旧 SOP 第 4 步依赖人工，0.5.1–0.5.5 未推进 stable；nightly 未再获得同 SHA
双绿。研发负责人已将两轨移到 `v0.5.5`（`5dc2d1c95`）。internal 不变。
本改动不执行生产补推；0.5.5.1 的实际发布与公网同步仍须另验。

## 2026-12-10 脚本安装与自动升级（owner 裁定，0.5.5.7 起）

普通用户唯一的安装方式是安装脚本：

```sh
curl -fsSL https://dl.hyprial.com/install.sh | sh          # macOS / Linux
MOBE_TRACK=nightly sh -c "$(curl -fsSL https://dl.hyprial.com/install.sh)"
```

Windows 用 `install.ps1`。轨道在安装时用 `MOBE_TRACK=stable|nightly|internal`
选择（缺省 `stable`），之后的升级沿用该轨道。pip/uv 包索引安装、git 安装和本地
checkout/wheel 安装都是开发者安装，不承诺自动升级。

已安装 0.5.5.6 的机器仍运行旧升级逻辑。0.5.5.7 发布后，按原轨道重跑一次安装脚本；
从 0.5.5.7 升到 0.5.6 才是首次正式版本间的自动升级验收。

### 升级源

- 升级读安装脚本读的同一份清单：`<base>/wheel/<track>/SHA256SUMS`，`<base>` 缺省
  `https://dl.hyprial.com`，`MOBE_DL_BASE` 覆盖（只供隔离测试）。不再读 GitHub tag，
  也不再有 `--tag`、`--source`、`--ref`、`lsRemoteTimeoutSeconds` 和依赖锁回执。
- 升级器下载清单和 wheel 时，每次重定向都须保持起点的协议、主机和有效端口。跨源或 HTTPS 降级会终止升级。公开渠道依靠 HTTPS 获取同源清单，再用清单摘要校验 wheel。发布者签名验证由 #497 跟踪。
- 选 wheel 的规则与 `install.sh` / `install.ps1` 逐条相同：两列、64 位十六进制摘要、
  可选前导 `*`、安全的 `mobe-…-(py3-none|cp312-abi3)-<平台>.whl` 文件名，本平台恰好
  一行。`tests/shell/updates/general/channel/test_installer_parity.py` 直接读两个脚本
  的字节做对照，脚本改了而升级没跟上就会变红。
- 下载后先核对 SHA-256，不符即删除、什么也不装；通过后用安装脚本找到的那个 uv
  （先 `PATH`，再 `${UV_INSTALL_DIR:-~/.local/bin}`）在独立工具目录执行 `uv tool install --force`。
  新入口必须通过 `mobe version --json` 自检且版本与目标一致，之后才切换正式目录。
  安装失败、超时或中断时旧入口仍可用。切换后再次自检，若失败或无法写入安装回执则回滚。
  旧版本升级失败后命令已丢失时，见 [KP-467](../reference/known-problems.md#kp-467-脚本安装升级失败后-mobe-命令消失)。
  找不到 uv 报 `UPGRADE_UV_NOT_FOUND`，不猜别的位置。装完读回的版本与清单不符报
  `UPGRADE_VERSION_MISMATCH`，不重启。

### 安装种类

`mobe version --json` 与 `mobe daemon upgrade status --json` 的 `installKind`：

| 值 | 判定 | 升级 |
| --- | --- | --- |
| `script` | PEP 610 记录为 `file://…/*.whl` 归档，文件名与版本等于安装回执，归档记录含 SHA-256 时也须与回执一致 | 手动与自动升级都可用 |
| `developer-index` | 包索引安装（没有 `direct_url.json`） | 跳过，提示 `uv tool upgrade mobe` |
| `developer-vcs` | `git+…` 安装 | 跳过，提示从源码重装 |
| `developer-local` | checkout、editable、`git+file`、手装的本地 wheel、回执对不上的 wheel | 跳过，提示自行升级 |

开发者安装的 `mobe daemon upgrade` 返回 `ok:true, skipped:true` 与 `skipReason`，
退出码 0，不是错误。

### 轨道的唯一事实源

- 轨道存在安装回执 `$XDG_CONFIG_HOME/mobe/install.json`（缺省
  `~/.config/mobe/install.json`，Windows 同样由 `install.ps1` 写在
  `$HOME/.config/mobe/`）。轨道属于安装（每个用户一个 uv tool 环境），不属于某个
  mobe home；`settings.json` 里旧的 `updateTrack` 不再被读取。
- 每次升级成功后按安装脚本的 schema 原子重写整份回执。
- 换轨：`mobe config set updateTrack stable|nightly|internal`，只改回执里的轨道，
  下一次升级生效。开发者安装没有回执，命令返回 `INVALID_CONFIGURATION`。
- 查看：`mobe config get updateTrack`（或 `mobe config get` 列出全部设置），home 未建时也能读回执里的轨道。
- 换到版本更低的轨道（如 nightly → stable）不会自动降级：清单 wheel 的公开版本
  低于已装版本时，手动与自动升级都返回 `declinedDowngrade` 并跳过；确需回退用
  `mobe daemon upgrade --allow-downgrade`。

### 是否有新版本

安装回执的 wheel 摘要与清单一致，或已装版本与清单版本完全相同（包括 `+g<sha>`）时，
默认跳过下载和安装。完整版本相同但摘要变化时仍保留原回执，需要主动重装可用
`mobe daemon upgrade --force`。实际安装始终核对清单中的 SHA-256。

其余情况只用公开版本 `X.Y.Z.N` 判断是否降级。公开版本相同、本地构建标识不同的
nightly 仍可升级，不比较本地段的大小。

### 自动升级

在 GUI 点击用户头像，打开「设置 → 应用设置 → 更新」。
脚本安装可以在「自动更新」中选择更新轨道或切换自动升级。每次只保存一项。
设备页的「服务更新与迁移记录」提供调度状态、版本和迁移记录。
轨道由同一安装的所有配置目录共享，下一次升级时使用。开关仅影响当前配置目录。
如果提示保存结果未知，先点「刷新」核对当前值。开发者安装请按原安装方式手动更新。

- `settings.json` 的 `autoUpgrade`：脚本安装未显式设置时缺省**开**；
  `mobe config set autoUpgrade false` 关闭。开发者安装恒为关，修改开关返回 `INVALID_CONFIGURATION`。
  安装脚本不写 mobe home。settings.json 读不出时按关处理。
- daemon 调度器每日 03:17 / 15:17（本地时间）起子进程安装新 wheel，安装时不重启，
  写下 pending restart；随后读 `top.snapshot`，没有 agent 处于打开的 turn
  （`openTurnStartedAtMs`）且没有排队消息（`pendingCount`）时，起一个脱离会话的
  `mobe daemon upgrade apply` 重启 daemon；忙或读不到就保留 pending，留到下一次
  成功完成的调度再判断（自动升级被关闭或该次运行失败时不重试重启，可手动
  `mobe daemon upgrade apply`）。交互式会话在 `top` 里没有 turn 字段，见 KP 登记的缺口。
- 定时升级遇到 `UPGRADE_CHECK_FAILED`、`UPGRADE_FAILED` 或 `UPGRADE_INTERRUPTED` 时，
  首次失败后约 15 分钟补试一次，仍失败则在首次失败后约 1 小时再补试一次。
  daemon 重启会恢复补试进度。关闭自动升级或进入下一次定时窗口会取消尚未开始的补试。
  `autoupdate.status` 的 `retryAt` 给出补试时间，`nextRunAt` 给出下一次运行时间。
  上次失败时，`mobe doctor` 的 `auto-upgrade` 检查显示失败时间、原因、补试时间和手动升级命令。
- 手动 `mobe daemon upgrade` 走同一条通道，装完立即重启，不受 `autoUpgrade` 约束；
  `--no-restart` 只安装，之后可运行 `mobe daemon restart` 切到新版本。
- `mobe daemon upgrade status --json` 给出 `installKind`、`track`、`currentVersion`、
  `availableVersion`（脚本安装另有 `availableDecision`、`availableWheel` 或
  `availableError`）、`autoUpgradeEnabled` 与 pending restart 状态，供 GUI 读取。
- 新 daemon 发布运行记录时自行核对 pending 的目标版本（含 `+` 后的构建标识）与旧进程身份。确认是新一代且版本完全匹配，才清除 pending 并结算对应的定时升级记录；不用等待下一次调度或手工执行 apply。
- 没有服务管理器时，wheel 可以安装，但 daemon 不会自动切到新版（KP-429）。
  此时 `lastRun.wheelInstalled` 为 `true`，`lastRun.upgraded` 为 `false`，状态给出
  `restartRequired: true` 和 `restartHint: "mobe daemon restart"`。若该命令也因缺少
  管理器而失败，请在空闲时手动执行 `mobe daemon stop`、`mobe daemon start`，
  再核对 daemon 自报版本；仅凭 CLI 版本不能判定升级完成。

### 下载代理与超时

daemon 启动升级任务时读取当前 home 的代理设置，用解析出的 `MOBE_PROXY`
下载清单、wheel 和依赖。下载固定版本的终端辅助程序时也会读取该设置。
修改设置后，下一个任务使用新配置。代理连接失败时，任务会报错，不会改用直连。
单独执行 `mobe daemon upgrade` 时，下载使用当前终端的代理环境。

下载 wheel 及 uv 下载依赖时，默认连续 30 秒没有收到数据即超时。
`UV_HTTP_TIMEOUT` 可覆盖 uv 的读取时限，最高 899 秒。uv 安装步骤的总时限是 900 秒。

### 被取代的规则

2026-09-27 的“持久源固定为 GitHub 仓库、按 commit 导出 `uv.lock` 再
`--constraints` 安装、临时 Git 测试源、`dependencyLock` 回执”，
以及 PR-C 的“`settings.json` `updateTrack` 解析同名 git tag、`--tag` 逃生门、
`autoUpgrade` 缺省关、本地安装源报 `UPGRADE_LOCAL_SOURCE`”，均由上文取代。
三个可移动 tag 仍由发布链维护，用于决定哪个构建进入哪条轨道的清单；客户端不再读它们。

## ⛔ 三条硬规矩(本轮实证得出,违反会摧毁体系地基)

### 规矩 1 —— 晋升判定只能比 commit,绝不能比版本串

任何"这台机器要不要更新 / 这条轨要不要前进"的判定,**只允许拿
「上次记录的 commit」和「tag 当前指向的 commit」比对**。

⚠️ **拿版本串比大小会给出无意义的答案**,实证:

```
0.4.2.dev7  <  0.4.2  <  0.4.2+gd09e912  <  0.4.2.post1  <  0.4.3.dev1
```

- 带 local 段的**恒排在纯版本之后** ⇒ 每个打了戳的 wheel 都"比正式版新";
- **两个不同 commit 的 wheel 之间按 hash 字典序**:`+gzzzzzzz > +gaaaaaaa`,
  而它们的**时间先后毫无关系**。

### 规矩 2 —— `+g<hash>` 只用来钉 commit,不用来判新旧

`pyproject.toml` 永远是手工声明的 `X.Y.Z`;`+g<short7>` **只存在于构建产物**,
作用是"这个 wheel 出自哪个 commit",**不承载任何顺序语义**。

⚠️ `0.4.2.<hash>` 这种写法**在 PEP 440 里非法**(实测 `InvalidVersion`)。

点号后只能跟 PEP 440 认识的**预/后发布段**(`aN` / `bN` / `rcN` / `postN` / `devN`),
**且它们之间有顺序约束** —— 实测:

```
0.4.2.post1.dev1   合法        0.4.2.dev1.post1   非法
0.4.2.rc1.dev1     合法        0.4.2.abc123       非法
```

⇒ **任意 hash 一律必须用 `+`(local segment),不存在任何用点号的合法写法。**

### 规矩 3 —— registry 拒收重复版本是**防覆盖特性**,不是故障

registry 拒收**内容不同**的同名版本文件。同一版本、**字节相同**的重复发布
(同 tag 重跑,或 stable floor 让 nightly==stable SHA)由 `uv publish --check-url`
幂等跳过;sha256 不一致时发布步**响亮失败**。那是设计,不是 bug。

```
✅ 正确处置:sha256 不一致时,查明构建为何不可复现;要发新内容就让 tag 钉一个新 SHA。
⛔ 绝不:删除已发布的正式版本再重传。
```

**为什么这条要写在这里而不是留给常识** —— 因为"删了重传"是**遇到 duplicate
拒绝时最顺手的动作**,而它摧毁的是「**版本 ↔ commit 一一对应**」这个整个三轨
体系赖以成立的地基:一旦同一个版本号先后对应过两个 commit,
上面规矩 1 和 2 的所有推理同时失效。

⚠️ **即使在允许删除的地方(仅 `0.0.x` 实验命名空间),方法也只有一个**:
`tea api --method DELETE`(它会正确转义 `+`)。**curl 手拼 `+` 或 `%2B` 均 404**
——不要在实验空间练出错误的肌肉记忆再带到正式版上。

> **出处**:这一条来自 PR #212 作者(`pkg-forge`)的 registry spike 记录,
> **未经独立复核**(复核需要真的删除一个已发布的包)。其余各条均已独立实测。

---

## 发版 SOP(stable 轨)

先完成 [发布检查模板](release-checklist-template.md)，再按
[发布规则的完整链路与三方验收清单](release-rules.md#2-完整发布链)执行。
从 0.5.5.2 起不再手工在 dev 头上打正式 tag；规则与例外只在该文档定义。

## 机队 track 策略(ops 决策项,Allen 裁定)

- 默认建议:全员 `stable`;追随每日验证的机器设 `nightly`;仅 mobe 开发机
  设 `internal`（跟随 dev，可能未过 E2E）。
- 设置方式:安装时 `MOBE_TRACK=<track>`,或之后 `mobe config set updateTrack <track>`
  (写安装回执)。下一次调度(最迟 12h)或手动 `mobe daemon upgrade` 生效。
- **切换语义**:换到版本更低的轨道不自动降级,见上文「轨道的唯一事实源」。

## Bootstrap(三 tag 初始化,一次性)

- `internal`：由 `internal-track.yml` 经 `scripts/ci/internal_track.py` 在 dev push gate 全绿后自动快进；对应的 wheel 由 `track-release.yml` 每日一次随五端自动发布，Release 名称随之设为 `internal @ <构建 SHA 前 8 位>`。手工发布与 mover 赛跑的处置见 [KP-256](../reference/known-problems.md#kp-256-track-推进缺自动化internal-与-nightly-只能手工推进)。
- `stable`：首次正式 v* 发布时自动建立（见 [发布规则](release-rules.md)）。
- `nightly`：正式发布时由 stable 保底自动建立；也可由双闸同绿晋升建立。[每日自动晋升](release-rules.md#nightly-每日准入与恢复)由 `nightly-auto.yml` 为 dev 新候选收集证据。nightly-full、覆盖候选的最新 dev push gate 成败裁决、E2E-004、macOS isolated E2E 四项全 PASS 后由 `release-nightly-promote.yml` 推进标签并发布 wheel。缺证则停止。
  不需要等待首次双绿才能跟随已发布 stable。

## 历史记录：缺省翻转（三 tag 就位后的收尾小 PR，已被 2026-12-10 规则取代）

过渡态(PR-C 合入时):**缺省 = 旧"最高版本 tag"行为,逐字节等价**,
现网 autoupdate 零变化。三个 tag 全部建立后,由一个小 PR 把缺省翻为
`stable`(`read_update_track` 缺省返回 `"stable"` + 测试翻转):

- 翻转日仍在 legacy 语义的机器:若已装版本领先于 stable(如
  `0.4.2.devN`),解析 stable commit ≠ 已装 commit → 重装 stable 指向的
  commit。同「切换语义」,这是治理意图:**未 opt-in 的机器锚定正式发
  版**。
- 不希望被锚定的机器必须在翻转前显式设 `nightly` 或 `dev` —— 翻转 PR
  的发布说明必须带这条行动号召,并给出一个完整 timer 周期(12h)的
  预告窗口。
