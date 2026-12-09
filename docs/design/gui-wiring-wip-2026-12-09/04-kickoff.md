# 开工文档：GUI 接线（owner 决定后）

依据：Allen 在 PR #536 的评论（2026-12-09，t1rd 代记）。本文是开工口径；与 `02-task-list.md` 冲突时以本文为准。

## 1. Owner 决定

1. **WIR-1 `identity.users.add`：要做入口。** 由 GUI 重构线在 P3 #532 合入 intg 后实现，文件在 `features/account/impl/contacts/*`。
2. **TST-5 GUI 单元测试：进 CI。** 先清理现有红例（Linux 基线 4 条：`agents-declared-errors` 1、`playwright-cache` 3；macOS 另有多条 `dpkg` 差异），再接入 gate。
3. **WIR-4 legacy 方法：删除。** 属契约变更，PR 同步 `contract/` 并写 Contract-Impact。

并行边界：

- **jjkysy 现在可做**：TST-1/2/4 验收测试修复、ACC 验收矩阵脚本、wheel 冒烟、WIR-4 legacy 去向审计与删除、declared-only 页面核对、TST-5 GUI unit 进 CI。
- **留在 GUI 重构线**：`agent.start` 错误文案与 Agent 模型绑定（P2）、组织邀请与通讯录含 WIR-1（P3）、对话端口（P1）、dev→intg 同步。
- **合并顺序**：P3 #532 已合 intg → dev→intg 同步（Allen 实测 9 处冲突，不是 3 处）→ 重构 P1/P2 开 PR。jjkysy 的 dev-based 改动独立 PR，不互等。

## 2. 我们的范围

做：

- 让 GUI 单元测试和验收测试反映当前契约，能进 CI；
- 补 ACC 验收矩阵、declared-only 负向验收、wheel 冒烟；
- 审计并删除 owner 批准的 legacy 方法；
- 在 P1–P3 合入后跑真 daemon 主流程，留下 PASS/FAIL/BLOCKED 证据。

不做：

- P1/P2/P3 的视图、样式、原型；
- `agent.start` 文案、模型绑定、`identity.users.add` 视图（GUI 重构线）；
- dev→intg 同步（GUI 重构线）；
- 33 个 declared-only 方法的 daemon 实现；
- BetterAuth issuer 部署。

## 3. PR 计划

合计 **9 张 Kanban 卡、预计 12–15 个 PR**。每个 PR 独立可验收；不把多个 flow 塞进一个“大验收 PR”。

| PR | 卡 | base | 内容 | 主要文件 | 验收 |
|---|---|---|---|---|---|
| `test/gui-playwright-cache-current-ci` | GUI01 | `dev` | TST-1：`playwright-cache` 跟随当前 `gate.yml`，去掉 `gate-gui.yml`/`dpkg` 的旧假设 | `gui/tests/playwright-cache.test.mjs` | macOS 本机 0 失败或显式 skip；Linux CI 0；不再引用 `gate-gui.yml` |
| `test/gui-contract-drift` | GUI01 | `dev` | 契约计数从 OpenAPI 读取；修 `contract-mock/serve` 的旧 `src/mobe/shell/impl/gui` 路径 | `gui/tests/features/settings/contract-gap.test.ts`、`gui/tests/contract-mock/serve.test.ts` | 两条测试在 dev 绿；计数不再硬编码 126/174 |
| `test/gui-acceptance-stable-uid` | GUI02 | `dev` | TST-2：1:1 acceptance 不再用 `from=user:<短名>` | `gui/tests/acceptance/chat/chat-daemon.acceptance.mjs`、support | 1:1 chat happy path 真 daemon PASS；发送/回复/历史/已读有证据 |
| `test/gui-acceptance-feed-shell` | GUI03 | `intg` | TST-4：新 shell 的返回按钮 locator；feed/通知双尺寸 | `gui/tests/acceptance/feed/feed-mock.acceptance.mjs`、support | Contract Mock feed/通知 1440/390 PASS |
| `test/gui-acceptance-matrix` | GUI04 | `intg` | ACC 矩阵脚本/文档，复用现有 acceptance；输出 PASS/FAIL/BLOCKED | `gui/tests/acceptance/`、`docs/evidence/` | 一条命令输出 ACC-1..6 矩阵；未测项显式 BLOCKED |
| `test/gui-declared-only-unavailable` | GUI04 | `intg` | 33 个 declared-only 的负向验收：真实 daemon 不可用，Contract Mock 可用 | `gui/tests/acceptance/`、`gui/tests/contract-mock/` | 页面不伪造成功；catalog 拒绝在派发前；证据写回 |
| `test/gui-acceptance-org-restore` | GUI08 | `intg` | TST-3：orgfs minimal 后 restore 一次调用与新文案 | `gui/tests/acceptance/org/org-*.acceptance.mjs` | 真实 daemon folder restore PASS；或明确由 P3 负责人处理 |
| `feat/gui-wheel-smoke` | GUI05 | `dev` | 构建 wheel，干净 venv 安装，启动 `mobe gui`，接真实 daemon | `scripts/verify/`、测试 | 安装成功；`mobe gui --json` 启动；ready/stop 无残留 |
| `docs/daemon-request-legacy-disposition` | GUI06 | `dev` | WIR-4 审计：28 个未接方法逐一列调用方、处置、owner | `docs/design/`、`contract/daemon-request/README.md` | disposition 表获批；删除清单明确 |
| `refactor/daemon-request-retire-<family>` | GUI06 | `dev` | WIR-4 删除：只删获批 family；契约、CLI、测试、生成物同步 | `contract/`、`src/mobe/...`、`tests/` | 方法从 OpenAPI/catalog 消失；Contract-Impact 写明；gate 绿 |
| `ci/gui-unit` | GUI07 | `dev` | TST-5：`gate.yml` 增加 GUI unit job（Node 24、npm ci、build、vitest） | `.github/workflows/gate.yml`、可能的缓存脚本 | GUI unit job 绿且进入必需检查；缓存稳定 |
| `docs/gui-main-flow-evidence` | GUI09 | `intg` | P1–P3 合入后，登录/组织/Agent/会话四条主流程的真 daemon 证据 | `docs/evidence/` | 每条 PASS/FAIL/BLOCKED；不用 Contract Mock 代替 |

