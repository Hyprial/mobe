# 受管任务的本机投递与回执

2026-12-21，在 macOS 上从 `2c0c52b31` 开始复现 #6。目标是停服跨过期限后，图所有者可以让同一节点收到新请求并继续。先排查到首次投递失败（KP-182）。本页只记录投递层，过期重启另测。

## 复现与决定

使用独立 home、进程、收件箱和登记夹具。CLI、daemon、工作图、原生 worker 和本地 SQLite 均为实际实现。Codex 使用仓库的确定性协议夹具，不连接模型服务。

1. 执行 `uv run --no-sync python contract/e2e/run-pac-workflow-unified.py`。首个 `build` worker 已记录 `thread/start`，30 秒内没有 `turn/start`。图以 `pac:deadline-expired` 失败，下游取消。
2. 另以 `on_failure: hold` 运行 `implement → accept`。在首个 13 秒期限内只读比对收件行和启动回执。入队地址末段是图内 worker 名，启动回执末段是正式 Agent ID。消息没有被领取。停服跨过期限再启动，图进入 `held`。所有者执行 `workflow worker restart` 收到 `running`，约 0.75 秒后再查又是 `held`。代次仍为 1，任务期限和对应时钟均为旧值。
3. 复用完成任务时的实体核对方式。在投递边界检查逻辑目标、名册、启动回执和当前注册实体。向核对过的正式地址投递，原请求、操作键、期限及存储的逻辑所有者不变。原生结果和队列过期也要求该身份。证明失效时不得回退到同名地址，无法解析的所有者不得匹配空收件人。

## 结果

| 实验 | 观察 |
| --- | --- |
| 直连模式及图写入服务 | 新的 12 个请求与结果用例在基线失败。另将收件人设空并让身份证明失效，修复前 6 例误判为相符。修复后 `test_managed_owner.py` 与 `test_managed_failure_attempt.py` 合计 77 例通过。 |
| 实际命令与原生回合 | 改后 `build`、`review` 分别显式完成。原脚本随后在原生失败分支误用逻辑名称对照正式回合 ID。日志中只有一个对应失败回合，身份与启动回执一致。校验改为同名、同图只允许一条开始记录，且必须使用回执里的正式 ID。新增逻辑名和其他正式 ID 两个反例。另有三个反例覆盖超时、原因缺失与未失败，原来均误通过。现在要求节点失败且原因为 `harness:HARNESS_TRANSIENT_FAILURE`。 |
| `uv run --no-sync python contract/e2e/run-pac-workflow.py` | 本机与跨节点均 PASS。覆盖首轮与依赖、借用、失败一次、清理、重启、撤销、旧请求隔离、定时任务及离线完成回传。 |
| 只改投递后再测 #6 | 首次请求地址与实际 worker 一致，确认已读入。保持任务未完成直到超时。绑定 worker 发起 `reset` 得到 `PAC_FLAG_NOT_SET`，迟到的 `complete` 得到 `WORKFLOW_REQUEST_STALE`。图所有者重启仍再次挂起，证明期限问题仍需单独修复。 |

`./contract/run-all.sh --isolated-only` 和 `run-pac-slice-2.py` 首批检查通过，后者未执行的 A、B、D 不计通过。E2E-018 在基线与此层均为 7 过 1 败，第二次到达时回复旧通知得到 `MESSAGE_REPLY_UNAVAILABLE`。另一次只读诊断看到该次调用前收件行尚未被取走，调用后同一行已获取、确认并消费。此项保留 FAIL，须单独检查测试脚本与原生回合的竞争。

未使用原故障设备、外部模型、正式账号、发布安装包或跨版本环境。跨节点使用同一主机上的两个独立 daemon。
