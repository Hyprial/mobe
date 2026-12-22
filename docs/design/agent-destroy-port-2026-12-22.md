# agent.destroy 经 AgentPort：确认流程移进 core/app

当前状态：已由 #1956 实现

#1357 · 设计子议题 #1864 · 实现子议题 #1414 · 2026-12-22 · 前置设计：[edge.api 的带类型 application port](application-port-2026-12-20.md) · [决策](../reference/decisions.md#d-application-port)

## 1. 现状

`request_catalog/agent/destroy/__init__.py` 是 agent 域里唯一还读私有成员的处理函数，
账本里有 6 行：

| 私有读取 | 用途 |
|---|---|
| `app._agent_destroy_previews`（2 处） | 预览登记表：`issue`、`lookup`、`claim`、`complete` |
| `app._agent_registry.home_receipt(...)` | 快照里的 `homeToken` |
| `app._model_binding_cleanup_summary(agent)` | 快照里的模型绑定清理计数与摘要 |
| `app._read_workspace_summary_for_destroy(actor)` | 预览里的工作区清单 |
| `app._inbox.pending_messages(key)` | 预览里的待收消息数（三种地址写法去重后求和） |
| `app._destroy_agent(...)` | 执行删除，`before_effect` 回调里做认领 |

确认流程的状态（快照比较、认领、完成、重放）现在写在 edge 里。同一类的 `agent.reset`
已经把这些放进 `core/app`：`agent_reset_preview(spec, name, *, caller, session)` 与
`agent_reset(spec, params, *, caller, session)`，edge 只做调用方准入、拒绝目标与错误映射。

## 2. 方案：照 reset 的形状搬进 core/app

新增两个公开成员，加进 `AgentPort`：

- `agent_destroy_preview(spec, name, *, caller, session) -> dict`
- `agent_destroy(spec, params, *, caller, session) -> dict`

`AgentPort` 同时声明只读的 `owner` 与 `epoch`：`admit` 与 `_caller` 经 `confirmation_caller` 读取它们
（`agent.reset` 也是），端口目前漏列。做法与 `AdapterPort` 相同，应用已有这两项。

搬到 `core/app/application/actors/agents_admin/destroys.py`（现 552 行；该目录已有 7 个直接文件，不新增文件）：
`_snapshot`、`_workspace`、待收消息计数、`_replay`、`_Completed` 与 `confirm` 回调。
edge 保留：`admit`、`_caller`、`refuse_user_agent_target`、`refuse_main_agent_target`、
`translated_agent_errors` 与 `_failure` 的错误码收敛，以及调用两个端口成员。

账本 6 行全部移除。`_destroy_agent` 等仍是私有：edge 不再读它们，不必改名。
PAC GC（`domain/pac/actors/gc.py:324`）与 10 个测试文件对 `_destroy_agent` 的调用不动。

## 3. 必须保持的确认顺序

1. 预览：准入 → 拒绝用户 agent 与主 agent → 取 agent → 快照 → 工作区 → 待收数 → `issue`
   （快照存为记录参数，`resource_version` = `entity_token`）。
2. 执行：准入 → `lookup`；已认领则重放 → `current` 与记录的 `entity_token` 比较，不同则
   `PREVIEW_STALE` → `_destroy_agent(..., before_effect=confirm)`。
3. `confirm` 在删除预留与 `mark_destroy` 之后、任何副作用之前运行：重新取快照，与记录逐字节
   （`json.dumps(sort_keys=True)`）比较，不同则 `PREVIEW_STALE`；再 `claim`，已完成则重放。
4. 未认领或 `destroyed` 不为真：`PREVIEW_STALE`。成功：`complete`。
5. 失败：只有已认领时才把失败写进 `complete`；`BaseException` 中非 `Exception` 的照原样抛出。
   错误码不在声明表里时收敛为 `DAEMON_ERROR`，只有 `MODEL_CONFIGURATION_INCOMPLETE` 带 `data`。

搬动后第 3、5 步的位置变了（从 edge 函数到 app 方法），顺序与异常类型不能变。
现有测试 `tests/daemon/application/actors/destroy_confirmation/test_protocol.py` 直接 monkeypatch
`app._destroy_agent` 与 `app._agent_destroy_previews._now_ms`，搬动后仍有效；另加端口转发测试，
并把第 3 步的「先预留后认领」与第 5 步的「未认领不写失败」各做一次变异验证。

## 4. 未采用：只开窄成员

把登记表作为属性交出（照 `AdapterPort.adapter_remove_previews`），另开 `agent_home_token`、
`pending_message_count`，并把三个私有方法改名公开。edge 逻辑不动，改动更小，但确认流程留在
edge，与 reset 不一致，端口还多出 5 个只为这一个处理函数存在的成员。

## 5. 与其他 PR 的关系

- #1848（reset，草稿）：改 `agent/reset/*`、`main_agent/reset.py`、`cell_admin`，与本片没有同一文件。
  两边都会给 `AgentPort` 加成员时才可能冲突；#1848 不改端口。
- #1762（已合入）改过 `registry/_home_destroy.py`（`home_receipt` 的实现）。本片只经 app 方法间接调用它，不改该文件。
- `application/__init__.py:462` 一行建三个登记表（destroy、reset、adapter），本片不动。

## 6. 证据与验收

本片没有改名，不提交 LibCST manifest：实现 PR 在 Architecture 一节写明「无机械改动」，逐项说明搬动；只有评审或重放工具缺 manifest 就拒绝时，才补一个空规则 manifest。
本地：静态门（static-gates.sh）、端口一致性、焦点测试（destroy_confirmation、model_binding/test_destroy、
agent 契约、PAC GC）与上述变异；独立评审一次。契约不变：方法规格、错误码与结果形状都不改。
