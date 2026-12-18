# 退出本机登录后在原窗口重新授权

关联 #611，仅处理退出后本机服务失联的现象。

## 复现与定位

在 macOS 的独立目录使用原生 daemon、Tailcat 测试中继、回环 HTTPS 发行方和合成账号。以正式网页连接 daemon，沿账号菜单点「退出本机登录」和「退出登录」。没有修改日常账号、登录信息或服务。

- 基线 `326673044`。退出操作返回 200，旧聊天消失。约 11 秒后刷新原窗口显示 HTTP_NOT_READY，继续等待到 33 秒，原 daemon 的 IPC 仍不可用。相同症状在独立目录重复出现。
- 退出流程在关闭传输会话时报告 `transport operation remains accepted`。独立诊断中等待 5.007 秒即超时，关闭流程未到达重新进入未登录状态的步骤。另一次仅在诊断进程放宽等待后，单次 CloseSession 用了 6.632 秒。没有重复提交关闭。诊断用计时器未进入产品或下述浏览器复验。
- 只对单独由退出登录触发的这次传输关闭给出 15 秒上限。常规退出、收到停止信号和混合停止原因仍使用原有关闭路径。超过上限继续报告失败，保留未成功关闭的传输对象。没有修改对外超时、账号绑定和身份切换规则。

## 验证

- 在 `test_canonical_runtime_rollback.py` 增加四项测试，模拟 6.632 秒及 30 秒的关闭，覆盖纯退出登录、信号和混合原因。修前 1 项失败、3 项通过。修后整个文件 11 项通过。
- 用下方查询得到 19 个文件，逐文件用例数合计 209，`pytest --collect-only -q` 收集 209 项，运行 209 项通过。
- Chrome 159 正式网页，两个独立的测试目录，分别为 1440 和 390 像素宽。点击确认后分别经过 6800 和 6802 毫秒在原窗口出现「去登录」。两次都保持原 daemon 进程，未点击「登录 mobe」前没有自动发起设备授权。点击后各有一次 `auth.login.begin`，本地测试发行方各收到一次设备码请求，出现「打开授权页」。未提交外部账号授权。
- `gui/tests/acceptance/shell/login-transition.acceptance.mjs` 的首次登录与发行方失败后显式重试两项通过。两个用例均使用隔离测试环境。Safari、安装包、外部发行方限流、旧的授权回执和原反馈环境均未验收。一个 home 仍只绑定一个账号。

```sh
git grep -l -E '(_ShutdownMixin|DaemonApplication\._close\b|process_exit_owned|_CLOSE_UNBUDGETED_STEPS|_native_application_source|TransportSessionAuthority)' -- tests | grep -E '/test_[^/]+\.py$'
```
