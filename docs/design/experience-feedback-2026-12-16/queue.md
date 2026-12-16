# 体验问题出方案顺序

状态：Draft。每次只讨论 1 项；本轮只核对反馈 #14。

来源：[飞书反馈表](https://hyprial42.feishu.cn/wiki/HZu1w5ntYikA6ukqKxbc8M7knze?table=tbl1CKUX7OYffvSs&view=vewabC31wr)。
2026-12-16 读取，共 34 条：P0 有 12 条，P1 有 10 条，P2 有 12 条。
问题详情已与 `Hyprial/mobe-feedback` 的同号 Issue 核对。
下表的优先级、负责人来自飞书；同级内顺序是本稿建议。
“—”表示飞书未填写负责人，不代替 Issue 正文中的牵头建议。

## 可以开始出方案

| 顺序 | 优先级 | 反馈 | 飞书负责人 | 需要写清的改法 |
|---|---|---|---|---|
| 1 | P1 | [#13 未收到验证邮件](https://github.com/Hyprial/mobe-feedback/issues/13) | 黄佳佳 | 重发与恢复登录入口；先核对登录服务现状 |
| 2 | P1 | [#22 账号菜单重叠](https://github.com/Hyprial/mobe-feedback/issues/22)、[#24 建群引导重叠](https://github.com/Hyprial/mobe-feedback/issues/24) | 李震宇 | 合并说明菜单与引导的位置、遮挡处理 |
| 3 | P2 | [#1 首次接入认证方式](https://github.com/Hyprial/mobe-feedback/issues/1) | 陈瑞华 | 按认证方式展示真实可用的服务商候选 |
| 4 | P2 | [#2 创建 Agent 选择运行工具与模型](https://github.com/Hyprial/mobe-feedback/issues/2) | 陈瑞华 | 展示已接入的运行工具和可用模型 |
| 5 | P2 | [#3 创建后最近会话与结果](https://github.com/Hyprial/mobe-feedback/issues/3) | 陈瑞华 | 创建结果、会话入口和失败提示 |
| 6 | P2 | [#29 刷新后恢复草稿](https://github.com/Hyprial/mobe-feedback/issues/29) | — | 草稿保存范围与恢复方式 |
| 7 | P2 | [#17 加入前显示组织名称](https://github.com/Hyprial/mobe-feedback/issues/17) | — | 加入前核对目标组织；先核对邀请预览能力 |
| 8 | P2 | [#23 区分个人空间与组织](https://github.com/Hyprial/mobe-feedback/issues/23) | 李震宇 | 默认名称、成员身份与当前空间标记 |
| 9 | P2 | [#27 启用后显示运行结果](https://github.com/Hyprial/mobe-feedback/issues/27) | — | 等待、已运行和失败状态 |
| 10 | P2 | [#30 从组织设置返回建群](https://github.com/Hyprial/mobe-feedback/issues/30) | — | 返回入口与已有草稿的恢复 |

这些条目需要明确入口、反馈或操作规则，陈瑞华可出方案。
已分配给其他人的条目保留原负责人，方案不代替研发排查。

## 先讨论规则或复验

| 优先级 | 反馈 | 飞书负责人 | 下一步 |
|---|---|---|---|
| P1 | [#14 授权被拒后重试](https://github.com/Hyprial/mobe-feedback/issues/14) | 陈瑞华 | #992 已合入，先复验，不重复出新方案；[本轮清单](auth-retry.md) |
| P1 | [#25 新设备恢复全部组织](https://github.com/Hyprial/mobe-feedback/issues/25) | 姚升悦 | 先讨论已有成员的换机恢复规则，再写具体方案 |
| P1 | [#31 换设备找回动态](https://github.com/Hyprial/mobe-feedback/issues/31) | 黄佳佳 | 先讨论跨设备同步范围，不能认定内容已丢失 |
| P1 | [#26 第二台机器使用一次性邀请](https://github.com/Hyprial/mobe-feedback/issues/26) | 姚升悦 | 先复验 KP-365 已修版本，不重复出方案 |
| P2 | [#28 跨会话转交回答](https://github.com/Hyprial/mobe-feedback/issues/28) | — | 属于新增能力，先讨论转交范围与来源保留 |
| P2 | [#32 发布后锁定标签](https://github.com/Hyprial/mobe-feedback/issues/32) | — | 原反馈要求暂缓，先讨论是否允许发布后编辑 |

P1 的规则问题优先于 P2 讨论，但不在规则明确前展开方案。
P0 的 12 条以及 #15、#18、#21、#33、#34 标为故障，先由研发排查。
