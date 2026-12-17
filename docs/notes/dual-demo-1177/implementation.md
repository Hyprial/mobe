# 首次接入与设备工具交接（2026-12-17）

基线为 dev `191ee78d30616898effc7473d33bc97e71fb4256`。原型为 [#1177](https://github.com/Hyprial/mobe/pull/1177) 的 `9d562cc1e802c2fe192d3f0c534849c43760aec7`。#522、#658 覆盖首次设置与协作指引。#912、#1121 涉及按授权方式选择服务商。依赖管理和按需安装的新增设计仍在 #1177，开发由用户单独授权，原型和审查状态保留。

## 两人路径

| 验收 | 产品路径和证据 | 范围 |
| --- | --- | --- |
| 登录或注册，跳过个人 AI | LoginRequiredPage、FirstUseWelcome、FirstUseSetupCard。未点击接入或依赖入口时不发工具请求 | 首次设置组件测试。真实登录 UNKNOWN |
| 小周创建组织、邀请，Alice 兑换 | 复用组织操作。见 gui/tests/features/org/org-dialog.test.tsx | 不将组织成员等同于群成员。真实兑换 UNKNOWN |
| 管理员选择 Alice 和 Code 并建群或加人 | 复用 useGroupNewController、GroupPanel。见 gui/tests/features/group-journey/group-pickers-journey.test.tsx | 保留后端对不可用跨主体目标的拒绝，不改 16B 申请或 #1183。双机可达性 UNKNOWN |
| Alice 在群内提及已有 Agent | 复用群成员选择和消息投递。见 gui/tests/features/chat/chat-composer-model.test.ts、tests/daemon/conversations/group_delivery/test_group_reply_flow.py | 不要求发送方本地模型。响应取决于目标运行状态、成员和权限，真实回复 UNKNOWN |

## DEV-UI-1177（研发补齐，待产品规范设计）

正式与预览共用 app/routes/device.tsx、app/routes/agents.tsx → features/model/impl/views/DeviceTools.tsx、ToolInstall.tsx、ProviderSetup.tsx。只读探测由 daemon 处理，服务商授权沿用 useProviderKeysController。Contract Mock 示例只来自 OpenAPI。原型中的重置、计时、假密钥和模拟成功都不进入产品。

- 在当前设备检查 Magpie 和四个 CLI。程序缺失、检测失败、版本未验证、不兼容、服务未注册或停止分别显示。目录访问可能注册或启动服务，首次接入单独提示。设备检查不做授权，不调用真实模型。
- Linux、macOS 的自动安装范围、资产和版本见[工具契约](../../../contract/identity/device-tools.md)。只确认授权后执行，下载、校验和发布分段读回。取消与错误不登记凭据。其他组合参照各自官方指引。未在用户设备安装程序。
- 手动复检仍缺工具时保留指引。Agent 和首次设置保持在原入口。密钥不进入草稿。只有已启用的服务商和对应凭据能显示可复用，模型实际可用性未知。网关订阅候选依赖 daemon 数据。原生 Antigravity 和服务商网关授权分开。
- 红测记录。新增 Python 测试在实现前导入 tools 失败。GUI 首次设置测试在接线前找不到“接入 AI”。隔离测试使用内存流、临时目录和测试端口。未使用生产凭据或服务。真实账号、真实安装、原生壳、浏览器双窗、键盘读屏、移动真机及设计接受均 UNKNOWN。

验证命令和结果以实现 PR 精确 head 为准。
