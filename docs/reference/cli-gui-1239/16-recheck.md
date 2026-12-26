# 16　跟进开发分支，重新对照方法、调用和检查

当前状态：未实现

状态行指建议中的长期检查。实测于 2026-12-21 上海时间，`dev@a699792a107839a56789cc1131709b07c42dd097`。本篇覆盖合入 #1585 之后的两个变动。[第 15 篇](15-actions.md)保留邀请实验。查具体接口可从[动作表](latest-cli.csv)、[方法表](latest-methods.csv)和[问题索引](findings.csv)进入。

## 两个变化有什么影响

- #1586（`41969e16d`，190 个文件）调整 daemon 公共接口和导入路径。这类改动即使方法名未动，也可能导致启动、分派或结果投影异常。另开干净工作树，重做静态枚举、全部帮助和三组进程请求，另跑变更的 Python 测试。
- #1578（`a699792a1`，19 个文件）修改 GUI 指引、两份 skill 和不可用文案测试的说明。改变了对防线的理解。业务矩阵的第 6.1–6.5 节没有因此补齐。按原规则重查，D03、D04、D06 未命中分别为 163 个公开命令、96 个方法、85 个公开命令，逐项编号与 `711da4aa4` 相同。该结果只说明在指定资料范围中未匹配完整词。

## 同一批操作在新版本怎样

macOS arm64，隔离的 CPython 3.12.14、源码环境、原生后端、独立构建的 GUI。按[执行说明](07-evidence.md)使用专用临时 HOME 和合成设置，测试入口从本工作树加载，不把开发安装的元数据路径当作运行证据。关闭日常发现和自动安装。未测试发行包、真实账号、真实审批与外部网络。

对照 `84802b5f3`，方法注册和 CLI 回调提取、探测计划、三组 daemon 目录与三组网页可调用清单逐文件相同。`contract/daemon-request`、CLI 清单在 #1586、#1578 两次合入中均未改。网页业务源码相对 `84802b5f3` 只涉及 #1585 的 3 个邀请提示相关文件，见 A20。产品页面上哪些方法被用户操作触发仍按原观察版本计。

| 实际执行 | 数量 | 与 `84802b5f3` 的差异 |
|---|---:|---|
| 对每个命令路径独立执行 `--help` | 288 | 232 条可执行路径、56 个导航组，全部退出 0 且有 Usage。比较路径、退出码、摘要、长度和命中标志，0 条变化。未声称全文字节相同 |
| 未登录 bootstrap | 273 IPC + 169 HTTP | 会话列出 169、可调 11，请求分类变化 0 |
| 合成身份服务态 | 274 IPC + 181 HTTP | 列出 169、可调 167，变化 0 |
| 从设置取得身份的服务态 | 274 IPC + 181 HTTP | 列出 169、可调 167，变化 0 |

1,352 条按各场景执行顺序比较，去掉耗时字段，核对其余记录，包括方法名、通道、输入类别、HTTP 状态、调度标记、结果类别、错误码和可见的业务成功标记。没有比较敏感值或逐字节响应体。未登录跳过 `daemon.subscribe` 和 `shutdown`，两个服务态跳过 `autoupdate.trigger`。合并三组得到 275 个唯一 IPC 名，所有 181 个 HTTP 声明均发起过请求。输入包括拒绝用例、只读请求和合法操作，不能以该表计算功能成功率。按编号查到的请求分类见[逐方法](latest-methods.csv)，参数组合与成功证据仍按各自取样版本标明。

## 防线的准确强度

按[15 项命令](../../notes/cli-gui-1239-2026-12-20/gates.csv)分别执行，本轮需要比较分支的项目都指定 `--base-ref 0b46210d2`，不可用文案账本也显式指定该参数。14 项退出 0，`check_gui_request_architecture.mjs` 退出 1，仍报告 28 条含重复视角的诊断，见 U10 和 KP-434。另执行 `npm --prefix gui run build`、`npm --prefix gui run test:unit -- tests/architecture/unavailable-copy.test.ts`，构建和 5 条测试均通过。脚本本机通过、测试目录中存在用例、某个 PR 事件实际执行均分开记录。

| 现行措施 | 实际约束 | 对 #1239 方案的启示 |
|---|---|---|
| `gui/tests/architecture/unavailable-copy.test.ts` | 在当前树里双向核对文案与登记条目。源文件和清单同时新增时，当前树仍可相符 | 若限制增长，需从指定基线另取旧清单。单看两份新文件不够 |
| `scripts/ci/check_gui_unavailable_copy.mjs --base-ref …` | 本次手动通过，能比较旧清单。#1578 明确其为本地脚本，未见常规 gate 调用。当前仍靠评审确认只减不增 | 给规则登记触发事件、实际作业、执行命令与失败处理。检查文件放在 CI 目录不保证上云 |
| `gui/scripts/check-module-boundaries.mjs` | 构建调用，检查工作树内的边界和本次提交自带的 baseline。按 `gui/docs/module-boundaries.md`，基线不得增长靠评审 | 确认边界与确认旧例外没有增加应是两个判定 |
| `.agents/skills/gui-workflow`、`gui-style-correctness` | 指向启动指引、单一界面和能力呈现规则 | 常驻协调者要检查当前规则、局部裁定和运行状态。命令或页面改名、规则来源迁移也会改变结论 |

