# 当前设备的第三方依赖

`user.provider.tools.*` 通过既有 local-operator 准入。本机操作员才能使用。GUI 只能提交枚举，不能传 URL、目的路径、命令、摘要或用户身份。登录、组织和群聊不调用这些方法。

- `inspect({tool})` 只在当前 daemon 的绝对 PATH 目录找 magpie、codex、claude、pi 或 agy。读取版本和 Magpie 的 daemon status，超时或输出不可识别时保留未知。没有长期服务的引擎显示按需运行。Magpie 版本下限沿用 [create-only](provider-key-methods.md)，0.1.5692 和 0.1.6098 有仓库验证记录。Pi 采用 [SDK 准入](../../src/mobe/core/edge/adapters/harness/pi/bindings/launch.py) 的版本集，CLI 版本不证明 SDK 装配。其它未验证版本保留未知。
- `install({tool:"magpie", approve:true})` 需要用户批准，当前 daemon 同时只有一次下载。只在非 root 的 Linux 或 macOS、amd64 或 arm64 上向已加入 PATH 的用户自有且不可由组或其他用户改写的 `~/.local/bin` 发布，目标必须不存在。不写系统目录，不改 PATH，不调用 shell，不打包或重分发第三方程序。
- `operation({operationId})` 读取最近一次下载的字节、总量与阶段。`cancel({operationId})` 请求取消。发布前观察到取消就清理暂存，原子发布完成后不再删除程序。失败不重试。丢回执、daemon 重启或新操作替代旧回执时重新检测，不自动重发。安装完成后再读版本和服务，授权独立确认。

## 来源

[Magpie 官方文档](https://usemagpie.ai/docs/start) 指向[签名发布仓库](https://github.com/yetone/magpie-releases/releases/tag/v0.1.5692)。[上游源码](https://github.com/yetone/magpie) 使用 MIT 许可。2026-12-17 按 release API 对上述四份 magpie-cli 资产的字节数、SHA-256 固定在 [tools.py](../../src/mobe/core/edge/api/request_catalog/provider_accounts/tools.py)，Linux amd64 与[现有 CI](../../.github/workflows/magpie-accounts.yml) 一致。只允许 GitHub 官方发布资产域名重定向，校验通过后才添加执行权限。更新版本须重新核对四份资产与兼容性。Windows 安装位置、引擎包的适用条款和完整校验链未确认，仅链接官方指引。

网关服务可能由后续明确的服务商访问按既有逻辑注册或启动。Codex、Claude Code、Pi 的网关授权统一读取服务商目录，Agent 仍需单独选择模型。Antigravity 的原生登录及 Agent 自有 Google 凭据不由网关回执证明。
