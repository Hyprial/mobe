# GUI 接线 WIP（2026-12-09）

本目录供 owner 核对 GUI 重构与前后端接线的现状、任务和推进方式。四篇文档分别回答：

1. [现在是什么情况](01-current-state.md)：前端、后端方法面、接线、测试。
2. [我们的任务是什么](02-task-list.md)：按 W1–W4、契约跟随、测试与验收拆出的清单。
3. [怎么提前开始](03-options.md)：三个可选推进方式和取舍。
4. [开工文档](04-kickoff.md)：owner 决定后的范围、8–10 个 dev PR、2 个待 Allen 定 base/归属的项、Kanban 卡和验收。

## 一句话结论

- 新 GUI 的代码已在 P1/P2/P3 三条分支上基本完成，但 **P3 #532 已合入 intg，P1/P2 还没有 PR**；`intg/gui-rework` 已合 F/C/P4/P5/P3，`dev` 仍是旧 GUI。
- 本线所有 PR 以 `dev` 为目标：当前 8–10 个独立 dev PR。GUI03（feed locator）和 GUI04b（declared-only 实跑）在 dev 上没有页面/测试，需 Allen 定 base/归属；GUI08/GUI09 不在 Allen 清单里，已移除。
- 后端方法面：`dev` 有 187 个 MethodSpec（127 HTTP），`intg` 有 221 个（160 HTTP）。多出的 33 个是 **declared-only**：MethodSpec、OpenAPI、generated client、Contract Mock 例子齐全，但 daemon 没有 handler，真实调用按 `METHOD_NOT_FOUND / DECLARED_ONLY` 拒绝。
- 接线：把 P1/P2/P3/intg 合起来看，**127/160 个 HTTP 方法已有 GUI 调用方**；33 个未接里只有 **5 个是真实缺口**（`agent.model.*` 3 个、`doctor.model-catalog`、`identity.users.add`），其余 28 个是已删除界面或结构原语。
- 测试：`intg` 基线 typecheck/module boundaries/build PASS；host conformance 72/72 PASS；GUI unit 2948 PASS / 16 FAIL（15 条是 macOS 上的 CI cache/gate 文件差异，1 条是 `agent.start` 新错误码缺文案）；acceptance 27/31 PASS。真实登录、Magpie/provider 联调仍是 UNKNOWN。

## 基线

| 对象 | 版本 |
|---|---|
| `dev` | `421bf6c28` |
| `intg/gui-rework` | `1246bbfe2`（#532 合并后） |
| P1 对话 | `83a698a39b`，无 PR |
| P2 Agent | `8a8899e2e`，无 PR |
| P3 组织/通讯录 | #532 已合 `intg/gui-rework` |
| 设计计划 | #272 `rework-plan.md`，OPEN，base `dev` |

## 不在本 WIP 范围

新 GUI 的视图、样式、原型、P1–P3 的实现本身；declared-only 方法的 daemon 实现；BetterAuth issuer 的部署。边界见 [02-task-list.md](02-task-list.md)。
