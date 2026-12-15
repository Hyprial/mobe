# 06　群聊与成员管理

[总目录](../README.md)　[交互表](../index.html)　[双机操作](../evidence/RUN.md)　[补测方法](../evidence/REPLAY.md)

可以和自己的 Agent 建群。另一账号和对方的 Agent 都加不进来。

| 范围 | 操作数 | 对 | 错 | 没有 |
| --- | --- | --- | --- | --- |
| 界面合计 | 29 | 18 | 2 | 9 |
| 双机原环境 | 25 | 14 | 2 | 9 |
| 临时样本 | 4 | 4 | 0 | 0 |

下载 [交互表](../index.html) 并在浏览器中按操作编号搜索，点“查看证据”可看当次回执。AG、BG、XG、YG 为浏览器记录，AD、BD、XD、YD 为命令行、日志或独立后台查询。全大写的补测编号及来源见 [补测说明](../evidence/REPLAY.md)。同一组回执可能涉及多个动作。

## 能做

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-g01-1"></a>`G01.1` | 对 · 没有候选成员时阻止提交空群 | A、B 刚入组还没建本机 Agent 时都无候选，创建按钮禁用。换机后的 Y 也如此。 | 没有创建空群。建好本机 Agent 后才有可选成员。 | 双机测试环境<br>GEMPTY<br>AD00053、BD00030、BG00808、AG02007、AG03442、BG02147 | [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g02-1"></a>`G02.1` | 对 · 从建群页打开组织设置 | B 和新环境 Y 均能进入组织设置。 | 可见成员、机器、文件、邀请等页签。 | 双机测试环境<br>GTOSET<br>BG00827、BG00847 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g02-3"></a>`G02.3` | 对 · 手动重开建群表单找回草稿 | B 在同一窗口手动再开，刚才填过的内容还在。 | 没有向后台提交群或消息。 | 双机测试环境<br>BG00827、BG00847 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g05-1"></a>`G05.1` | 对 · 创建本人和自己 Agent 的群 | A、B 各自选自己的 Agent 创建，群和加入记录均可见。 | conversations.create 200。群摘要分别为 4c271923f0cc 和 581f8dc8fb5a，各 1 人、1 个 Agent。 | 双机测试环境<br>GROUPLAB<br>AG03444、BG02149、AG03446、BG02151、AD00185、BD00173 | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g05-2"></a>`G05.2` | 对 · 升级后再打开原群 | A 看见第二版与评论，B 看见原回复及发布记录。 | 两端 conversations.history 分别读到 8 条，各自对应原群。 | 双机测试环境<br>GROUPLAB<br>AG03444、BG02149、AG03446、BG02151、AD00185、BD00173、BG07874、BG07879、AG08203、AG08206、AD00381、BD00445 | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#791](../evidence/REFERENCES.md#ref-791) [#830](../evidence/REFERENCES.md#ref-830) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g06-1"></a>`G06.1` | 对 · 发普通群消息并回读 | A 发送 GA14plain，能在自己群里找回。 | conversations.post 200，普通消息的 ID 与后续提及的消息不同。 | 双机测试环境<br>GROUPLAB<br>AG03477、AD00182、AD00304 | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g07-1"></a>`G07.1` | 对 · 在群中 @ 本机 Agent 让它回答 | 两端各在自己的群点名，问 326+225，分别收到“群A 551”和“群B 551”。 | 两次 conversations.post 200。历史中分别命中 GA14ping 和 GB14ping 及对应回复。 | 双机测试环境<br>BG02227、AG03524、BG02229、AG03526、AD00182、BG02283、AG03581、BD00166 | [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#791](../evidence/REFERENCES.md#ref-791) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g08-1"></a>`G08.1` | 对 · 引用指定群消息回复 | B 引用群里的回答，发送 REV14B 后重进，仍有引文。 | conversations.post 200。新消息 2f5bf7f36bae 的 replyTo 指向 c302a61f8707，作者和摘录匹配。 | 双机测试环境<br>BG06957、BG06962、BG06964、BD00356、BG07038、BG07039、BG07130 | [#455](../evidence/REFERENCES.md#ref-455) [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#830](../evidence/REFERENCES.md#ref-830) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g08-2"></a>`G08.2` | 对 · 点引用定位原群消息 | B 重进群后点引文，原消息高亮。 | 引用目标与历史中的 replyTo.messageId 一致。 | 双机测试环境<br>BG06957、BG06962、BG06964、BD00356、BG07038、BG07039、BG07130 | [#455](../evidence/REFERENCES.md#ref-455) [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#830](../evidence/REFERENCES.md#ref-830) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g09-1"></a>`G09.1` | 对 · 给已有群添加第二个自己的 Agent | B 勾选已改名的 Agent，点添加，群从 2 位到 3 位。 | conversations.members.add 200，get 查到新增成员 bf5c7bc8d359。 | 双机测试环境<br>GROUPLAB<br>BG02349、BG06591、BG06593、BG06594、BG06597、BD00349 | [#455](../evidence/REFERENCES.md#ref-455) [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g11-2"></a>`G11.2` | 对 · 整页重载后核对群成员与旧引用 | 刷新后人数为 2，之前的引用仍能打开。 | 与查询到的 2 位成员一致。 | 双机测试环境<br>BD00364、BG07064、BG07069、BG07100、BG07130 | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g15-1"></a>`G15.1` | 对 · 授予群内 Agent 发布权 | B 打开群成员的发布开关。 | conversations.members.publish.set 200，重新 get 读到 canPublish 为 true。 | 双机测试环境<br>BG02414、BG02415、BG02417、BD00173 | [#824](../evidence/REFERENCES.md#ref-824) [#830](../evidence/REFERENCES.md#ref-830) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g16-1"></a>`G16.1` | 对 · 收回群内 Agent 发布权 | B 关闭同一开关。 | publish.set 200，再读 canPublish 为 false。 | 双机测试环境<br>BG02478、BG02483、BG02484、BG02487、BD00176、BG02540、BD00179 | [#824](../evidence/REFERENCES.md#ref-824) [#830](../evidence/REFERENCES.md#ref-830) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g16-2"></a>`G16.2` | 对 · 收回权限时保留已有动态 | 关掉授权后，群主此前发布的 Agent 小结仍在。 | feed.blocks.list 仍有一条，作者是 Agent，发布者为群主。 | 双机测试环境<br>BG02478、BG02483、BG02484、BG02487、BD00176、BG02540、BD00179 | [#824](../evidence/REFERENCES.md#ref-824) [#830](../evidence/REFERENCES.md#ref-830) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g05-3"></a>`G05.3` | 对 · 用键盘操作建群页 | 在独立测试浏览器通过键盘操作建群页完成验收。 | 使用临时成员和真实 daemon。 | 独立临时样本<br>GROUPLAB | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g05-4"></a>`G05.4` | 对 · 建群回执丢失后重试不产生第二个群 | 故意丢弃第一次建群的响应，按同一次操作恢复。 | 两次创建请求的 idempotencyKey 相同，指向同一群。 | 独立临时样本<br>GROUPLAB | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g06-2"></a>`G06.2` | 对 · 群消息回执丢失时避免自动重发 | 隔离样本丢弃一次 conversations.post 响应，未触发自动重发。 | 真实发送已执行，按原消息查回。 | 独立临时样本<br>GROUPLAB | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g09-2"></a>`G09.2` | 对 · 拒绝加入已不存在的本机 Agent | 在临时样本添加已失效候选，后台明确拒绝。 | 真实 conversations.members.add 返回 AGENT_NOT_FOUND。 | 独立临时样本<br>GROUPLAB | [#455](../evidence/REFERENCES.md#ref-455) [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#883](../evidence/REFERENCES.md#ref-883) |

## 操作失败或返回错误结果

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-g02-2"></a>`G02.2` | 错 · 从组织设置返回刚才的建群表单 | 点返回后只看到新建入口，没有回原表单。 | Y 实测表单数量从 1 变为 0，未提交建群。 | 双机测试环境<br>GEMPTY、GTOSET、GBACK<br>BG00827、BG00847 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g11-1"></a>`G11.1` | 错 · 重开群面板读取最新成员数 | 命令移除成员约 10 秒后再次打开，页面还是 3 位，稍后仍是 3 位。 | 此时 conversations.get 已是 2 位。 | 双机测试环境<br>BD00364、BG07064、BG07069、BG07100、BG07130 | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) |

