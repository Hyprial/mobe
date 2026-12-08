# 周计划 2026-12-09 – 12-13：mobe 开源版本正式上线

> 范围：本周（12/9 周三 – 12/13 周日）。下周（12/14 起）的工作另行讨论。
> 来源：2026-12-07 白板讨论 → 2026-12-08 草案 → 2026-12-09 研发细化（按仓库 `dev` 实测现状）。
> 泳道时序图：[2026-12-09-oss-launch-swimlane.html](2026-12-09-oss-launch-swimlane.html)（单文件，浏览器直接打开）。
> 标「未知」的是尚未核对、需要负责人确认的状态，不当作完成。

## 1. 目标

**主目标：周五 12/11 mobe 开源版本正式上线。**

「正式上线」的定义：

- GitHub 仓库基本完善；
- 从 `dev` 经 `release-tag.yml` 发布新的 stable 版本（不是从 `main`：`main` 在 `.github/git-flow.json` 中是 historical 角色）。GitHub Release、R2、PyPI 三处安装包字节一致，公网可安装；
- reddit、X 等社媒账号发布上线消息。

三个方面：① 后端全部完善 ② GUI 基本完善 ③ 在开源社区发布。

**附加目标：** 用于协会推广的小程序上线并交付协会使用（交付日 12/17 在下周，本周只排前置工作）。

## 2. 约定

- **Must**：周五上线的硬条件，缺了就不算达成。
- **Best**：尽量完成，完不成不阻塞上线。
- 依赖写作「A → B」：B 要等 A 完成。

## 3. 里程碑

| 时间 | 里程碑 |
|---|---|
| 周三 12/9 晚 | 检查点：组织、核心、登录三块的节点 PR 是否都已开出 |
| 周四 12/10 18:00 | `dev` 冻结，只接受发版所需的修复 |
| 周五 12/11 | 发布新 stable = 正式上线；之后社媒发布 |

## 4. 人员

| 负责人 | 本周角色 |
|---|---|
| allenwoods | 后端（组织、核心与移动端、登录身份、PC 端增强）、GitHub 与版本发布；由多条 agent 开发线执行 |
| jjkysy | user cell、GUI 前端打通后端 |
| ruihuachen-designer | GUI 设计原型检查、用户旅程、宣传素材 |
| gagameow | 打包发布：wheel 脚本、多平台安装包 |
| ShinyRebiye | 社媒账号建立与发布 |
| launchwade | 宣传物料生成、协会推广 |
| zyli-developer | 协会小程序全栈开发 |

## 5. 任务

### ① 后端全部完善

| 级别 | 负责人 | 任务 | 完成标志 | 截止 | 关联 |
|---|---|---|---|---|---|
| Must | allenwoods | 修复「两个节点同时读取组织数据偶尔失败」的测试问题；查清另一个偶发故障的原因 | 修复合入；另一问题有结论 | 周四 | KP-210、KP-218 |
| Must | allenwoods | 组织功能端到端验收：成员加入组织、组织内管理 agent | 在隔离环境实测通过并留证据。「加入组织时身份校验失败」的场景需重跑，**现状未知** | 周四 | staging 025 场景 |
| Must | allenwoods | CI 自动拦截：发现 agent 处理中的阻塞等待 | 节点 PR 从 `intg/org-cell` 合入 `dev`，完整 CI 通过 | 周三 | org-cell L2 |
| Must | allenwoods | 拦截收紧，设为合并前必须通过的检查 | 第二个节点 PR 合入；owner 在仓库设置加必需检查 | 周四 | org-cell L3 |
| Must | allenwoods | 移动端最后一批功能合入（收官） | 节点 PR 从 `intg/core-mobile` 合入 `dev`，完整 CI 通过 | 周三 | W4c-L2 |
| Must | allenwoods | 实测：手机与电脑配对、收发会话 | 真机或模拟器实测通过。Android 已有通过记录；**iOS 未知** | 周四 | — |
| Must | allenwoods | 修复 20 条遗留的 GUI 单元测试失败 | 存量清零，并决定 GUI 单元测试是否进 CI | 周四 | — |
| Must | allenwoods | 两套登录（OIDC）客户端合并为一套 | 节点 PR 合入 | 周三 | ba-identity ④ |
| Must | allenwoods | 邀请链接刷新改由后台服务（daemon）处理 | 合入 | 周四 | ba-identity ⑤ |
| 已完成 | allenwoods | 公网登录实测：注册、登录、登出、再登录 | 已在 `auth.hyprial.ai` 实测通过 | — | — |
| Must | jjkysy | user cell：注册、登录、用户管理的后台与 GUI 页面 | 功能合入 `dev`，在 GUI 上可用 | 周三 | — |
| Must | jjkysy | 确定登录服务（BetterAuth）是否需要部署变更 | 作出决定；部署由 owner 批准 | 周三 | — |
| Must | gagameow | 5 个平台的安装包（wheel）构建与发布 | `wheel-release.yml` 构建 5 个平台并发布到 R2 和 GitHub Release | 周三 | — |
| Must | gagameow | 一键安装脚本在干净机器上验证 | `install.sh` / `install.ps1` 装到新版本。Linux 已通过；**macOS 未知**；Windows 无真机 | 周四 | — |
| Must | gagameow | 从 PyPI 安装的用户能正确看到升级提示 | 有测试；`uv tool install mobe==<新版本>` 冒烟通过。**是否已实现未知**，需对照 `docs/design/release-flow-gap-analysis-2026-12-04.md` 第 4 节核对 | 周四 | D3 |
| Must | gagameow | macOS 安装包（`.app` / `.dmg`）签名、公证 | 在干净 Mac 上能打开运行；签名与公证凭据先确认 | 周五 | — |
| Best | gagameow | Windows exe、Android apk | 首发不带；apk 如周四前就绪，可作为试用附件 | — | — |
| Best | allenwoods | PC 端增强：agent 生命周期管理与故障恢复；修复 agent 启动不稳定 | 合入 `dev` | 周四 | Magpie D4、KP-286 |
| Best | allenwoods | 清理旧的终端会话接口 | 改动大：周四晚仍未合入就放到发版后，不在发版前 24 小时内合入 | 周五 | hc S9 |

