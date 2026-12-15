# 09　飞书接入与收发

[总目录](../README.md)　[交互表](../index.html)　[双机操作](../evidence/RUN.md)　[补测方法](../evidence/REPLAY.md)

测试群和私聊，两版共四轮均收到回复。重连历史补读被拒。

| 范围 | 操作数 | 对 | 错 | 没有 |
| --- | --- | --- | --- | --- |
| 界面合计 | 23 | 20 | 1 | 2 |
| 双机原环境 | 16 | 13 | 1 | 2 |
| 临时样本 | 7 | 7 | 0 | 0 |

下载 [交互表](../index.html) 并在浏览器中按操作编号搜索，点“查看证据”可看当次回执。AG、BG、XG、YG 为浏览器记录，AD、BD、XD、YD 为命令行、日志或独立后台查询。全大写的补测编号及来源见 [补测说明](../evidence/REPLAY.md)。同一组回执可能涉及多个动作。

## 能做

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-l01-1"></a>`L01.1` | 对 · 查看平台接入并选择添加方式 | A 在设备设置看到接入列表为空，点添加后既能新建也能使用已有应用。 | adapter.list 200，初始 0 个应用。 | 双机测试环境<br>AG04509、AG04510、AG04574、AD00206 | [#272](../evidence/REFERENCES.md#ref-272) [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-l02-1"></a>`L02.1` | 对 · 打开已有应用配置并拦住空表单 | 选择“使用已有应用”，出现名称、App ID 和密码输入框，留空无法开始。 | 空表单没有提交 adapter.register。 | 双机测试环境<br>AG04574、AG04576 | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-l02-2"></a>`L02.2` | 对 · 通过“使用已有应用”保存一条本机接入 | 在临时环境填写合成的应用标识与测试串。点击开始添加，列表从 0 变为 1，未自动启动。 | adapter.register 200，adapter.list 读到 configured=true、processRunning=false。未向飞书验证凭据。 | 独立临时样本<br>TEMPAPP、ADAPTERLAB | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l02-3"></a>`L02.3` | 对 · 刷新后找回手工登记的应用 | 在临时环境重载再开平台接入，列表仍有同一条，保持离线。 | adapter.list 读回 1 条，desired=false。 | 独立临时样本<br>TEMPAPP | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l02-4"></a>`L02.4` | 对 · 再次登记同名应用时防止重复 | 用相同名称和另一条测试串点击添加，界面显示重复提示，列表仍只有一条。 | adapter.register 500，业务码 ADAPTER_EXISTS。独立列表核对数量。 | 独立临时样本<br>TEMPAPP、ADAPTERLAB | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l02-5"></a>`L02.5` | 对 · 遮住已有应用的密码输入和回显 | 输入框为密码框。提交后页面文字里没有完整测试串。 | 成功与重复登记的返回体、独立列表都不含测试串。 | 独立临时样本<br>TEMPAPP | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l03-1"></a>`L03.1` | 对 · 通过向导发起新应用授权 | A 选择创建新应用，点开始和刷新，打开平台授权页。 | adapter.onboard.begin 200。开始前没有旧操作，开始后可查到新流程。 | 双机测试环境<br>AG06057、AG06073、AG06074、AG06075、AG06108、AG06110、AG06127、AG06204 | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-l04-1"></a>`L04.1` | 对 · 完成真人授权并看到新应用 | 操作者创建测试应用并拉进测试群。A 返回后显示已添加、离线。 | adapter.onboard.operation 200，列表 0 → 1，已登记，未绑定，未启动。 | 双机测试环境<br>AD00206、AG06127、AG06204、AD00311、AG06279、AD00329 | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-l05-1"></a>`L05.1` | 对 · 刷新飞书权限 | 在应用详情点刷新权限，显示已就绪。 | adapter.authorization.status 200，此时还未分配 Agent。 | 双机测试环境<br>AD00311、AG06291、AG06323、AG06324、AG06326 | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-l06-1"></a>`L06.1` | 对 · 把测试应用绑定到自己的 Agent | 通讯录 → 编辑 → 成员 → 添加平台接入 → 选测试应用 → 检查并发布。 | adapter.routes.list、agent.cell.update 200。独立读到已绑定，版本 r8、3 名成员、接入存在，Agent 在线。 | 双机测试环境<br>AG06352、AG06371、AG06377、AG06378、AG06404、AG06406、AG06410、AG06423、AG06424、AD00313、AD00316 | [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#625](../evidence/REFERENCES.md#ref-625) [#706](../evidence/REFERENCES.md#ref-706) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-l07-1"></a>`L07.1` | 对 · 启动并确认机器人在线 | 由本机设置打开平台接入，选应用并启动，稍后详情显示在线。 | adapter.start 200，starting 后变为 online，进程在运行。 | 双机测试环境<br>AG06495、AG06500、AG06501、AG06504、AD00318、AD00320、AG06521、AG06526 | [#509](../evidence/REFERENCES.md#ref-509) [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-l08-1"></a>`L08.1` | 对 · 在飞书测试群 @ 机器人收到回复 | 操作者在测试群点名，实收“群测收到731”。 | 原消息与回复目标摘要均为 715d2b59d363，平台 code 0，耗时 5.003 秒。 | 双机测试环境<br>AD00329、AD00331 | [#538](../evidence/REFERENCES.md#ref-538) [#540](../evidence/REFERENCES.md#ref-540) [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-l09-1"></a>`L09.1` | 对 · 私聊飞书机器人收到回复 | 操作者在私聊实收“私聊收到268”，没有发回群里。 | 目标摘要 a32d2d0f3a62 对上原消息，平台 code 0，耗时 2.522 秒。 | 双机测试环境<br>AD00330、AD00332、AD00331 | [#538](../evidence/REFERENCES.md#ref-538) [#540](../evidence/REFERENCES.md#ref-540) [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-l10-1"></a>`L10.1` | 对 · 升级后自动恢复飞书接入 | A 升到 #883 后重新打开，没有重加应用或重新授权。 | adapter.list 证实同一项，已配置、已绑定、预期运行、实际在线。 | 双机测试环境<br>AD00336、AD00342、AG08182、AD00344、AD00351、AD00385、AD00436 | [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-l14-1"></a>`L14.1` | 对 · 升级后在原测试群再次 @ | 操作者收到“群883”。 | 入站与回复目标同为 c11b110ee118，平台 code 0，6.012 秒。 | 双机测试环境<br>AD00436、AD00441 | [#529](../evidence/REFERENCES.md#ref-529) [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l15-1"></a>`L15.1` | 对 · 升级后在原私聊再次问答 | 操作者收到“私883”。 | 入站与回复目标同为 f5cc68f4459e，平台 code 0，3.175 秒。与群来源不同。 | 双机测试环境<br>AD00436、AD00442 | [#529](../evidence/REFERENCES.md#ref-529) [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l12-1"></a>`L12.1` | 对 · 查看平台身份列表 | 打开测试接入详情，看到同步平台身份按钮和一行记录。 | 查询返回 200、1 行。本次没有发同步请求。 | 双机测试环境<br>LARKDETAIL<br>AG06324、AD00329、AD00330 | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l13-1"></a>`L13.1` | 对 · 在编辑器解除一个临时飞书接入绑定 | 对隔离样本中的预置绑定，在共享编辑器实际执行解绑。未动正在使用的机器人。 | 真实 CLI、浏览器和 daemon 的解绑验收通过，平台侧没有真实撤权。 | 独立临时样本<br>LARKLAB | [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#625](../evidence/REFERENCES.md#ref-625) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l13-3"></a>`L13.3` | 对 · 从本机配置中删除已登记的离线接入 | 在临时应用详情点“删除接入”，核对范围并确认删除，刷新后列表仍为 0。正式测试机器人保留。 | management.adapter.remove.preview 和 remove 均为 200，adapter.list 由 1 变 0。只删本机配置，不涉及飞书站点撤权。 | 独立临时样本<br>TEMPAPP、ADAPTERLAB | [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#625](../evidence/REFERENCES.md#ref-625) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l13-4"></a>`L13.4` | 对 · 看到删除范围后取消，保留接入 | 临时接入的确认框说明仅移除本机配置，点取消后仍留一条。 | 取消时只发出预览。两次预览合计只确认删除一次。 | 独立临时样本<br>TEMPAPP | [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#625](../evidence/REFERENCES.md#ref-625) [#883](../evidence/REFERENCES.md#ref-883) |

## 操作失败或返回错误结果

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-l16-1"></a>`L16.1` | 错 · 网关重连后补读飞书历史 | 接入显示在线，实时群聊、私聊都能用，但同一会话历史补读 4 次被拒绝。 | adapter.reconcile.chat_blocked，平台码 230027。没有返回具体缺少的权限名，未据此推断有消息丢失。 | 双机测试环境<br>AD00385、AD00441、AD00442、AD00443 | [#529](../evidence/REFERENCES.md#ref-529) [#545](../evidence/REFERENCES.md#ref-545) [#883](../evidence/REFERENCES.md#ref-883) |

## 该入口没有这项功能

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-l11-2"></a>`L11.2` | 没有 · 在平台接入页把测试群新建为推送目标 | 应用详情有同步、删除、权限与启停，没有新建路由。编辑 Agent 的推送目标只有“默认路由”，实际没有设置默认值。 | CLI 能在独立测试样本添加路由。真实应用后台能列出群，界面没有把候选变成路由的入口。 | 双机测试环境<br>PUSHOPTIONS、PUSHCANCEL、LARKDETAIL、RTCAND、ROUTETYPES、ROUTECODE、ADAPTERLAB<br>AG06410、AG06411、AD00329、AD00330 | [#272](../evidence/REFERENCES.md#ref-272) [#538](../evidence/REFERENCES.md#ref-538) [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l11-3"></a>`L11.3` | 没有 · 从当前空路由列表把收件人由群改为私聊 | 编辑器只有默认项，没有出现已来过消息的私聊或群。已取消，没有修改正在用的连接。 | 后台知道两种会话。没有现成路由可切换，临时样本能设置默认路由。 | 双机测试环境<br>PUSHOPTIONS、PUSHCANCEL、RTCAND、ROUTETYPES、ADAPTERLAB<br>AG06410、AG06411、AD00329、AD00330 | [#272](../evidence/REFERENCES.md#ref-272) [#538](../evidence/REFERENCES.md#ref-538) [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |

## 只在后台验证

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-l11-1"></a>`L11.1` | 对 · 让后台列出可用的目标会话 | 在同一应用读取候选，能区分测试群与私聊。此项仅测后台。 | adapter.routes.candidates 有 1 个 group 和 1 个 p2p。现有路由数为 0。 | 仅后台对照<br>RTCAND、ROUTETYPES<br>AG06410、AG06411、AD00329、AD00330 | [#272](../evidence/REFERENCES.md#ref-272) [#538](../evidence/REFERENCES.md#ref-538) [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |

## 没有实际执行，另列所需条件

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-l02-6"></a>`L02.6` | 未执行 · 让手工登记的已有应用连接真实飞书 | 唯一真实测试应用走的是新建向导。另测的手工登记使用合成数据，只能验证本机保存。 | 需要一份可供单独接入的已有测试应用。正在运行的机器人没有重复登记。<br>对照　隔离环境已实际保存、重载和删除本机配置，重复登记会被拒绝。 | 未执行的操作<br>TEMPAPP、ADAPTERLAB | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l11-4"></a>`L11.4` | 未执行 · 没有收到提问时主动推送到飞书测试群 | 此前 4 条是收到提问后回复。没有主动外发。 | 需要单独确认发往专用测试群的 1 条外发。当前无已配置路由。<br>对照　临时 CLI 能添加路由，真实应用只有候选，未设置路由。 | 未执行的操作<br>RTCAND、ADAPTERLAB | [#272](../evidence/REFERENCES.md#ref-272) [#538](../evidence/REFERENCES.md#ref-538) [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l11-5"></a>`L11.5` | 未执行 · 离线时发消息，恢复后核对是否补发 | 没有让在线测试机器人离线，也未投放离线消息。 | 需要一次允许短暂停用的测试窗口。历史补读报错单列。<br>对照　真实补读历史已被拒绝四次。没有投放离线消息。 | 未执行的操作<br>ADP887 | [#272](../evidence/REFERENCES.md#ref-272) [#538](../evidence/REFERENCES.md#ref-538) [#545](../evidence/REFERENCES.md#ref-545) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#529](../evidence/REFERENCES.md#ref-529) [#883](../evidence/REFERENCES.md#ref-883) [#887](../evidence/REFERENCES.md#ref-887) |
| <a name="op-l12-2"></a>`L12.2` | 未执行 · 手动同步飞书租户身份 | 未点击涉及租户通讯录的同步操作。 | 需要可限定读取范围的测试租户。仅查看已有记录不涉及批量同步。<br>对照　模拟平台由真实本地 HTTP 同步，身份列表从 0 到 12。 | 未执行的操作<br>ADAPTERLAB | [#509](../evidence/REFERENCES.md#ref-509) [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-l13-2"></a>`L13.2` | 未执行 · 在真实飞书平台撤销应用授权 | 保留唯一的测试机器人，没有在平台端撤权。 | 需要一个允许撤权的临时应用。<br>对照　取消操作能收回临时工作进程，未撤销飞书站点授权。 | 未执行的操作<br>ADP887 | [#569](../evidence/REFERENCES.md#ref-569) [#617](../evidence/REFERENCES.md#ref-617) [#625](../evidence/REFERENCES.md#ref-625) [#887](../evidence/REFERENCES.md#ref-887) |

## 设计来源和原编号

[该模块的原型对照](../../../../docs/design/gui-demo-audit-2026-12-11/device.md)　[原型](../../../../docs/design/gui-v4-handoff-2026-12-05/prototype/mobe-prototype-v4.html)　[交互裁定](../../../../docs/design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md)。下表保留原来组合在一起的操作目标，分解后的判断见上表。

| 原编号 | 原目标或验收问题 | 当前明细 |
| --- | --- | --- |
| L01 查看接入列表和添加入口 | 从当前设备进入平台接入，选择创建或已有应用。 | [L01.1](#op-l01-1) |
| L02 使用已有应用 | 能通过 App ID 和密钥登记应用。 | [L02.1](#op-l02-1) [L02.2](#op-l02-2) [L02.3](#op-l02-3) [L02.4](#op-l02-4) [L02.5](#op-l02-5) [L02.6](#op-l02-6) |
| L03 启动创建飞书应用 | 从 GUI 发起平台授权，能看到进度和可操作的授权入口。 | [L03.1](#op-l03-1) |
| L04 真人授权与登记完成 | 授权后应用出现在本机，清楚区分已登记和运行中。 | [L04.1](#op-l04-1) |
| L05 检查飞书权限 | 查看接入的授权情况，刷新能够反映最新状态。 | [L05.1](#op-l05-1) |
| L06 把平台加入 Agent 的 Cell | 在 Agent 的成员编辑中选择受理该平台的入口，发布后能独立核对。 | [L06.1](#op-l06-1) |
| L07 启动机器人并确认在线 | 启动已授权、已绑定的应用，最终达到在线。 | [L07.1](#op-l07-1) |
| L08 真实飞书群 @ 回复 | 测试群内点名机器人，机器人回复正确群消息。 | [L08.1](#op-l08-1) |
| L09 真实飞书私聊回复 | 私聊同一个机器人，在对应的私聊收到单独答复。 | [L09.1](#op-l09-1) |
| L10 升级后接入自恢复 | 升级并重新启动进程后保留绑定，恢复在线。 | [L10.1](#op-l10-1) |
| L14 升级后飞书群里点名 | 保留既有群和机器人，升级后不重新注册即可继续收发。 | [L14.1](#op-l14-1) |
| L15 升级后飞书私聊 | 在原私聊提问，收到对应回答且不串群。 | [L15.1](#op-l15-1) |
| L11 主动推送和目标会话选择 | 在 Cell 设置从哪个成员主动推送到指定飞书会话，接收方能核对来源。 | [L11.1](#op-l11-1) [L11.2](#op-l11-2) [L11.3](#op-l11-3) [L11.4](#op-l11-4) [L11.5](#op-l11-5) |
| L16 网关重连后的历史补读 | 接入恢复后能补查已知会话，补读受阻时仍能正常处理新消息。 | [L11.5](#op-l11-5) [L16.1](#op-l16-1) |
| L12 平台身份同步 | 按授权范围关联飞书侧会话与人员。 | [L12.1](#op-l12-1) [L12.2](#op-l12-2) |
| L13 取消授权、解绑与删除 | 管理员能取消未完成的授权，安全解绑或移除接入。 | [L13.1](#op-l13-1) [L13.2](#op-l13-2) [L13.3](#op-l13-3) [L13.4](#op-l13-4) |

## 命令行和后台核对方法

mobe 开头的是命令行，其余是本机后台方法和参数。模板中的变量仅代表隔离测试对象。实测结果、拒绝码和回执见上表。命令参数见交互表中对应操作的“如何核对后台”。

| 操作 | 先后顺序 | 命令或后台方法 |
| --- | --- | --- |
| [L11.2](#op-l11-2) | 独立样本的路由，使用样本创建的测试接入和合成目标。没有修改在线飞书或向外发送 | `mobe adapter route add "$APP" "$ROUTE=$TEST_CHAT" --json` |
