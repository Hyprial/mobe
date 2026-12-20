# 已合入的设备工具契约与实现核对（2026-12-17）

本记录补充[原交接](implementation.md)及[网络路径复验](device-download-port.md)。前两份记录的设计待决状态和自动安装可用范围已由以下核对更新。

## 范围

- [双人演示交接](../../design/user-journey/overview_materials/dual-demo-522/README.md)（#1177）和[设备工具契约](../../../contract/identity/device-tools.md)（#1214）已合入 dev，后者的合并提交为 `824e489caef3e877f778594913809fe874bae53c`。#1195 同步后，契约文件和[决策索引](../../reference/decisions.md)均与该基线一致，`d-device-tools` 唯一。#1186 的 caller、身份和参数选择规则保留。
- 仅添加 `user.provider.tools.inspect`、`install`、`operation`、`cancel` 四个本机操作员方法。按名称逐项比对 OpenAPI，原 266 个方法、169 条 HTTP 路径均保留且内容不变。现有 270 个方法和 173 条路径。客户端及 Contract Mock 由合并后的声明重新生成。
- 契约表中四个固定资产尚无逐项确认二进制适用条款和直接下载范围的记录。摘要与用户批准各自都不能代替条款确认。当前下载批准集合为空。检测不提供自动安装，直接安装即使有用户批准也会被拒绝。保留官方手动指引和复检。不得据此宣称已经执行安装或授权。
- 申请安装仍需明确批准。下载管理器按 daemon 隔离。测试通过隔离流和临时目录覆盖同一任务复用、摘要或大小不符、取消、停止信号、重试与旧回执失效。测试输入不构成对任何真实资产的批准。
- 设置、首次使用和 Agent 编辑继续共用 `gui/src/features/model/impl/views/DeviceTools.tsx` 与 `ToolInstall.tsx`。取消结果不明先查询已有编号。查询失败、编号不符或安装响应丢失时重新检测本机工具，不重放写请求，不由安装推断授权。手动路径保留原入口与选择。

## 红绿证据

同步后尚未修复的 `ba912fe8288d408d389facb7fe9f867b9b0b75d9` 在新增用例下，四个候选资产仍会显示可自动安装，三种回执异常均未触发复检。修正回执恢复后，另一条失败重试用例显示界面仍可根据旧检测结果提供重试（52 通过，1 失败）。现已让所有终态触发复检，等待新检测结果期间不提供安装批准。实际提供的开发工具 HTTP 文档为 3,150,557 字节，超过保留四分之一余量的 3,145,728 字节限制。通用派发和超时语义放在总说明，单项保留读写重试及身份规则。未改变容量、余量或断言。

在 Windows 的隔离环境以 `MOBE_ACTOR_BACKEND=reference-abi`、`PYTEST_ADDOPTS=-n0` 串行执行以下焦点命令。将第一条的 `--tb=short` 替换为 `--collect-only` 核对收集数。按参数顺序分别收集 5、15、35、30、9、30、39、17、1、34、40、39、1、145、1、52、7、32 项，共 532 项，532 通过，无跳过，两条依赖弃用警告。GUI 四个文件共 53 项，53 通过，无跳过。

```sh
uv run --no-sync pytest -q --tb=short \
  tests/core/edge/api/provider/test_device_tool_ownership.py \
  tests/core/edge/api/provider/test_device_tools.py \
  tests/core/edge/api/provider/test_account_requests.py \
  tests/core/edge/api/provider/test_switch_requests.py \
  tests/core/edge/api/provider/test_login_status_wait.py \
  tests/daemon/contract_mock/test_mock_contract.py \
  tests/daemon/ipc/contracts/agent/test_lifecycle_specs.py \
  tests/shell/request_http/test_catalog.py \
  tests/shell/gui/devtools/test_schema_size.py \
  tests/daemon/ipc/contracts/test_method_specs.py \
  tests/daemon/ipc/contracts/routine/control/test_control_declarations.py \
  tests/integration/native_harnesses/test_native_resident_inventory.py \
  tests/shell/login/device/test_boundaries.py::test_t11_daemon_tree_never_imports_login_or_names_the_credential \
  tests/tooling/architecture/lint/test_provider_term_lint.py \
  tests/tooling/architecture/network/test_network_reachability.py::test_checked_in_baseline_keeps_repository_gate_green \
  tests/tooling/contracts/test_daemon_openapi_contract.py \
  tests/daemon/golden/test_golden_manifest.py \
  tests/shell/http_contract/test_projection.py
cd gui
node node_modules/vitest/vitest.mjs run --maxWorkers=1 \
  tests/features/first-use/first-use-onboarding.test.tsx \
  tests/features/settings/contract-gap.test.ts \
  tests/features/model/provider-accounts-api.test.ts \
  tests/app/routes/device-route-module.test.tsx
```

未在用户设备安装程序、注册服务或写入凭据。真实下载、第三方授权、双机跨设备群聊及原生壳体验未实测。
