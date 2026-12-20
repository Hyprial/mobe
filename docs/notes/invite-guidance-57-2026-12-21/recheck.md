# 组织邀请的服务错误和未知结果复核（#57）

Status: verified

本次复核更正[首轮记录](README.md)中关于服务未就绪和结果未知的两项判断。独立评审 6431497085 指出，首轮测试代入的 `DAEMON_NOT_READY` 不会从当前邀请入口返回。首轮也只检查了派发状态未知，遗漏了已派发但没有确定结果的 `ORG_ACTOR_TIMEOUT`。首轮关于组织网络未就绪和恢复的实机结果仍然有效。

## 实机复测

提交 `e14f9876602186eb275a223b08867a5ba0d6bdc4`，页面资源 `main-yLQhZHhn.js`。使用同一个已登录的隔离测试管理员、同一测试组织和同一 Chrome 窗口。测试通过显式停止或重启隔离服务改变可用性，每次复查组织与管理员身份。服务重启后重新进入邀请页，不要求保留原弹窗。

| 操作 | 真实响应 | 页面观察 |
| --- | --- | --- |
| 打开邀请确认框，停止隔离服务后提交 | 503，`DAEMON_UNAVAILABLE`，未派发 | [提示检查本机服务](down.png)，没有链接 |
| 启动服务但隔离组织网络，重新进入邀请页提交 | 500，`MEMBERSHIP_NOT_INITIALIZED`，已派发 | [提示检查网络和管理设备](after.png)。1280、390、375 宽度截图分别与首轮逐字节一致 |
| 恢复组织网络，重新进入邀请页提交 | 200，已派发 | [生成核验邀请](restored.png)，链接与响应一致，复制按钮可用，关闭后页面无链接 |

三次操作均为一次点击、一次 `org.invite`，目标均为指定组织，`verifyAccount` 均为真。未自动重发，未复制或分发链接。成功截图遮盖链接及到期时间。结论为 PASS。

## 受控错误

用 `RequestHttpServer` 的实际请求入口、当前方法目录和受控的后端错误核对下表。另以相同错误码、HTTP 状态和派发状态检验组织页。确认框先处理结果未知的情况，再按明确的失败原因引导操作。

| 错误码 | HTTP | 派发状态 | 预期 |
| --- | --- | --- | --- |
| MEMBERSHIP_NOT_INITIALIZED | 500 | dispatched | 检查网络和管理设备，恢复后手动生成 |
| DAEMON_RESTORING | 503 | not-dispatched | 等待恢复完成 |
| DAEMON_UNAVAILABLE | 503 | not-dispatched | 确认本机服务正在运行 |
| HTTP_NOT_READY | 503 | not-dispatched | 确认已登录后重新打开邀请页 |
| IPC_TIMEOUT | 504 | unknown | 结果未知，仅可关闭 |
| ORG_ACTOR_TIMEOUT | 504 | dispatched | 结果未知，仅可关闭 |
| AUTHORITY_REQUIRED | 500 | dispatched | 保留管理设备权限原因 |

`npm --prefix gui run test:unit -- tests/features/org/org-overview.test.tsx -t "invite recovery"` 在修复前 4 败 3 过，三个 503 提示缺失，操作超时后仍可重提。修后 7 项通过，组织模块 158 项通过。`uv run --no-sync pytest -q tests/shell/request_http/test_errors.py` 14 项通过。

未在实机制造服务恢复中的瞬间、登录状态切换或两类超时。未验证原安装包、原始网络现场、原生壳或不中断进程的热恢复。
