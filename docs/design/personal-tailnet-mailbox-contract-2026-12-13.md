# 个人 Tailnet 邮箱跨仓契约提案（2026-12-13）

状态：供 mobe owner 与 BetterAuth 负责人评审；**未获批准，不是现有服务契约，也不代表 live acceptance**。本稿仅提出个人设备准入邮箱的数据与行为边界，不定义现存 HTTP 路由，不修改 Cloudflare 资源或 mobe 公开 daemon 方法。

## 1. 目标与依据

P4 需要新设备向同账号的已在网设备请求一次性 Tailcat 邀请，并让新设备取回答复。BetterAuth 需提供以已核验用户身份隔离的 durable mailbox。组织请求邮箱已有独立实现，可作为 OIDC、凭据和 HTTP 传输边界的参考；个人邮箱的按 uid 隔离、schema 与路由仍需 BetterAuth 负责人确认。

现有仓内参照：

- 组织请求邮箱的本机凭据边界以已绑定的 `(issuer, uid, owner, identityGeneration)` 校验主体；通过 credential layer 刷新或复用面向 `mobe` 的 access token。token 在服务侧 HTTP 调用前后都重核绑定代次，锁不跨网络请求或等待；token 不暴露给 resident 逻辑。见 `src/mobe/core/domain/cells/kinds/user/onboarding/credentials/mailbox/auth.py` 和 `tests/daemon/identity/org_request_mailbox/test_mailbox_transport_and_auth.py`。
- BetterAuth HTTP wire contract 当前由显式 adapter 提供；缺少配置时拒绝猜路由。组织 mailbox 使用用户认证面提交请求，authority capability 保护 authority 专用查询/操作。个人 mailbox 不应复用或泄漏组织 mailbox capability；个人设备都在同一个 uid 范围内，但签发资格仍由 mobe 的 User Cell 投影和设备私钥证明判断。见 `.../credentials/mailbox/wire.py` 与同一测试文件。
- 用户身份由已提交身份中的 issuer 和原始 OIDC `sub` 绑定；User Cell ID、用户 UID 与显示名分离。服务端按已验证 token 的 issuer 与 sub 派生 uid，不采信请求体自报的 uid、owner 或用户名。见 `contract/identity/user-cell.md`。
- 已批准的个人 Tailnet 方案规定：Tailnet ID 为 User Cell ID；任一有效设备可签发；邮件请求按 uid 分键；邀请有效期不超过 3600 秒；邀请及担保绑定请求 id、新设备与代次；同设备同代不同公钥是冲突；个人 Tailcat 无租约。见 `docs/design/org-network-membership-2026-12-11.md` §8，尤其 §8.2–8.5、§8.10。
- Tailnet 模块归一设计把 P4 作为跨仓前置依赖，个人请求由邮箱提供请求、签发数据及兑换数据；daemon 仍只公开 `org.*` 与 `user.device.*`，不新增 `tailnet.*`。见 `docs/design/tailnet-module-unification-2026-12-12.md` §5。

本文将「请求方」「签发方」称为操作角色，不是 BetterAuth 账号角色。服务端只负责同一身份下的耐久排队、排序、原子状态变更和加密信封传递；设备资格、邀请签发、User Cell 写入、Tailcat 兑换及网络准入仍由 mobe/Tailcat 验证。

## 2. 参与者与信任边界

| 参与方 | 持有与责任 | 不得信任或代办 |
| --- | --- | --- |
| mobe 请求方 daemon（新设备） | 从当前已绑定登录获得 OIDC user access token；产生本机设备身份；向邮箱提交请求；核验回复后自行兑换邀请 | 不信任客户端传入的 uid、owner、issuer 或邮箱返回的裸邀请；邮箱应答不等于 Tailcat 已接受 |
| mobe 签发方 daemon（已在网设备） | 以本机已提交 User Cell 投影判断自己及目标代次有效；核验请求与设备资料；签发一次性邀请，写担保记录并预登记，再提交密文答复 | 不把「能读到 mailbox」当作签发资格；不得在担保/预登记未持久化前报告成功 |
| BetterAuth mailbox service（提案依赖） | 验证 mobe audience 的 access token，按经验证的 issuer+sub 隔离记录；原子认领、分页、限流、过期和中继不透明密文 | 不判定设备在 User Cell 中是否有效，不签发/兑换 Tailcat 邀请，不写 User Cell，不把请求内容或 bearer 交给其他 uid |
| OIDC issuer / credential layer | 签发并刷新当前 home 绑定的登录凭据；本机 credential layer 验证 issuer、sub、owner 与登录代次 | 不把 refresh/access token 交给业务调用者、日志或邮箱记录；服务端不得把用户名当作 subject |
| Tailcat 与 User Cell | 验证一次性邀请、签发者绑定、设备代次、担保链及本机名册状态 | 不依赖邮箱状态作为成员名册或网络准入真相 |

服务端数据分区键建议为 `HMAC-SHA-256(serverPartitionKey, canonicalIssuer || 0x00 || rawSub)`，不把 uid/邮箱写入 URL、日志索引或可枚举键名。mobe 的逻辑 UID 仍按 User Cell 规则由 `sub` 派生；服务端从验签 token 得到原始 `iss` 与 `sub` 后构造范围。跨 issuer 的相同 `sub` 必须落在不同分区。服务端不能从 body 接受一个分区键来替代 token 验证。

