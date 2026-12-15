# 2026-12-15 首批调查和成员启动复验

[原操作和回执](README.md) · [实施安排](../../design/gui-repair-wip-2026-12-15/pr-plan.md)

基线 #902 `1fb6da4025981bd4b2b9231e1c222520d85be67c`。下列记录分别标明隔离应用、控制器、两台实际设备的证据。两台留存设备仍运行 #883 的测试安装。本次只读核对了登录、组织和用户候选，未向原会话补发消息。新启动复验在独立临时环境进行。

## GUI17 · 原问已确认，回答仍滞留

C07.2、C08.2、C09.2。原始双机现象为回答端生成了回信，提问端读不到。为分开验证路由和实际收件，在 #902 使用 `tests/support/golden/app.py` 组合的应用和内存网络。固定发问设备在线，向同一 Agent 的收件箱写入一条合成请求，调用 `message.reply`。只换原始发送者。

| 对照 | 原问确认 | 回信排队 | 其他读回 |
| --- | --- | --- | --- |
| 本机绑定用户 | 是 | 否 | 本机收到 1 条 |
| 另一用户 | 是 | 是 | 会话和引用仍匹配，出箱尝试 0，直接发包 0，用户推送调用 0 |
| 同一 Agent 向另一用户改用普通发送 | 不适用 | 不作回信判断 | 记录到 1 次用户投递请求，未测送达 |

“远端回信不应停在队列”断言失败，另两项通过。`inbox_surface/reply/__init__.py` 提交给通用收件箱。`send_targets/uid.py` 只为本机绑定身份登记临时入口。`inbox/actor/worker.py` 在投递前检查目标地址在线，来源机器在线不能推出该用户地址在线。现有普通发送采用另一种交接，见[用户接收设备的设计](../../design/user-cell/architecture-and-implementation.md)。直接换成推送不能证明会话收件、引用或权限正确。下一步要核对可验证的接收设备和回执，并做两端原窗口复验。

## GUI18 · 名册可以选人，聊天没有接住用户

C01.1。#902 的 `gui/tests/features/org/org-overview.test.tsx` 点击「给 bob 发消息」后只断言导航目标。加一组临时 jsdom 对照，给 `ConnectedChatController` 分别提供一个标成可投递的 Agent 和用户，初始化后调用 `select`。Agent 能选中。用户一侧仅请求 agent，保留用户 0，选中值仍为空。合计 1 失败、12 通过。对照测试没有在浏览器发出真实私信。

- 前端见 `gui/src/features/chat-channels/impl/connected-chat.ts` 的 `initialize` 和 `select`。目录查询、过滤和选择都只允许已登记的 Agent。
- 两台留存测试端仍在同一当前组织，分别用 `targets` 查询 user，均只有一行 `local-inbox`，对方候选 0。#902 的 `messaging/status/views.py` 只从本机绑定生成该行。只把前端的查询种类改成 user 仍取不到另一端。
- 原 CLI 投递超时单列。不能从页面拒绝选择推断对端拒收，不能凭名册展示名构造收件地址。

## GUI19 · 显式启动具名成员

A13.1，实施 #905，提交 `3a1ceed3f9e58f4dfc43b717d6d805fb0eedb433`。见[原始步骤](README.md#op-a13-1)。基线 `agent.bind` 已能识别父 Agent 和成员。`src/mobe/core/app/application/wiring/transport.py` 的 worker_channel 在准备运行目录时却将成员通信地址当成 Agent 来查，`prepare_runtime_context` 抛出 `AGENT_NOT_FOUND`，进程尚未启动。原多成员启动测试替换了启动器，未走到这个查找。

本次让运行目录按所属 Agent 解析，消息地址和会话仍归各成员。在 macOS arm64 和 Linux x86_64 分别使用临时 home、独立 daemon 运行时、私有 IPC、真实 Pi 和合成 Agent。Linux 使用测试安装的依赖和原生扩展，加载固定版本源码。工作目录为独立空 Git 仓库，Agent 的配置目录是同级目录。两个版本逐一运行如下命令，另从 daemon 独立读出 PID、生命周期绑定、路由和成员目标。

```sh
mobe agent start pi --name worker --member harness --headless --cwd "$EMPTY_GIT_REPO" --json -- --approve
mobe agent start pi --name worker --member harness-2 --headless --cwd "$EMPTY_GIT_REPO" --json -- --approve
mobe agent list --json
```

| 环境 | 修前 | 修后 |
| --- | --- | --- |
| macOS | 两个成员均找不到 Agent，启动 0 | 两个启动均 accepted 和 running，两个不同 PID，两个成员的绑定、路由均存在，成员目标均在线 |
| Linux | 两个成员均找不到 Agent，启动 0 | 同样启动 2 个进程，分别查到两个成员在线，绑定和路由均存在 |

- macOS 另测明确拒绝批准、工作目录不在 Git 仓库内，仍报 `HARNESS_LAUNCH_UNTRUSTED`。隔离进程关闭后没有改动留存测试账号。
- 回归文件 `tests/daemon/application/ports/test_daemon_home_runtime_wiring.py` 经 IPC 进入实际组装，替换最后的 Pi 进程。相同文件原版 1 失败、3 通过，修后 4 通过。另核对错误成员参数、目录拒绝、不同会话和所属 Agent 的身份。
- 调用点及相关启动回归 58 文件收集 884 项，880 通过、3 跳过、1 失败。macOS Codex 临时符号链接被目录校验拒绝，原版同名测试单跑同样失败。详见 #905。保留原安全检查。
- **尚未结案。** 两端 `agent.list` 仍显示父 Agent 离线。这一轮未发布入口成员、未配真实模型、未做跨机消息。只证明两台机器能分别显式启动两个成员。快捷启用见 GUI20，入口配置见 GUI21，转交和求助见 GUI22。
