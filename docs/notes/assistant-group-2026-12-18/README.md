# 从 Agent 回复继续建群

跟踪 [#1188](https://github.com/Hyprial/mobe/issues/1188)，沿用 [#1213 的设计](../../design/group-delivery-and-creation-2026-12-17.md)。

## 原场景和修前检查

12 月 18 日的反馈记录中，T181 在 `e0356ce` 上要求助手建群，助手报告连接失败，同机用户可以在终端操作。T182 能读取指定群的系统消息，写操作仍然失败。读历史不能证明具有建群或写入权限。原终端的沙箱策略、登录和失败命令本轮没有采集。

[此前的验收](../group-feedback-2026-12-17/README.md)从首页进入表单，要求零次发送。这个场景遗漏了用户已经向个人 Agent 发出请求并收到回复之后的操作。修前 `24def53b2` 的聊天页只提供同一对象的新对话按钮。先加聊天页回归，原版 50 项通过，1 项找不到「新建群聊」。后续基线 `4621e12f5` 仅增加一份设计文档。

## 正式网页实测

使用 macOS、Chrome 159.0.8154.110、源码生产构建、独立的合成账号和真实原生 daemon。网页流量通过正式会话 host。测试端创建专用个人 Agent，不启动模型。用测试 Agent 的 CLI 收件箱取得唯一原件，从该原件回复一条受限提示。这里验证拒绝后的操作，不推断线上模型会如何调用工具。

1. 在「和 mobe 对话」写建群请求，选择该个人 Agent。确认这时仍为草稿，点击一次「发送」。
2. 核对 Agent 收到一条原件。回复后在原聊天页读到正文，输入另一份私人草稿，不发送。
3. 在聊天页标题栏点「新建群聊」。群名为空，预选成员为零，尚未发出创建请求。
4. 手选同一个 Agent，输入群名后点「创建群聊」。自动打开对应群，用 CLI 读列表和成员，核对群名唯一、共两位成员。在「最近对话」找到群，返回原聊天核对私人草稿。

| 视口 | 页面发送 | 原件回复 | 确认建群 | 群内自动发言 | 标题栏无横向溢出、群与草稿读回 |
| --- | ---: | ---: | ---: | ---: | --- |
| 1440 × 993 | 1 | 1 | 1 | 0 | PASS |
| 390 × 844 | 1 | 1 | 1 | 0 | PASS |

## 共享页面与测试

预览和正式网页共用 `gui/src/features/chat/impl/ChatView.tsx`。控制器依赖当前 Agent 单聊、群管理端口和建群页可用性。仅传递目标页面，沿用群表单和实际用户提交权限。没有根据回复内容判定或提升权限。真人私聊和群内对话不新增该按钮。

- `npm --prefix gui run test:unit -- tests/features/chat tests/features/chat-entry tests/features/group-journey tests/app/scoped-chat-services.test.tsx tests/app/page-availability-gating.test.tsx` 通过 212 项。
- `npm --prefix gui run build`、`verify:dev-product-parity` 通过。通用 `verify:dev-browser-parity` 通过 17 项，未将其计为上述实测。样式检查未命中新行。
- Safari、原验收包、真实模型及其沙箱、其他操作系统的原生壳为 UNKNOWN。未增加代理建群工具或申请新的系统权限。