### ② GUI 基本完善

| 级别 | 负责人 | 任务 | 完成标志 | 截止 |
|---|---|---|---|---|
| Must | ruihuachen-designer | 检查 #272 中新版 GUI 设计原型 | 检查完成，给出可开工的结论 | 周三上午 |
| Must | jjkysy | 关闭影响主流程的原型差距 | 先列差距清单，再逐条关闭 | 周三 |
| Must | jjkysy（前端）、allenwoods（后端接口） | 前后端打通 | 安装 wheel 后，`mobe gui` 接真实 daemon，主流程（登录、组织、agent、会话）跑通。验收按 `docs/guides/gui-dev-mode.md`，不用 contract-mock 代替 | 周四 |
| Best | jjkysy | 补齐其余原型差距 | 差距清单全部清零 | 周五 |
| Best | ruihuachen-designer | 完善新用户从安装到首次和 agent 对话的体验 | 路径顺畅，并留下截图供宣传素材复用 | 周四 |

### ③ 开源社区发布

| 级别 | 负责人 | 任务 | 完成标志 | 截止 |
|---|---|---|---|---|
| Must | allenwoods | GitHub 完善 | README 安装命令指向新版本；CONTRIBUTING 与 issue 模板过一遍；仓库简介与 topics；清除内部主机名与个人信息等私有残留 | 周四 |
| Must | allenwoods | 定版本号、写更新日志 | `VERSION` 升到新版本号；`CHANGELOG.md` 新段落定稿 | 周四 |
| Must | allenwoods | 发布新 stable | `release-tag.yml` 先 `dry_run` 再正式跑；`wheel-release.yml` 构建 5 个平台；PyPI `target: release`（owner 或 jjkysy 审批）；核对三处字节一致；公网安装冒烟 | 周五 |
| Must | allenwoods | 发布后端到端测试 | 跑一次带 lark-live 的 E2E（E2E-004、011、007）；E2E-004 目前卡住，先解决或写明原因 | 周五 |
| Best | allenwoods | 整理第三方依赖的许可证清单 | 清单入库 | 周五 |
| Must | ShinyRebiye | 开通 reddit、X 账号 | 账号开通 | 周三 |
| Best | ShinyRebiye | 开通 YouTube / B站账号 | 账号开通 | 周四 |
| Must | ruihuachen-designer | 提供宣传素材 | 素材交给 launchwade | 周三 |
| Must | launchwade | 生成宣传物料 | 文案和配图就绪；安装命令与链接以 stable 发布后的实际值为准 | 周四 |
| Best | launchwade | 宣传视频 | 视频就绪 | 周五 |
| Must | ShinyRebiye | 社媒发布上线消息 | stable 发布完成、公网安装冒烟通过之后再发 | 周五 |

### 附加：协会小程序（本周部分）

| 级别 | 负责人 | 任务 | 完成标志 | 截止 |
|---|---|---|---|---|
| Must | launchwade | 与协会对接 | 确认试用对象与交付安排 | 周五 |
| Must | zyli-developer | 小程序核心功能开发 | 核心功能完成 | 周五 |

## 6. 依赖

- **前后端打通（周四）** ← 组织功能的 CI 拦截节点 PR、合并登录客户端、user cell、关闭主流程原型差距；原型差距 ← #272 设计原型检查。GUI 只经 daemon request 一条路径取数据，不另起 mock。
- **发布新 stable（周五）** ← 组织功能端到端验收、移动端主流程实测、一键安装脚本验证、PyPI 升级提示核对、定版本号与更新日志（且各节点 PR 在周四冻结前合入 `dev`、`dev` 检查通过）。
- **社媒发布（周五）** ← 新 stable 已发布并通过公网安装冒烟、reddit / X 账号已开通、宣传物料已生成；宣传物料 ← 宣传素材。
- **合并节奏（owner 12-09 定）：** 各线在自己的 `intg/<线>` 集成分支叠层，本地测试通过即合进集成分支；只有关键节点才合进 `dev` 并跑完整 CI；周四 18:00 后 `dev` 冻结。

## 7. 风险

1. 组织功能端到端验收与移动端实测（iOS）现状未知，二者都直接卡在 stable 发布之前，且截止在周四。
2. GUI 线时间紧：#272 原型检查须在周三上午完成，jjkysy 才有周三下午关闭关键差距，否则周四的前后端打通顺延。
3. jjkysy 周三同时有 user cell、原型差距、登录服务部署决定三项 Must；公网登录实测已由 allenwoods 完成以减轻负荷。

## 8. 不在本周范围（下周再议）

- 协会小程序：uni-app 多端打包、接入 Slack / Telegram、协会场景跑通、12/17 交付。
- 云托管自助服务（仓库内暂无对应开发线）。
- 终端会话后端剩余的 tmux 测试迁移。