服务只能在 HTTPS、固定可信发行方 origin 上接受请求。mobe transport 不跟随任何重定向，包括同源重定向；不把 Authorization 转发到第二跳。服务端拒绝错误 audience、过期 token、issuer 不匹配或缺失 sub。访问令牌只用于当前请求，不写库、不写日志、不作为 mailbox capability 返回。

## 3. 身份认证与授权规则

### 3.1 本机客户端认证

1. 请求方和签发方都使用 credential layer 获取适用于 BetterAuth mailbox 的 mobe audience access token。调用前读取当前已绑定 `(issuer, uid, owner, identityGeneration)`；token 的 issuer、sub 与 owner claim 必须符合现有 wire contract。HTTP 完成后再次检查登录代次和 home 绑定。logout/relogin 与请求并发时，本次结果 fail closed，不得被旧登录代次消费。
2. OIDC bearer 证明「此调用属于该账号」，不证明该设备在 User Cell 中有效。涉及设备身份的请求另有设备密钥签名；涉及签发的邀请则仍由 Tailcat 与 User Cell 规则证明。
3. BetterAuth 从验签 token 的 `iss`、`sub` 唯一确定 mailbox 范围。拒绝使用 body 中的 `uid`、`owner`、`preferred_username` 或邮箱地址作授权键。显示名变化不得改变 mailbox。
4. mobe 对带密文的 DTO、异常与日志实行 secret hygiene：access/refresh token、私钥、完整邀请、密文正文都不出现在 `repr`、诊断或普通日志中。解析失败使用闭合错误，不附带原始响应体或异常文本。

### 3.2 服务端授权

- **提交请求：** 必须有有效 mobe audience user token。允许设备尚未登记为有效成员，以支持本人新设备申请；要求请求签名绑定同一 token 主体派生出的 User Cell ID、request id、目标设备代次及本次幂等键。邮箱服务验证签名格式和签名，不判断担保链。每账号与每设备施加有界速率/未决数限制。
- **列出/读取请求：** 有效 token 的 `(iss, sub)` 与分区键匹配即可。该账号的任一登录设备都能读同一队列。只有 pending 请求返回完整签名请求证明；终态行仅返回状态、时间与结果摘要/游标，不向同账号外泄数据。
- **认领请求（权限待裁定）：** 当前草案只要求有效 token 且同分区，claim 是短暂排他租约，不是已批准设备角色；因此按这个服务端规则，任一同 uid 的登录设备都可能占有 lease。mobe 只允许符合资格的签发方继续验证、签名和完成。是否应在 mailbox 层增加 device-bound proof-of-possession 并限制为已登记设备，尚待 owner 与 BetterAuth 负责人裁定；两种策略未定前不能冻结 schema 或把「无资格设备不能 claim」列为服务验收断言。若保持账号级 claim，须接受恶意/失窃的同账号设备可暂时占用 lease 的可用性影响。
- **答复/拒绝：** 有效 token 且同分区；只允许持有当前 claim 租约的客户端提交。服务端以 CAS 将 pending 转入唯一终态，密文回复必须与 requestId、由 token 确定的 issuer/uid 分区、原请求完整 target、目标设备代次和邀请过期时间绑定。服务端无法独立证明发件设备资格；mobe 签发方必须先通过本地投影验证并签名，接收设备在兑换前复验签名和邀请。
- **取消请求：** 有效 token 且同分区；请求方须证明原请求私钥，且只可取消尚未认领的请求。已有 claim 或终态时拒绝，避免撤掉签发方正在处理的请求。
- **服务运维：** BetterAuth 服务内部维护操作不得通过用户 API 暴露跨 uid 搜索或批量读取。运维访问需独立的最小权限、审计和保留规则，且不向审计记录写入 bearer、签名正文或密文。

## 4. 提议的数据契约

以下是字段草案，不是当前 BetterAuth schema。JSON 使用 UTF-8、canonical JSON；时间均为 Unix 毫秒整数。字段名采用 lowerCamelCase 仅为示例，可由两端定稿。所有 ID 与 cursor 都是不透明随机值，客户端不得解析其内部结构。

### 4.1 提交设备请求

抽象操作名：`submit personal-device admission request`（不是既有 endpoint 名称）。

请求体建议：

```json
{
  "protocol": "mobe-personal-device-admission-v1",
  "idempotencyKey": "<random-256-bit-value>",
  "requestId": "<client-generated-random-id>",
  "createdAt": 1800000000000,
  "expiresAt": 1800003600000,
  "target": {
    "deviceId": "<device-id>",
    "deviceGeneration": 4,
    "userKeyId": "<key-id>",
    "userPublicKey": "<base64url-32-byte-ed25519-public-key>",
    "tailcatMasterPublic": "<opaque-tailcat-public-key>",
    "mailboxEncryptionPublicKey": "<base64url-32-byte-x25519-public-key>"
  },
  "requestNonce": "<base64url-128-bit-random-value>",
  "signature": "<base64url-signature-over-canonical-request>"
}
```

