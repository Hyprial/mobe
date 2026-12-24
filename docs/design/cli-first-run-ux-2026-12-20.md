# 首次使用的 CLI 体验：GUI 运行方式、帮助分组（2026-12-20）

> 「`mobe gui` 保持前台运行」和「不增加后台模式」继续有效：原定取代它们的[GUI 网页服务由 daemon 管理](../reference/decisions.md#d-gui-one-service)已于 2026-12-24 取消。

议题：#1461（父议题 #1454）。状态：已决定（负责人 2026-12-20，经协调者转达）：F13 选 A 并指向原生壳，F7 选 A，F8 否决。实现在 #1460 下进行。

来源：2026-12-20 macOS 真机安装与升级走查（#1454 的 F13、F7、F8）。同一议题中已修复的部分见 #1458
（升级、体检与日常 GUI 启动的人类输出）和 #1464（F14 文案）。

## F13 关掉终端，GUI 也随之关闭

现状：`mobe gui` 是前台命令。它启动同源的 Python 会话 host，打开一次性启动地址（`#grant=`，60 秒内只能用一次），
然后在前台等待。终端关闭（SIGHUP）或 Ctrl-C 会停止 host。直接打开不带 grant 的地址会显示 `SESSION_REQUIRED` 页。
`mobe gui start|status|stop|upgrade` 已退役，返回 `INVALID_ARGUMENT`（[GUI 退场台账 R04](gui-retirement-restore-ledger-2026-10-27.md)）。
#1458 已让日常启动只打印三行：地址、终端要保持打开并用 Ctrl-C 退出、关掉标签页后如何重新打开。

| 选项 | 内容 | 代价 |
|---|---|---|
| A 保持前台（现状加说明） | 不改行为。依靠 #1458 的三行说明和 F14 的页面文案告诉用户怎么做 | 关闭终端仍会关闭 GUI |
| B 增加后台模式 | `mobe gui --background` 启动后脱离终端，在运行目录写入地址和 pid；`mobe gui open` 向正在运行的 host 申请新的一次性 grant 并打开；`mobe gui stop` 停止 host | 恢复已退役的 `start/stop` 语义，需要撤销 R04 中对应的决定；要新增 host 端签发 grant 的本机入口、单实例与孤儿进程回收；Windows 需另行实测 |
| C 以 macOS 原生壳为窗口形态 | 不改 CLI。需要窗口体验的用户使用原生壳，它已经按 `--stdin-stop` 监督 `mobe gui` | 只覆盖 macOS；脚本安装的用户需要另装应用 |

推荐：A 作为默认，并在 C 可用的平台上，在 `mobe gui` 的说明中指向原生壳。只有当负责人认为“不开终端也能长期使用”是首要目标时才做 B，
并且 B 要和重新连接（F14 的后续）一起设计，因为两者都需要由正在运行的 host 重新签发 grant。

决定（2026-12-20）：按推荐执行。保持前台为默认；在 `mobe gui` 的启动说明和帮助中指向 macOS 原生壳。不做 B。
指向原生壳的文字不带链接（目前没有稳定的下载地址）：“如果你装了 mobe 的 macOS app，直接从「应用程序」打开它”；英文输出用同义的一句。#1474 合入后 install.sh 会把 mobe.app 放进「应用程序」，届时这条指引才对所有 macOS 脚本安装确定成立。

## F7 `mobe --help` 的术语过多

现状：顶层有 25 个命令，按注册顺序平铺。部分说明是多句的实现描述（如 `org` 提到 adoption record 与 orgfs publish marker，
`profile` 提到 MOBE_HOME，`workflow` 提到 PAC graphs）。帮助文本是公开表面的一部分，记录在 `contract/cli/surface.json`。

| 选项 | 内容 | 代价 |
|---|---|---|
| A 分组并改写首句 | 用 Typer 的帮助分组把命令分成“开始使用”（init、login、gui、doctor、version）、“日常使用”（message、agent、provider、adapter、config、log、daemon）和“高级”（org、profile、host、workflow、routine、user、mobile、socialware、logout、help）。每个命令的说明改成一句面向用户的话，细节留在子命令帮助里 | 需要同步重新生成 `contract/cli/surface.json` 和帮助清单测试；不删除任何命令 |
| B 隐藏高级命令 | 顶层只列开始使用和日常使用的命令，其余由 `mobe help --all` 列出 | 隐藏命令会降低可发现性，agent 和文档里引用的命令在帮助中看不到 |
| C 只改写说明 | 保持平铺，只缩短说明 | 改善有限，25 个命令仍然没有主次 |

推荐：A。分组名称与每条说明在实现 PR 中逐条列出供评审；术语以 [GLOSSARY.md](../../GLOSSARY.md) 为准。

决定（2026-12-20）：按推荐执行 A。

## F8 改名前的旧命令行工具

负责人于 2026-12-20 否决：mobe 不引用已退役的命令行工具。不做检测，不加体检行，安装脚本不提示，也不为旧名登记门禁例外。

## 不在本文范围

- `SESSION_REQUIRED` 页的重新连接流程：如果选择 B，与 B 一起设计；否则不做。
- 已修复的输出问题（F12、F15、F6、F13 的文字、F14 的文案）。
