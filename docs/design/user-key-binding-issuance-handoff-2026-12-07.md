# 任务书：BetterAuth 承担 user-key 绑定签发

> 可直接转发。自含背景，不依赖任何会话上下文。

## 背景

mobe（仓库 `Hyprial/mobe`）有一套「user-key」机制：每个 `(OIDC subject, deviceUid)` 在本机生成一把 Ed25519 签名密钥，用于给 service grant 等文档签名。签名要被**别的设备**信任，就必须有一个**签发方**证明「这把公钥属于这个用户的这台设备」。这份证明叫**绑定声明**（binding），是一枚 RS256 JWT。

当前状态：

- **验证器已写好，签发方不存在。** mobe 侧 `verify_binding` 与 `verify_revocations` 完整，有测试；生产装配里信任源是 `unavailable_binding`，`Signer` 默认 `enabled=False`，`user_key/publication` 拒绝发布。契约 `contract/identity/user-key.md` 写明「未交付生产发行 / 撤销 / 发布」。
- 现在的后果：service grant 的作者未签名（known problem KP-180）。
- 已定的方向：签发方由自建的登录服务 **Hyprial BetterAuth** 承担（仓库 `Infrastructure/hyprial-betterauth`，Cloudflare Workers + D1）。它已经有一个 `jwt` 插件，持有 RS256 密钥对并通过 `jwks_uri` 公布公钥。评估结论是「签发方随手机端 WP1 加固包实施；在此之前冻结 mobe 侧的悬空验证器，不再扩展」。

本任务是把签发方做出来，并把 mobe 侧的信任源接上。**规模较大，横跨两个仓库，且需要先取得一项范围决定。**

## 先决条件：范围决定（必须先拿到）

BetterAuth 仓库的 `AGENTS.md` 写明：没有新的 owner 决定，不得扩大 MVP 范围。本任务要给它新增「替其它服务签发凭证」的职责，属于范围扩大。

开工前请 owner 明确确认：

1. BetterAuth 承担 user-key 绑定与撤销声明的签发。
2. 撤销账本（每个用户的 `seq` 与已撤销 `keyId` 列表）存在 BetterAuth 的 D1 里。
3. 绑定请求由谁发起、凭什么鉴权（见「待决定」一节）。

拿到确认之前，只做只读调研，不改代码。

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
| `keyId` | 等于 `key_id(publicKey)`，即 `ed25519:<32 字节十六进制>` |
| `publicKey` | base64url 解码后恰好 32 字节 |
| 时间 | `iat <= nbf <= now < exp <= iat + 30 * 86400`；三者都是非负整数 |
| 其余字符串 | 1–1024 字符，无控制字符、无代理对 |

撤销声明（`verify_revocations`）：

| 项 | 要求 |
|---|---|
| `typ` | `"mobe-user-key-revocations+jwt"` |
| claims 键集合 | **恰好** `iss, aud, sub, seq, revokedKeyIds, iat, exp` |
| `seq` | 非负整数，单调递增；验证器拒绝回退 |
| `revokedKeyIds` | 列表，≤ 4096 项，无重复，每项形如 `ed25519:<32 字节十六进制>` |
| 时间 | `iat <= now < exp <= iat + 86400`（一天） |

验证器的序列记忆只在本进程内，**不是**持久账本，也不是跨 daemon 的新鲜度证明。

## 范围

### BetterAuth 侧

1. **绑定签发端点。** 输入用户的 `sub`、设备 `deviceUid`、Ed25519 `publicKey`，签发上面形状的绑定声明。
2. **撤销端点与账本。** 按用户维护 `seq` 与 `revokedKeyIds`；提供签发撤销声明的端点；声明有效期一天。
3. **迁移。** 新增一个编号的迁移文件。**已应用的迁移不可修改。**
4. **鉴权路径。** 见「待决定」。
5. **测试。** 用 mobe 验证器的规则写夹具：至少覆盖键集合多一个 / 少一个、`typ` 不符、`aud` 不符、`owner` 不符、`exp` 超过 30 天、RSA 2048 边界。
6. **文档。** 威胁模型重审；runbook 增加运维条目。

### mobe 侧

1. `OwnerKeyPort` 的生产数据源装配：`issuer`、`keys`、`subject`、`binding`、`revocations` 五个 callable 的真实实现（经 daemon 装配注入，**不能是 IPC 参数**）。
2. 打开 `Signer` 的生产用途（哪些 purpose 可用需要单独决定）。
3. `user_key/publication` 从拒绝改为可用，或明确保留拒绝并写明原因。
4. 更新 `contract/identity/user-key.md`。
5. 登录流程里请求绑定的时机：`ensure_login_user_key` 目前只建本地密钥。绑定需要在线，且要处理「登录成功但绑定失败」（登录不应因此失败）。

### 不在范围内

- 设备证书与 tailnet authority 客户端。它们与 Tailcat 现行准入重叠，是否删除由 owner 另行决定。
- 用 BetterAuth 承担组织成员、邀请、席位、授权。已有裁定：BetterAuth 只做登录，目录空间决定成员。

## 待决定（需要 owner）

| # | 问题 | 备注 |
|---|---|---|
| 1 | 绑定请求凭什么鉴权 | `mobe` 是公共客户端，手里只有 opaque access token。RFC 7662 introspect 对公共客户端**不开放**（实测无 secret 调用返回 401 `invalid_client`）。可选：(a) 在 Worker 内部直接查 `oauthAccessToken` 表校验；(b) 新增一个只给 `mobe` 用的内部校验；(c) 给签发端点单独配一个 confidential client。任何一种都要进威胁模型 |
| 2 | 谁能撤销一把 key | 用户本人从任一已登录设备？还是只能从被撤销的设备？丢失设备场景要求前者 |
| 3 | 绑定的有效期 | 验证器上限 30 天。到期后由哪一方续订、离线设备怎么办 |
| 4 | 用户删除账号或被停用时，绑定如何失效 | BetterAuth 目前没有 admin 插件与封禁功能，撤销会话只能手写 SQL |
| 5 | 过期数据的保留期 | BetterAuth 目前没有清理任务 |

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
- [ ] 撤销声明能被 `verify_revocations` 原样通过；`seq` 回退被拒。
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
- **范围**：这件事横跨两个仓库，建议先出一份只读的实施计划并经评审，再动手。