### 3.1 为什么有些 PR 以 `intg` 为 base

`feed` 验收、ACC 矩阵、declared-only 负向验收、org restore 这些测试文件只存在于新 GUI（intg/P5/P3），`dev` 上没有。它们只改 `gui/tests` 和 `docs/evidence`，不碰 P1–P3 的视图，不会与重构线冲突。等 intg 同步 dev 后再 rebase。**如果 owner 要求全部以 dev 为 base，这几项只能等 intg 合入 dev 后再做。**

### 3.2 依赖

- GUI01 → GUI07（CI 需要绿基线）
- GUI02、GUI03 → GUI07
- GUI03 → GUI04（declared-only 负向验收需要新 shell）
- GUI02、GUI03、GUI04 → GUI09（主流程证据）
- GUI06 审计 → GUI06 删除 PR
- GUI07 还需要 GUI 重构线完成 `agent.start` 10 个错误码文案（P2）
- GUI04 的登录/provider 项依赖真实 auth/Magpie，不可用则 BLOCKED

## 4. Kanban 卡与 UUID

项目：`gui-wiring`。查看命令：

```bash
source /Users/yaosh/.hyprial/apps/kanban/env.sh
export TASKRC="$KANBAN_STAGE_RC" TASKDATA="$KANBAN_DATA_DIR"
"$KANBAN_TASK_BIN" rc.context= rc.hooks=off project:gui-wiring export
```

| 卡 | UUID | 阶段 | 依赖 |
|---|---|---|---|
| GUI01 验收基线 | `424a0e2c-8cac-452c-8960-f749f0456fe9` | todo | — |
| GUI02 1:1 会话 | `604d3f43-358c-49df-a012-80c1e0b38e9b` | todo | — |
| GUI03 feed/通知 | `7a03db7f-0304-492f-b7ec-88f0cd9a551d` | todo | — |
| GUI04 ACC/declared-only | `c21ccbde-b96b-416f-87b9-b03478457956` | todo | GUI03 |
| GUI05 wheel 冒烟 | `8c9f42b5-8ee3-4803-b0c2-86d59e11bce4` | todo | — |
| GUI06 legacy 方法 | `f0e59e6d-9891-4e41-84cd-f09c0379a42f` | todo | — |
| GUI07 GUI unit CI | `4d98e84a-cc8a-4124-b1c2-c9e5f6bf4c04` | todo | GUI01、GUI02、GUI03 |
| GUI08 org restore | `935a2532-5f5d-4464-bc13-8ce125dddf09` | todo | — |
| GUI09 主流程证据 | `975492fd-d75d-4914-a2aa-cec8ec0097c4` | todo | GUI02、GUI03、GUI04 |

## 5. 执行顺序

**今天可开工（dev-based）**

1. GUI01 的 `playwright-cache` 与契约漂移测试；先让 dev GUI unit 稳定。
2. GUI02 stable UID acceptance。
3. GUI05 wheel 冒烟。
4. GUI06 审计表（不动代码）。
5. GUI07 的 CI job 设计，等 GUI01/02/03 和 `agent.start` 文案清零后落 PR。

**intg 稳定后（intg-based）**

6. GUI03 feed/通知 locator。
7. GUI04 ACC 矩阵 + declared-only 负向验收。
8. GUI08 org restore（或交 P3 负责人）。
9. GUI09 主流程证据。

**P1–P3 合入后**

10. 重跑 GUI07、GUI09；把主流程证据写进 PR。

## 6. 验收纪律

- 每条验收写命令、提交、环境、结果；PASS/FAIL/BLOCKED 三态。
- 不用 skip 冒充结论；macOS 本机差异与 CI 结果分开记。
- Contract Mock 与真实 daemon 双入口；真实 daemon 的成功、拒绝、恢复都要有。
- 卡片在开工、送审、换 head、CI 终态、合入时更新；注记格式：`<角色> PASS/FAIL <完整40位head> <证据链接>`。
- 删除 legacy 方法前先有 disposition 和 owner 批准；不自行扩大删除范围。

## 7. 已知风险

- P3 #532 已合 intg；P1/P2 未合；intg 同步 dev 有 9 处冲突；我们的 intg-based PR 要 rebase。
- `agent.start` 文案在 GUI 重构线，GUI07 依赖它。
- 登录（真实 auth）与 provider（Magpie）可能 BLOCKED；不阻塞其他验收。
- GUI unit 进 CI 可能暴露更多存量失败，按 PR 逐个修，不把 CI job 做成 continue-on-error。
