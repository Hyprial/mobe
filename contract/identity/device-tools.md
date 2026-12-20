# 当前设备的第三方依赖

本规范提交维护者独立评审，合入后约束后续实现。依据为 [#1177 双人演示交接](../../docs/design/user-journey/dual-demo-522/README.md) 和 Issue #912。原型中的进度、版本和授权结果仅供演示。本文不发布接口，也不代表工具已通过真实安装验收。

登录、加入组织、入群和提及已有 Agent 无须配置个人 AI 或安装工具。用户管理第三方依赖或选择接入方式时才按需检测。程序、网关服务、服务商授权和 Agent 模型绑定分别核对，安装程序不注册或启动服务，不写入凭据。

## 准入与方法

四个方法都是 daemon 的单次请求。IPC 和经会话 host 转发的 HTTP 请求遵循同一 `local-operator` 准入。沿用服务商管理的本机 IPC 来源和对端检查，拒绝 Agent、交互身份和请求自报的 `actor`、`sessionRef`，返回 `CALLER_NOT_AUTHORIZED`。调用进程不属于本机操作者拓扑（daemon 管理的进程或其后代）时返回 `LOCAL_OPERATOR_REQUIRED`，见 [本机操作者拓扑](../daemon-request/README.md#local-operator-topology)。回执编号不能代替准入。参数仅限下表列出的必填字段，不接受 URL、路径、命令、摘要或额外字段。参数不合法返回 `INVALID_ARGUMENT`，不启动安装。

| 方法 | 请求参数 | 返回值与重试 |
| --- | --- | --- |
| `user.provider.tools.inspect` | `tool` 为 `magpie`、`codex`、`claude`、`pi` 或 `agy` | 检测结果，只读，可重试 |
| `user.provider.tools.install` | 仅 `{"tool":"magpie","approve":true}`，布尔值必须来自用户对本次下载的明确批准 | 异步启动或复用正在进行的任务，立即返回回执，不自动重试 |
| `user.provider.tools.operation` | `operationId` 为安装返回的非空字符串 | 返回该任务当前回执，只读，可重试 |
| `user.provider.tools.cancel` | `operationId` 同上 | 请求取消并返回当前回执，不自动重试，响应时可能尚未取消 |

## 检测结果

只在当前 daemon 的绝对 PATH 目录查找工具。读取 `--version`，Magpie 另读 `daemon status`。单次探测超时为 4 秒。已有工具不重复安装。检测结果包含以下字段。

- `tool` 和 `platform` 标明工具和系统/处理器。`state` 在找不到程序时为 `missing`，读到版本时为 `installed`，版本探测失败、超时或无法识别时为 `failed`。`version` 为解析到的版本，未知时为空串。
- `service` 对 Magpie 取 `running`、`stopped`、`unregistered` 或 `unknown`。服务探测失败不抹去已读到的版本。其他引擎按需启动，取 `on-demand`。
- `compatibility` 取 `supported`、`unsupported` 或 `unknown`。Magpie 低于 [create-only 下限](provider-key-methods.md) 0.1.5692 时不支持，0.1.5692 和 0.1.6098 标为支持，其他版本未知。Pi 对照 [SDK 准入版本集](../../src/mobe/core/edge/adapters/harness/pi/bindings/launch.py) 判断，CLI 版本不能证明 SDK 已装配。无法判断的版本和其他引擎保留未知。
- `automatic` 只在 Magpie 缺失且满足下述平台及目录条件时才可为真。该字段只表示可提供选项，不能代替用户批准。

## 发布资产与适用条款

遵循[打包范围](../../packaging/legal/README.md)，mobe 不捆绑、镜像或重分发 Magpie。仅提议由用户设备直接从[官方指引](https://usemagpie.ai/docs/start)所列的[上游发布仓库](https://github.com/yetone/magpie-releases/releases/tag/v0.1.5692)下载 CLI。上游[源码许可证](https://github.com/yetone/magpie/blob/main/LICENSE)为 MIT，适用的副本或实质部分须保留版权及许可声明。源码许可本身不足以确认每份发布二进制及其依赖的条款。维护者须确认下列资产的适用条款和直接下载范围，未确认的资产仅提供官方手动指引。安装批准不授予模型服务使用权。

候选范围仅为 Linux 和 macOS 的 amd64（x86_64）及 arm64（aarch64）。2026-12-17 依据[发布元数据](https://api.github.com/repos/yetone/magpie-releases/releases/tags/v0.1.5692)核对以下四份资产，Linux amd64 与[仓库 CI 固定值](../../.github/workflows/magpie-accounts.yml)一致。固定地址为 `https://github.com/yetone/magpie-releases/releases/download/v0.1.5692/` 加表中文件名，仅允许重定向至 HTTPS 的 `release-assets.githubusercontent.com`。不得使用浮动版本或远程安装脚本。升级须重新核对来源、适用条款、兼容性、长度和摘要。

| 文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| magpie-cli-linux-amd64 | 100241570 | `e3c7e2bb8a6e00c546d6d0bee533b3ddf5a85db0f1ba4c848a52484f086562b7` |
| magpie-cli-linux-arm64 | 92143778 | `9991820550d7144064c5fe0274ffb28449f0dc4d6a87fdc3c557b994735c59f7` |
| magpie-cli-darwin-amd64 | 101592592 | `1e32d6d63b7b4c9e51d9a795c6fa1022003fd6051df2cbc5cd006747c7bcb6a0` |
| magpie-cli-darwin-arm64 | 94187810 | `16953cb70de147bc2cd1efe085030fa049c536b8de0a20184dc64404660db5a5` |

## 单任务、发布和恢复

1. 每个 daemon 在内存中仅保留当前或最近一次任务。并发批准请求共享同一进行中的任务和 `operationId`。只有前一任务终止后，新批准才可启动另一任务并替换旧回执。正在停止的 daemon 拒绝启动新任务。
2. 仅非 root 用户可安装。用户主目录、`~/.local` 和 `~/.local/bin` 均须为当前用户所有的真实目录，禁止符号链接及组或其他用户写入。目标目录须可写且已在 PATH 中，`~/.local/bin/magpie` 须不存在，包括失效链接。不得提权、修改 PATH 或系统目录。下载前和发布前均复查目录条件和已有命令。
3. 回执包含 `operationId`、`phase`、`received`、`total`、`reason`。阶段依次为 `starting`、`downloading`、`verifying`、`publishing`，成功终态为 `installed`。字节数是已接收量与预期总量，初始为 0。下载到目标目录下的私有暂存目录，逐块计量。仅在长度和 SHA-256 均匹配后赋予执行权限并以不覆盖的方式原子发布。失败终态为 `failed`，原因限 `download`、`integrity` 或 `destination`。其余状态的原因为空串。
4. 取消与发布按同一任务串行裁决。取消请求后以查询到的终态为准。发布前观察到取消或 daemon 停止信号时不发布，终态为 `canceled`。正常退出、失败或取消时清理暂存文件。终态再次取消只返回原回执，已发布的程序不删除。校验失败时绝不执行文件。
5. 无法启动任务或回执不可用时返回 `SERVICE_UNAVAILABLE`。其他 daemon 的编号、被替换的编号、重启后丢失的编号均不可用。结果不明时先凭已有编号查询，无法读取则重新检测，不推断成功或自动重发。失败后仅对仍缺失的工具重新取得批准。
6. Windows、其他平台或架构、其他引擎及不满足条件的目录均只提供官方手动指引。返回时重新检测程序和服务，仍缺失则保留指引与草稿。自动安装完成后同样复检。恢复原入口、引擎、服务商和授权方式，授权状态须再向相应服务商或原生工具核实。
