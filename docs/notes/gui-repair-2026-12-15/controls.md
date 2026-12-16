# 2026-12-15 补测记录与复跑方法

[双机现场、版本和操作号](README.md) · [修复规则](../../design/gui-repair-wip-2026-12-15/README.md)

**结果读法**　#883 的两端留存记录能证明原消息最后去了哪里。#899 的隔离对照能复现某一层的行为。不能把单进程对照算成两机收发成功，也不能用测试套件通过抵消现场失败。

## 1. 跨用户通信

**GUI17，C07.2、C08.2、C09.2。** #891 在第 220 和 272 分钟看到回信仍在出箱。后续仅按原消息 ID 查两个留存端的最终状态，不重新发问。问题与回复按会话及消息关联逐一核对。

| 提问方 → 回答方 | 回答方出箱 | 提问方重开历史 |
| --- | --- | --- |
| A → B 的 Agent | 3 条，包括 Agent 晚启动的留言，最终全部 TTL_EXPIRED | 只有自己的 3 条问题 |
| B → A 的 Agent | 2 条，最终全部 TTL_EXPIRED | 只有自己的 2 条问题 |

升级后两个方向的原问题各有一次 `ACK_RECEIVED`。五条答复从 `outbox.offline_hold` 到 12 小时过期。原问的确认只代表原问。回信已经生成，失败发生在生成之后、提问人可读之前。记录里的 `attempts=0` 不能证明没有网络活动。未取得权限拒绝证据。

复跑用两个不同所有者，各端先问自己的 Agent 作对照。再互问独立标记，另做一轮后台在线、Agent 晚启动。逐条保存提问 ID、会话、回复 ID 的摘要和相对时间。分别核对 `message.query`、回答方出箱事件与提问方 `conversations.history`。对照接收方身份、实际选路、暂停原因、恢复信号、对端确认。可从 `src/mobe/core/app/application/messaging/inbox_surface/` 下的 `reply/__init__.py` 和 `send_targets/uid.py` 查起。前者提交回信，后者只给当前绑定的本地对象临时注册收件入口。此处尚不能判定远端投递具体断点。

**GUI18，C01.1。** 同一组织双方分别在名册点另一位用户的“发消息”。`gui/src/features/org/impl/overview/org-overview-view-model.ts` 交出人的目标，`gui/src/features/chat-channels/impl/connected-chat.ts` 初始化只取 `targets('agent')` 并筛选可投递的 Agent。目标对照中缺少用户时无法解析，供给匹配目标后可解析。留存端查询用户目标各只见本机收件人。直接发送给对端用户仍超时，因此要分别跟踪页面选人和用户回执。仅在两端授权的测试身份内，按方向各用一个唯一标记，超时只查状态。

```sh
mobe message send --from "$LOCAL_TEST_USER" --to "$PEER_TEST_USER" --summary "$MARKER" "$MARKER" --json
```

#864 的跨所有者场景可作对照。KP-161 发生在旧组织邀请流程，仅有同名超时码，不能作为本次消息送达依据。

## 2. 启动、转交与求助

**GUI19–22。** B 留存的 `agent.cell.get` 读到 `revision=effectiveRevision=5`，两条连接存在。两个 Pi 成员均有模型绑定，父级未设首选 harness。GUI 只发名称时返回参数错误。再在各自的空测试工作目录，操作者明确同意目录后，按成员分别尝试。拒绝授权的对照不得带批准参数。

```sh
mobe agent start pi --name "$AGENT" --member "$MEMBER" --headless --cwd "$EMPTY_TEST_REPO" --json -- --approve
```

两次均报 `AGENT_NOT_FOUND`。两个留存操作都在 `agent.bind` 后进入 `harness.ensure`，在该步失败并补偿。报错对象解析为所属 Agent 的成员地址。#899 用 `tests/daemon/ipc/contracts/agent/inventory/enumeration.py` 的临时应用创建父对象，构造两个成员地址，分别作为绑定对象与独立 Agent 查找。