服务端取 `issuer` 与 `sub` 自 access token，并在逻辑视图中关联规范 UID；不接受调用者指定 uid。`deviceGeneration` 是设备密钥/设备事件代次，不是本机 `identityGeneration` 登录代次。后者由 mobe 本机在网络调用前后检查，不作为账号间共享字段。

`target` 是提交、list 和 read 共用的完整对象，结构与字段集合必须逐字一致，不能在分页 DTO 中缩减为另一种 target。提交体携带原始 32-byte 随机 `idempotencyKey` 的 canonical base64url 编码；服务端与客户端均计算 `idempotencyKeyDigest = base64url(SHA-256(decodedKeyBytes))`。原始键只用于提交和后续幂等重试，不出现在 submit/list/read 响应投影、日志或签名输入中；三个响应投影都包含同一个 `idempotencyKeyDigest`。`signature` 由 `target.userPublicKey` 对下列签名输入作 domain-separated 签名：UTF-8 域分隔串 `mobe/personal-device-admission/request/v1`，随后是 RFC 8785 JCS 编码的对象 `{"issuer": <canonical token iss>, "uid": <canonical mobe uid derived from token sub>, "protocol": ..., "idempotencyKeyDigest": <base64url SHA-256 digest>, "requestId": ..., "createdAt": ..., "expiresAt": ..., "target": <完整 target>, "requestNonce": ...}`。issuer 与 uid 不放入客户端请求体供服务端信任；签名方从当前已验证本机绑定构造，BetterAuth 从同次 access token 验签结果重建同一输入后验签。两端使用完全相同的 issuer canonicalization 和 uid 派生规则。服务端仅做密码学格式与签名验证；签名通过不等于设备已在 User Cell 获得准入。target 中的 public keys 是公开资料，但仍按可关联个人设备资料保护。

请求方在提交前从已有 User Cell/device state 取得或创建本机材料，并遵循第 8 节批准的首设备/零成员治理。若具体 P4 流程要求邮箱请求先于 User Cell 设备事件写入，`userPublicKey` 仍须是新设备当前登录主体下生成的公钥，不能由 mailbox 服务代生成。

成功响应建议：与 list 的单行记录使用同一 request projection（`idempotencyKeyDigest`、完整 target、原始设备签名、requestProof、state、stateVersion、envelopeDigest、terminalReceipt）；只附加 `cursor`，不返回原始幂等键。初次提交后 `state` 为 `pending`、`stateVersion` 为 1、`envelopeDigest` 和 `terminalReceipt` 为 null。这样客户端提交响应、后续 list 与按 id read 能逐字段比较同一请求，而不是维护三种不兼容的 DTO。

### 4.2 列出请求与游标

抽象操作名：`list personal-device admission requests`。参数为 `afterCursor`（可省略）、`limit`（建议默认 50、最大 200）、`state`（建议 `pending` 或 `all`）。响应：

```json
{
  "items": [
    {
      "requestId": "<opaque-request-id>",
      "idempotencyKeyDigest": "<base64url-sha256-of-32-key-bytes>",
      "protocol": "mobe-personal-device-admission-v1",
      "createdAt": 1800000000000,
      "expiresAt": 1800003600000,
      "target": {
        "deviceId": "<device-id>",
        "deviceGeneration": 4,
        "userKeyId": "<key-id>",
        "userPublicKey": "<base64url-32-byte-ed25519-public-key>",
        "tailcatMasterPublic": "<opaque-tailcat-public-key>",
        "mailboxEncryptionPublicKey": "<base64url-32-byte-x25519-public-key>"
      },
      "requestNonce": "<base64url-128-bit-random-value>",
      "signature": "<base64url-signature-over-principal-and-request>",
      "requestProof": "<service-signed-short-lived-proof>",
      "state": "pending",
      "stateVersion": 1,
      "envelopeDigest": null,
      "terminalReceipt": null,
      "cursor": "<opaque-row-cursor>"
    }
  ],
  "nextCursor": "<opaque-account-cursor-or-null>",
  "hasMore": false,
  "cursorResetRequired": false
}
```

### 4.2.1 按 requestId 读取与取回答复

抽象操作名：`read personal-device admission request`。调用只给 `requestId`；服务端以 access token 验证出的 `(issuer, sub)` 找到该分区中的行，不接受 body 中的 uid、deviceId 或 target 覆盖值。其他分区中的同名 id 与不存在 id 均映射成同一 `NOT_FOUND`。

响应使用与 list 完全相同的 `requestId`、`idempotencyKeyDigest`、`protocol`、时间、完整 `target`、`requestNonce`、`signature`、`requestProof`、`state`、`stateVersion`、`envelopeDigest` 和 `terminalReceipt` 字段，再带 `result`；不返回原始幂等键：

