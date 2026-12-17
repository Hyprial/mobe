# 反馈 16  ·  新添的 Codex 成员首次收信

2026-12-16 在 macOS 源码环境复验。代码起点为 `360f8acb68a63e8e630a731cef214c3b791e2008`。使用隔离的应用目录、真实 daemon、Chrome、Codex app-server。独立测试目录只提供测试模型，回答来自仓库的 `contract/e2e/_fake_provider.py`，允许模型服务请求调用回复工具。浏览器没有替换业务请求。未使用个人模型凭据。

## 故障和判断

创建前添加一个成员后，页面只列这一个。创建后系统还列出本体，旧页面只标「未选模型」，看起来像多加了一个要配置的成员。独立读回表明已发布的入口仍是刚添加的成员，模型选择也匹配。首次启动请求返回 HTTP 500 和 `HARNESS_START_FAILED`。三次内部尝试均把持有工作目录的 Agent 地址同该成员的启动地址直接比较。切到本体才能通过这处检查。

本体保留原有的完整地址检查。具名成员仍在本体准备的工作目录下运行，守护进程交给启动器的通道和启动参数须持有同一个运行上下文。只有准备完成、有启动凭证、所属 Agent 名称、运行类型、所有者、设备和编码后的成员地址都一致才能启动。拒绝换用其他 Agent、同名的其他设备、其他成员或未经确认的上下文。成员页在创建前解释本体，创建后标明本体及其是否为入口。不会改写保存的入口、默认模型或收件人。

## 复验方法

1. 从「新建个人 Agent」进入「成员」，只添加一个 Codex 成员，选测试模型。确认创建提示。点击创建，按页面要求确认启动。不为本体选模型，不切换入口。
2. 读回 `agent.list`、`agent.cell.get`、`agent.model.status` 和 `targets`。断言入口是新成员，模型意图匹配，只有这位成员在线。本体显示「非入口，可稍后配置」。
3. 在聊天中打开该 Agent，发一条有唯一标记的问题。核对浏览器只提交一次 `message.send`，目标为所属 Agent。用独立 IPC 查询 `conversations.list`，按会话编号或对应旧编号定位，再用 `conversations.history` 读取。核对原问编号、双方方向、不同消息编号、同一会话和回复正文。重新打开同一聊天确认可见。

| Chrome 视口宽度 | 启动 | 发送 | 历史 | 两条记录的时间差 | 页面错误和意外外联 |
| --- | --- | --- | --- | --- | --- |
| 1440 | 一次 HTTP 200 | 一次 HTTP 200 | 一问一答 | 972 毫秒 | 0 |
| 390 | 一次 HTTP 200 | 一次 HTTP 200 | 一问一答 | 359 毫秒 | 0 |

两端各记录 40 次浏览器请求，均用独立临时目录。时间差只描述受控回信。原生安装包、外部付费模型和跨机收发为 UNKNOWN。此处验证启动和普通私聊，试聊按钮以及成员运行状态另列反馈 12。

## 回归

- 用 `uv run pytest tests/daemon/application/ports/test_daemon_home_runtime_wiring.py -k test_codex_client_uses_the_selected_worker_and_its_owning_home`。修前本体通过，两个具名场景失败，修后三种都通过。覆盖空格编码、错误设备、所有者、成员、缺通道和未经准备的运行环境。
- `npm --prefix gui run test:unit -- tests/features/agents/edit/agent-edit-view.test.tsx` 修前新增两项失败，原有 26 项通过。修后 `npm --prefix gui run test:unit -- tests/features/agents tests/theme-contract.test.ts` 399 项通过。共享实现为 `AgentEditView` 和 `sections/MembersSection`，`npm --prefix gui run build`、`verify:dev-product-parity` 和 `verify:dev-browser-parity` 都通过，双入口浏览器 17 项通过。
- 按 `CodexAppServerClient`、`AgentRuntimeContext`、`resolve_agent_runtime_context`、`prepare_runtime_context` 的直接调用方及 Codex 启动套件取并集。对下列文件执行 `uv run pytest --collect-only -q`，文件计数和总数均为 682。相同文件参数执行 `uv run pytest -q -rs`。首次在进程退出时卡住，单独运行 `test_headless_resume_start.py` 在原始代码也能复现，13 项结束后停在原生 actor 引擎关闭阶段。测试只关了几项资源。现在卸下同步测试替身再关闭整个测试应用和目录租约，不改变产品退出流程。

