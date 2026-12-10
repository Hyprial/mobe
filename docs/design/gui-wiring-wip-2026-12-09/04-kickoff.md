# 开工文档：GUI 接线（owner 决定后）

依据：Allen 在 PR #536 的评论（2026-12-09，t1rd 代记）与 yaosh 的 9 步开发流程。本文是执行口径；与 `02-task-list.md` 冲突时以本文为准。

## 1. Owner 决定

1. **WIR-1 `identity.users.add`：要做入口。** 由 GUI 重构线在 P3 #532 合入 intg 后实现，文件在 `features/account/impl/contacts/*`。
2. **TST-5 GUI 单元测试：进 CI。** 先清理现有红例（Linux 基线 4 条：`agents-declared-errors` 1、`playwright-cache` 3；macOS 另有多条 `dpkg` 差异），再接入 gate。
3. **WIR-4 legacy 方法：删除。** 属契约变更，PR 同步 `contract/` 并写 Contract-Impact。

并行边界：

- **jjkysy 现在可做**：TST-1/2/4 验收测试修复、ACC 验收矩阵脚本、wheel 冒烟、WIR-4 legacy 去向审计与删除、declared-only 页面核对、TST-5 GUI unit 进 CI。
- **留在 GUI 重构线**：`agent.start` 错误文案与 Agent 模型绑定（P2）、组织邀请与通讯录含 WIR-1（P3）、对话端口（P1）、dev→intg 同步。
- **所有本线 PR 以 `dev` 为目标**，不新开 `intg` 基线的 PR。

开发流程（h2b-monitor 确认）：

1. Kanban 取卡；仓库侧在 WIP doc PR 留痕。
2. 从 `dev` 新 head 切 `<type>/<slug>`。
3. 推送后开 **Draft PR**（WIP 的权威标记是 Draft，不是标题）。
4. 正文按模板：`Submitted-by`、动机、改动、验证、未测、`Skill-Impact`、必要时 `Contract-Impact`。
5. Draft 推送后**立即**交 `cc-mobe-gui-review`（`agent:jjk:...:a.ssktujxifzhgpa2hs233oqlgga`）按完整 head 独立评审；**评审先于 CI**，不要等 CI 再送审。
6. 评审通过后才跑/要求 CI；CI 跟 SHA，红了继续修并重审。
7. 最终 head 评审通过 + 同 head CI 绿。
8. PR 留言“可以合并”，写范围、评审 SHA、CI、缺口、未测、合并 base。
9. **留言后把 Draft 转为 Ready**（`gh pr ready`）；不要留着 Draft 等合并。
10. owner/yaosh 批量手动合并；agent 不自合；合并后补 merge SHA、Kanban、WIP doc。槽位在 Ready + 留言 + 回填后即空出，不阻塞下一张。

## 2. 我们的范围

做：

- 让 GUI 单元测试和验收测试反映当前契约，能进 CI；
- 补 ACC 验收矩阵、wheel 冒烟；
- 审计并删除 owner 批准的 legacy 方法。

新 GUI 主流程证据（GUI09）不在 Allen 的清单里，本线当前不领；若 owner 后续交给本线，再在 intg→dev 后补。

不做：

- P1/P2/P3 的视图、样式、原型；
- `agent.start` 文案、模型绑定、`identity.users.add` 视图（GUI 重构线）；
- dev→intg 同步（GUI 重构线）；
- 33 个 declared-only 方法的 daemon 实现；
- BetterAuth issuer 部署。

## 3. 队列与槽位

严格按下面顺序推进；**最多 3 个在途 PR**（Draft / 评审 / 等 CI 合计）。一个槽位在 PR 达到 **Ready + 留言“可以合并” + Kanban 和本 WIP doc 回填** 后即可空出，不等 owner 点击合并；owner 会批量合并，合并 SHA 后补。禁止插队、禁止同时开超过 3 个。

