# 推进方式：现在能开始的几个选项

> 历史快照。各项的当前状态、接手分工与实施顺序见 [04 执行蓝本](04-kickoff.md)。

> 2026-12-09 owner 决定后：本线所有 PR 以 `dev` 为目标；本文的 intg-based 选项不再执行，保留作决策记录。执行以 [04-kickoff.md](04-kickoff.md) 为准。

前提：新 GUI 的代码在 P1/P2/P3 分支上基本完成；P3 #532 已合 intg，P1/P2 缺 PR；`intg` 已合 F/C/P4/P5/P3；`dev` 是旧 GUI。方法面 W1 已齐，W2/W4 有 declared-only 缺口。

## 选项 A：先合 P1–P3，再从 intg 接线（推荐）

**做法**

1. linyilun 给 P1、P2 开 PR（P3 #532 已合 intg）。
2. 三个 PR 合入 `intg/gui-rework`。
3. 把 `dev@9234509d2` 同步进 intg，重生成契约和客户端。
4. 我们从 intg 切 `feat/gui-wiring-w1`，按对话 → Agent → 组织三个 PR 叠上去。

**优点**

- 基线完整，所有新页面都在；不会在 placeholder 上接线。
- 文件边界最干净：我们只改端口/控制器，不碰 P1–P3 的视图。
- 验收可以在完整 GUI 上跑一次，不会重复。

**风险**

- 依赖 linyilun 给 P1/P2 开 PR；两条目前都没有 PR。
- dev 同步有 10 个 GUI 文件和 28 个契约文件的差异，需要处理 3 个 modify/delete 冲突；生成物要重跑。
- 如果周四冻结前合不完，周五的 wheel 仍从 dev 出，W1 接线赶不上发版。

**适合**：owner 愿意把 P1/P2 的 PR 在今天内推进，并且接受“先集成、后接线”。

## 选项 B：直接在 P1/P2/P3 分支 tip 上 stack 接线

**做法**

- 从 `83a698a39b`、`5eda1ed569`、`fa7ab56b6d` 各切一个 wiring 分支，只改 `features/*/impl/**` 的端口/控制器和 `app/capabilities.tsx` 的 port 部分。
- 每个分支只做本片的缺口：P1 验证 conversation surface、P2 接 model binding、P3 接 `identity.users.add`/org 验收。
- slice 合入 intg 后 rebase。

**优点**

- 今天就能写代码，不等 PR/评审。
- 冲突面比想象小：P1/P2/P3 的视图文件不动，只动端口层。

**风险**

- 如果 linyilun 在同一批文件上继续改，rebase 会反复。
- 三个 wiring 分支都基于不同的 slice tip，验收要等三次合入。
- P2 的 model binding 仍要等 #350 的新契约，不能单独完成。

**适合**：linyilun 同意冻结端口文件，且 owner 接受“先写、后合”。

## 选项 C：先做不依赖 P1–P3 合入的工作

**做法**

1. 契约跟随：`agent.start` 10 个错误码文案、`org.invite` 无接收人（#527）、stable UID 测试。
2. 测试修复：playwright-cache、acceptance 的 stable UID/org restore/feed locator。
3. 验收工具：把 ACC-1..6 矩阵写成可重复脚本，先跑 intg 基线。
4. wheel 冒烟：构建、安装、`mobe gui --json`、真实 daemon（当前旧 GUI 或 intg 构建）。
5. dev 同步预演：先在临时 worktree 合 dev，列出冲突和生成物差异，不写回 intg。

**优点**

- 不依赖任何人，今天就能开始。
- 这些工作在 A/B 两种路径下都需要，不会白做。
- 能提前暴露发版阻塞（登录、契约、wheel）。

**风险**

- 不直接推进新 GUI 接线；真正的 W1 代码仍要等 P1/P2。
- 旧 GUI 的验收只能证明 dev 路径，不能替代新 GUI 验收。

**适合**：owner 还没定 A/B，或 P1–P3 今天合不完。

## 选项 D：只做方法缺口和验收，集成交给 slice 负责人

**做法**

- 只接 `identity.users.add`、`agent.model.*` + `doctor.model-catalog`，以及 ACC 验收。
- P1/P2 的 PR、intg 同步、视图由 linyilun 线负责。

**优点**

- 范围最小，和 linyilun 冲突最少。
- 直接补上盘点里唯一的 5 个方法缺口。

**风险**

- 如果 P1/P2 不合入，缺口也无处可接。
- “前后端打通”的验收仍要等完整 GUI。

**适合**：owner 明确 GUI 重构由 linyilun 全包，我们只做用户/模型方法和验收。

## 建议

**A + C 并行**：

- 今天先做 C 的 1–3 项和 dev 同步预演；同时请 linyilun 开 P1/P2 的 PR。
- P1–P3 合入后走 A：同步 dev、从 intg 切 `feat/gui-wiring-w1`，按对话 → Agent → 组织接线并跑 ACC。
- 如果今天 P1/P2 仍没有 PR，再退到 B，直接 stack 在 P1/P2 两个 tip 上，只动端口层。

## 需要 owner 决定

1. P1/P2 由谁开 PR、今天能否合入 intg？
2. 我们能否在 P1–P3 合入前，直接 stack 在三个 branch tip 上（选项 B）？
3. W1 的接线范围是否就是本清单的 WIR-1..9 和 ACC-1..6？
4. GUI unit 是否进 CI（TST-5）？这决定测试修复的优先级。
5. 周四 18:00 冻结前，`intg` 是否要合入 dev？如果合，谁负责同步和冲突处理？
