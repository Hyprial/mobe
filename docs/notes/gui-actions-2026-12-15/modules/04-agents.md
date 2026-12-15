# 04　Agent 与 Cell

[总目录](../README.md)　[交互表](../index.html)　[双机操作](../evidence/RUN.md)　[补测方法](../evidence/REPLAY.md)

能创建、保存成员和连接。单独改入口不生效，两个 Pi 成员没能启动。

| 范围 | 操作数 | 对 | 错 | 没有 |
| --- | --- | --- | --- | --- |
| 界面合计 | 27 | 16 | 8 | 3 |
| 双机原环境 | 25 | 15 | 8 | 2 |
| 临时样本 | 2 | 1 | 0 | 1 |

下载 [交互表](../index.html) 并在浏览器中按操作编号搜索，点“查看证据”可看当次回执。AG、BG、XG、YG 为浏览器记录，AD、BD、XD、YD 为命令行、日志或独立后台查询。全大写的补测编号及来源见 [补测说明](../evidence/REPLAY.md)。同一组回执可能涉及多个动作。

## 能做

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-a01-1"></a>`A01.1` | 对 · 在通讯录按名称和职责创建 Agent | B 点新建 → 创建 Agent，保留默认成员后提交。通讯录新增了该 Agent。 | agent.create 和 agent.cell.update 均为 200。agent.cell.get 查到一个默认成员。 | 双机测试环境<br>BG00933、BG01011、BG01013、BG01032、BD00067 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a03-1"></a>`A03.1` | 对 · 创建时另加 Claude Code 成员并保存模型 | A 增加一个成员，指定测试模型后提交。成员和模型确实写入。 | 创建、更新及 agent.model.configure 均为 200，版本 r4 有两个成员。 | 双机测试环境<br>AG02121、AG02123、AG02125、AG02127、AG02191、AD00092 | [#605](../evidence/REFERENCES.md#ref-605) [#706](../evidence/REFERENCES.md#ref-706) [#714](../evidence/REFERENCES.md#ref-714) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a04-1"></a>`A04.1` | 对 · 把默认成员改为 Claude Code 并设为入口 | A 在成员页改运行器，设为入口后发布。 | agent.model.status 与成员配置一致，绑定 finalized，最终版本 r7。 | 双机测试环境<br>AG02533、AG02545、AG02546、AG02547、AG02549、BG01593、BG01615、BG01617、AD00210、AD00212、AD00216、BD00197 | [#605](../evidence/REFERENCES.md#ref-605) [#706](../evidence/REFERENCES.md#ref-706) [#714](../evidence/REFERENCES.md#ref-714) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a04-2"></a>`A04.2` | 对 · 把默认成员改为 Pi | B 编辑默认成员，发布后能重新读到 Pi。 | 从已保存的 Cell 配置读回本次修改。 | 双机测试环境<br>AG02533、AG02545、AG02546、AG02547、AG02549、BG01593、BG01615、BG01617、AD00210、AD00212、AD00216、BD00197 | [#605](../evidence/REFERENCES.md#ref-605) [#706](../evidence/REFERENCES.md#ref-706) [#714](../evidence/REFERENCES.md#ref-714) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a05-1"></a>`A05.1` | 对 · 从通讯录启用已配置的 Claude Code | A 点启用，随后设备页出现一个运行实例，原助手可以回答。 | agent.list 后读为 online，另有真实问答记录。 | 双机测试环境<br>AG03003、AD00152、AD00170、AG04341、AD00216 | [#605](../evidence/REFERENCES.md#ref-605) [#610](../evidence/REFERENCES.md#ref-610) [#612](../evidence/REFERENCES.md#ref-612) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a06-1"></a>`A06.1` | 对 · 阻止从未信任的目录启动 Pi | B 在未确认工作目录时点启用，被拒绝。 | agent.start 500 HARNESS_LAUNCH_UNTRUSTED，未直接放行。 | 双机测试环境<br>BG01725、BG01727、BD00130、BD00132、BD00156 | [#605](../evidence/REFERENCES.md#ref-605) [#607](../evidence/REFERENCES.md#ref-607) [#612](../evidence/REFERENCES.md#ref-612) [#714](../evidence/REFERENCES.md#ref-714) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a07-1"></a>`A07.1` | 对 · 给一个 Agent 连续添加两个 Pi 成员 | B 连点两次添加 Pi 并配置模型，均成功。 | agent.cell.get 读到默认成员和两个新成员，共 3 人，版本 r4。 | 双机测试环境<br>BG04262、BG04264、BG04278、BG04280、BG04282、BG04376、BG04377、BG04380、BG04383、BG04385、BG04388、BD00280 | [#272](../evidence/REFERENCES.md#ref-272) [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a07-2"></a>`A07.2` | 对 · 取消“创建后立即启动” | B 在运行页关闭开关，创建后保持离线。 | agent.list 为 offline。这个结果符合本次选择。 | 双机测试环境<br>BG04262、BG04264、BG04278、BG04280、BG04282、BG04376、BG04377、BG04380、BG04383、BG04385、BG04388、BD00280 | [#272](../evidence/REFERENCES.md#ref-272) [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a08-1"></a>`A08.1` | 对 · 保存“完成后交给”连接 | B 从第一个 Pi 连到第二个，选择完成后交给并保存。 | cell.connections 读到从 harness 到 harness-2 的 done。 | 双机测试环境<br>BG04284、BG04285、BG04297、BG04343、BG04344、BG04362、BD00299、BD00302 | [#272](../evidence/REFERENCES.md#ref-272) [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a09-1"></a>`A09.1` | 对 · 另存“需要帮助时问”连接 | 再加一条求助连接，预览能同时看到两条。 | r4 和 r5 各有一条 ask 和一条 done。 | 双机测试环境<br>BG04345、BG04359、BG04360、BG04361、BG04362、BD00280、BD00302 | [#272](../evidence/REFERENCES.md#ref-272) [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a10-1"></a>`A10.1` | 对 · 未接平台时禁用“推送给你” | 未接飞书的 B 端该选项灰显，另外两项可以选择。 | 在已接飞书的 A 打开相同位置，“推送给你”可选。 | 双机测试环境<br>PUSHOPTIONS、PUSHCANCEL<br>BG04328、BG04362、BD00299 | [#272](../evidence/REFERENCES.md#ref-272) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-a12-1"></a>`A12.1` | 对 · 同时修改职责和入口并保存 | 保留入口选择，再改职责就能提交，两项均写入。 | agent.cell.update 200，r5 的 entry 为 harness，快照 active。进程仍离线。 | 双机测试环境<br>BG04732、BG04734、BG04746、BG04747、BG04750、BD00302 | [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a14-1"></a>`A14.1` | 对 · 离线时阻止试聊并保留编辑页 | B 在发布前后点试聊都提示暂不可用，留在编辑页，没有误发。 | agent.list 持续为 offline。 | 双机测试环境<br>BG04413、BG04420、BG04776、BG04778、BG04789、BD00305 | [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a16-1"></a>`A16.1` | 对 · 在线时从编辑页打开试聊 | B 点试聊进入原单聊，能看旧消息，输入框带有示例但未自动发送。 | 原会话中能读到 BLOC14 和回答。 | 双机测试环境<br>BD00156、BG05731、BG05734、BG05740、BG05743、BG05764、BG05970 | [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a17-1"></a>`A17.1` | 对 · 修改显示名称并保留原身份 | B 改名后，通讯录和添加群成员时都显示新名。 | agent.rename 200。displayName 改变，Agent ID 摘要 bf5c7bc8d359 与原值一致，仍有 3 位成员。 | 双机测试环境<br>BG05679、BG05704、BG05707、BG05711、BD00330、BG06591 | [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a01-2"></a>`A01.2` | 对 · 创建请求发出后丢失回执，防止重复新建 | 临时样本丢弃一次已成功创建的响应，再进创建页并刷新，通讯录只有一条。 | 代理记录 agent.create 只有 1 次，独立列表命中 1 条。 | 独立临时样本<br>LOSSLAB | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#706](../evidence/REFERENCES.md#ref-706) [#883](../evidence/REFERENCES.md#ref-883) |

## 操作失败或返回错误结果

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-a02-1"></a>`A02.1` | 错 · 使用默认配置创建并立即启用 | 能创建，但勾选启动后提示参数校验错误。新 Agent 停在离线状态。 | agent.start 只提交了 name，返回 400 INVALID_ARGUMENT。agent.list 确认 offline。 | 双机测试环境<br>BG01013、BG01014、BG01032、BD00067 | [#605](../evidence/REFERENCES.md#ref-605) [#607](../evidence/REFERENCES.md#ref-607) [#706](../evidence/REFERENCES.md#ref-706) [#714](../evidence/REFERENCES.md#ref-714) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a03-2"></a>`A03.2` | 错 · 加好模型后按勾选项立即启动 | A 勾了立即启动，页面显示配置结果未确认，没有运行。 | 已经保存配置。这次创建之后没有观察到 agent.start。 | 双机测试环境<br>AG02121、AG02123、AG02125、AG02127、AG02191、AD00092 | [#605](../evidence/REFERENCES.md#ref-605) [#706](../evidence/REFERENCES.md#ref-706) [#714](../evidence/REFERENCES.md#ref-714) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a05-2"></a>`A05.2` | 错 · 启用后当场看到是否已运行 | Agent 已运行，启用按钮只提示请求已发出，没有显示运行结果。转到设备页才看见在线。 | 后来确认已在线。这次没有取得启动 HTTP 的最终状态码。 | 双机测试环境<br>AG03003、AD00152、AD00170、AG04341、AD00216 | [#605](../evidence/REFERENCES.md#ref-605) [#610](../evidence/REFERENCES.md#ref-610) [#612](../evidence/REFERENCES.md#ref-612) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a11-1"></a>`A11.1` | 错 · 第一次只改入口成员后发布 | B 选第一个 Pi，界面已标为入口。两次点“检查并发布”都说没有改动。 | 没有发出更新。r4 的入口仍为空，快照 degraded。 | 双机测试环境<br>BG04662、BG04679、BG04680、BD00299、BG04692、BG04706、BG04709 | [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a12-2"></a>`A12.2` | 错 · 发布前列齐即将写入的变更 | 确认页只列职责，漏掉了实际提交的入口变更。 | 请求体包含 cell.entry，新版本也读到了它。 | 双机测试环境<br>BG04732、BG04734、BG04746、BG04747、BG04750、BD00302 | [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a13-1"></a>`A13.1` | 错 · 从通讯录启动有两个 Pi 成员的 Agent | B 点启用，提示参数校验错误，未开始运行。 | agent.start 400 INVALID_ARGUMENT。用 mobe agent start pi --name &lt;名称&gt; --member &lt;成员&gt; --headless --cwd &lt;测试目录&gt; --json -- --approve 分别指定两个成员，都得到 AGENT_NOT_FOUND。 | 双机测试环境<br>BG04826、BG04851、BG04852、BD00305、BD00319、BD00320、BD00321、BD00322、BG05677 | [#605](../evidence/REFERENCES.md#ref-605) [#607](../evidence/REFERENCES.md#ref-607) [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#714](../evidence/REFERENCES.md#ref-714) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a08-2"></a>`A08.2` | 错 · 启用两个 Pi 成员并让第一个完成后交给第二个 | 这次从启用就失败，第二个成员没有拿到任务。 | 连接已保存，但没有运行实例执行 done。不能据此判定已运行时的调度器有错。 | 双机测试环境<br>BG04284、BG04285、BG04297、BG04343、BG04344、BG04362、BD00299、BD00302、BG04826、BG04851、BG04852、BD00305、BD00319、BD00320、BD00321、BD00322、BG05677 | [#272](../evidence/REFERENCES.md#ref-272) [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#605](../evidence/REFERENCES.md#ref-605) [#607](../evidence/REFERENCES.md#ref-607) [#714](../evidence/REFERENCES.md#ref-714) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a09-2"></a>`A09.2` | 错 · 启用两个 Pi 成员并让第一个向第二个求助 | 同一个多成员 Agent 无法启用，没能发起求助。 | 连接已保存，流程在执行 ask 前中断。两次按成员启动均被拒绝。 | 双机测试环境<br>BG04345、BG04359、BG04360、BG04361、BG04362、BD00280、BD00302、BG04826、BG04851、BG04852、BD00305、BD00319、BD00320、BD00321、BD00322、BG05677 | [#272](../evidence/REFERENCES.md#ref-272) [#666](../evidence/REFERENCES.md#ref-666) [#706](../evidence/REFERENCES.md#ref-706) [#605](../evidence/REFERENCES.md#ref-605) [#607](../evidence/REFERENCES.md#ref-607) [#714](../evidence/REFERENCES.md#ref-714) [#880](../evidence/REFERENCES.md#ref-880) |

## 该入口没有这项功能

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-a06-2"></a>`A06.2` | 没有 · 在启用窗口确认工作目录并继续启动 Pi | 拒绝后没有选择目录和确认信任的下一步。 | CLI 能。仅在空测试目录执行 mobe agent start pi --name &lt;名称&gt; --headless --cwd &lt;测试目录&gt; --json -- --approve，随后收到回复。 | 双机测试环境<br>BG01725、BG01727、BD00130、BD00132、BD00156 | [#605](../evidence/REFERENCES.md#ref-605) [#607](../evidence/REFERENCES.md#ref-607) [#612](../evidence/REFERENCES.md#ref-612) [#714](../evidence/REFERENCES.md#ref-714) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-a15-1"></a>`A15.1` | 没有 · 浏览 Agent 资料库 | 点“资料库”只弹暂不可用提示。 | agent.library.list 两台机器均返回 METHOD_NOT_FOUND。 | 双机测试环境<br>UNAVAILABLE<br>AD00114、AD00133、BD00088、BD00107、AG02979、AD00394、BD00462 | [#608](../evidence/REFERENCES.md#ref-608) [#609](../evidence/REFERENCES.md#ref-609) [#834](../evidence/REFERENCES.md#ref-834) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-a15-2"></a>`A15.2` | 没有 · 在 Agent 编辑页上传头像图片 | 临时样本点编辑后能看到更换头像，但没有图片上传按钮或文件选择器。 | 头像分片上传接口均未开放。 | 独立临时样本<br>UNAVAILABLE<br>AD00116、AD00117、AD00118、AD00119、BD00090、BD00091、BD00092、BD00093、AD00396、AD00397、AD00398、AD00399、BD00464、BD00465、BD00466、BD00467 | [#608](../evidence/REFERENCES.md#ref-608) [#609](../evidence/REFERENCES.md#ref-609) [#272](../evidence/REFERENCES.md#ref-272) [#834](../evidence/REFERENCES.md#ref-834) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |

## 设计来源和原编号

[该模块的原型对照](../../../../docs/design/gui-demo-audit-2026-12-11/agents.md)　[原型](../../../../docs/design/gui-v4-handoff-2026-12-05/prototype/mobe-prototype-v4.html)　[交互裁定](../../../../docs/design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md)。下表保留原来组合在一起的操作目标，分解后的判断见上表。

| 原编号 | 原目标或验收问题 | 当前明细 |
| --- | --- | --- |
| A01 仅输入名称与职责创建 Agent | 在通讯录中新建个人 Agent，能在本机被检索和修改。 | [A01.1](#op-a01-1) [A01.2](#op-a01-2) |
| A02 保留默认设置后自动启用 | 创建时若立即启动条件不足，应提前告知用户需要的配置。 | [A02.1](#op-a02-1) |
| A03 新建时添加 Claude Code 并选模型 | 保存选择的模型并给出可信的配置结果，按启动选项继续。 | [A03.1](#op-a03-1) [A03.2](#op-a03-2) |
| A04 编辑默认成员并持久化模型 | 选择运行器和模型，发布后再读取绑定信息。 | [A04.1](#op-a04-1) [A04.2](#op-a04-2) |
| A05 通讯录快捷启用 Claude Code | 开启后用户应得到与运行状态一致的答复。 | [A05.1](#op-a05-1) [A05.2](#op-a05-2) |
| A06 从未信任的工作目录启用 Pi | 在界面内确认受信工作目录并启动已配置的成员。 | [A06.1](#op-a06-1) [A06.2](#op-a06-2) |
| A07 添加两个 Pi 成员，创建时保持停用 | 同一 Agent 能配置两个可区分的运行成员，并能选择暂不启动。 | [A07.1](#op-a07-1) [A07.2](#op-a07-2) |
| A08 配置“完成后交给” | 在两个成员之间保存从执行者到后续处理者的单向连接。 | [A08.1](#op-a08-1) [A08.2](#op-a08-2) |
| A09 配置“需要帮助时问” | 同一对成员能另外设置求助路径，保留已有连接。 | [A09.1](#op-a09-1) [A09.2](#op-a09-2) |
| A10 没有平台接入时配置推送 | 可区分可以连接的成员、平台和缺少的前提。 | [A10.1](#op-a10-1) |
| A11 第一次单独指定入口成员 | 多成员 Agent 第一次选入口后可独立发布。 | [A11.1](#op-a11-1) |
| A12 同时修改入口和职责时的确认清单 | 确认页列出所有会发布的变更。 | [A12.1](#op-a12-1) [A12.2](#op-a12-2) |
| A13 多成员启用与实际流转 | 选好入口并启动后，消息能驱动成员间的求助和交接。 | [A13.1](#op-a13-1) [A08.2](#op-a08-2) [A09.2](#op-a09-2) |
| A14 离线时在编辑页试聊 | 用户可从编辑页打开会话，或知道为什么无法试聊。 | [A14.1](#op-a14-1) |
| A15 查看 Agent 资料库 | 打开资料库，列出可用资料。 | [A15.1](#op-a15-1) [A15.2](#op-a15-2) |
| A16 在线 Agent 从编辑页发起试聊 | 不中断原会话进入试聊，可自行决定是否发送。 | [A16.1](#op-a16-1) |
| A17 修改 Agent 显示名称 | 更改可见名称，同时保留成员、独立标识和已有配置。 | [A17.1](#op-a17-1) |
| U10 上传头像图片 | 选择图片并完成上传与展示。 | [A15.2](#op-a15-2) |

## 命令行和后台核对方法

mobe 开头的是命令行，其余是本机后台方法和参数。模板中的变量仅代表隔离测试对象。实测结果、拒绝码和回执见上表。命令参数见交互表中对应操作的“如何核对后台”。

| 操作 | 先后顺序 | 命令或后台方法 |
| --- | --- | --- |
| [A06.2](#op-a06-2) | B 只在已核对的空测试仓库确认工作目录。最后的参数仅用于该次 Pi 对照 | `mobe agent start pi --name "$AGENT" --headless --cwd "$EMPTY_TEST_REPO" --json -- --approve`<br>`mobe agent list --json` |
| [A13.1](#op-a13-1) | B 用两个测试成员名分别对照。启动被拒绝 | `mobe agent start pi --name "$AGENT" --member "$MEMBER" --headless --cwd "$EMPTY_TEST_REPO" --json -- --approve` |
| [A15.1](#op-a15-1) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `agent.library.list (limit, name)` |
| [A15.2](#op-a15-2) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `avatar.image.read (imageId)`<br>`avatar.image.upload.append (dataBase64, offset, uploadId)`<br>`avatar.image.upload.begin (bytes, contentType, idempotencyKey, sha256)`<br>`avatar.image.upload.commit (uploadId)` |

## 关联的设计场景

| 来源 | 操作预期 | 验收点 |
| --- | --- | --- |
| [J04](../../../../docs/design/user-journey/member-agent-handoff.yaml#L60) 引用 Research 的结论，再让 Code 接力 | 小周在群内选中 Research 的原回答 M1，提及 Code，写“基于这个方案估算实现成本”。小周不用复制或复述方案。 | Code 在同一群发出估算 M2。例如“共享 blackboard 用 Postgres 一张表就够，预计 2 天。” |
