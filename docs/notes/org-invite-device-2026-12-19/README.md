# 组织设备邀请验收决策（2026-12-19）

## 决策

当前没有正式在用的组织，且本轮产品目标不包含旧组织兼容。因此本线不实现旧组织的用户名成员迁移，也不把 legacy identity recovery 作为同账号第二台设备邀请的前置条件。

验收只针对新建组织中的规范身份链路。成员必须在入组时建立完整 UID、账号、设备和登录代次绑定。旧组织中的无 `uidRef` 成员只作为历史现场保留，不作为通过或失败依据。

## 现场判定

在旧测试组织复用同账号第二台设备时，权威端已经批准请求并生成回复，但第二台设备最终返回 `INVITE_INVALID`。这个结果说明旧组织状态与新设备邀请链路混在一起，不能证明新组织路径的产品结论。它也不能被当作 ACK 延迟。

因此验收顺序固定为：

1. 创建干净测试组织。
2. 让两台设备使用规范 UID 完成入组。
3. 验证同账号第二台设备的邀请、加入、重启后持久化和成员目录。
4. 验证不同账号之间的 Agent→真人私聊。
5. 只有新组织实机结果通过，才更新 issue、Project 和本机 Kanban 的验收状态。

## 范围约束

- 不为旧组织补迁移代码。
- 不把单机回环、CLI 合同测试或旧组织复现标为双机验收通过。
- 缺少当前构建、浏览器、登录账号或第二台设备时，状态保持 `BLOCKED`，并记录缺口。
- 旧组织现场不再作为本线的回归基准，避免把历史数据冲突误报为新功能状态。

## 当前实机结果

2026-12-19 在新建组织 `e2e-fresh-same-account-20261219` 上执行同账号第二台设备验收。邀请方 Mac `jjk` 创建组织并发出一次性验证邀请，Linux B2 以同账号 `jjk` 兑换。邀请请求已被权威端批准，双方目录中出现了第二台设备，说明邀请证明、请求审批和设备登记已经完成。

B2 的 `org join` 随后返回 `SERVICE_UNAVAILABLE`。B2 保留为 `role=owner`、`devices=1`、`state=partial`，日志持续出现 `orgfs.sync.failed`、`reason=no-holder-online` 和 `org.state.unreadable`、`detail=content-pending`。这不是旧组织身份迁移问题，也不是“ACK 慢”。它是已登记的 OrgFS 创建时 announce 丢失/无 holder 在线限制（已知问题 80a6e231）在新组织实机上的复现，且当前 CLI 在部分加入后把失败返回给用户，不能把这轮标为通过。

本轮决策是保留该失败证据，不用旧组织回退，也不补 legacy username→UID 迁移。后续若修复 80a6e231 或增加可恢复的 holder/announce 重试，必须在同一新组织验收中重新验证入组完成、重启后持久化、成员目录和 Agent→真人私聊，全部通过后才能更新 issue、Project 和 Kanban。

## 清理记录

- 已移除本轮废弃的迁移设计 worktree `/tmp/mobe-design-1308` 及分支 `design/legacy-member-identity-recovery`。
- 已移除仓库根目录误留的未跟踪 `.pi/` 临时目录。
- 未删除仍承载登录态、浏览器或其他任务未提交改动的 worktree。任何后续清理只针对确认无未提交内容且不再被任务引用的路径。

原邀请在同一 B2 home 上再次执行返回 `INVITE_CONSUMED`，不会从 partial 状态恢复；随后 `org list` 仍为 `state=partial`、`authorityDevice=false`、`devices=1`。因此本轮不是短暂 ACK 延迟，当前邀请消费后的 partial checkpoint 也没有可用的自动恢复入口。该结果与 80a6e231 的已知限制一致，暂不把它混入 legacy migration，也不伪造验收通过。

## 修复进展

2026-12-19 修复了 80a6e231 的发现路径。`OrgFsRuntime` 在 join 时保留 announce 与注入的 holder candidates，并对 actor liveliness 做一次有界查询，将在线 host 作为候选 holder。新增的回归用例让读者延迟订阅、明确错过创建 announce，再依靠 liveliness 完成 join。

验证结果：

```text
MOBE_ACTOR_BACKEND=reference-abi uv run pytest -q \
  tests/daemon/orgfs/mesh/replication/presence/test_presence.py
6 passed
```

该结果只证明隔离 OrgFS 焦点路径已恢复，不等同于新组织双机验收通过。原新组织现场仍需在包含修复的构建上重新执行入组、重启持久化、成员目录和 Agent→真人私聊，并在全部通过前保持 issue、Project 和 Kanban 为未完成。
