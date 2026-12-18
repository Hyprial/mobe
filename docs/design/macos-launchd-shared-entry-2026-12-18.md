# macOS 桌面与命令行复用同一安装的 launchd 入口

讨论见 [#1257](https://github.com/Hyprial/mobe/issues/1257)。沿用[桌面安装约定](../../packaging/clients/README.md#launch-install-and-initialization-contract)和[按 home 隔离服务](z8-per-home-service-implementation-plan-2026-11-15.md)的边界。

## 两个独立阶段

Gatekeeper 在应用执行前评估下载的应用。反馈中的 internal 构建使用临时签名。对照构建 [191ee78](https://github.com/Hyprial/mobe/actions/runs/50010022109) 的 ARM64 DMG 与发布的 SHA-256 一致，应用通过 `codesign --verify --deep --strict` 和 `spctl --assess --type execute`，结果为 Notarized Developer ID。此结论只覆盖该对照包。保留签名、公证、装订和系统检查。

通过系统检查后，桌面壳按安装回执选择解释器并运行 `init --service --json`。返回码为 0、顶层成功而 `service.ok=false` 且原因为 `service-install-failed` 时，壳显示 `SERVICE_INSTALL_FAILED`。服务错误有多种原因，原反馈没有保留具体原因。另案 #1235 的服务接管超时仍待单独排查。

## 可复现的故障

在 Apple Silicon 上，使用发布的 0.5.6.1 和 0.5.6.3 签名候选包内各自的 wheel 进行对照。每组使用无账号的独立数据目录和派生的服务标签。保持系统账号的 HOME，临时替换 HOME 会触发服务账号检查。使用真实 launchd，结束后卸载该组测试单元。

1. 经命令行注册，PATH 能找到同一工具环境的 `bin/mobe`。确认已受管，然后只卸载该测试 job，保留它的 plist。
2. 保持同一解释器、同一数据目录和同一 plist，用只有系统目录的 PATH 执行 `bin/python -I -m mobe.cli init --service --json`。此时选择模块入口，原先的 `bin/mobe daemon run` 被拒为外部文件。两个版本均返回上述服务错误。保持条件改用 `--no-service` 均能启动后台，恢复原 PATH 后均可注册。
3. 0.5.6.3 空目录先走模块入口能注册服务。随后从命令行检查，同一份已运行的服务被报告为 `attributed=false`。两种方向都需要覆盖。

以上复现证明存在一条可触发相同提示的路径。原设备的 plist、实际入口和具体失败原因仍然未知。

## 处理范围

仅在 macOS 注册和检查当前 home 的规范 launchd 单元时，允许沿用当前安装已经写入的两种标准入口。新安装维持现有入口选择。使用同一套选择逻辑检查、渲染和管理单元，避免 CLI 与桌面交替使用时误报失管。其他模板字段的漂移仍按现有规则处理。

- 只检查本 home 的规范 plist。验证标签、对应的 MOBE_HOME、程序和完整参数。候选入口只从当前解释器及其同一工具目录的可执行脚本推导。脚本须能证明属于本安装。不得从旧配置读取任意命令作为新命令。
- 只匹配受支持的 `mobe daemon run` 或 `python -m mobe.cli daemon run`。保留解释器的虚拟环境边界，不能按最终指向的全局 Python 认领。缺失文件、额外参数、包装脚本、不同 home 或工具目录、外部标签和不安全权限不得因本次变更得到额外授权。保留现有归属、权限、已加载单元路径和进程接管检查。
- 不改变安装回执优先级，不强制升级、不删除旧服务、不静默跳过注册。旧回执仍指向未修复的 CLI 时，需通过现有工具升级流程获得修复。保留显式的仅本次启动选项。Linux、Windows、公开字段和错误码不变。

## 验收

先写失败用例，覆盖两种入口互换、外部虚拟环境共用基础 Python、错误 home 和标签、非标准命令、权限以及无历史文件。再验证真实 launchd 的新装、已有未加载单元、已加载单元和反复启动，核对归属和实际接管。确认拒绝外部配置时不改文件、不停止其他服务。

发布验收需在无旧安装和保留旧安装的 Mac 上，通过实际分发渠道获取相同提交的正式签名包，按日常方式复制到应用程序并打开。核对实际 CLI 版本、登录页和自动启动状态。另在受控的注册失败场景点击仅本次启动，确认可进登录页且下次仍尝试注册。记录脱敏分类，避免保存原始服务详情、环境、路径和用户信息。包内 CLI 测试与桌面点击验收分开报告。
