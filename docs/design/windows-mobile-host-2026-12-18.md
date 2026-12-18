# Windows PC 作为手机宿主：移动接入走本机命名管道

2026-12-18 · [#1285](https://github.com/Hyprial/mobe/issues/1285) · 设计提案，非验收记录

手机只连 Tailcat。PC 上的转发边车从隧道取得对端公钥，把带身份的 PROXY v2 头和移动协议字节流交给同一台 PC 上的 daemon。**只替换边车到 daemon 这一段的 Windows 传输**：用当前用户专属的双向命名管道，macOS/Linux 保留私有 Unix socket。不开主机 TCP 端口，连回环 TCP 也不作后备。桌面 GUI host、普通 daemon IPC、普通服务暴露和手机协议不变。

## 为什么只改监听条件还不够

在 `036f262084`，以下是代码路径上的阻断，不是 Windows 实机失败：

1. [移动监听](../../src/mobe/core/edge/api/request_catalog/mobile/listener.py)把 `local_ipc_path_limit() is None` 当作缺少监听能力；[Windows 后端](../../src/mobe/kernel/impl/manysys/ipc/windows.py)的 `None` 只表示没有 Unix 路径长度预算。
2. [应用组合](../../src/mobe/core/app/application/__init__.py)的 `mobile_ingress_target()` 固定拼接 `unix:`；[控制器](../../src/mobe/core/edge/services/forwarding/slots/mobile_expose.py)只接受 Unix 绝对路径。Windows 的 `mobile.sock` 是端点提示文件，不是 socket。
3. Go 边车的 `internal/proto/{message,service}.go` 分别校验命令和响应；`internal/engine/services.go` 在暴露时、每次拨号前再次校验。`internal/privatefs/private_windows.go` 明确拒绝 Unix PROXY 目标，通用 `splitTarget` 也不是管道拨号器。不能只扩展命令解析，更不能让普通 `expose` 接受管道。

## 本机端点由谁创建和发布

- 在 `mobe.kernel` 增加 `local_ipc_listen_supported()`，直接询问当前（含注入的）后端。POSIX 判断本机套接字监听能力；Windows 判断管道后端可加载。路径长度只用于路径预算。能力存在不保证能绑定；不支持、目录不安全或创建失败时不发布目标，保留 daemon 其他服务和原有不可用错误。
- `MobileAdmissionServer` 经 `listen_local_ipc` 显式申请可转发端点。创建并校验私有 `state/mobile-ingress`，不接受链接、重解析点或不安全的既有目录。由持有 home 单实例锁的 daemon 在此目录清理上次崩溃残留的固定 `mobile.sock`，再用独占创建；关闭时只清理本实例持有的端点。Unix 仍要求目录 `0700`、socket `0600`。
- Windows 复用 [PipeListener](../../src/mobe/kernel/impl/manysys/ipc/windows_pipe.py) 的首实例独占、字节模式、可取消 I/O、`PIPE_REJECT_REMOTE_CLIENTS` 和仅含进程 `TokenUser` SID 的 DACL。移动入口不给 GUI capability SID，也不授予其他用户或组。用独立名称 `\\.\pipe\mobe-mobile-<nonce>`，`nonce` 是每次监听新建的 32 位小写十六进制随机标识，不能选择普通 `mobe-` 管道。仅 kernel 处理原生名称与私有 `windows-pipe-v1` 提示文件；保留 `connect_local_ipc` 供本机测试连接。
- 监听器返回本次实际绑定的转发目标。应用只读活跃监听器的目标，不从提示文件反推，不接受手机传入的路径。首次配对、daemon 启动恢复、边车重启均从同一入口取值。只持久化已有的端口与准入状态，不持久化转发目标；管道轮换不改变 `targetHost` 或 mobile binding。

## 只扩展移动转发契约

实施 PR 同步 [sidecar-tailcat 契约](../../contract/sidecar-tailcat/README.md#mobile-expose-v1)、正反例与双端测试。保留 v8、`mobile-expose-v1`、`forwarding-request-id-v1`、命令字段及事件名；增加可选 `hello.capabilities` 项 `mobile-pipe-v1`，只有支持该实现的 Windows 边车声明。

| 路径 | `mobile-expose.target` 与 `mobile-exposed.target` | 失败处理 |
|---|---|---|
| Unix | 原 `unix:<清洁绝对路径>`，原父目录私有性校验 | 不接受管道，旧边车仍可用 |
| Windows | 严格为 `pipe:<nonce>`，整串匹配 `pipe:[0-9a-f]{32}` | 缺新增能力返回 `SIDECAR_EXPOSE_UNSUPPORTED`，不发管道命令，不影响普通转发 |

控制器和 Go 命令、事件均拒绝 TCP、原生路径、远端名、额外分隔符和非规范标识。响应仍须匹配 `requestId`、端口、原目标和 `proxyProtocol: "v2"`。保留端口范围、冲突检查、同端口同目标幂等、不同目标拒绝。`mobile-exposed` 表明 Tailcat 监听已注册，不证明手机已通过准入。

Go 在移动专用平台适配器中分派校验和拨号，不改 `privatefs.ProxyTarget` 或普通服务策略。Windows 从固定本机前缀和标识构造名称，经现有依赖 `go-winio` 使用匿名模拟级别、带截止时间且可取消的连接。**写入任何字节之前**，在已连接句柄上核验服务端进程是直接启动边车的 daemon（系统报告的服务端 PID 与父进程匹配，且须命中本次随机名称）。查不到、不同、过期或超时就关闭，不试其他目标。PID 不是唯一凭证；同一 OS 用户仍在本机信任边界内。包装进程代启的非标准拓扑不放宽校验。边车不读端点文件，也不把管道标识、密钥或配对材料写入日志。

## 身份、撤销与关闭

1. 网络端只在 Tailcat 用户态网络监听。每条流先用 `inboundPeerKey` 取得已认证、非零的对端公钥；缺失就关闭。边车先完整写入 PROXY v2 `0xE0` 身份 TLV，再双向复制。手机载荷、管道 PID、路径或 ACL 都不能替代这个公钥。
2. 沿用 [admission.py](../../src/mobe/core/edge/api/request_catalog/mobile/admission.py) 的配对确认、`hello` 及每帧 owner、目标、Bearer、绑定与方法权限复核。保留握手总时限、空闲时限和并发配额。撤销一条绑定后旧流下一请求不得派发，新连接不得恢复；其他有效绑定不掉线。最后一个有效准入消失时沿用撤下端口的逻辑。撤销不回滚已提交写入；回执丢失不自动重发。
3. `mobile-unexpose`、`down` 取消拨号、关闭监听及连接对。拨号后复查仍是同一次暴露，头部写入也要受关闭控制；不能在撤下后把迟到的流交给复制循环。任一方向结束都关闭两端并收回转发任务。daemon 关闭先停止发布目标，唤醒 accept 和空闲读写，等待工作线程退出，清理自己的提示文件。关闭可重复，重启不复用旧管道。
4. 回退到旧边车时 Windows 移动接入不可用，Unix 不变。保留已确认绑定与端口，升级后按现有恢复流程重建；不迁移账号、不绕过配对、不启用替代网络入口。

## 验收分层

各层单列 PASS / FAIL / BLOCKED / UNKNOWN、提交和覆盖范围。以下均为计划；未跑不能以交叉编译、模拟器、跳过或既有桌面冒烟代替。

**回归与托管 Windows runner**

- 注入可监听但 `path_limit=None` 的后端，证明会绑定；不支持时不调用 bind。覆盖不安全目录、旧边车、非规范目标、回显不符、错误 PID、错平台和普通暴露拒绝管道。Unix 回归现有 `tests/daemon/mobile/`、控制器与 Go 协议及引擎测试。
- 在隔离的 `windows-latest` 工作区运行真实 Python 管道和 Go 拨号器，检查实际 DACL、远程拒绝配置、跨进程双向字节、管道轮换、拒绝错误进程。运行 `tests/daemon/mobile/test_listener_e2e.py`，验证坏 TLV、配对、白名单、活跃流撤销、慢握手、关闭无残留。另用真实 Tailcat 测试对端验证 `0xE0`、往返、撤下和 `down`，检查阻塞读、拨号及关闭竞态；只用隔离 home、临时密钥和本机测试网络。记录实际执行用例和跳过数。

**真机计划**（扩展 [G1–G3](../guides/mobile-g1-g3-verification.md)，不是该指南中 Unix PC 结果的沿用）

1. 同一提交构建 Windows PC 与 Android、iOS 安装包。各用独立测试安装与临时账号，在 Windows 标准用户私有 home 启动，确认无新增主机 TCP 监听。另一 OS 用户不得打开管道。逐手机配对，PC 确认前不能读写，确认后核对目标与绑定。
2. PC 写唯一标记，手机读回；手机分别发单聊、群帖，PC 查历史核对真实消息 ID、内容及一次效果，再从手机读回。断开一次回执，按现有查键或历史核对，不重发。
3. 两个绑定同时在线，撤销其一；检查旧流、重连和重启后均不得读写，另一台仍可用。撤销与发帖竞态按 PC 受理顺序核对，撤销后受理的写入为零。撤销最后一个后确认端口撤下，再配对要求重新确认。
4. 分别在空闲、握手中和传输中撤下暴露、停止边车、停止 daemon。确认连接终止、线程与句柄回收、旧端点不可连；重启后只有仍有效绑定可经新管道恢复。记录耗时、计数与脱敏结果，清理临时绑定和测试环境；无真机或无第二用户时相应项标 BLOCKED。
