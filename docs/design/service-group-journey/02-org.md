# J02 · 核对邀请与进入组织（第 9–12 步）

组织成员和服务群成员是两种身份。加入 Hyprial 后，下一步是找接待对象。

| 步骤与页面 | Demo | dev | 修改目标 |
| --- | --- | --- | --- |
| 9 · 邀请人发来的说明 | #455 的邀请页模拟复制链接。小周能在 mobe 会话看到组织邀请与等候提示。 | 组织概览的邀请区可生成一次性链接。结果弹窗提供复制操作。外部说明由邀请人提供。 | 说明列出组织链接、群名、接待对象及群内服务 Agent。群名与人员信息不能从链接猜测。 |
| 10 · 首页组织入口 | #522 有协作引导。#455 侧栏显示“加入 / 创建组织”。 | 可从引导卡、组织概览空状态或组织切换菜单打开弹窗。入口受权限和数据状态影响。 | 有邀请时突出“用邀请链接加入”。保留创建组织和按组织地址申请加入。 |
| 10 · 加入或创建组织弹窗 | #455 弹窗最宽 460 px，圆角 26 px。创建、加入用胶囊按钮切换。 | 隔离渲染中为下划线标签。可显示创建、用邀请链接加入、申请加入。允许粘贴邀请码或链接。 | 恢复紧凑弹窗和选中样式。保留可用模式、键盘焦点和字段报错。 |
| 10 → 11 · 核对与确认 | 模拟邀请能指明组织。通用表单没有真实预览。 | 提交直接调用 joinByLink。连接、加入、登记等进度在提交后显示。 | 复用 #1086 的确认前预览。先显示可信组织名，再确认加入。无法核实时保留输入并说明原因。 |
| 11 · 新成员完成 | #455 在会话中区分已加入组织与等待入群。 | 成功通知显示组织名，点“完成”关闭。另有失败、冷却与申请结果待查状态。 | 显示当前组织并引导去通讯录。申请待查时保留查询入口，不能显示已加入。 |
| 12 · 已有成员切换 | #455 菜单宽 300 px，组织图标 32 px。当前行带角色和管理入口。 | 切换行使用 28 px 头像，支持多层组织、名册和有权限的管理入口。 | 突出当前组织及角色。保留层级和名册。已在目标组织时直接找接待对象。 |

## 验收

- [ ] 新账号核对名称后只加入一次。核对组织名和群列表，确认尚未入群。
- [ ] 已有成员从个人空间切回 Hyprial。已在 Hyprial 时跳过切换。两条路径都不再消耗邀请。
- [ ] 对无效、已用、过期链接及网络中断分别检查。失败时原组织保持不变。
- [ ] 申请加入与链接加入分别验证。等待审批期间不能重复提交。

#1086 负责预览能力。J02 负责组织入口、页面样式和加入后的去向。

## 对照位置

[#455 Demo](https://github.com/Hyprial/mobe/blob/9f7d62bf2eec21708719ba89ad146e38870f51b5/docs/design/user-journey/recording/member-agent-handoff/preview.html) · [#522 Demo](https://github.com/Hyprial/mobe/blob/bcbd4d3a3218e392522f58603527f756d12e1398/docs/design/user-journey/first-conversation/preview.html)。dev 取自 42cad686b。尺寸按桌面样式声明列出。

[OrgSwitcherView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/entry/OrgSwitcherView.tsx) · [OrgDialogView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/entry/OrgDialogView.tsx) · [use-org-entry-controller.ts](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/entry/use-org-entry-controller.ts) · [InviteDialog.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/dialogs/InviteDialog.tsx) · [OrgOverviewView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/overview/OrgOverviewView.tsx)

Chrome 已渲染加入弹窗。其余判断依据源码与飞书第 411 版的历史记录。真实双账号流程待复验。
