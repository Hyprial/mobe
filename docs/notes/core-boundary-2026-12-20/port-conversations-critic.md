# Critic report: conversations port slice

## Verdict: SOUND

审查对象仅为 `9d0ba70d01fb78d3c2183829d040df23bb45622f`，父提交为 `ca297c3d9b48872a56d66ce58fb33406193fc5b2`。未发现破坏行为保持、调用方兼容性、模块边界或账本规则的阻断问题。

## Blocking findings

无。

## Non-blocking notes

1. **新测试没有 pin 住 producer / port / fake 的调用签名，也没有直接执行设计 §4 的 producer 实例断言。** `tests/core/edge/api/ports/messaging/test_conversations_port_conformance.py:41-45` 只检查 fake 的 `isinstance` 以及 `DaemonApplication` 上成员是否 callable；`runtime_checkable` 不检查参数名、位置/关键字限定或默认值。`tests/core/edge/api/ports/messaging/test_conversations_port_conformance.py:149-161` 的 recorder 又接受任意 `*a, **k`，因此今后的签名漂移可能在这些测试全绿时才于真实调用处暴露。建议增加 `inspect.signature` 对比，并用不运行完整初始化的实例（例如 `object.__new__(DaemonApplication)`）补 `isinstance(..., ConversationsPort)`。此次我用 AST 独立比较了 10 个方法的参数名、pos-only/kw-only、默认值与 `*args/**kwargs`，当前 producer、Protocol、fake 三方一致，所以这不是当前实现的阻断缺陷。
2. **`_group_read` 的混合 id 与省略 id 路径未直接覆盖。** `tests/core/edge/api/ports/messaging/test_conversations_port_conformance.py:133-146` 覆盖单个 group id，`164-177` 覆盖单个 direct id；没有覆盖 `conversationIds=[g…, c…]` 的混合列表，也没有覆盖省略 `conversationIds`（读取所有 groups）。对应逻辑在 `src/mobe/core/edge/api/request_catalog/conversations/surface/__init__.py:133-136`。建议补混合列表拒绝且零 port 调用、省略 id 正常转发两个例子。此次 diff 中 `ids` 与 `any(...)` 谓词逐字未变，故属于测试增量建议。
3. **以下路径不在本切片的新 13-case 转发测试中，且均有明确理由：** `conversations.post` 在 `src/mobe/core/edge/api/request_catalog/conversations/groups.py:345-350` 仍走 `MessagePort.submit_message`；`conversations.title.set` / `conversations.find` 在 `src/mobe/core/edge/api/request_catalog/conversations/surface/__init__.py:139-143` 仍是 `DeclaredOnly`，不调用 `ConversationsPort`。新测试证明的是本切片声明的 13 个 ConversationsPort 转发及 direct-id 拒绝，不是全 conversations 域或真实 producer 业务逻辑的完整验收。

## Answers to the brief

### 1. Old-name dependencies and inheritance collisions

已确认没有遗漏的运行时代码依赖。

- 对目标提交的整个工作树做 `git grep`，10 个旧私有名只剩 `docs/notes/core-boundary-2026-12-20/application-port-inventory.txt`（历史盘点）、本切片 manifest，以及 `tests/core/edge/api/ports/messaging/test_conversations_port_conformance.py:21-32` 的反向映射；产品代码、其他测试、scripts、GUI、contract-mock 和其他文档均无残留。
- 对父提交做同样搜索，命中文件全集为 4 个产品文件、4 个 edge handler 文件、4 个测试文件及历史 inventory/baseline；它们均在本次 diff 中处理。
- 对父提交整个工作树搜索 10 个新名字，没有同名成员、动态字符串或继承链属性；唯一文本命中是无关测试函数长名 `test_registry_params_rejects_trailing_newline_on_conversations_get_conversation_id`。因此未发现 `DaemonApplication` 继承链上的新名字遮蔽或冲突。
- 更新后的字符串 monkeypatch 位于 `tests/daemon/feed/test_feed_index_hygiene.py:123-129`、`tests/daemon/feed/test_feed_interactions.py:156-159,196-199`，已改指新名字。

### 2. Port and fake signatures

已确认当前签名一致。

- Protocol 定义：`src/mobe/core/edge/api/ports/messaging/conversations.py:20-58`。
- 对应 fake：`tests/support/application_port/messaging/conversations.py:11-59`。
- 六个 history producer：`src/mobe/core/app/application/messaging/inbox_surface/history/__init__.py:138-141,163-168,220-225,345-366`。
- 四个 wiring producer：`src/mobe/core/app/application/wiring/services.py:88-114`。
- 独立 AST 比较全部 10 项均为 `match: true`；包括 `handle_group_admission(params, trusted_origin)` 的第二个位置参数无默认值，四个 group write 的 `trusted_origin` 是 keyword-only 且默认 `None`，其余 `_trusted_message_origin` 是位置或关键字均可且默认 `None`。fake 的 `params: Any` 是既有 fake 基类风格，运行时调用形状不变。

