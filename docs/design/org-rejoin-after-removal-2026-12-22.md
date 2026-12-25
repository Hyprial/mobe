# 一种邀请，登录后加入或重新加入组织（#1773）
当前状态：未实现

按邀请交互 #1345，所有者私发一条不指定收件人的邀请。用户输入一次，未登录先登录，登录后确认账号，点一次加入，核验账号和设备。GUI 成功只显示组织名，退出只用 CLI。2026-12-22 已定，主动退出或被移除后，原账号凭所有者新发的邀请可以回来，允许沿用原编号。推荐保留原编号和密钥。前面的改动都可先合入。

## 已知事实

协调方于 2026-12-22 在 staging 用 #1786 构建复测。普通组织成员退出后重启 daemon，未重新登录。同一新 v3 链接预览得 `INVITE_INVALID`，直加得 `MEMBER_CONFLICT`，均无 `data`。下面是 dev `33f86940d81` 的代码依据，未跟踪该次具体分支。

`N=src/mobe/core/domain/cells/kinds/org/network`，`R=N/request`，`A=src/mobe/core/app/application/netendpoints`，`T=src/mobe/core/edge/services/tailnet`，`G=sidecar/mobe-tailcat/internal/membership`，`U=gui/src/features/org/impl`，`C=src/mobe/cli/commands`，`E=contract/e2e`。

- `N/lifecycle/leave.py:183-237,265-305` 尝试通知、丢弃目录和 ACL 副本、记 `leftOrgs`，独占根网才忘记网络。`N/service.py:555-606` 收到自退按整人移除办理，KP-373 未送达时远端仍活动。`N/tailnet/__init__.py:427-499,548-562` 单撤保席，整人删席，子组织不撤根网设备。管理日志有原因，墓碑没有，两类退出适用同一重新准入规则。
- `src/mobe/kernel/impl/primitives/node_identity.py:83-135`、`T/sidecar/keys.py:15-38`、`N/service.py:453-464` 表明各组织共用 home 的编号和密钥。`G/operations.go:519-526` 撤销保留编号、归属和两把公钥，清空地址及派生映射。`G/runtime.go:743-757` 拒绝所有已占编号，还把同名墓碑算进新建检查，接回普通席位却要求同名活动设备。重登不能消除冲突。

## 登录和直接加入

- 提交前说明「加入时将向组织提供账号和设备证明」。GUI 复用 `joinByLink`，未登录时由应用外层在内存保存本轮链接，登录完成后显示「当前账号 <账号>」，点一次「加入组织」才提交，不用再粘贴。CLI 只读一次参数或 stdin，交互时隐藏输入，未登录时复用 `mobe login`。空且未绑定的 home 随登录绑定，已有绑定不得更换，登录服务由 home 配置决定。
- daemon 进入 `serving` 且设备就绪后显示将用于加入的账号。确认后只调一次 `org.join({link})`。`until: serving` 允许第二个密钥接入进行中的登录并拿到同一个操作号。CLI 从 daemon 读取账号，在 stderr 显示「当前账号 <账号>」，并在提交前重读账号和设备状态；状态不可确认、账号变化或设备未就绪时停止。
- CLI 只有 stdin 和 stderr 都是终端且未传 `--json` 时才交互，始终询问一次。非交互调用继续以显式提供账号核验邀请表示同意，账号与披露写入 stderr；未登录时提示先运行 `mobe login` 并退出。登录失败、取消、结果不明或拒绝确认都不提交。上述本地登录和确认适用于账号核验邀请，兼容 v3 邀请仍沿用原流程。
- 确认显示前，本轮登录明确被拒、过期、失败或取消时，显示对应文案并清除邀请。恢复查询或状态刷新仅在操作号吻合时可结束本轮等待，不按记录顺序推断。取消应答成功而操作查询失败时，状态刷新须确认同一操作已取消，才能释放旧轮询。登录入口拒绝开始时提示「请先检查登录状态」。首次登录重启本机服务时，查询可能丢失答复或遇到已被替换的连接，此时保留邀请。查询超时或返回不同操作号也保留邀请。正在轮询的登录若收到退出操作类型，则登录失败。
- 对话框在结果未明时显示「正在确认登录结果」，可随时取消或更换邀请。显示账号确认后，保留邀请跨过暂时未知的会话状态，忽略迟到的登录结果。确认登出、更换账号、关闭、取消或离开页面时清除邀请。邀请总期限为 180 秒，显示过确认后超时提示「确认已超时，未提交加入申请。」。组织来源或加入方法不可用时，显示加入暂不可用并保留邀请。链接与证明不进路由和日志。
- 只有明确 `REQUEST_PENDING` 才按 `retryAfterMs` 以同链接串行续查原请求，有限、可停止，核对账号、设备及请求号。见 `src/mobe/core/edge/api/request_catalog/org/membership/request_specs.py:80-81`、`R/requester/__init__.py:185-276`。断线、超时、回执不明先查组织列表，不重发。成功按 `spaceId` 从 `org.list` 取名称，未到显示「组织名称同步中」。加入前看名称留给 #1715。

