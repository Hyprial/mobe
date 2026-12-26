# 11　新版帮助、改名、订阅和升级入口复验

当前状态：未实现

状态行针对拟议机制。这里按 `dev` 合入顺序记录实际试验，保留前次结果。[主体方法表](current/methods.csv)固定在 `711da4aa4`，新增证据在此叠加，避免把不同提交上的行为混成一次验收。

## 三轮官方浏览器验收

同一套 `npm --prefix gui run test:acceptance`，各用对应工作树、构建与隔离环境。数字是验收用例数，真实 daemon 与契约模拟两种驱动都在内。不能拿单个用例的标题推断用例走到了最后一个动作。

| 提交 | 通过 / 总数 | 未通过 |
| --- | --- | --- |
| `35ad2673f` | 66 / 69 | U01 两种屏宽的撤回、U02 准备消息 |
| `711da4aa4` | 64 / 69 | U01、U02、U11 等待平台接入、U12 缺构建文件 |
| `b63aab23acd795a59bb9b49587ba88143c5063cd`，#1479 | 66 / 69 | U01 仍在 1440 和 390 两组等“还没有动态。”超时 12 秒。U02 仍在准备消息时 SENDER_NOT_AUTHENTICATED。0 跳过 |

U11 和 U12 在第三次完整跑中通过，原因未定。U01 不能据此断言撤回数据仍在。U02 的 ACC-6 没走到全部 12 项占位按钮，不能从一条失败算出 12 个功能故障。见[首轮问题](02-findings.md)和[复采](08-delta.md)。

## #1526　帮助文案和改名操作

`e113d0735cbf14fce51f07c5aa446fe7157a37cb`。#1526 改的是 C007 的 macOS 引导和安装输出。重跑 288 条帮助路径均退出 0 且有 Usage，`check_cli_help_inventory` 通过。`uv run pytest -q tests/shell/gui/devtools/test_record.py tests/kernel/manysys/test_manysys_surface.py tests/kernel/manysys/test_process_and_host_primitives.py tests/shell/cli/surface` 得 64 passed。没有把原生应用安装、权限提示和首次启动计为实测。

**同一版另测 C080 → M050，改 Agent 名。** 临时 Agent，真实本机 daemon。先 `mobe agent rename audit-preview 审阅样本 --json`，返回 INVALID_AGENT_NAME。换合法短名成功，`agent.list` 核对地址相同，再恢复原名。浏览器 Chromium 159.0.8154.110，1440 × 900，进入“联系人”选临时 Agent，点“编辑资料”，修改“名字”，点“检查并发布”，最后点“发布”。

| 输入 | 检查页 | 发布时的 `agent.rename` | 独立读回 |
| --- | --- | --- | --- |
| 审阅样本 | 请求 0 次，发布按钮可用 | 1 次 HTTP 500，INVALID_AGENT_NAME，页面提示名称不符合要求 | 原名和地址不变 |
| sample-review | 请求 0 次，发布按钮可用 | 1 次 HTTP 200 | 显示名已变，地址不变 |

| 问题号 | 对应 | 事实 | 需裁定或复核 |
| --- | --- | --- | --- |
| A17 | C080、M050 | CLI 和网页都能改名，也都拒绝本次中文名字。网页允许走到最后一步才拒绝，未解释可用字符。用户输入不合规则却收到 HTTP 500 | 名字是否沿用现有字符规则、检查页是否提前说明、错误如何归类。未要求更改名字规则 |
| D07 | M050，Agent 改名 | `contract/identity/agent-naming.md:77` 仍写 HTTP 写入接通前不暴露。实际经网页发布成功，地址未变 | 复核契约文字的适用版本。按旧文字推导缺口会误报 |
| D08 | C032、M099、M069 | #1577 更新蓝图第 99、183 行描述 GUI 执行重启。对照源码及下面的实点，当前重启和版本记录都停在不可用提示 | 将目标流程与已接通动作分栏，保留 UP-G11 对齐目标，见[升级旅程](12-updates.md) |