**一个不能按“有按钮”检查的例子。** 按 [GUI 规范第 4.7 节](../../../gui/docs/ui-development-standard.zh-CN.md#unavailable)，没有能力端口或只有无内容占位时通常不渲染。已有端口但本地已知拒绝时，保留操作，在用户点击后给通知，不发送无权请求。实际调用后遭拒则用其返回说明。加载、离线、失败和结果未知各有含义。另有 [#996 的局部决定](../decisions.md#d-gui-scoped)，共享服务、群内新对话与成员私信缺对应后端时，保留禁用的最后一步与待实现提示，先前可用操作仍可进行。对这些情况分别要求“不可见”“可点并提示”“可先准备、不可提交”，再验证请求数与读回。不能全部计作缺按钮，也不能全部计作已实现。

## C110 与 M061 终端交接

第 10 篇当时只取得 CLI 关联证据。这次增加真实本机 IPC 连接与 POSIX 伪终端。仓库原用例与临时的组合测试分开解读。

1. 用 `tests/daemon/harnesses/interactive/recovery/test_daemon_members.py` 的 `member` 夹具分别取 claude、pi 两种配置。使用隔离应用、模拟终端服务 `FakeHcServer`，不连接真实模型。复用 `tests/daemon/ipc/platform/test_tty_handoff.py` 的 `Host`、`serving` 和 `pty`。临时宿主在收到本地 IPC 后把 `_timed_handle` 交给真实 `METHOD_REGISTRY.invoke` 和应用，有效来源必须为本地 IPC。查看程序仍是测试进程。
2. 以 `daemon_request` 传递从端，先取得 attach 和不透明引用，主端读回测试程序输出。结束成员终端，第二次得到 ended，未再拉起查看程序。另开新终端，第三次取得不同引用，主端再次读到输出。额外对非 IPC 来源做注册表拒绝断言。单独运行临时用例两种配置均通过。这给出本机 IPC 返回的正例，未证明真实用户在交互客户端退出后能正常使用原终端。
3. 合跑上述临时测试与 `tests/daemon/ipc/platform/test_tty_handoff.py`、`tests/daemon/harnesses/interactive/member_channel/test_attach_catalog.py`、`tests/shell/cli/agents/tui/test_attach.py`。55 通过、2 失败、1 跳过、1 清理错误。U06 仍在。命令行交接已返回 0 且输出查看程序就绪，随后恢复标志断言不符。主端分支报系统错误 34，双描述符用例清理报多余句柄。当前结果仍不能把 M061 列为完整终端验收通过。


## 本次变更文件回归

以 `0b46210d2` 为基线，取到测试目录内 123 个变更的 Python 文件，其中 111 个路径的文件名匹配 `test_*.py`。同一隔离工作树分别收集和执行这 111 个文件，收集 2,143 项，**2,142 通过、1 失败**，另有两条依赖警告。没有根据单跑结果把本批标为全绿。

```sh
git diff --diff-filter=ACMR --name-only 0b46210d2 a699792a1 -- tests |
  grep -E '(^|/)test_[^/]+\.py$' > "$CASE_DIR/files"
uv run pytest -q --collect-only --basetemp="$CASE_DIR/c" $(cat "$CASE_DIR/files")
uv run pytest -q --tb=short --basetemp="$CASE_DIR/t" $(cat "$CASE_DIR/files")
```

`CASE_DIR` 表示新建的短临时目录。本次列表均无空格，另行复测的每个进程均另给测试路径。更换提交后应重新核对文件名和路径。使用相同版本的虚拟环境运行 pytest。

| 编号 | 对象 | 观察 | 建议 |
|---|---|---|---|
| U16 | `tests/integration/e2e/harness/diagnostics/test_e2e034_login_reason.py:401` | `test_login_timeout_reports_challenge_and_approval_tokens` 的发出挑战分支按预期返回 `LOGIN_TIMEOUT`，但期望 `challenge=seen approval=done`，实际 `challenge=absent approval=not-run`。不发挑战分支通过 | 保留整批失败和单跑结果。复查进程启动、挑战输出与超时采样的时序。不能判定生产审批失败 |

该用例在临时目录写入模拟 CLI，将等待上限设成 0.3 秒，模拟进程睡眠 5 秒，审批使用测试函数。该测试文件相对 `0b46210d2` 只改了 `NetworkProfile` 的导入。两种参数用相同源码、原断言单独运行 5 轮，每轮 2 项都通过。不能由重试把根因定成负载，也不能由本次提交接近失败时间断定是新改动导致。


第一次单独运行完整文件，33 通过、同一用例再次失败。再在隔离工作树顺序运行整文件，`0b46210d2` 和 `a699792a1` 各 34 通过。`contract/e2e/_org_network_membership_auth.py:419–432,491–524` 单独起线程从标准错误读挑战，主线程超时结束进程后等待线程，再从观察值生成诊断。未观测到挑战并不能说明真实提供方拒绝。没有修改等待时间和用例，也没有登录外部账号。当前证据支持“间歇出现”，不足以归因到 #1586。

[统一索引](findings.csv)以第一个完整记录为原观察，后续核验另列。方法或命令关联包含手工标记、明确涉及的范围和所列操作的主要调用。用于定位上下文，不表示关联行都存在同一缺陷。范围以正文明确限定的分支为准。测试准备或平台问题没有唯一产品入口时留空。