| 调用或输入 | 结果 | 仍需证明 |
| --- | --- | --- |
| 名称单独传入 agent.start | INVALID_ARGUMENT，要求指定 harness | 指定哪个已配置成员，应从用户选择与有效配置追溯 |
| 两个成员地址分别传给 binding_target | 两次都能找到所属 Agent | 启动调用链在哪里丢失父子关系 |
| 两个成员地址分别传给 require | 两次均 AGENT_NOT_FOUND，父对象本身可查 | 修复要保留非法成员拒绝，不能一律回退到父级默认成员 |

A03.2 单独看 `gui/src/features/agents/impl/edit/use-agent-edit-controller.ts` 的写入、读回和启动条件。A11.1、A12.2 对照同目录 `cell-diff.ts`，原入口与新入口均非空时才记录变化，因此第一次从空值设置会被漏掉。不得靠去掉写入确认或默认授权让启动继续。

**GUI22 的隔离对照。** 基于 `tests/daemon/cells/actor/test_routing.py` 中的 `test_runtime_bridge_routes_hops_handles_empty_retired_and_refused`，保留内存收件箱与测试执行器。将首成员到第二成员的两条匹配标签设为 `done` 和 `ask`，分别送入下一跳结果。另以无标签终态作反例。

| 路由输入 | 实得 |
| --- | --- |
| outcome=next，label=done | 第二成员收到第 1 跳、完成，原件结算 |
| outcome=next，label=ask | 第二成员收到第 1 跳、完成，原件结算 |
| outcome=done，无标签 | 直接结束，无下一成员 |
| outcome=refused，无标签 | 拒绝结束，无下一成员 |

这只验证显式标签能驱动已保存的连接。真实两个 Pi 的启动、触发与任务结算仍为 BLOCKED。复验需在 GUI20、GUI21 之后，从用户的原对话发起，分别核对第一成员的真实输出、实际匹配规则和第二成员的收件记录。不得修改触发语义来制造通过。

## 3. 登录与动态故障对照

以下三个临时样本在 #883 和 #899 分别执行。原始结果均相同。样本使用仓库测试夹具，输出字段由人工对照。**三个样本执行成功，同时复现了错误行为**。实施时要把正确结果写成失败断言。

| 操作 | 构造方法 | 观测 | 归因边界 |
| --- | --- | --- | --- |
| U05.1 | 用 `tests/shell/request_http/rebind/test_rebind_in_place.py` 的临时服务，令首次 ping 超时，查询 onboarding.status，再恢复探测。 | 503 DAEMON_UNAVAILABLE，dispatch=not-dispatched。恢复探测后读取入口 200。 | 现场四次约 5.05–5.23 秒，身份与设备已经就绪，原窗之后恢复。实验只证明前置探测可产生同类 503。还须区分真实首个慢调用与呈现问题。 |
| E08.2 | 用 `tests/daemon/onboarding/application/test_onboarding_gateways.py` 的隔离运行时。让身份源 begin 抛 IDENTITY_SOURCE_UNAVAILABLE，读状态，恢复源后换操作键手动登录。 | 旧操作 pending 且无 verification，新操作 OPERATION_IN_PROGRESS。 | 现场代理被阻断，关闭该测试环境代理后开始请求返回 200。代理引发故障，失败后被旧操作挡住可单独复现。#887 处理的是轮询 429，应单独回归。 |
| D13.1、D19.4 | 用 `tests/daemon/conversations/blocks/test_block_edit.py` 与同目录 `test_publish_policy.py`。创建群小结 version-1，编辑为 version-2，发布，按同一 ID 用 conversations.post 回复。改标签后下架，再按原 ID 回复。 | 原文 version-2，新引用 version-1，目标 ID 相同。下架后 published=false，群历史从 2 条变为 3 条，最后一条仍引用该 ID。 | 群成员有权正常回复。真实旧动态页也走群回复，旧页与原群的意图必须分清。仅在客户端预查可能与下架并发。 |

