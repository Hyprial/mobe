# Mobe 双机 GUI 逐项实测 · 2026 年 12 月 14–15 日

[交互报告](index.html)　[双机实测](evidence/RUN.md)　[补测说明](evidence/REPLAY.md)　[PR 与问题索引](evidence/REFERENCES.md)

**打开方式**　直接在 GitHub 阅读下方的 [10 个模块](#按模块看明细)，点击动作编号跳到对应行。快速使用请从 PR #891 正文下载单文件版，用 Chrome 离线打开。

从仓库打开时保留目录结构。用 Chrome 打开 `index.html`，主表自动读取本地的三份 HTML 附页。点击“保存副本”可生成包含回执和当前选择的独立 HTML。单独下载主表也可筛选 304 项、勾选和保存，但不会显示附页里的详细记录。

| 需要核对的内容 | 可独立打开的附页 |
| --- | --- |
| 898 条现场回执、后台目录、接口及命令参数 | [现场记录与接口](evidence/traffic.html) |
| 补测和版本记录、原始功能项目、PR 与问题 | [补测与版本依据](evidence/checks.html) |
| 74 个原型场景、304 个操作与回执的对应关系 | [设计场景与操作依据](evidence/design.html) |

本次沿用 [#617 的原型对照](../../design/gui-demo-audit-2026-12-11/README.md)，把同一功能拆成进入、提交和接收等可分别核对的操作。12 月 14–15 日共核对 293 项界面操作，其中 189 项对、39 项错、65 项在该入口没有。另列 2 项后台对照和 9 项未执行的操作。

**最重要的差别是能把问题发出去，却收不到同事助手的回信。** 两台机器上都能问自己的助手。在同一组织里，双方能找到对方的 Agent 并提交问题，提问人的历史始终没有对方的回答。回复在对方的发件箱停留 272 分钟后，投递尝试仍为 0。见 [C05.1](modules/05-direct.md#op-c05-1)、[C06.1](modules/05-direct.md#op-c06-1)、[C08.2](modules/05-direct.md#op-c08-2)、[C09.2](modules/05-direct.md#op-c09-2)。

## 到底能做什么

| 目标 | 已经做到了 | 出错或没有 | 点击看回执 |
| --- | --- | --- | --- |
| 入组 | 另一账号通过一次性链接加入，也通过申请和再次查询加入。 | 邀请方的名册要刷新。同账号换机后少了原组织。 | [O05.1](modules/02-org.md#op-o05-1)、[O08.1](modules/02-org.md#op-o08-1)、[V10.1](modules/02-org.md#op-v10-1)、[V13.1](modules/02-org.md#op-v13-1) |
| 同账号换机 | 原机打开组织申请。新机填组织地址，申请后点“再次查询”。两端均核实 1 人、2 台机器。 | 一次性邀请会报成员冲突，按提示刷新仍进不去。关申请后另一台机器还显示已开启。 | [V13.2](modules/02-org.md#op-v13-2)、[V13.3](modules/02-org.md#op-v13-3)、[V13.5](modules/02-org.md#op-v13-5)、[V13.6](modules/02-org.md#op-v13-6)、[V13.7](modules/02-org.md#op-v13-7)、[V13.11](modules/02-org.md#op-v13-11) |
| 子组织 | 所有者创建和单独邀请，普通成员加入后可以从父级点进去。 | 加入 4 分钟后 A 页面仍为 1 人，双方后台为 2 人。整页刷新才显示 2 人。 | [O11.6](modules/02-org.md#op-o11-6)、[O11.9](modules/02-org.md#op-o11-9)、[O11.5](modules/02-org.md#op-o11-5)、[O11.11](modules/02-org.md#op-o11-11)、[O11.12](modules/02-org.md#op-o11-12) |
| 启用和协作 | 能创建 Agent，能存成员、交接和求助连接。配置好的 Claude Code 能启动并回答。 | 只改入口时无法发布。两个 Pi 成员的 Agent 启动报错，没有执行交接或求助。 | [A05.1](modules/04-agents.md#op-a05-1)、[A08.1](modules/04-agents.md#op-a08-1)、[A11.1](modules/04-agents.md#op-a11-1)、[A13.1](modules/04-agents.md#op-a13-1) |
| 建群 | 各自能与自己的 Agent 建群，点名收到答案，也能引用回复。 | 不能把另一账号或其 Agent 加入同一个群。后台也拒绝这些目标。 | [G03.1](modules/06-groups.md#op-g03-1)、[G04.1](modules/06-groups.md#op-g04-1)、[G07.1](modules/06-groups.md#op-g07-1)、[G08.1](modules/06-groups.md#op-g08-1) |
| 小结和动态 | 能发布、点赞、收藏。群来源可评论并回到原群。 | 单聊来源没有评论输入框。已编辑的小结，引用里看到了旧版。 | [D12.1](modules/07-feed.md#op-d12-1)、[D12.2](modules/07-feed.md#op-d12-2)、[D13.1](modules/07-feed.md#op-d13-1)、[D24.2](modules/07-feed.md#op-d24-2) |
| 按来源筛动态 | 单聊标题 → 对象面板 → 这个对话推送到动态的 recap。2 张只剩 1 张，退出后恢复 2 张。 | 群面板没有同一按钮。后台按群 ID 查询已验证，只返回所选群的 1 张。 | [D10.3](modules/07-feed.md#op-d10-3)、[D10.4](modules/07-feed.md#op-d10-4)、[D10.5](modules/07-feed.md#op-d10-5) |
| 组织文件 | 界面能看数量。两机用命令行做过写入、互读、改名、还原和在线升降权。 | 文件页没有正文编辑器，也不能调整权限。 | [F01.1](modules/03-files.md#op-f01-1)、[F03.1](modules/03-files.md#op-f03-1)、[F06.1](modules/03-files.md#op-f06-1)、[F12.1](modules/03-files.md#op-f12-1) |
| 飞书 | 两版各一次群聊和私聊，操作者确认 4 条回复都到了。 | 历史补读 4 次被拒，平台码 230027。主动外发与自动应答分开。 | [L08.1](modules/09-feishu.md#op-l08-1)、[L09.1](modules/09-feishu.md#op-l09-1)、[L14.1](modules/09-feishu.md#op-l14-1)、[L15.1](modules/09-feishu.md#op-l15-1)、[L16.1](modules/09-feishu.md#op-l16-1) |
| 通知 | 动态卡片已读可用。 | 通知列表、未读数、标记已读三个后台方法均不存在。 | [D07.2](modules/07-feed.md#op-d07-2)、[D21.1](modules/07-feed.md#op-d21-1)、[D21.2](modules/07-feed.md#op-d21-2)、[D21.3](modules/07-feed.md#op-d21-3) |

## 一行只判一个目标

**对**表示达成明写的目标，包括正确拦截非法输入。**错**表示操作走不通或给出了错误结果，表内注明停在哪一步。**没有**表示按该行入口和身份没有这项能力，注明界面缺失、按钮只提示、后台方法不存在或目标不受支持。同一故障可以影响多项操作。这里没有按行数估算产品完成率。

| 范围 | 操作数 | 对 | 错 | 没有 |
| --- | --- | --- | --- | --- |
| 双机原测试环境 | 241 | 148 | 37 | 56 |
| 独立临时样本 | 52 | 41 | 2 | 9 |
| 界面合计 | 293 | 189 | 39 | 65 |

界面没有的 65 项中，24 项有实测可办到的后台或命令行路径。界面以外另列 2 项纯后台核查和 9 项没有执行的操作。未执行的项目不计入对错或缺失。

## 错在哪里，缺在哪里

| 判断 | 具体表现 | 操作数 | 直接看操作 |
| --- | --- | --- | --- |
| 错 | 后台已变，页面还没变 | 12 | [O08.1](modules/02-org.md#op-o08-1)、[O11.11](modules/02-org.md#op-o11-11)、[V07.2](modules/02-org.md#op-v07-2)、[V08.3](modules/02-org.md#op-v08-3)、[V06.1](modules/02-org.md#op-v06-1)、[V13.8](modules/02-org.md#op-v13-8)、[V13.11](modules/02-org.md#op-v13-11)、[V13.12](modules/02-org.md#op-v13-12)、[A05.2](modules/04-agents.md#op-a05-2)、[C04.1](modules/05-direct.md#op-c04-1)、[G11.1](modules/06-groups.md#op-g11-1)、[D20.1](modules/07-feed.md#op-d20-1) |
| 错 | 换机、切换或刷新后看不到 | 6 | [V13.1](modules/02-org.md#op-v13-1)、[C13.2](modules/05-direct.md#op-c13-2)、[C13.3](modules/05-direct.md#op-c13-3)、[C14.1](modules/05-direct.md#op-c14-1)、[G02.2](modules/06-groups.md#op-g02-2)、[D07.3](modules/07-feed.md#op-d07-3) |
| 错 | Agent 发布、启动或交接失败 | 6 | [A02.1](modules/04-agents.md#op-a02-1)、[A03.2](modules/04-agents.md#op-a03-2)、[A11.1](modules/04-agents.md#op-a11-1)、[A13.1](modules/04-agents.md#op-a13-1)、[A08.2](modules/04-agents.md#op-a08-2)、[A09.2](modules/04-agents.md#op-a09-2) |
| 错 | 消息没有到达 | 5 | [C01.1](modules/05-direct.md#op-c01-1)、[C07.2](modules/05-direct.md#op-c07-2)、[C08.2](modules/05-direct.md#op-c08-2)、[C09.2](modules/05-direct.md#op-c09-2)、[C10.1](modules/05-direct.md#op-c10-1) |
| 错 | 请求失败或被拒 | 5 | [U05.1](modules/01-identity.md#op-u05-1)、[V13.2](modules/02-org.md#op-v13-2)、[E08.2](modules/08-device.md#op-e08-2)、[E11.1](modules/08-device.md#op-e11-1)、[L16.1](modules/09-feishu.md#op-l16-1) |
| 错 | 显示、提交或关联错误 | 5 | [V13.3](modules/02-org.md#op-v13-3)、[A12.2](modules/04-agents.md#op-a12-2)、[D13.1](modules/07-feed.md#op-d13-1)、[D19.4](modules/07-feed.md#op-d19-4)、[D04.7](modules/07-feed.md#op-d04-7) |
| 没有 | 界面没有，后台能做 | 24 | [O03.2](modules/02-org.md#op-o03-2)、[F01.2](modules/03-files.md#op-f01-2)、[F01.3](modules/03-files.md#op-f01-3)、[F02.1](modules/03-files.md#op-f02-1)、[F03.1](modules/03-files.md#op-f03-1)、[F03.2](modules/03-files.md#op-f03-2)、[F04.1](modules/03-files.md#op-f04-1)、[F05.1](modules/03-files.md#op-f05-1)、[F06.1](modules/03-files.md#op-f06-1)、[F07.1](modules/03-files.md#op-f07-1)、[F08.1](modules/03-files.md#op-f08-1)、[F08.2](modules/03-files.md#op-f08-2)、[F08.3](modules/03-files.md#op-f08-3)、[F09.1](modules/03-files.md#op-f09-1)、[F09.2](modules/03-files.md#op-f09-2)、[F09.3](modules/03-files.md#op-f09-3)、[F10.1](modules/03-files.md#op-f10-1)、[F11.1](modules/03-files.md#op-f11-1)、[F12.1](modules/03-files.md#op-f12-1)、[A06.2](modules/04-agents.md#op-a06-2)、[G10.1](modules/06-groups.md#op-g10-1)、[D10.3](modules/07-feed.md#op-d10-3)、[E06.1](modules/08-device.md#op-e06-1)、[L11.2](modules/09-feishu.md#op-l11-2) |
| 没有 | 方法实调不存在 | 16 | [U08.1](modules/01-identity.md#op-u08-1)、[U09.2](modules/01-identity.md#op-u09-2)、[U10.1](modules/01-identity.md#op-u10-1)、[A15.1](modules/04-agents.md#op-a15-1)、[A15.2](modules/04-agents.md#op-a15-2)、[V17.1](modules/05-direct.md#op-v17-1)、[V17.2](modules/05-direct.md#op-v17-2)、[G13.1](modules/06-groups.md#op-g13-1)、[G14.1](modules/06-groups.md#op-g14-1)、[G14.2](modules/06-groups.md#op-g14-2)、[D21.1](modules/07-feed.md#op-d21-1)、[D21.2](modules/07-feed.md#op-d21-2)、[D21.3](modules/07-feed.md#op-d21-3)、[E02.1](modules/08-device.md#op-e02-1)、[E05.1](modules/08-device.md#op-e05-1)、[S04.1](modules/10-shell.md#op-s04-1) |
| 没有 | 后台也未完成目标 | 8 | [F07.2](modules/03-files.md#op-f07-2)、[C02.1](modules/05-direct.md#op-c02-1)、[C11.1](modules/05-direct.md#op-c11-1)、[G03.1](modules/06-groups.md#op-g03-1)、[G03.2](modules/06-groups.md#op-g03-2)、[G04.1](modules/06-groups.md#op-g04-1)、[G04.2](modules/06-groups.md#op-g04-2)、[D24.2](modules/07-feed.md#op-d24-2) |
| 没有 | 缺入口、步骤或选项 | 17 | [U02.1](modules/01-identity.md#op-u02-1)、[U07.3](modules/01-identity.md#op-u07-3)、[U12.1](modules/01-identity.md#op-u12-1)、[U12.2](modules/01-identity.md#op-u12-2)、[O10.2](modules/02-org.md#op-o10-2)、[O10.3](modules/02-org.md#op-o10-3)、[C12.1](modules/05-direct.md#op-c12-1)、[G12.1](modules/06-groups.md#op-g12-1)、[D02.2](modules/07-feed.md#op-d02-2)、[D04.3](modules/07-feed.md#op-d04-3)、[D17.2](modules/07-feed.md#op-d17-2)、[D18.3](modules/07-feed.md#op-d18-3)、[D18.4](modules/07-feed.md#op-d18-4)、[D19.3](modules/07-feed.md#op-d19-3)、[E07.1](modules/08-device.md#op-e07-1)、[L11.3](modules/09-feishu.md#op-l11-3)、[S05.2](modules/10-shell.md#op-s05-2) |

“界面没有，后台能做”优先记录可用的做法。例如 E06.1 的一步重启方法不存在，但停服务后从 GUI 重开能恢复。分类按动作互斥。目录按方法统计，不能把两个数字直接相加。

## 按模块看明细

| 模块 | 界面操作 | 对 | 错 | 没有 | 未执行 | 关键结果 |
| --- | --- | --- | --- | --- | --- | --- |
| [登录、注册与用户](modules/01-identity.md) | 23 | 15 | 1 | 7 | 1 | 已有账号可以登录。改名、保存头像都没接通。 |
| [组织与成员](modules/02-org.md) | 49 | 35 | 11 | 3 | 0 | 不同账号可以用邀请加入。同账号换机用邀请会报冲突，用组织地址申请能加入。名册需要刷新。 |
| [组织文件与权限](modules/03-files.md) | 20 | 1 | 0 | 19 | 0 | 界面能看数量。文件正文、编辑和权限管理依赖命令行。 |
| [Agent 与 Cell](modules/04-agents.md) | 27 | 16 | 8 | 3 | 0 | 能创建、保存成员和连接。单独改入口不生效，两个 Pi 成员没能启动。 |
| [私聊与跨成员求证](modules/05-direct.md) | 24 | 10 | 9 | 5 | 0 | 自己的助手能回复。跨账号提问已记录，两个方向都没有收到回信。 |
| [群聊与成员管理](modules/06-groups.md) | 29 | 18 | 2 | 9 | 0 | 可以和自己的 Agent 建群。另一账号和对方的 Agent 都加不进来。 |
| [小结、动态与通知](modules/07-feed.md) | 62 | 46 | 5 | 11 | 0 | 能发小结、发布和回群。编辑后发布，评论引用了旧版，单聊来源没有评论输入框。 |
| [设备、代理与模型](modules/08-device.md) | 24 | 18 | 2 | 4 | 3 | 本机诊断和测试 Key 增删可用。个人设备列表、页面重启服务和版本历史都没有开放。 |
| [飞书接入与收发](modules/09-feishu.md) | 23 | 20 | 1 | 2 | 5 | 测试群和私聊，两版共四轮均收到回复。重连历史补读被拒。 |
| [导航、搜索与窄屏](modules/10-shell.md) | 12 | 10 | 0 | 2 | 0 | 能按名称找回对话，不能按正文全文查找。内置助手的发送按钮只有提示。 |

## 哪些操作没有做

已登录的账号和飞书实收无需重复。下面每一行写明还缺什么。不要在聊天里发送口令、授权链接或密钥。

| 编号 | 目标 | 为什么未做 | 继续验证需要什么 |
| --- | --- | --- | --- |
| [U02.2](modules/01-identity.md#op-u02-2) | 在认证站注册全新账号并验证邮箱 | 按本轮约定使用两个已有账号，没有提交新注册。 | 需要可接收验证邮件的新测试身份。已有账号授权无法验证注册。 |
| [E14.2](modules/08-device.md#op-e14-2) | 用真实订阅账号完成授权 | 未将个人订阅接到测试环境。 | 需要专用测试订阅，测试模型 Key 和订阅授权不同。 |
| [E14.3](modules/08-device.md#op-e14-3) | 在外部订阅授权过程中取消 | 没有向真实订阅站发起授权，未点击中途取消。 | 需要可发起授权的专用订阅。 |
| [E14.4](modules/08-device.md#op-e14-4) | 解除一个已授权的订阅 | 测试环境没有可解除的订阅。 | 只验证了测试 Key 删除，未使用个人订阅。 |
| [L02.6](modules/09-feishu.md#op-l02-6) | 让手工登记的已有应用连接真实飞书 | 唯一真实测试应用走的是新建向导。另测的手工登记使用合成数据，只能验证本机保存。 | 需要一份可供单独接入的已有测试应用。正在运行的机器人没有重复登记。 |
| [L11.4](modules/09-feishu.md#op-l11-4) | 没有收到提问时主动推送到飞书测试群 | 此前 4 条是收到提问后回复。没有主动外发。 | 需要单独确认发往专用测试群的 1 条外发。当前无已配置路由。 |
| [L11.5](modules/09-feishu.md#op-l11-5) | 离线时发消息，恢复后核对是否补发 | 没有让在线测试机器人离线，也未投放离线消息。 | 需要一次允许短暂停用的测试窗口。历史补读报错单列。 |
| [L12.2](modules/09-feishu.md#op-l12-2) | 手动同步飞书租户身份 | 未点击涉及租户通讯录的同步操作。 | 需要可限定读取范围的测试租户。仅查看已有记录不涉及批量同步。 |
| [L13.2](modules/09-feishu.md#op-l13-2) | 在真实飞书平台撤销应用授权 | 保留唯一的测试机器人，没有在平台端撤权。 | 需要一个允许撤权的临时应用。 |

## 版本和使用

Mac 与独立 Linux 云主机分别运行自己的安装包和后台。两个浏览器在 Mac 上操作，同一位操作者使用两个不同的 staging 账号。X、Y 是这两个账号交叉登录的空环境。临时样本独立于上述账号。CLI 诊断、外部服务替身和安装包浏览器结果分别记录。

| 关联 PR | 版本 | 范围 | 源码提交 |
| --- | --- | --- | --- |
| [#880](evidence/REFERENCES.md#ref-880) | 0.5.6+g5144462 | 首轮双机实测 | `51444624b00d06936b0978523941f0a07f29c5ae` |
| [#883](evidence/REFERENCES.md#ref-883) | 0.5.6+g0bc1e67 | 升级与空环境交叉登录 | `0bc1e6767f3dc362701386c2c6845aba41381b65` |
| [#884](evidence/REFERENCES.md#ref-884) | 源码测试 | 仅核打包变更 | `d7d34bb8fa397f1e5b1d45f30bca37b7d9bbe175` |
| [#885](evidence/REFERENCES.md#ref-885) | 源码测试 | E2E-034 诊断与回归 | `4978cea6095bd8de54222dbe92b4ce2a37c0f50d` |
| [#887](evidence/REFERENCES.md#ref-887) | 源码与回环发行方对照 | 设备登录轮询限流及组织验收 | `77c7fb2b62a2530f133d4cdc67566de799345550` |
| [#890](evidence/REFERENCES.md#ref-890) | 0.5.6.1 | 独立源码构建与回归 | `3f16a551b4d60e360bfeae2197d542f6c91355c3` |

双机安装只测到 #883。#884、#885、#887、#890 是单独的源码检查或回归。#890 与 #883 的 gui 目录完全相同。详见 [#890 隔离回归](evidence/REPLAY.md#源码回归与实际安装的区别)。每项请看证据中的版本号。有些步骤仅在 #880 执行过。文档分支基点为 #886（`77406c868`），相对 #890 改动了桌面打包及相关测试，未变更 `gui/`。本报告未验收 #886 的安装包。

在交互表按模块或结果筛选。点击操作下的证据查看原始记录。每个操作旁都可独立选“首版必须”或“可以搁置”。选择尽量保存在当前浏览器，换浏览器或移动文件前请按“保存副本”或导出 JSON。表格导出在本机完成，仓库未包含任何人的取舍记录。