定位从 `gui/src/features/agents/impl/edit/use-agent-edit-controller.ts:530`、`api/agent-writes.ts:186` 到 `src/mobe/core/domain/cells/kinds/agent/registry/naming/__init__.py:107`、同目录 `_core.py:184`。字符规则 `^[A-Za-z0-9][A-Za-z0-9._-]*$` 还要结合其余校验，不能只看这一行推断所有允许值。这里未对其他显示字段作同样判断。

## #1548　方法总量不变，订阅对象可以变

`16411b8b4d526524c28732519b78ea39153fd8d9`。M101 `daemon.subscribe` 新增可选 `directPeer`，与 `conversationId` 互斥。复查声明、OpenAPI、生成端与构建，扫描 393 个业务文件，137 个方法有调用线索、154 个有属性引用线索、156 个在两者并集中，HTTP 声明仍为 181。**只比较名字集合会完全错过这次改动。**

测试使用真实会话 host、本机 daemon 和浏览器同源 POST，`Accept` 为 `text/event-stream`，携带会话下发的 view、generation、catalog digest。正常页面已有订阅时，叠加的直接请求先碰到 429 HTTP_BUSY。保留这个现象，不用它判参数是否合法。复查分别启动隔离环境，让页面离开主应用、留在同源静态资源页，释放旧连接后等 1.5 秒，再逐个请求、读首帧并取消。以下是直调结果，不是五次界面点击。

| 请求 | 未写测试登录记录 | 测试登录代次 1 |
| --- | --- | --- |
| 空选择器 | 200，open | 200，open |
| 另一人的规范 UID | 403，SENDER_NOT_AUTHENTICATED | 200，open |
| 本人规范 UID | 403，SENDER_NOT_AUTHENTICATED | 400，INVALID_ARGUMENT |
| 显示名别名 | 400，INVALID_ARGUMENT | 400，INVALID_ARGUMENT |
| 同时给两个选择器 | 400，INVALID_ARGUMENT | 400，INVALID_ARGUMENT |

两组会话均列出 169 个方法、167 个可调。测试登录使用 `tests.daemon.service_grants.binding.commit_login(home, 1)` 的合成记录。open 首帧未见 messageId、directPeer、conversationId。这里只证明开流和选择条件，尚未证明实际两人的消息送达、断线补发或第三人隔离。

同一环境顺手核对调用身份。没有记录时 `user.profile.get` 被 CALLER_NOT_AUTHORIZED 拒绝。加入记录后读取、写入成功，拿旧修订再写得 PROFILE_REVISION_CONFLICT，独立读取保留第一次结果。两种条件下 `routine.audit`、`workflow.list` 和 `workflow.history.list` 仍为 PAC_PRINCIPAL_UNVERIFIED。页面目录显示“可调”无法替代操作时的身份检查。

- `uv run pytest -q tests/daemon/ipc/subscription tests/daemon/transport/inbox/test_history_receipt.py tests/shell/request_http/launch/test_subscription.py tests/tooling/contracts/request_declarations`，84 passed。`tests/daemon/ipc/subscription/test_subscription.py:215` 使用两个应用对象、本机 IPC 和测试操作员前提，核对目标重同步和无关订阅。宿主发请求的用例有替身。
- `npm --prefix gui run test:unit -- tests/app/backend-subscription.test.ts tests/chat-channels/people-direct.test.tsx`，33 passed。为界面单测，使用模拟 API。
- 后续 CI 应比较选择器、互斥条件、事件形状、调用主体与并发条件。记录“谁订阅谁、何时收到什么、何时不应收到”，才能判断订阅适用范围。

## 同版实点设置里的两个占位动作

`npm --prefix gui run test:unit -- tests/features/settings`，105 passed。另开独立浏览器与真实 daemon，在设备页打开重启，在“服务更新与迁移记录”点“查看版本记录”。前者 `daemon.restart` 请求 0 次，后者 `autoupdate.history` 请求 0 次，均出现不可用提示。页面有 `daemon.status`、`autoupdate.status` 请求，另经 IPC 核对状态，进程仍运行且未更换。没有执行重启和升级。

M099、M069 的占位可从 `src/mobe/core/edge/api/request_catalog/account/__init__.py` 等登记与[逐方法表](current/methods.csv)复核。#1577 随后合入的蓝图是文档变更。结论用于判断当前界面，不能据此断言 CLI 本机重启也不可用。