D13.1 对照 `src/mobe/core/app/application/messaging/inbox_surface/groups/messages.py` 取原群条目构造摘录的位置。区分编辑后新建引用与编辑前已存在的引用。D19.4 对照 `gui/src/features/feed/impl/blocks/use-feed-blocks-reply.ts` 的提交与清稿条件。D20.1 另查下架成功后群视图何时取得新状态，不以隐藏按钮代替写入保护。

## 4. 排除项对照

- V13.1 由两个留存端的 `org.network` 读到同一原组织 `acceptRequests=false`。以 `tests/daemon/identity/org_registry/test_org_registry_lifecycle.py` 的注册表夹具，默认组织始终带地址，普通组织按有无地址切换。无地址只请求默认组织，有地址请求两个。对照 `src/mobe/core/app/daemon_wiring/onboarding/org_registry.py` 的地址更新和发现条件。未更改真实组织策略。
- C10.1 用隔离真实 daemon、Chrome 与同一所有者两个测试 Agent。先在原任务发言，再向第二个 Agent 发问，通过测试端 IPC 回复并核对作者。该条答复的可见操作中未发现转回或转发。手工转述后原会话为 2 条，新增内容作者是用户，没有原回答 ID。仅核实当前入口，未证明跨用户回信能到达。

## 5. 对应仓库测试

macOS arm64，CPython 3.12，原生 actors ABI 1。#883 和 #899 各自运行下列焦点集，各 **269 passed，0 skipped，2 warnings**。#899 第一次因新工作树缺原生模块产生 44 个失败、47 个错误。核实两提交 `crates/` 无差异，校验相同平台的原生模块摘要，补齐后重跑通过。告警来自飞书 SDK 的弃用提示。保留首轮环境失败，不计为产品故障。

使用有匹配原生组件和测试依赖的干净工作树，设置独立的 HOME、MOBE_HOME、HARNESS_STATE_DIR、XDG 各目录及短临时路径。命令是隔离复跑模板，基线沿用同锁测试环境并指定当前工作树源码。下列测试不含以上临时注入、真实双机和模型验收。

```sh
MOBE_NETWORK_ISOLATED=1 MOBE_USAGE_DISABLE=1 uv run --locked --extra test pytest -q -p no:cacheprovider \
  tests/daemon/cells/actor/test_routing.py \
  tests/daemon/application/messaging/test_outbox_list_hold_reason.py \
  tests/daemon/user_agent/cell/test_cross_owner_receive.py \
  tests/daemon/squire/delivery/test_user_delivery_actor.py \
  tests/daemon/cells/user/handoff/test_serving_selection.py \
  tests/daemon/user_agent/cell/test_cell_document.py \
  tests/daemon/identity/org_registry/test_org_registry_lifecycle.py \
  tests/daemon/onboarding/application/test_onboarding_gateways.py \
  tests/daemon/conversations/user_target/test_user_send.py \
  tests/daemon/conversations/user_target/test_first_run_reply.py \
  tests/daemon/lifecycle/test_unified_agent_start.py \
  tests/daemon/ipc/contracts/agent/inventory/test_unified_member_start.py::test_two_active_members_survive_selective_release_and_generation_replay \
  tests/daemon/outbox/lifecycle/test_outbox_offline_recheck.py \
  tests/shell/request_http/rebind/ \
  tests/integration/request_http/onboarding/test_gui_admission.py \
  tests/daemon/onboarding/test_onboarding_runtime.py \
  tests/daemon/onboarding/issuer_proxy/test_issuer_proxy.py
```

从 #883 到 #899 比较 `gui/src` 和 `src/mobe`，仅设备登录轮询增加 429 处理。此差异核对不替代 #899 双机复跑。本次未改程序，未进行全部 GUI 点击、全量 pytest、公开发版或生产验证。
