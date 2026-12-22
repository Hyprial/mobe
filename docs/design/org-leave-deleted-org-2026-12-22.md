# 已删除组织的 org.leave：先预览，确认后才清理

当前状态：未实现

2026-12-22 · 父议题 #1889，设计 #1890，实现 #1891 · [决策](../reference/decisions.md#d-org-leave-deleted-preview) · KP-219

## 现状（dev `33f86940d`）

`prepare_leave` 在检查 `confirmed` 之前调用 `depart_deleted_org`。后者一旦看到组织的 `deleted` 标记或已关闭的 tailnet，就立即写入 `leftOrgs` 并执行 `tailnet-forget`。所以一次预览就完成了清理，返回 `phase: complete`，没有 `operationId`。

命令行和网页都要求预览带 `operationId`，因此清理之后还会报错。收到删除标记后，`mobe org leave` 又选不中该组织，因为 `org.resolve` 只接受 `active` 的组织。

## 决定

1. `org.leave` 的预览不产生组织或网络上的副作用，对已删除的组织也一样。它只写本机的确认记录，与普通离开相同。
2. 清理只在确认之后执行，并且必须带上预览返回的 `operationId` 和 `deviceIds`。
3. `mobe org leave` 接受已删除组织的完整 UUID 或 `group-<UUID>`，规则与 `mobe org delete` 续作（#1783）相同。

## 请求流程

| 步骤 | 行为 |
|---|---|
| 预览 | 检查权限和拒绝条件，写入现有的 `state/org/member-leave` 记录，返回 `phase: pending-confirmation` |
| 再次预览 | 状态未变时返回同一个 `operationId` |
| 确认 | 重新读取状态。与预览一致才清理，否则返回 `REMOVAL_CONFIRMATION_STALE` |
| 完成 | 返回 `phase: complete`、`reason: org-deleted`，与现在相同 |

预览的字段都在现有结果 schema 中，不加新字段、参数或错误码：

| 字段 | 值 |
|---|---|
| `operationId` | 新生成 |
| `deviceIds` | `[]`，因为不会撤销任何设备 |
| `tailnetId` | 组织自己的 tailnet；子组织为继承的 tailnet |
| `authorityDeviceId` | 本机仍有 tailnet 记录时返回，否则省略 |
| `tailnetUnchanged` | 与普通离开的规则相同 |
| `reason` | `org-deleted` |

以下规则不变：

- tailnet 未关闭时，授权设备仍被拒绝（`LAST_AUTHORITY_REFUSED`），并且现在预览阶段就会拒绝。
- 已删除的组织允许所有者离开。普通离开中「所有者不能离开」的检查不适用。
- 不向所有者发送离开请求。

普通离开的预览之后组织才被删除，旧的确认会失效，用户需要重新预览。预览记录因此要保存「是否按已删除处理」，并在确认时比较。

### 中断后继续

现在先写 `leftOrgs`，再执行 `tailnet-forget`。如果在两步之间中断，组织已算作离开，无法再选中，tailnet 会留在本机。实现时改为先 `tailnet-forget`，再写 `leftOrgs`，最后把记录标为完成。同一确认可以重复执行。

### 清理 tailnet 失败

现在失败只记日志，仍返回完成。改为：

- 不写 `leftOrgs`，也不标为完成，返回 tailnet 层现有的错误码，与普通离开相同。用户重新运行同一命令即可继续。
- tailnet 本来就不存在时算成功。
- 「不存在」要用未过滤的 `membership-status` 判断。sidecar 未运行和 tailnet 不存在都可能返回 `MEMBERSHIP_NOT_INITIALIZED`，不能只凭这个错误码当作成功。

## 客户端

- **命令行**：复用 #1783 的选择规则。未知 UUID、未建完的组织和已离开的组织仍被拒绝，并保留原来的错误；用名称选择时提示改用 UUID。确认前说明会清理什么。在授权设备上还要说明：清理后，尚未同步的成员可能无法得知组织已删除。
- **网页**：预览已能处理 `pending-confirmation`。`authorityDeviceId` 改为可缺省。
- **提示**：`mobe org network --json` 和 `mobe doctor` 已提示运行 `mobe org leave group-<UUID>`。这条命令现在不可用，实现后即可使用，提示不用改。
- **旧客户端**：旧命令行选不中已删除的组织，不受影响。旧网页收到完整预览后可以正常确认；缺少 `authorityDeviceId` 时会报错，但不会清理。

直接调用 `org.leave` 并依赖「一次调用就完成」的程序需要改为两步。仓库内依赖这一点的只有测试。

## 不采用的方案

由命令行先询问，再接受现有的完成结果：改动小，但网页和其他客户端仍会在预览时清理。

## 验收

- 预览前后，`leftOrgs`、tailnet 和组织副本都不变。覆盖四种情况：有删除标记、只有 tailnet 关闭、子组织、本机已没有 tailnet。
- 确认时缺少 `operationId`、`operationId` 不符或状态已变，都被拒绝且不清理。
- 在每个写入点中断，用同一命令可以完成。
- `tailnet-forget` 失败时返回错误，`leftOrgs` 不变；重新运行同一命令后成功。sidecar 未运行也按失败处理。
- 命令行和网页走完预览、确认、完成；不加 `--yes` 且不是交互终端时不清理。
- `contract/tailcat-admission` 和 `contract/org-network` 写明两步流程，迁移指南恢复 `org leave` 步骤。
