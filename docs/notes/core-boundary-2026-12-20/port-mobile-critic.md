# MobilePort 只读审查：SOUND

仅审 `33f86940d81da0ed64ec7857588f8faf212a067a` → `0acf9de9387b62255fa8c400fbb324f6517c84bf`。下文 `mobile/` 指 `src/mobe/core/edge/api/request_catalog/mobile/`，`application/` 指 `src/mobe/core/app/application/`，`新测试` 指 `tests/core/edge/api/ports/mobile/test_mobile_port_conformance.py`。除明确标注外行号均为新版。

## 阻塞项

无。现有生产及测试调用链未发现到达改动读取点时缺少成员、或将非 `None` 的不可调用值当成方法的实例。等价性限于这些调用链及符合端口的输入，不包括任意旧式鸭子类型。没有发现错误码、检查顺序、派发或撤销副作用的回归。

## 非阻塞备注（按影响排序）

1. **类型保证的边界。** `src/mobe/core/edge/api/ports/node/mobile.py:29-56`、`src/mobe/core/app/daemon_wiring/__init__.py:122`、`新测试:198-214`：十个**名字必需**，值可空。未来若把真实 daemon 的 `is_restore_complete` 明确替成 `None`，单看这个端口赋值和运行时成员存在性检查都允许，移动处理器将按已恢复处理；删除成员或换成不匹配的具体函数签名不是同一回事。另 `application/__init__.py:277-278` 的 `Any` 对应端口 `:38` 的 `object`，无法静态保证 store 类型，但 `mobile/methods.py:109-114,181-184` 仍实际校验。当前无真实错配。若希望保证生产配置始终完整，可在真实实例测试中直接断言生产必需方法可调用，尤其是恢复检查；不必删掉 edge 的缺省分支。
2. **测试证明了单项缺省，不等于证明所有组合和优先级。** `新测试:46-81,95-162,165-195` 以置 `None` 覆盖各个修改过的读取点；恢复探针缺省只直接测本地 status、Hello 和目录，未逐一走 Pair、RPC、流内重验。`mobile/methods.py:152-164` 仍先拒绝活动端口冲突，再检查 expose、ingress；`tests/daemon/mobile/test_methods.py:266,275` 测了冲突，但没有同时撤掉 expose。建议补一例活动端口冲突且 expose 为 `None` 仍为 `INVALID_ARGUMENT`，以及一例恢复探针缺省时已开流继续授权。当前顺序由差异核对确认，不是由这些单缺失测试独立保证。
3. **未类型化入口仍可接收不完整对象。** `src/mobe/core/edge/api/__init__.py:27-40`、`mobile/listener.py:95-112`：工厂和转发包装未标 app 类型，listener 收 `Any`。今后若把仅有 `mobe_home` 的替身用于实际握手，或交给重建函数，直接读 `app.is_restore_complete` / `app.mobile_ingress_target` 会 `AttributeError`；若传 `open_subscription=False`，目录不再据此判未就绪。当前没有该调用。建议以后扩展此类用例时使用带 `mobe_home` 的 `FakeDaemonApp`，并给重建包装补端口注解，而不是恢复字符串探测。

## 交叉核查证据

**1–2. 对象与生命周期。** `application/__init__.py:224-265,274-287,323-349,404,709,735-736` 提供 owner、实例状态及各 mixin 方法。`src/mobe/core/edge/api/ipc/router.py:241-278` 传 `self`；`application/onboarding/bootstrap/dispatcher.py:90-103,376-399` 在进入 registry 前排除 `mobile.pair.*`。`application/startup.py:664-677` 把同一实例交给 listener 和重建，`mobile/listener.py:108,286-309,364-368,394-399` 原样传入。`application/netendpoints/forwarding.py:139` 回调捕获 `self`，`src/mobe/core/edge/services/forwarding/supervisor.py:858-863` 调用；`application/shutdown.py:445-447,789` 清空内部 listener/supervisor 而非端口方法。未监听或停止时 ingress 方法返回 `None`，重建即返回 `None`，不是缺少方法。

`tests/daemon/mobile/support.py:106-180` 覆盖八个方法和 owner，`tests/support/application_port/node/mobile.py:8-13` 补齐原来没有的 opener，默认为 `None`。`tests/daemon/mobile/test_listener_e2e.py:141,203-214` 的 RPC 替身继承它；`:545-651` 的 `SimpleNamespace` 仅用于监听生命周期/路径，不送业务帧。`tests/daemon/mobile/stream/test_listener_stream.py:36` 绑定真实方法，`tests/daemon/mobile/stream/test_mobile_stream.py:215,336,722` 等挂载函数。另查 `tests/core/app/tailcat_proxy/test_daemon_tailcat_launch.py:151-158,178-200,231-235`：不完整的 forwarding harness 确实构造回调，但 fake supervisor 仅记录 kwargs，不执行移动重建。没发现将布尔值、字符串等写入这些方法槽的可达用例。`owner` 从来不是 callable 检查，仍检查非空字符串。

**3. 父版与新版逐路径对照。** 18 处读取的位置、次数与短路关系相同；以下为两版共同结果：

