# 当前组织只留一份记录

当前状态：未实现

设计 #2240，承接 #1056。计划在 0.5.7 之后实现。代码现状以 dev `db2756a20d` 为准，来自阅读代码，没有重新实测。

## 1. 问题

页面里选中的组织只存在内存里，刷新就丢。重新打开时先用 daemon 记录的当前组织（`mobe org use` 写入的 `state/org/current.json`），没有记录就取列表第一行。用户会落到自己没选过的组织。

## 2. 用户看到什么

1. 在页面切换组织，或在页面创建、加入组织成功后，停在该组织。刷新、重开、换浏览器都保持。
2. 还没有记录时，只有一个非个人组织就用它，否则请用户选择。不取列表第一行。
3. 记住的组织已不可访问时，写明是哪个组织、为什么不能用，请用户重新选择，不自动换成别的组织。

## 3. 只用 daemon 的一份记录

页面和命令行读写同一条记录，浏览器不另存。

- 页面切换时调用 `org.use`，成功后才算记住。失败时页面仍可查看所选组织，并提示这次选择没有保存。
- 创建或加入成功后由页面调用 `org.use`。命令行的 `org create`、`org join` 不改记录，和现在一样。
- 已打开的页面保持自己的选择。命令行或另一个窗口改了记录，本页刷新后才跟上，不在用户操作中途换组织。
- 记录指向的组织不可用时，daemon 不再自动清除记录。组织恢复后选择仍然有效。用户在页面主动退出或删除该组织后，由页面清除记录。

## 4. 谁会受影响

不写组织时，只有四个命令会用到当前组织：

| 命令 | 读或写 | 改动后 |
|---|---|---|
| `mobe org work ls`、`mobe org work show` | 读 | 仍用当前组织，并说明用了哪个 |
| `mobe workflow overview show` | 读 | 同上 |
| `mobe workflow overview publish <space>` | 写 | 必须写 `--org` |

邀请、成员、权限、改名本来就必须写明组织，不受影响。

**Agent 按用户本人处理。** 依据是[本机 Agent 以用户身份行事](../reference/decisions.md#d-agent-acts-as-user)，mobe 启动的 Agent 和用户自己在终端里开的 Agent 都一样，不为它们另加限制。因此 Agent 不写组织时会用当前组织，运行 `org use` 会改变页面下次打开时的组织。这两种情况用户都看得见，也能改回来。会把内容发到别处的只有 `overview publish`，由第 5 节的规则处理。

内置的 `mobe-agent` skill 和公开的 `skills/mobe` 写明：Agent 总是写 `--org`，不运行 `mobe org use`。以后真有用户遇到页面被 Agent 切走，再考虑加限制。

**说明用了哪个组织。** 三个读命令在 stderr 写一行 `Using organization <名称> (<组织 ID>)`。加 `--json` 时改为在结果中增加 `organization: {org, spaceId, name}`，没有名称时 `name` 为 `null`，原有字段不变。

## 5. `overview publish` 必须写 `--org`

现在不写 `--org` 时，会把当前组织的工作文档摘要发布到指定空间。页面切换组织后，同一条命令可能把另一个组织的内容发出去。因此对所有调用者都要求写明，只有一个组织时也不例外。

不写 `--org` 的现有脚本会失败，在读取和写入任何内容之前以退出码 1 结束，错误码 `INVALID_ARGUMENT`：

```text
workflow overview publish requires --org: name the organization whose work documents go into the page. Run `mobe org list` to see your organizations.
```

仓库内没有自动运行它的脚本。写了用法但没带 `--org` 的有两处，与实现同一 PR 修改：`src/mobe/skills/mobe-ops/SKILL.md` 的总览页条目，和 `overview_page.html` 的空页面提示。变更记录写明旧脚本要加 `--org`。

## 6. 契约改动

| 位置 | 改动 |
|---|---|
| `org.use` | 开放给本机页面的 HTTP 请求。手机按[已配对的 app 等同用户本人](../reference/decisions.md#d-paired-app-is-user)处理，该决定实现前不开放 |
| `org.resolve` | 结果增加 `name`；不再写本机状态 |
| `org.list` | 每行增加 `personal`；顶层增加 `unavailableCurrent`，给出记住但不可用的组织及原因 |
| 记录不可用且未写组织 | 不再改用唯一可用的组织，返回 `ORG_REQUIRED` 并说明原因。写明组织的请求照常执行 |

`personal` 只在空间元数据 `accountDefault` 为真、且用户是所有者时为 `true`。别人的个人组织对受邀成员不算个人组织。旧组织没有这项记录时为 `null`，页面不猜，请用户选择。

`current.json` 的格式不变，降级后旧版仍能读取。实现时同步 `contract/org-network/membership.md` 和命令行清单。

## 7. 验收

- 页面切换组织后刷新、重开、换浏览器，侧栏、页头和成员列表都停在所选组织，`mobe org list` 标出同一个。
- 首次打开且有多个非个人组织时，要求用户选择。加入组织后停在该组织，刷新不变。
- 记住的组织被移除后，页面写明原因并请用户选择，不进入别的组织。
- 两个 skill 都写明 Agent 总写 `--org`、不运行 `mobe org use`，示例命令都带 `--org`。
- `overview publish` 不写 `--org` 时失败，空间内容不变。
- 三个读命令的 stderr 和 `--json` 结果都写明所用组织。

页面部分等 #2558 合入后再改，两者涉及同一处组织加入流程。
