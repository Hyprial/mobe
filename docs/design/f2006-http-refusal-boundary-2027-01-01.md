# F20.06 受管模型网关的明确拒绝边界

当前状态：提案（待 #3542 设计审阅；不改变现有验收判据）

0.5.7 · #3180 · 设计补充 #3542 · 原设计 #3320 · 缺陷 #3225

## 目的

F20.06 要以原请求的 HTTP 回执证明限时授权已经拒绝。现有 mobe forwarding/service-connect 只负责通用端口准入、映射撤下和 TCP 连接收紧。它不能读取或改写 Magpie 的 HTTP 响应体。到期后的连接关闭、`TimeoutError`、502 或模型列表消失不能替代原请求的明确拒绝。

## 责任边界

### mobe 与通用边车

mobe 继续负责以下步骤，并保留原授权来源和设备绑定。

- 暴露端按服务种类、组织、授权编号、设备公钥和 `expiresAtMs` 计算准入，阻止到期后的新拨号。
- 到期或撤销时停止受影响连接的双向传输，撤下接收端失效 mapping/provider，并让其他有效授权继续可用。
- 对在途请求执行交付前的截止核对。无法证明交付被拦截时保持隔离和阻塞。
- 不在 mobe 内伪造 HTTP 响应，不把通用 TCP/HTTP 连接错误改写成 `not_found_error`，不新增第二个 HTTP 网关。

通用 service-connect 仍只支持既有 `tcp`/`http` 转发语义。普通服务不承担模型级错误体契约。

### Magpie/provider HTTP 端

受管 `model-gateway` 的实际 HTTP 端必须提供模型级拒绝能力。原授权失效、provider 被撤下或模型不存在时，原请求入口须返回：

- HTTP 状态 `404`
- JSON 错误对象，`error.type` 恰为 `not_found_error`
- `error.message` 包含请求中的完整模型 ID，且不能用同名模型或其他 provider 代替

在途答复已到上游但尚未交付时，Magpie/provider 必须丢弃迟到答案并对原请求返回上述明确拒绝。流式响应须在截止点停止，不能补发剩余片段。无法在 HTTP 端保证该行为时，不能把 generic timeout、502、连接重置或后续请求的 404 作为 F20.06 通过证据。

## 能力与兼容

mobe 只对声明支持模型级拒绝的受管 provider 启用限时 `model-gateway` 路径。声明能力至少包含版本化的 `model-not-found-http-v1` 及 provider 版本。缺少能力或能力未知时，限时路径保持 fail-closed，返回未支持并阻止交付，不能降级为仅关闭 generic sidecar 映射。旧 Magpie binary 若不能提供能力，F20.06 保持 BLOCKED，并把上游 Magpie/provider 改动作为外部依赖单列。

## 最小实现分层

1. **mobe 层（本仓库）** 保留现有 #3238/#3225 设备准入、映射撤下和在途传输闸门。补充 provider 能力读取和 `model-not-found-http-v1` 记录，缺能力时拒绝创建限时 model-gateway mapping。增加契约、版本兼容及 fail-closed 单测。
2. **Magpie/provider 层（外部仓库或已授权 binary）** 实现能力声明、按原授权来源的模型查找、404 `not_found_error` 响应和在途/流式截止交付拦截。mobe 不在本仓库实现或改写 Magpie HTTP 处理器。
3. **真实复验** 在隔离 provider 与受控上游记录同一原请求的 started、upstream arrival、release/delivery、HTTP status/body、授权状态和 mapping 状态。没有独立 withdrawal 证据时结果是 BLOCKED。

## 验收边界

同一模型 ID 至少覆盖到期前正常问答、跨截止在途答复、到期后新问、原请求重试和显式 unexpose。只有原请求收到 `404`、`not_found_error` 和完整模型 ID，且原授权已撤下并无其他有效授权替代时才可判 PASS。通用错误、连接断开、响应超时、502、503、模型列表消失或后续另一次请求的 404 只能判 BLOCKED。

## 非目标

不改变普通 service-connect 的 generic TCP/HTTP forwarding，不在 mobe 内新增 HTTP 代理或 provider 状态机，不修改外部 Magpie binary，不修改验收脚本，不降低 #3320/#3139 已有判据。

## 实施映射

- 设计：#3542（本文件，依赖并补充 #3320/#3326）
- mobe 实现节点：#3180/#3321 的独立 model-gateway capability/fail-closed 层，待设计合入后再开实现 PR
- 外部依赖：Magpie/provider 的 `model-not-found-http-v1` 能力与 HTTP 回执实现
- 缺陷与验收：#3225、F20.06，真实安装、跨设备和签名包证据保持 UNKNOWN/BLOCKED
