# 网络成员 staging 验收交接稿（N1/N2）

本稿已评审确认（确认内容见文末"负责人确认"），已派发并执行：运行 `48870691560`（dev `d7bfdfb4c5`）的结果是 N1a `FAIL(KP-365)`（预期）、N1b `PASS`、N2 `PASS`。分片 5 交付场景、断言与工作流，集成分支合入 dev 后由负责人派发。关闭条件见[网络成员设计第 5 节](org-network-membership-2026-12-11.md)。

## 执行位置与证据

- 沿用 E2E-025 的 staging 做法：同一个 GitHub 托管 runner 上起隔离 home、真实 daemon、真实 Tailcat 边车和本地 labrelay，边车与 labrelay 从派发 SHA 构建。
- 工作流只有 `workflow_dispatch`；读凭据的 job 限定 `github.ref == 'refs/heads/dev'`，绑定 `environment: staging`，从中注入 `MOBE_STAGING_ACCOUNTS_JSON`。不在真实机器或真实 home 上运行，本地不读这个 secret。
- 关闭发现命令和手工 `MOBE_ZENOH_CONNECT`；数据通道只走本次 labrelay。
- 报告对 N1、N2 分别给 PASS / FAIL / BLOCKED，并记录 SHA、失败步骤、公开错误码、计数和耗时。凭据、一次性码、邀请、私钥、原始状态和未筛选的日志不进产物。
- 判定"无对端"时看已分配槽位和实际探测结果，不看 `ps.zenoh.connect` 的长度：单机实测中未入组的 daemon 也列出 32 个预留的本地 hold-mode socket。
- 登录沿用 `scripts/ci/staging-oidc-e2e.mjs` 的非交互方式：账号的邮箱须已验证，runner 以该账号 `sign-in/email` 后批准 daemon 登录给出的设备码。身份服务答 `EMAIL_NOT_VERIFIED`、或账号的 `emailVerified` 不为 true 时报 BLOCKED。本场景不读 `MOBE_STAGING_IMAP_JSON`，工作流也不注入它：已验证的账号登录不需要验证码，仓库里也没有这个 secret 的字段格式，照猜的格式写读取代码无法在本地验证。
- 账号按数组下标取：U1 = `accounts[0]`，U2 = `accounts[1]`，U3 = `accounts[2]`。代码、日志和产物里不写用户名或邮箱，只写下标。runner 启动时先检查数组长度至少为 3、每项格式与 `staging-oidc-e2e.mjs` 的校验一致、issuer 是 staging 而不是生产，不满足就报 BLOCKED 并写明缺哪一项，不打印内容。

## 账号形态与已知限制

- 同账号双设备：A、B 两个 home 用同一个 staging 账号登录，uid 相同、设备 id 不同。runner 只记录"uid 相同""设备 id 不同"两个比较结果。
- KP-365：现有成员的第二台设备加入组织会收到 `MEMBER_CONFLICT`，个人 Tailnet P6 修好之前都是这样。A 建组后 A 的账号已是成员，所以同账号的 B 走正常加入流程会撞上 KP-365。
- 退组拒绝：`lifecycle/leave.py` 的 `_binding` 在本用户是组织 owner、或本设备是 tailnet authority 时返回 `LAST_AUTHORITY_REFUSED`。同账号的两台设备都是 owner 身份，所以 N2 的退出方必须是另一个非 owner 账号的设备。
- 因此 N2 需要非 owner 账号（owner U1，成员 U2、U3）；N1 分两段，见下。

## N1：加入前互不可达，加入后互通

步骤：

1. A、B 各自登录（N1a 用同一账号，N1b 用 U1/U2）。两边 `org.list` 都为空，不加过滤的 `membership-status` 返回空 roster，已分配槽位为 0。在限定窗口内做 A→B、B→A 的探测，两个方向都必须失败。
2. A 建一个根组织；B 走正常的 `org.request` → A 批准 → B 兑换。不预置 roster，不手写席位。加入被拒时记录公开错误码和所在步骤。
3. 加入成功后，在限定窗口内做 A→B、B→A 的新挑战/应答探测（每次用新的随机值，不复用旧连接）。

判据：

- N1a（同账号）PASS：uid 相同、设备 id 不同；第 1 步两个方向都不可达；第 3 步两个方向都可达。P6 之前，第 2 步预期以 `MEMBER_CONFLICT` 失败：这时报 FAIL(KP-365)，写明是已知的 KP-365，不算新缺陷。原因不是 `MEMBER_CONFLICT` 的失败报 FAIL。
- N1b（两账号）PASS：第 1 步两个方向都不可达，第 3 步两个方向都可达。用来在 KP-365 修好之前证明正常加入的数据通路；任一步失败报 FAIL。
- BLOCKED：账号不够、审批未给、runner 前提（边车/labrelay 构建、登录）不满足。