原先卡住的 13 项已正常退出。合并执行 45 个文件，进程正常退出，679 项通过，3 项为需要单独开启的 Claude SDK 真机探针，跳过项未计入通过。

<details>
<summary>焦点测试文件与收集数</summary>

```text
32 tests/daemon/application/actors/model_configuration/test_gateway.py
13 tests/daemon/application/ports/test_daemon_home_runtime_wiring.py
15 tests/daemon/conversations/user_target/test_user_reply.py
21 tests/daemon/harnesses/agent_sdk/driver/identity/test_identity.py
14 tests/daemon/harnesses/codex/app_server/delivery/test_delivery.py
16 tests/daemon/harnesses/codex/app_server/ownership/test_ownership.py
11 tests/daemon/harnesses/codex/app_server/session/test_session.py
60 tests/daemon/harnesses/codex/app_server/startup/test_startup.py
1 tests/daemon/harnesses/codex/app_server/startup/test_version_warning.py
3 tests/daemon/harnesses/codex/native_home/home_contracts/provider_credentials/test_provider_credentials.py
18 tests/daemon/harnesses/codex/native_home/home_contracts/test_boot_products.py
10 tests/daemon/harnesses/codex/native_home/home_contracts/test_codex_arg0_npm_shim.py
5 tests/daemon/harnesses/codex/native_home/home_contracts/test_config_drift.py
11 tests/daemon/harnesses/codex/native_home/home_contracts/test_fresh_launch_validation.py
11 tests/daemon/harnesses/codex/native_home/home_contracts/test_home_contracts.py
5 tests/daemon/harnesses/codex/native_home/home_contracts/test_resume_model.py
22 tests/daemon/harnesses/contracts/test_harness_model_provider.py
104 tests/daemon/harnesses/contracts/test_reasoning_effort.py
13 tests/daemon/harnesses/headless/test_headless_resume_start.py
18 tests/daemon/harnesses/pi/configuration/test_pi_controlled_loader.py
12 tests/daemon/harnesses/pi/configuration/test_pi_provider_credentials.py
4 tests/daemon/harnesses/pi/configuration/test_pi_session_provider_rebind.py
13 tests/daemon/harnesses/providers/configuration/test_claude_context_window.py
1 tests/daemon/harnesses/providers/native_confirmation/test_codex_selection.py
7 tests/daemon/pac/authority/test_pac_carrier_identity.py
8 tests/daemon/turns/test_turn_stall_watch.py
4 tests/daemon/workers/test_worker_proxy_codex_seam.py
20 tests/identity/agents/configuration/test_agent_config_contract.py
12 tests/identity/agents/configuration/test_agent_env_close.py
12 tests/identity/agents/home/access/test_runtime_fence.py
15 tests/identity/agents/home/access/test_submission.py
6 tests/identity/agents/home/migration/p2/test_projection.py
16 tests/identity/agents/home/migration/p2/test_projection_modes.py
7 tests/identity/agents/home/migration/test_agent_home_p2_environment.py
10 tests/identity/agents/home/roots/lifecycle/test_launch_fencing.py
11 tests/identity/agents/home/roots/lifecycle/test_provider_auth.py
17 tests/identity/agents/home/roots/test_agent_home_census.py
3 tests/identity/agents/home/roots/test_agent_home_p23_cc_native.py
20 tests/identity/agents/home/roots/test_agent_home_shared_credentials.py
5 tests/identity/agents/home/test_agent_runtime_context.py
4 tests/identity/agents/runtime/test_git_identity_migration.py
11 tests/identity/configuration/test_p1_config_roots.py
5 tests/identity/provider_keys/structure/test_public_seams.py
18 tests/identity/providers/authentication/test_provider_auth_coordinator.py
38 tests/integration/profiles/homes/test_p2_config_rebind.py
```

</details>