| 路径及证据 | 顺序和结果 |
|---|---|
| 本地四方法 `mobile/methods.py:97-114,189-236` | 先恢复（缺失放行，假值 `DAEMON_RESTORING`），再可信 UID（缺失 `TARGET_UNRESOLVED`）。store 缺失或错误类型 `DAEMON_ERROR`。status 先读公钥再取快照，无公钥仍成功且 `targetHost=null`；confirm 取 store 后确认；revoke 后无 pending 和 ACTIVE 才清端口，缺 unexpose 跳过调用仍成功。 |
| create `mobile/methods.py:123-170,189-194` | store → intro → 活动端口冲突 → expose 存在 → ingress 目标 → expose 调用 → create。缺 intro/expose 均 `FORWARDING_UNAVAILABLE` / `forwarding sidecar is not ready`；缺 ingress 同码 `mobile admission listener is not configured`，存在但目标无效为 `mobile admission listener is not running`。原调用异常映射不变。 |
| 重建 `mobile/methods.py:173-186` | 先取和校验 target，无效即返回 `None`；再依次取 UID、store，随后合并校验（UID 无效也仍读取 store），任一缺失或无活动端口均返回 `None`。 |
| Pair / PairStatus `mobile/admission.py:232-288,300-316,333-348` | 帧校验 → 恢复 → UID → 目标（显式 resolver 优先于实时公钥）→ store。无 UID 或无法解析目标为 `TARGET_NOT_FOUND/target-mismatch`，无 store 为 `DAEMON_ERROR`。 |
| Hello / 目录 `mobile/admission.py:153-164,388-413` | 帧校验 → 恢复 → UID → 目标 → store 鉴权 → 目录。无 UID 为 `CALLER_NOT_AUTHORIZED/owner-changed`，无目标为 `TARGET_NOT_FOUND/target-mismatch`，无 store 为 `DAEMON_ERROR`。流协商不依赖 opener；目录依次检查恢复、流 opener、readiness probe，缺 opener 为 `not-ready/false`。 |
| RPC / 流初验 `mobile/admission.py:517-539,607-629`、`mobile/stream/__init__.py:190-230,263-274,304-326` | 恢复、UID、目标、store 三类缺失错误同 Hello；再校验方法、参数等。RPC 在 schema 后再查恢复，需 selector 才取 owner；流校验绑定、能力、方法和参数后取 owner。无 owner 均 `CALLER_NOT_AUTHORIZED/owner-changed`。流再检查 opener，缺失为 `DAEMON_NOT_READY/not-dispatched`，在占用配额前。 |
| 活动流 `mobile/stream/__init__.py:334-372,435-438` | 授权依次查停止、恢复、可信 UID、owner、目标、store 与绑定；恢复探针缺失仍按就绪，其余身份/目标/store 缺失则授权失败，取消并丢弃后续帧。 |

**4–5. 签名与设计。** `src/mobe/core/edge/api/ports/node/mobile.py:10-56` 与 `application/__init__.py:274-287,341-345`、`application/netendpoints/forwarding.py:272-319`、`application/messaging/subscription/__init__.py:78-81`、`application/messaging/subscription/hub.py:170` 相容：expose 支持 `unexpose_previous=`，unexpose 可零参，opener 接受比 dict 更宽的 Mapping 和 `authorize=`，额外参数有默认值，返回上下文中的订阅支持位置参数 `next_frame(cancelled)`。未发现因 `| None` 掩盖的现有签名错误。`docs/design/application-port-2026-12-20.md:47-49` 要求显式可选、按 `None` 分支，不要求整体全有或全无。只缺流订阅但仍支持配对和 unary 是现有反例。按成员可空符合本次保留旧缺省语义的目标；将始终存在的方法收紧是生产端可选的加强，不阻塞。

**6. 测试与门禁。** `新测试:46-195` 共 19 个参数展开后的行为用例，另 `:198-214` 为真实 app 与替身的运行时结构检查。活跃流用例还断言取消回调和后续帧未发出。没有把缺属性或任意错误值伪装成受支持的 `None` 输入。父版 `scripts/ci/application-port-baseline.json:48-61` 只删 14 条（admission 4、methods 11、stream 3 次，共 18 次），新版 mobile 剩 0，新增 0。`src/mobe/core/edge/api/ports/__init__.py:29`、`src/mobe/core/edge/api/interface.py:22` 导出，组合根经公共面断言；没有反向导入 app、改 checker、放宽其他账本或新增豁免。

**验证边界。** 本次为独立静态审查，`git diff --check HEAD^ HEAD` 通过、工作树干净。未重跑 pytest、pyright、构建或 E2E，不把作者报告的测试数字当成独立实测。审查技能自动启动的后台代理已立即停止，未使用其结果。

## 处理结果

- 备注 1 已采纳：真实应用的一致性用例逐项断言九个方法可调用，恢复检查被置空时会失败。
- 备注 2 部分采纳：新增「活动端口冲突先于 expose 缺失」用例；恢复探针缺省时的流内重验未另加用例。
- 备注 3 未改：入口工厂的类型标注不在本片范围。
