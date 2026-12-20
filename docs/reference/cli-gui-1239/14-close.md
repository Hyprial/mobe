# 14　交付复查，界面、命令和服务端是否仍对得上

当前状态：未实现

状态行指 #1239 拟议的自动核查机制。下列检查已经在隔离环境运行。阅读顺序为[逐命令](latest-cli.csv)、[逐方法](latest-methods.csv)、[逐动作验收建议](intent.csv)，按 C 或 M 编号回到[证据分级](10-proof.md)、[问题索引](02-findings.md)和各次采样。

增补到 #1585 的邀请行为和 C123、C142 分类勘误见[第 15 篇](15-actions.md)。本篇的全表运行基线未变。

## 新一轮全量对账

- 实测 `dev@84802b5f36a05ad8c92884e262eb0dcb7948b8cc`，截至 #1573、#1572、#1570。文档另查到 `5fbc18951ca22d13af4e2ed5d19ae184d8e8f235`。后四次合入 #1580、#1576、#1574、#1571 的差异为 Markdown 和改名残留检查的例外清单。核对差异后沿用前一版本运行证据。
- 逐一枚举 Typer 命令树、命令清单、`METHOD_REGISTRY` 和 OpenAPI 的 `x-mobe-methods`。与 `711da4aa4` 同样得到 232 个操作、56 个导航组、275 个注册方法。288 次 `--help` 全部退出 0 且含 Usage。完整命令参数见[参数表](current/options.csv)。[命令表](latest-cli.csv)另列最新回调位置、帮助实测和建议。这里重跑全部帮助与请求，未重复执行此前 232 项业务命令。
- 275 个都有 MethodSpec。HTTP 声明 181 个，含 12 个占位，另 94 个无 HTTP。合并三种身份状态，275 个都触达过本机 IPC。方法表另列处理器、必填字段、确认、重试、写入、移动声明、各会话的可调性与实测状态。移动准入还要验设备、授权和阶段。`daemon.subscribe` 的参数变化见[11](11-followup.md)，是两版 275 份方法声明中有差异的一份。主 GUI 源码核对到本次版本，常规页面触发记录沿用 `711da4aa4`，本轮新实点见[设备和诊断](13-devices.md)。
- 查询与负例均用[验证账](07-evidence.md)的隔离办法。逐个按先前[传输记录](../../notes/cli-gui-1239-2026-12-20/transport-711da4aa.csv)的身份、方法、入口和入参策略复发。对照 HTTP 状态、主错误码或结果类别及 IPC 明示业务失败标志，1,352 次对应记录中类别改变 **0**。没有比较所有返回数据的内容。计数按请求，含参数拒绝和未授权。强制关停、触发真实更新等不会为了覆盖率放开。

| 隔离条件 | IPC | 同源 HTTP | 目录列出 / 允许调用 | HTTP 观察 |
| --- | ---: | ---: | ---: | --- |
| 未登录的 bootstrap | 273 | 169 | 169 / 11 | 158 次不可调用、8 次入参无效、2 个结果包、1 次无此登录操作 |
| 已有合成身份的服务态 | 274 | 181 | 169 / 167 | 37 个结果包、100 次入参无效、12 次找不到方法等，逐条见表 |
| 从设置取得身份的服务态 | 274 | 181 | 169 / 167 | 39 个结果包、100 次入参无效、12 次找不到方法等，逐条见表 |

如何解释一个反常值？M101 在这批中可能返回 `HTTP_BUSY`。将订阅与普通调用分开后，另一次有首帧的正例。两条证据都要保留。相反，M255–257 即使通过参数检查，当前处理器也没有成功分支。一次通用负例分不出这两种情况。

[验收建议](intent.csv)有 232 条独立的操作与反例。主入口建议分别为交由 Agent 代办 99、设置 53、会话 14、首次使用 9、本机 46、内部 8、待定 3。这里提出的操作包括尚待建设的步骤，不能拿来计算通过率。按 D04、D06 原检索规则对 `5fbc18951` 再查，分别有 96 个方法、85 个公开命令在对应文档集合里未命中完整词。不能推出没有任何使用说明。

