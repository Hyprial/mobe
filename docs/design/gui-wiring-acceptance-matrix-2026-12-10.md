# GUI 接线验收矩阵（dev）

本文是 ACC-1..6 的可执行入口说明；脚本只调度现有 `gui/tests/acceptance/*.acceptance.mjs`，不复制浏览器、daemon 或 Contract Mock 逻辑。

## 矩阵

| ID | 流程 | dev 状态 | 命令/依赖 |
|---|---|---|---|
| ACC-1 | 登录/登出/重登 | **BLOCKED** | 真实 OIDC/BetterAuth 服务；dev 没有隔离自动化登录验收 |
| ACC-2 | 组织创建/邀请/加入/成员/文件 | RUNNABLE | `org-create` + `org-surfaces` |
| ACC-3 | Agent 创建/丢响应恢复 | RUNNABLE | `agent-create-loss` |
| ACC-4 | 1:1 会话与群聊 | RUNNABLE | `chat-daemon` + `group-daemon-flow` |
| ACC-5 | 设备/provider Key/平台接入 | RUNNABLE | `settings` + `lark-unbind`；provider 真实 Magpie 联调单独 BLOCKED |
| ACC-6 | 全部 33 项 declared-only 能力 | **BLOCKED** | 动态和通知可运行 ACC-6-feed。GUI15 负责其余 20 项。 |
| ACC-6-feed | 动态 10 项、通知 3 项 | RUNNABLE | `feed/feed-unavailable.acceptance.mjs`。逐项结果见 [GUI14 实测](../notes/gui14-feed-notifications-2026-12-11.md)。 |

动态与通知已随共享 GUI 合入 dev。组织恢复的验收另由组织线跟踪。

## 用法

```bash
npm --prefix gui run build
uv run --no-project --python 3.12 python scripts/verify/gui_wiring_acceptance.py --list
uv run --no-project --python 3.12 python scripts/verify/gui_wiring_acceptance.py --run ACC-6-feed
uv run --no-project --python 3.12 python scripts/verify/gui_wiring_acceptance.py --all --timeout 1800 --evidence /tmp/gui-wiring-acceptance.json
```

- `--list` 只打印矩阵；`--run`/`--all` 互斥，串行运行现有 acceptance，`MOBE_ACCEPTANCE_DRIVERS=daemon`；`--timeout` 是每条命令的超时。
- `--all` 会跑全部流程及已可执行的子项：runnable 执行，BLOCKED 记录为 BLOCKED；退出码 0 只有全部 PASS，任一 BLOCKED 返回 2，任一 FAIL 返回 1。
- 未构建 `gui/dist` 时，可运行项返回 BLOCKED 并提示 `npm --prefix gui run build`，不是 PASS。
- 结果为 PASS/FAIL/BLOCKED；不做自动重试，不用 mock 冒充真实 daemon。
