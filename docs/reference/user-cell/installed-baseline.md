# UC01 · 旧安装的核对基线

原始安装盘点固定在 `70f985c515e0554525e3b0270b9e13d2ce07c4bd`。查阅当时的原文可用 `git show 70f985c5:docs/notes/user-cell-uc01/README.md`。本页按 #147 在改名后 `dev@084303fc` 上复演同一批样本。

UC09 人工演练需要分别核对已投递、本机或远端无法确认推送结果、以及没有可信账号绑定的访客。每条样本保留核对所需的身份或消息引用。队列记录、外部推送结果和用户已读是三种独立观察。未确认的外部副作用应保留原操作的回执，供操作人核查。

测试只使用 pytest 创建的临时 home 和隔离传输。快照只保留允许公开的字段，设备密钥、访问令牌和凭据不属于盘点清单。

| 情形 | 盘点时可核对的事实 |
|---|---|
| [已投递](../../../tests/fixtures/user_cell/uc01/delivered.json) | 核对账号绑定与设备代次、含隐藏项的 registry、有效 grantId，再按消息 ID 核对 inbox、发送方副本和 conversationId。该版本的已接纳回执可以同时出现 `queued:false` 和持久队列记录。 |
| [推送结果未知](../../../tests/fixtures/user_cell/uc01/unknown.json) | 跨 owner 接收机上的单个推送目标为 unknown。按原消息 ID 或幂等键重开持久回执都能查到原结果；同一请求重放仍只尝试一次外发。 |
| [访客](../../../tests/fixtures/user_cell/uc01/guest.json) | 本地访客与已知 owner 同名。重开用户目录后，访客仍只有独立的随机键，owner 与永久绑定均为空。样本将易变的八位十六进制后缀记为占位符。 |

复演命令：`uv run --locked --extra test pytest -q tests/integration/upgrades/user_cell`。已投递用例不让新 daemon 向旧地址 `user:op` 发送消息。它先从[切换前的冷启动输入](../../../tests/fixtures/user_cell/uc01/delivered-install/)还原两份 SQLite 库和原记录段，再用当前 daemon 的 `conversations.list` 按原会话 ID 找到会话单元，以 `conversations.history`、`message.status` 按原 ID 查询。冷备和回退后，按 inbox 与发送方副本各自的引用，核对原正文、摘要、发送方、收件地址和回执。`fetched / ACK_RECEIVED` 是本机收件回执；外部推送结果取自旧版隔离 gateway 的记录。

冷启动输入取自未修改的 `1e91582f9b3c20c103618b2604c24b144ee24fbd`，只含合成消息及其对照消息。要复取，先设置 `EXPORTER` 为本版 `tests/integration/upgrades/user_cell/historical_delivery.py` 的绝对路径，在该旧提交的干净 checkout 中运行 `PYTHONPATH="$PWD" uv run --locked --extra test python "$EXPORTER" /tmp/uc01-new-sample`（输出目录须不存在）。导出器先重跑旧版断言；单次运行的内部关联 ID 不作为跨次验收字段。

[旧 Agent 登记表](../../../tests/fixtures/user_cell/uc01/owner-agent.sql)来自同一旧提交。在临时 home 中由 `AgentRegistry` 和 `ensure_user_agent` 创建后，导出表结构与合成记录。GUI 契约测试先装入该表，再启动 daemon，分别核对默认查询和显式请求。

推送未知的用例仍使用隔离接收端和本机 ledger；访客用例重开本地用户目录。账号、设备和授权均为合成数据，含一条已撤销授权。上述用例不验证真实用户 home、远端设备或真实 IM。

改名后的新投递使用 `mobe:send:` 派生消息 ID。同一个合成操作在原样本中的消息 ID 是 `9f11a202-be4b-5d84-bdd8-b0a4b3adbb87`，新盘点中为 `8051c145-b351-52ed-9955-1aae3457504f`。UC09 对照已落盘历史时按原回执中的 ID 查询。

UC09 的逐机盘点表、冷备命令、三类样本签收和回退条件见[旧安装转向 User Cell 的人工切换](../../guides/user-cell-manual-cutover.md)。
