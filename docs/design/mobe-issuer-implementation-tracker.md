# mobe issuer 实施台账

## 12 月 8 日部署决定

**12/11 开源上线沿用当前 BetterAuth 登录部署。** 周三的部署判断可以据此交付。周四仍须用安装 wheel 的共享 GUI 和真实 daemon 验收账号流程。如果实际客户端与线上 discovery 不兼容，先定位客户端、配置或服务端差异，再由 owner 审批具体部署变更。[周计划 #436](https://github.com/Hyprial/mobe/pull/436)

| 核对项 | 证据与结论 |
|---|---|
| 登录端点 | mobe 在 `2f9c2741` 的默认 profile 使用 `https://auth.hyprial.ai`、公共 client `mobe`。12 月 8 日匿名 GET 公网 discovery 返回相同 issuer、同源 JWKS、device authorization 及 refresh grant。JWKS 返回一个有 kid 的 RSA 公钥。此次仅查询公开元数据。 |
| 用户流程 | #436 已记录公网注册、登录、登出、再登录通过。ba-identity ④（合并 OIDC 客户端）与 ⑤（daemon 刷新邀请链接）由该线交付。jjkysy 负责注册、登录、用户管理后台与 GUI、原型差距和 wheel 真后端联调。网页实测与安装 wheel 验收分别记账。 |
| 服务端版本 | BetterAuth main `3447db5` 已包含账号 UI、微信登录及可信来源调整。dev `c660d07` 另有小程序客户端迁移和 UI 差异；周计划将小程序列在本周范围之外。线上精确制品 SHA 尚未核实。两个分支的 Worker 和迁移中均未找到 user-key 绑定与撤销签发实现。 |
| 新签发能力 | **投产 #354 需要新的 BetterAuth Worker 版本和新增 D1 迁移。** staging 与生产的迁移、发布及回滚窗口由 infra-ops 提交、owner 审批。仓库的自动部署流程不执行远端 D1 迁移。此文只提交规划。 |

## 已定边界与前置决定

产品称 **mobe issuer**，由自建 BetterAuth 承接原中心化 Casdoor 路径的登录及后续绑定签发。mobe issuer 是产品名称；OIDC 的 `iss` 是逐字节验证的 URL。默认登录已指向上表地址。自建实例须采用其配置的可信 issuer。旧 Casdoor 与新 issuer 即使显示名或 sub 相同，也不能直接认作同一 User Cell。旧 home、已绑定主体和历史签名的迁移策略须独立验收；当前计划不导入旧账号。[原交接任务书](user-key-binding-issuance-handoff-2026-12-07.md)

**先验收 User Cell，签发线可并行设计和做隔离验证。** #402 已合入 dev。UC12 按可信登录代次、个人 writer 和受保护对象判断授权；UC13 验证撤销、过期及历史快照；UC14 负责参与者空间和 ACL；UC15 复演整线。BetterAuth 证明主体与设备公钥的绑定。席位、writer、接收设备选择和 grant 准入各由现有权威判定。user-key 撤销序列不能替代 UC13 的成员与 grant 新鲜度证明。正常登录、本机收件继续独立于在线签发。手机 WP1 的启动条件与负责人确认后，才启用生产签名用途。[User Cell 任务与验收](https://github.com/Hyprial/mobe/pull/147) · [UC12](https://github.com/Hyprial/mobe/pull/328)

| 待 owner 裁定 | 建议及验收依据 |
|---|---|
| 扩大 issuer 职责、D1 权威 | 批准绑定与撤销签发、按主体持久保存单调序列和撤销记录。约定并发撤销、幂等重试、保留期限及 4096 条上限的处理，再定 schema。 |
| 谁可申请和撤销 | 建议由服务端校验已登录公共客户端的凭据并派生主体，申请者证明持有设备私钥。确定设备登记与批准来源、丢失设备时从另一已认证设备撤销的条件，以及停用/删除账号的处理。比较 Worker 内校验与专用服务端校验，公共客户端不携带共享 secret。 |
| 生命周期和用途 | 明确绑定 TTL（至多 30 天）、续订提前量、离线策略、停用后的失效窗口，撤销声明至多一天。逐项批准 Signer purpose 与 publication。已绑定 home 的 issuer 切换、迁移失败及恢复流程另行签字。 |

## 实施顺序与验收

每行是一个可独立评审的交付节点。跨仓依赖固定提交、契约样本与测试报告；实现 PR 号、base/head、独审、CI、未测项和合入 SHA 随实施回填。mobe 侧按 #436 的集成分支和关键节点进入 dev。BetterAuth 的 dev/main 涉及 staging/生产自动部署，合入前核对对应环境审批。

| 顺序 | 归属与实施内容 | 放行证据 | 当前状态 |
|---|---|---|---|
| 0 | jjkysy 与登录线完成 #436 本周判断，核对 wheel 安装态 GUI → daemon → 公共 device flow，验证注册、登出、同账号重登、用户管理与错误反馈 | wheel 版本、dev SHA、真实后端结果；公开元数据与公网账号流程的证据分别列示 | 部署决定已给；wheel 验收待录 |
| 1 | 两仓负责人确认上表决策、WP1 时点、旧 home/issuer 支持矩阵及威胁模型；固定原交接的声明向量 | owner 决策链接，两仓共同消费的样本版本；确认失败返回、重试和时间边界 | 待决策 |
| 2 | BetterAuth 新增绑定签发及授权校验，使用已有 RS256/JWKS；新增不可变编号迁移与撤销账本，原子推进 seq，产生可验签撤销声明 | 真实 JWKS 与真实签名通过 mobe 原验证器；多/少 claim、错 typ/aud/owner/keyAlg、无效密钥长度、过长有效期逐项拒绝；并发、重复撤销、乱序及回退覆盖；typecheck/test/build 和原 OIDC 契约通过 | 待实施 |
| 3 | mobe daemon 在登录建 key 后异步获取绑定，按 issuer/sub、设备及登录代次校验；装配 OwnerKeyPort 的 issuer/keys/subject/binding/revocations，按批准的用途开放 Signer/publication | 隔离双设备：甲登录建 key，乙经 lookup 得 verified；撤销得 absent，撤销声明过期或 JWKS 不可达得 unavailable。跨账号/issuer 拒绝；登录成功但绑定失败可重试；验证刷新轮换串行与跨重启防回退策略 | 依赖节点 1、2 的契约；生产接线待验 |
| 4 | infra-ops 准备 staging 迁移、Worker 发布、监测和回滚；User Cell 与移动端确认旧安装、首次安装及两设备验收 | staging 真登录→签发→对端验证→撤销；记录 Worker 版本、迁移编号、两仓 SHA、失败率与回滚演练。Worker 回滚保留 D1 已写入的撤销事实，停发时 daemon 保持拒绝 | 待独立环境及部署批准 |
| 5 | owner 批准具体生产变更后按兼容顺序迁移 D1、发布服务、冒烟，再开启 mobe 客户端用途；jjkysy 汇总验收 | 生产版本与冒烟记录、撤回开关、两仓独审及 CI、原交接全部验收逐项落证。全部满足后将 #354 转 Ready 并合入 | Draft |

mobe 变更须跑结构和模块门、直接焦点、适用的全量 pytest、Ruff 与隔离契约。生产部署、真实外部 IM、用户操作及 WP1 真机验收按各自环境登记。当前没有 user-key 生产签发或跨设备撤销通过记录。