| 槽位/顺序 | 卡 | PR | 当前状态 |
|---|---|---|---|
| SLOT 1 / #1 | GUI01a playwright-cache | #539 | **MERGED** `08a54011962ff1beeb45823ae2e45c47376b7b4b`（2026-12-09） |
| SLOT 2 / #2 | GUI02 stable UID | #542 | **MERGED** `af65fbff1cff81dd2e83809846e25c0d6804f657` |
| SLOT 3 / #3 | GUI05 wheel 冒烟 | #552 | **MERGED** `a995cddc1152255bf9706ed851dc509d51f45a27` |
| 队列 #4 | GUI06a legacy 审计 | #554 | **MERGED** `72ef75b824970faa6560898582cf40622a663a31` |
| 队列 #5 | GUI06b 删除 | #589 | **转 t2k2 执行**；10 个方法；本线不再开删除 PR |
| 队列 #6 | GUI01b contract drift | #579 | **MERGED** `7615e9ab31bd03ede30a2bc6caaa46771d7bcd4a` |
| 队列 #7 | GUI04a ACC harness | #580 | **MERGED** `7b9fcb908656c2617e0baa8db8403354db554b0d` |
| 队列 #7b | GUI03 TST-4 feed locator | #585 | **MERGED** `4f241cf88e51abb24c5c2ca53833cd68dbb98818` |
| 队列 #8 | GUI07 GUI unit CI | 待开 | #569 已合并；现在可复跑 GUI unit，清零后加 gate job |

不在队列：

- GUI08、GUI09：不在 Allen 清单，已移除。
- GUI04b 已随 #569 进入 dev，下一步直接做 dev 验收，不再等 base/归属。

## 4. PR 计划

当前可执行 **8–10 个独立 dev PR**。所有 PR 都从 `dev` 切，不把新 GUI 测试提前做成 intg PR。Allen 明确列给本线、但 `dev` 上无法干净执行的两项单独列出，等 Allen 定 base/归属。

### 4.1 现在可执行（dev）

| PR | 卡 | 内容 | 主要文件 | 验收 |
|---|---|---|---|---|
| #539 `test/gui-playwright-cache-current-ci` | GUI01a | playwright-cache 跟随当前 CI，删除已退场的 `gate-gui.yml` 静态契约 | `gui/tests/playwright-cache.test.mjs` | macOS 0 失败/显式 skip；CI 0；不再引用 `gate-gui.yml` |
| `test/gui-contract-drift` | GUI01b | contract-gap 计数从 OpenAPI 读取；修 `contract-mock/serve` 旧路径 | `gui/tests/features/settings/contract-gap.test.ts`、`gui/tests/contract-mock/serve.test.ts` | 两条测试在 dev 绿；计数不硬编码 |
| #542 `test/gui-acceptance-stable-uid` | GUI02 | stable UID 验收 + own-message 标签 | chat acceptance、support、`connected-chat.ts` | 1:1 chat 真 daemon PASS；group/mock 不回归 |
| `feat/gui-wheel-smoke` | GUI05 | 构建 wheel、干净安装、启动 `mobe gui`、接真 daemon | `scripts/verify/`、测试 | 安装/启动/停止 PASS |
| `docs/daemon-request-legacy-disposition` | GUI06a | 28 个未接方法逐一列调用方、处置、owner | `docs/design/`、contract README | disposition 表获批 |
| `refactor/daemon-request-retire-<family>` | GUI06b | 只删获批 family；契约、CLI、测试、生成物同步 | `contract/`、`src/mobe/`、`tests/` | 方法消失；Contract-Impact；gate 绿 |
| `ci/gui-unit` | GUI07 | `gate.yml` 增加 GUI unit job（Node 24、npm ci、build、vitest） | `.github/workflows/gate.yml` | GUI unit job 绿并进入必需检查 |
| `test/gui-acceptance-matrix` | GUI04a | ACC 矩阵脚本/文档；只写 dev 可承载的部分 | `gui/tests/acceptance/`、`docs/evidence/` | 一命令输出矩阵；未测显式 BLOCKED |

`GUI06b` 是 1–3 个 PR，取决于审计结果；不预先假设一个 family 一个 PR。其余为 1 个 PR。

### 4.2 Allen 明确列给本线，但 dev 上不能干净执行

