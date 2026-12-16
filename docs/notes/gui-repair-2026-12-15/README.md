# 2026-12-15 双机 GUI 故障记录

[统筹范围](../../design/gui-repair-wip-2026-12-15/README.md) · [实施卡与验收](../../design/gui-repair-wip-2026-12-15/pr-plan.md) · [独立复测、代码位置与复跑命令](controls.md)

## 如何核验

原始记录为 #891 的提交 `c0aeb4d94d7cf839bac61b62a04f1070c3225ab1`。下面按原版文件行号列出操作和回执。G 表示浏览器，D 表示命令或后台核对，前缀是测试端。补测名称见该提交的 `evidence/REPLAY.md`。用以下命令直接从 PR 取原文，不用切换分支。每条原文同时列出相关 PR 和操作来源。

```sh
git fetch origin refs/pull/891/head
report=c0aeb4d94d7cf839bac61b62a04f1070c3225ab1
root=docs/notes/gui-actions-2026-12-15
git show "$report:$root/evidence/RUN.md"
git show "$report:$root/evidence/REPLAY.md"
git show "$report:$root/modules/05-direct.md" | grep -F 'C08.2'
```

12 月 14–15 日以安装包、真实 daemon 和 Chrome 操作。A 为 macOS arm64，B 为另一台 Linux x86_64 主机。两个不同 staging 账号，操作者一人。浏览器都在 Mac 上，B 的页面通过 SSH 本机转发。X、Y 是升级后两台机器的独立空环境，分别绑定 B、A 账号。使用测试中继和测试模型。未验证公网直连、两位真人分别操作或原生客户端。

| 取样 | 提交 | 范围 |
| --- | --- | --- |
| #880 | `51444624b00d06936b0978523941f0a07f29c5ae` | 双机首轮操作 |
| #883 | `0bc1e6767f3dc362701386c2c6845aba41381b65` | 升级、原环境保留、空环境交叉登录及后续只读复核 |
| #899 | `a0e8078d045a29458850ce2dceb10bdb596e18d5` | 本次仓库对照。重跑相关测试和隔离故障样本，未将旧双机点击记成新版验收。 |

