# 飞书入口与执行成员转交
当前状态：未实现

更换 Cell 入口后，原入口的 Agent 地址仍指向新入口。协调成员若用 Agent 地址找原执行成员，请求会再次路由到协调成员。mobe 需要让操作员辨认执行成员的地址，并检验该成员是否可以接单。

## 已观察到的现象

- 一个 Cell 包含飞书适配器、Claude 和 Pi。切换后，Pi 成功回复飞书私聊。
- Pi 告知用户已发出回执测试。Pi 的当前轮已结束，但没有核实 Claude 收到任务。
- 原 Claude 成员与 Agent 共用地址。源码规定，Agent 地址由当前入口收取。
- 新增具名 Claude 成员后，可以为该成员配置独立模型并启动终端。启动返回成功时，Claude 可能仍停在工作目录信任提示。信任确认后，终端由 `blocked/trust` 变为 `done`。
- Pi 向具名 Claude 成员发出测试任务。用户在飞书收到了原样回执。尚未验证 Claude 执行长任务时，Pi 能否回复新消息。
- 原 Claude 成员失去入口后，尝试向 Pi 发起独立消息。服务明确拒绝，返回 `UNSUPPORTED_TARGET`。原 Claude 成员和 Agent 地址共用收件地址，回执将由 Pi 读取。

## 待评审方案

1. 在 Cell 成员列表显示每个成员的可复制地址，区分 Agent 入口和具名成员。
2. 协调成员发任务给自己的 Agent 地址时，提示该地址会回到入口。不得静默改投给其他成员。
3. 在成员启动结果中区分进程已启动、等待人工确认和可接单。
4. 提供一次转交测试。显示协调成员发单、执行成员接单和协调成员收到回执各自的结果。
5. 飞书专属入口与 Cell 默认入口是否需要分开，由设计评审决定。当前 `cell.entry` 会影响发给该 Agent 的其他消息。

## 验收

- 在隔离 Cell 中切换入口后，仍可向具名 Claude 成员发单，回复只返回发单的 Pi 成员。
- 在 Claude 执行耗时任务时，Pi 仍可回复下一条飞书消息。
- 权限提示未确认时，界面不得把 Claude 显示为可接单，也不得代为确认。
- 故意把任务发给 Agent 入口时，界面能指出地址错误。用成员地址重发后，只执行一次。
- 端到端验收必须由 Pi 把 Claude 的真实回执送回原飞书会话。仅有进程启动或投递接受不能通过验收。

## 依据

- `src/mobe/core/app/application/actors/address_admission.py`：Agent 入口和非入口成员的发送规则。
- `tests/daemon/cells/member_messages/test_member_send.py`：具名成员发单、回执和拒绝场景。
- `tests/daemon/cells/member_messages/test_member_reply.py`：非入口成员处理自己收到的消息。

本稿只记录问题与拟议验收。不改变地址、权限或消息契约。