## PR 1 后立即加的过渡提示

1. `C/org/member/commands.py:232-241` 在离开描述末加「退出后，这台设备目前不能再加入该组织」。`C/org/removal.py:64-82` 在确认前调用 `src/mobe/cli/output/channels.py:33-42` 的 `notice`。`--yes`、`--json` 同样写 stderr，已完成的操作不再提示，stdout 结构不变。原机重新加入上线时撤掉这句和两端临时限制文案。
2. `MEMBER_CONFLICT` 显示「组织拒绝加入，当前账号或设备与成员记录冲突。请核对原账号。若刚退出，这台设备目前不能重新加入」。有明确 `MEMBER_REVOKED` 才提示资格已撤销。缺少同主体证明时保护原席位，不能凭冲突猜测离开原因。提交后邀请可能已预留，不保证还能使用。
3. **CLI 和 daemon。** `G/operations.go:908-912` → `src/mobe/core/edge/services/forwarding/membership/wire.py:254-261` → `N/tailnet/__init__.py:288-289` → `N/ipc.py:328-329,443-459` 保留错误码，但可能只带通用失败文字。`C/org/member/commands.py:71-117` 仅在 `org.join` 按码给原因，保留 code/data，`src/mobe/cli/output/errors.py:33-53,88-97` 仍输出单份 JSON 或人类提示。不要改变 `org.request` 和移除错误。
4. **信箱。** `R/worker.py:76,445-449,508-516` 预检已能拒绝，签发复核的确定冲突也须按冲突终结，避免一直等待。`R/requester/__init__.py:56-71,217-227,303-310,354-361` 保留明确拒绝，避免落入 `SERVICE_UNAVAILABLE`。过期、已用、账号不符、信箱满和限流分别提示，真正的服务故障才报不可用。
5. **旧预览。** `G/types.go:646-655`、`N/preview/session.py:42-43,62-78`、`N/ipc.py:404-438`、`N/tailnet/__init__.py:273-280`、`src/mobe/gui/host/app.py:712-743` 多种情况都给 `INVITE_INVALID`。提示「无法核对邀请，链接可能无效，也可能是账号或设备与原记录冲突。请核对账号并联系所有者」。不能断言已失效。v3 不经信箱，v4 不走预览。
6. **GUI。** 统一 `U/domain/copy.ts:269-272,349-353,424-476`、`U/domain/live-source.ts:191-233,802-821` 和 `U/entry/use-org-entry-controller.ts:278-296,321-350`。明确拒绝先按码显示，清掉默认的连接失败步骤。保留本地核对过期和结果未知的单独提示。

## 统一邀请及混用版本

