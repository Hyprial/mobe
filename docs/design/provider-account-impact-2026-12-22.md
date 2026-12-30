# 停用或删除模型账号前，先列出会受影响的 Agent

当前状态：负责人 2026-12-22 批准，部分实现。#1885 已增加预览、写入复核、写后核对和命令。#1886 已接入 GUI 影响清单和带版本确认，真实安装包验收待完成。

处理 [Agent 配置蓝图](user-journey/agent-config/blueprint.md)的 AC-G10、AC-G15，父议题 #1468。

## 现在的问题

- daemon 已有 `user.provider.setEnabled`，只有 GUI 能用，命令行没有启用和停用。
- 停用或删除之前，GUI 和命令行都不能告诉用户哪些 Agent 在用它。
- 网关只支持停用整个服务商或单把 Key，而且只有核对过的 Magpie 版本才声明这项能力。单个订阅账号不能停用，只能退出登录。
- Agent 保存的是模型 ID，没有保存用哪把 Key。所以不能断言「这个 Agent 用的就是这把 Key」。

## 新增一个只读方法

`user.provider.impact` 只读，只接受本机调用方。

```text
请求 {action: "disable" | "logout", provider, scope: "provider" | "key" | "account", keyId?, accountId?}
结果 {provider, scope, keyId?, accountId?, action, change: "none" | "write", refusal?,
      lastEnabled: "yes" | "no" | "unknown", impactVersion,
      affected: [{agentId, member, model, main}],
      possible: [{agentId, member, model, main, reason}], complete}
```

`disable` 只接受 `provider` 与 `key`，`logout` 只接受 `key` 与 `account`，与原写方法相同。目标不存在时返回 `TARGET_NOT_FOUND`。
只有要停用的目标自己已经关闭时，`change` 才是 `none`，两个清单都为空。删除一把已停用的 Key 仍是真实的写入。
`lastEnabled` 说明目标是不是这个服务商最后一个启用的 Key 或账号。`refusal` 只写事先能确定的拒绝，例如受管账号或网关版本不支持。
有 `refusal` 时不提交写入。没有 `refusal` 不代表一定成功，最后一把在用的 Key 等情况仍由网关在写入时决定。

### 哪些算会失去模型

| Agent 保存的选择 | 停用整个服务商 | 停用或删除一把 Key、退出一个账号 |
| --- | --- | --- |
| 这个服务商的模型，现在可选 | `affected` | `possible`，`credential-changed` |
| 路由组，或备用链会用到这个服务商的模型 | `possible`，`routing` | `possible`，`routing` |
| 其他服务商，但用同一个登录账号 | 不列出 | 退出账号时为 `possible`，`shared-login` |
| 现在已经不可选、目录里找不到、配置未完成，或旧式连接 | `possible`，`already-unavailable` 或 `unknown` | 同左 |

- 只有停用整个服务商能确定目录里的入口会消失。剩下几把 Key 不能证明模型还能不能用，所以按 Key 或账号改动时都只说「可能」。
  `lastEnabled` 为 `yes` 时，说明里要写出来。
- 模型属于哪个服务商，只看网关目录里的 `provider` 字段，不从模型 ID 的前缀猜。
- 目录或绑定没有读全，或判断不了哪些服务商共用同一登录时，`complete` 为假，界面写「可能还有其他 Agent」。
- 只列当前 home、当前用户的 Agent 中保存过模型选择的成员。其他 home 和直接使用网关的程序也可能受影响，界面要写明。
- 结果不含 Key、令牌或网关原始回应。
- 只连接已经在运行、已有管理授权的 Magpie。不注册、不启动，也不创建或修复管理密钥。做不到就返回
  `SERVICE_UNAVAILABLE`，不能当作「没有影响」。账本读不出时沿用 `PROVIDER_STORE_UNAVAILABLE`。

### 怎样保证用户同意的就是执行的

`impactVersion` 是一份摘要，内容包括操作、准确目标、目标当前对应的登录账号、服务商能看到的配置和 Key 开关、
`change`、`refusal`、`lastEnabled`、两个清单和 `complete`。清单为空时也有。daemon 不保存它，没有时效记录。

`user.provider.logout` 和停用时的 `user.provider.setEnabled` 增加可选的 `impactVersion`。启用时带上它会被拒绝为参数错误。
带上时，daemon 在写入前重算，不一致就返回 `PREVIEW_STALE`，不写入。重算、比较、写入和确认都在同一个管理会话、
同一把账号写锁里完成，目标只解析一次。不带时请求和结果都不变，已有客户端和脚本不受影响。
旧 daemon 不认识这个字段时会报错，客户端不能去掉它再重发。