```json
{
  "requestId": "<opaque-request-id>",
  "idempotencyKeyDigest": "<base64url-sha256-of-32-key-bytes>",
  "protocol": "mobe-personal-device-admission-v1",
  "createdAt": 1800000000000,
  "expiresAt": 1800003600000,
  "target": {
    "deviceId": "<device-id>",
    "deviceGeneration": 4,
    "userKeyId": "<key-id>",
    "userPublicKey": "<base64url-32-byte-ed25519-public-key>",
    "tailcatMasterPublic": "<opaque-tailcat-public-key>",
    "mailboxEncryptionPublicKey": "<base64url-32-byte-x25519-public-key>"
  },
  "requestNonce": "<base64url-128-bit-random-value>",
  "signature": "<base64url-signature-over-principal-and-request>",
  "requestProof": "<service-signed-short-lived-proof>",
  "state": "approved",
  "stateVersion": 2,
  "envelopeDigest": "<sha256-of-canonical-envelope>",
  "terminalReceipt": "<service-signed-terminal-receipt>",
  "result": {
    "decision": "approved",
    "envelope": {
      "version": 1,
      "suite": "HPKE-X25519-HKDF-SHA256-AES256GCM",
      "info": "mobe/personal-device-admission/envelope/v1",
      "enc": "<base64url-ephemeral-encapsulation>",
      "aad": {
        "protocol": "mobe-personal-device-admission-v1",
        "issuer": "<canonical-issuer-from-authenticated-token>",
        "uid": "<canonical-mobe-uid-from-authenticated-token>",
        "requestId": "<opaque-request-id>",
        "target": {
          "deviceId": "<device-id>",
          "deviceGeneration": 4,
          "userKeyId": "<key-id>",
          "userPublicKey": "<base64url-32-byte-ed25519-public-key>",
          "tailcatMasterPublic": "<opaque-tailcat-public-key>",
          "mailboxEncryptionPublicKey": "<base64url-32-byte-x25519-public-key>"
        },
        "issuerDevice": {
          "deviceId": "<issuer-device-id>",
          "deviceGeneration": 2,
          "userKeyId": "<issuer-key-id>"
        },
        "expiresAt": 1800003600000
      },
      "ciphertext": "<base64url-authenticated-ciphertext>"
    }
  }
}
```

`result` 按状态闭合：`pending` 时为 null；`approved` 时必须含完整 envelope，签名 terminalReceipt 位于同级顶层字段；`rejected` 时只含 `decision` 和枚举 `reasonCode`，其签名 terminalReceipt 同样位于顶层；`expired`/`cancelled` 时只含对应 decision 与顶层 terminalReceipt。list 的 `items` 保留同一状态和 receipt，但不下发大体积 envelope，只给 `envelopeDigest`。因此 list 显示 approved 后，read 能取回同一 approved envelope；list/read 的 `idempotencyKeyDigest`、requestProof、target、stateVersion、terminalReceipt 与 envelopeDigest 必须一致。read 不消费、不延长 TTL、不改变状态；重复 read 返回同一已提交版本。新设备只有在完整 target 的 `deviceId`、`deviceGeneration`、公钥与本机请求一致且设备签名验证通过时才接受 envelope。邮箱服务验证 OIDC 分区与其 service proof；mobe 还须验签 requestProof/terminalReceipt 并检查上述 target 相等性。

服务端在提交时生成并持久化一个不可变 `requestProof`，绑定 canonical issuer/uid、requestId、idempotencyKeyDigest、原始签名输入摘要、完整 targetDigest、createdAt、expiresAt、proofExpiresAt 和 jti；`proofExpiresAt` 建议设为 `expiresAt + 24h`，覆盖最晚完成后 24 小时的终态读取窗口。该 proof 不随 stateVersion 改变，故 submit、list 和 read 对同一行返回逐字节相同的 proof。approved/rejected/expired/cancelled 终态 receipt 则绑定 issuer/uid、requestId、targetDigest、stateVersion、decision、envelopeDigest 或拒绝码、completedAt 和 terminal jti；receipt 在 CAS 提交时生成并固定，list/read 必须一致。两类签名都由 BetterAuth 服务密钥签发；mobe 只信任固定配置的服务验签根及固定 audience，不从 token 或响应动态发现任意验签 URL。所有读取响应都由同一 account 分区授权，不能用 service proof 代替该授权。

建议游标由服务端按 uid 分区单调推进，但对客户端表现为不可伪造的不透明值。游标只用于增量发现，不是授权凭据。请求方和签发方都可在 cursor 过期/未知时重新列出尚存记录；服务端返回 `cursorResetRequired=true`，此时客户端清除该邮箱的本地游标并做一次完整分页。游标不得跨 issuer、uid 或 mailbox 复用。分页在同一快照上排序，建议按 `(createdAt, requestId)` 稳定排序，避免并发写入导致跳行；客户端按 requestId 去重。

`requestProof` 是 BetterAuth 对不可变请求行关键字段摘要签发并保存的服务签名证明，建议包含 `iss`（服务）、固定 `aud`、canonical `issuer`、canonical `uid`、`requestId`、`idempotencyKeyDigest`、完整 `targetDigest`、`requestDigest`、`createdAt`、`expiresAt`、固定的 `proofExpiresAt`、`iat` 和 `jti`。它不携带 OIDC bearer，不代替原始设备签名，也不作为网络准入凭据。其字节值在 request 生命周期内不变；状态变更由独立 terminalReceipt 证明。若 BetterAuth 不提供签名证明，两端需共同决定由 mailbox 服务签署哪类可验证回执；不得静默改为信任数据库返回的未经认证行。

### 4.3 原子认领