下表是 **27 条故障现象与 2 条前置受阻**。独立临时样本、双机原始证据和事后复查的区别见[补测记录](controls.md)。原表另外 10 条的处理见[排除清单](../../design/gui-repair-wip-2026-12-15/README.md#暂不进入修复队列)。

## 通信 · 原问题和回答分开核对

| 原操作 / 卡 | 怎样复现 | 观察和判断 | #891 模块行号与回执节选 |
| --- | --- | --- | --- |
| <a name="op-c07-2"></a>`C07.2` · [GUI17](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui17) | 保持 B 后台在线，停 B 的 Agent。A 留言，确认 B 收件后再启动 Agent。 | B 可查原问和同线程回信。A 重开仍只有自己发的内容。晚启动与整机离线要分开验。 | `05-direct.md:36`<br>ASKEDA、AG02689、AG02798、BD00287 |
| <a name="op-c08-2"></a>`C08.2` · [GUI17](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui17) | A 在新对话选 B 的在线 Agent，升级前后发不同标记。 | A 历史只有三条本人问题（含留言）。B 有对应回信，后续查到三条都过期。 | `05-direct.md:37`<br>RETURNB、FROMHISTA、SESSIONB、AG03152、AG03174、BD00571 |
| <a name="op-c09-2"></a>`C09.2` · [GUI17](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui17) | 反过来由 B 问 A 的在线 Agent，重开原对话。 | B 只看到两条自己的问题。A 两条回信同样过期。两方向均需逐条关联。 | `05-direct.md:38`<br>RETURNA、FROMHISTB、SESSIONA、BG02019、BG02041、BD00571 |
| <a name="op-c01-1"></a>`C01.1` · [GUI18](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui18) | 从同组织成员名册点对方的“发消息”，再绕过 GUI 双向发测试私信。 | A 等 19.7 秒、B 等 53 秒都没有输入框。CLI 两向均报 USER_DELIVERY_TIMEOUT。前端选错对象和后台超时要分开找原因。 | `05-direct.md:34`<br>BG00572、AG01841、BD00483 |

## Agent · 启动、发布和成员间执行

| 原操作 / 卡 | 怎样复现 | 观察和判断 | #891 模块行号与回执节选 |
| --- | --- | --- | --- |
| <a name="op-a13-1"></a>`A13.1` · [GUI19](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui19) | 为同一 Agent 配两个 Pi 成员和模型，保存入口，从通讯录启用，再逐个指定成员启动。 | GUI 的 agent.start 仅带名称，400 INVALID_ARGUMENT。CLI 逐个指定均为 AGENT_NOT_FOUND。两个成员都能查到绑定，见成员解析对照。 | `04-agents.md:45`<br>BG04826、BG04851、BG05677 |
| <a name="op-a02-1"></a>`A02.1` · [GUI20](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui20) | 创建时用默认配置并勾选立即启用。 | 创建成功。agent.start 仅带 name，400 INVALID_ARGUMENT，agent.list 仍离线。要区分参数拼装和没有可用启动配置。 | `04-agents.md:40`<br>BG01013、BG01014、BD00067 |
| <a name="op-a03-2"></a>`A03.2` · [GUI20](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui20) | 创建时增加 Claude Code 成员，选择模型并勾选启动。 | 创建、更新和配置都返回 200，读到两个成员。页面报配置未确认，未观察到 agent.start。先查确认步骤为何失败。 | `04-agents.md:41`<br>AG02121、AG02123、AD00092 |
| <a name="op-a11-1"></a>`A11.1` · [GUI21](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui21) | 首次指定第一个 Pi 为入口，不改其他字段，检查并发布两次。 | 页面均说无改动，未发送更新。旧版本入口仍空。对比从空值到新值时漏掉入口差异。 | `04-agents.md:43`<br>BG04662、BG04679、BG04709 |
| <a name="op-a12-2"></a>`A12.2` · [GUI21](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui21) | 同时改职责和入口，在确认页核对后提交。 | 确认页只列职责，实际写入 cell.entry，新版本能读到。须比对草稿、确认和提交三者。 | `04-agents.md:44`<br>BG04732、BG04734、BD00302 |
| <a name="op-a08-2"></a>`A08.2` · [GUI22](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui22) | 配置第一个成员“完成后交给”第二个成员，保存并启用。 | 规则已保存。真实执行在启动阶段停止。隔离对照中明确的转交结果能送到第二个成员，普通结束不会转交。 | `04-agents.md:46`<br>BG04284、BG04285、BG05677 |
| <a name="op-a09-2"></a>`A09.2` · [GUI22](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui22) | 为同一对成员再配“需要帮助时问”，保存后启用。 | 求助规则与转交规则并存。启动失败，真实模型没有发起求助。隔离对照中明确求助能送达。 | `04-agents.md:47`<br>BG04345、BG04359、BG05677 |

## 身份 · 浏览器批准和本地可用分开核对

| 原操作 / 卡 | 怎样复现 | 观察和判断 | #891 模块行号与回执节选 |
| --- | --- | --- | --- |
| <a name="op-u05-1"></a>`U05.1` · [GUI23](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui23) | 批准设备后一直停留在原 GUI，观察后台切换和状态查询。 | auth.operation.get 或 onboarding.status 短暂 503 DAEMON_UNAVAILABLE，随后原窗口恢复。慢探测能复现该错误，原机慢在哪一步仍需计时。 | `01-identity.md:39`<br>AG01175、BG00127、XD00028 |
| <a name="op-e08-2"></a>`E08.2` · [GUI24](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui24) | 在隔离环境令身份服务不可达，点登录。恢复网络后再点一次。 | 现场两次开始操作报 500，缺验证页面仍提示等待。隔离对照中旧请求 pending，下一次被 OPERATION_IN_PROGRESS 拒绝。 | `08-device.md:42`<br>XG00009、XG00154、XG00446 |

## 组织 · 操作回执和各端显示分开核对

| 原操作 / 卡 | 怎样复现 | 观察和判断 | #891 模块行号与回执节选 |
| --- | --- | --- | --- |
| <a name="op-v06-1"></a>`V06.1` · [GUI25](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui25) | 在空环境登录，等待后台自动加入，停在首设页。 | 页面最后一次 org.list 为零，仍提示加入或创建。整页刷新后两份环境分别出现 1、2 个组织。要核实加入后的重新读取。 | `02-org.md:63`<br>YD00019、YG00490、XG00814 |
| <a name="op-v07-2"></a>`V07.2` · [GUI25](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui25) | 只提交一次创建，关掉弹窗重开，再查组织列表。 | 后台已经建成，原页未确认成功，重开弹窗也找不到。整页刷新后出现。不得靠再次创建解决。 | `02-org.md:61`<br>BG08117、BG08128、BD00425 |
| <a name="op-v08-3"></a>`V08.3` · [GUI25](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui25) | 开启申请、核对，再关闭申请、核对。 | 两次写入都生效，原页两次都没确认。重载才显示真实值。查操作回执与状态读取。 | `02-org.md:62`<br>BD00425、BG08256、BG09390 |
| <a name="op-v13-11"></a>`V13.11` · [GUI25](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui25) | 两台设备同账号。A 关闭申请，Y 进入编辑，点显示地址。 | Y 查询实际已关闭，org.address 也拒绝并报 ORG_REQUESTS_CLOSED。页面继续显示开启。 | `02-org.md:68`<br>REOFF、REYEDIT、REYREAD |
| <a name="op-v13-12"></a>`V13.12` · [GUI25](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui25) | A 开申请，展示地址，在同页关申请。 | 开关已关，约 35 秒后仍显示同一旧地址，离开页面才消失。未证明旧址可用。 | `02-org.md:69`<br>READDR、REOFF、REYREAD |
| <a name="op-o08-1"></a>`O08.1` · [GUI26](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui26) | A 发起邀请，B 入组，A 等待并重选组织。 | 两个后台 orgfs.members 均为 2，B 显示 2，A 仍显示 1。 | `02-org.md:59`<br>BG00511、BG00514、AG01819 |
| <a name="op-o11-11"></a>`O11.11` · [GUI26](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui26) | B 加入子组织约 4 分钟后，A 在概览、成员和邀请之间切换。 | 两个后台均为 2 人，A 只见自己，切换没有新发 orgfs.members。整页刷新后恢复。 | `02-org.md:60`<br>SUBJOIN、SUBTOTALA、SUBREOPENA |
| <a name="op-v13-8"></a>`V13.8` · [GUI26](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui26) | 同账号第二台设备加入成功，在 A 原窗切到设备列表。 | 两端 org.list 都是 2 台，A 未重取列表，仍显示 1 台。 | `02-org.md:67`<br>REJOINEDA、REJOINEDY、REMACHINEY |
| <a name="op-v13-3"></a>`V13.3` · [GUI26](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui26) | 按旧版成员冲突提示刷新组织列表。 | 查询成功，Y 仍看不到 A 的组织。先在 KP-365 修后版本重验。若不再触发，记录已覆盖及版本，不改准入。 | `02-org.md:66`<br>REDENIED、REDENYA、REREFRESH |

## 会话、群、小结和动态

| 原操作 / 卡 | 怎样复现 | 观察和判断 | #891 模块行号与回执节选 |
| --- | --- | --- | --- |
| <a name="op-c04-1"></a>`C04.1` · [GUI27](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui27) | 新建 Agent 后马上打开新对话，再整页重载对照。 | agent.list 可见，通讯录仍在读取，新对话没有该选项，重载后出现。尚需判定目标目录是否也延迟。 | `05-direct.md:35`<br>BD00132、BG01886、BG01947 |
| <a name="op-g11-1"></a>`G11.1` · [GUI28](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui28) | 在测试群用命令移除一名成员，约 10 秒后重开原群面板。 | conversations.get 为 2，重开和稍后仍显示 3。要查是否沿用旧群详情或旧响应覆盖。 | `06-groups.md:43`<br>BD00364、BG07064、BG07130 |
| <a name="op-c13-2"></a>`C13.2` · [GUI29](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui29) | 写小结先不发，切换对话再切回来。 | 正文仍在，模式恢复成普通消息。发生于提交前。 | `05-direct.md:40`<br>BG05811、BG05970、BG05978 |
| <a name="op-c13-3"></a>`C13.3` · [GUI29](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui29) | 同一次切换前选好小结标签，回来核对。 | 标签丢失。需与已发消息历史、整页重载分开验。 | `05-direct.md:41`<br>BG05811、BG05970、BG05978 |
| <a name="op-d13-1"></a>`D13.1` · [GUI30](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui30) | 先编辑第一版为第二版，再发布，最后才新建评论。 | 正文是第二版，新回复的 replyTo.messageId 正确但 excerpt 仍为第一版。新样本重现。 | `07-feed.md:71`<br>BCLIP、QUOTECODE、AG03846、AD00199 |
| <a name="op-d19-4"></a>`D19.4` · [GUI31](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui31) | 旧页给群来源动态写草稿，另一入口下架，再从旧页续写。 | 两次均发进原群且清空草稿。一次 conversations.post 为 200，群历史 11→12。操作者仍是群成员，无越权证据。 | `07-feed.md:73`<br>EXTRAFEED、FEEDMORE |
| <a name="op-d20-1"></a>`D20.1` · [GUI31](../../design/gui-repair-wip-2026-12-15/pr-plan.md#gui31) | 从动态下架，立即回原群，等 45 秒再看。 | 动态列表已空，旧引用失效，原群还显示已发布和查看动态。升级后重开消失。 | `07-feed.md:72`<br>AD00204、AG04222、AG08206 |

## 范围交叉检查

- 原报告 293 项 GUI 操作中 189 项符合、39 项失败、65 项无此入口。另有 2 个后台对照和 9 个未执行项。这里没有扩大或改写原抽样。
- 23 条原判产品错误中，V07.2、V08.3、A03.2 都有成功写入证据，重点核实结果确认。另有 18 条操作异常进入调查，2 条体验取舍排除。
- 7 条原责任未定中，U05.1、E08.2、C01.1、C07.2、C08.2、C09.2 纳入。V13.1 涉及恢复策略，排除。
- 3 条前置受阻中，A08.2、A09.2 等启动修复后按原入口复验。C10.1 跨任务转述不在本次修复范围。
- 余下 6 条为 V13.2、C14.1、D04.7、D07.3、E11.1、L16.1，分别保留已有修复、产品取舍或外部条件。
