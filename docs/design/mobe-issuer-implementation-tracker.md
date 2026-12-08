# mobe issuer 实施台账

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
4. 本人从另一台设备重新认证后可撤销丢失设备的 key。D1 按主体原子更新撤销集合与序号；重复撤销幂等，同一 keyId 永久撤销。客户端跨重启保留已见最高序号，同序号内容变化或序号倒退均拒绝。账号停用或删除后停止新签与续订，验收已有证明的新鲜度边界。
5. 本轮只交付原任务书的绑定、撤销、最小可信查询和首个明确授权的使用场景。撤销事实持久保留；达到契约的 4096 项容量时须显式失败并保持拒绝，禁止截断历史。验收通过再开生产用途。

## OrgFS 对密钥的依赖

已对照 mobe dev `2f9c2741` 与 Org Cell 设计 `90eda5ea`。接收者需要分别回答两个问题：这把公钥是否属于授权人；该人在这个空间是否仍有权写此对象。前者由 issuer 绑定与撤销声明证明。后者继续走受保护段的成员、writer、对象身份和策略版本检查，包括重命名、删除重建及远端合并。User Cell 的撤销与成员新鲜度仍按 UC12–13 验收。设备加密及网络准入继续使用其现有密钥。[Org Cell #144](https://github.com/Hyprial/mobe/pull/144) · [User Cell #147](https://github.com/Hyprial/mobe/pull/147)

现有 service grant 作者记录没有签名。生产 purpose 清单为空，`orgfs.commit-as-user` 仅预留。首个消费点要固定签名用途、签名内容与对象的对应关系，并验证篡改、换主体、撤销及旧记录的处理。OrgFS 同步记录的作者或时钟不能单独作为证明。个人目录公钥发布路径当前拒绝普通写入；契约把生产发布挂在可信个人空间解析（原任务 #2078）与经过鉴权的发布接线。隔离试签可先验两设备的可信查询。生产启用依赖实际 resolver 与写入权限测试，缺失时保持关闭。[密钥契约](https://github.com/Hyprial/mobe/blob/2f9c2741/contract/identity/user-key.md) · [用途清单](https://github.com/Hyprial/mobe/blob/2f9c2741/contract/fixtures/user-key/purposes.json)

## 实施与合并顺序

| 顺序 | 交付 | 完成依据 |
|---|---|---|
| 1 · BetterAuth 实现 PR | 使用已有 RS256/JWKS 实现绑定与撤销签发、持钥证明、账号状态校验，增加 D1 迁移、幂等更新与威胁模型。先在隔离 Worker 与 D1 使用测试账号。 | 真实签名与该 Worker 的 JWKS 通过 mobe 原验证器；篡改、过期、错误用途、并发撤销及重复请求覆盖。原 OIDC 契约、typecheck、test、build 通过。 |
| 2 · mobe 实现 PR | daemon 登录后取绑定与续订；接入 OwnerKeyPort 的查询和撤销；接入最小授权发布与具体消费路径。按固定契约样本与 PR 1 并行开发。 | 两台隔离设备实测登录、建 key、签发、对端 verified、撤销后 absent；证明过期或 JWKS 不可达得到 unavailable。验证重启拒绝回退、换主体拒绝、OrgFS 写者准入仍生效、普通登录收件可用。 |
| 条件前置 · OrgFS PR | 仅当现有可信个人空间 resolver 或授权发布端口无法承载第二项时独立交付缺口，先于 mobe 生产接线合入。 | 发布限于已认证主体的正确空间与路径；跨主体写、越权变更、伪造发布均被拒绝。无需独立改动时与 PR 2 一并验收。 |
| 上线窗口 · 两仓同一批次 | 小范围实签、撤销演练和独审/CI 通过，核对 #436 的 wheel 真实登录及原交接的手机 WP1 启用条件。记录两仓 SHA、迁移编号和回退版本。先应用 D1 迁移，再发布 Worker，冒烟通过后开启 mobe 消费端。 | 生产一次迁移。异常则关闭新用途、回退 Worker，保留 D1 已提交的撤销事实。未通过小范围验收时沿用当前登录部署。 |

#354 为现有 Draft 台账，预计另开 **2 个实现 PR**；发生上述 OrgFS 前置时为 **3 个**。两仓各自记录独审、CI、验收环境和合入 SHA。完整任务书的勾选项实证齐备后将本 PR 转 Ready。[交接验收](user-key-binding-issuance-handoff-2026-12-07.md) · [上线周计划 #436](https://github.com/Hyprial/mobe/pull/436)

当前阶段已完成依赖核对与部署规划。两仓真实签发、跨设备撤销、生产授权发布及上线迁移待实施。

12 月 8 日在 UC11 已审实现 `084df90c` 复跑现有验证器与 OrgFS 基线：`uv run --no-sync pytest -q tests/identity/provider_keys/user_key/test_binding_prerequisite.py tests/daemon/user_key/binding/test_jwks.py tests/daemon/service_grants/test_protected_section_orgfs.py`，81 passed。范围仅含既有绑定校验、JWKS 与受保护段。
