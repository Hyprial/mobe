# 任务书：BetterAuth 承担 user-key 绑定签发

> 12 月 9 日复核。逐个 PR 的仓库、分支、依赖、验收和发布顺序见[实施台账](mobe-issuer-implementation-tracker.md)。本文件定义两仓共用的签发与验证契约。

## 背景

mobe（仓库 `Hyprial/mobe`）有一套「user-key」机制：每个 `(OIDC subject, deviceUid)` 在本机生成一把 Ed25519 签名密钥，用于给 service grant 等文档签名。签名要被**别的设备**信任，就必须有一个**签发方**证明「这把公钥属于这个用户的这台设备」。这份证明叫**绑定声明**（binding），是一枚 RS256 JWT。

当前状态：

- **验证器已写好，签发方不存在。** mobe 侧 `verify_binding` 与 `verify_revocations` 完整，有测试；生产装配里信任源是 `unavailable_binding`，`Signer` 默认 `enabled=False`，`user_key/publication` 拒绝发布。契约 `contract/identity/user-key.md` 写明「未交付生产发行 / 撤销 / 发布」。
- 现在的后果：service grant 的作者未签名（known problem KP-180）。
- 签发方由自建的登录服务 **Hyprial BetterAuth** 承担（仓库 `Infrastructure/hyprial-betterauth`，Cloudflare Workers + D1）。已有 `jwt` 插件持有 RS256 密钥对，通过 `jwks_uri` 公布公钥。隔离互通沿用 mobe 现有验证器，生产启用仍需核对手机端 WP1。

## 已确认的实施边界

Owner 已确认 BetterAuth 为配置的 issuer 下的主体签发绑定和撤销声明，D1 持久保存撤销事实。daemon 以公共客户端身份申请，Worker 从已验证凭据取得主体并验证申请设备持有相应的 Ed25519 私钥。两仓可先在隔离环境开发；生产启用沿用[实施台账](mobe-issuer-implementation-tracker.md)的 WP1、用途与运维验收条件。

## 要读的材料

**mobe**（分支 `dev`）：

- `src/mobe/core/domain/cells/kinds/user/user_key/binding.py` —— 验证器。**声明集合与类型头是硬约束，见下。**
- `src/mobe/core/domain/cells/kinds/user/user_key/{models,crypto,purposes,store}.py`
- `src/mobe/core/app/user_key/{service,verifier,policy,ipc,login_key,audit}.py` 与 `publication/`
- `src/mobe/core/app/identity/jwks/__init__.py` —— `JwksSource`，issuer 精确匹配、同源校验、≤256 个键、RSA ≥ 2048。
- `contract/identity/user-key.md`
- `src/mobe/kernel/impl/contracts/daemon/lifecycle_budgets.py` —— `USER_KEY_REVOCATION_MAX_AGE = 86400`。

**BetterAuth**（仓库 `Infrastructure/hyprial-betterauth`）：

- `AGENTS.md`、`README.md`、`docs/threat-model.md`、`docs/runbook.md`、`docs/decisions/0001-stack.md`
- `src/auth.ts` —— `jwt({ jwks: { keyPairConfig: { alg: "RS256", modulusLength: 2048 } }, jwt: { issuer, audience: issuer }, disableSettingJwtHeader: true })`；注意 `DISABLED_PATHS = ["/token"]` 关掉了 jwt 插件自己的 `/api/auth/token`。
- `src/worker.ts`、`src/claims.ts`、`migrations/0001_init.sql`、`migrations/0004_seed_mobe_client.sql`
- 公共客户端 `mobe`：`tokenEndpointAuthMethod = none`，scope `openid profile email offline_access`，grant 类型只有 device_code 与 refresh_token。
- BetterAuth 与 `@better-auth/oauth-provider` 钉在 1.7.28。升级需要 owner 批准。

## mobe 验证器的硬约束（签发方必须逐条满足）

绑定声明（`verify_binding`）：

| 项 | 要求 |
|---|---|
| header | 键集合**恰好**是 `{alg, kid, typ}`；`alg = "RS256"`；`typ = "mobe-user-key-binding+jwt"`；`kid` 为 1–1024 字符 |
| 签名 | RS256（PKCS#1 v1.5 + SHA-256），RSA ≥ 2048 位 |
| `iss` | 与调用方传入的 issuer 精确相等 |
| `aud` | **恰好** `"mobe-user-key"` |
| claims 键集合 | **恰好** `iss, aud, sub, name, owner, keyId, publicKey, keyAlg, deviceUid, iat, nbf, exp, jti`，一个不多一个不少 |
| `owner` | **恰好** `"mobe"` |
| `keyAlg` | **恰好** `"Ed25519"` |
| `keyId` | `ed25519:` 加原始公钥字节的 SHA-256 摘要的前 32 个小写十六进制字符（16 字节摘要前缀） |
| `publicKey` | 32 字节 Ed25519 公钥的规范标准 Base64，保留尾部填充。JWT 的三个段单独采用无填充 base64url。 |
| 时间 | `iat <= nbf <= now < exp <= iat + 30 * 86400`；三者都是非负整数 |
| 其余字符串 | 1–1024 字符，无控制字符、无代理对 |