## 该入口没有这项功能

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-g03-1"></a>`G03.1` | 没有 · 让两个不同用户共同建一个群 | 即使已在同一组织，建群列表也没有对方用户。 | 后台不接受。按两个方向分别向 conversations.create 提交另一位用户的规范地址，都是 UNSUPPORTED_TARGET。 | 双机测试环境<br>BD00053、BD00052、AD00077、AD00078、AG03442、BG02147、BG07163、AD00424、AD00423、BD00492、BD00491 | [#455](../evidence/REFERENCES.md#ref-455) [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#864](../evidence/REFERENCES.md#ref-864) [#700](../evidence/REFERENCES.md#ref-700) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g03-2"></a>`G03.2` | 没有 · 给已有群加另一位用户 | B 在本人管理的群里找不到 A。 | 以管理员身份直接调 conversations.members.add 也被拒绝，不能靠 CLI 绕过。 | 双机测试环境<br>AG03442、BG02147、BG07163、BD00379、BD00378 | [#455](../evidence/REFERENCES.md#ref-455) [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#864](../evidence/REFERENCES.md#ref-864) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g04-1"></a>`G04.1` | 没有 · 建群时选择另一位用户的 Agent | A 在候选中搜 B 的助手没有结果，能单聊搜索到不等于能建群。 | 后台不接受。两方向用 targets 原地址调 conversations.create，均 UNSUPPORTED_TARGET。 | 双机测试环境<br>AD00176、AD00175、AG03345、BD00160、BD00159、AG03442、BG02147、BG07163、BD00382、AD00427、AD00426、BD00495、BD00494 | [#455](../evidence/REFERENCES.md#ref-455) [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#864](../evidence/REFERENCES.md#ref-864) [#700](../evidence/REFERENCES.md#ref-700) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g04-2"></a>`G04.2` | 没有 · 给已有群加另一位用户的 Agent | B 在本群添加成员时搜 A 的助手，没匹配，按钮禁用。 | 管理员直接调用 conversations.members.add 返回 UNSUPPORTED_TARGET。 | 双机测试环境<br>AG03345、BG07163、BD00377、BD00376、BD00382 | [#455](../evidence/REFERENCES.md#ref-455) [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#864](../evidence/REFERENCES.md#ref-864) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g10-1"></a>`G10.1` | 没有 · 群管理员移除一个现有成员 | 群面板和成员详情只有发布许可、编辑 Agent 等操作，没有移除。 | CLI 能。mobe message group members remove &lt;群 ID&gt; &lt;成员 ID&gt; --json 后群从 3 位变 2 位，被移除的 Agent 仍存在。 | 双机测试环境<br>BG06708、BG06858、BD00359、BD00360、BD00361、BD00364 | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g12-1"></a>`G12.1` | 没有 · 审批入群申请 | 点“审批入群申请”只弹暂不可用。 | CLI 能增删成员，没有查到对等的审批命令。组织申请属于另一项。 | 双机测试环境<br>CLIHELP<br>BG06195、BG06200 | [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-g13-1"></a>`G13.1` | 没有 · 修改群名称 | 填写后提示暂不可用，群名没变。 | 无修改请求。直接调用 conversations.title.set 返回 METHOD_NOT_FOUND。 | 双机测试环境<br>UNAVAILABLE<br>AD00124、BD00098、BG02985、BD00186、AD00404、BD00472 | [#557](../evidence/REFERENCES.md#ref-557) [#609](../evidence/REFERENCES.md#ref-609) [#608](../evidence/REFERENCES.md#ref-608) [#834](../evidence/REFERENCES.md#ref-834) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g14-1"></a>`G14.1` | 没有 · 保存新群头像 | 能进入编辑，提交时只给出不可用提示。 | avatar.set 未开放。 | 双机测试环境<br>UNAVAILABLE<br>AD00116、AD00117、AD00118、AD00119、AD00120、AD00121、BD00090、BD00091、BD00092、BD00093、BD00094、BD00095、BD00107、BG02839、BG02859、BG02910、AD00396、AD00397、AD00398、AD00399、AD00400、AD00401、BD00464、BD00465、BD00466、BD00467、BD00468、BD00469 | [#569](../evidence/REFERENCES.md#ref-569) [#609](../evidence/REFERENCES.md#ref-609) [#608](../evidence/REFERENCES.md#ref-608) [#834](../evidence/REFERENCES.md#ref-834) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-g14-2"></a>`G14.2` | 没有 · 上传图片作为群头像 | 点上传没有发出头像请求。 | 头像读取和分片上传接口未开放。 | 双机测试环境<br>UNAVAILABLE<br>AD00116、AD00117、AD00118、AD00119、AD00120、AD00121、BD00090、BD00091、BD00092、BD00093、BD00094、BD00095、BD00107、BG02839、BG02859、BG02910、AD00396、AD00397、AD00398、AD00399、AD00400、AD00401、BD00464、BD00465、BD00466、BD00467、BD00468、BD00469 | [#569](../evidence/REFERENCES.md#ref-569) [#609](../evidence/REFERENCES.md#ref-609) [#608](../evidence/REFERENCES.md#ref-608) [#834](../evidence/REFERENCES.md#ref-834) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |

## 设计来源和原编号

[该模块的原型对照](../../../../docs/design/gui-demo-audit-2026-12-11/interaction.md)　[原型](../../../../docs/design/gui-v4-handoff-2026-12-05/prototype/mobe-prototype-v4.html)　[交互裁定](../../../../docs/design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md)。下表保留原来组合在一起的操作目标，分解后的判断见上表。

| 原编号 | 原目标或验收问题 | 当前明细 |
| --- | --- | --- |
| G01 从零创建群聊的前置条件 | 新用户先判断能邀请谁，缺少成员时有下一步。 | [G01.1](#op-g01-1) |
| G02 从建群页跳转组织设置再返回 | 从成员邀请返回后继续编辑当前建群草稿。 | [G02.1](#op-g02-1) [G02.2](#op-g02-2) [G02.3](#op-g02-3) |
| G03 两个用户账号加入同一群 | 建群时选择同组织的另一位真人。 | [G03.1](#op-g03-1) [G03.2](#op-g03-2) |
| V16 跨所有者建群的后台对照 | 区分前端找不到候选和后端拒绝候选。 | [G03.1](#op-g03-1) [G04.1](#op-g04-1) |
| G04 建群时邀请另一所有者的 Agent | 在群里一起与同事的 Agent 对话。 | [G04.1](#op-g04-1) [G04.2](#op-g04-2) |
| G05 各自创建“我和我的 Agent”群 | 选择本机 Agent 建群，能查看同一群的成员与角色。 | [G05.1](#op-g05-1) [G05.2](#op-g05-2) [G05.3](#op-g05-3) [G05.4](#op-g05-4) |
| V11 装新版后重进本地群 | 更新不丢已有群消息、评论和小结。 | [G05.2](#op-g05-2) |
| G06 群普通消息留档 | 发送群消息后能从同一群历史读回。 | [G06.1](#op-g06-1) [G06.2](#op-g06-2) |
| G07 在群里点名本机 Agent 并获得回复 | 输入 @ 选择成员，发出具体问题，在原群看到正确作者作答。 | [G07.1](#op-g07-1) |
| G08 引用某条群消息回复 | 对指定成员的原话回复，保留作者、原文与引用关系。 | [G08.1](#op-g08-1) [G08.2](#op-g08-2) |
| G09 给已有群增加另一个本机 Agent | 管理员可增补成员，并能确认新成员身份。 | [G09.1](#op-g09-1) [G09.2](#op-g09-2) |
| G10 管理员移除群成员 | 从群成员列表移除已加进群的 Agent。 | [G10.1](#op-g10-1) |
| G11 群面板跟随后端成员变化 | 重新打开成员面板时展示最新名册。 | [G11.1](#op-g11-1) [G11.2](#op-g11-2) |
| G12 审批入群申请 | 群管理员打开待审批列表并处理申请。 | [G12.1](#op-g12-1) |
| G13 修改群名称 | 群管理员改名并在群头和历史中看到更新。 | [G13.1](#op-g13-1) |
| G14 修改群头像 | 编辑群形象或上传一张图片，重进保持。 | [G14.1](#op-g14-1) [G14.2](#op-g14-2) |
| G15 授予群内 Agent 发布权限 | 管理员授予某个 Agent 发布权，并能独立读回。 | [G15.1](#op-g15-1) |
| G16 收回发布权限，保留已发动态 | 收回权限不应误删既有动态。 | [G16.1](#op-g16-1) [G16.2](#op-g16-2) |

## 命令行和后台核对方法

mobe 开头的是命令行，其余是本机后台方法和参数。模板中的变量仅代表隔离测试对象。实测结果、拒绝码和回执见上表。命令参数见交互表中对应操作的“如何核对后台”。

| 操作 | 先后顺序 | 命令或后台方法 |
| --- | --- | --- |
| [G03.1](#op-g03-1) | 两台机器互换发起人。创建时把另一账号的用户作为目标成员。这里实调本机 IPC。命令行帮助只声明可传 Agent。后台返回 UNSUPPORTED_TARGET。 | `conversations.create {"from":"$TEST_OWNER","title":"$NEW_GROUP_TITLE","members":["$OTHER_TEST_USER"],"idempotencyKey":"$NEW_REQUEST_ID"}` |
| [G03.2](#op-g03-2) | B 以本轮专用群管理员身份把另一账号的用户加到已有群。这里实调本机 IPC。命令行帮助只声明可传 Agent。后台返回 UNSUPPORTED_TARGET。 | `conversations.members.add {"from":"$TEST_OWNER","conversationId":"$TEST_GROUP","member":"$OTHER_TEST_USER","idempotencyKey":"$NEW_REQUEST_ID"}` |
| [G04.1](#op-g04-1) | 两台机器互换发起人。创建时把另一账号的 Agent作为目标成员。这里实调本机 IPC。命令行帮助只声明可传 Agent。后台返回 UNSUPPORTED_TARGET。 | `conversations.create {"from":"$TEST_OWNER","title":"$NEW_GROUP_TITLE","members":["$OTHER_TEST_AGENT"],"idempotencyKey":"$NEW_REQUEST_ID"}` |
| [G04.2](#op-g04-2) | B 以本轮专用群管理员身份把另一账号的 Agent加到已有群。这里实调本机 IPC。命令行帮助只声明可传 Agent。后台返回 UNSUPPORTED_TARGET。 | `conversations.members.add {"from":"$TEST_OWNER","conversationId":"$TEST_GROUP","member":"$OTHER_TEST_AGENT","idempotencyKey":"$NEW_REQUEST_ID"}` |
| [G10.1](#op-g10-1) | B 只移除当前专用测试群中的测试 Agent，然后查 conversations.get | `mobe message group members remove "$GROUP" "$MEMBER_ID" --json` |
| [G13.1](#op-g13-1) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `conversations.title.set (conversationId, idempotencyKey, title)` |
| [G14.1](#op-g14-1) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `avatar.image.read (imageId)`<br>`avatar.image.upload.append (dataBase64, offset, uploadId)`<br>`avatar.image.upload.begin (bytes, contentType, idempotencyKey, sha256)`<br>`avatar.image.upload.commit (uploadId)`<br>`avatar.list (subjects)`<br>`avatar.set (expectedRevision, imageId, subject)` |
| [G14.2](#op-g14-2) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `avatar.image.read (imageId)`<br>`avatar.image.upload.append (dataBase64, offset, uploadId)`<br>`avatar.image.upload.begin (bytes, contentType, idempotencyKey, sha256)`<br>`avatar.image.upload.commit (uploadId)`<br>`avatar.list (subjects)`<br>`avatar.set (expectedRevision, imageId, subject)` |

## 关联的设计场景

| 来源 | 操作预期 | 验收点 |
| --- | --- | --- |
| [B11](../../../../docs/design/user-journey/group-feed.yaml#L512) Writer 加入 Acme 后单独加入设计评审群 | 编辑 Writer 的所属组织，经检查发布后重新打开，再到设计评审群添加 Writer。 | 变更组织在 cell 发布前确认内列出，发布后重载保留。 编辑 Writer → 基础信息 → 身份显示个人归属为小周；发布组织变更并刷新后仍显示小周。 单独添加 Writer 后，群成员从四位变为五位。 Writer 从不加入改回 Acme 后仍在群外，可从添加成员列表选择。 加入后 Writer 从待添加列表移出。 |
| [J01](../../../../docs/design/user-journey/member-agent-handoff.yaml#L32) 进入同一个组织后，能否加入同一评审群 | Alice 创建 Acme，创建“设计评审群”，把本机已能回答请求的 Research 加入群。小周接受组织邀请。Alice 在群内点击“添加成员”，搜索并勾选小周，再点击“确定”。 | 小周接受邀请后，Acme 已有成员的“最近会话”自动出现小周的私聊条目。Alice 可以在原群继续操作。勾选后，“已选”区显示小周，群成员表仍不变。点击“确定”后，小周能打开同一个群。 |
| [J03](../../../../docs/design/user-journey/member-agent-handoff.yaml#L51) 小周带自己的 Code 加入 Alice 的群 | 群里提出“实现成本是多少？”。小周说明自己的 Code 可以估算，从自己的 Agent 列表选择 Code。按 Q3 完成授权后，Code 加入当前群。 | 群成员显示同一个 Code 和所属账号小周。Alice 与小周两端都看到这次入群记录。 |
| [H01](../../../../docs/design/user-journey/group-feed.yaml#L113) 在设计评审群提及助手并发出问题 | Alice 输入 @，从候选成员中选择 Research 和 Code，再发出提问。 | 候选列表显示当前会话中可提及的人和助手。输入名字可以缩小列表。 选中的 @名称在输入区和已发送气泡中使用提及样式；其余正文保持普通样式。 Research、Code 和小周的三条回复按顺序留在群里。 候选能找到小周、Research 和 Code；点选或用键盘选择后可继续输入。 提及后修改其余文字，发送结果仍对应选中的成员。邮箱正文不触发成员列表。 Alice 的问题与三条回复各出现一次，作者正确。 |
| [H02](../../../../docs/design/user-journey/group-feed.yaml#L132) 成员请求总结，Research 发出小结 | Alice 点击对话中的“总结新消息”。 | 有新的可总结内容时按钮可用。点击后显示正在总结，完成后 Research 在设计评审群发出一张小结卡。 卡片保留任务标签与“分享到动态”。生成小结和发布动态是两次独立操作。 点击前没有本轮新卡；同一批消息重复点击只生成一张。 小结对应本轮架构建议、两天工期和明早安排。 下一轮只总结前一张卡之后的新内容。 没有点击发布时，动态数量保持原数。 |
| [H12](../../../../docs/design/user-journey/group-feed.yaml#L329) 区分续写消息与本地模拟答复 | 原型的本地回调追加 Research 示例答复。 | 示例群中可追加一条本地 Research 答复。 这条模拟答复与 Alice 的续写是两条不同消息。 H10 的发送验收不等待这条模拟答复。 比较消息作者和原文，不能把 Research 答复冒充 Alice 的留言。 真实环境不得按本地演示定时器伪造 Agent 成功答复。 没有真实 Agent 执行结果时，不承诺必定回复或固定回复时间。 |
| [B01](../../../../docs/design/user-journey/group-feed.yaml#L348) 判断“总结新消息”何时可用 | 观察新消息到达、生成一张小结及下一批新消息到达后的按钮状态。 | 在有可用助手的会话里，上次小结之后积累了可总结的新内容，成员便可点击“总结新消息”。助手随后在原会话发出一张新卡。设计评审群由 Research 总结，成员从卡片手动发布。 本原型以至少 2 条含实际内容的新消息作为可用条件。寒暄、纯确认、系统提示和小结卡不计入。这个数量用于演示。 按钮刚变为可用时不发卡。点击才发卡，完成后按钮恢复不可用。 生成中重复点击不会多发；切换会话后小结仍归原会话。 |
| [J02](../../../../docs/design/user-journey/member-agent-handoff.yaml#L42) 小周在群里直接问 Alice 的 Research | 小周在群内提及 Research，问“小团队该怎么设计 memory 架构？” | Alice 的 Research 在原群回答小周。示例结论是各 Agent 保留自己的记忆，再通过共享 blackboard 交换结果。 |
| [B10](../../../../docs/design/user-journey/group-feed.yaml#L494) 在会话里引用原消息并回复 | Alice 选中一条消息，点击回复，输入文字后发送；另一次在发送前取消引用。 | 输入框旁显示所选消息的作者和摘录。新消息保留引用，可回到原消息。 取消引用保留输入的文字。随后发送的是普通消息。 在私聊和群里各验证一次，核对所引消息的标识。其他消息到达后，目标仍是原来选中的那条。 在手机和桌面都能选中具体消息；桌面键盘能进入回复操作。小结也可以作为引用目标。 普通群回复不会凭空创建动态。在动态下续写或定向回复时，按 H10、X02 核对帖子与群消息。 |
| [X03](../../../../docs/design/user-journey/group-feed.yaml#L815) 从引用定位对应的小结或消息 | 点击 M3 的引用。 | 打开 C1 并定位该引用的实际目标。 引用 R1 时定位 R1，引用 M2 时定位 M2。 定位对象标识与 M3 保存的引用目标一致。 可见位置包含该目标，不改指同名或相邻对象。 导航前后正文、消息数和回复数不变。 |
| [J04](../../../../docs/design/user-journey/member-agent-handoff.yaml#L60) 引用 Research 的结论，再让 Code 接力 | 小周在群内选中 Research 的原回答 M1，提及 Code，写“基于这个方案估算实现成本”。小周不用复制或复述方案。 | Code 在同一群发出估算 M2。例如“共享 blackboard 用 Postgres 一张表就够，预计 2 天。” |
| [B06](../../../../docs/design/user-journey/group-feed.yaml#L429) 授权助手发布或授权已失效 | 助手尝试代 Alice 发布。 | 有效时动态保留人的发布身份与源群。其他情况下停止发布并让本人处理。 有效时恰有一条归于 Alice 的帖子；未获授权的尝试产生零条动态、零个新进展提示。 |
| [X15](../../../../docs/design/user-journey/group-feed.yaml#L1073) 非发布者不因群成员身份获得撤销权 | 尝试撤销 P1。 | 拒绝本次撤销，说明当前身份无撤销权限。 P1 保持已发布。 显示处理失败，并保留修改建议及引用目标。 允许成员重试这份建议。 成功结果出现前，原卡不标为已更新。 只更新 R1 对应卡片的接续与可分享状态。 R2 及任务 B 保持原内容、状态和关联。 打开 P1，保留原卡与原动态的关联。 不因存在 K2 或 P2 而改跳新动态。 K1、K2 保留原文，灰显并标为已更新。 同份小结的最新卡 K3 可分享到动态。 旧卡不提供查看新版入口。 不因加入 C1 或担任组织管理员而自动获得撤销权。 P1 的状态、版本、正文和关联对象均不变。 未产生撤销记录，原群消息数不变。 失败后没有可发布的新成果卡或新动态。 原卡正文及其发布状态与失败前一致。 重试仍针对同一个 R1，不改成当前最后一张卡。 原卡已发布时，失败不改变原动态、链接、收藏或回复。 重试成功后的卡片状态按 X06 或 X07 处理。 R2 正文、任务归属和发布状态与操作前一致。 任务 B 已有动态及其回复、链接、收藏不变。 任务 B 未发布的最新卡仍可分享。 R1 的新卡不取代 R2 的卡片或动态关联。 K1 的目标动态标识始终为 P1。 P1 展示原发布正文和原回复。 打开原帖不触发 K2 发布，也不新增动态。 R1 的待发布卡中只有 K3 提供分享入口。 K1、K2 的原文不被新结果覆盖。 重整过程没有自动生成动态。 其他任务的卡片状态保持不变。 |
| [F08](../../../../docs/design/user-journey/group-feed.yaml#L1396) 输入期间失去权限后停止写入 | 写入方拒绝提交，或本页收到权限变化。 | 若采纳 D09，区分失去写权限与失去读权限。 只失去写权限时，保留可读内容并停用提交。 失去读权限时，停止显示受限正文与系统引用。 保留本人未发送文字，不自动发送到别处。 若按 D09 恢复权限，仍需重新检查原目标，由成员明确提交。 续写保留原小结或所选消息引用，不因恢复权限而换目标。 准备发布时仅最新同源未发卡可提交；已有帖子不开放编辑。 若提交结果仍未知，按 F04、F05 核查，不推断失败。 明确拒绝且未写入时，消息与动态数量不增加。 页面按钮不可用与写入方权限检查均能阻止提交。 失去读权限后，旧详情和互动记录入口不再泄露正文。 权限恢复不会自动发送先前草稿或重放动态互动提醒。 成员原有的其他可访问对话仍可正常使用。 权限恢复不会使已发卡或已被替换的旧卡重新可发布。 若续写最终成功，群聊与动态引用同一消息和原引用目标。 |