## 新增与纠偏

| 编号 | 对象 | 观察 | 处置建议 |
| --- | --- | --- | --- |
| A18 | C226–C228、M255–M257 | `user key renew/rotate/revoke` 有命令、IPC 与声明，帮助已写明拒绝。`src/mobe/core/app/user_key/ipc.py:57–62` 对本机操作员明确拒绝并给 `USER_KEY_UNBOUND`，其他主体可更早拒绝。带正确形状的测试见 `tests/daemon/user_key/test_policy_ipc.py:68–84` | 从“未定位同义入口”的 72 条里单独标注 3 条。先按明确拒绝验收。这与命令初判的 5 个占位和方法表的 12 个 HTTP 占位分属不同判定。M258 签名另算 |
| D11 | IN-G10、C007 | #1571 安装蓝图说打开 macOS 应用的提示仍未出现在输出与帮助。#1526 后的帮助、`src/mobe/cli/commands/gui/commands.py:161`、`src/mobe/gui/install/report.py:121` 及 `tests/shell/gui/devtools/test_record.py:138` 已给出提示 | 将该项拆为帮助、原生环境下的打印、用户确实已有应用。前两项有实现和测试，第三项不能从提示推断 |
| D12 | GF-G10、M145–147 | `GLOSSARY.md` “通知”仍称目前只声明。运行表里 `notifications.list/seen/status` 有处理器，不能按声明占位处理 | 对照[逐方法](latest-methods.csv)区分实际读写与发送端会生成哪几种事件，补发起来源和受众测试 |
| D13 | IN-G9 | 蓝图把 `HOME_ACCOUNT_CONFLICT` 视作需要登记的外部操作错误。`src/mobe/core/app/onboarding/lifecycle/identity.py` 的 `project_home_account_conflict` 投影为 `IDENTITY_CONFLICT`。`tests/integration/home_binding/test_relogin_rename.py` 分别断言内部状态与公开回执 | 请契约负责人先核对字段层级。若有传输直接暴露内部码，需附具体入口和回执。不要只凭内部名字给客户端增加错误码 |

## 对照安装旅程 #1571

[安装蓝图](../../design/user-journey/install/blueprint.md)中的 G 号表示原文缺口，以下保留责任和未验证边界。

| 步骤与缺口 | 在本报告里如何处理 |
| --- | --- |
| IN-1、2，G1、2、6 | 下载安装、脚本结尾和 skill 的分发说明不在 daemon 表内。分别验未安装时的可获得性、首次下一步与对应平台。没有做真实安装 |
| IN-3，G7、8 | 原生壳的安装阶段、本地化与修复入口分开验。网页 host 的 200 不能覆盖原生错误恢复 |
| IN-4，G9 | 登录、状态查询、账号不一致分开。见 D13 和下列绑定回归。未接外部身份 |
| IN-5，G3 | 登录完成、设备就绪、选好运行环境分别读回。见[配置旅程](09-journey.md)，单次成功不能覆盖准备期间 |
| IN-6，G5、10 | `--help` 的发现性、`gui` 输出提示和打开应用三项分测。D11 有新证据。分组文案需按[新版帮助](11-followup.md)和产品裁定逐项核对 |
| IN-7、8，G4、11 | [诊断](13-devices.md)可读取信息。[开机自启](06-autostart.md)仍需状态、确认和独立读回，实际安装服务是否会打断正在代办的当前回合未知 |

## 对照群聊动态旅程 #1574

[群聊动态蓝图](../../design/user-journey/group-feed/blueprint.md)中 17 个缺口有些是产品裁定冲突，有些是入口缺失。一个反向例子是 M105–115 全部有声明，仍没有 `mobe feed` 命令组。