### 3. Tests

已确认测试代码与它所声明的有限范围一致，但有上列非阻断缺口。

- 13 个 registry handler 用例逐一检查 port member、位置参数、kwargs 和非默认 origin：`tests/core/edge/api/ports/messaging/test_conversations_port_conformance.py:53-161`。
- 两个 direct-id 用例检查 `METHOD_NOT_FOUND` / `DECLARED_ONLY`，并通过所有 port 方法默认 `NotImplementedError` 证明没有 port 调用：`164-177`。
- 旧名字移除与未知 stub member 拒绝：`41-50`。
- 新测试并未声称覆盖真实 producer 业务语义；全量 daemon/conversations 行为不在此次单文件测试中，不能据此宣称完整域验收。

### 4. `_group_read`, annotations and import order

已确认无运行时行为变化或新循环依赖。

- `src/mobe/core/edge/api/request_catalog/conversations/surface/__init__.py:126-136` 相对父提交只增加类型、导入及目标方法改名；id 选择、`any(not is_group_id_segment(...))`、`DeclaredOnly` 和 origin 透传均未改变。
- 该文件及四个 handler 文件已有 `from __future__ import annotations`，新注解不会在定义时求值。
- `src/mobe/core/edge/api/ports/messaging/conversations.py:11-17` 仅导入 `Any`、`Protocol`、`runtime_checkable`；不导入产品模块。`src/mobe/core/app/daemon_wiring/__init__.py:114-126` 的 Protocol 与 `DaemonApplication` 导入只在 `TYPE_CHECKING` 下，未增加运行时反向边。

### 5. Hand edits and ledgers

已确认手改有对应目的，未放宽架构规则。

- 21 个变更文件与作者报告清单一致。四个 edge handler 文件除机械改名外只有 port import 和参数/返回注解；其余手改为新 Protocol/fake/test、公共导出、组合根静态断言、manifest 与 baseline。
- `scripts/ci/application-port-baseline.json` 只删除 11 个 conversations 条目（其中 `_ipc_group_request` 分布在 groups/surface），没有新增或修改其他账本行。未改 checker、module-boundary baseline、authority exemptions、GUI 或 contract 文件。
- `docs/notes/core-boundary-2026-12-20/port-conversations.manifest.json` 包含 10 条 member_rename 规则，baseline commit 正确；旧名路径覆盖父提交搜索到的所有运行时代码与测试引用。

## Verification performed by this critic

- PASS: `git diff --check <parent> <head>`。
- PASS: 全工作树旧名/新名搜索及父提交对照。
- PASS: 10 项 producer / Protocol / fake 调用形状 AST 对比。
- PASS: manifest 独立 replay（经 `heavy.sh`，exit 0）：10 个 member rename，0 file move，0 import rewrite，残余恰好为 4 个手工加类型/import 的 handler 文件。
- PASS: 逐文件 diff 审查，包括 producer、全部 conversations handler、导出、manifest、测试与账本。
- PASS: `check_application_port.py --base-ref 7993ee722779b3100c2d50266cdc9e2890828321`（经 `heavy.sh`，exit 0）：`{"status":"PASS","entries":51,"occurrences":61}`。
- PASS: 单文件 `tests/core/edge/api/ports/messaging/test_conversations_port_conformance.py`（经 `heavy.sh`，exit 0）：`17 passed, 2 warnings in 0.10s`。
- NOT RUN: `check_port_conformance.py --base-ref 7993ee722779b3100c2d50266cdc9e2890828321` 经 `heavy.sh` 排队后持续未获锁，已取消；没有把取消当作 PASS。未运行测试目录或构建。

只读约束遵守：工作树保持 clean；只在 `/tmp` 写了独立 AST 检查脚本，报告写入任务指定 handoff 路径。未启动子代理、daemon、E2E，未读取凭据或用户配置。

## 处理结果

- 说明 2 已采纳：新增省略 `conversationIds` 的转发用例和混合 id 的拒绝用例。在副本中把 `any` 改为 `all` 后，这两个用例都失败。审查对象是补用例之前的提交。
- 说明 1 未改：producer 与端口的签名一致性由 `scripts/ci/check_port_conformance.py` 的类型检查负责。
