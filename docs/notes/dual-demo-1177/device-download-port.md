# 设备工具下载入口与合入设计核对（2026-12-17）

补充[原交接记录](implementation.md)。#1177 已于 19:53:09（UTC+8）合入 dev，合并提交 `da16bfa7c8e3325007457ca2959264a5b2a84726`，晚于 #1195 上一轮设计检查。保留原型和原交接材料。以 #1195 的 44 个变更文件和实际 PR 对象运行 `scripts/ci/check_design_first.py`，Issue #912 和 Design-PR #1177 已通过检查。

## 设计及规范边界

[设计交接](../../design/user-journey/overview_materials/dual-demo-522/README.md)覆盖跳过个人 AI、邀请入群、使用已有 Agent、按接入方式检测工具、明确批准后安装、清理与复检、保留草稿和授权分离。双窗口原型只验证模拟交互，未证明真实安装、授权或跨设备连接。

[设备工具契约](../../../contract/identity/device-tools.md)和[决策索引](../../reference/decisions.md)中的具体平台、架构、固定资产与适用条款、四个操作的准入及取消和回执恢复规则仍为待独立评审的提案。原型合入没有解决规范与实现独立交付的要求。未扩展可自动下载的工具范围。

## IPC 网络可达性

- `a53cdb33b10887403d0315e8d9064342a1b3aade` 的静态检查 50045843808 / 154279537336 在网络可达性门失败。本地同一命令 `uv run --no-project --python 3.12 python scripts/ci/check_network_reachability.py` 复现 4 条新增路径。两条经 `FetchReceiptPublisher._publish` 到传输，两条经转发控制器的 `status` 到请求。
- 四条路径均把 `provider_accounts.handle` 中未带具体类型的 `manager.install` 连到系统服务的 `ServiceManager.install`。实际接收者来自 `DaemonApplication.device_tools`，由 `core/app/composition.build_device_tools` 构造。设备工具管理器在后台线程下载并校验，IPC 返回回执。原有系统服务安装器未参与这条调用。
- 公开方法仍为 `user.provider.tools.install`，内部入口明确为 `DeviceToolManager.start_tool_download`。新增的 `test_install_dispatches_only_to_the_approved_device_download_port` 用仅暴露下载入口的注入对象验证未授权和未批准请求被拒，批准后只转发一次。旧实现到达批准分支后因调用不存在的 `install` 而失败。
- 取以上 dev 提交的 `src/mobe/core` 和原始基线，用相同脚本的 `--root` 核对。dev 与修复后均为 42 个边界、12 条已知路径，新增、失效、缺失均为 0。检查脚本和基线未改动。未使用真实下载、授权或服务。

WSL 在隔离目录用 reference-abi 和单进程运行 `uv run --offline --no-sync pytest -n0 -q --tb=short tests/core/edge/api/provider/test_device_tool_ownership.py tests/core/edge/api/provider/test_device_tools.py tests/core/edge/api/provider/test_account_requests.py tests/core/edge/api/provider/test_switch_requests.py tests/core/edge/api/provider/test_login_status_wait.py tests/daemon/contract_mock/test_mock_contract.py tests/daemon/ipc/contracts/agent/test_lifecycle_specs.py tests/shell/request_http/test_catalog.py`，收集与通过均为 176 项（5+11+35+30+9+30+39+17）。同轮 pytest (2) 仅 `test_checked_in_baseline_keeps_repository_gate_green` 失败，复验见 PR 正文。
