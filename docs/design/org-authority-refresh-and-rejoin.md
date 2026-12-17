# 多授权方恢复同步的两个条件

[设计讨论 #1224](https://github.com/Hyprial/mobe/issues/1224) · [实测 #1169](https://github.com/Hyprial/mobe/issues/1169) · [凭据刷新 #1221](https://github.com/Hyprial/mobe/issues/1221) · [复归设备 #1222](https://github.com/Hyprial/mobe/issues/1222)

本文提议修复[多授权方方案](org-tailnet-multi-authority-plan.md)的两条实现路径。原有分工不变。OrgFS 文档决定哪些设备是授权方，Tailcat 在本机保存能实际通信的成员记录，凭据层独占登录凭据。沿用[登录与 home 绑定](../reference/decisions.md#d-login)、[单账号约束](../reference/decisions.md#d-one-home)和 [actor 等待约束](../reference/decisions.md#d-waits)。不恢复[已退役的独立 AuthoritySet 存储](../reference/decisions.md#d-authority-set)。

## 三机实测能说明什么

A 首建组织，B 在 A 离线时登录。B 成为授权方并显示 `waiting-for-sync`。A 复归后，两端自动完成首次同步。随后 A 再次离线，C 登录。

| 观测 | 结论与边界 |
| --- | --- |
| B 在 C 自授权前已留下刷新标记，随后约每分钟记录一次 `org.request.worker_poll_failed`。C 等待 180 秒后仍无副本。直接把 C 的有效地址交给 B 也得到 `IDENTITY_UNBOUND`。 | 首轮失败。B 无法使用账号凭据，即使已给出地址也不能提交申请。没有证据表明登记只能找到 A。 |
| 留证后，独立客户端在 C 查询登记地址时触发刷新，返回 `relogin-required`，阶段为 `token`。此时 C 也出现刷新标记。 | 这项诊断很可能影响第一次 A 复归后的观察。不能据此判断 A 能否供给。诊断不应为读状态另建凭据客户端。 |
| B、C 通过原 daemon 同账号重新登录，标记消失。A 保持离线，C 在 180 秒内取得原副本，两端目录和授权集合均包含三台。310 秒后仍能读写。期间没有人工登记查询，两端再次出现标记和轮询失败。 | 现有自动供给路径可用。已经建立的文件连接仍能工作，后台凭据刷新问题独立复现。首次失败的具体网络或写入原因未知。 |
| A 返回后三端读到相同文件，目录和授权集合一致。A 的 `eligibleDevices` 只有 A、B，180 秒内约每 31 秒记录一次 `org.authorities.pending / DEVICE_NOT_FOUND`。B、C 均为 `ready`。 | 三端数据收敛，A 的传输授权仍为 `pending`。整体验收未完成。 |

## 1. 让已发出的刷新安全结束

### 失败路径

[副本供给](../../src/mobe/core/domain/cells/kinds/org/network/authorities/sync.py)在没有旧路由时，每个根组织约 60 秒查询一次登记，查询预算 5 秒，随后申请预算 15 秒。[登记客户端](../../src/mobe/core/domain/cells/kinds/user/onboarding/credentials/org_registry/service.py)和[信箱客户端](../../src/mobe/core/domain/cells/kinds/user/onboarding/credentials/mailbox/service.py)把调用剩余时间传给 [MailboxAccessTokenProvider](../../src/mobe/core/domain/cells/kinds/user/onboarding/credentials/mailbox/auth.py)。缓存未命中时，等身份锁、发现端点、兑换令牌都在消耗它。缓存寿命上限是 300 秒减去 15 秒余量，不能用复发时间反推某一次调用的确切原因。

[refresh_locked](../../src/mobe/core/domain/cells/kinds/user/onboarding/credentials/refresh.py) 在兑换前写入刷新意图。若请求已经发出而应答或写回不确定，下一次遇到同一凭据会报 `REFRESH_INTERRUPTED`，上层映射为需要重新登录。保留这一保护和 KP-270 的身份事务锁。短查询可能把很少的时间留给兑换，这是需要用延迟应答复现的风险。标记本身不能证明服务端已轮换令牌。

### 提议

1. 在凭据层把一次登录的刷新工作合并。由 daemon 装配同一 home 下的登记与信箱账号请求，共用已有令牌提供器的缓存和进行中的刷新。按 issuer、账号、owner、登录代次隔离，限定同一客户端、受众和校验契约。不同 home 不共用。只向业务层返回原请求的结果。授权方列信、回信继续使用信箱能力，不改成账号授权。
2. 调用方保留原有截止时间。已有可用缓存就直接取用。未命中时，同一登录最多一个刷新任务，其他调用只等剩余时间。凭据层在 actor 之外管理任务，通过现有身份事务锁串行处理，拿锁后重查登录和缓存。调用已过期且尚未开始时不发起兑换。刷新使用独立、有上限的时间预算，首版用 30 秒，不能继承登记请求余下的几百毫秒。发现失败在写意图前退出。
3. 兑换一旦开始，等待者超时只结束等待。凭据层继续完成应答校验、持久化和缓存发布。超时返回现有暂不可用结果，**不得在后台补发原登记、入组或回信操作**。仍在等待的调用先复核代次和剩余时间，再决定是否发送。401 只失效该次使用的缓存，保留一次强制刷新的上限，避免迟到的 401 淘汰新值。退出时停止接收新任务，在 daemon 关闭流程内有界收尾。中断时仍保留结果未知的意图。
4. 保留原有写回检查。仅在已确认结果时走既有清理路径。实际结果未知就停止为该代次重复兑换，保留 `IDENTITY_UNBOUND` 等现有对外错误。后台记录失败阶段、分类、耗时和是否需要同账号重新登录，区分刷新失败、邮箱读取超时与传输不可达。原登录代次恢复前不再为同一原因每分钟发相同请求。新代次由[现有邮箱 worker](../../src/mobe/core/domain/cells/kinds/org/network/request/worker.py)恢复轮询，旧任务不能向新登录交付结果。已建立的副本通信和不依赖该凭据的操作继续运行。

本方案沿用 BetterAuth、D1 和登记地址格式。无人工干预能安全恢复的范围限于短调用先结束、凭据层能确定兑换结果的情况。真实中断且结果未知时，仍需同账号 `mobe login`，不重放旧凭据，不手工清除标记。

## 2. 复归授权方先补传输成员，再应用授权列表

### 缺少哪一行

[project](../../src/mobe/core/domain/cells/kinds/org/network/authorities/__init__.py) 读取根组织 ACL，向本机边车下发 `authority-set`。B 与 C 在首次同步时通过 `replica-offer` 交换记录并在本地合并。离线的 A 没有参与这次交换。A 后来得到的文档指定了 C 的设备 ID，却不能直接提供 C 的传输身份、地址以及对不同服务器派生的公钥。

[setAuthorities](../../sidecar/mobe-tailcat/internal/membership/store.go) 需要每一行都存在、活动且地址匹配服务器公钥。[Manager.Execute](../../sidecar/mobe-tailcat/internal/membership/operations.go) 在本机就是授权方时将普通 `roster-fetch` 交给本地处理。因此[定期刷新](../../sidecar/mobe-tailcat/internal/membership/runtime.go)也可能反复读到缺行的本地名册。只重发设备列表无法让 A 取得 C 的记录。

### 由已有授权方提供缺失行

以 A 已信任 B 且仍持有 A、B 的活动传输记录为前提。让 Go membership 在现有刷新循环中完成补齐，Python 仍只投影组织文档。沿用[本机与远端协议](../../contract/sidecar-tailcat/README.md)的 `authority-set`、`roster-fetch` 和 `member-announce`。

1. **触发。** 先走现有校验和首次副本合并。仅当已就绪的本机授权方缺少目标设备行时，保留 `DEVICE_NOT_FOUND` 和 `pending`，按根网络合并一次补齐请求。已有墓碑、身份冲突、关闭或暂停不触发自动补人。记录目标集合与当前本地修订，只保存在内存中，冷启动由下一轮文档投影重新发现。
2. **查询。** 从现有可信授权设备与目标集合的交集中选非本机的活动设备，A 首选 B。用已有控制连接的远端交换路径显式向其发送 `roster-fetch`，跳过会命中本机的普通入口。按共同截止时间逐个尝试。校验响应的网络、来源 pin、身份、边界和成员合法性。可达但缺项时继续找下一台。无可用来源时保持原集合并退避，不依赖登记、手工换 pin 或额外服务。
3. **补齐双向绑定。** B 在首次交换后可能只持有 C 针对 B 的派生公钥。`ClientPublicByServer` 按接收端服务器公钥索引。C 在首次合并及重启后，应把自身已有的完整派生映射经 `member-announce` 发给已知授权方 B。走指定对端的交换路径，沿用远端对已存在成员、实际连接 peer 和身份的检查。A 只接受 B 名册中已活动、地址有效且含 C 对 A 绑定的 C 行，不把 C 对 B 的键当成 C 对 A 的键。缺绑定就等待下一轮。A 本机为 C 的服务器派生自己的客户端公钥，成功后同样向已知授权方通告，补齐反向通信。对端还不认识公告者时，只能通过上面的可信名册补人，公告本身不能创建成员。对相同内容合并通知，失败有界退避。
4. **提交。** 网络调用不持有 `Manager.mu`，不占 actor turn。查询结果只暂存为候选。下一次本地 `authority-set` 必须仍指向同一网络和同一目标集合。锁内复核本地修订、来源 pin、成员状态、未关闭和未撤权，状态已变就丢弃候选并重新读取。只补文档所需且原本不存在的行，保留本机身份、其他成员、墓碑和已有有效绑定。不要用各端独立递增的修订号给两份不同名册排序。依然检查行修订与来源快照的关系，拒绝任何身份、键、重复项或容量冲突。按本地变更更新修订并沿用现有校验和原子提交，提交后再通知。不得直接应用远端整表、用较大修订覆盖本地、发新租约，或把远端名册当成授权决定。
5. **就绪。** 仍由[现有状态计算](../../src/mobe/core/domain/cells/kinds/org/network/authorities/status.py)检查 `memberReady` 与实际授权列表。文件可读只能证明数据路径。复测还要验证 A 和 C 都能直接使用对方的传输身份。普通成员续租、移除最后一台的保护及首次副本临时连接的权限保持不变。

## 3. 单独核对托管启动

在文件读回和清理后，第三台切换到 launchd 时，2026-12-17 15:49:22 与 15:50:24 UTC 两次出现 `zenoh.forwarding.start_failed`，边车响应超时，紧接着 `actor-runtime-forwarding-reconfigure` 报 `AUTHORITY_UNREACHABLE`。内置恢复回退。15:51:33 UTC，关闭本次自动安装后，普通 CLI 启动达到 `daemon.ready`。

证据更接近 #1222 所在的传输层。[控制器](../../src/mobe/core/edge/services/forwarding/controller.py)在本机应答超时会报错，[监督器](../../src/mobe/core/edge/services/forwarding/supervisor.py)在边车尚未可用时也可能返回 `AUTHORITY_UNREACHABLE`。该错误不足以认定远端不可达、成员缺行或凭据失效。保留启动失败状态，先用迟到的本机边车应答和缺失成员两个独立用例定位首个失败阶段。记录阶段、耗时、是否已收到本机应答和托管 PID 是否等于实际服务 PID。若本机尚未就绪，诊断应指向启动阶段。不可将未受托管的回退进程计为托管成功。

## 4. 实现和验收

凭据与成员补齐各自先写失败用例，分别验证。补齐由 Go 现有刷新循环调度，无需 Python 等待远端。实现时一并更新边车协议的行为说明、契约样例和回归测试。现有请求字段、授权错误、普通成员租期和登录入口保持不变。启动超时先做隔离复现和诊断，未确认因果前不合并为同一修复。

| 范围 | 先复现的失败 | 修复后的判据 |
| --- | --- | --- |
| 凭据与后台轮询 | 在 [登记测试](../../tests/daemon/identity/org_registry/)和[信箱测试](../../tests/daemon/identity/org_request_mailbox/)中控制时钟和假 issuer。两次短查询共用一次慢兑换，调用先超时。另测应答丢失、401 并发、写回失败、退出和登录换代。 | 调用按时返回，慢兑换只发生一次，迟到的成功能写回，原业务请求没有补发。真实结果未知时不重放，[KP-270、KP-271 回归](../../tests/shell/login/refresh/test_single_flight.py)仍通过。 |
| 传输成员 | 扩展 [Go 三机用例](../../sidecar/mobe-tailcat/internal/membership/boundtest/authorities_test.go)。A 停机，B 向 C 供给，A 带旧表重启。另测来源缺项、错误绑定、同修订不同内容、撤权、并发变更和服务重启。 | A 能向 B 取回所需行，A 与 C 双向通信。重启不丢行，重复投影无副作用。失效成员不复活，错误来源不能生效，普通成员租期仍以请求起点计。 |
| 状态与启动 | [组织测试](../../tests/daemon/org/network/uuid_claim/)覆盖目录已齐但边车缺行。[监督器测试](../../tests/daemon/forwarding/supervisor/test_forwarding_supervisor.py)隔离模拟边车迟到。 | 缺行仍报 pending，补齐后才 ready。启动阶段与成员错误可区分，实际服务和托管进程一致。 |

修复后另用三处隔离 home 做完整复测。先核对发布提交、版本、账号及设备互异，按 A、B、C 顺序复现。以 A 离线、B 与 C 同时在线为起点，180 秒内完成自动供给，保持在线跨过至少两个缓存更新周期，覆盖 310 秒后的双向精确读写，期间不手动查询登记或重新登录。A 复归后 180 秒内三端均应为 `ready`，同一组织、同一授权集合、三份完整的活动传输成员、同一文件内容。再分别冷启动，核对服务归属、进程一致和直接通信。任何人工恢复都另列结果。异账号普通成员续租须另测。