| 卡 | 事实 | 需要 Allen 定 |
|---|---|---|
| GUI03 feed/通知 locator（TST-4） | `dev` 上没有 `gui/tests/acceptance/feed/`，也没有 `gui/src/features/feed/`；这两样只在 intg（P5 #507）。owner 2026-12-10 确认可做；#585 以 intg 为 base，test-only。 | **MERGED** `4f241cf88e51abb24c5c2ca53833cd68dbb98818`；TST-4 完成。 |
| GUI04b declared-only 实跑 | `dev` 已随 #569 合入新页面和验收；“声明层核对”与页面实跑现在都可以在 dev 做。 | 下一步在 dev 跑 ACC-6 / WIR-3，不再需要 intg base。 |

GUI03 已由 #585 完成；GUI04b 现在转为 dev 验收任务。

### 4.3 不属于本线/未分配

- **GUI08 org restore、GUI09 主流程证据**：不在 Allen 的 2026-12-09 清单里，是之前的推断，已从本计划移除；Kanban 卡已归档。
- **user cell GUI 页面**：`identity.users.add` + 通讯录入口按 Allen 的留言归 GUI 重构线 P3。**2026-12-10 纠正**：intg@`ef320aa` 已实现入口（`ContactsView`「新增本地用户」、`contact-users.ts` 的 add port），WIR-1 不再是缺口；等 intg→dev 后由本线验收。

### 4.4 TST-5 GUI unit CI 的真实阻塞

`dev@421bf6c28` 上除 `playwright-cache` 外，实测还有 4 条真实失败：

- `agents-declared-errors` 1 条：`agent.start` 新错误码缺文案（GUI 重构线 P2）。
- `contract-gap` / `contract-mock/serve`：已由 #579 修，dev 上通过。
- `dev-agent-journey` 1 条：mock start 现在接受无效组合；intg 已删除该测试（旧 Agent 页退役）。

**2026-12-10 实测**：dev@`44321f0cc` 全量 GUI unit 244 files，3086 passed / 2 failed（`agents-declared-errors` 12 个错误码缺文案、`dev-agent-journey` 非法 start）。intg 已加 start 文案并删除 journey 测试；所以 GUI07 真正阻塞是 intg→dev，不是再等 P2/dev-agent-journey 归属。合并后复跑清零，再改 `gate.yml` 加 job。

## 5. Stack 规则

- 当前这组任务**不需要 native stack**：各 PR 文件不互相依赖，可并行合。
- 只有后一个 PR 修改前一个 PR 新增/改动的文件时，才用 GitHub 原生 stack：底层从 `dev` 切，层 base 指向下一层分支；用 GitHub 网页 `Create stack` 链接（`gh 2.105.0` 没有 `--stack`）。
- 不在开发中途临时加层；stack 规划先写进本文件或 PR 正文。
- `intg/<line>` 是整条线的集成分支，不是我们的 PR base；本线不使用。

## 6. Kanban

项目 `gui-wiring`。卡按可演示结果拆，PR 按可独立验收拆；一张卡可关联多条 PR。

| 卡 | UUID | 当前状态 |
|---|---|---|
| GUI00 队列与槽位 | `e0a1f11a-e99e-456e-802e-ddbce9c278ee` | todo（队列规则卡） |
| GUI01 验收基线 | `424a0e2c-8cac-452c-8960-f749f0456fe9` | done |
| GUI02 1:1 会话 | `604d3f43-358c-49df-a012-80c1e0b38e9b` | done |
| GUI03 feed/通知 | `7a03db7f-0304-492f-b7ec-88f0cd9a551d` | done；#585 已合并 |
| GUI04 ACC/declared-only | `c21ccbde-b96b-416f-87b9-b03478457956` | doing；04a #580 已合并，04b 现在 dev 可做 |
| GUI05 wheel 冒烟 | `8c9f42b5-8ee3-4803-b0c2-86d59e11bce4` | done |
| GUI06 legacy 方法 | `f0e59e6d-9891-4e41-84cd-f09c0379a42f` | 审计完成；删除转 #589/t2k2，本线不再开 |
| GUI07 GUI unit CI | `4d98e84a-cc8a-4124-b1c2-c9e5f6bf4c04` | todo；#569 已合并，下一步复跑 |

