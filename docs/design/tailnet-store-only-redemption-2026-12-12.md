# Tailnet 分片 2：先审批，后兑换

2026-12-12 裁定，基线 `b300a4f389`。本稿替换[归一方案](tailnet-module-unification-2026-12-12.md)第 3、4 节中先 claim、再回调组织层审批的提议。以下是实施约束，不是已经上线的行为。

## 签发就是审批

组织层检查签发权限、父链和目标空间，持久化稳定操作标识和决定，经内部 `invite` 端口下推。Tailcat 在自己的存储中记录一次性邀请及准入条件：有效根网、目标作用域、邀请标识、截止时间、决定代次和相应的设备限制。不复制组织策略。落盘确认前不交付邀请；丢回复按原操作和参数重放，撤回后旧代次不得重新授权。

- **不限定用户的一次性链接。** 保留[现有直接邀请](org-cell-2026-12-03.md)的含义：`org.invite` 只需组织参数。签发决定为「代次 G 的这条链接在 T 前允许恰好一台设备进入作用域 S」。未预先登记的人也可使用，不增加申请或二次审批。开启接收的 `org.request` 自动签发路径同样可以签发这种链接。首次满足全部条件的传输认证对端取胜；消费、绑定经验证的主公钥及对端、必要的名册变化与回执一次提交。其他设备不得再兑。先撤销则不能消费。
- **已知设备的申请。** 组织层通过签发方 JWKS 验证 BetterAuth 证明 JWT，核验签发方、受众、期限、信箱和申请标识。签名 `sub` 必须等于申请者 UID，签名 `devicePublicKey` 必须与信箱记录一致。审批在目标 authority 的根网内将邀请及代次绑定到 `boundSubject`（该 UID）、`boundOwner`（原样保留 `preferred_username`）与 `boundClientPublic`（该 authority 专用的派生 X25519 公钥）。三项必须齐全，缺失或重试时变化均拒绝，不能改发不限定用户的链接。BetterAuth 证明该用户提交了这个公钥，私钥持有性由 Tailcat 在兑换时验证。

**裁定沿革（2026-12-12）。** #672、#689 原定已知设备在审批时固定 `masterPublic`。核对实际签名字段与密钥类型后，#674 改为固定 `devicePublicKey`。已知设备准入不使用主公钥，也不引入 Ed25519 签名、BetterAuth 变更或 D1 迁移。名册原有设备元数据保留。不限定用户的链接仍按 #689 验证主密钥持有性。

## 本地验证与提交

`src/mobe/core/domain/cells/kinds/org/network/request/requester/__init__.py:177–210` 和同级 `issuer.py:264–279` 使用面向 authority 派生的 `devicePublicKey`。`sidecar/mobe-tailcat/internal/membership/validation.go:182–189` 要求该公钥与 `masterPublic` 不同。两者不可改名替代。

2026-12-12 补充裁定：使用会话绑定的静态 X25519 密钥协商证明，不要求签名。`sidecar/mobe-tailcat/internal/engine/clients.go:240` 使用 `ClientPublic()` 作为 `masterPublic`，`sidecar/mobe-tailcat/internal/keys/keys.go:43–73` 持有 `key.NodePrivate` 并使用 HKDF 派生连接密钥。`sidecar/mobe-tailcat/go.mod` 所钉 `tailscale.com/types/key/node.go` 的 `NodePrivate.Public()` 调用 `curve25519.ScalarBaseMult`；它不是用户 Ed25519 签名密钥。证明使用 Go 标准库 `crypto/ecdh.X25519`、`crypto/hkdf`、`crypto/hmac`、`crypto/sha256` 和 `crypto/rand`，不自行实现曲线运算。私钥和派生的共享秘密不离开持钥端。

1. 在已认证的控制连接上，由 authority 对本次兑换生成独立、一次性的随机挑战，只在该连接、该请求和原有期限内有效。连接关闭、使用或超时即作废；不接受由申请者自行提供的新鲜度凭据。等待网络对端证明不依赖任何上层响应。
2. authority 从本地决定选择证明类型。已知设备必须先核对实测传输对端与 `boundClientPublic` 相等，再使用该公钥验证派生私钥持有性。不限定用户的链接使用主公钥验证主私钥持有性。兑换端用选定私钥与已固定的 authority 服务公钥协商，authority 用服务私钥与相应公钥协商。拒绝无效公钥、全零共享秘密或协商错误。
3. 两种证明的 HKDF-SHA256 用途标签不同，不互相回退。HMAC-SHA256 覆盖版本、实测对端、authority 身份与服务公钥、根网、作用域、邀请标识、代次、操作标识和本连接挑战。仅不限定用户的链接还覆盖主公钥。双方按[证明契约](../../contract/tailcat-admission/redeem-proof.md)编码。authority 使用 `hmac.Equal` 核验，并在提交前重读决定。证明仅供指定 authority 本地验证。

Tailcat 只读自身状态和认证传输，核对 authority、作用域、有效期、代次、撤销和设备条件。根网执行设备准入；子组织只使用已有有效根网设备，不另建网或扩大根网权限。成功只在原子提交后返回，无上行调用、等待、保留回复槽或 pending 对端码。重启后同一对端的同一操作通过证明及当前撤销检查后读原回执，不重复授权、不续租。重试须通过新连接的新挑战；挑战和 MAC 不进入持久操作身份或回执，不同语义的请求不能复用回执。未提交的失败不产生半个准入结果。

## 组织层事后对账

应用主动读取已提交的兑换结果和名册，按审批标识幂等完成目录与 ACL 写入，沿用已有成员行条件写和持久进度。重启、部分写入、丢回复均可重读。Tailcat 成功只代表网络阶段，不能冒充 OrgFS 席位。加入仍按 Tailnet → Zenoh → OrgFS，目录尚未就绪时按原预算恢复，不重复消费。撤回与兑换在 Tailcat 提交点定序：撤回先到即拒绝，兑换先到则按绑定目标对账撤权，不复活已移除成员、不误撤共享根网。上层在下推确认前不得报告撤回完成。

**撤销窗口。** 兑换时没有 BetterAuth 撤销通知或在线查询。上游撤销生效到 Tailcat 提交撤回之间，原决定仍可能被消费。组织层随后按当前决定和名册对账撤权，不能把上游撤销时间当成本地已拒绝的时间。

## 帧、升级与验收

撤掉兑换用的 `org-member-admit` / `org-member-admitted`。为挑战与证明、审批绑定、撤回和可重读结果同步修改版本化契约和两端实现。提交固定合成输入的双端 golden 向量，核对编码与预期 MAC，并包含错代次、错对端、错 authority、旧连接重放和无效公钥反例。保留同步 `invite-redeem` 成功后再 `roster-fetch` 的顺序。明确拒绝不支持的旧版本并写升级指南；不做双栈、降级、旧 claim 自动转换或迁移代码。`org-admission-read` 的发布、新鲜度与失效屏障单独排在本片之后，不作为兑换输入。

验收须覆盖无上层运行时的独立兑换、未登记用户、自动签发、已绑定设备、逐字段错配、无效证明、跨连接重放、并发消费、重启和丢回复、撤回竞态、子组织、目录部分成功恢复及旧版拒绝。以上场景均待实测。