- 只用 `org.invite({org})` 签 v4，删 `--verify-account` 和 `verifyAccount`，无普通开关。两个 CLI 入口和 GUI 先核准 daemon 版本，避免旧端默认发 v3。保留原八个结果字段。拒绝外部 v3 和未绑定兑换。`R/operations/__init__.py:132-137` 改由已批准回复走私有加入函数，保留内部密封凭据、公开申请和历史回执读取。
- **选明确提示**（约 +25/−5/净 +20，计入 3b）。旧所有者默认仍发 v3，新端报 `INVITE_INVALID` 并提示「请让所有者升级后重新生成邀请，或在旧版使用 `mobe org invite <org> --verify-account`」。旧 GUI 收到 v4 须升级或用支持 v4 的 CLI。见 `C/org/member/commands.py:36-69`、`N/ipc.py:363-380`、`N/preview/session.py:62-78`。多收一版 v3 约 +90/−10/净 +80，另须延后删除旧兑换及测试，会推迟统一为账号核验，旧链接本身最多一小时。
- 3b 后所有邀请加入依赖登录服务和专用信箱，关闭公开申请不影响邀请。每账号同时打开 10 个，滚动一小时创建 5 个、24 小时 10 个，复用不消耗创建次数，关闭不返还配额（`docs/design/invite-mailbox-release-2026-12-21.md:10-18`、`R/policy.py:397-414`）。分别验满额、限流和服务离线。

## 原机重新加入，推荐同号同钥

> 2026-12-25 起，回来时只看新邀请和它核验的账号，不再要求原账号和原机证明，见[同目录重新加入](org-rejoin-same-directory-2026-12-25.md)。下文与它不同处以新设计为准。

保留现有名册、群日志格式及其他组织身份。复核代码后采用同号同钥，补两项约束。仅有账号绑定不能区分邀请和公开申请，仅把旧决定撤回还会触发再次撤销。约 300 行是核心路径估算，真实多机验收另计。

1. **谁能回来。** `R/operations/account_invite.py:42-50` 在所有者生成外层链接时锁内记权威和根网修订。`R/invitations/ledger.py:62-110` 目前只有期限和认领摘要。`R/issuer.py:196-205,330-351` 有 `invitationNonce`，但 `InviteGrant` 与公开申请共用。`R/policy.py:364` 只校验邀请权限，须另核目录所有者。只为所有者签发的 v4 向本机 `invite-create` 传原始修订，纳入持久决定与幂等检查。旧记录无此依据仍可按新设备规则处理，不能激活旧号。管理员签发的邀请不能激活旧号，拒绝时提示「请让组织所有者重新邀请」，不报网络或服务故障。
2. **证明原身份。** 在 `G/operations.go:804-818,822-867,908-929` 最终兑换锁内复核新决定未消费、同权威、签发快照已包含目标最近一次撤销（签发修订 ≥ 墓碑修订）。要求同编号、归属、两把公钥和同签发方的原账号 `sub`。将真实连接 peer、这次的 `boundClientPublic` 与上次根网消费决定保存的 `peer` 三方比对（`G/validation.go:387-407`、`G/operations.go:921-923`）。原决定丢失、主体缺证或冲突都拒绝。只能证明同一套 home 密钥，完整拷贝无法区分。
3. **先停旧决定。** `A/reconciliation/__init__.py:53-76,149-169,198-239` 会重新匹配同号同钥，单改 `withdrawn` 仍会撤掉刚回来的设备。保留原决定和回执的引用关系（`G/validation.go:357-374,439-470`）。在待提交存储中给该设备旧消费决定（含已撤回）记取代它的新决定编号，旧决定不再参与兑换、对账或 DM 发布（`G/runtime.go:289-304`），保留已完成的建席证明。对账取锁后重读有效决定，丢弃切换前的旧页，撤设备仍需原修订匹配。取代标记、活动行、新消费和回执原子落盘。子组织旧授权不随根网恢复。
4. **席位与离开。** `A/reconciliation/seats.py:25-130` 核同主体和当前代次。无席才新建，两处 `addedAt` 递增。保席仅添设备，不改角色。旧 v3 无主体证明不得接回。`N/lifecycle/leave.py:67-72,345-364` 仍拦未决离开，用原节点、操作号和目标续完。`N/join/__init__.py:115-128` 成功才清 `leftOrgs`。重新同步，不回灌旧队列。
5. **KP-373。** 离开未送达时，凭另一条新邀请和同一证明复用活动行与原席位，不补发移除。`N/directory.py:531-547,881-955` 只能挡跨席位的旧离开。原机在兑换时附本次已完成的离开操作号（`N/lifecycle/leave.py:189-198`），绑定本轮证明，权威随成功决定保存。处理迟到通知时仅忽略同空间、同主体、同设备、同代和同操作的记录。已在移除中的先结清，不扩大旧目标（KP-374）。
6. **没有新邀请。** `G/operations.go:238-263,354-364,873-906` 重放回执仍查当前活动行并重新拉表。`G/store.go:55,152-160,350-390` 重启无旧租约，`G/runtime.go:514-520` 获知撤销即清租约。未收到撤销的离线副本最多沿用原 300 秒，不能据此在权威复活。先写 `test_revoked_id_stays_revoked_without_fresh_owner_invite`，断言撤销前未用链接及在途凭据、旧回执、旧租约、公开申请、重启和对账均不能改变墓碑。再用新邀请加入，重放旧决定并跨页重扫两轮，仍为活动。现状在新邀请正控处失败，前半段是防回归负控。KP-373 的远端从未撤销，另验本机不自动回来。
7. **其他成员只看到一台。** `G/store.go:121-141,345-390` 按编号替换，修订递增。旧成员边车接受同号同钥的新快照，换钥或漏行则拒收。旧权威只能拒绝重新加入，先升级权威和本机配套组件。`N/service.py:708-720,821-847`、`N/directory.py:97-123,365-401` 向同一路径重新发布，可能稍后才同步。
   当前无 `org devices` 子命令，实际入口为 `mobe org network <org> --json`（`contract/cli/surface.json:201`、`C/org/commands.py:429-450`）。`N/lifecycle/binding.py:148-154`、`N/authorities/status.py:23-33` 的 `authorities[org].eligibleDevices` 只列活动编号。`U/domain/live-source.ts:340-354,441-456`、`U/domain/selectors.ts:212-214` 按目录显示机器。先写 `test_rejoin_one_active_device_on_other_member`，另一成员跨撤销离线后刷新，断言名册一行 active、目录一条、活动列表一次，`org-overview.test.tsx` 验一个设备且无已移除标记。未同步显示待同步，在线状态单独判断。