## 7. 当前进度

| PR | 状态 | 按流程缺什么 |
|---|---|---|
| #539 | **MERGED** `08a54011962ff1beeb45823ae2e45c47376b7b4b` | 已回填 merge SHA；PR 留言/CI/评审均已记录 |
| #542 | **MERGED** `af65fbff1cff81dd2e83809846e25c0d6804f657` | 已回填 merge SHA |
| #552 | **MERGED** `a995cddc1152255bf9706ed851dc509d51f45a27` | 已回填 merge SHA |
| #554 | **MERGED** `72ef75b824970faa6560898582cf40622a663a31` | 审计记录；删除转 #589 |
| #579 | **MERGED** `7615e9ab31bd03ede30a2bc6caaa46771d7bcd4a` | 已回填 merge SHA |
| #580 | **MERGED** `7b9fcb908656c2617e0baa8db8403354db554b0d` | 04a 完成；04b 现在 dev 可做 |
| #585 | **MERGED** `4f241cf88e51abb24c5c2ca53833cd68dbb98818` | TST-4 完成，已随 #569 进 dev |
| #589 | OPEN，t2k2 | 外部删除线；本线不重复 |
| #536 | 本 WIP doc，Draft；static 过，pytest 部分 pending | 本文更新；owner review |

## 8. 完成定义

- 当前 8–10 个 dev PR 全部按流程合并；GUI unit CI 绿。
- GUI03/GUI04b 在 Allen 定 base/归属后有明确结论；不属于本线的 GUI08/GUI09 不进入本线完成定义。
- 安装 wheel 的 `mobe gui` 在真实 daemon 上跑通登录、组织、Agent、会话。
- 每个合并 PR 的 merge SHA、Kanban、WIP doc 已回填。


## 9. 下一批 PR / 验证（2026-12-10 盘点）

| 顺序 | 动作 | base | 前置 | 说明 |
|---|---|---|---|---|
| 1 | #580 ACC 04a | dev | 无 | **MERGED** `7b9fcb908656c2617e0baa8db8403354db554b0d` |
| 2 | TST-4 feed locator 修复 | `intg/gui-rework` | 无 | **MERGED** `4f241cf88e51abb24c5c2ca53833cd68dbb98818` |
| 3 | WIR-4 删除 | #589 | 已转 t2k2 | 本线不再开删除 PR；只记录 |
| 4 | GUI07 GUI unit CI | dev | #569 已合并 | 复跑 GUI unit 清零后改 `gate.yml` |
| 5 | GUI04b / WIR-3 | dev | #569 已合并 | 在 dev 跑 ACC-6 / declared-only 页面验收 |

- 04b：页面已随 #569 进 dev；直接在 dev 做 ACC-6 / declared-only 验收。
- ACC：最终验收在 dev head 重跑；不再需要 intg base。


## 10. 删除任务拆解（2026-12-10 owner 决定）

2026-12-10 14:22 owner 决定：删除工作已转给 powerstation 退役删除线 t2k2，草稿 PR #589；**本线不再另开删除 PR**。D1+D2+D3=10 由 #589 第一批执行；D4=4 排第二批；D5/D6 当前保留/记录。

本节保留为记录；不要把“本线未开 PR”误记为“删除未执行”。

| ID | 任务 | 范围 | 状态 | 前置 |
|---|---|---|---|---|
| D1 | 旧 GUI-only 删除 | 4 个：`agent.provider.auth.list`、`message.history`、`agent.secret.provider-configure`、`agent.secret.provider-test` | **转 #589** | t2k2 第一批 |
| D2 | `org.execute` alias 删除 | 1 个 | **转 #589** | t2k2 第一批 |
| D3 | `onboarding.firstRun.*` 删除 | 5 个：begin/bind/cancel/confirm/skip；连 daemon handler | **转 #589** | t2k2 第一批 |
| D4 | CLI provider-key 退役 | `agent.provider.allow/revoke/status` + `agent.secret.provider-write` | **转 t2k2 第二批** | provider-magpie 迁移 |
| D5 | 结构原语/冗余盘点 | 10 个 `orgfs.*` + `adapter.status`、`progress.list` | 记录，当前不删；版本稳定后盘点 | 有 CLI/MCP/OrgFS/worker 消费者；本次无删除授权 |
| D6 | 60 个 IPC-only 盘点 | 见单独盘点文档 | **保留，不纳入 WIR-4**；清单仅记录 | CLI/daemon/运维入口，无删除理由 |

