# #1308 从核验入组到通讯录私聊

2026-12-20 · READY FOR REVIEW · [反馈 #1308](https://github.com/Hyprial/mobe/issues/1308) · [集成 #1402](https://github.com/Hyprial/mobe/pull/1402)

## 结论与决定

从组织通讯录发起真人私聊需要登录账号的成员证明。普通 v3 邀请只登记设备。即使两端都看到成员，等待十分钟或重新读取名册也不能补签证明。刷新后仍未核验时，保留禁用状态，并显示可行的核验路径。

按本期范围保留原组织，双方另用新组织。确认加入前，可取消普通邀请并索取账号核验邀请。若管理设备已开放申请，申请人也可用组织地址在网页上申请加入。没有迁移旧席位、按昵称推测账号、要求退组或自动发信。完整操作见[邀请指南](../../guides/migration-org-invite-v3.md)。

| 反馈验收项 | 操作与实际结果 |
| --- | --- |
| 提供可完成的核验路径 | PASS。新组织经网页地址申请成功。另一个新组织经 CLI 兑换账号核验邀请成功。 |
| 申请人从通讯录发起真人私聊 | PASS。申请人先发，所有者回一条。逐一核对收发方向、正文、消息编号、重开后的份数和发送端设备回执。 |
| 不绕过身份检查 | PASS。普通邀请组织在双方重新读取后仍无私聊按钮，切回核验组织才恢复。切换与读回未引起额外发送。 |

验收人是本轮执行测试的开发代理。反馈者现场复验和产品视觉签收仍为 UNKNOWN。设备确认不证明对方本人已读。

## 环境与版本

- 基线 `304d748acc6c3b1f0054676a3169e3c68e773e15`。分支 `intg/verified-chat-1308`。
- macOS 上的 A 与 Linux 上的 B 使用不同的账号。Linux 上另有独立目录 J，与 A 为同一账号。三份隔离 home、真实 daemon 和独立浏览器会话。B 和 J 的界面由各自 Linux 会话服务提供，浏览器通过本地隧道访问。使用真实账号服务和隔离测试组织。没有改日常账号或共享登录文件。
- 最终双向私聊和 Agent 首发均使用 `460659037e51778dd628ab1afbf7cea9d053e81d` 对应的产品代码和构建资源。到合入 #1418 的 `f9a11ec2e` 只增加契约说明。后续 `4300cd326` 只更新 HTTP 投影测试。分层实测另列版本，不能当作所有步骤都在同一份安装包重跑。
- 检查结果用临时样本序号说明，身份和消息编号仅在本地比较。未提交邀请、账号、设备标识、正文、原始网络日志或登录凭据。

## 实测步骤

1. **普通邀请和预览。** 在组织甲用普通邀请入组，成员名册可见，读取仍缺少账号证明。组织页、通讯录均不提供给未核验成员发消息的操作。普通邀请预览会在确认按钮前说明设备登记的限制。在另一个新组织用未兑换的邀请验证带引号和尾斜杠的链接，取消后没有入组。早先一个链接在网络中断后核对返回 `SERVICE_UNAVAILABLE`，没有重复兑换。带尾斜杠的复测版本为 `ecef8d066`。
2. **核验邀请。** A 侧签发曾遇到服务容量限制，未把它记为成功。改用 B 在组织乙签发新的账号核验邀请。A 和 J 分别经正式 CLI 兑换各自的邀请，等待后查询原申请。核对两名成员、三台设备、唯一管理设备以及相同账号的两台设备归属。重启三个隔离环境后结果一致。`e10b8e009` 上双方从通讯录各发送一次，两条都得到 `fetched / ACK_RECEIVED`，重开后编号相同且各一份。核验邀请在网页预览仍失败，跟踪 [#1132](https://github.com/Hyprial/mobe/issues/1132)。本次网页核验走下一条路线。
3. **网页申请。** B 在全新组织丁开启接受申请，A 在「加入或创建组织」里选「申请加入」，粘贴该组织地址。界面两次显示 `REQUEST_PENDING`，倒计时后查询原申请，最终成功。核对同一组织、两个账号、两台设备、双方成员身份后恢复关闭接受申请。这个过程没有使用普通邀请替代账号证明。
4. **从通讯录发起。** 最终版本上 A 和 B 在丁的通讯录选择对方。A 发样本 27，B 收到原件后发样本 28。两次点击各产生一次 `message.send`，HTTP 200，用时分别为 15.552 秒和 12.712 秒。最初状态仍在等待，通过原编号只读查询，两条最终均为 `fetched / ACK_RECEIVED`。未因等待而重发。两端先切离再从通讯录打开同一人，逐条核对 CLI 历史和界面，收发方向对应、正文和编号相同且各一份。记录期间两个浏览器各有三次导航取消，没有 HTTP 或控制台错误。
5. **隔时重查。** 距互发超过 14 分钟，再切回甲，分别点「重新读取成员身份」，双方仍显示核验提示且发消息按钮为零。切回丁，从通讯录重开对方。两边两条原消息仍各一份，编号和首次回执一致。两条记录各有一份设备确认，整个切换和核对过程没有 `message.send`。
6. **Agent 对照。** 在乙核对三台设备和两个账号。A 的专用已发布 Agent 通过已认证的会话和正式 CLI，未显式给操作键，主动向 B 的真人账号发送样本 18。B 用 CLI 和浏览器确认收件，重开后仍只有一条，发件身份、目标、正文、消息编号相符。发送端按编号查询到设备确认。使用模拟的模型提供方驱动 Agent 进程，CLI、身份绑定、存储及双机传输为真实路径。该项不代替 #1254 的跨设备回信和历史验收。

## 修前证据与变更边界

| 子 PR | 修前 | 修后与独审 |
| --- | --- | --- |
| [#1401](https://github.com/Hyprial/mobe/pull/1401) | 真人发信误查平台回执。无可用回执时未入队，同操作键还可能返回旧编号。新增两例先失败。 | 只对适用的 Agent 发信查旧回执。11 文件 200 过。[独审](https://github.com/Hyprial/mobe/pull/1401#pullrequestreview-6427988962) |
| [#1403](https://github.com/Hyprial/mobe/pull/1403) | 收件端已显示一份，发件端仍在等待。一次回复处理耗时 20.741 秒，原查询只等 5 秒。 | 先按消息中的空间筛选候选，再验证组织和设备。等待上限沿用名册读取预算。674 过。[独审](https://github.com/Hyprial/mobe/pull/1403#pullrequestreview-6428033714) |
| [#1408](https://github.com/Hyprial/mobe/pull/1408) | 应用单测通过后，跨机 Agent 首发仍返回 `SUBMIT_OUTCOME_UNKNOWN`。追到 IPC 自动补键。独审另发现显式空键、空串与 null 边界，补测 8 败。 | 给新会话隐式请求分配独立编号，重连沿用同一编号，显式键及原有记录仍查原回执。无效显式键拒绝，编号不授予权限。焦点 14 过，扩大 1,300 过、6 项 Windows 跳过。[复审](https://github.com/Hyprial/mobe/pull/1408#pullrequestreview-6428136163) |
| [#1415](https://github.com/Hyprial/mobe/pull/1415) | 普通邀请没有说明限制，`MEMBER_UNKNOWN` 会盖住后续操作，带尾斜杠的邀请漏提示。三轮分别新增 6、3、2 项失败。 | 预览、重读与错误提示说明下一步，保留原诊断。17 文件 327 过。[复审](https://github.com/Hyprial/mobe/pull/1415#pullrequestreview-6428397327) |
| [#1418](https://github.com/Hyprial/mobe/pull/1418) | 丁的样本 26 光核对目标就用了 19.719 秒，超过 15 秒，发送未派发，两端历史均无此条。没有重发原样本。 | HTTP 核验与派发共享 90 秒，直接 IPC 未覆盖时同样默认 90 秒，生成客户端预留 10 秒。HTTP 和 IPC 三组测试分别有 55、444、83 项通过，客户端 94 过，集合有重叠。[复审](https://github.com/Hyprial/mobe/pull/1418#pullrequestreview-6428473735) |

消息时限按方法声明，适用于所有 `message.send`，因此其他目标的调用也可能等待更久。核验与派发不各占一份预算。授权绑定未变时，读目录失败或未核验返回 `TARGET_UNRESOLVED`，核验前已经没有时间或成功核验后没有剩余时间返回 `HTTP_TIMEOUT`，两者均未派发。派发后未获确认时按原编号核对，不能据此重复写入。

## 界面与测试记录

- 变更号 #1308，研发负责角色为 GUI 维护者，面向同一套共享 Web 组件。预览、正式网页和原生壳沿用 `gui/src/features/org/impl/entry/OrgDialogView.tsx` 和 `overview/MemberChatRecovery.tsx`。前者通过现有组织入口控制器判断提示，后者由组织页及通讯录共同使用。没有新增样式、请求来源、预览专用页面或浏览器自报身份。
- 普通邀请预览用既有 Notice，在确认按钮上用 `aria-describedby` 关联提示。只在可用时显示申请加入的指引。核对中保留加载状态，失败保留恢复入口，未核验不出现可点击的私聊操作。真实 Chrome 宽度 1440 和 390 的预览均有提示且未横向溢出。屏幕阅读器和纯键盘全程 UNKNOWN。
- `uv run pytest -q tests/daemon/transport/inbox/test_direct_peer.py tests/daemon/transport/inbox/test_agent_direct.py tests/kernel/ipc/test_transport.py` 对应私聊、隐式键和重连覆盖。各层精确命令和审核记录见上表链接，分组结果不累加。
- `npm --prefix gui run build`、`npm --prefix gui run client:reference:check` 和 `npm --prefix gui run test:unit`。最终 GUI 单测 276 文件，3,799 过，13 跳过。构建还核对模块边界、类型和正式文案。
- `./contract/run-all.sh --isolated-only` 通过。全量回归另发现直发投影的旧摘要失配。单文件复现 1 败 2 过。对比 #1418 前后的完整 OpenAPI JSON，仅多了操作和方法对象中两处 90 秒声明。同步两个全文摘要并显式断言二者都等于 90，保留字段和必填项精确校验。连同预算用例 58 过，复跑原 692 项全部通过。
- `uv run python contract/e2e/run-outbox-deadletter.py`，E2E-017 通过 7 项。
- `uv run python contract/e2e/run-org-switch-browser.py`，E2E-032 FAIL。基线和 `ecef8d066` 均在等待旧的 `section[data-page="org"]` 时超时，创建和清理成功。现有界面还有机器标签和切换时的 `org.list`。未改脚本要求。上面的双机浏览器核验独立记录，参见[已有对照](../gui-repair-2026-12-15/first-batch.md)。
- `uv run python contract/e2e/run-upgrade-continuity.py`，E2E-010 FAIL。旧包 v0.5.5.5 已安装、启动，但此包从 `mobe.core.app.state_db` 提供 `StateDatabase`，脚本尝试从 `mobe.kernel` 导入时中止。仅在仓库外为测试读取器补上旧版导入后，候选版诊断结果为 11 过、1 败、1 阻塞。升级后恢复注册，随后脚本以仅含 `actor` 的参数调用 `message.pending.list`，被拒绝为 `SENDER_NOT_AUTHENTICATED`。自动重启因隔离 home 受 KP-237 限制。没有更改脚本、放宽认证或使用日常 home。
- E2E-034 BLOCKED。该流程需要从 dev 手工启动专用 staging 任务和对应的多账号条件。本次两个真实账号、三个隔离 home 的定向验收不能代替整条 staging 流程。
- Safari、原生壳、移动端和安装包 UNKNOWN。CI、完整 Python 回归及最终提交复审以集成 PR 为准。
