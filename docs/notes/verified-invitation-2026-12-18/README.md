# 邀请人生成账号核验链接

跟踪 #1244、#1136，基于 `2f2a3c0b0`。本轮使用同一份 `gui/src/features/org/impl/dialogs/InviteDialog.tsx` 和 `gui/src/features/org/impl/entry/use-org-entry-controller.ts`，覆盖组织概览与管理入口，不增加预览专用页面。

## 自动检查

- `npm --prefix gui run test:unit -- tests/features/org/org-dialog.test.tsx tests/features/org/org-overview.test.tsx` 在改动前 5 项失败、46 项通过。移除选择器并区分核对不可用后，51 项通过。另补已加引号的邀请码，修前 1 败、27 过。修后运行 `tests/features/org tests/features/account/contacts.test.tsx` 共 8 文件 140 项通过。
- `npm --prefix gui run typecheck`、`check:module-boundaries`、`build`、`verify:dev-product-parity` 的 416 个源码及 `verify:dev-browser-parity` 的 17 项通过。
- `gui/tests/acceptance/org/org-invite.acceptance.mjs` 5 项通过。两种宽度的 Contract Mock 验证核验回执。其余为 daemon 的未登录、网络不可用和受控成员端口情形。后两者直接检查底层接口，不用于认定页面加入成功。

## 正式网页

macOS、Chrome 159、两个隔离原生 daemon、合成登录、本地 HTTPS 测试签发服务和私有中继。同一账号创建关闭公开申请的根组织，另一设备初始组织数为零。分别以 1440 和 390 像素宽操作。

1. 管理设备打开当前组织的名册，进入「邀请」，点「生成邀请链接」。每次打开时均无兼容开关、无自动请求。点确认后仅一次 `org.invite` 返回 200，显示核验链接。点「复制链接」，在页面内存中截取写入参数核对与回执一致，关闭后页面无链接。未写入或读取系统剪贴板。
2. 新设备粘贴同一组织的新 v4 邀请，点「核对组织」。两次各一次 `org.join.preview` 返回 500 / `SERVICE_UNAVAILABLE`，提示本版无法核对，输入保留，可取消，无确认、直连或转为公开申请。取消后 `org.list` 仍为空，签发服务收到的加入请求为零。
3. 邀请方的 #1244 页面目标通过。接收方 #1136 完整网页加入仍失败，继续按[预览设计](../../design/account-invitation-preview-2026-12-18.md)跟踪。此轮未测线上签发、安装包、Safari、系统剪贴板及跨主机新版加入。