明确保留、不删：`agent.secret.provider-write`（CLI）、`onboarding.initialize` / `onboarding.device.ensure`（bootstrap）。

完整名单与逐项说明见同目录 [05-retirement-inventory.md](05-retirement-inventory.md)。


## 11. 2026-12-10 14:22 状态同步

- `#569`（intg→dev）**MERGED** `4b66b90d70ba2944ddd7ad05e8f8ec17617b5534`。
- `#547` **MERGED** `2b36943de1819c107f36718fc43943c0f0ffb53b`；`#575` **MERGED** `ca8bef5860f7dc29fadb1281c4419e4eaef9eb9f`。
- `#585` TST-4 **MERGED** `4f241cf88e51abb24c5c2ca53833cd68dbb98818`，已随 #569 进 dev。
- 删除工作转 t2k2：**#589** `refactor(request): retire ten legacy request methods`，OPEN，第一批 10 个；本线只记录，不再开删除 PR。第二批旧凭据方法也已批准，排在 #589 后。
- `#554` 审计文档合入时用的是追加评论前的版本；第 7 节“已决”和 2.1 节“真实缺口”状态未进去；#589 会一并更新。
- 0.5.5.6 stable：发布线在预演；复用 nightly 构建文件；PyPI 走到审批步骤后需要 owner 在 GitHub 点批准。
- 其他并行：jjkysy 手上是 `#586`（登录引导）、`#578`（终端查看器上限）、`#347`/`#350`（模型绑定）；不属于本 WIP 的 GUI 接线队列。
- GUI 接线下一步：GUI07（GUI unit 进 CI）、GUI04b/WIR-3（declared-only 页面验收）。


## 12. 新 dev 验证（2026-12-10）

dev head：`11658150d`。契约：**163 HTTP / 223 methods**（#569 的 160/220 + #547 的 3 个 org request 方法）。

| 项 | 结果 | 证据/说明 |
|---|---|---|
| GUI unit | **PASS** | `npm --prefix gui test`：229 files，3035 passed，13 skipped，0 failed |
| TST-4 feed/通知 | **PASS** | `feed-mock.acceptance.mjs`：desktop 1440、phone 390；20 张截图 `/tmp/tst4-dev-evidence` |
| ACC-2 组织 | **PASS** | `/tmp/acc2.json` |
| ACC-3 Agent 创建/恢复 | **PASS** | `/tmp/acc3.json` |
| ACC-4 1:1/群聊 | **PASS** | `/tmp/acc4.json` |
| ACC-5 设备/平台 | **PASS** | `/tmp/acc5.json`；真实 Magpie 仍未联调 |
| ACC-1 登录 | **BLOCKED** | 真实 OIDC/BetterAuth 隔离环境 |
| ACC-6 declared-only | **未完成** | 04b 还没做；#580 矩阵仍把 ACC-6 写成 BLOCKED（理由“dev 没页面”已过期） |
| Wheel 新 GUI 冒烟 | **UNKNOWN** | #552 的脚本已在 dev，但新 GUI 没有重新构建 wheel 实跑 |

补充：

- #589 的 base 是 `ca8bef586`（#547 之前），body 仍按 160/220→150/210；当前 dev 是 163/223，合并后应重新生成并核对为 153/213。已转 t2k2，本线只记录。
- GUI07 的测试前置已满足（GUI unit 0 failed）；下一步只改 `gate.yml` 加 job。
- 04b 需要在 dev 上逐页验证 declared-only 入口不可用；ACC-6 矩阵也要改成 dev 可执行。