撤销声明（`verify_revocations`）：

| 项 | 要求 |
|---|---|
| `typ` | `"mobe-user-key-revocations+jwt"` |
| claims 键集合 | **恰好** `iss, aud, sub, seq, revokedKeyIds, iat, exp` |
| `seq` | 非负安全整数。新增撤销项时递增，重复撤销幂等；同集合可按原序号刷新时间。接收端检查历史以拒绝回退。 |
| `revokedKeyIds` | 唯一 keyId 的完整列表，每项为 `ed25519:` 加 32 个小写十六进制字符。列表上限 4,096 项，同时整枚紧凑 JWT 长度须 ≤65,536 个 ASCII 字符。 |
| 时间 | `iat <= now < exp <= iat + 86400`（一天） |

当前验证器在本进程内记住序号、签发时间和撤销集合。PR 2 要让这些检查跨 daemon 重启生效。两仓以完整编码后的凭证做容量边界测试。即使新集合超出传输预算，D1 仍须保留全部撤销并停止签出新证明；已有缓存按原有有效期到期。

## 范围

### BetterAuth 侧

1. **绑定签发端点。** Worker 校验 `mobe` 公共客户端的访问凭据，从服务端认证结果派生 `sub` 及其对应的用户名。设备提交 `deviceUid`、Ed25519 `publicKey` 和与本次申请关联的持钥证明。绑定 JWT 的 `owner` 固定为 `mobe`，`name` 填写与主体对应的本地 owner 名称。
2. **撤销端点与账本。** 按用户维护 `seq` 与 `revokedKeyIds`；提供签发撤销声明的端点；声明有效期一天。
3. **迁移。** 新增一个编号的迁移文件。**已应用的迁移不可修改。**
4. **鉴权路径。** Worker 内部验证凭据对应的主体、客户端、账号及令牌有效状态；撤销操作要求同一主体重新认证。公共客户端继续使用既有登录配置。
5. **测试。** 用 mobe 验证器的规则写夹具：至少覆盖键集合多一个 / 少一个、`typ` 不符、`aud` 不符、`owner` 不符、`exp` 超过 30 天、RSA 2048 边界。
6. **文档。** 威胁模型重审；runbook 增加运维条目。

### mobe 侧

