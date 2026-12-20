# #1254 本人设备补齐 Agent 站内私聊历史

2026-12-20。对照[修复前记录](before.md)和[设计](../../design/agent-user-delivery-2026-12-18.md)。下表仅记录原始编号的 SHA-256 前 12 位。消息编号用消息本身的编号，原件回复取新回信的编号。

## 环境与核对方式

- A 是 macOS 的独立测试目录。J 和 B 是 Linux 的两个独立测试目录。A 与 J 属于同一人，已逐端通过 `mobe user device` 批准、核验和配对。B 属于另一人。通过账号核验邀请加入测试组织，分别发布测试用 Agent。
- 三端使用相同源码的 daemon、CLI、GUI。固定产品提交为 `7b796471c81b14991859692a56eda3174e27f4ad`。通过受管测试 Agent 会话运行 CLI，用测试用的模型进程驱动操作。身份、组织、会话授权、设备交换、回执和记录存储由实际服务处理。未配置外部推送。三个独立 Chrome 窗口从相应的本地启动器进入 GUI。
- 先从 `message targets` 核对当前目标。Agent 以自身身份向规范用户地址首发，用户给该 Agent 发问。Agent 在收到的原件上用 `message read`、`message reply` 回答，再用 `message send --to … --conversation …` 显式续发。每个动作只提交一次。
- 逐端用 `message conversation list` 找到本机文档，再按该文档编号执行 `message history --conversation …`。分别核对正文、方向、消息编号、条目内会话编号和份数。不同设备的本地文档号可以不同。用 `message status --from … --message-id …` 核实发送侧结果，再到实际浏览器重开会话读回。送达设备不能证明有人读过。

## 四步收发

| 首发方和接收方 | 会话 | 首发 | 用户发问 | 按原件回复 | 指定会话续发 | 结果 |
| --- | --- | --- | --- | --- | --- | --- |
| A 的 Agent → 本人 J | f762662cde9e | af050c3259fd | 0fa911f8ba4e | a37e91f27d7b | cdd0f6a6280a | 两端各四条，逐条一份 |
| A 的 Agent → 用户 B | 3053276e017f | ab58fc0d3521 | 99fb3a3b8bce | 3fee868ddacc | a283ddef3337 | 两端各四条，逐条一份 |
| B 的 Agent → 用户 A | 87b2dddd5667 | 6e375f4402c9 | d280f439690b | 5e46f4081d9a | 8fc94a522f9a | 两端各四条，逐条一份 |
| J 的 Agent → 用户 B，同机不同目录 | 1541280e3ac6 | c45d5ddf333d | 123404f95c34 | 4d9756458e1d | f56fe72f2ff2 | 两端各四条，逐条一份 |

第二组的回复有一次返回 `REPLY_SETTLEMENT_PENDING`。未补发。之后查到 `fetched/ACK_RECEIVED`，原件已退出待办，两端同一回复各一份。另测 A 与 B 本人互发，`0a7112d1b92a` 和 `cd0318e4fcf4` 均在双方历史各一份，发送端均得到设备回执。

## 缺项、断线和重开

- 旧记录缺项。基线已配对仍少首发和续发。更新后不重发，原会话补为四条。多组织冷启动时发现重复扫描同一设备、首条不通路径挡住后续路径。#1442 修正后再跑以上四组。已加载的本人会话在末条后 46 秒内核对齐全。冷启动扫描已有 22 份文档时观察到约 153 秒，不能承诺即时补齐。
- 本人另一台设备离线。停止 J 的隔离服务，A 的 Agent 向本人发送 `1ba5dd8501aa`。J 重启后 CLI 与浏览器均读回一份。
- 不同账号。B 在提交前不可用时返回 `TARGET_UNRESOLVED`，查无对应条目。恢复后另发独立消息 `06c8424d2d16`，收件一份。另测已受理后暂停 B 约 31 秒，A 发出的 `7ed6b2aa7380` 从 pending 转为 `fetched/ACK_RECEIVED`，恢复后约 60 秒内确认。
- 同机不同账号。J 发出的 `26b4491f2729` 在 B 暂停约 28 秒时待确认，恢复后约 44 秒内确认。随后完整重启 B 的隔离 daemon，CLI 和 Chrome 重开，前两条待确认记录各一份，原四步记录也仍各一份。

## 受控负例与边界

`uv run pytest tests/daemon/transport/owner tests/daemon/transport/inbox/test_direct_peer.py tests/daemon/transport/inbox/test_agent_direct.py tests/daemon/transport/inbox/test_user_return.py tests/daemon/cells/user/devices/test_device_pairing.py` 共 182 项通过。覆盖未配对、撤销、密钥错误、登录变化、退组、取消发布、翻页期间失效、重放、旧端仅有原件回信能力、旧版帧、伪造作者、错误组织和超长消息。旧端缺少历史授权证明时只收到提议，不能取得正文。另跑用户推送、用户发送与 Agent 直连对照 239 项通过。

这些拒绝和外部推送对照由测试进程构造，未在真实账号上撤销设备或投递到外部平台。旧版安装包混跑、生产组织、真实平台通知及人的已读均为 UNKNOWN。

## 集成验证

- 两个旧版转发场景曾以普通文本覆盖 daemon 发布的原子 JSON，基线和候选均在准备阶段失败。#1446 改为读取已有记录。实查缺行错误是 `unknown-doc`，仅对此短暂等待。其余错误仍立即失败。
- `2b7a820bb` 上 E2E-024 四个组合、E2E-025 和 E2E-028 通过。E2E-021 与其他测试并跑时有测试 Agent 启动超过 30 秒，同一提交停止新增并行分组后单独运行 6/6 通过。启动时限、断言和清理要求未放宽。
- #1447 追加两个常驻模块到已有凭据访问检查。两处 CI 失败均先在本机复现。三个相关测试文件由 2 败 86 过变为 88 过。解决与 dev 的清单末尾冲突后再跑仍为 88 过。