| 步骤与缺口 | 对账要点 |
| --- | --- |
| GF-1、2，G1、8 | 群发和小结生成分开。GUI 走 M091 `conversations.post`，CLI `message send` 走 `message.send`。没有找到手动请求小结的同义方法。自动生成需另验实际回合 |
| GF-3、14，G2、3、11 | M080 `conversations.block.edit`。自己原地改、替他人编辑、发接续帖三种意图不同。缺同义命令。先定作者与历史规则 |
| GF-4，G5、6、12 | M108 发布、M089 设置发布资格。发布自身小结和代发需分开。组织成员资格不能代替源对话可见性。未定位发布白名单命令 |
| GF-5、6，G7、9 | M105、107、109、115 读取详情、列表和状态。M092、094 对话已读与未读是另一组动作。不能拿消息 ACK 当作已读命令 |
| GF-7、8，G7 | M106、114 为点赞、收藏设置。需同时验证取消和列表重读，不能只比较有无 feed 方法 |
| GF-9、10、11，G8、17 | M091 的 `feedBlockId`、`idempotencyKey` 与回复上下文，M113 读评论。CLI 普通发送缺等价评论参数。结果未知时需按原键查询，不能再发一条试探 |
| GF-12，G10 | M112 相关动态、M145–147 铃铛分开。通知已读和对话已读对象也不同，见 D12 |
| GF-13，G13、14 | M111 解析引用不能代替取得链接、外发确认或让 GUI 定位帖子。未做真实外发 |
| GF-15，G4、15 | M108 的 `published=false` 是下架，源块仍在。影响预览、撤回后旧卡的评论拒绝和草稿保留均需验，见 U01 |
| GF-16，G16、17 | M110 恢复。需要检查断线后的草稿和权限变化，390 像素浏览器不等于手机真机。离线重试的结果须可查 |

## 新增实测

`84802b5f3`，环境同[13](13-devices.md)。以下为运行选择器，使用独立的短临时目录、虚拟用户和项目工具环境。

```sh
uv run pytest -q --tb=short tests/daemon/user_key tests/shell/cli/mobile
uv run pytest -q --tb=short tests/daemon/feed tests/integration/home_binding/test_relogin_rename.py tests/identity/onboarding/home_binding tests/shell/gui/devtools/test_record.py
npm --prefix gui run test:unit -- $(cd gui && rg --files tests | rg '(feed|notification|recap|tray).*\.test\.tsx?$' | sort -u)
```

按顺序为 186 passed、162 passed，各有两条依赖警告。GUI 19 文件 166 passed。运行选择会和旧批次重叠，不累加成独立用例数。

### 再查 U01 和 U12

用同一提交的构建物和真实 daemon，依次运行，未替换页面响应。`MOBE_BIN` 指向该工作树的已验证可执行程序。启动前已隔离 home、临时目录和网络。

```sh
cd gui
MOBE_ACCEPTANCE_DRIVERS=daemon MOBE_ACCEPTANCE_ACTOR_BACKEND=native node --test --test-concurrency=1 tests/acceptance/feed/withdrawal.acceptance.mjs tests/acceptance/chat/recap-draft.acceptance.mjs
```

| 样本 | 1440 px 与 390 px 观察 | 结论 |
| --- | --- | --- |
| 原始用例 | 两个草稿用例通过。另两个用例均在 `withdrawal.acceptance.mjs:63` 等待“还没有动态。”12 秒后超时。到达此处之前，发布成功及下架响应 `published=false` 的断言已经通过 | **2 passed，2 failed**。U01 可复现。U12 的构建文件丢失这次未见 |
| 额外诊断 | 工作树外复制撤回用例，只调整相对导入和等待文字，加打印读回。实际页写“当前仅显示本机动态。要找回其他设备上的动态，请先完成本人设备配对。”。两宽度从群历史独立取得 `published=false`。下架后的旧编辑器发送被 `BLOCK_NOT_FOUND` 拒绝，历史均为 3 → 3，输入保留。回到原群引用同一条小结成功 | **8 个 Node 测试项通过**，含父子测试。支持原用例的空态预期与未配对设备页面不一致。没有把这批替代为原用例通过，没有验证配对后的多机状态 |

**建议先裁定**未配对时应显示本机范围提示、空态或两者。独立证明撤回和草稿保留，可避免只看文字导致后面业务断言整段没执行。此处只记录复现方法，没有修改仓库测试。
