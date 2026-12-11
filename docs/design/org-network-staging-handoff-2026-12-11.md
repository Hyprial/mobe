# 网络成员 staging 验收交接稿（N1/N2）

本稿已评审确认（确认内容见文末"负责人确认"），尚未派发。分片 5 交付场景、断言与工作流，集成分支合入 dev 后由负责人派发。关闭条件见[网络成员设计第 5 节](org-network-membership-2026-12-11.md)。

## 执行位置与证据

- 沿用 E2E-025 的 staging 做法：同一个 GitHub 托管 runner 上起隔离 home、真实 daemon、真实 Tailcat 边车和本地 labrelay，边车与 labrelay 从派发 SHA 构建。
- 工作流只有 `workflow_dispatch`；读凭据的 job 限定 `github.ref == 'refs/heads/dev'`，绑定 `environment: staging`，从中注入 `MOBE_STAGING_ACCOUNTS_JSON` 与 `MOBE_STAGING_IMAP_JSON`。不在真实机器或真实 home 上运行，本地不读这两个 secret。
- 关闭发现命令和手工 `MOBE_ZENOH_CONNECT`；数据通道只走本次 labrelay。
- 报告对 N1、N2 分别给 PASS / FAIL / BLOCKED，并记录 SHA、失败步骤、公开错误码、计数和耗时。凭据、一次性码、邀请、私钥、原始状态和未筛选的日志不进产物。
- 判定"无对端"时看已分配槽位和实际探测结果，不看 `ps.zenoh.connect` 的长度：单机实测中未入组的 daemon 也列出 32 个预留的本地 hold-mode socket。
- 登录沿用 `scripts/ci/staging-oidc-e2e.mjs` 的非交互方式，验证码经 `MOBE_STAGING_IMAP_JSON` 收取。账号按数组下标取：U1 = `accounts[0]`，U2 = `accounts[1]`，U3 = `accounts[2]`。代码、日志和产物里不写用户名或邮箱，只写下标。runner 启动时先检查数组长度至少为 3、IMAP 配置可用，不满足就报 BLOCKED 并写明缺哪一项，不打印内容。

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

前提（任一不满足报 BLOCKED，不报 PASS）：U1 的设备 A 建根组织并是 authority；U2 的设备 B 按 N1b 的方式加入；第 3 步的双向探测已通过；本机没有其他组织引用这个 tailnet；A 在线；A、B 之间已有一条在用的连接。

步骤：

1. B 执行 leave 预览，确认后执行 leave。回执必须是 `tailnetUnchanged=false`，并带 `operationId`。
2. 在限定窗口内：已有的那条连接被关闭；A→B、B→A 的新探测都失败。
3. 重启 B 的 daemon 后：`rosterPresent=false`、`memberReady=false`，原先登记的 A 在 B 端 `registeredPeerAdmitted=false`。
4. 在 A 的下一次 authority sweep 内（窗口取 sweep 周期加余量，周期先实测）：B 在 A 端从 active 变为 revoked，B 的 leave 记录被删除。
5. authority 离线补做（必跑）。这是替代 D3 持久队列的核心主张，不跑就没有证明。U3 的设备 C 按 N1b 的方式加入同一根组织，并通过 A↔C 双向探测。然后停掉 A，C 执行 leave：回执照常返回，`tailnetUnchanged=false`。A 停着时，C 重启后满足第 3 步的三项。A 重启后，在第一次 sweep 内 C 在 A 端变为 revoked，C 的 leave 记录被删除。用另一台设备做这一段，是为了不依赖 B 重新加入的语义。

判据：

- PASS：第 1–5 步全部满足（对应设计第 5 节第 1、2、3 条的真实环境部分）。
- FAIL：回执为 `tailnetUnchanged=true`；任一方向在窗口内仍可达；重启后三项探针中任一项为 true；在 sweep 窗口内 B 仍为 active 或 leave 记录仍在；A 离线时 C 的 leave 不能完成；A 上线后的第一次 sweep 内 C 仍为 active 或 leave 记录仍在。报告写明是哪一步、哪一项。
- BLOCKED：前提不满足（含 N1b 未通过、C 未能加入）、账号不足 3 个、IMAP 不可用、审批未给。

## 分片 5 交付

- 一个新的 runner（沿用 E2E-025 的 `IsolatedDaemon` 和边车配置，登录换成上面的非交互方式），N1a、N1b、N2 每段输出一行 `RESULT`。
- 一个新的 `workflow_dispatch` 工作流，只在 dev 上运行，绑定 `environment: staging`。不改发布工作流，也不改 `staging-oidc-e2e.yml`。
- 场景文档放 `contract/e2e/`，编号按现有序列分配。

## 负责人确认（2026-12-11）

1. staging 环境的 `MOBE_STAGING_ACCOUNTS_JSON` 至少有 3 个账号，按下标取，不在代码或日志里写用户名或邮箱。
2. 新工作流可以读取 `MOBE_STAGING_IMAP_JSON` 收验证码。两个 secret 都已在 staging 环境中（只允许 dev 分支部署），直接用现有名字，不建副本，不打印值。
3. N2 的 authority 离线补做必跑。
4. N1a 在 P6 之前报 FAIL(KP-365) 是预期结果，不算回归。
5. 设计第 1.3 节第 1 行的判据改为"无已分配槽位、无候选、探测不可达"，随分片 5 一起改。
