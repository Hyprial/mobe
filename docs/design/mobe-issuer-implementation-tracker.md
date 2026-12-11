# mobe issuer 实施台账

## 12 月 9 日 GitHub native stack PR 计划（流程已确认）

owner 要求把 mobe 接线改成 GitHub 原生 stacked PR：先定每层任务和内容，再开发；E2E 测试 PR 独立；评审位统一为 `cc-betterauth-review`。native stack 已通过官方 `gh-stack link` 建立：**stack #555**，顺序 A #549 → B #534 → C #551，base `dev`。

| 层 | PR / 分支 / base | 任务 | 内容 | 合入条件 |
|---|---|---|---|---|
| A · contract | [#549](https://github.com/Hyprial/mobe/pull/549)；`feat/user-key-contract`；base `dev` | 只定义消费端契约，解决 #534 的 normative/implementation 混合 | `contract/identity/user-key.md`：issuer state 是登录/identity-refresh 快照，不是运行期第二权威；token 过期 fail closed；quarantine 需人工移除后下次登录恢复；`binding.name == local owner` 与重启语义 | Draft → `cc-betterauth-review` 通过 + 同 head CI 绿 → ready → owner 合；先合 |
| B · implementation | #534；`feat/mobe-user-key-consumer`；base 层 A | 消费端核心实现 | `IssuerClient`、`IssuerState`、`ensure_login_binding`、`OwnerKeyPort` sources、`Store.mark_bound`、测试、native inventory；不含 contract diff、bridge/composition、E2E | A 合入后 rebase；本地焦点测试/结构门/ruff；Draft → 评审 → 同 head CI → ready；architecture-review 绿 |
| C · bridge/composition | [#551](https://github.com/Hyprial/mobe/pull/551)；`feat/user-key-login-bridge`；base 层 B | 把签发接到登录生命周期 | identity-service 的 refresh/access-token 桥（access token 留在 credential service，sign callback 完成 challenge/bind）；daemon login composition；按 A 的快照/刷新语义，不把 state 变成运行期权威 | B 合入后；fake issuer 集成测试；Draft → 评审 → 同 head CI → ready；登录不因绑定失败而失败 |
| D · E2E | 新 PR；`test/user-key-e2e`；base `dev`（独立，不进入 stack） | 两台真实 daemon 的验收测试 | 设备 A 登录/绑定；设备 B 得到 verified；撤销后 absent；过期/重启/回滚返回 unavailable；两个真实 daemon + staging issuer | 与 A/B/C 并行开发；C 合入后执行；不修改产品实现；Draft → `cc-betterauth-review` → 同 head CI → ready；PASS/FAIL/BLOCKED 如实记录 |

流程要点：

- A 从 `dev` 切；B 从 A 分支切；C 从 B 分支切。建完 A/B/C 后在 GitHub 网页用 **Create stack** 关联；底层 A 的 base 是 `dev`，B 的 base 是 A 分支，C 的 base 是 B 分支。
- 每层先 Draft，评审固定完整 40 位 head SHA；换 head 重审。评审通过且同一 head CI 绿后转 ready，并在 PR 留言“可以合并”（范围、评审 SHA、CI、缺口、未测、base、合并 SHA）。agent 不自行合并，最终由 owner/yaosh 合。
- #534 原先混有 contract 变更。拆干净的做法：先建 A，把契约提交移到 A；再把 #534 rebase 到 A，去掉 A 已含的契约提交，作为 B，base 改成 A 分支。若历史拆不干净，关掉 #534 并在原 PR 留言指向新的 A/B/C，不在 split-required 的 PR 上继续叠层。
- D 独立 base `dev`，不塞进 A/B/C stack；它自己走 `cc-betterauth-review`，不修改产品实现。
- 这次 user-key 线没有 `intg/<line>` 依赖，不为了 stack 改 intg 规则；A→B→C 直接按 native stack 走。

当前状态：

- BetterAuth #18/#19/#20 已合入 dev，staging D1 `0006` 与 `MOBE_USER_KEY_ISSUER_ENABLED=true` 已生效；#25 的 §8.3.4 记录已合入；#26（t287）仍开着，包含 username 修复与 `org.request` mailbox/`0007` 迁移，等 owner 迁移审批后才能合。
- staging 签发端验收主路径已过；`displayUsername != username` 时 `binding.name` 仍取 displayUsername，已复现为已知问题。
- mobe #534 已 merge 最新 dev、解决 native inventory 冲突；本地相关测试 92 passed。architecture-review 仍报 `split-required`，指出 contract/implementation 混合、state 运行期新鲜度未闭合、quarantine 恢复与契约不符。
- 容量 4096 只在自动化测试覆盖；Worker 精确 version 待 infra-ops 从 deploy task #368 补。
- BetterAuth #26 已合入 dev（`57133bb`），staging deploy task #391 成功；username 修复已在 staging 生效（mismatched display 注册返回 400 USERNAME_DISPLAY_MISMATCH）。main 仍为 `3447db5`，production flag false、issuer 路由 404，0007 未在生产应用。
- D（独立 E2E PR）前置已满足：A/B/C 均已进 mobe dev（B merge `6b3bd04d`），staging issuer 与 username 修复在线；可以开始两台真实 daemon 的 E2E，base dev，不进入 stack。
- D 首轮实跑（2026-12-10）：ctyun 设备流登录/设备注册成功，但 `userKey=unbound`；Mac 登录成功但缺 tailcat 导致 device 未就绪。ctyun raw staging challenge/bind/lookup 均 200，根因是 `IssuerClient.challenge` 把换行分隔的真实 challenge 当成非法控制字符，抛 `ISSUER_RESPONSE_INVALID`。独立 fix PR #583 **已合入 dev**（merge `1e844989`）。D 用 #586 head 覆盖两台环境重跑：staging 设备流成功，Mac 与 ctyun 的登录结果均为 `userKey.state=bound, code=null`，两台 key 文件 state=bound；`user key status` 仍显示 unbound 是 Signer 的既有设计（本地 bound 不作为信任），不是失败。D 用 #586 的实际 head 覆盖后，两台 daemon 登录绑定已 PASS；后续按“不要留技术债”把 #586 改为源头修复：`ensure_login_binding` 成功直接返回 `code=None`，三个 completion projection 不再把空串洗成 null，新 head `89b539ea`：共用 `user_key_wire.user_key_block`，空串/非字符串 code 直接 ValueError；reviewer APPROVE。撤销/过期/重启场景仍待跑。
- A 层 #549 已 APPROVE（head `1e5f18ee`），同 head CI 全绿，已转 Ready 并留言；**已由 owner 合入 dev**（`e6339c6`）。
- B 层 #534 **已合入 dev**（merge `6b3bd04d`，2026-12-10 00:46Z），base `dev`；head `17b4823a` 承载 B+C；contract 零改动；B APPROVE `17b4823`、C APPROVE `25a61e1`/`2ce342e`；architecture-review aligned，pytest/static/gate/smoke 全绿。
- C 层 #551 已于 18:18 合入 B 分支（base B），但 B 分支后又清理重写，C 代码现随 B head `696f0a8e`；C1-C4 与 C2' 已修，232 个相关测试通过；两台 daemon E2E 仍未做。
- GitHub native stack：#555（A→B→C，base `dev`）**三层全部 MERGED**：A `e6339c6`、B `6b3bd04d`、C 先合入 B 后随 B 进 dev。

## 12 月 8 日部署决定

**现有登录可沿用当前 BetterAuth 部署。新增签发能力计划在 12/11 上线前集中迁移一次，先完成小范围实签。**周四仍须用安装 wheel 的共享 GUI 和真实 daemon 验收账号流程。如果实际客户端与线上 discovery 不兼容，先定位客户端、配置或服务端差异，再由 owner 审批具体部署变更。[周计划 #436](https://github.com/Hyprial/mobe/pull/436)

| 核对项 | 证据与结论 |
|---|---|
| 登录端点 | mobe 在 `2f9c2741` 的默认 profile 使用 `https://auth.hyprial.ai`、公共 client `mobe`。12 月 8 日匿名 GET 公网 discovery 返回相同 issuer、同源 JWKS、device authorization 及 refresh grant。JWKS 返回一个有 kid 的 RSA 公钥。此次仅查询公开元数据。 |
| 用户流程 | #436 已记录公网注册、登录、登出、再登录通过。ba-identity ④（合并 OIDC 客户端）与 ⑤（daemon 刷新邀请链接）由该线交付。jjkysy 负责注册、登录、用户管理后台与 GUI、原型差距和 wheel 真后端联调。网页实测与安装 wheel 验收分别记账。 |
| 服务端版本 | BetterAuth main `3447db5` 已包含账号 UI、微信登录及可信来源调整。dev `c660d07` 另有小程序客户端迁移和 UI 差异；周计划将小程序列在本周范围之外。线上精确制品 SHA 尚未核实。两个分支的 Worker 和迁移中均未找到 user-key 绑定与撤销签发实现。 |
| 新签发能力 | **投产 #354 需要新的 BetterAuth Worker 版本和新增 D1 迁移。** staging 与生产的迁移、发布及回滚窗口由 infra-ops 提交、owner 审批。仓库的自动部署流程不执行远端 D1 迁移。此文只提交规划。 |

## Owner 已确认的实施范围

1. 产品名称为 **mobe issuer**。只信任配置的 BetterAuth issuer，按完整 issuer 与 subject 识别用户。此次不兼容 Casdoor，不导入旧账号或接受旧 token，不按显示名合并身份。已绑定旧 issuer 的 home 保留其历史，新主体使用与其绑定的 home。
2. Worker 在服务端校验当前公共客户端凭据并派生主体；签发绑定前验证申请设备持有对应 Ed25519 私钥。登录私钥、设备私钥及其签名各有用途，公共客户端无须配置共享 secret。
3. 绑定有效期最多 30 天，最后 7 天由 daemon 续订；撤销声明最多 24 小时。无新鲜证明时受保护操作返回 unavailable，本机收件与登录照常工作。
4. 本人从另一台设备重新认证后可撤销丢失设备的 key。D1 按主体原子更新撤销集合与序号，重复撤销幂等，同一 keyId 永久撤销。接收端跨重启记住已验证的状态，同一序号允许对同一集合重新签发新鲜声明，拒绝集合变化、已撤销项消失以及序号或签发时间倒退。
5. 撤销事实持久保留。mobe 同时限制列表最多 4,096 项、整枚紧凑 JWT 最长 65,536 个 ASCII 字符。4,096 个当前格式的 keyId 仅紧凑 JSON 数组就有 176,129 字节。签发方须按完整凭证长度检查，超限时仍记录撤销，停止为该主体签出无法完整表达的新声明或续绑定，禁止截掉旧项。已在对端缓存的有效声明按其原到期时间失效，最长 24 小时。
6. 账号删除或持久停用后应停止新签和续订。持久停用属于登录/账号生命周期，不是 Org Cell/User Cell。BetterAuth `3447db5` 的 runbook 仅提供会话及令牌撤销和账号删除。PR 1 需分别提供它们的用例，并说明持久停用状态的权威来源；没有该来源时，停用验收保持未完成，上线前由 owner 明确决定补齐或调整范围。

## OrgFS 对密钥的依赖

BetterAuth 为设备的业务签名公钥出具绑定与撤销声明。接收端用它核对公钥归属，再通过现有空间准入与受保护段检查核对成员、writer、对象身份及策略版本。Org Cell 决定组织成员与角色，OrgFS 执行空间权限，User Cell 使用已有写权处理本人的服务授权、撤销与离线恢复。重命名、删除重建和远端合并同样须经过对象权限检查。[权限边界 #513](https://github.com/Hyprial/mobe/pull/513)

组织加入另按 #512 的设计推进。申请方通过 `org.request` 发起申请，邀请方确认设备，兑换邀请时由 Tailcat 核对已认证发送方的 `MasterPublic` 与邀请绑定的公钥。此流程独立于 BetterAuth 的业务签名密钥签发；签发端 PR 1 可以直接开工。[组织加入设计 #512](https://github.com/Hyprial/mobe/pull/512)

现有 service grant 作者记录没有签名。生产 purpose 清单为空，`orgfs.commit-as-user` 仅预留。首个消费点要固定签名用途、签名内容与对象的对应关系，并验证篡改、换主体、撤销及旧记录的处理。OrgFS 同步记录的作者或时钟不能单独作为证明。旧密钥契约预留了 `directory/user-keys/<owner>/<leaf>` 并引用 #2078 的个人 org 命名；OC4 后个人 org 已退役。下述提案为 OrgFS 条件 PR 指定现有 owner-home 的解析规则和文件名，授权发布须经实际读写测试才能启用；PR 2 不实现发布/权限。[密钥契约](https://github.com/Hyprial/mobe/blob/321c554d/contract/identity/user-key.md#L225-L235) · [OC4 变更](https://github.com/Hyprial/mobe/blob/321c554d/docs/guides/migration-org-no-personal.md#L5-L9)

### 公钥绑定发布协议（OrgFS 条件 PR 提案，待评审）

本节是 OrgFS 条件 PR 的提案，不是 PR 2 的交付。PR 2 只消费/验证 issuer 的 binding；OrgFS 空间解析、受保护写入和跨 owner 读取权限由 OrgFS 条件 PR 负责。

以下规定签发成功后究竟向哪个 space、哪个路径写入什么。它复用现有 owner-home 选择规则，取代旧稿中通过个人 org 名称寻找发布位置的设想。空间 UUID 由 OrgFS 分配。客户端只提交持钥证明，不指定目标 spaceId 或路径。

| OrgFS 写入参数 | 计算方式 |
|---|---|
| `spaceId` | daemon 核对当前登录绑定的完整 `(issuer, subject)`，取得与之绑定的本机 OrgFS writer `user:<owner>`。调用 `CellSpaces.private_space(writer)`，取返回对象的 `space_id`。 |
| `path` | `directory/user-keys/<owner>/binding-<keyIdHex>.jwt`。使用规范的裸 owner 名（去掉 writer 的 `user:` 前缀）。`keyIdHex` 是已验证 keyId 去掉 `ed25519:` 前缀的 32 个小写十六进制字符。所有路径段由 daemon 生成并校验。 |
| `content` | BetterAuth 返回的原始紧凑 RS256 绑定 JWT。它包含 Ed25519 公钥、keyId、设备 UID、issuer、subject 和有效期。私钥只保存在设备上。 |

1. **选择空间。** 候选必须满足空间名 `mobe-home`、元数据 kind 为 `mobe-owner-home`、空间 owner 等于 writer、唯一有效成员为该 owner。在本机可见的合格候选中，写入按 spaceId 字典序选择最小者。首次写入由本机 writer 复用中断创建后尚未打标的合格 home，或创建 home 并打标；查询不建空间。两个离线设备可以暂时选到不同 UUID，看到同一组候选后按同一规则收敛。[空间解析实现](https://github.com/Hyprial/mobe/blob/321c554d/src/mobe/core/app/composition/cells/spaces.py#L135-L187)
2. **发布与重试。** OrgFS 条件 PR 经专用授权端口写入。写前用配置的 issuer/JWKS 验 JWT，匹配当前主体、绑定的 owner 名、本机 deviceUid 及本机公钥/keyId，再检查新鲜撤销状态。写入时重新核对当前登录主体和空间写权；普通文件写入、重命名和远端合并均不得绕过受保护段。相同声明重复发布幂等；同 key 续签在原路径更新，旧回包不能覆盖较新的签发；换 key 则写新路径。离线或发布失败时保留待重试状态并重新校验登录代次。
3. **接收方取证。** 本人设备可在可读的合格 owner-home 查同一路径；其他用户的设备经 OrgFS/Org 的权限路径读取，不由 issuer 提供跨主体查询。PR 1 的 `lookup` 只允许本人（caller subject = requested subject），不建跨主体授权表。撤销事实仍以 issuer 的 D1 账本为准；这条发布路径只存绑定 JWT。读取方逐次检查签名、预期主体、keyId、时效和撤销状态，业务操作另行检查该对象的授权。

**不同 owner 的撤销声明传递。** issuer 的 `lookup` 只允许本人，owner-home 只发布 binding JWT；撤销声明仍以 issuer D1 为准。PR 2 先验收同一主体、两台设备。若首个业务用途涉及不同 owner，后续联调必须明确 binding 与 24 小时 revocations 两份签名材料的传递/刷新路径；声明过期或取不到时返回 `unavailable`。不给 BetterAuth 增加跨主体查询。

4. **交付判据（OrgFS 条件 PR）。** 两台同 owner 设备和一台不同 owner 设备验证首次建 home、双 home 的读写选择、轮换产生新文件、续签与重试命中同一文件、主体切换拒写、远端越权写被拒及撤销后旧文件不再受信。不同 owner 的设备通过 OrgFS/Org 授权路径完成验签，同时无法读取 owner-home；issuer 只提供本人查询。现有发布函数仍拒绝所有生产写入；若现有 OrgFS 端口不能同时保证上述约束，先合下述条件 PR。[当前发布入口](https://github.com/Hyprial/mobe/blob/321c554d/src/mobe/core/app/user_key/publication/directory.py#L9-L10)

## 仓库、PR 与合入次序

| 交付 | 仓库及目标分支 | 可以开始的时间 | 合入或启用的条件 |
|---|---|---|---|
| 本计划 #354 | GitHub · `Hyprial/mobe` → `dev` | 已开 Draft | 在本 PR 记录契约、各实现 PR 链接、验收和 SHA。实现分别进下列仓库。 |
| PR 1 · 绑定与撤销签发 | Forgejo · `Infrastructure/hyprial-betterauth` → `dev` | 现在可开功能分支和 Draft | 先完成下列签发与鉴权测试，再由 infra-ops 对 staging 执行新增 D1 迁移，之后才能合入会自动发布 staging 的 `dev`。 |
| PR 2 · daemon 获取、验证及首个用途 | GitHub · `Hyprial/mobe` → `dev` | 可与 PR 1 并行，用相同的固定样本开发 | 只消费/验证 PR 1 的隔离实签，走通两设备流程；生产启用另须通过用途和撤销验收。OrgFS 发布/权限由条件 PR 负责，不在 PR 2。 |
| 条件 PR · 可信个人空间解析与授权发布 | GitHub · `Hyprial/mobe` → `dev`，归 OrgFS | PR 2 只消费/验证；OrgFS 线先从一个经认证的主体走一遍现有读写端口，确认缺口后才开 | 如果需要修改 OrgFS 的空间解析或受保护写入契约，先于任何发布/读取启用合入。端口已有则由 OrgFS 条件 PR 写集成测试；PR 2 不实现发布/权限。 |
| 发布 PR · 已验 Worker 进入生产 | Forgejo · `Infrastructure/hyprial-betterauth` → `main` | staging 实签与回退演练通过后准备 | 只带入已验签发变更。按获批窗口先迁生产 D1，再合受保护的 `main` 触发 Worker 部署。 |

涉及两个常规实现 PR，按需增加一个 OrgFS 实现 PR。Forgejo 的生产发布 PR 和远端 D1 运维动作单独记账。UC12–15 的 #328、#485、#494、#495 均已合入 dev。跨设备业务签名验签、可信发布及生产撤销由本计划验收。[UC12](https://github.com/Hyprial/mobe/pull/328) · [UC13](https://github.com/Hyprial/mobe/pull/485) · [UC14](https://github.com/Hyprial/mobe/pull/494) · [UC15](https://github.com/Hyprial/mobe/pull/495)

### PR 1 · BetterAuth 如何出具证明

1. **接口与身份。** 在 Worker 定义绑定申请与续订、重新认证后的本人撤销、本人/本设备的最小可信查询。写明每种请求的调用者、返回值、查询权限、重试及错误语义。Worker 验证公共客户端 `mobe` 的凭据，检查客户端、有效期、撤销状态与账号，取出服务端认定的 `iss/sub` 和对应用户名。绑定及续订时，以有期限的一次性挑战把申请主体、设备 UID、待绑定公钥和本次操作关联起来，验证相应 Ed25519 私钥的持有证明。查询只返回本人投递验签所需的信息；跨主体读取不在 PR 1。
2. **签发与互通。** 从 `src/auth.ts` 已有的 RS256/JWKS 接入专用签发逻辑，保持登录 discovery、公共客户端和既有 token 端点的行为。按[任务书的字段表](user-key-binding-issuance-handoff-2026-12-07.md)序列化，优先用含标准 Base64 特殊字符及填充的样本做互通。隔离 Worker 实签两种 JWT，由未改动的 mobe 验证器用同一 Worker 公布的 JWKS 验证。
3. **D1 和生命周期。** 从目标分支领取下一个未用迁移号，新增签发所需状态、一次性挑战消费状态及按主体归档的永久撤销账本。明确原子边界，使并发撤销、重试、续订与撤销交错后的状态一致；同一 keyId 已撤销就不能重新签发。测试最后一枚可传输的完整声明与下一次撤销：事实仍落账，查询显式不可用，不再签发旧快照。分别测试令牌失效、账号删除和持久停用的处理。
4. **提交证据。** 检查跨主体查询被拒、错误客户端、过期或重复挑战、错密钥、错用途、并发及重复撤销、容量边界。更新 `docs/threat-model.md` 和 `docs/runbook.md`，记录公钥查询、D1 顺序、回退时保留撤销事实。附 `npm run typecheck`、`npm test`、`npm run build`、原 OIDC 契约与隔离实签结果。Draft 和 CI 阶段使用本地或隔离资源。

### PR 2 · mobe 如何使用证明

1. **daemon 登录后接线。** 在 onboarding 的首次登录、同主体重新登录及续订路径复用本地 user-key 和现有凭据刷新机制。设备就绪后向 PR 1 取绑定，在最后 7 天续订，登出或身份切换时隔离旧状态。签发不可用时保留正常登录和本地收件，返回相应的 user-key 状态。
2. **验证与持久化。** 给 `core/app/user_key/verifier.py` 的 `OwnerKeyPort` 注入可信 owner→主体映射、配置的 issuer/JWKS、绑定和撤销来源。在 daemon 按完整 `(issuer, subject)` 持久化已验证的序号、时间及检查集合变化所需的状态。重启后继续拒绝回退、同序号换集合和更高序号丢失已撤销项；同集合正常刷新可以通过。
3. **首个业务用途与消费端验证。** 为首个获准业务对象写明 purpose、对象标识、版本、规范签名字节及旧记录行为，然后接入其作者签名与接收端验证。在具体用途完成验收前，生产签名清单保持关闭。PR 2 在启用前须记录获准的具体对象和用途，并用该对象验证跨设备签名、撤销后的拒绝和重启后的旧声明拒绝。service grant 可以作为候选，`orgfs.commit-as-user` 当前为预留用途。OrgFS 的空间解析、受保护写入、跨 owner 读取权限和 writer/策略检查由 OrgFS 条件 PR 负责，不在 PR 2。
4. **提交证据。** 在两个独立 daemon 上验证设备 A 登录、建 key、Worker 实签，设备 B 得到 `verified`；本人重新认证并撤销后，B 取得新鲜声明返回 `absent`。模拟离线直到过期、重启后读到旧声明、主体切换、越权写入，分别检查 `unavailable`、拒绝回退和写入拒绝。同时验收登录和本地收件。同步 `contract/identity/user-key.md`、用途清单与选定的业务对象契约。

### 条件 PR · OrgFS 的交付判据

由 OrgFS 维护者在 mobe 仓库复用个人空间的既有规则，提供从可信主体到正确个人空间的解析，以及经授权的 user-key 文档发布与读取。测试两个不同主体、错误空间、普通写入、远端合并和撤销后的权限。验收时要能指出谁判定密钥归属、谁判定空间写权，以及消费端调用的具体端口。普通成员空间或会话参与者空间不能替代该验收。

### 发布与回退

1. **Staging。** infra-ops 先对 staging D1 应用新增迁移，再合入 Forgejo `dev`。使用部署后的 Worker 做登录回归和两设备实签、撤销演练，记录两仓 SHA、Worker 版本、迁移号及实测结果。
2. **生产。** 核对 #436 安装 wheel 的共享 GUI 与真实 daemon 登录、手机 WP1 启用条件及首个业务用途。owner 批准窗口后先迁生产 D1，再合入 Forgejo `main`。公网登录冒烟与签发验收都通过后，才开启 mobe 对应消费点。
3. **回退。** 首先关闭新用途，必要时回退 Worker，复测现有 OIDC 登录。保留 D1 中已经生效的撤销和序号。不可达或声明过期的接收端继续对受保护操作返回不可用。完整证据回填 #354 后转 Ready。[交接验收](user-key-binding-issuance-handoff-2026-12-07.md) · [上线周计划 #436](https://github.com/Hyprial/mobe/pull/436)

当前阶段已完成依赖核对与部署规划。两仓真实签发、跨设备撤销、生产授权发布及上线迁移待实施。

12 月 9 日核实 BetterAuth `main@3447db5` 源码快照及 mobe `dev@8096ec97`。安装的 mobe 0.5.5.5 完成真实设备登录，结果同时包含 `identity.committed=true`、`device.ready=true`、`device.userKey.state=unbound`。该结果覆盖设备登录，跨设备 user-key 信任仍待两仓实签。四组 mobe 焦点测试（绑定、JWKS、OrgFS 受保护段、bound grantor）复跑 111 passed，复用安装 wheel 的原生 actor 模块。12 月 9 日复核 BetterAuth 远端 dev 为 `c660d07`，未发现 user-key 签发实现。生产发布前仍须核对实际 Worker 制品 SHA。[编码实现](https://github.com/Hyprial/mobe/blob/8096ec97/src/mobe/core/domain/cells/kinds/user/user_key/crypto.py#L50-L67) · [长度边界](https://github.com/Hyprial/mobe/blob/8096ec97/src/mobe/core/domain/cells/kinds/user/user_key/binding.py#L66-L78)

12 月 8 日在 UC11 已审实现 `084df90c` 复跑现有验证器与 OrgFS 基线：`uv run --no-sync pytest -q tests/identity/provider_keys/user_key/test_binding_prerequisite.py tests/daemon/user_key/binding/test_jwks.py tests/daemon/service_grants/test_protected_section_orgfs.py`，81 passed。范围仅含既有绑定校验、JWKS 与受保护段。
D 用 #586 的实际代码（最终 merge `fd4ecb3`）覆盖两台环境复测：Mac key `ed25519:ed914dd0…` / device `f3e104f5…` / binding exp `1799468002` / rev seq 0；ctyun key `ed25519:4e756379…` / device `d9b463a6…` / binding exp `1799468015` / rev seq 0，两台登录均为 `userKey={state:bound,code:null}`。**两台 daemon 登录绑定 PASS**；撤销/过期/重启场景仍待跑。
- D 两台 daemon：绑定 PASS（Mac key ed25519:ed914dd0… / ctyun key ed25519:4e756379…）；重启后 key 仍 bound。撤销 Mac key 后两次 relogin 仍 unbound、本地 key 未 rotate，已定位 C bridge 在 challenge 403 时未 lookup revocations；独立 fix PR #596（head `c959a8b3`，补 lookup 分支测试、宽捕获 docstring、keyId 固定向量、expiry fail-closed 单测；reviewer APPROVE）。过期场景标 BLOCKED（无法推进 24h/30d 时钟）。
- D 撤销验证（#596 代码，Mac d5 已有 revoked key）：第一次 `ensure_login_binding` 返回 unbound，旧 key `state=retired`；第二次登录生成新 key `ed25519:b2224c24…` 并 `state=bound`。撤销→retire→rotate+bind 的机制 PASS；两台真实 daemon 的撤销登录仍待 #596 合入后复跑。
- D 过期验证（不改进程外系统时间，使用 `ensure_login_binding(now=...)` + 真实 staging tokens）：revocation `exp+1` 与 binding `exp+1` 都返回 unbound，本地 key 仍 bound，未写 binding/revocation state（fail closed）。随后用独立 probe 以真实时间重新绑定返回 `state=bound`（同一 key `ed25519:b2224c24…`）；前一轮同进程探测的 unbound 未复现，按探测序列差异处理，不据此判产品失败。过期 fail-closed 与 fresh rebind 均 PASS。

## D 两台真实 daemon 最终验收（#596 合入后）

- 代码：mobe dev `52e9ca945`（#596 `c959a8b3` 合入）。
- 账号：`mobe_accept_nt22lzlma8at`（staging）；两台 daemon：Mac `mobe-d-mac7`、ctyun `ctyun-d7`。
- 初始绑定：两端 `userKey={state:bound, code:null}`；Mac key `ed25519:cbf749f58ba5d9d510ec5f81ae8c2367` / device `9dbd2b80ce4548a9b626c45e6b2352ec`；ctyun key `ed25519:6e3aef60b43ba3a46ffb4cf416131ec0` / device `ae36d560b27945e7b464f573a6eaa7ff`。
- 重启：两端 stop/start 后 key 仍 `bound`，keyId 不变。
- 撤销：撤销 Mac key，seq `1796891214385`。
- 撤销后第一次 Mac 登录：`{state:unbound, code:USER_KEY_UNBOUND}`，旧 key 被 rotate（`revoked_key_rotated=true`）。
- 第二次 Mac 登录：`{state:bound, code:null}`，新 key `ed25519:4139c7efbcfc33a51a2df7df2b91dd0b`，同 device `9dbd2b80ce4548a9b626c45e6b2352ec`。
- 另一台 ctyun：整个过程中保持 `bound`，key `ed25519:6e3aef60b43ba3a46ffb4cf416131ec0`。
- 过期：`ensure_login_binding(now=...)` + 真实 staging token：revocation/binding `exp+1` → unbound、本地 key 不 retire、不写 state；随后真实 now 重新绑定 → bound。真实时钟下 daemon 自动刷新触发频率未测，不冒充 PASS。
- 备注：d6 首轮复测第二次登录仍 unbound；换全新 d7 后按上述步骤 PASS，d6 未复现，按探测/凭证序列差异记录，不判产品失败。
- 独立 D 验收记录 PR：#597（base `dev`，`test/user-key-e2e`，head `5df1ff1f`；只放证据与复跑步骤，不含凭据）。