只比较 Agent 名单不够：名单可能是空的，同一个 Agent 可能新增成员，「可能」可能变成「确定」。
核对放在 daemon，GUI 和命令行就不用各写一份。网关不受本机的锁约束，其他程序仍可能在核对与写入之间改动，
这一点无法消除，文档和说明里要写明。服务商被删除后，又用同样的名字和配置重建，网关没有提供能区分两者的标识，也看不出来。
`complete` 为假时仍可执行，但说明里要单独讲清「还有查不到的部分」，用户明确同意后才执行。

### 写入之后

带 `impactVersion` 的写入成功后，daemon 重新读取一次可选模型，结果里返回下面两者之一：

- `unavailable: [{agentId, member, model, main}]`：写入前确实可选、写入后确实不可选的选择。写入前就不可选的不算。
- `impactAfter: "unknown"`：再读失败，或目录没有读全。这时不返回空清单，免得被当成「没有影响」。

它不能证明上游能否正常回答，也不表示 Agent 当时正在使用。写入本身无法确认才报 `SUBMIT_OUTCOME_UNKNOWN`，不自动重试。

## 命令

```text
mobe provider disable PROVIDER (--provider-wide | --key-id ID) (--dry-run | --impact-version V --yes) --json
mobe provider enable  PROVIDER (--provider-wide | --key-id ID) --yes --json
mobe provider logout  PROVIDER (--key-id ID | --account-id ID) (--dry-run | [--impact-version V] --yes) --json
```

1. 范围必须写明，不设默认。只写服务商名字时拒绝，避免本想停一把 Key 却停了整个服务商。
2. 在终端里可以省略 `--dry-run` 和 `--yes`，命令先显示清单再问，并自动带上刚显示的版本。停用和退出在非交互时必须二选一。启用没有预览，只询问或带 `--yes`。
3. `disable` 是新命令，非交互执行必须带版本。`logout --yes` 不带版本的旧用法保留，不先读影响，离线时的行为也不变。
4. 对单个订阅账号执行停用时，说明网关不支持，可以改为退出登录。不能擅自扩大成停用整个服务商。

公开 skill 停用或退出前固定先 `--dry-run`，在对话里分开说明「会失去模型」和「可能受影响」，用户同意后带版本执行。
返回 `PREVIEW_STALE` 时重新说明，再问一次。启用没有影响清单，但也先说明并征得同意。
清单里有主 Agent 时要特别说明：mobe 自己可能无法继续回答，需要用户在 GUI 或命令行里给它换模型。

## GUI

停用和删除前显示同一份清单，数据只来自 `user.provider.impact`，写入时带回显示过的版本。GUI 接入时沿用 [#1872 的启动许可规则](magpie-service-consent.md)。影响预览仍只使用已有的管理授权。

## 不在范围内

- 单个订阅账号的停用，和「这个账号现在能不能列出模型」（AC-G9）：网关没有可核对的依据，记为 BLOCKED，不用服务商整体可用来代替。
- 自动给受影响的 Agent 换模型。
- 在 GUI 里移除整个服务商（`user.provider.update` 的 `remove`）。它也会带走全部 Key，需要另列一项，这份设计不声称已覆盖。

## 验收

- 隔离 home、真实 daemon 和独立网关：两个 Agent 用同一服务商，分别停用整个服务商、两把 Key 中的一把、最后一把，以及已经停用的。
- 路由组、备用链、共用登录、免 Key 的服务商、已下架的模型、目录不完整、网关离线，各自显示正确，没有一种被说成「没有影响」。
- 预览之后，空清单变为非空、同一 Agent 新增成员、「可能」变「确定」、最后一个启用项发生变化、`complete` 变假、
  服务商重建后配置或登录账号不同，  带版本的写入都被拒绝，网关没有收到写入。
- 网关在线但没有管理授权时，读取影响不写任何文件，也不启动服务。
- 主 Agent 在清单里被标出。按后续[配对通道裁定](paired-app-channel-2026-12-24.md)，已验证且协商页面方法的配对设备沿用页面权限；普通组织对端和未授权来源被拒绝。用户取消时没有写入。
- 写入成功、写入后回应丢失、写入成功但再读失败或只读到一部分，结果分开报告。写入前就不可选的模型不出现在 `unavailable`。不带版本的旧请求行为不变。
- Linux 与 macOS 之外的平台、真实服务商账号，未测前记 UNKNOWN。

## 交付

先做 daemon 方法和命令，GUI 另开一个 PR。实现 PR 同步更新请求契约、示例与生成物、`contract/identity/provider-key-methods.md`、
`contract/cli/surface.json`、`docs/reference/cli-command-inventory.json`、公开 skill 和蓝图。
`setEnabled` 现在请求和结果共用一份格式，需要拆开；两个写方法都要声明 `PREVIEW_STALE`。