抽象操作名：`claim personal-device admission request`。请求字段：`requestId`、`claimId`（随机幂等键）、`claimLeaseSeconds`（服务端限定，建议 60 秒）、`requestProofDigest`。响应字段：`claimId`、`leaseExpiresAt`、当前 `state` 与 cursor。只有一个未过期 claim 可持有 pending 行；相同 `(requestId, claimId)` 重试返回原 lease，不同 claim 在租约期间返回 `already_claimed`。lease 到期后行仍是 pending，同 uid 的认证客户端可再次申请认领；该认证是否必须附带已登记设备的 proof 仍按第 3.2 节待裁定。

claim 的短租约解决同账号多设备同时轮询时重复签发的问题；它不是签发授权。旧 claimant 在租约到期后再答复必须失败，即便没有看到新 claimant。服务端对 claim 与终态 CAS，避免双答复。

### 4.4 答复密文

抽象操作名：`complete personal-device admission request`。答复建议只允许 `approved` 或 `rejected`。服务端字段：

```json
{
  "requestId": "<opaque-request-id>",
  "claimId": "<claim-id>",
  "idempotencyKey": "<random-256-bit-value>",
  "decision": "approved",
  "envelope": {
    "version": 1,
    "suite": "HPKE-X25519-HKDF-SHA256-AES256GCM",
    "info": "mobe/personal-device-admission/envelope/v1",
    "enc": "<base64url-ephemeral-encapsulation>",
    "aad": {
      "protocol": "mobe-personal-device-admission-v1",
      "issuer": "<canonical-issuer-from-authenticated-token>",
      "uid": "<canonical-mobe-uid-from-authenticated-token>",
      "requestId": "<opaque-request-id>",
      "target": {
        "deviceId": "<device-id>",
        "deviceGeneration": 4,
        "userKeyId": "<key-id>",
        "userPublicKey": "<base64url-32-byte-ed25519-public-key>",
        "tailcatMasterPublic": "<opaque-tailcat-public-key>",
        "mailboxEncryptionPublicKey": "<base64url-32-byte-x25519-public-key>"
      },
      "issuerDevice": {
        "deviceId": "<issuer-device-id>",
        "deviceGeneration": 2,
        "userKeyId": "<issuer-key-id>"
      },
      "expiresAt": 1800003600000
    },
    "ciphertext": "<base64url-authenticated-ciphertext>"
  },
  "issuerDevice": {
    "deviceId": "<issuer-device-id>",
    "deviceGeneration": 2,
    "userKeyId": "<issuer-key-id>",
    "signature": "<base64url-signature-over-envelope-digest-and-request-id>"
  }
}
```

建议加密套件为 RFC 9180 HPKE Base mode，KEM `DHKEM(X25519, HKDF-SHA256)`、KDF `HKDF-SHA256`、AEAD `AES-256-GCM`；这是本稿的**明确提案**，不是已确认的 mobe 密码实现。封装方对 `target.mailboxEncryptionPublicKey` 执行 `SetupBaseS(pkR, info)`，然后以 canonical AAD bytes 调用一次 `Seal(aad, plaintext)`；接收方按 RFC 9180 用 `enc` 与本机私钥执行 `SetupBaseR(enc, skR, info)` 后调用 `Open(aad, ciphertext)`。`info` 固定为 UTF-8/ASCII 字节串 `mobe/personal-device-admission/envelope/v1`，不得加前后缀或随请求变化。AAD 的字段集合固定为示例中的 `protocol, issuer, uid, requestId, target, issuerDevice, expiresAt`；所有字符串采用既定 canonical issuer/uid 与 base64url 表示，整数限安全 JSON 整数；以 RFC 8785 JCS 序列化为 UTF-8 bytes，作为 HPKE 的 AAD。HPKE 序列号从新建 context 的 0 开始，nonce 按 RFC 9180 从该 context 派生；wire **不包含自选 nonce 字段**，接收方不能自行提供 nonce。

密文明文仅包含完成兑换所需的邀请和绑定元数据：`requestId`、被邀请 uid/User Cell ID、目标 deviceId+generation+`tailcatMasterPublic`、签发方 deviceId+generation+公钥标识、Tailcat 邀请字节、邀请过期时间、协议版本。不得包含私钥、refresh token、OIDC access token 或不相关的个人资料。签发方签名覆盖 canonical AAD bytes 与密文摘要；接收方按完全相同的字段集合和 JCS 规则重建 AAD，任一字段差异即解封失败。

拒绝答复不携带自由文本，可携带枚举 `reasonCode`（例如 `device_not_eligible`、`request_stale`、`unsupported_protocol`）。无需给出会泄漏其他设备状态的解释。签发方私钥只在本机使用。邮箱服务只能存储 opaque envelope；不解析、不改写、不解密。

接收设备必须在解密后逐字段核验 requestId、目标设备/代次、uid/User Cell 绑定、Tailcat master key、邀请过期时间和签发设备签名，并按现有个人模式校验邀请只使用一次且签发方成为成员而非 authority。邮箱 `approved` 只表示有一份回复，不表示已兑换或已加入；兑换回执走现有 Tailcat/join 结果路径。

## 5. 请求状态、并发与重放

建议服务端状态机：

