# 迁移说明：发给你的消息不再按你的 IM 账号推送；daemon 通知只写日志

适用于：从 0.5.5.3.x（或更早）升级到包含 PR #2970（R1）、#2989（R2）与 R3（身份解析器与绑定证明链的删除）的版本。读者是做升级的人，或替人做升级的 agent。

本文保留升级前的清理步骤。本机收件与副本说明按 [UC11 收件契约](../../contract/daemon-request/README.md#bound-uid-recipients-uc11) 更新。旧用户 Agent 不再承担收件或兜底推送。daemon 自己的通知写入日志。

## 1. 不再发生的事

已经删除（当前版本）：

- **squire 私信你**。squire 不再代别的 agent 给你发私信。
- **agent 机器人按你的 open_id 私信你**。agent 自己 pin 的飞书机器人不再按你的账号给你发私信。
- **`mobe squire setup` 命令及其 `--owner-open-id`、`--binding-code`、`--channel` 选项**。该命令已删除，旧脚本中的调用会失败；没有等价的现行命令。
- **升级前的「即将重启」通知**（IPC 方法 `autoupdate.notify`）与**升级失败告警**。daemon 起不来时，不再向任何 IM 发消息（第 6 节）。
- **转述证据**：`message.relay.verify`、`message.send` 的 `relay` 参数、CLI 的 `--relay-message-id`（第 8 节）。
- **入站消息里的 owner 判定**：飞书消息不再带 `owner`、`standing`（verified 等）、`unionId`、`userKey`，提示行也不再写 `NOT verified`（第 8 节）。
- **登录时记下飞书 union id**：登录不再写 `settings.json` 的 `identityClaims`。
- **`mobe user bind`、`user unbind`、`user whois`、`user list --source …`、`user bindings audit|publish|withdraw`**，以及它们背后的 daemon 方法 `identity.resolve`、`identity.override.set|clear`、`identity.bindings.list|audit`、`identity.binding.publish|withdraw`（R3）。旧脚本里的这些调用会失败：CLI 报 `No such command`，daemon 答 `METHOD_NOT_FOUND`。
- **身份解析器、本地覆盖库、用户库里的平台账号与绑定证明的发布和核验**（R3）。新版本不读也不写 `identity.sqlite3`、`users.sqlite3` 里的 `user_accounts`、两个绑定缓存文件、`settings.json` 的 `identityClaims` 与 `identityBinding`（第 9 节），也不再往组织空间发布或撤回绑定行（第 10 节）。
- **`mobe user list` 列的是人，不是绑定行**（R3）：`--json` 仍是 `{"rows": [...]}`，每行是一个人（`userKey`、`kind`、`owner` 与名字）；没有 `--source`。
- **平台身份列表里的「mobe owner」**（R3）：`adapter.identities.list` 与 `mobe adapter identities list|find` 不再有 `mobeOwner`。
- **GUI「平台接入」详情里的「配置绑定」「查询绑定」与身份绑定列**：它们调用的方法已删除，由 GUI 线随 R3 删除。

`mobe user add|show|list`（只有名字的人员登记）保留。

Squire 可以作为普通 agent 使用。旧发送许可和会话层的变更见[退役指南](send-link-and-thread-removal.md)。

## 2. 发给你的消息现在出现在哪里

先运行 `mobe message targets --kind user --json`。向本机已绑定账号发送时，使用目录返回的 `user:u.<sub>` 地址。不要从显示名拼接地址。没有对应的 `local-inbox` 条目时，先核对当前账号与本机绑定。

本机投递回执中的 `accepted` 和 `queued` 表示收件箱接收情况。平台副本另查 `pushed`、`via` 和 `pushCode`。即使平台推送成功，也不能据此判断用户已读。

## 3. 绑定了飞书 adapter 的 agent：推到它自己的聊天（I3）

从 I3 起，agent 的 cell 里有 adapter 角色成员时，daemon 把它发给你的消息直接推到这个 cell 写明的飞书聊天；routine / workflow 报告（第 5 节）也一样。user-proxy 不再收到这类 agent 的副本。

1. **改了什么**：结果是 `pushed: true`、`via: "cell"`。只绑定一个 adapter、且该 adapter 在 `channels.json` 里设了 `defaultRoute` 的 agent，不需要做任何事。
2. **检查 `defaultRoute`**（`mobe adapter route list`），或者在 cell 里写一条显式连接：

   ```
   mobe agent cell show <agent> --json
   # 在 params["cell.connections"] 里加一行：
   #   {"from": <发出成员>, "on": "user", "to": <adapter 成员>, "route": <route 名>}
   mobe agent cell apply <agent> --expected-revision <N> --file CELL.json
   ```

   adapter 没有 `defaultRoute`、cell 里也没有这样的连接时，不推送（`pushCode: TARGET_UNRESOLVED`）。
3. **多个聊天**写多行连接，每行一个聊天。**让某个成员不推**：把 `user` 连接写给另一个成员；cell 里只要有一条 `user` 连接，没有自己那一行的成员就什么也不推。
4. **怎么看结果**：`pushed`、`via`、`pushCode`，以及日志 `send.user_push` 里每个目标一行 `targets[]`（`member`、`adapter`、`route`、`state`、`code`、`reason`）：
   - `TARGET_UNRESOLVED`：成员不是 adapter、成员没写 `adapter`、adapter 不是本机配置的飞书网关、没有 route 也没有 `defaultRoute`、route 不存在；
   - `USER_DELIVERY_UNAVAILABLE`：请求还没发出就失败了（`channels.json` 或密钥文件读不了），或者读不到发送方的 cell；
   - `USER_DELIVERY_FAILED`：飞书拒绝（缺权限、机器人不在群里等）；缺权限时授权链接在这行日志的 `data` 里，不在发送结果里；
   - `SUBMIT_OUTCOME_UNKNOWN`：可能已经到了，也可能没有（网络错误、超时）。
5. `SUBMIT_OUTCOME_UNKNOWN` 表示无法确认平台结果。保留原操作标识，核对回执，避免重复推送。
6. 为 adapter 成员填写 `cell.members.<成员>.adapter`。缺少绑定时不会另选聊天。

## 4. 检查本机副本

本机 agent 发出的消息按第 3 节检查发送方 cell。操作员直接发送且未指定 `onBehalfOf` 时，检查选定的本机接收设备和对应路由。只有网关默认路由不足以选中设备。具体条件见[收件契约](../../contract/daemon-request/README.md#bound-uid-recipients-uc11)。

旧的 user-proxy 转发已移除。聊天里的 `@收件人` 文字不会触发代发。

## 5. daemon 的通知：只写日志

daemon 不再给你发消息，也不往 GUI 对话里写通知。每条通知是一条 `warn` 级、component 为 `daemon` 的日志，带全文 `text` 与 `idempotencyKey`：

| 事件名 | 内容 |
|---|---|
| `quota_watchdog.notice` | 配额看门狗 |
| `inbox_watchdog.notice` | 收件箱（收信）看门狗 |
| `daemon.operator_alarm.notice` | 运维告警 |
| `orgfs.owner_notice` | OrgFS 完整性通知 |
| `agent.blocked.notice` | agent 被阻塞 |
| `provider_auth.notice` | 模型提供方需要重新登录 |
| `owner.notice` | 其他发给 owner 的告警 |
| `workflow.user_report.unsent` | 没有本机 agent 可以代发的报告（见下） |

读取：

```
mobe log --component daemon --level warn --since 2026-11-19T00:00:00Z --json
```

`--since` 要带时区的 RFC 3339 时间。现在还没有按事件名过滤的选项（没有 `--event`），请在输出里按 `event` 字段筛选。`mobe log` 直接读本机的日志文件，daemon 不在运行时也能用。

**routine / workflow / PAC 报告**改由负责的 agent 作为普通消息发给你，进它与你的默认对话（推不推飞书按第 2、3 节）。发送者：routine 闹钟依次取 `actor`、`produces`、`owner`；workflow 输出取完成它的 agent。找不到本机 agent 时（例如你自己发起的操作、PAC 超时时钟、来自别的机器的来源、没有 actor），报告不发送，只记一条 `workflow.user_report.unsent`（全文在 `text` 里）。

## 6. 升级失败与重启

- **升级失败**：没有告警。看三处：
  1. `mobe daemon upgrade` 的输出（`--json` 时是一个对象，失败为 `ok: false`）与退出码（失败为非零）；
  2. `mobe daemon upgrade status`，其中 `lastRun` 是最近一次运行的记录（文件 `<state 目录>/autoupdate-last.json`）；
  3. 重启失败时的标记文件 `<state 目录>/upgrade-restart-failed.json`（`kind: upgrade-restart-failed`，含 `summary` 与 `detail`；不再有 `alert` 字段）。

  state 目录默认是 `~/.mobe/state`。
- **重启**：不再提前通知。重启在 daemon 日志里留下 `daemon.stopping` 与 `daemon.ready`（component `daemon`，`info` 级）；自动升级另有 `autoupdate.run.started` 与 `autoupdate.run.completed`（component `autoupdate`，失败时后者为 `error` 级并带 `exitCode`）：

  ```
  mobe log --component daemon --level info --since <时间> --json
  mobe log --component autoupdate --since <时间> --json
  ```

## 7. 升级前存下的消息

升级前收下、还没读的消息照常可读。旧消息的来源信息里有当前版本不认识的字段（如 `chatType`、`owner`、`standing`），批量读取（`message.pending.batch`）会把这些字段丢掉，只留当前认识的部分；存储本身不改。

## 8. agent 眼里的发送者

所有 adapter 种类同一个形状，mobe **不再说谁是 owner**：IM 上的发送者就是拥有那个 IM 账号的人。`from` 是 adapter 的地址（回复经它回去），来源信息里是 adapter 给出的平台事实：

- 私聊：`chatKind=dm, provider=lark, sender={kind=user, platformId=<平台账号 id>, displayName=<显示名>}`，提示行为 `<显示名> (via <adapter 地址>, account <平台账号 id>)`。
- 群聊：形状相同，`chatKind=group`。

显示名来自 adapter 的观测，可能为空（这时提示行用账号 id）；它是平台上任何人都能改的文字。owner 的指令以 `user:<owner>` 的身份到达（GUI、CLI）。

转述证据已删除：agent 之间转述 IM 消息时，daemon 不再出具证明，`message.relay.verify` 不存在了。

## 9. 不再读取、可以删除的文件

state 目录下（默认 `~/.mobe/state`）：

- `squire-setup.json`：旧的十分钟绑定码，当前版本不再打开它。
- `users.json` 里本机档案的 `ownerOpenId` 字段：不再读取，档案下次写回时自动去掉，不需要手动处理。
- `identity.sqlite3`：旧的本地覆盖库，当前版本不再打开它。
- `verified-org-bindings.json`、`identity-binding-suppression.json`：其他成员绑定行的缓存与发布屏蔽名单，当前版本不再打开它们。

mobe home 下：

- `settings.json` 的 `identityClaims` 与 `identityBinding` 两个键：不再读取，登出也不再清理；可以手工删掉这两个键（文件里其余的键不要动）。
- `users/<用户 key>/profile.json` 里的 `accounts`：只是镜像，下次写回这个人时自动去掉。

**不要删** `state/users.sqlite3`：它仍是人员登记（`mobe user add|show|list`）。里面旧的 `user_accounts`、`user_channels` 表不再被读或写，留着无害；新建的库不再有这两张表。

`adapters.sqlite3` 里平台身份表的 `mobe_owner` 列留着（表结构不改），不再被读出。

## 10. 组织空间里的旧绑定行

旧版本可能把你的绑定行发布到了你加入的每个组织（`directory/people/<你>/binding.json`），别的成员的 daemon 据此识别你的飞书账号。当前版本的入站已不再用它；但还在旧版本上的成员仍会用。想撤回，在**升级之前**、在旧版本上运行：

```
mobe user bindings withdraw --all
```

这条命令在 0.5.5.3.4（`stable`）里存在；**当前版本已没有它**（R3），升级之后无法再撤回，所以必须在升级之前运行。只撤回某一个组织用 `--org <org>`。不撤回也不影响你自己的新版本：新版本不读这些行。

## 11. 新旧版本混跑

- 你自己的另一台机器若还是旧版本，它发出的消息照旧按旧规则（squire 私信、机器人私信）推送，只影响它自己。
- 旧版本的组织成员继续读已发布的绑定行（第 10 节）。
- 不要把旧版本记录中的显示名当作收件地址。升级顺序见[切换指南](user-cell-manual-cutover.md)。

## 12. 如果什么都不做

- 本机入队与平台副本分别按第 2 节核对。
- daemon 的通知只在日志里，不主动看就不会知道。
- 旧的 `squire setup` 脚本会失败，因为该命令已删除。
- 旧绑定行留在组织空间里，旧版本成员仍会用它。
- 没有第 13 节的 `node-id` 文件（也没有设置 `MOBE_NODE_ID`）时，daemon 不启动。

## 13. node id file（每台已有安装必做一次）

适用于：包含「node id 来自 home 文件」改动（设计说明 `docs/design/node-id-from-home-file-2026-11-20.md`）的版本。与上面各节无关，单独做。

从这个版本起，daemon 不再读主机名来确定本机的 node id（agent 地址 `agent:<owner>:<node>:a.<id>` 里的 `<node>`）。node id 只从 home 里的一个文件读：`<MOBE_HOME>/node-id`（默认 `~/.mobe/node-id`），一行文本。设置了 `MOBE_NODE_ID` 时仍以它为准。

- **新装**：`mobe init`（或第一次 `mobe login`）创建新 home 时自动写入一个随机值 `d.<32 位十六进制>`。不用做任何事。
- **已有安装**：没有转换、没有迁移代码、也不会退回主机名。文件缺失时 `mobe daemon start` / `daemon run` 拒绝启动，报 `NODE_ID_NOT_CONFIGURED` 并指向本节；需要 node id 的离线命令（如 `adapter remove`、`login`）同样失败。对已有 home 重跑 `mobe init` **不会**写这个文件。

把本机**现在正在用的** node 值原样写进文件，一次即可。现在用的值是：daemon 环境里设置了 `MOBE_NODE_ID` 就是它，否则是主机名。macOS / Linux，在启动 daemon 的同一环境里运行：

```
printf '%s\n' "${MOBE_NODE_ID:-$(hostname)}" > "${MOBE_HOME:-$HOME/.mobe}/node-id"
```

Windows（PowerShell，默认 home、未设置 `MOBE_NODE_ID`）：

```
hostname | Set-Content "$env:USERPROFILE\.mobe\node-id"
```

写之前可以核对：`mobe agent list --json` 里本机 agent 地址的第三段应与要写的值完全相同。如果之后改了主机名，文件里的值不变。从此它只是一个不透明的字符串，和真实主机名无关。已存储的数据不会被改写；地址照旧可用，混跑的旧版本机器也不受影响，因为线上的值没有变。

两台机器复制了同一个 home（文件相同）时，它们会共用一个 node id，这种情况不处理。

不做这一步的后果：daemon 不启动。

## 14. user-proxy 已删除（I7b）

I7b 删除了 user-proxy 的命令和权限。

**已有 user-proxy 的 home，先在旧版本上按下列顺序解绑并销毁，再升级。**

1. 旧版本上：记下 user-proxy 的 adapter 和 route（`mobe user proxy status`，或它启动时的 `--route`）。
2. 旧版本上：用该版本自己的命令把 adapter 从 user-proxy agent 上解绑（有 `mobe agent cell` 的版本改 cell 文档；更早的版本用 adapter pin 命令）。
3. 旧版本上：`mobe agent stop <proxy>`，再 `mobe agent destroy <proxy>`。
4. 升级。
5. 升级后按第 2–4 节分别核对本机收件与平台副本。

⚠️ **不先销毁就升级，daemon 起不来**（A-4，KP-132）。新版本不认识 `user-proxy` 这种 harness，desired state 里还留着它的启动记录时，daemon 启动即退出。没有兼容代码，也不会自动删掉这条记录。

你在终端上看到的：`mobe daemon start`、`mobe init`、`mobe agent list` 等需要 daemon 的命令都失败，只给出

```
mobe: daemon exited during startup with status 1
```

加 `--json` 时是 `{"ok": false, "code": "DAEMON_START_FAILED", "error": "daemon exited during startup with status 1", "data": {"logPath": "<MOBE_HOME>/state/daemon-launch.log", ...}}`。终端上不出现原因。原因在 `<MOBE_HOME>/state/daemon-launch.log` 的最后一行，形如：

```
{"ok":false,"error":"providers[0] has an invalid harness; expected codex, claude, pi, jev, or agy",...}
```

它只给出序号（`providers[0]`），不给 agent 名。看到 `DAEMON_START_FAILED` 且这一行写着 `invalid harness` 时，就是这个问题。`mobe daemon status` 不受影响，照常可用。手工修复：

1. 确认 daemon 没在跑（`mobe daemon status` 答 `running: false`）。
2. 删掉那一行。记录在 `<MOBE_HOME>/state/lifecycle-operations.sqlite3`（默认 `~/.mobe/state/`）的 `harnesses` 表里：

   ```
   sqlite3 "${MOBE_HOME:-$HOME/.mobe}/state/lifecycle-operations.sqlite3" \
     "DELETE FROM harnesses WHERE harness = 'user-proxy';"
   ```

   很旧的 home 如果还有没导入的 `state/desired-state.json.v1`，把它 `providers` 数组里 `"provider": "user-proxy"` 的那一项删掉（这个文件导入成功后会被改名为 `.v1.migrated-<时间>`）。

   同一个库的 `lifecycle_resources` 表里会留下一行 `harness:user-proxy:<proxy 名>`。不要删它：实测它留着时 daemon 能反复启停，`agent list` 与 `agent destroy` 都正常。
3. 启动 daemon（`mobe daemon start`）。user-proxy 的 agent 记录还在（`agent list` 里仍显示 `user-proxy` 为它上次与首选的 harness，无害；对它 `agent start` 答 `INVALID_ARGUMENT`）：先用 `mobe agent cell apply <proxy>` 去掉它 cell 里的 adapter 成员，再 `mobe agent stop <proxy>`、`mobe agent destroy <proxy> --yes`。

实测（隔离 home，含一个真实运行过的 user-proxy）：上面的现象、第 2 步删行、第 3 步的启动、`agent list`、`agent stop` 与 `agent destroy`，以及之后再次停启 daemon，都 PASS。BLOCKED：第 3 步的 `agent cell apply` 去掉 adapter 成员，隔离 home 里无法有真实飞书 adapter，没有实测。UNKNOWN：lifecycle 日志里还有该 proxy 未完成操作的 home。

删除的命令与替代：

| 删除的命令 | 现在怎么做 |
| --- | --- |
| `mobe user proxy setup` | 无直接替代。平台副本见第 3、4 节。 |
| `mobe user proxy status` | 按第 2 节核对收件目标和发送回执。 |
| `mobe agent start user-proxy` | 无。`agent start` 只接受 claude、pi、codex、jev、agy；daemon 的 `agent.start` 对 `user-proxy` 答 `INVALID_ARGUMENT` |

旧脚本里的 `mobe user proxy …` 以用法错误退出（退出码 2，`No such command`）；`mobe user-proxy` 不再提示 `moved:`。

**不再有的东西**：user-proxy 的 python worker 与它的 `forward` 帧（daemon 不再代任何 worker「以它的身份发出」），`message.send` 不再出现 `FORWARD_TARGET_UNKNOWN`；worker 协议契约 `contract/workers/user-proxy` 已删除。你在那个飞书聊天里写的 `@收件人 …` 不再被转发（A-2，见第 4 节）。

**组织 ACL**（A-3）：ACL 空间的写入与 `org.acl.grant|revoke|ls` 只认 owner 自己的终端和 owner 显式授权的 agent。user-proxy 不再是单独的调用方：它和普通 agent 一样，未授权时写入得到 `ORG_ACL_WRITE_DENIED`，管理授权得到 `ORG_ACL_GRANT_FORBIDDEN`。错误码不变。

**新旧版本混跑**：同一 owner 的旧版本机器仍期待接收机上有 user-proxy；把同一 owner 的机器一起升级。
