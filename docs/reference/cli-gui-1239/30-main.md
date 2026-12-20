# 30　新方法先到，用户入口后到。还有一类修复根本不改方法

当前状态：未实现

状态行指 #1239 持续核查提案。2026-12-21 上海时间，独立检出两版 dev。相对于 [第 29 篇](29-controls.md) 的 a1610288e，先验 #1534 的 `f8cf3b59f1a85ded1fbe38dae5cbc4fd5ffcae6d`，再验 #1602 的 `2c0c52b317f39f1a05130c11d4c903f9b5d46c25`。以下分别说明各版跑了什么。

**后续。** #1536 增加了真实的主对话入口。见[第 31 篇](31-model.md)的收件回读、模型选择和静默窗口。这里测得的删除拒绝与重置直调仍按各自版本保留。

**最新提交复采。** 在 2c0c52b31 另起隔离工作树，重建 GUI、重新提取目录和源码位置，再各跑一轮帮助与三组独立请求。与 f8cf3b59f 比较，去耗时后 289 次帮助、1,364 次请求的分类相同，CLI 与方法摘要、GUI 调用位置逐字节相同。以[既有 1,352 行](../../notes/cli-gui-1239-2026-12-20/transports-befc4d47.csv)加[两次新增的同一组 12 条](../../notes/cli-gui-1239-2026-12-20/reset-2c0c52b3.csv)可复原当次分类。取两 CSV 的前十列文本，去表头，合并后按数组字典序排序。按 UTF-8 JSON 紧凑形式写出，保留中文、无末尾换行，SHA-256 为 `dde06b2a048bd6c8ef9724662e3ad8ae8437079aa18592aa9a8c50400d61b1f6`。该值只核对列出的分类，不能比较隐去的结果正文。另在同版重走 [#1238 启动和 GUI](06-autostart.md)。

**结论。** 只查命令会漏掉先发布的重置方法。只查生成客户端会以为重置已经能点。只查方法改动则看不到同账号另一台设备的接收清单修复。建议同一份报告分别列用户动作、已交付入口、授权条件、能够独立读回的结果。只有产品承诺范围内的回退进入阻断候选。

[277 行方法表](latest-methods.csv) · [232 行命令表](latest-cli.csv) · [15 个方法逐一复核](delta-f8cf3b59.csv) · [40 项调用者对照](admission-f8cf3b59.csv) · [问题索引](findings.csv)

## 这一轮要留下的四条记录

| 编号 | 涉及对象 | 从用户位置看到什么 | 建议怎么判断 |
| --- | --- | --- | --- |
| A28 | C084、M026、M027、M040、M276、M277 | 删主 Agent 时界面提示可以重置。在该详情页没找到重置。会话直调能重置 | #1502 与 #1520 跟踪界面。保留拒绝测试，另验重置的取消、提交和结果 |
| D15 | C076、C078、M040、M225、M276、M277 | 列表有主标记，`--main` 和 `agent reset` 均退出 2。禁止迁出符合蓝图 | #1518 交付 daemon 范围。#1519 的 CLI 工作尚待合入。把计划与已经提供的操作分开 |
| A29 | C143、C145–C149，尤其 M219 | 同账号从别的设备收到的共享曾未出现在接收清单。接口名和命令都没变 | 旧应用跑新用例 20 失败、1 通过。新应用 21 通过。保留角色、设备关系、授权对象、提供者和读回条件 |
| U23 | 本调研 Draft | 纯文档的架构检查也会在未拿到文件全文时返回输入不全 | 保留检查结果。按提交哈希核对 Git 文件对象，另交人工评审，不把输入缺失记作业务失败 |

## 先固定两个不同的起点

**无账号。** 在 f8cf3b59f 用当前可执行文件实际跑 [E2E-009](../../../contract/e2e/run-first-run-no-agent.py)，隔离目录下首次初始化、再次初始化、重启、退役命令检查 4/4 通过。没有因此创建隐式 Agent、Routine 或 PAC 图。

**已经绑定的隔离 home。** 采用 [GUI 接受测试准备流程](../../../tests/support/gui_home/prepare.py) 和独立的 [daemon 进程](../../../gui/tests/acceptance/support/daemon.mjs)。主 Agent 为 `mobe`，`main=true`，未选运行程序。普通对象创建后 `main=false`。读回时要看标志与地址，别按名称或第一行判断。名字已占用、绑定前、创建中断后恢复等条件见[主 Agent 测试目录](../../../tests/daemon/application/actors/main_agent/)。以上基于合成账号，本次未做在线登录。

## 从命令到页面再到重启

1. **找。** 实际执行 `mobe agent list` 及其 `--json` 版本。前者可见主标志，后者可按 `main` 判断。`mobe agent list --main --json` 和 `mobe agent reset mobe --json` 都返回 `INVALID_ARGUMENT`，退出码 2。参见[蓝图 AC-G11、AC-G12](../../design/user-journey/agent-config/blueprint.md)与[命令实现](../../../src/mobe/cli/commands/agent/admin.py)。蓝图也保留了名为 main 的用户对象的含义。
2. **删。** 只在本次空白隔离数据上操作。CLI 删除缺确认报 `CONFIRMATION_REQUIRED`，确认后仍报 `MAIN_AGENT_UNDELETABLE`。真实 Chromium 打开通讯录，等目标出现后选中主 Agent。详情有删除，未见重置。单击删除只发了 `agent.destroy.preview`，HTTP 500，展示“主 Agent 不能删除，删除未执行。可以停用或重置它。”没有发 `agent.destroy`，独立 IPC 读回对象仍在。相同对象单独发 IPC 预览也得到上述业务码。普通 Agent 的 IPC 预览、确认删除及反查 `AGENT_NOT_FOUND` 通过。HTTP 500 记录为该版本的响应映射，不能据此判为进程崩溃或可安全重试。
3. **重置。** 另一个验证步骤用已经建立的页面会话直接调用有类型的 HTTP 方法。此步没有经过 GUI 按钮。两个方法均在该会话的可用目录里。给不存在的对象做预览为 404 `AGENT_NOT_FOUND`，缺有效预览号执行为 500 `PREVIEW_UNKNOWN`。有效预览对主 Agent 和普通 Agent 都返回 200，明确列出 11 项清除、7 项保留。[方法定义](../../../src/mobe/core/edge/api/request_catalog/agent/reset/specs.py)的有效期为 300 秒。执行只收 `operationId`，重试策略为 `never`。
4. **确认实际改变。** 为主 Agent 改显示名，给 Cell 增加第二成员、入口配置和职责。预览后由 IPC 检查仍有两位成员。确认执行后仅余一位成员，入口和成员配置已清，职责、地址、显示名和主标志保留。本次没逐项验证预览中列出的所有记忆、会话、群聊等数据。执行位置见[应用层](../../../src/mobe/core/app/application/actors/agents_admin/main_agent/reset.py)。
5. **验证重复提交。** 再加第二位成员，重放之前同一确认号。比较结构化返回值相等，成员仍为两位，修订未变。第一次按序列化文本比较会受键顺序影响，已用对象深比较并读回状态。换新的 IPC 预览号执行，成员回到一位。旧预览针对的普通对象删除并同名新建后，再用旧号得到 `PREVIEW_STALE`。这支持检查回执与对象对应关系，不授权界面自动重试危险操作。
6. **重启和角色。** 停止隔离宿主和 daemon，在同一 home 重启，读到两个对象，主对象地址稳定，名称、职责和单一成员状态保留。对主对象发 `teleport.run` 的 dryRun 为 `MAIN_AGENT_NOT_MOVABLE`，没有迁移。另一次隔离进程对主和普通两类对象分别写、查、清空 Pi 启动参数，写后读到目标参数，清除后键消失。没有启动 Pi 或模型。

[页面标志映射](../../../gui/src/features/agents/impl/api/index.ts)已经读入 `row.main`，[错误解释](../../../gui/src/features/agents/impl/api/agent-writes.ts)已有对应文案。如何从页面完成恢复仍需独立验收。对 #1530 操作技能和 #1579 委托设计，建议另测发起人、确认人、会话改变、取消、迟到和重复确认。**不能把本次操作者的正例移给受管 Agent。**

## 方法数量怎样闭合

- f8cf3b59f 从注册表读取 277 个名称，与 OpenAPI 的 `x-mobe-methods` 逐名核对。全有 MethodSpec，183 个有 HTTP 路径，其中 12 个声明占位，171 个进 GUI 目录。94 个只有 IPC。已绑定的一般服务会话和从设置取得身份的会话各有 169 个当时可调，未登录为 11 个。移动准入表仍为 9 项。162 个方法标写入，115 个未标。三对预览与执行分别是删除 Agent、移除适配器、重置 Agent。
- 相对 a1610288e，新增 M276 和 M277。另有 13 个旧方法的声明变化，包括只改样例的项。10 个 HTTP 路径的内容有差异，其余 5 个受影响方法只有 IPC。具体的字段、实测和位置见[方法差异表](delta-f8cf3b59.csv)。M082 用现有 Agent 地址传 `target` 时仍报 `METHOD_NOT_FOUND`，更新样例没有使占位可用。
- 三个隔离场景共 **1,364 次**。未登录 275 IPC 加 171 HTTP，另外两组各 276 IPC 加 183 HTTP。两边合计 827 IPC、537 HTTP。未登录跳过发往 IPC 的 `shutdown`、`daemon.subscribe`，服务态跳过会发起升级的 `autoupdate.trigger`。关闭只检验代次不符，升级仅验证未登录拒绝。单次扫描里订阅有 `HTTP_BUSY`，流首帧另见[第 20 篇](20-stream.md)。旧 1,352 条按场景、路由、方法和结果分类逐项相同。新增 12 条里，未登录 IPC 需账号、HTTP 409，服务态给有意不合规的参数，IPC 拒绝、HTTP 400。正常重置另取上节的可重复对象，避免把拒绝算作业务成功。
- CLI 集合仍有 228 条公开动作、4 条隐藏动作和 56 个导航组。根帮助另计。289 次帮助结果与上轮相同。以方法为单位反查，180 个能找到主命令，13 个只作辅助，84 个未定位命令。M276 与 M277 属于最后一组，不能虚构两条已发布命令填入 CLI 表。
- GUI 用 TypeScript 编译器追踪 394 个源文件，183 个方法能映射到生成客户端。直接调用涉及 137 个不同方法，含属性与字面量等共 156 个，其中含 12 个占位。另有 27 个 HTTP 方法在本次生产代码追踪中未见消费，含 17 个写方法。新重置方法都在这 27 个里面。877 个例子分布于 200 个方法，按声明检查无错误。183 个 HTTP 方法的 805 个模拟样例逐项检查无错误。例子和模拟均不计为页面或真实业务成功。
- 从声明 `LOCAL_OPERATOR_REQUIRED` 的 40 项取五种调用条件，共 200 个应用内样本。成员进程全部收到该错误。daemon 子进程、私有进程、父进程不可读三组各有 39 个返回该错误，`agent.tui.attach` 都是找不到对象。另带 actor 的普通进程为 35 项调用者拒绝、5 项参数拒绝。新增两项均遵循相应拒绝。详见[40 项实测](admission-f8cf3b59.csv)，保留[#1593 时的 38 项](operator-roles.csv)。测试在进程条件处有夹具，不能当成 200 个独立 OS 进程。

## #1602 为什么值得单独检查

假设你在工作机开放服务给组织，在同账号的笔记本点“共享给我”。笔记本能否看见、能否连上、模型账号能否实际使用是三件事。本机自己开放的服务不应作为自己收到的那一项。发给同账号第三台设备的授权也不能挪过来用。

- 比对两版的 CLI 注册提取结果和 daemon 方法摘要，逐字节一致。`mobe org service grants` 对应 C149 和 M219。页面已有[读取和组织过滤](../../../gui/src/features/settings/impl/services/service-api.ts)及[共享给我](../../../gui/src/features/settings/impl/services/ServicesView.tsx)。这一次应用层[接收候选](../../../src/mobe/core/domain/cells/service_grants/service.py)改变了，GUI 与 CLI 的调用点不变。
- **同测两版本。** 固定 #1602 的四个测试文件、同一 Python 解释器环境，每次在独立进程中分别加载 f8cf3b59f 和 2c0c52b31 的服务授权、应用网关和 Magpie 适配器。运行前后都核对模块来自指定树。按下方表达式选中 21 例，两轮均另有 19 例未选。旧版 20 失败、1 通过，新版 21 通过。旧版四项同账号接收检查失败，另 16 项诊断断言失败。已通过的是不能接收定向给其他接收者的授权。这是新增用例反查旧实现，旧版本的原始验收结果保持原样。
- [接收目录](../../../tests/daemon/service_grants/renewal/test_bounded_reads.py)核对授出端为空、另一设备能见同一编号、连接前后、端口过滤、撤销后变为无效、限额时保留不可完整读取的说明。[状态与凭据](../../../tests/daemon/service_grants/requests/test_received_status.py)和[定向设备](../../../tests/daemon/service_grants/test_service_grants_core.py)进一步约束接收者。[网关诊断](../../../tests/daemon/service_grants/gateway_kind/test_gateway_diagnostics.py)区分台账、管理请求、保存、删除和读回等阶段。页面映射可连接不能替代提供者就绪的验证。
- 2c0c52b31 独立实测服务授权目录 662 通过、CLI 34 通过、GUI 15 通过。21 个对照用例已包含在目录内，不相加。仅同机隔离夹具。上游另有[同账号双机验收](../../notes/received-grants-1266-2026-12-21/README.md)和[诊断复验](../../notes/grant-gateway-diagnostics-1267-2026-12-21/README.md)，应按原文版本和模型条件引用。未把上游材料算作本轮实机点击。

## 双驱动浏览器复验

原件在 f8cf3b59f 以隔离 home 和短 TMPDIR 启动。先构建，清除 MOBE_ACCEPTANCE_DRIVERS 覆盖值，执行 `MOBE_ACCEPTANCE_ACTOR_BACKEND=native npm --prefix gui run test:acceptance`，耗时约 24 分钟，退出 1。对比[旧结果](../../notes/cli-gui-1239-2026-12-20/browser-276af472.csv)中的 bca7413da 全量和 276af4724 仓库外对照，按名称、顺序逐项比较，69 项原件与 10 项对照的分类都复现了。[本版逐条记录](../../notes/cli-gui-1239-2026-12-20/browser-f8cf3b59.csv)单列版本、相对文件、用例名、层级、结果、耗时和问题号。

**仓库原件 65 通过、4 失败，Node 跳过为零。** 其中有一条打印 `NOT_RUN`，Contract Mock 的空账号进入登录页，该分支未到对话布局。以下另列 4 个失败在独立副本上的对照。只以真实 daemon 串行运行相关用例，方法和改变点见[第 26 篇](26-recheck.md)。未修改仓库里的用例或产品。

| 原件定位 | 在哪里停止 | 仓库外对照结果 |
| --- | --- | --- |
| F11，U18 | 在选择群成员区域等待“搜索成员”超时，还未点击建群 | O02 按实际标签“成员”选择，通过建群、加人和无效目标拒绝 |
| F21、F22，U01 | 1440 和 390 两种宽度都等待“还没有动态。”超时 | O03–O10 换到实际的空态，复核撤回、旧页保留草稿和群内引用。两次旧回复均返回 `BLOCK_NOT_FOUND`，消息数 3 → 3 |
| F67，U02、U05 | ACC-6 准备数据时收到 `SENDER_NOT_AUTHENTICATED` | O01 用隔离的成员会话投影准备数据，12 个占位在页面不可用，零次派发。未使用真实模型 |

对照 4 条顶层和 6 条子项通过。不能把两组相加算通过率。2c0c52b31 未改 GUI 文件，服务接收层的专项已单独执行，浏览器整套结果仍只记 f8cf3b59f。

## 生成报告的过程也需要核查

本调研 Draft #1538 提供了一个检查器的例子。早期常规 gate 通过后，独立的架构检查（Actions 运行 50684306522）仍报告 `incomplete`。在 `fa545a78804e49bda8e0a1badb2d3c608883d1b9` 对 `a1610288ec185e11df64d16fadaa39d113f33fa9` 的 87 个文档和证据文件中，文件列表覆盖全部路径，24 份 CSV 和 2 张 PNG 没有文本补丁。对 61 个有补丁的纯新增文件逐行重建，对另 26 个按 Git 对象号取回原文，87 个与本地 Git blob 逐字节一致，共 3,475,622 字节。该结果只证明文件齐全。

[架构审查代码](../../../scripts/ci/architecture_review.py)的 `checked_patch` 逐文件确认输入，`report_for` 在决定是否需要模型审核之前即可返回输入不全。大表不能当成零变化，二进制没有文本也不能按空文件处理。建议未来的核查报告同时列出输入覆盖、未取到的文件、业务差异、是否执行模型审阅。本次保留[只追加的历史证据](../../README.md)和原检查结果，未变更门禁或以人工核对替代审批。

## 复验入口

环境为 macOS、本机隔离目录、仓库可编辑安装、原生模块校验、受控网络与短临时目录。真实 GUI 运行使用本机构建和 Chromium。真实进程与模拟、单机与双机分别记录。临时探测程序仅用于调研，未加入产品测试或常驻任务。复现请求矩阵按[第 16 篇](16-recheck.md)的三种启动条件，补入两条新方法，使用新版本的请求描述与测试对象。以下为仓库内测试命令，在独立检出中准备好依赖和隔离环境后分组运行。

```sh
uv run pytest -q tests/daemon/application/actors/main_agent tests/identity/agents/registry tests/daemon/user_agent tests/daemon/ipc/contracts/agent tests/daemon/ipc/contracts/test_method_specs.py tests/daemon/ipc/error/test_ipc_error_code_registry.py tests/daemon/ipc/owner_topology tests/daemon/startup/test_startup_event_reconciliation.py tests/daemon/ipc/contracts/routine/control/test_control_declarations.py tests/daemon/teleport/source/surface/test_method_spec.py tests/shell/diagnostics/test_ps_status_snapshot.py tests/shell/request_http/test_catalog.py
uv run pytest -q tests/integration/e2e/e2e009 tests/daemon/contract_mock tests/daemon/golden tests/shell/request_http tests/shell/cli/installation/restart/post_install
MOBE_BIN="$PWD/.venv/bin/mobe" uv run python contract/e2e/run-first-run-no-agent.py
npm --prefix gui run build
npm --prefix gui run client:reference:check
npm --prefix gui run check:module-boundaries
npm --prefix gui run test:unit -- tests/features/agents tests/features/settings tests/unified-backend/agents-client.test.ts tests/daemon-request-host/app-composition.test.tsx
```

f8cf3b59f 第一组首次运行 1,400 通过、1 项因本机 Unix socket 临时路径过长失败。改用短 TMPDIR 重跑同组，1,401 通过。第二组 992 通过，与首组有重叠。E2E-009 实际 4/4。GUI 构建、生成物核对、模块边界均通过，单测 33 个文件 563 通过。浏览器整套验收另列，不用这些结果替代。

```sh
uv run pytest -q tests/daemon/service_grants
uv run pytest -q tests/shell/cli/service_connect
npm --prefix gui run test:unit -- tests/features/settings/services-controller.test.tsx tests/app/scoped-chat-services.test.tsx
uv run pytest -q tests/daemon/service_grants/renewal/test_bounded_reads.py tests/daemon/service_grants/requests/test_received_status.py tests/daemon/service_grants/test_service_grants_core.py tests/daemon/service_grants/gateway_kind/test_gateway_diagnostics.py -k 'sibling or another_device_of_the_grantor or test_gateway_diagnostics'
```

最后一组使用 2c0c52b31 的测试，旧版对照只切换产品模块来源。两组均不需要真实用户数据、在线账号或外部 IM。