```text
不存在 ──提交──> pending ──claim──> pending + lease
                     │                 │
                     │                 ├─lease 到期──> pending
                     │                 ├─批准 CAS──> approved
                     │                 ├─拒绝 CAS──> rejected
                     │                 └─请求过期──> expired
                     ├─取消（无人 claim）──> cancelled
                     └─TTL──> expired
```

1. **幂等提交：** 唯一键建议为 `(issuer, sub, idempotencyKeyDigest)`。相同键且 body digest 相同，返回原 `requestId`、状态、时间和 cursor；相同键而摘要不同，返回 `IDEMPOTENCY_CONFLICT`。服务端不得在 submit/list/read 投影中返回原始幂等键。同一设备代次及相同 request nonce 的并发副本应返回原行；同一 `(deviceId, generation)` 配不同 `userPublicKey`、`tailcatMasterPublic` 或 mailbox encryption key 时拒绝为冲突，不能悄悄覆盖。
2. **并发 claimant：** claim 以行版本 CAS。首个有效 claim 获得租约；其他客户端得到可重试 `REQUEST_CLAIMED` 和 `retryAfterMs`。claim 不延长请求 expiresAt。claim 租约到期释放回 pending；服务端不得自动重签或替用户决定。
3. **幂等完成：** 完成操作以 `(requestId, idempotencyKey)` 唯一。相同键和完全相同密文/决定重试，返回相同终态回执；同键不同内容返回冲突。已完成行永不被另一 claim 或另一答复覆盖。服务端先提交终态，再答复客户端；如果网络响应丢失，调用者读取原 requestId 查明结果，不生成新邀请作为重试。
4. **重放：** 新的 claim/complete 写操作遇到过期 request、过期 claim 或已消费的操作 `jti` 均拒绝；read 在 requestProof 的固定 `proofExpiresAt` 前可验证并读取保留中的原行。设备签名覆盖 requestNonce 与请求 id；相同签名重放只命中原幂等行，不产生第二条请求。Tailcat 的一次性邀请防止把同一密文在 mailbox 之外兑换多次。
5. **邀请与担保先后：** mobe 签发方按已批准个人设计先写担保记录并在本机名册预登记，再完成邮箱 CAS。任一步结果未知时先查询本地 durable User Cell / Tailcat 回执及原 requestId；不得为相同请求生成不同目标邀请。若签发方已完成本地写入而邮箱提交失败，原操作可按原 idempotencyKey 恢复；若邮箱终态已提交而客户端未收到，按原 requestId 读回，不再签第二份。
6. **撤销竞态：** 签发方在完成前重核自己的有效投影、目标设备代次和请求仍在有效期内。设备被撤销或登录代次变化时停止操作。若请求签发完成后、兑换前签发者失效，接收方按 User Cell 担保链与撤销投影拒绝不再有效的签发，不因 mailbox 的 approved 状态绕过治理。

## 6. 生命周期与保留

下列时限是服务容量与恢复行为的建议值，需 BetterAuth owner 批准后才可成为实现约束：

| 数据 | 建议保留 | 到期动作 | 理由 |
| --- | --- | --- | --- |
| `pending` 请求及请求签名/公开设备键 | 最长 1 小时（与获批邀请上限一致） | 转为 `expired`，停止 claim/完成；随后按终态保留期清除正文 | 未获答复的新设备可有限时间内轮询，避免积累长期设备资料 |
| claim | 60 秒 | 释放 lease 回 pending，若请求已过期则进入 expired | 允许 claimant 崩溃后其他有效设备接手 |
| terminal 状态、请求公开字段、答复密文 | 24 小时 | 删除正文、签名、密文和设备键，仅留短期去重墓碑 | 给离线请求方一次合理取回/诊断窗口 |
| 幂等墓碑（分区键内、key hash、body digest、终态摘要） | 终态清理后再保留 7 天 | 删除墓碑 | 防止服务端清理后短期重放创建第二份请求；墓碑不含原始幂等键或正文 |
| 增量 cursor 变更日志 | 7 天 | 使旧 cursor 返回 `CURSOR_EXPIRED` / resetRequired | 支持离线设备增量追赶；超过窗口执行完整扫描 |
| 访问 token、私钥、解密后的邀请 | 不得存储 | 请求结束即释放；不得进入日志、trace、队列或备份 | 这些是即时认证/签发材料，不是邮箱数据 |

邮箱记录不能成为 User Cell、Tailcat 名册或 invitation authority 的第二份 durable 真相。邮箱终态删除不会撤销已经写入的 User Cell 担保或 Tailcat 邀请回执；设备移除通过已批准的 User Cell 撤销与 Tailcat 流程传播。BetterAuth 必须说明数据库副本、备份、可观测平台和灾备恢复是否遵循同一删除窗口；如果无法在备份中按行删除，应明确最长备份残留时长并由 owner 评估，而不能宣称已彻底删除。

## 7. 错误映射与重试

错误响应只返回固定 machine code、可选 `retryAfterMs` 和 requestId（仅服务端已确认该调用属于该 uid 后）。不得回显数据库键、其他 uid 的存在性、密文、OIDC token、JWT、私钥或异常文本。HTTP 状态是建议映射，确切 code/schema 待 BetterAuth owner 定稿。

