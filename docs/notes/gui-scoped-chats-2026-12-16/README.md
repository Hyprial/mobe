# 对象内对话和组织服务

2026-12-16，按 [#996 的入口决定](../../reference/decisions.md#d-gui-scoped)核对。截图来自正式共享页面、隔离 Python 会话 host 和 Contract Mock。所有内容均取自契约示例。截图只证明页面表现，真实操作以独立验收为准。

| 场景 | 桌面 | 手机 |
| --- | --- | --- |
| 全局菜单只建 Agent 与群组 | [1440](1440/01-new.png) | [390](390/01-new.png) |
| 从 Agent 的标签栏新增一个独立草稿 | [1440](1440/03-agent-new.png) | [390](390/03-agent-new.png) |
| 侧栏底部的服务入口与模型网关 | [1440](1440/07-local.png) | [390](390/07-local.png) |
| 切换为整个组织并选择永久 | [1440](1440/09-members.png) | [390](390/09-members.png) |
| 服务接收区 | [1440](1440/10-received.png) | [390](390/10-received.png) |

在 gui 下运行 `npm run build`。使用 `tests/support/contract-mock-gui.mjs` 的 `withContractMockView`，选择 `org.list` 的 multi-org-with-sub-org、`org.network` 的 sub-org-network、`orgfs.members` 的 mobe-dev-members、`targets` 的 multi-org-directory、`conversations.list` 的 with-groups、`user.provider.catalog` 的 directory、`user.device.list` 的 three-devices 和 `onboarding.status` 的 authenticated-device-pending。按表中操作在 1440 × 900 与 390 × 844 分别核对。

每个宽度各有一次 `conversations.read.mark` 返回 409 `MOCK_EXAMPLE_MISSING`。现有成功示例仅对应群组，直聊没有匹配的已读示例。保留此结果，未拦截或伪造回包。两次均无页面异常、失败的网络传输或外部请求。当前分支不请求未发布的服务方法，待实现动作没有成功回执。
