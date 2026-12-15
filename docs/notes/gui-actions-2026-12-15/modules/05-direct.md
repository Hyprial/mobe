# 05　私聊与跨成员求证

[总目录](../README.md)　[交互表](../index.html)　[双机操作](../evidence/RUN.md)　[补测方法](../evidence/REPLAY.md)

自己的助手能回复。跨账号提问已记录，两个方向都没有收到回信。

| 范围 | 操作数 | 对 | 错 | 没有 |
| --- | --- | --- | --- | --- |
| 界面合计 | 24 | 10 | 9 | 5 |
| 双机原环境 | 20 | 8 | 9 | 3 |
| 临时样本 | 4 | 2 | 0 | 2 |

下载 [交互表](../index.html) 并在浏览器中按操作编号搜索，点“查看证据”可看当次回执。AG、BG、XG、YG 为浏览器记录，AD、BD、XD、YD 为命令行、日志或独立后台查询。全大写的补测编号及来源见 [补测说明](../evidence/REPLAY.md)。同一组回执可能涉及多个动作。

## 能做

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-c03-1"></a>`C03.1` | 对 · 从新对话找到同组织另一位用户的 Agent | A 能同时看到两位助手，B 重载后也能看到。双方都能选对方的助手。 | targets 给出的两个地址被 message.send 接受。 | 双机测试环境<br>AG02650、AG03174、BG01943、BG02041 | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#864](../evidence/REFERENCES.md#ref-864) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c05-1"></a>`C05.1` | 对 · 问本机 Claude Code 并收到答案 | A 问 719+88，约 10 秒收到“本机A 807”。升级后再问 356+327，约 4.9 秒收到“回A683”。 | message.send 200。独立历史中问题和回答由不同作者发出，回答与标记相符。 | 双机测试环境<br>AG03213、AG03236、AD00170、AD00306、BG10129、AG10993、AD00418、BD00486、AG11044、BG10180 | [#605](../evidence/REFERENCES.md#ref-605) [#612](../evidence/REFERENCES.md#ref-612) [#791](../evidence/REFERENCES.md#ref-791) [#557](../evidence/REFERENCES.md#ref-557) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c06-1"></a>`C06.1` | 对 · 问已运行的本机 Pi 并收到答案 | B 问 512+19，约 1.9 秒收到“本机B 531”。升级后问 478+268，约 2.2 秒收到“回B746”。 | Pi 已通过 CLI 确认测试目录并启动。conversations.history 证实两组问答。没有把启动算在这里。 | 双机测试环境<br>BG01947、BG01991、BD00156、BD00294、BG10129、AG10993、AD00418、BD00486、AG11044、BG10180 | [#605](../evidence/REFERENCES.md#ref-605) [#612](../evidence/REFERENCES.md#ref-612) [#791](../evidence/REFERENCES.md#ref-791) [#557](../evidence/REFERENCES.md#ref-557) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c07-1"></a>`C07.1` | 对 · 给尚未启动的 Agent 留言 | A 在 B 的 Agent 进程启动前发问，重开原会话能看到问题。B 机器和后台服务在线。 | B 的 message.query 找到同一消息 934485c9d70e。这里只要求送入信箱。 | 双机测试环境<br>AG02689、AG02798、BD00120、AG02873、BG01727、BD00132、AD00308、BD00287 | [#557](../evidence/REFERENCES.md#ref-557) [#612](../evidence/REFERENCES.md#ref-612) [#864](../evidence/REFERENCES.md#ref-864) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c08-1"></a>`C08.1` | 对 · A 把问题发给 B 的在线 Agent | A 在原对话发送 AX14K，升级后发 AX883，问题都在。 | 原问题保存在提问人历史，B 有该线程的回复出箱记录。 | 双机测试环境<br>ASKEDA、QUEUEDB<br>AG03152、AG03174、AG03193、AD00172、BD00163、AD00308、BD00287、AG08256、BG07945、AD00369、BD00415、AG08333、BG08022、AD00372、BD00421、AD00379、BD00443、AD00440、BD00564、AD00453、BD00571 | [#557](../evidence/REFERENCES.md#ref-557) [#612](../evidence/REFERENCES.md#ref-612) [#837](../evidence/REFERENCES.md#ref-837) [#864](../evidence/REFERENCES.md#ref-864) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c09-1"></a>`C09.1` | 对 · B 把问题发给 A 的在线 Agent | B 发 BX14U，升级后发 BX883，原会话均能读到。 | A 有同一线程的回复出箱记录。 | 双机测试环境<br>ASKEDB、QUEUEDA<br>BG02019、BG02041、AD00179、BG02081、AD00301、BD00292、AG08256、BG07945、AD00369、BD00415、AG08333、BG08022、AD00372、BD00421、AD00379、BD00443、AD00440、BD00564、AD00453、BD00571 | [#557](../evidence/REFERENCES.md#ref-557) [#612](../evidence/REFERENCES.md#ref-612) [#837](../evidence/REFERENCES.md#ref-837) [#864](../evidence/REFERENCES.md#ref-864) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c13-1"></a>`C13.1` | 对 · 切到群聊再回来保留草稿文字 | B 写 DRAFT14B，切出再切回仍能继续输入。 | 只比对原窗口输入值，没有发送。 | 双机测试环境<br>BG05811、BG05970、BG05971、BG05974、BG05978 | [#272](../evidence/REFERENCES.md#ref-272) [#791](../evidence/REFERENCES.md#ref-791) [#830](../evidence/REFERENCES.md#ref-830) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c14-2"></a>`C14.2` | 对 · 重进会话找回已发送的消息 | 打开原会话可以看见已发问题和本机助手的回答。 | conversations.history 查到原消息和不同作者的答复。 | 双机测试环境<br>AG03213、AG03236、BG01947、AD00170、BG01991、BD00156、AD00306、BD00294、BG05978、BG06020、BG06025 | [#272](../evidence/REFERENCES.md#ref-272) [#791](../evidence/REFERENCES.md#ref-791) [#830](../evidence/REFERENCES.md#ref-830) [#605](../evidence/REFERENCES.md#ref-605) [#612](../evidence/REFERENCES.md#ref-612) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c05-2"></a>`C05.2` | 对 · 单聊发送回执丢失后找回原消息 | 隔离浏览器丢弃一次成功响应，原消息能从历史恢复。 | 真实 daemon 的单聊断响应验收通过。用的是预先建好的临时对话。 | 独立临时样本<br>CHATLAB | [#605](../evidence/REFERENCES.md#ref-605) [#612](../evidence/REFERENCES.md#ref-612) [#791](../evidence/REFERENCES.md#ref-791) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-c05-3"></a>`C05.3` | 对 · 后台进程重启后重新打开单聊 | 在独立测试环境中停止并重新启动 daemon，单聊恢复。 | 隔离样本已登录，未对 A 或 B 登出，未验证换账号。 | 独立临时样本<br>CHATLAB | [#605](../evidence/REFERENCES.md#ref-605) [#612](../evidence/REFERENCES.md#ref-612) [#791](../evidence/REFERENCES.md#ref-791) [#883](../evidence/REFERENCES.md#ref-883) |

## 操作失败或返回错误结果

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-c01-1"></a>`C01.1` | 错 · 从组织名册给另一位用户发私信 | 两台都点发消息。A 等 19.7 秒，B 等 53 秒，一直显示正在读取，没有出现输入框。 | 绕过页面用 mobe message send --from &lt;本端用户&gt; --to &lt;对端用户&gt; --summary &lt;标记&gt; &lt;标记&gt; --json，双向都是 USER_DELIVERY_TIMEOUT，未获送达确认。 | 双机测试环境<br>BG00572、AG01841、AD00068、AD00069、BD00045、BD00046、AD00414、AD00415、BD00482、BD00483 | [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#864](../evidence/REFERENCES.md#ref-864) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c04-1"></a>`C04.1` | 错 · 新建后立即在新对话中选中该 Agent | B 的通讯录停在读取中，原窗口的新对话列表没有刚建的 Agent，整页重载才出现。 | agent.list 已能查到该 Agent。 | 双机测试环境<br>BD00132、BG01886、BG01912、BG01943、BG01947 | [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c07-2"></a>`C07.2` | 错 · Agent 启动后把留言答复送回提问人 | A 重进原会话仍只有本人提问。 | 对端有同线程的回复记录，A 的历史里没有其他作者的消息。 | 双机测试环境<br>ASKEDA<br>AG02689、AG02798、BD00120、AG02873、BG01727、BD00132、AD00308、BD00287 | [#557](../evidence/REFERENCES.md#ref-557) [#612](../evidence/REFERENCES.md#ref-612) [#864](../evidence/REFERENCES.md#ref-864) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-c08-2"></a>`C08.2` | 错 · A 收到 B 的 Agent 回信 | A 重开会话并复查，3 条全是自己的问题，没收到回答。 | B 的回复 f5e32b322479 与线程 1f7a8815396d 匹配。第 220 和 272 分钟都还在发件箱，投递尝试 0 次，未过期。 | 双机测试环境<br>RETURNB、FROMHISTA、QUEUEDB、ASKEDA、SESSIONB<br>AG03152、AG03174、AG03193、AD00172、BD00163、AD00308、BD00287、AG08256、BG07945、AD00369、BD00415、AG08333、BG08022、AD00372、BD00421、AD00379、BD00443、AD00440、BD00564、AD00451、AD00452、AD00453、BD00569、BD00570、BD00571 | [#557](../evidence/REFERENCES.md#ref-557) [#612](../evidence/REFERENCES.md#ref-612) [#837](../evidence/REFERENCES.md#ref-837) [#864](../evidence/REFERENCES.md#ref-864) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c09-2"></a>`C09.2` | 错 · B 收到 A 的 Agent 回信 | B 重开会话并复查，2 条全是自己的问题，没收到回答。 | A 的回复 4211d53bd9e6 与线程 de650f841d51 匹配。第 220 和 272 分钟都还在发件箱，投递尝试 0 次，未过期。 | 双机测试环境<br>RETURNA、FROMHISTB、QUEUEDA、ASKEDB、SESSIONA<br>BG02019、BG02041、AD00179、BG02081、AD00301、BD00292、AG08256、BG07945、AD00369、BD00415、AG08333、BG08022、AD00372、BD00421、AD00379、BD00443、AD00440、BD00564、AD00451、AD00452、AD00453、BD00569、BD00570、BD00571 | [#557](../evidence/REFERENCES.md#ref-557) [#612](../evidence/REFERENCES.md#ref-612) [#837](../evidence/REFERENCES.md#ref-837) [#864](../evidence/REFERENCES.md#ref-864) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c10-1"></a>`C10.1` | 错 · 向同事的 Agent 求证并把回答带回原任务 | 两方向都停在等回复，原会话没有可供引用的答复。 | 首个断点是回信未送达。没有用手工转述替代，也没有据此判定单独的引用接口失效。 | 双机测试环境<br>ASKEDA、ASKEDB<br>AG03152、AG03174、AG03193、AG03236、AD00172、BG01991、BG02019、BG02041、AD00179、BG02081、BD00163、AD00301、AD00308、BD00287、BD00292、AD00451、AD00452、AD00453、BD00569、BD00570、BD00571 | [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#612](../evidence/REFERENCES.md#ref-612) [#837](../evidence/REFERENCES.md#ref-837) [#864](../evidence/REFERENCES.md#ref-864) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-c13-2"></a>`C13.2` | 错 · 切回时保留小结模式 | 文字还在，小结模式已经消失。 | 未发送，变化发生在浏览器输入框。 | 双机测试环境<br>BG05811、BG05970、BG05971、BG05974、BG05978 | [#272](../evidence/REFERENCES.md#ref-272) [#791](../evidence/REFERENCES.md#ref-791) [#830](../evidence/REFERENCES.md#ref-830) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c13-3"></a>`C13.3` | 错 · 切回时保留小结标签 | 同一次切回后，原来选好的标签不见了。 | 与已发送小结在历史中的标签分开核对。 | 双机测试环境<br>BG05811、BG05970、BG05971、BG05974、BG05978 | [#272](../evidence/REFERENCES.md#ref-272) [#791](../evidence/REFERENCES.md#ref-791) [#830](../evidence/REFERENCES.md#ref-830) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c14-1"></a>`C14.1` | 错 · 整页刷新后继续未发的草稿 | B 重载进原会话，DRAFT14B 消失。 | 同会话已发送的 BLOC14 和回答依然存在。 | 双机测试环境<br>BD00294、BG05978、BG06020、BG06025 | [#272](../evidence/REFERENCES.md#ref-272) [#791](../evidence/REFERENCES.md#ref-791) [#830](../evidence/REFERENCES.md#ref-830) [#880](../evidence/REFERENCES.md#ref-880) |

## 该入口没有这项功能

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-c02-1"></a>`C02.1` | 没有 · 从通讯录直接给组织成员发私信 | 两边选另一位成员，点发消息只提示暂不可用。 | 命令可以提交，但两个方向都等不到投递确认。与“从名册打开后一直加载”是两个入口。 | 双机测试环境<br>BG00572、BG00721、AG01841、AD00068、AD00069、BD00045、BD00046、AG01920、AD00414、AD00415、BD00482、BD00483 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#864](../evidence/REFERENCES.md#ref-864) [#557](../evidence/REFERENCES.md#ref-557) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c11-1"></a>`C11.1` | 没有 · 给本机 Pi 发文件附件 | B 点添加附件只看到暂不可用，文件选择器出现 0 次。 | CLI 用 message send --file &lt;18 字节文本&gt; 发给同一对象，返回 UNSUPPORTED_TARGET。 | 双机测试环境<br>BG05785、BG05787、BD00332、BD00333 | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-c12-1"></a>`C12.1` | 没有 · 点击麦克风直接输入语音 | 只弹暂不可用，未开始录音。 | 当前输入框按钮只显示提示。没有找到对等 CLI，系统听写不算 Mobe 语音。 | 双机测试环境<br>CLIHELP<br>BG05808、BG05810 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-v17-1"></a>`V17.1` | 没有 · 在最近会话显示后台未读数 | 临时群有两条不同消息，最近会话列表没有未读徽标。 | conversations.unread.list 在 A、B 两版均返回 METHOD_NOT_FOUND。 | 独立临时样本<br>UNAVAILABLE<br>AD00125、BD00099、AD00405、BD00473 | [#608](../evidence/REFERENCES.md#ref-608) [#609](../evidence/REFERENCES.md#ref-609) [#834](../evidence/REFERENCES.md#ref-834) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-v17-2"></a>`V17.2` | 没有 · 读到会话末尾后把已读进度写回服务端 | 浏览器打开群并滚到最后一条，没有提交已读标记。 | conversations.read.mark 两版均返回 METHOD_NOT_FOUND。动态已读是独立功能。 | 独立临时样本<br>UNAVAILABLE<br>AD00123、BD00097、AD00403、BD00471 | [#608](../evidence/REFERENCES.md#ref-608) [#609](../evidence/REFERENCES.md#ref-609) [#834](../evidence/REFERENCES.md#ref-834) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |

## 设计来源和原编号

[该模块的原型对照](../../../../docs/design/gui-demo-audit-2026-12-11/interaction.md)　[原型](../../../../docs/design/gui-v4-handoff-2026-12-05/prototype/mobe-prototype-v4.html)　[交互裁定](../../../../docs/design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md)。下表保留原来组合在一起的操作目标，分解后的判断见上表。

| 原编号 | 原目标或验收问题 | 当前明细 |
| --- | --- | --- |
| C01 从组织名册直接找另一位成员聊天 | 点成员的发消息，打开可输入和收发的单聊。 | [C01.1](#op-c01-1) |
| V15 两位用户互发的后台对照 | 应用层入口未完成时，仍验证后端能否直接互发。 | [C01.1](#op-c01-1) [C02.1](#op-c02-1) |
| C02 通讯录给组织成员发消息 | 找到同组织同事后可直接沟通。 | [C02.1](#op-c02-1) |
| C03 在新对话中找到同组织另一人的 Agent | 同一组织两位用户能检索到对方已经创建的 Agent。 | [C03.1](#op-c03-1) |
| C04 创建后在原页面立即发现 Agent | 通讯录、新对话与运行状态能及时一致。 | [C04.1](#op-c04-1) |
| C05 A 本人向本机 Claude Code 单聊 | 发出问题，能在原会话收到来源明确的模型回复。 | [C05.1](#op-c05-1) [C14.2](#op-c14-2) [C05.2](#op-c05-2) [C05.3](#op-c05-3) |
| V14 两台机器的本机对话正向对照 | 同一版本下，本人发给本机 Agent 可回复。 | [C05.1](#op-c05-1) [C06.1](#op-c06-1) |
| C06 B 本人向本机 Pi 单聊 | 使用本机已启动的 Agent，对话和回复能重新读回。 | [C06.1](#op-c06-1) [C14.2](#op-c14-2) |
| C07 给尚未启动的对方 Agent 留言 | 离线时告知排队或失败，启动后对方能收到此前请求。 | [C07.1](#op-c07-1) [C07.2](#op-c07-2) |
| C08 A 用户直问 B 用户的在线 Agent | 问另一成员 Agent，留在原会话看到有来源的回答。 | [C08.1](#op-c08-1) [C08.2](#op-c08-2) [C10.1](#op-c10-1) |
| V12 装新版后再问另一账号的 Agent | 双方各问一次，答复回到正确用户的原会话。 | [C08.1](#op-c08-1) [C08.2](#op-c08-2) [C09.1](#op-c09-1) [C09.2](#op-c09-2) |
| V18 回信留在出箱时，两端是否已登录 | 收信用户在线时，应在原对话中收到回复。发端应能分辨等待与投递失败。 | [C08.2](#op-c08-2) [C09.2](#op-c09-2) |
| C09 B 用户反向直问 A 的在线 Agent | 反向复核，排除某一端界面独有的问题。 | [C09.1](#op-c09-1) [C09.2](#op-c09-2) [C10.1](#op-c10-1) |
| C10 把对方的回答带回原任务 | 在当前任务中明确引用另一位所有者的答复并继续。 | [C10.1](#op-c10-1) |
| C11 向本机 Agent 发送附件 | 在输入区选文件并随消息送给同一 Agent。 | [C11.1](#op-c11-1) |
| C12 语音输入 | 录音或转成文字，确认后才发送。 | [C12.1](#op-c12-1) |
| C13 切换对话后继续写小结 | 切走再回来时保留正文、标签和小结类型。 | [C13.1](#op-c13-1) [C13.2](#op-c13-2) [C13.3](#op-c13-3) |
| C14 整页刷新恢复未发草稿 | 在本机重新打开会话，未发文字可继续编辑。 | [C14.1](#op-c14-1) [C14.2](#op-c14-2) |
| V17 仅声明的接口是否已开放 | 验证升级是否改变各功能可以请求的范围。 | [V17.1](#op-v17-1) [V17.2](#op-v17-2) |

## 命令行和后台核对方法

mobe 开头的是命令行，其余是本机后台方法和参数。模板中的变量仅代表隔离测试对象。实测结果、拒绝码和回执见上表。命令参数见交互表中对应操作的“如何核对后台”。

| 操作 | 先后顺序 | 命令或后台方法 |
| --- | --- | --- |
| [C01.1](#op-c01-1) | 两端各用本轮专用账号发给对端测试账号，检查投递结果 | `mobe message send --from "$LOCAL_TEST_USER" --to "$REMOTE_TEST_USER" --summary "$MARK" "$MARK" --json` |
| [C02.1](#op-c02-1) | 两端各用本轮专用账号发给对端测试账号，检查投递结果 | `mobe message send --from "$LOCAL_TEST_USER" --to "$REMOTE_TEST_USER" --summary "$MARK" "$MARK" --json` |
| [C08.2](#op-c08-2) | 仅在回答端的测试环境看 outbox.list，按本轮线程摘要比对，再去提问端读原会话。下面的命令限定发件人 | `mobe message outbox list --actor "$AGENT_URI" --json` |
| [C09.2](#op-c09-2) | 仅在回答端的测试环境看 outbox.list，按本轮线程摘要比对，再去提问端读原会话。下面的命令限定发件人 | `mobe message outbox list --actor "$AGENT_URI" --json` |
| [C10.1](#op-c10-1) | 仅在回答端的测试环境看 outbox.list，按本轮线程摘要比对，再去提问端读原会话。下面的命令限定发件人 | `mobe message outbox list --actor "$AGENT_URI" --json` |
| [C11.1](#op-c11-1) | B 在独立测试账号中选本机 Pi，使用本轮生成的 18 字节样本 | `mobe message send --from "$LOCAL_TEST_USER" --to "$LOCAL_PI" --file "$SMALL_TEST_FILE" --summary "$MARK" "$MARK" --json` |
| [V17.1](#op-v17-1) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `conversations.unread.list (conversationIds)` |
| [V17.2](#op-v17-2) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `conversations.read.mark (conversationId, throughMessageId)` |

## 关联的设计场景

| 来源 | 操作预期 | 验收点 |
| --- | --- | --- |
| [J02](../../../../docs/design/user-journey/member-agent-handoff.yaml#L42) 小周在群里直接问 Alice 的 Research | 小周在群内提及 Research，问“小团队该怎么设计 memory 架构？” | Alice 的 Research 在原群回答小周。示例结论是各 Agent 保留自己的记忆，再通过共享 blackboard 交换结果。 |
| [F12](../../../../docs/design/user-journey/group-feed.yaml#L1525) 离线恢复后先核查再由成员继续提交 | 成员恢复连接并重新打开原动态或对话。 | 若采纳 D10，离线时明确区分草稿和待确认提交。 草稿留在本机，不把本地显示当作已发布或已送达。 恢复连接后先读取目标、权限及同次提交状态。 确认已写入时恢复原标识；续写保留原小结或所选消息引用。 未提交草稿或确认未写入的操作由成员明确继续。 尚未写入的发布继续前，只检查最新同源未发卡，不发布已被替换的旧卡。 重放历史事件按 D07 去重，未读按 D02 恢复。 离线期间，不显示伪造的业务成功或成员回复。 重复断开、恢复不增加第二条发布或消息。 草稿不会在后台恢复连接时自动提交。 若权限已丢失或动态已撤回，恢复后仍不可续写。 重复送达已处理事件不恢复已清除的小点，不重复增加互动数字或群未读。铃铛不变。 群聊与动态恢复同一条已确认消息，不拆成两个副本。 离线改进未确认成功时不灰前卡；已成功替换的旧卡不恢复发布入口。 恢复旧发布结果不覆盖旧帖，新结论仍另发新帖。 |
| [F03](../../../../docs/design/user-journey/group-feed.yaml#L1235) 确认发送失败后保留文字并允许重试 | 成员看到发送失败后点击重试。 | 若采纳 D07，显示失败原因及可执行的重试入口。 保留本次文字、原动态、来源对话及原引用类型和目标。 普通续写重试仍引用原小结；定向回复仍引用原选中消息。 成员重试前重新检查写入权限和动态状态。 重试确认成功后，用正式消息替换失败状态。 重试仍失败时继续保留文字，不显示发送成功。 明确失败后，回复数、来源对话消息数不增加。 明确失败不产生新的互动未读或群未读；铃铛不变。 重试前后，动态、来源对话、引用类型和目标标识一致。 成功确认后只增加 1 条消息及其对应计数。 确认成功的群消息与动态回复使用同一消息标识。 重试不会因新留言到达而改成回复最后一条消息。 |
| [F04](../../../../docs/design/user-journey/group-feed.yaml#L1266) 发送超时结果未知时先查状态 | 成员在超时提示后尝试再次发送或刷新。 | 显示“结果待确认”，不把超时当作确认失败。 保留本次文字、提交标识、原动态及原引用类型和目标。 若采纳 D07，只核查同次提交，不另发一条消息。 查到已写入时，显示原消息并结束待确认状态。 查到原消息后，群聊和动态引用同一消息，不补发副本。 确认未写入后，才开放本次提交的重试。 仍无法核实时，保持待确认并允许离开页面。 结果未知期间，不出现第二条独立的待发送消息。 刷新前后，同次提交标识、引用类型和目标标识一致。 先成功后补回的确认只对应 1 条消息。 重复补查不重复增加回复数或任何未读。 若缺少状态核查能力，不提供声称安全的重发。 等待期间出现新留言，不会改变本次提交的引用。 |
| [J04](../../../../docs/design/user-journey/member-agent-handoff.yaml#L60) 引用 Research 的结论，再让 Code 接力 | 小周在群内选中 Research 的原回答 M1，提及 Code，写“基于这个方案估算实现成本”。小周不用复制或复述方案。 | Code 在同一群发出估算 M2。例如“共享 blackboard 用 Postgres 一张表就够，预计 2 天。” |
| [F09](../../../../docs/design/user-journey/group-feed.yaml#L1433) 离开或刷新后恢复本机草稿 | 成员切走后返回，或刷新同一设备上的页面。 | 若采纳 D10，草稿按账号和原目标分开保存。 若按 D10 恢复续写草稿，同时恢复原文字及原引用类型和目标。 恢复未成功的改进草稿，不把前卡标灰或伪装成改进已成功。 恢复已成功的改进时，保留最新同源卡状态，不复活前卡发布入口。 本机保存失败时明确提示，保留当前输入。 无法保证刷新恢复时，先提示风险并允许取消离开。 恢复后重新检查权限和撤回状态，再决定能否发送。 恢复文字与最后一次确认保存的草稿一致。 切换到另一个动态或对话不会带入这份草稿。 离开、刷新和恢复均不增加消息、动态或未读。 保存失败不能显示“草稿已保存”。 恢复草稿后仍须成员明确发送或发布。 恢复草稿不修改已发布正文、标签或旧回复。 发布前改进未确认成功时，前卡不因刷新而变灰。 旧卡不出现“查看新版”，非最新同源卡不可发布。 |
| [F10](../../../../docs/design/user-journey/group-feed.yaml#L1468) 两个设备恢复时不静默覆盖草稿 | 成员在设备乙输入后，再回到设备甲。 | 若采纳 D10 的首版建议，两台设备各保留本机草稿。 设备乙不把本机没有的草稿显示为已同步。 设备甲返回后仍能找回原文字，不被乙的文字替换。 若另选跨端同步，保留冲突副本并让成员选用。 已确认的发布与消息按原标识恢复，不从草稿补造。 两份未发送文字不会静默互相覆盖。 不同设备草稿不会产生来源对话消息或未读。 若启用跨端同步，同一版本重放不增加草稿副本。 两端已确认结果仍指向同一动态或消息标识。 草稿恢复不迁移设备的 Key 或平台凭据。 |