| 建议错误码 | 建议 HTTP | mobe 含义 | 客户端动作 |
| --- | --- | --- | --- |
| `UNAUTHENTICATED` | 401 | token 无效、过期或 audience 错误 | credential layer 最多刷新一次后重试原请求；刷新拒绝则要求重新登录；不记录 token |
| `FORBIDDEN` | 403 | token 有效但操作/claim 不符 | 不自动重试；检查本机身份/请求签名或结束操作 |
| `NOT_FOUND` | 404 | request 不存在、已清理或不属于本 uid | 不区分他 uid 的对象是否存在；不重试旧 id，必要时完整列队 |
| `REQUEST_EXPIRED` | 410 | pending/claim/邀请窗口已过 | 结束原操作。需再请求时产生新 requestId 与幂等键，不重用旧密文 |
| `STATE_CONFLICT` | 409 | 已有终态、claim 过期或 CAS 不匹配 | 先读取原 requestId 终态；不可盲目提交新邀请 |
| `IDEMPOTENCY_CONFLICT` | 409 | 同幂等键对应不同正文 | 客户端实现错误或 key 碰撞；停止，保留脱敏诊断，不换同一操作内容 |
| `REQUEST_CLAIMED` | 409 | 同 uid 其他设备持有活跃 claim | 按服务给出的 retryAfterMs 有界等待，再重新列出；客户端不得本地自签或抢占 |
| `RATE_LIMITED` | 429 | 账号、设备或服务额度限制 | 尊重 retryAfterMs，施加本地退避；不绕开账号分区或并行暴力重试 |
| `CURSOR_EXPIRED` | 410 | 增量日志已裁剪 | 丢弃该 mailbox 的本地 cursor，完整分页后继续；按 requestId 去重 |
| `PAYLOAD_INVALID` | 400 | schema、长度、签名或 canonical encoding 不合法 | 不重试原 payload；返回不含原始数据的稳定错误 |
| `SERVICE_UNAVAILABLE` | 5xx/超时 | 服务端不可用或响应未知 | 对查询安全重试；提交/claim/完成必须使用原幂等键并先查原 requestId，绝不创建新邀请来解决未知结果 |

已有组织邮箱的错误类型、能力 token 或 HTTP 路由不自动成为个人邮箱接口。mobe credential layer 可复用闭合异常、redirect refusal、issuer binding、有限 401 refresh 与 `retryAfterMs` 模式；个人服务错误码及版本兼容仍需独立协商。

## 8. Renderer、CLI 与 daemon 能力边界

- 个人 mailbox 的 access token 刷新、OIDC claim 验证和 HTTP transport 属于 credential-owned 内部 port；不向 GUI renderer、CLI 参数、插件、agent 或普通业务 service 暴露 bearer、refresh token、BetterAuth capability 或原始 wire client。
- renderer 只通过现有 daemon request 能力请求状态/用户操作；浏览器不能选择 mailbox URL、issuer、uid、device 身份、签发资格或 BetterAuth driver，也不能直接访问 mailbox 服务。
- CLI 仅呈现 daemon 提供的请求状态及显式 owner 操作。若未来增加交互命令，它不得读取凭据文件、打印密文或绕过 daemon/User Cell 授权；本稿不新增 CLI 命令。
- daemon P4 经内部 credential port 与 mailbox 交互；Tailnet 生命周期统一模块消费已验证的 User Cell scope/投影及不透明邀请值。公开面仍按现有 `user.device.*` 方法规划，不公开 `tailnet.*`，不创建第二份 inbox、设备 roster、成员资格或 invitation authority。
- mailbox 服务不接入 GUI 请求路径；GUI 数据请求继续只经 daemon request 一条路径。

## 9. 依赖与待 BetterAuth owner 决策

下列事项是开工前的依赖确认，不表示已有裁定：

1. **认证入口与部署范围：**个人 mailbox 使用哪个 BetterAuth issuer/audience 和 token 验证配置？是否为现有 mobe OIDC issuer 下的 user access token，还是另有服务端 audience？不得要求 mobe 将 refresh token 发给 BetterAuth mailbox。
2. **隔离键：**确认以规范化 issuer+原始 sub（导出逻辑 uid）联合隔离，而非裸 uid；确认分区键由服务端在验签后生成并是否采用 keyed hash。
3. **API 形状与版本：**批准抽象的 submit/list/read/claim/complete/cancel 操作、HTTP 方法/路径、schema 字段上限、分页快照和兼容策略。本文有意未写任何现存 endpoint 名称。
4. **请求证明：**确认不可变 requestProof 与终态 receipt 的签名算法、密钥轮换、固定验签根配置和 audience；确认 proofExpiresAt 窗口、canonical issuer/uid 表示及 JCS 输入。若不提供服务签名证明，提供两端认可且能保证 submit/list/read 一致性的等价完整性证明。
5. **授权边界与 claim 裁定：**确认服务只按账号认证与邮箱内 CAS 授权、由 mobe 签名方验证有效设备和担保链，还是要求 mailbox 自身对 claim 强制 device-bound proof-of-possession。当前账号级 claim 草案允许任一同 uid 登录设备短暂占有 lease；不得同时要求 mobe 测试证明无资格设备不能 claim。若 owner 决定 claim 只允许有效已登记设备，须给出可由 BetterAuth 独立验证的 device proof、签名 canonicalization、密钥轮换和撤销新鲜度来源；仅有 mobe 本地判断不足以让服务端拒绝 claim。裁定前该能力标记为 unresolved，不作为可实现的既定契约。
6. **密文格式：**批准 HPKE suite、AAD 与被加密邀请字段，确认现有 mobe crypto 是否支持该 suite；若不支持，先决定跨端可互操作的成熟格式，不能把未确认的 `mailbox_seal` 当成已定义协议。
7. **并发与容量：**批准 60 秒 claim lease、每 uid/device 的 pending 上限、账号与设备速率限制、最大页数/字段字节数，以及恢复语义。
8. **保留与删除：**批准 1 小时 pending、24 小时终态、7 天墓碑和 cursor 的建议值；确认日志、备份、缓存、灾备及数据主体删除如何执行。
9. **拒绝与风控：**确认服务是否需要人工 abuse review；若需要，reviewer 只能接触最小元数据，不能获得密文明文/解密密钥或跨 uid 查询能力。具体策略不在本稿臆造。
10. **跨仓发布顺序：**先有可用的 uid-scoped mailbox server contract 与独立 wire golden，再启动 mobe P4 客户端片；两端版本协商与失败回滚方式需明确。该依赖不能由 mobe 侧 mock 绿灯替代。