8. **群的剩余风险。** [#1730 §4.2、§4.4](group-equal-replicas-2026-12-21.md) 中，删席重建凭新 `addedAt` 截止旧成员日志。单撤保席后，群创建设备若全程离线，可能从未见墓碑，漏写 `device-ended`，撤销期间的离线消息可能计入。同钥恢复也会让持有完整密钥副本者重新具备设备能力。需在真实副本验收中单列，不阻塞本设计合入。

| 其他方案 | 新增 / 删除 / 净增 | 未采用的原因 |
| --- | --- | --- |
| A 同号换钥加代次 | 2450 / 490 / 1960 | 旧副本拒绝同号换钥，名册、收据、OrgFS 和群协议都要迁移。 |
| B 每根网单独换号换钥 | 1780 / 330 / 1450 | 须隔离边车身份、OrgFS 发送节点、路由及 DM，子组织共用根网。 |
| C 整个 home 换号 | 950 / 210 / 740 | 其他组织断联，固定权威、设备和 Agent 绑定要迁移，估算仅含停机重入。 |

## 合入顺序与先失败测试

设计 PR 先更新决策和 KP-365。`contract/org-network/invite-preview.md` 随 PR 1 更新，与行为同步。表内依次独立合入，行数为手写估算，含测试和文档，排除生成物。每行先在上一步基线上验证失败。「加入中途失败使设备编号失效」与「只移除一台设备可能删掉整个成员」由 #1933 单独排期，不阻塞本表。重新加入合入后，前者降为需要再要一条邀请。

| PR | 主要文件 | 复用夹具，先验失败 | 新增 / 删除 / 净 | 合入后 |
| --- | --- | --- | --- | --- |
| 1 | `U/{entry,api/method-access.ts,domain/copy.ts}` | `org-dialog.test.tsx` 验 v4 直加、等待、成功只显名称 | 271 / 74 / +197 | 已登录 GUI 可用，v3 暂留预览确认，CLI 和 daemon 不变 |
| 1a | 上述过渡提示各处 | `test_cli_org.py:666-737`、`test_recipient.py:114`、`org-dialog.test.tsx` 验确认前 stderr、单份 JSON、拒绝不报网络错 | 95 / 15 / +80 | 明确限制，原机仍不能回来 |
| 2a | `gui/src/app/{LoginRequiredPage.tsx,shell}`、`U/entry`、`account/impl/{AccountProgressPanel.tsx,connected-account-actions.ts}` | `login-cancel-retry.test.tsx` 验取消、迟到回调、登录后先问账号、只加一次；`connected-account-actions.test.ts` 验登录查询遇到已退役的连接 | 195 / 30 / +165 | GUI 登录后确认账号再加入，CLI 仍须先登录 |
| 2b | `C/{login/commands,org/member/commands,org/member/render}.py`、`app/invites/join.py` | `test_route.py`、`test_cli_org.py` 验空 home、原绑定、stdin 一次、加入前显示账号 | 200 / 45 / +155 | 两端 v4 一致，登录后都先确认账号，旧签发仍在 |
| 3a | `E/{run-tailcat-org-invite-join,_two_machine/tailcat,_service_grant_scenario,run-remote-drop-no-rebuild}.py`、`scripts/verify/tailcat_proxy_join.py` | E2E-025、034 复用 `_org_network_membership_auth.py` 验测试账号登录、v4、脱敏 | 180 / 130 / +50 | 先用旧版核验选项迁移，纯回环无受控服务记 BLOCKED |
| 3b | `N/{ipc,service}.py`、`R/operations`、`G/operations.go`、`C/org/member`、`U/api`、`request_catalog/org`、`E`、`contract/cli`、指南和 skills | `test_org_write_specs.py`、`test_cli_org.py`、`org-invite.acceptance.mjs` 验混版、旧参数零签发、旧确认拒绝、限额 | 175 / 245 / −70 | 只签收 v4，停旧入口，尚有墓碑冲突 |
| 4f 小改 | `G/{runtime,operations,store}.go`、`A/reconciliation`、`contract/sidecar-tailcat/README.md` | `same_account_device_test.go` 验仅核验账号和设备的新编号忽略同名墓碑，同号仍拒、活动键查重，重开存储保留撤回结果和移除后签发的批准。`test_decisions.py` 验核验原席可零活动设备，并保留显式撤回和未完成准入的清理 | 60 / 8 / +52（原估算） | 独立于 3b-2。撤销最后一台活动设备时，同次提交撤回该账号未消费的已绑定批准，须用新邀请。仍有活动设备时保留已有批准。重开存储保留批准状态。对于升级前已移除的账号，升级前签发的邀请和单设备绑定批准沿用原有效期，最长一小时。后台对账保留已完成核验准入的原席位，已丢失的席位证明不能推补。 |
| 3c | `N/preview`、`edge/api/{ipc,request_catalog/org}`、`src/mobe/gui/host/app.py`、`U/{entry,api,domain}` | `test_preview.py`、`org-dialog.test.tsx` 验旧方法消失、旧版提示仍在 | 95 / 850 / −755 | daemon 和 GUI 清理完成，旧边车代码待删 |
| 3d | `G/{types,runtime,operations,validation}.go`、`T/lifecycle`、`contract/sidecar-tailcat/invite-preview-v1.*` | `peer_control_test.go`、`store_invariants_test.go` 验握手不声明预览、历史决定可读 | 70 / 610 / −540 | 完成旧路径删除，原机仍拒 |
| 重新加入 | `R/{invitations/ledger,operations/account_invite,issuer}.py`、`T/lifecycle/{invite,join}.py`、`G/{runtime,operations,store,types,validation}.go`、`A/reconciliation`、`N/{directory,service}.py`、`contract/{sidecar-tailcat,tailcat-admission}`、1a 文案 | 上述两个具名测试及 `test_leave_request_sweep.py`、`dm_roster_test.go` 验迟到离开、错 peer、缺证、撤销再扫、原机只出现一次 | 320 / 35 / +285 | 同号同钥重新准入，删除临时警告。历史决定缺失仍拒 |

**验证状态。** PR 1 已在本机用真实登录服务代码、两个隔离 home 和浏览器完成加入，管理设备在线时 7 秒，晚 30 秒启动时 40 秒。这不是 staging。其余除首段复测外均未实测。真实 staging 用隔离 home、获准账号和真实边车，覆盖误入自退、未送达、单撤、整人移除、旧客户端、同账号新设备和子组织。核对另一成员刷新后的显示及通信，保留撤销期间离线的对照。未验证的群行为记 UNKNOWN。