## N2：退组后不可达，authority 端撤销

前提（任一不满足报 BLOCKED，不报 PASS）：U1 的设备 A 建根组织并是 authority；U2 的设备 B、U3 的设备 C 都按 N1b 的方式加入同一个根组织；A↔B、A↔C、B↔C 的双向探测已通过；三台设备上都没有其他组织引用这个 tailnet；A 在线。

顺序说明：先做 authority 离线一段，再做在线一段。leave 记录只向退出时已连接的对端 publish 一次，随后退出方丢弃本机副本。A 离线时必须有另一名在线成员持有这条记录，A 上线后才读得到；这里由 B 承担，所以 C 的退出要排在 B 之前。退出时没有任何成员在线的情形是 KP-373（不修，按设计接受），不在本场景内。本稿最初把 C 的退出排在 B 被撤销之后，那时组织里除离线的 A 外已没有成员，写出来的正是 KP-373，因此改为现在的顺序。两段各用一台设备，不依赖重新加入的语义。

步骤：

authority 离线补做（必跑）。这是替代 D3 持久队列的核心主张，不跑就没有证明。

1. 停掉 A，B 保持在线。C 执行 leave 预览，确认后执行 leave。回执照常返回，必须是 `tailnetUnchanged=false`，并带 `operationId`。
2. A 仍停着时重启 C 的 daemon：`rosterPresent=false`、`memberReady=false`，原先登记的对端在 C 端 `registeredPeerAdmitted=false`。
3. 重启 A。从 A 就绪并与 B 重新连通算起，在 sweep 窗口内：C 在 A 端从 active 变为 revoked，C 的 leave 记录被删除。窗口取 60 s：sweep 周期是 `_ORG_LEAVE_INTERVAL_SECONDS`（30 s），A 启动后的第一轮可能早于这条记录从 B 同步过来，所以留出第二轮。

authority 在线。A 保持在线，A↔B 双向探测再次通过，并在 A、B 之间建立一条在用的连接。

4. B 执行 leave 预览，确认后执行 leave。回执必须是 `tailnetUnchanged=false`，并带 `operationId`。
5. 在限定窗口内：已有的那条连接被关闭；A→B、B→A 的新探测都失败。
6. 重启 B 的 daemon 后：`rosterPresent=false`、`memberReady=false`，原先登记的 A 在 B 端 `registeredPeerAdmitted=false`。
7. 在 A 的 sweep 窗口内（同第 3 步，取 60 s）：B 在 A 端从 active 变为 revoked，B 的 leave 记录被删除。

判据：

- PASS：第 1–7 步全部满足（对应设计第 5 节第 1、2、3 条的真实环境部分）。
- FAIL：任一回执为 `tailnetUnchanged=true`；A 离线时 C 的 leave 不能完成；重启后三项探针中任一项为 true；A 上线后的 sweep 窗口内 C 仍为 active 或 leave 记录仍在；第 5 步任一方向在窗口内仍可达，或已有连接未关闭；第 7 步的窗口内 B 仍为 active 或 leave 记录仍在。报告写明是哪一步、哪一项。
- BLOCKED：前提不满足（含 N1b 未通过、B 或 C 未能加入、B↔C 探测不通）、账号不足 3 个、账号邮箱未验证、审批未给。

## 分片 5 交付

- 一个新的 runner（沿用 E2E-025 的 `IsolatedDaemon` 和边车配置，登录换成上面的非交互方式），N1a、N1b、N2 每段输出一行 `RESULT`。
- 一个新的 `workflow_dispatch` 工作流，只在 dev 上运行，绑定 `environment: staging`。不改发布工作流，也不改 `staging-oidc-e2e.yml`。
- 场景文档放 `contract/e2e/`，编号按现有序列分配。

## 负责人确认（2026-12-11）

1. staging 环境的 `MOBE_STAGING_ACCOUNTS_JSON` 至少有 3 个账号，按下标取，不在代码或日志里写用户名或邮箱。
2. 新工作流可以读取 `MOBE_STAGING_IMAP_JSON` 收验证码。两个 secret 都已在 staging 环境中（只允许 dev 分支部署），直接用现有名字，不建副本，不打印值。实现时没有用到这一条：登录沿用 `staging-oidc-e2e.mjs` 的方式，它要求账号邮箱已验证，不经过验证码（见"执行位置与证据"）。
3. N2 的 authority 离线补做必跑。实现时把它排到 B 退出之前，并让 B 在线持有 leave 记录（原因见 N2 的顺序说明）；断言不变，"第一次 sweep 内"改为 60 s 的 sweep 窗口。
4. N1a 在 P6 之前报 FAIL(KP-365) 是预期结果，不算回归。
5. 设计第 1.3 节第 1 行的判据改为"无已分配槽位、无候选、探测不可达"，随分片 5 一起改。
