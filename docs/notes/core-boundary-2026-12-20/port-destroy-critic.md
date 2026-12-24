# agent.destroy 只读审查：需修正 1 项端口契约

审查 `33f86940d81da0ed64ec7857588f8faf212a067a..821766f8e00fabf6ac5310125b584b151551a28c`，含最后提交的 `test_confirmation_order.py`。**未发现真实 DaemonApplication 的删除顺序、错误响应或重放行为回归；但仅实现声明的 AgentPort 仍不足以执行这两个 handler。**

## 阻塞项（已确认，架构）

**`src/mobe/core/edge/api/ports/node/agent.py:45`、`src/mobe/core/edge/api/request_catalog/agent/destroy/__init__.py:22,37,48` — `AgentPort` 漏列 `epoch`、`owner`。** 两个方法均注册 `destroy_admit`（`request_catalog/registry.py:478`）。准入和 handler 都调用 `confirmation_caller`，它在普通 IPC / 内部请求中读 `app.epoch`，所有准入成功的路径都读 `app.owner`（`request_catalog/preview.py:36-50`）。两者均不在 `AgentPort` 或 `FakeAgentPort` 中。一个完全按端口实现的替身即使已实现两项新方法和目录，仍会在到达它们之前因缺 `epoch` 抛 `AttributeError`；有 GUI 上下文时则缺 `owner`。`tests/core/edge/api/ports/test_agent_port_conformance.py:40-41,96-112` 的 `isinstance` 不查这两项，转发测试又在局部子类补齐它们，掩盖了缺口。真实应用在 `src/mobe/core/app/application/__init__.py:341,458` 已有这两项，不是现网删除故障。旧流程也读它们，新增问题是把依赖更多成员的三个函数标作只需 `AgentPort`，不满足 `docs/design/application-port-2026-12-20.md:35-37,49,57-58`。

建议照 `src/mobe/core/edge/api/ports/node/adapter.py:34-38` 在 `AgentPort` 声明两个只读 `str` 属性，在 `tests/support/application_port/node/agent.py:10` 给出带类型的默认值（参照同目录 `adapter.py:36-37`）。删掉测试子类的两项补丁，让它只提供目录和被测操作，并覆盖 `preauthorize`。保留对端口本身声明这两个属性的断言，避免替身再次掩盖缺项。无需改 caller 算法、放宽门禁或交出登记表。

## 非阻塞项

1. **确认顺序的测试覆盖不完整。** `tests/daemon/application/actors/destroy_confirmation/test_confirmation_order.py:20-54` 证实过期快照走 `mark → snapshot` 且不 claim，但没有观察预留成功、成功路径的 claim 与首个副作用；`:57-73` 只模拟进入 `_destroy_agent` 就失败；`:76-93` 直接调用回调，验证异常对象和完成标记，不验证真实预留。`test_protocol.py:38-58,76-85,111-145` 已覆盖顺序重试、版本变化、依赖变化不 stop 和已认领失败重放；`../model_binding/test_destroy.py:50-81,167-182` 覆盖标记与清理失败数据。仍可能漏掉：把预览 `issue` 提前到工作区/待收数读取前（读失败也占用记录）；把 `destroyed is True` 检查去掉（已认领但返回 false 时写成成功记录）；把 `receipt.completed` 分支去掉（两个请求都先读到未认领，后到者在 claim 时才看到前者失败完成）。`tests/daemon/ipc/contracts/test_preview_protocol.py:247,295` 测的是登记表原子性，不是 app 的后二次检查。建议优先模拟 `lookup` 后、`claim` 前原记录已失败完成，断言重放原 code/message/data、无 stop、无二次 complete；再加成功事件序列和已认领返回 false 的用例。
2. **两处失败映射目前等价，存在以后分叉的维护成本。** `src/mobe/core/app/application/actors/agents_admin/destroys.py:90-95` 与 `src/mobe/core/edge/api/request_catalog/agent/destroy/__init__.py:26-31` 同文案同数据规则。建议用参数化测试固定声明内、声明外、模型清理 data 及 `DomainCommandError` 的首答和重放；不要为消重让 app 反向导入请求目录实现。预览独有的 `USER_AGENT_IMMUTABLE` 在 `_failure` 外拒绝，不能直接用完整 `PREVIEW.errors` 替换旧的 `ERROR_CODES`。

## 行为核对（静态证据）

