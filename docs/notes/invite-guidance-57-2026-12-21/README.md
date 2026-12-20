# 组织邀请网络恢复验收（#57）

Status: verified

## 复现与处理

在基线 `b63aab23a` 的真实 Chrome 中，以已登录的测试组织管理员进入「组织 → 邀请 → 生成邀请链接」。当前界面已经移除收件账号输入框。在确认框点一次「生成邀请链接」，由当前组织和 `verifyAccount: true` 发起一次 `org.invite`。测试只用隔离的管理员环境。

邀请入口按组织角色和方法可用性显示。组织列表可读、管理员在线都不能证明此刻可以签发邀请。保留显式点击，避免用另一次签发来探测能否操作。界面按本次调用的错误码给出恢复步骤，不在后台重新提交。若结果未知，仍请用户先核对结果，弹窗仅可关闭。

## 实机结果

| 场景 | 观察结果 | 判定 |
| --- | --- | --- |
| 修前，隔离环境停用组织网络 | 一次请求返回 `MEMBERSHIP_NOT_INITIALIZED`。页面只提示网络尚未就绪，无下一步 | FAIL |
| 修后，保持同一测试账号、组织、服务进程和网络条件 | 同一错误码，页面提示检查本机连接、确认管理设备在线，网络恢复后手动生成。没有链接，未自动提交 | PASS |
| 修后，恢复组织网络 | 同一个测试 home 以正常网络重启服务和页面。确认同一组织和管理员后手动提交一次，HTTP 200。显示的核验邀请与后端返回一致，复制按钮可用，关闭后链接从页面移除 | PASS |

两次修后测试加载的入口都是 `main-C7N1iyNq.js`。网络故障由隔离测试开关触发，页面和服务之间走实际请求。未在同一常驻进程中模拟网络热恢复，未复现报告者原安装包和原现场网络。该次邀请未复制、未分发。成功图遮盖链接和到期时间，错误图仅截取不含组织名的弹窗区域。

[修前](before.png) · [修后，1280 宽](after.png) · [修后，375 宽](narrow375.png) · [恢复后](recovered.png)

## 回归范围

- `npm --prefix gui run test:unit -- tests/features/org/org-overview.test.tsx -t "invite recovery"` 初次两项失败、未知结果对照通过。修后加入权限错误对照，共四项通过。覆盖网络和服务分别未就绪、明确失败后手动重试、结果未知时禁止重试、权限不足保留原因。
- `npm --prefix gui run test:unit -- tests/features/org` 通过 155 项。
- 在 `gui/` 执行 `node --test tests/acceptance/org/org-invite.acceptance.mjs` 通过 5 项。三个 daemon 场景与两个 Contract Mock 场景用于检查入口、登录限制和回执布局。上述已登录故障与恢复由单独的实机操作验证。
- 预览与正式网页共用 `gui/src/features/org/impl/dialogs/InviteDialog.tsx` 及 `gui/src/features/org/impl/domain/copy.ts`。仅变更已知失败时的指引，未改签发条件、请求参数或链接有效期。