需要 owner 决定 mobe 侧的 requestProof 验签根与 public key 是否由 BetterAuth wire contract 配置提供；不可从请求数据猜测地址或信任动态 `iss` 指向的任意 URL。

## 10. 分侧验证计划与验收状态

本稿没有执行实现或真实服务验证。下表是 P4 实施的验收计划；在获得对应隔离环境与授权前均为 BLOCKED，不得记为 PASS。

### BetterAuth service 侧

- 单测/契约测试：验证 token 的签名、issuer、audience、过期、sub 缺失/错误拒绝；相同 sub 不同 issuer 隔离；body 伪造 uid 无效。
- 并发测试：同幂等键相同正文返回同一结果、不同正文冲突；同时 claim 恰好一方成功；lease 到期可接手；旧 claim 不可答复；两个 complete 只提交一个终态。
- 生命周期测试：pending/claim/终态/墓碑/cursor 到期边界；过期游标 reset；删除不留下 payload/ciphertext/signature；限流可恢复。
- 安全测试：日志、trace、错误、告警与备份索引不含 bearer、完整请求签名、邀请或密文明文；redirect/origin 配置不可将 bearer 发往第二跳；密文仅作为不透明字节往返。
- 需要 BetterAuth 私有测试环境、正式 token 验签配置和数据保留实现；当前 **BLOCKED**。

### mobe producer/consumer 侧

- 使用隔离 home、隔离 issuer/JWKS 与 fake mailbox wire：登录代次变化前后 fail closed；token claim 错误拒绝；请求 canonical signature、同键重放与 payload conflict；cursor 翻页、重复行去重、reset 恢复。
- 对 signer 验证 User Cell 有效投影、撤销、同代公钥冲突；无资格设备不得签发、签名或 complete。claim 是否要求已登记设备 proof 尚待裁定，因此测试分别验证账号级 lease/CAS，或在 owner 选择 device-bound 方案后验证对应拒绝条件；不得在裁定前声称服务能识别无资格 claimant。签发过程在担保/本机登记失败时不得提交 approved；回复未知时按原 requestId 恢复。
- HPKE 解封对错误 AAD、错误目标设备/代次、过期邀请、密文篡改和错误签发方签名 fail closed；正确密文仍需 Tailcat 一次性兑换，再经个人模式双设备互通场景核验。
- 断网、超时、401 一次刷新、429 retryAfter、提交响应丢失与 BetterAuth 重启均按原 idempotencyKey/requestId 恢复；不重复签发、不误报已加入。
- mobe 单测/契约测试只能证明本地 wire 与隔离 fake 的行为。实际 BetterAuth、双设备 Tailcat、Zenoh 和个人空间同步需 staging/设备环境；当前真实链路 **BLOCKED**。

## 11. 明确不在本提案范围

- 任何 mobe 产品实现、公开方法、MethodSpec/OpenAPI 变更、CLI/GUI 修改或 Tailcat Go 变更。
- 组织 mailbox 的替换、迁移或 schema 兼容承诺。
- BetterAuth 路由 URL、Cloudflare 资源、部署密钥、认证密钥来源或生产账号操作。
- 通过邮箱证明用户设备已被担保、在线、已加入 Tailnet 或拥有跨设备写权限。
- 由邮箱重试 Tailcat 邀请兑换、写 User Cell、建立成员名册或同步个人空间。

## 参考

- `docs/design/org-network-membership-2026-12-11.md` §8：个人 Tailnet 已批准模型与 P4 前置依赖。
- `docs/design/tailnet-module-unification-2026-12-12.md` §5：个人 Tailnet 接入统一网络成员模块的分片。
- `contract/identity/user-cell.md`：issuer/sub/home/writer 身份绑定、User Cell 设备记录和签名语义。
- `tests/daemon/identity/org_request_mailbox/test_mailbox_transport_and_auth.py`：现有组织邮箱的 OIDC/传输边界执行性证据；其 endpoint/schema 不构成本提案的个人邮箱契约。
