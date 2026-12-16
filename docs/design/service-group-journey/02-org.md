# J02 · 核对邀请与进入组织（第 9–12 步）

组织成员和服务群成员是两种身份。加入 Hyprial 后，下一步是找接待对象。

| 步骤与页面 | Demo | dev | 修改目标 |
| --- | --- | --- | --- |
| 9 · 邀请人发来的说明 | #455 的邀请页模拟复制链接。小周能在 mobe 会话看到组织邀请与等候提示。 | 组织概览的邀请区可生成一次性链接。结果弹窗提供复制操作。外部说明由邀请人提供。 | 说明列出组织链接、群名、接待对象及群内服务 Agent。群名与人员信息不能从链接猜测。 |
| 10 · 首页组织入口 | #522 有协作引导。#455 侧栏显示“加入 / 创建组织”。 | 可从引导卡、组织概览空状态或组织切换菜单打开弹窗。入口受权限和数据状态影响。 | 有邀请时突出“用邀请链接加入”。保留创建组织和按组织地址申请加入。 |
| 10 · 加入或创建组织弹窗 | #455 弹窗最宽 460 px，圆角 26 px。创建、加入用胶囊按钮切换。 | 实测为下划线标签。可显示创建、用邀请链接加入、申请加入。允许粘贴邀请码或链接。 | 恢复紧凑弹窗和选中样式。保留可用模式、键盘焦点和字段报错。 |
| 10 → 11 · 核对与确认 | 模拟邀请能指明组织。通用表单没有真实预览。 | 提交直接调用 joinByLink。连接、加入、登记等进度在提交后显示。 | 复用 #1086 的确认前预览。先显示可信组织名，再确认加入。无法核实时保留输入并说明原因。 |
| 11 · 新成员完成 | #455 在会话中区分已加入组织与等待入群。 | 成功后提示组织名并进入概览。另有失败、冷却与申请结果待查状态。 | 显示当前组织并引导去通讯录。申请待查时保留查询入口，不能显示已加入。 |
| 12 · 已有成员切换 | #455 菜单宽 300 px，组织图标 32 px。当前行带角色和管理入口。 | 切换行使用 28 px 头像，支持多层组织、名册和有权限的管理入口。 | 突出当前组织及角色。保留层级和名册。已在目标组织时直接找接待对象。 |

## 逐页修改与复验

编号对应审核 HTML。仅比较指定控件。单侧记录不能推断另一侧的表现。右侧两列为待实施目标和验收条件。

| 编号 · 页面 | 观察与范围 | 改成什么样 | 怎样复验 |
| --- | --- | --- | --- |
| 03 · 邀请人生成链接 | 仅 dev。Demo 进入邀请小周的独立页面。dev 从组织页的“邀请”标签生成一次性链接。 | 邀请区显示目标组织和生成按钮。无权限时提示联系管理员。 | 切换组织后清掉上次结果，不能复制旧组织链接。 |
| 04 · 确认生成邀请 | 仅 dev。Demo 直接提供模拟链接。dev 在生成前展示目标组织，并提供取消操作。 | 确认框显示组织名、一次性用途及取消按钮。生成中锁定提交。 | 取消不生成，连点只发一次请求。 |
| 05 · 复制与打开邀请 | 局部对照。Demo 用单行链接和打开按钮。dev 把长链接展开，底部按钮下缘被截断。 | 限制链接区高度，允许内部滚动。底栏固定复制和关闭，复制完整值。 | 1366×900 和 390×844 下均看全按钮。复制失败可手选，不记录明文。 |
| 06 · 打开组织弹窗 | 局部对照。Demo 用两枚胶囊按钮切换。dev 用三项标签，增加了“申请加入”。两边本次都先显示创建表单。 | 受邀入口传入加入模式。普通创建入口继续打开创建。 | 无加入权限不回退到误导性的创建表单。 |
| 07 · 选择用链接加入 | 局部对照。Demo 的“加入”位于“创建”旁。dev 明写“用邀请链接加入”，并列出支持的链接和邀请码格式。 | “用邀请链接加入”选中时聚焦输入框。格式错误紧贴输入框。 | 键盘可换页签。邀请码和链接分别可用。 |
| 08 · 粘贴链接与核对组织 | 局部对照。通用弹窗填入链接后，两侧都只显示输入值和加入按钮。dev 尚未展示可信的目标组织名。 | 粘贴后先解析可信组织名。改值立即清掉旧结果。 | 连续输入两条链接，旧响应晚到也不能替换新预览。 |
| 09 · 通过命名邀请确认 | 仅 Demo。#522 在邀请内容和确认按钮中明确显示 Hyprial。dev 通用弹窗只有“加入组织”。 | 按钮显示“加入〔已核实的组织名〕”。预览失败只提供重试或更换链接。 | 未经确认不发加入请求，不使用链接自报名称。 |
| 10 · 按地址申请加入 | 仅 dev。Demo 的通用弹窗只有创建、加入。dev 单独提供组织地址申请表单。 | 保留地址申请独立页签，提交后显示待审批和查询入口。 | 审批前不切组织，不显示已加入。 |
| 11 · 提交后的失败状态 | 仅 dev。隔离账号停在“连接邀请人”，提示组织网络未就绪。 | 显示失败阶段和可执行的恢复操作。冷却期间显示剩余等待。 | 断网恢复后先查成员关系，结果未知不重复提交。 |
| 12 · 加入后的去向 | 局部对照。#455 在对话里提示等待加群。#522 回到个人首页。dev 的成功示例打开组织概览，右下角短暂提示已加入。 | 概览保留“已加入组织，尚未加入服务群”和“找接待人”。 | 按组织标识打开名册。普通建群流程保留返回位置。 |
| 13 · 已有成员切换组织 | 局部对照。Demo 展示一个组织及管理按钮。dev 展示两个测试组织，并为每行提供名册入口。 | 当前行加选中标记和角色。名册与管理分开。 | 两个同名组织按标识切换，已有成员不再消耗邀请。 |
| 14 · 切换后的当前组织 | 仅 dev。侧栏已切回 Hyprial。单独打开的 Studio 概览仍显示 Studio，代码优先使用页面指定的组织。 | 固定概览注明“正在查看 Studio”，提供“查看当前组织”。 | 从 Studio 切回 Hyprial，两个页面写入前均核对目标，不能写错组织。 |