以下 `D` 指 `src/mobe/core/app/application/actors/agents_admin/destroys.py`，`P` 指 `src/mobe/core/edge/api/request_catalog/preview.py`，`E` 指 `src/mobe/core/edge/api/request_catalog/agent/destroy/__init__.py`。对照设计 §3 和基线 E:28-144。

- **预览与执行。** E:34-44 保留准入、用户及主 Agent 拒绝，再由 D:101-145 取 Agent、构造同字段快照、读工作区、三种地址去重计数、按原 token 发记录并返回原结构。D:147-174 先 lookup，已认领先重放，否则查 current/token、传同一 token 和 confirm，成功仍要求本次已认领且 `destroyed is True` 才 complete。
- **lookup 与重放。** E:49 的翻译范围扩大，但 `agent/entity.py:426-439` 只捕获 `AgentError`、`DomainCommandError`、`AgentHomeError`。真实 P:172-231 的拒绝是 `DaemonRequestError`；D:81-87 只从已保存 JSON 还原成功值、进行中错误或已存失败。两者都在 D:165 的失败收敛块外，原 code/message/data 不被改写。人为让 lookup 抛域异常会改变翻译路径，当前登记表没有这种来源。
- **异常与记录。** `agent/destroy/specs.py:28-50,79-80` 由 `ERROR_CODES` 逐项生成 `EXECUTE.errors`。`src/mobe/error/domain.py:6-12` 的 `DomainCommandError` 原先经翻译保留 code/data 后再替换文案，现在直接读同一 code/data；`AgentHomeError` 显式取 `AgentError.code`，其余沿用 code 或 `DAEMON_ERROR`，仅模型清理码保留 data。D:177-184 仅本次 claim 成功才写失败，用同一 failure 的 code、字符串和 data；`request_catalog/registry.py:285-291,318-335` 仍做相同声明和数据校验。域异常的 Python `__cause__` 少一层中间包装，不影响响应或记录。
- **并发与副作用。** D:397-442 经 `actors/sessions/routes.py:94-125` 预留并暂退会话引用，复核 incarnation，写 marker，才执行 confirm；这些可回滚步骤本就早于 claim，并非此前零写入。D:154-163 先比较排序 JSON，再带 digest/token 认领，完成记录走 `_Completed`，其余成功才置本地标志。D:443-454 才 stop、撤路由、删消息及实体。`src/mobe/core/domain/cells/kinds/agent/actor/_base.py:407-419` 排斥重复预留；P:246-276 锁内重新检查、拒绝进行中或返回完成记录，P:283-305 禁止覆盖终态。两个请求都先读到未认领时，后者也可能在预留/版本检查处先被拒绝，不保证并发同答，但无新增重复删除或败者写失败路径。D:455-492 原回滚逻辑未改。
- **非 Exception 的 BaseException。** 原 D 的回滚后重抛，D:177-184 在已认领时先存失败再裸抛；E 的翻译器与 `request_catalog/registry.py:289`、`ipc/router.py:272-278` 不吞此类异常。与旧版一样，结论以回滚、失败构造和 complete 自身不再抛错为前提。新测试 `test_confirmation_order.py:76-93` 在 `app.handle` 处断言同一对象。
- **依赖与门禁。** `MethodSpec` 来自 kernel 公共面，未让 edge 导入 app，也未新增 app 对 `PreviewRecord` 实现的导入；与 `docs/design/application-port-2026-12-20.md:25-37` 一致。`scripts/ci/application-port-baseline.json:5` 起仅删除 6 条、合计 7 处读取；无检查器、其他账本、方法规格或等待规则改动。

验证方式：独立阅读基线、最终 diff、实际调用链与测试；`git diff --check` 通过，工作树最终干净。按负载限制未跑 pytest、构建、变异或 E2E；未将作者报告的运行结果计作独立实测。审查技能自动派生的后台任务已立即停止，未使用其结果。未修改工作树。

## 处理结果

- 阻塞项已修：`AgentPort` 声明 `owner` 与 `epoch`，`FakeAgentPort` 给出默认值，转发测试去掉局部补丁并覆盖 `preauthorize`。
- 非阻塞项 1 部分采纳：新增「竞争失败方重放胜者的失败结果、无第二次副作用」和「已认领但未删除记为失败」两个用例，迁移前的代码同样通过；去掉对应分支时各自失败。预览 `issue` 的位置与成功路径的完整事件序列未另加用例。
- 非阻塞项 2 未改：两处失败映射经逐类比对结果一致，去重留待后续。
