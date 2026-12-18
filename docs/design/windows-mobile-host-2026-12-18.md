# 三平台共用一个手机宿主接入模型

2026-12-18 · [#1285](https://github.com/Hyprial/mobe/issues/1285) · 设计提案，非产品验收记录

**统一端点和校验规则，不要求三个系统使用同一种内核对象。** 手机只连 Tailcat。PC 边车只接受本机 daemon 通过控制通道给出的 `local:<nonce>`，由平台适配器连接本用户私有、仅本机可达的移动入口。在已连接的句柄上核对服务端就是启动边车的父 daemon，成功后才写入 PROXY v2 身份头和移动协议字节。Linux、macOS 用 Unix socket，Windows 用命名管道。不开主机 TCP 端口，连回环 TCP 也不作后备。

这只改变移动入口。桌面 GUI host、普通 daemon IPC、普通服务暴露、手机协议和业务授权不变。旧边车不能执行新增的服务端校验；保留控制协议兼容性，但不静默降级移动接入。

## 现状与改动边界

在 `036f262084`，以下是代码路径上的阻断，不是 Windows 实机失败：

1. [移动监听](../../src/mobe/core/edge/api/request_catalog/mobile/listener.py)把 `local_ipc_path_limit() is None` 当作缺少监听能力；[Windows 后端](../../src/mobe/kernel/impl/manysys/ipc/windows.py)的 `None` 只表示没有 Unix 路径长度预算。
2. [应用组合](../../src/mobe/core/app/application/__init__.py)的 `mobile_ingress_target()` 固定拼接 `unix:`；[控制器](../../src/mobe/core/edge/services/forwarding/slots/mobile_expose.py)只接受 Unix 绝对路径。Windows 的端点提示文件不是 socket。
3. Go 边车 `internal/proto/{message,service}.go` 分别校验命令和响应；[引擎](../../sidecar/mobe-tailcat/internal/engine/services.go)在暴露时、每次拨号前再次校验。`internal/privatefs/private_windows.go` 明确拒绝 Unix PROXY 目标。原 `handleMobileExposure` 拨号后直接写头，不查服务端 PID。只修改 Python 或只扩展命令解析都不够。

## 一个端点的生命周期

1. **询问能力。** `mobe.kernel.local_ipc_listen_supported()` 直接询问当前后端，包括注入的后端。POSIX 检查本机套接字监听能力；Windows 检查管道后端可加载。`local_ipc_path_limit()` 只用于已选路径的长度预算。能力存在不保证能绑定；不支持、目录不安全、长度超限或创建失败时不发布目标，保留 daemon 其他服务。
2. **独占创建。** `MobileAdmissionServer` 经 `listen_local_ipc` 申请移动入口。kernel 每次新监听从系统安全随机源生成 16 字节，编码为 32 个小写十六进制字符。逻辑名只有 `local:<nonce>`，整串匹配 `local:[0-9a-f]{32}`。拒绝任意路径、远端名、转义、分隔符、尾换行、大小写变体及 `tcp:`、`pipe:`。碰撞时不覆盖、不接管。nonce 不是凭据。
3. **发布。** 监听器在绑定并完成权限设置后返回目标。应用只读当前活跃监听器，不拼原生地址，不让手机指定目标。Python 和 Go 的平台适配器按下表独立映射；两边共用契约向量。无需边车读取提示文件、猜测 home、继承临时目录环境变量或经网络发现端点。
4. **恢复和回收。** 首次配对、daemon 启动恢复、边车重启都从同一入口取值。仅重启边车时复用仍活跃的监听；重建监听必须换 nonce。持久化仍只有已有端口与准入状态，不保存目标，不改 `targetHost` 或 mobile binding。关闭先撤下活跃目标，再取消 accept 和读写，回收工作线程、句柄及本次创建的目录项。只删除身份仍匹配的 socket、提示文件和空目录。崩溃残留不复用、不按前缀扫删其他 home 的端点。

### 平台映射与同一条身份断言

| 平台 | 私有端点及权限 | 边车在已连接句柄上读取的服务端身份 |
|---|---|---|
| Linux | `/tmp/mobe-mobile-<euid>-<nonce>/s`；目录 `0700`，socket `0600` | `getsockopt(SOL_SOCKET, SO_PEERCRED)` 的 `ucred.pid`，同时核对 uid |
| macOS | `/private/tmp/mobe-mobile-<euid>-<nonce>/s`；目录 `0700`，socket `0600` | `getsockopt(SOL_LOCAL, LOCAL_PEERPID)`，同时用 `LOCAL_PEERCRED` 核对 uid |
| Windows | `\\.\pipe\mobe-mobile-<nonce>`；首实例独占、仅当前 `TokenUser` SID 的 DACL，`PIPE_REJECT_REMOTE_CLIENTS` | `GetNamedPipeServerProcessId`，取已连接客户端句柄上的服务端 PID，不是客户端 PID |

POSIX 选择固定短根，避免随机名叠加到深 home 后超出 `sun_path`，也避免父子进程的 `TMPDIR` 不同。要求根为真实、系统所有且有 sticky 位的临时目录；不能满足就拒绝。专属子目录必须由本次独占创建，不跟随链接；绑定后再授权、监听。拨号前重查目录和 socket 的类型、属主与权限，连接后以系统返回的身份为准。Windows 复用 [PipeListener](../../src/mobe/kernel/impl/manysys/ipc/windows_pipe.py) 的字节模式和可取消 I/O，不授予 GUI capability SID，禁止普通 `mobe-` 管道名。若保留 kernel 本机连接提示，放在私有 `state/mobile-ingress` 下，不能成为边车的地址来源。

[控制器](../../src/mobe/core/edge/services/forwarding/controller.py)直接创建边车子进程。边车启动时从 OS 取得并固定父 PID，不能从命令、环境或手机接收一个“预期 PID”。每次有界、可取消地拨号，**先检查 peer PID 等于该父 PID、父进程关系仍有效，再写第一个字节**。查询失败、不匹配、父进程退出、包装器代启或目标已撤下均关闭，不发送头、探针、凭据或载荷，也不改连其他目标。父控制通道断开即结束该代暴露；PID 不能脱离随机端点、私有权限和本代控制通道单独使用。同一 OS 用户仍在本机信任边界内。

接口依据：[Linux unix(7)](https://man7.org/linux/man-pages/man7/unix.7.html)、[Darwin sys/un.h](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/un.h)、[Windows 管道服务端 PID](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-getnamedpipeserverprocessid)。仓内 [POSIX 适配器](../../src/mobe/kernel/impl/manysys/ipc/posix.py)已有两种读 PID 的路径，不过一般 IPC 的尽力读取不能代替本入口的强制核验。2026-12-18 在 macOS 隔离探针中，父进程用仓内 kernel 独占监听，子进程连接后读得父 PID，未发送数据，父端读到 EOF。使用 `/tmp` 别名时私有祖先校验拒绝，改用 `/private/tmp` 后通过。该探针只验证 Darwin 方向与路径，不是 Go 联调或手机验收。

## 契约兼容性：统一新目标，禁止无校验降级

实施 PR 同步 [sidecar-tailcat 契约](../../contract/sidecar-tailcat/README.md#mobile-expose-v1)、正反例与两端测试。保留 v8、`mobile-expose-v1`、`forwarding-request-id-v1`、命令字段和事件名；新增可选 `hello.capabilities` 项 `mobile-local-v1`，表示同时支持统一解析和首字节前身份核验。**不发布 `pipe:` 或 `mobile-pipe-v1`。** 只改移动专用的命令、事件和拨号分派，不放宽普通 `expose`、`privatefs.ProxyTarget` 或通用 `splitTarget`。

| 组合 | 行为 |
|---|---|
| 新 daemon + 新边车 | 三平台只发 `local:<nonce>`。`mobile-exposed` 原样回显；控制器核对 `requestId`、端口、目标及 `proxyProtocol: "v2"`。 |
| 旧 daemon + 新边车 | POSIX 保留旧 `unix:<清洁绝对路径>` 输入与回显，沿用私有目录检查，新增相同的父 PID 校验；仅作旧调用方兼容。旧 Windows daemon 本就不启动移动监听。 |
| 新 daemon + 旧边车 | 老解析器不认识 `local:`，且即使翻译成 `unix:` 也不会核对父 PID。配对前返回已有 `SIDECAR_EXPOSE_UNSUPPORTED`，恢复时不暴露，不丢绑定；升级配套边车后恢复。其他转发功能照旧。 |

所以新协议可以只用一种目标，但**无法同时让未修改的旧边车提供移动服务并保证新增身份检查**。不能把同一个 Unix 路径再试一次当作兼容。回退需成套评估，不自动切换到旧安全语义。保留端口范围、冲突、同端口同目标幂等、不同目标拒绝；`mobile-exposed` 只证明注册了 Tailcat 监听，不代表手机已获授权。

## Windows 能否也改用 AF_UNIX？

**建议不改。** Windows 本身有这种传输，也有查询 PID 的接口；决定性缺口在本项目的标准 Python 监听端。仅为统一内核对象再写一套 Winsock 绑定，仍要保留 Windows 独有的 ACL、进程查询和取消逻辑。

- **系统和权限。** [微软说明](https://devblogs.microsoft.com/commandline/af_unix-comes-to-windows/)从 Insider build 17063 开始支持，Windows 10 1803 属于后续正式版本。路径型 socket 的创建和连接受目录及 socket 文件权限控制，可用 Windows ACL 限制；不是 Unix `chmod` 语义。无路径的抽象地址不能靠此提供私有目录边界。即使采用路径型，也须处理 DACL、重解析点、清理和长度限制。
- **进程凭据。** 不能从缺少 Linux `SCM_CREDENTIALS` 推断 Windows 无法识别进程。[Windows SDK `afunix.h`](https://github.com/microsoft/win32metadata/blob/main/generation/WinSDK/RecompiledIdlHeaders/shared/afunix.h#L21-L30) 定义 `SIO_AF_UNIX_GETPEERPID`，返回已连接对端的 `ULONG` PID，不是 Linux 的完整 `ucred`；还定义 `UNIX_PATH_MAX 108`。这不证明所有旧系统版本都支持该控制码，具体运行时仍须探测，失败必须拒绝。
- **CPython。** 标准 Windows 构建的 [`PC/pyconfig.h` 3.12.10](https://github.com/python/cpython/blob/v3.12.10/PC/pyconfig.h#L645-L646) 和 [3.14.0](https://github.com/python/cpython/blob/v3.14.0/PC/pyconfig.h#L671-L672) 均把 `HAVE_SYS_UN_H` 定义注释掉；[`socketmodule.h`](https://github.com/python/cpython/blob/v3.12.10/Modules/socketmodule.h#L90-L94) 随即 `#undef AF_UNIX`。[地址转换](https://github.com/python/cpython/blob/v3.12.10/Modules/socketmodule.c#L1770-L1828)和[常量导出](https://github.com/python/cpython/blob/v3.12.10/Modules/socketmodule.c#L7536-L7538)均受条件编译保护。硬填地址族数字不能补上标准库的路径绑定实现。此为源码核对，不是 Windows Python 实机探测。
- **Go。** 仓内边车钉定的 Go 1.27.4 有 [Windows Unix socket 测试](https://github.com/golang/go/blob/go1.27.4/src/net/unixsock_windows_test.go) 覆盖 `ListenUnix` 和 `DialUnix`，[能力检查](https://github.com/golang/go/blob/go1.27.4/src/internal/syscall/windows/version_windows.go#L117-L138) 枚举 Winsock 提供的协议。Go 能拨号不代表 Python 能监听，也不代表 Go 自动验证对端。
- **仓库边界。** [W020](../../scripts/ci/check_windows_portability.py) 对 Python 原生 IPC 零基线，实际豁免目录是 `src/mobe/kernel/impl/manysys/`。包括 `AF_UNIX` 存在性探测在内的原生操作只能留在该平台层；业务代码只调用 kernel。Go 也把差异限制在移动 IPC 平台适配器。此规则允许在平台层研究 Windows AF_UNIX，并非拒绝该方案的理由。

## 手机身份、撤销与关闭

1. 网络端只在 Tailcat 用户态网络监听。先用 `inboundPeerKey` 取得已认证、非零的手机公钥；缺失就关闭。核对本地服务端后先完整写入 PROXY v2 `0xE0` 身份 TLV，再双向复制。手机载荷、本机 PID 和 ACL 都不能替代隧道身份。
2. 沿用 [admission.py](../../src/mobe/core/edge/api/request_catalog/mobile/admission.py) 的配对确认、`hello` 及逐帧 owner、目标、Bearer、绑定与方法权限复核。保留握手总时限、空闲时限和并发配额。撤销后旧流下一请求不得派发，新连接不得恢复；其他有效绑定不掉线。最后一个有效准入消失时沿用撤下端口的逻辑。撤销不回滚已提交写入；回执丢失不自动重发。
3. `mobile-unexpose`、`down` 取消拨号、关闭监听及连接对。拨号后复查同一次暴露，头部写入也受关闭控制；不能在撤下后把迟到的流交给复制循环。任一方向结束都关闭两端并收回转发任务。关闭可重复，记录错误不得泄露目标、密钥或配对材料。

## 验收分层

各层单列 PASS / FAIL / BLOCKED / UNKNOWN、提交和覆盖范围。以下为计划；不得用交叉编译、模拟器、跳过或既有桌面冒烟代替。

**三平台托管 runner**

- 注入可监听但 `path_limit=None` 的后端，证明会绑定；不支持时不调用 bind。共用正反向量验证目标解析、旧新组合、非规范目标、回显不符、普通暴露拒绝移动目标。覆盖权限异常、随机名轮换、两个 home 并存、旧目标失效、替换后关闭不误删。
- Linux、macOS、Windows 分别让 Python 父进程监听、Go 子进程连接；正例验证双向字节，负例由同用户另一进程监听正确形状的地址，断言拒绝且对方收到 **零字节**，再测取 PID 失败。Windows 托管 runner 查实际 DACL 和远程拒绝配置；POSIX 查权限及链接拒绝。
- 运行 `tests/daemon/mobile/test_listener_e2e.py`，验证坏 TLV、配对、白名单、活跃流撤销、慢握手、关闭无残留。另用真实 Tailcat 测试对端验证 `0xE0`、往返、撤下和 `down`，检查阻塞读、拨号及关闭竞态；只用隔离 home、临时密钥和本机测试网络。记录实际执行用例和跳过数。

**Windows 真机计划**（扩展 [G1–G3](../guides/mobile-g1-g3-verification.md)，不沿用 Unix PC 结果）

1. 同一提交构建 Windows PC 与 Android、iOS 安装包。各用独立测试安装与临时账号，在 Windows 标准用户私有 home 启动，确认无新增主机 TCP 监听。另一 OS 用户不得打开管道。逐手机配对，PC 确认前不能读写，确认后核对目标与绑定。
2. PC 写唯一标记，手机读回；手机分别发单聊、群帖，PC 查历史核对真实消息 ID、内容及一次效果，再从手机读回。断开一次回执，按现有查键或历史核对，不重发。
3. 两个绑定同时在线，撤销其一；检查旧流、重连和重启后均不得读写，另一台仍可用。撤销与发帖竞态按 PC 受理顺序核对，撤销后受理的写入为零。撤销最后一个后确认端口撤下，再配对要求重新确认。
4. 分别在空闲、握手中和传输中撤下暴露、停止边车、停止 daemon。确认连接终止、线程与句柄回收、旧端点不可连；重启后只有仍有效绑定可经新端点恢复。记录耗时、计数与脱敏结果，清理临时绑定和测试环境；无真机或无第二用户时相应项标 BLOCKED。