1. `OwnerKeyPort` 的生产数据源装配：`issuer`、`keys`、`subject`、`binding`、`revocations` 五个 callable 的真实实现（经 daemon 装配注入，**不能是 IPC 参数**）。
2. 打开 `Signer` 的生产用途（哪些 purpose 可用需要单独决定）。
3. **OrgFS 发布不在 PR 2。** PR 2 只消费/验证 issuer 的绑定，不在本仓设计 OrgFS 空间解析、受保护写入或跨 owner 读取；这些由 [OrgFS 条件 PR](mobe-issuer-implementation-tracker.md#公钥绑定发布协议orgfs-条件-pr-提案待评审) 负责。PR 2 的首个业务用途只固定 purpose、对象、版本和验签路径。
4. 更新 `contract/identity/user-key.md`。
5. 登录流程里请求绑定的时机：`ensure_login_user_key` 目前只建本地密钥。绑定需要在线，且要处理「登录成功但绑定失败」（登录不应因此失败）。

### 不在范围内

- 设备证书与 tailnet authority 客户端。它们与 Tailcat 现行准入重叠，是否删除由 owner 另行决定。
- 用 BetterAuth 承担组织成员、邀请、席位、授权。已有裁定：BetterAuth 只做登录，目录空间决定成员。

## 生命周期与发布前要补齐的决定

- 本人可从另一台设备重新认证后撤销丢失设备的 key。服务端按主体原子保存序号和已撤销集合。绑定最多 30 天，最后 7 天由 daemon 续订；接收端要求 24 小时以内有效的撤销声明。
- 账号删除、单次令牌或会话撤销、持久停用分别验收。持久停用属于登录/账号生命周期，不是 Org Cell/User Cell；BetterAuth 当前 runbook 仅覆盖前两类。PR 1 需说明持久停用状态从何处读取，或在发布前由 owner 明确调整这项交付。已经签发的离线证明按原期限失效。
- 不同 owner 的接收端必须取得 issuer 的 24 小时撤销声明。issuer 的 `lookup` 只允许本人，owner-home 只发布 binding JWT；PR 2 先验收同一主体、两台设备。若首个业务用途涉及不同 owner，由后续联调约定 binding 与 revocations 两份签名材料的传递/刷新路径；声明过期或取不到时返回 `unavailable`，不给 BetterAuth 增加跨主体查询。
- PR 2 只确定首个获准业务用途和消费端验签路径。OrgFS 的空间解析、受保护写入和跨 owner 读取权限由 OrgFS 条件 PR 负责，不在 PR 2。已预留的 purpose 仍须逐项获准并通过业务验收。

## 纪律

**mobe 仓库**（以它的 `AGENTS.md` 为准，这里是容易漏的几条）：

- 先读 `docs/reference/known-problems.md`；已登记且决定不修的不重复投入。
- 行为变化必须有先失败再通过的测试。
- 修改产品或测试结构后先跑两个结构门：
  `uv run --no-project --python 3.12 python scripts/ci/check_structural_limits.py` 与
  `uv run --no-project --python 3.12 python scripts/ci/check_module_boundaries.py`。
  每个含代码目录最多 7 个直接文件，每个代码文件最多 1000 行。
- 一律用 `uv`，不裸跑 `python` / `python3`。
- 不新增行内注释；决策记录写在文件头的决策块里。docstring 保留。
- 冻结错误码注册表 `src/mobe/error/codes.py` **只能增长**，新增一个码需要 owner 批准。
- 改变已发布字段语义须同步 `contract/`。
- 新增公开术语先进 `GLOSSARY.md`。
- CLI 与 GUI 只请求和渲染，业务逻辑在 daemon。
- 公开仓库不得含内网主机名、地址、个人标识、私人邮箱。

**BetterAuth 仓库**（以它的 `AGENTS.md` 为准）：

- 不得创建、修改、删除 Cloudflare 资源，除非 owner 明确批准该改动。
- 绝不把 token、密钥、密码、D1 导出或用户数据写进仓库、提交、消息或命令行。
- `BETTER_AUTH_SECRET`、`TURNSTILE_SECRET` 永不打印、回显、提交。不读 `.dev.vars`、`.env*`、生产 D1 / KV。
- 每次提交前跑 `npm run typecheck && npm test && npm run build`。保持 OIDC 契约测试为绿。
- 钉定的版本不要动。
- 已应用的迁移不可修改。
- `disabledPaths` 必须留在根上，`["/token"]` 不能禁到 `/api/auth/oauth2/token`。
- discovery 的 `issuer` 必须与 `BETTER_AUTH_URL` 逐字节相同。

**通用**：

- 先红后绿。焦点测试先行；改了 `src/mobe/` 才跑全量 `uv run --with libcst==1.9.0 pytest tests/` 与 `uv run ruff check .`。
- 真实环境场景如实报告 PASS / FAIL / BLOCKED，不用 skip 冒充结论。未测项写 UNKNOWN。
- 不提交、不推送、不开 PR，除非任务明确要求。不部署。

## 验收

BetterAuth：

- [ ] 绑定声明能被 mobe 的 `verify_binding` 原样通过（用真实的 RS256 密钥对与真实的 JWKS 路径，不是手写夹具）。
- [ ] 撤销声明由原版 `verify_revocations` 通过；用状态化 `OwnerKeyPort` 验收序号回退、同序号集合变化与同集合正常刷新。覆盖最后可传输的一枚、下一次撤销、重复撤销及并发操作。
- [ ] 键集合、`typ`、`aud`、`owner`、`keyAlg`、时长上限各有一条拒绝测试。
- [ ] `npm run typecheck && npm test && npm run build` 通过；OIDC 契约测试不变红。
- [ ] 威胁模型文档更新，覆盖「签发端点的鉴权」与「撤销权限」。

mobe：

- [ ] 在隔离环境里端到端：登录 → 本地建 key → 请求绑定 → 另一设备用 `OwnerKeyPort.lookup` 得到 `verified`。
- [ ] 撤销后 `lookup` 返回 `absent`；撤销声明过期后返回 `unavailable`，不回退为放行。
- [ ] JWKS 不可达是可区分的失败，不是放行。
- [ ] `contract/identity/user-key.md` 与实现一致。
- [ ] 两个结构门、焦点测试、Ruff 通过。

## 风险

- **在线依赖**：绑定与撤销都要求能访问 BetterAuth。离线设备在绑定过期后无法证明自己的 key。
- **版本漂移**：验证器的声明集合是精确匹配。任何一方改字段，另一方立即全量拒绝。建议在两个仓库里放同一份形状夹具，并互相引用提交号。
- **BetterAuth 的 refresh 整族失效**：BetterAuth 对同一 token 重复吊销、或重放轮换前的 refresh token，会删掉该账号在该 client 下的全部 refresh。若绑定流程要用 refresh token，必须串行并按身份代次 CAS 写回轮换结果。
- **发布**：Forgejo 的 `dev` 和 `main` 分别触发 staging 和生产代码部署。两个环境都要先应用对应的 D1 迁移；回退 Worker 时保留已提交的撤销事实。