## 实施边界与代码检查

- [邀请结果](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/org/impl/dialogs/InviteDialog.tsx#L75-L104)直接展示完整链接。实测长链接把按钮推到窗口下沿。外层限制视口高度，标题与底栏不收缩，中间区设 `min-height: 0` 并允许滚动。复制仍取 result.link。到期说明和复制结果应能被读屏软件读出。
- [弹窗控制器](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/org/impl/entry/use-org-entry-controller.ts#L185-L191)默认创建。按来源传入模式。[提交](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/org/impl/entry/use-org-entry-controller.ts#L343-L348)直接调用 joinByLink。接入 #1086 前确认预览不消耗邀请。预览与提交绑定同一输入和账号。结果过期或账号改变要重新预览。服务不支持时明确说明无法确认。
- [成功处理](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/org/impl/entry/use-org-entry-controller.ts#L212-L225)切换组织并在建群场景以外打开概览。保留建群例外。邀请路径在概览提供“找接待人”，即使通知消失也能继续。
- [菜单](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/org/impl/entry/use-org-entry-controller.ts#L105-L117)修改当前组织。[概览](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/org/impl/overview/use-org-overview-controller.ts#L67-L73)优先展示路由指定的组织。编号 14 记录了两者不同，不据此认定切换失败。邀请、名册和管理操作都要使用页面明确展示的组织标识。

回归在 `tests/features/org` 增加预览乱序、重复提交、已入组织以及固定概览切换案例。

## 关键截图

**05 · 复制与打开邀请**　灰色遮罩隐藏链接。建议限制链接展示高度，让复制操作始终可见。

| #455 | #522 | dev |
| --- | --- | --- |
| ![#455 复制与打开邀请](./evidence/J02/a09.png) | ![#522 复制与打开邀请](./evidence/J02/b09i.png) | ![dev 复制与打开邀请](./evidence/J02/d09l.png) |

**08 · 粘贴链接与核对组织**　#455 使用本机邀请。#522 通用表单使用示例字符串。灰色遮罩隐藏输入值。命名邀请见下一页。

| #455 | #522 | dev |
| --- | --- | --- |
| ![#455 粘贴链接与核对组织](./evidence/J02/a10.png) | ![#522 粘贴链接与核对组织](./evidence/J02/b10manual.png) | ![dev 粘贴链接与核对组织](./evidence/J02/g10f.png) |

**14 · 切换后的当前组织**　固定页面要注明操作对象。跟随当前组织的入口应重新加载。

| dev 测试数据 |
| --- |
| ![dev 测试数据 切换后的当前组织](./evidence/J02/f12done.png) |

## 验收

- [ ] 新账号核对名称后只加入一次。核对组织名和群列表，确认尚未入群。
- [ ] 已有成员从个人空间切回 Hyprial。已在 Hyprial 时跳过切换。两条路径都不再消耗邀请。
- [ ] 对无效、已用、过期链接及网络中断分别检查。失败时原组织保持不变。
- [ ] 申请加入与链接加入分别验证。等待审批期间不能重复提交。

#1086 负责预览能力。J02 负责组织入口、页面样式和加入后的去向。

## 对照位置

[#455 Demo](https://github.com/Hyprial/mobe/blob/9f7d62bf2eec21708719ba89ad146e38870f51b5/docs/design/user-journey/recording/member-agent-handoff/preview.html) · [#522 Demo](https://github.com/Hyprial/mobe/blob/bcbd4d3a3218e392522f58603527f756d12e1398/docs/design/user-journey/first-conversation/preview.html)。dev 取自 42cad686b。尺寸按桌面样式声明列出。

[OrgSwitcherView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/entry/OrgSwitcherView.tsx) · [OrgDialogView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/entry/OrgDialogView.tsx) · [use-org-entry-controller.ts](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/entry/use-org-entry-controller.ts) · [InviteDialog.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/dialogs/InviteDialog.tsx) · [OrgOverviewView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/overview/OrgOverviewView.tsx)
