# UC11 双机交接验收记录

2026-12-08，受测提交 `a16f6727444a95870f1e53e48228afa7fdd14c4f`。开发机为 macOS，接收切换后的设备为一台独立的 Ubuntu 24.04 x86_64 云机。两端各有私有的临时 home、设备签名和 SQLite 状态。Linux 上的进程以锁定口令、无附加用户组的普通系统账号运行。

两端均从受测提交启动 `tests.support.user_cell.handoff_peer`，通过仅监听 loopback 的 SSH 转发进行 Zenoh 通信。驱动为 `scripts/verify/user_cell_device_handoff.py --require-two-hosts`。云端用预装 Python 3.12.3 的依赖启动源码。云端源码包的 SHA-256 为 `9e5886cd2529af9666157940fe1c1d06e4d8ddff51077c41f976729066453793`。

| 断言 | 实测 |
|---|---|
| 驱动校验两个不同的主机名 | PASS |
| 旧设备执行实际适配器调用次数 | 2 |
| 新设备执行实际适配器调用次数 | 1 |
| 首次响应遗失，重试按原操作号查询 | 取回 `posted-1` |
| 存在未知回执时交接被拒，补回后交接 | 取回 `posted-2` |
| 围栏后新操作被拒，重试通过原回执确认 | PASS |
| 记录的请求顺序 | `push, receipt, push, push, receipt, receipt, push` |

本轮的设备名册和批准输入由测试夹具提供，外部 IM 用隔离适配器。公开登录后的设备换钥、撤销审批、真实 IM 投递与云端原生模块构建各自单独验收。
