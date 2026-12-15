# 10　导航、搜索与窄屏

[总目录](../README.md)　[交互表](../index.html)　[双机操作](../evidence/RUN.md)　[补测方法](../evidence/REPLAY.md)

能按名称找回对话，不能按正文全文查找。内置助手的发送按钮只有提示。

| 范围 | 操作数 | 对 | 错 | 没有 |
| --- | --- | --- | --- | --- |
| 界面合计 | 12 | 10 | 0 | 2 |
| 双机原环境 | 12 | 10 | 0 | 2 |
| 临时样本 | 0 | 0 | 0 | 0 |

下载 [交互表](../index.html) 并在浏览器中按操作编号搜索，点“查看证据”可看当次回执。AG、BG、XG、YG 为浏览器记录，AD、BD、XD、YD 为命令行、日志或独立后台查询。全大写的补测编号及来源见 [补测说明](../evidence/REPLAY.md)。同一组回执可能涉及多个动作。

## 能做

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-s01-1"></a>`S01.1` | 对 · 收起和重新展开侧栏 | 在 A、B 的 1250 像素窗口分别收起、展开，反向操作按钮随之出现。 | 属于本地布局变化，不需要后台调用。 | 双机测试环境<br>BG09904、AG10745 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-s02-1"></a>`S02.1` | 对 · 打开桌面新建菜单 | 两端均出现五个入口。各入口提交结果见对应模块。 | 仅打开本地菜单，没有创建对象。 | 双机测试环境<br>BG09906、AG10747、AG11137 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#700](../evidence/REFERENCES.md#ref-700) [#706](../evidence/REFERENCES.md#ref-706) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-s03-1"></a>`S03.1` | 对 · 按群名搜索并回到原群 | B 按群名搜索，点中结果后能看到原消息 REV14B。 | 历史来自原会话 ID。 | 双机测试环境<br>BG09965、AG10925、BG10105、AG10970、AD00418、BD00486 | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-s03-2"></a>`S03.2` | 对 · 按助手名搜索并继续原单聊 | 两端按助手名查找，选唯一候选，原对话可以继续发消息。 | conversations.history 匹配同一会话的新旧问答。 | 双机测试环境<br>BG09965、AG10925、BG10105、AG10970、BG10129、AG10993、AD00418、BD00486、AG11044、BG10180 | [#557](../evidence/REFERENCES.md#ref-557) [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#883](../evidence/REFERENCES.md#ref-883) [#612](../evidence/REFERENCES.md#ref-612) |
| <a name="op-s05-1"></a>`S05.1` | 对 · 打开内置 mobe 助手并套用示例 | A 点“和 mobe 对话”，再点“翻译一句话”，输入框出现草稿。 | 本地填入文字，没有自动发送。 | 双机测试环境<br>AG10774、AG10826、AG11044 | [#272](../evidence/REFERENCES.md#ref-272) [#658](../evidence/REFERENCES.md#ref-658) [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-s06-1"></a>`S06.1` | 对 · 窄屏从对话返回首页 | 在 390 × 844 浏览器里点返回，出现侧栏首页，没有横向溢出。 | 桌面 Chrome 调宽度，未使用手机 App。 | 双机测试环境<br>GROUPLAB<br>AG11118、AG11137、AG11161、AG11264 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#830](../evidence/REFERENCES.md#ref-830) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-s06-2"></a>`S06.2` | 对 · 窄屏打开新建菜单 | 切到 390 像素宽再点新建，五个入口仍可见。 | 本地菜单无需后台请求。 | 双机测试环境<br>BG09906、AG10747、AG11118、AG11137、AG11161、AG11264 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#830](../evidence/REFERENCES.md#ref-830) [#700](../evidence/REFERENCES.md#ref-700) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-s06-3"></a>`S06.3` | 对 · 窄屏按群名搜索并打开群 | A 点开搜索结果，能看到旧评论 ACOM14，无横向溢出。 | 核对原群与消息标记。 | 双机测试环境<br>AG11118、AG11137、AG11161、AG11264 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#830](../evidence/REFERENCES.md#ref-830) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-s06-4"></a>`S06.4` | 对 · 窄屏从首页打开动态 | 回到首页再点动态，可见筛选项，无横向溢出。 | 只验证浏览器在 390 像素宽时能进入。 | 双机测试环境<br>AG11118、AG11137、AG11161、AG11264 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#830](../evidence/REFERENCES.md#ref-830) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-s07-1"></a>`S07.1` | 对 · 窄屏 @ 群内助手并得到答复 | A 键入 @ 选自己的助手，问 289+391，看到“核对甲680”。 | conversations.post 200，独立历史读到 G883A 和回答，作者不同。 | 双机测试环境<br>AG11207、AG11233、AD00430 | [#557](../evidence/REFERENCES.md#ref-557) [#700](../evidence/REFERENCES.md#ref-700) [#883](../evidence/REFERENCES.md#ref-883) |

## 该入口没有这项功能

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-s04-1"></a>`S04.1` | 没有 · 搜索已知消息正文 | B 搜群里的 GB14ping，A 搜单聊里的 LOC883A，都显示没有匹配的对话。 | 历史中确有这两个标记。conversations.find 实调不存在，且参数为 target，没有找到等价全文检索命令。 | 双机测试环境<br>UNAVAILABLE、CLIHELP<br>AD00122、BD00096、BD00445、AD00402、BD00470、BG10061、AD00418、AG11072 | [#272](../evidence/REFERENCES.md#ref-272) [#557](../evidence/REFERENCES.md#ref-557) [#609](../evidence/REFERENCES.md#ref-609) [#883](../evidence/REFERENCES.md#ref-883) [#608](../evidence/REFERENCES.md#ref-608) [#834](../evidence/REFERENCES.md#ref-834) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-s05-2"></a>`S05.2` | 没有 · 向内置 mobe 助手发送示例 | 点击发送只显示暂不可用。 | 未发 message.send 或 conversations.post。内置卡片的按钮只有提示，不能用另建助手回答来替代。 | 双机测试环境<br>CLIHELP<br>AG10774、AG10826、AG11044 | [#272](../evidence/REFERENCES.md#ref-272) [#658](../evidence/REFERENCES.md#ref-658) [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#883](../evidence/REFERENCES.md#ref-883) |

## 设计来源和原编号

[该模块的原型对照](../../../../docs/design/gui-demo-audit-2026-12-11/shell.md)　[原型](../../../../docs/design/gui-v4-handoff-2026-12-05/prototype/mobe-prototype-v4.html)　[交互裁定](../../../../docs/design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md)。下表保留原来组合在一起的操作目标，分解后的判断见上表。

| 原编号 | 原目标或验收问题 | 当前明细 |
| --- | --- | --- |
| S01 展开与收起桌面侧栏 | 用户可收起导航并原样展开。 | [S01.1](#op-s01-1) |
| S02 新建菜单的五个入口 | 从新建进入对话、群聊、创建 Agent、通讯录或邀请成员。 | [S02.1](#op-s02-1) [S06.2](#op-s06-2) |
| S03 从搜索进入已存在的会话 | 按群名或 Agent 名称找到目标，点击跳回原消息。 | [S03.1](#op-s03-1) [S03.2](#op-s03-2) |
| V14 两台机器的本机对话正向对照 | 同一版本下，本人发给本机 Agent 可回复。 | [S03.2](#op-s03-2) |
| S04 消息正文全文查找 | 通过一条已发送消息的内容找回对话。 | [S04.1](#op-s04-1) |
| S05 侧栏内置 mobe 助手 | 从内置卡片选择示例并发送给助手。 | [S05.1](#op-s05-1) [S05.2](#op-s05-2) |
| S06 窄屏对话、搜索与返回 | 窄窗口中可返回会话列表、打开搜索并切换目标。 | [S06.1](#op-s06-1) [S06.2](#op-s06-2) [S06.3](#op-s06-3) [S06.4](#op-s06-4) |
| S07 窄屏群内提及 | 小屏可选择本群助手，原群收到有来源的回复。 | [S07.1](#op-s07-1) |

## 命令行和后台核对方法

mobe 开头的是命令行，其余是本机后台方法和参数。模板中的变量仅代表隔离测试对象。实测结果、拒绝码和回执见上表。命令参数见交互表中对应操作的“如何核对后台”。

| 操作 | 先后顺序 | 命令或后台方法 |
| --- | --- | --- |
| [S04.1](#op-s04-1) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `conversations.find (target)` |

## 关联的设计场景

| 来源 | 操作预期 | 验收点 |
| --- | --- | --- |
| [H01](../../../../docs/design/user-journey/group-feed.yaml#L113) 在设计评审群提及助手并发出问题 | Alice 输入 @，从候选成员中选择 Research 和 Code，再发出提问。 | 候选列表显示当前会话中可提及的人和助手。输入名字可以缩小列表。 选中的 @名称在输入区和已发送气泡中使用提及样式；其余正文保持普通样式。 Research、Code 和小周的三条回复按顺序留在群里。 候选能找到小周、Research 和 Code；点选或用键盘选择后可继续输入。 提及后修改其余文字，发送结果仍对应选中的成员。邮箱正文不触发成员列表。 Alice 的问题与三条回复各出现一次，作者正确。 |
