# 网络成员线交接稿（2026-12-11）

> **状态**　[个人专用邮箱和独立担保模型](../reference/decisions.md#d-personal)。个人专用网络和邮箱方案已被普通组织模型取代。

本稿记录网络成员线在分片 0–5 合入 dev 之后的现场：dev 上已有什么、staging 验收的结果、相关已知问题的状态，以及个人 Tailnet（P0–P7）的顺序与前置项。设计与全部裁定在[网络成员设计](org-network-membership-2026-12-11.md)，staging 验收的场景与确认在[staging 验收交接稿](org-network-staging-handoff-2026-12-11.md)；三处不一致时以设计稿为准，并回来改本稿。

## 1. dev 上已有的内容

分片 0–5 经 #631 合入 dev（合并提交 `1631223b89`）。RESULT 行的一处补充在 #633（见第 2 节）。

| 分片 | 落在 dev 上的结果 |
| --- | --- |
| 0 | 钉住"根组织 leave 永不完成"的失败测试，以及隔离单机实测（设计 1.3） |
| 1 | 边车 `tailnet-forget` 接受 `left: true`：成员离开后可以忘记本机仍处于 open 状态的 tailnet |
| 2 | daemon 内部的网络成员接口 `resolve` / `attach` / `detach` / `revoke`（`core/edge/services/forwarding/membership`）；join 与 operator 移除的网络步骤改经该接口，行为不变。personal 目标在这几片中是空操作 |
| 3 | 本人退组按 orgfs → zenoh → tailnet 执行：写 leave 记录并 publish 一次，丢弃本机副本，以空的 connect 集合重建 Zenoh 会话，再忘记本机 tailnet。`org.leave` 声明 60 s 调用期限，`tailnetUnchanged` 按目标计算。边车的 `org-leave-notice` 命令与事件已删除 |
| 4 | authority 的 sweep 按文档完成根组织的 leave（`reason='self-leave'`），并续做未完成的 self-leave；遇 revision 冲突时下一轮 sweep 继续，只撤销原目标 |
| 5 | 设计稿随实现修订；KP-372 更新，KP-373、KP-374 登记；staging 验收 E2E-034（N1a、N1b、N2）的场景文档、runner、工作流与测试 |

分片 5 不改产品源码、边车与 GUI。

## 2. E2E-034 的真实执行

E2E-034 已在 staging 上执行（2026-12-11）：工作流 `Staging Org Network E2E` 的运行 `48870691560`，dev `d7bfdfb4c5`，结论 success。

| 段 | RESULT 行 |
| --- | --- |
| N1a | `FAIL(KP-365)`，`code=MEMBER_CONFLICT`，`elapsed=108.95s`，`exit-code=unaffected revisit=P6`（预期，见下） |
| N1b | `PASS`，`elapsed=113.02s`，`bidirectional=ok` |
| N2 | `PASS`，`elapsed=136.96s`，`offline-leg=ok online-leg=ok` |

本地只能跑到前置检查（没有 staging 凭据时三段都报 BLOCKED，退出码 3）；真实结果只来自 staging 上的执行。以后重新派发时，下面几条照旧适用：

- 派发：#633 合入 dev 之后，由负责人在 dev 上手工派发工作流 `Staging Org Network E2E`（`.github/workflows/staging-org-network-e2e.yml`）。读凭据的 job 只在 `refs/heads/dev` 上运行，绑定 `environment: staging`。
- 判读：每段恰好一行 `RESULT <段> PASS|FAIL|FAIL(KP-365)|BLOCKED ...`，规则见 `contract/e2e/34-org-network-membership-staging.md` 的 Assertions。BLOCKED 不是 PASS。
- N1a（同账号两台设备）在 P6 之前预期报 `FAIL(KP-365)`，不算回归。这一行带 `exit-code=unaffected revisit=P6`：它本身不改变退出码，其余两段仍然决定退出码。
- 失败时没有 daemon 日志可看：runner 不保存失败现场，隔离 home 在每条退出路径上都删除，公开的 job 日志里只有 RESULT 行，产物只有筛选后的 `e2e-034-evidence-*.json`（保留 7 天）。定位靠 RESULT 行里的步骤、项目和公开错误码。
- 执行之前的两项未知已由上面的运行给出结果：工作流本身（构建原生引擎、边车与 labrelay，再跑 runner）在 GitHub 上跑完，三段都输出了 RESULT 行；加入之后以 `org.fetch` 邻居探测判定的双向可达在 N1b 与 N2 中通过。

按结果的处理：

| 结果 | 下一步 |
| --- | --- |
| N1b、N2 都是 PASS | 把 KP-372 改为"已修"（原条目保留，写上执行的 SHA 与结果），同步设计第 5 节的状态行 |
| 任一段 FAIL（N1a 的 `FAIL(KP-365)` 除外） | 按 RESULT 行的步骤与错误码定位，修复走新的短分支，先写失败测试 |
| 任一段 BLOCKED | 按该行写明的缺项处理（账号数量、邮箱未验证、issuer、二进制等），补齐后重新派发；不改判为 PASS |

上面的运行属于第一行：KP-372 已改为已修复，设计第 5 节的状态行已同步。

## 3. 已知问题的状态

| 编号 | 状态（2026-12-11） | 说明 |
| --- | --- | --- |
| KP-372 | 已修复 | 实现已在 dev（#631），关闭条件见设计第 5 节。第 1–4 条已由 Go membershiptest 与 daemon 焦点测试覆盖；staging 运行 `48870691560`（dev `d7bfdfb4c5`）的 N1b、N2 均为 PASS。分支 `backup/org-d3-kp260` 已于 2026-12-12 删除；KP-372 由 #631 与 E2E-034 关闭，其中的代码未移植 |
| KP-373 | 不修，按设计接受 | 退组时没有任何对端在线，leave 记录发不出，authority 端设备仍为 `active`。规避：authority 执行 `org.remove` |
| KP-374 | 不修，按设计接受 | 本人退组的撤销遇 revision 冲突后，离开者在下一轮 sweep 之前新登记的设备保持 `active`。规避：owner 对该成员执行 `org.remove` |
| KP-365 | 未修 | 现有成员的第二台设备加入组织时收到 `MEMBER_CONFLICT`。由个人 Tailnet 的 P6 关闭，关闭条件见设计 8.7 |

KP-373 与 KP-374 不属于 KP-372 的关闭范围，KP-372 改为已修复后这两条保持原状。

## 4. 个人 Tailnet：P0–P7 的顺序与前置项

方案、契约影响与分片表在设计第 8 节，裁定 P-1 至 P-4 在 8.10。按 P0 → P7 的顺序实施，每一片先写失败测试；子会话的规定见设计 8.9。

| 片 | 内容 | 开始之前 |
| --- | --- | --- |
| P0 | 失败测试先行：同账号两台隔离 daemon 互不可见；KP-365 的 `MEMBER_CONFLICT`；担保记录在现规则下被拒。读码确认组织目录是否收录各设备的 Ed25519 用户公钥 | 无 |
| P1 | Tailcat 个人模式（Go、golden、membershiptest 与 base 对照） | Go 侧改动先写失败测试（P-4） |
| P2 | user-cell 担保记录、撤销保留集、投影规则与编解码向量 | 无 |
| P3 | 登录时确保个人 tailnet；`resolve` 给出 personal 目标；`attach` 的个人路径 | 个人 tailnet id 用 user cell 的 cellId（P-1） |
| P4 | 按 uid 的信箱请求、签发与兑换；`user.device.list` 补充字段 | **BetterAuth 侧先提供按 uid 分键的信箱**（见下） |
| P5 | `user.device.remove` 与倒序移除，被移除设备的自我 `detach` | `user.device.remove` 按 MethodSpec 正式声明（P-2） |
| P6 | 组织按设备行逐代确认，关闭 KP-365 | 按设计 8.7 的 6 条关闭（P-3） |
| P7 | 契约与文档收尾；staging 验收 N3、N4 | **先报负责人排期**（需要 staging 账号） |

两处要先报负责人、不能自行推进的地方：

1. **P4 之前**：新设备经 BetterAuth 信箱发出入网请求，信箱要按 uid 分键（现有的组织请求按组织分键）。这是跨仓库依赖，BetterAuth 侧没有提供之前 P4 不能开始。本仓库不创建、不修改任何 Cloudflare 资源、secret、数据库或 DNS，也不执行部署；实施到 P4 之前报负责人协调。设计只把它列为 P4 的前置项，P0–P3 不等它。
2. **P7 之前**：N3（同账号两台设备互见、个人空间双向同步）与 N4（KP-365 关闭条件第 1、3 条）需要 staging 账号，报负责人排期。

P6 完成时要回头改的一处：E2E-034 的 N1a 现在把 `MEMBER_CONFLICT` 判为 `FAIL(KP-365)` 且不影响退出码。KP-365 关闭后 N1a 应当报 PASS，这条豁免要随 P6 一起复查并去掉（RESULT 行上的 `revisit=P6` 指的就是这件事）。

## 5. 未测与本地限制

- 已测：E2E-034 在 staging 上的结果见第 2 节。N1a 的 PASS 要等 P6 关闭 KP-365，在那之前是 `FAIL(KP-365)`。
- UNKNOWN：N3、N4（个人 Tailnet 尚未实现）。
- 本地无法复现、以 CI 为准的检查，逐项写在 #631 的正文里；合入前 #631 在 `1053c00099` 上的 gate、static、actor turn 审计与四个 pytest 分片全绿。
- 分片的静态检查除结构、边界、Ruff、行内注释、契约影响、旧名残留与术语之外，还要跑 `scripts/ci/actor_turn_waits.py ast` 与 `scripts/ci/actor_turn_waits.py ledger`：早先的分片检查清单里没有前者，分片 5 起补上。
