# 23　开发分支更新后，哪些结论确实重测过

当前状态：未实现

状态行指 #1239 的自动核查方案。**本次复测时间为 2026-12-21 凌晨（上海时间）。** 两个后续合入都改变了可感知行为，但没有增减方法。对照[逐条规则试算](24-rules.md)可看到，静态方法对应与实际体验要分别核对。

## 先看版本和范围

| 版本 | 本轮实际运行 | 没有在该版本重做的事 |
| --- | --- | --- |
| `befc4d4714d0c95c9e74ecf16e5b44e2c0392d28` | 作为本次对照。含 #1589 和 #1494，见[逐项结果](17-changes.md)和[设置与服务](19-controls.md) | 不是下两次合入后的运行 |
| `ff835eb0de6a67d9601da5164e9340be4821ceaa` | #1588 后重新构建、单测和完整双驱动验收。与前版比较空闲和重连。另测手机、账户、组织及 ACC-6。见 [19](19-controls.md)、[20](20-stream.md)、[21](21-devices.md) | 手机、认证与组织都有明确替身。此处未重复全部 1,352 次请求 |
| `a512278fd7ea949c7a09f8ffe28123322c58e299` | #1594 后重新构建，重抽 275 个方法、288 条路径、289 份帮助、1,352 次请求。复核邀请等待、错误返回、浏览器请求、声明校验和源码位置 | 没有把 232 条动作的历次业务操作全部在本次重做。没有重跑每个版本的所有 pytest。双驱动全量记录用上一行版本 |

从 `befc4d471` 到 `a512278fd`，`git diff --name-only` 共 8 个路径。两处 GUI 源码在 `gui/src/app/backend/`，一处 Python 源码是组织申请 worker，其他是测试、变更日志及邀请等待说明。没有改 CLI 清单和 MethodSpec。各版在单独工作树运行，调研没有修改产品行为。

## 1,352 次请求怎么和上次比

复用[验证账](07-evidence.md)中的隔离策略。每轮独立 home、设置、IPC、回环端口、网页会话。合成账号，不连接外部账号或服务。按相同输入计划逐方法发本机请求，HTTP 走本轮 GUI 会话，宿主握手后从同源页面发出。**这部分有程序主动构造的请求。后文“页面发出”只数另一组浏览器验收里的请求。** 两者不可合并为用户点击证据。

| 条件 | IPC 次数 | IPC 普通结果包 | 同源 HTTP 次数 | HTTP 普通结果包 | 前后分类改变 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 未登录启动 | 273 | 4 | 169 | 2 | 0 |
| 已服务，测试启动器给出身份 | 274 | 45 | 181 | 37 | 0 |
| 已服务，身份由设置读出 | 274 | 46 | 181 | 39 | 0 |
| 合计 | 821 | 95 | 531 | 78 | 0 |

按 `RESULT` 计普通结果包，不断言内容符合产品目标。按输入计划，全部请求分为负例 831、查询 318、对象不存在等前提 132、声明占位 60、流 5、只预演 3、旧进程代次 2 和只在启动阶段探测 1，合计 1,352。预期拒绝也是验收材料。没有做 1,352 次成功业务操作。已服务两组不发可触发升级的请求，未登录阶段不发关闭和订阅的 IPC 请求。按方法取并集覆盖 275 个注册名。未登录网页目录只出现 169 个，其中 11 个可调用。已服务两组常规方法各有 167 个可调用，另探测 12 个占位。

**帮助与清单。** 根、56 个导航组、232 个动作各开进程跑 `--help`，固定 200 列，无颜色、无自动启动，去 ANSI 后比标准输出与错误流的拼接。289 次均退出 0、有 Usage，文本摘要均不变。另在 80、120、200 列查看根帮助，三种宽度都能定位 22 个一级入口。比较清单、回调位置、输入计划、注册和会话输出，同样未见增删。新版声明、角色和真实控制路径仍需分别判断。

**核算方法。** [分组核对摘要](../../notes/cli-gui-1239-2026-12-20/confirmation-a512278f.csv)按版本、条件及入口记录。与[前一版的 1,352 条分类](../../notes/cli-gui-1239-2026-12-20/transports-befc4d47.csv)逐条比对，取 CSV 前十列字符串，按原顺序分组。每行编码为紧凑 UTF-8 JSON 数组，不转义汉字，数组后加一次 LF，再取整组 SHA-256。帮助组按运行清单顺序，根排第一、路径为空，逐行使用路径、退出码、是否含 Usage、去色字符数、正文 SHA-256，前四项也转字符串。去掉耗时，保留方法、输入类别、返回和派发分类。不能据此断言响应正文逐字一致、速度相同或数据持久化一致。

**页面源码。** 以当前工作树逐条追踪生成客户端调用和引用，更新了[逐方法表](latest-methods.csv)中的行号。规则与计数见[第 24 篇](24-rules.md)。方法表中标为 `711da4aa4` 的历史列与早期证据保持不变。

## 浏览器到底发出了哪些请求

[网页证据表](page-evidence.csv)列出全部 181 个 HTTP 名字，每行保留旧版线索、补测批次、本批发出次数、响应头计数、失败通知和测试文件。**本批看见 53 个不同方法。多批去重至少 79 个，含失败、预期拒绝、页面初始化和替身参与的场景。** 对应关系如下。

| HTTP 名字 | 本批观察 | 如何使用 |
| --- | ---: | --- |
| 本批页面有请求 | 53 | 这次浏览器确实发了请求，需回到用例看操作者与断言 |
| 另批页面有请求 | 26 | 可以指到前次运行。从本批缺席推不出回退 |
| 仅代码线索 | 65 | 找到调用、引用或常量。没有把它计进 79 个 |
| 未定位消费 | 25 | 声明且非占位。检查是否供其他调用方使用 |
| 声明占位 | 12 | 检验禁用和提示，不能记为已交付 |
| 合计 | 181 | 另有 94 个注册方法未声明 HTTP |

累计 79 的算法是按方法名取并集。`711da4aa4` 有 61 个。另有第 11 篇 M050、第 13 篇 M120 与 M227、第 19 篇 M068、M141、M142、M219、M221、M241、M242、M251，第 21 篇 M064、M065、M136、M138、第 22 篇 M154、M171 和[第 25 篇](25-screens.md) M240。本批 53 个已包含在原先 61 个里。这个下限只用于找实点证据，**不能直接除以方法数或命令数作为产品完成度**。

**怎样采样。** 在 `a512278fd` 的 `gui/` 下用仓库浏览器、实际 CLI 启动器和 native 后端。环境限定 `MOBE_ACCEPTANCE_DRIVERS=daemon` 和 `MOBE_ACCEPTANCE_ACTOR_BACKEND=native`。下面是复跑同一组场景的命令。保持临时目录隔离，预先构建 GUI、校验原生模块并按 [07](07-evidence.md) 设置独立环境。命令中的大括号用 Bash 或 Zsh 处理。

```sh
node --test --test-concurrency=1 \
  tests/acceptance/agents/*.acceptance.mjs \
  tests/acceptance/chat/{chat-daemon,group-daemon-admin,group-daemon-flow,recap-draft}.acceptance.mjs \
  tests/acceptance/feed/{feed-unavailable,withdrawal}.acceptance.mjs \
  tests/acceptance/org/{contacts-local-user,org-create,org-invite,org-surfaces,org-unknown}.acceptance.mjs \
  tests/acceptance/shell/{login-transition,mobile-pairing-scroll,settings}.acceptance.mjs
```

采样时另以 Node 的 `--import` 加载仓库外的只读记录器。每次 Playwright 启动 Chromium 后，在新建的浏览器上下文挂一次 `request`、`response` 和 `requestfailed` 监听，覆盖 `newContext` 与直接 `newPage` 两种路径。只记本机回环地址上 POST 到 `/daemon/request/<方法名>` 的文件名、上下文序号、方法、阶段和状态码。未取请求体、响应体、身份或凭据。测试原有的中断、拒绝或端口替身保留。上面的命令可复验场景，默认不导出监听计数。时序、轮询和关页会影响条数。

- **执行结果。** Node 报告 45 项，42 通过、2 失败、1 跳过，进程退出 1。两宽度的 U01 仍在等待精确空态“还没有动态。”。见[撤回独立检查](14-close.md)。本批未选 ACC-6，不能据此抹去[完整套件的第三处失败](20-stream.md)。
- **数字里的水分。** 5 个 `NOT_RUN` 分支是合约模拟驱动。联系人 1 个、邀请 2 个无操作返回也被 Node 计为通过，建组织和设置各少跑一个模拟分支但有实际 daemon 分支。另有 1 个纯模拟平台详情显式跳过。移动配对滚动是浏览器布局和替身桥测试，含 6 个尺寸子例，没有业务请求。其余 17 个文件共观察到 33 个发出请求的浏览器上下文。没有把 Node 的通过数当作独立用户旅程数。
- **事件数。** 记录 1,610 个请求和 1,585 条响应头事件。按状态码有 200 共 1,511 次、403 共 43 次、503 共 23 次、500 共 6 次、401 和 404 各 1 次。另有 52 条失败事件，全部在 M101 订阅。收到响应头后流仍可关闭，监听也可能随页面退出而结束。没有按请求标识关联，不能把 52 和各类响应数相加得出请求数，也不能把差额直接当丢包。
- **正确拒绝。** M159 `org.invite` 的三次页面请求均收到 500。`gui/tests/acceptance/org/org-invite.acceptance.mjs:61–90` 在 daemon 场景明确断言 `IDENTITY_UNBOUND`、没有已生成链接的对话框，且仅发送一次。准备阶段经 IPC 生成旧式链接和网页核验登录是两个动作。即便这里是通过，也没有证明网页能发给新成员一条可兑换邀请。
- **正确地没发送。** M059 `agent.start` 有页面调用线索但本批为零。`gui/tests/acceptance/agents/member-start.acceptance.mjs:64–76` 的目标是确认期间入口改变时阻止启动。该例通过不能证明一次正常启动。M091 和 M131 各出现一次 503，需结合聊天用例故意中断回执与独立读回看，不能从状态码推断是否重复提交。

## 哪些错误会丢掉原来的原因

**为什么值得再量一次。** [T09](22-invites.md) 显示组织地址操作在某个前提下只得到通用错误。想知道能不能把“测试运行时折叠了错误”直接作为 CI 的否决条件，就要把用例有意构造的坏返回与实际入口产生的返回分开。

在 `src/mobe/core/edge/api/request_catalog/registry.py:82–104,319–335`，方法注册表检查错误码和附加数据。遇到未声明错误码、未声明的附加数据、数据违反格式时，将该错误改报为通用错误，调用方不再收到原始原因。这里统计的是进入校验和折叠函数的次数。

| 计数 | 同名于 275 项注册表 | 仅测试探针 | 合计 |
| --- | ---: | ---: | ---: |
| 校验涉及方法名 | 119 | 3 | 122 |
| 校验次数 | 1,694 | 19 | 1,713 |
| 折叠涉及方法名 | 27 | 2 | 29 |
| 未声明的错误码 | 18 | 1 | 19 |
| 未声明的附加数据 | 12 | 2 | 14 |
| 附加数据格式不合 | 29 | 5 | 34 |
| 折叠合计 | 59 | 8 | 67 |

[逐方法错误证据](error-evidence.csv)覆盖 275 项，按名称对应，不假定用例总会加载生产处理器。27 项有折叠样本、92 项只观察到校验、156 项在这组测试里未观察到。去掉 `probe.read`、`probe.submit` 和 `probe.error` 三个试验名后再对表。**67 是观察次数，不能登记成 67 个新增缺陷。**

- `tests/daemon/ipc/contracts/org_join/test_org_join_reconcile_errors.py:105` 主动给出未声明错误码，检验向外收敛、内部留下原因。`tests/shell/request_http/test_server.py:395` 一带故意给启动冲突传不完整的数据。`tests/daemon/ipc/contracts/routine/control/test_control_coordinator_errors.py` 构造关闭图失败，核对例程是否恢复。此类反例能检验现有防线。
- M154 `org.address` 在这组测试里连校验都没有采到。[第 22 篇](22-invites.md)通过有组织但缺成员初始化的实际调用，才看到 `MEMBERSHIP_NOT_INITIALIZED` 变成 `DAEMON_ERROR`。只查已通过的测试日志会漏掉它。建议 CI 对专门的错误注入只核对预期，对正常用户操作中新增且未解释的折叠单列来源、原错误码与最终呈现，严禁把原始数据透传或直接写进报告。

在四个目录上用 Python 3.12 的 `sys.monitoring` 记录主测试进程内的函数进入。使用临时 pytest 插件，在每条测试开始时只对已经导入的注册表设置 `PY_START`，不提前导入。只存用例路径、方法名、错误码、原因枚举和数量。去掉用例参数，按文件和函数聚合。只统计包含调用阶段且各阶段都通过的样本。共 1,005 个实例有记录，合计 330 个不同的用例名，折叠部分来自 17 个文件的 23 个用例名。子进程、插件开始前的事件及另起的 daemon 不在这个计数内。


### 复跑命令和本机限制

在隔离目录中用以下参数执行。`--basetemp` 必须指向专用新目录，不能使用已有数据目录。命令不带观察器。首轮额外用 `-p` 加载上述仓库外的临时插件才能取得函数计数。

```sh
root="$(mktemp -d /tmp/XXXXXX)"
mkdir -m 700 "$root/t"
TMPDIR="$root/t" uv run --no-sync --offline python -m pytest -q --tb=short \
  --basetemp "$root/b" tests/daemon/ipc/contracts tests/daemon/contract_mock \
  tests/shell/request_http tests/integration/request_http
```

本机 macOS 的同一限制会以两种方式出现。归入 [U14](13-devices.md)。下表保留首次结果。使用上面命令时同时给两个目录短路径，是对最后一组条件的复现建议。复跑本身在此前的隔离环境中使用了独立的短目录。

1. **观察轮。** 3,801 通过、3 失败、1 个清理错误、2 条依赖警告。三个失败均为 `AF_UNIX path too long`，涉及 `test_agent_resolve_catalog.py`、`test_message_status_contract.py`、`workflow_history/test_list_catalog.py`。其中消息状态的异常退出另报 6 个未关闭的数据库文件描述符，保留该记录，不能直接归为正常路径泄漏。单独用短 `--basetemp` 重跑三个文件，52 通过。
2. **去掉观察器，短 pytest 目录。** 3,771 通过、31 失败、2 个准备错误、2 条依赖警告。原三个失败消失。新的失败集中在 `tests/daemon/ipc/contracts/agent/inventory` 下的 `handover_window/test_shelve_release_window.py`、`test_start_inventory.py`、`test_member_start_refusals.py` 和 `test_unified_member_start.py`。这里和上一轮的系统临时目录长度有别。
3. **进一步区分。** `agent/inventory/conftest.py:24–33` 用 `tempfile.TemporaryDirectory` 自建目录。`src/mobe/core/app/terminals/supervisor/environment.py:86–96` 按解析后的实际路径计算 holder 套接字字节数。改变 pytest 目录或将其换成解析后的路径，系统临时目录下的 holder 仍有 109 字节，四文件均为 130 通过、31 失败、2 个准备错误。改成 106 字节时结果相同。在本机 103 字节的限制内，四文件 163 通过。全程未改产品或断言。

4. **两个临时目录都缩短，再跑原四个目录。** 无观察器、独立缓存，3,804 通过、2 条依赖警告，退出 0。两个警告来自测试依赖使用已弃用的时间和事件循环接口。没有将分文件通过数加到合计，也没有把这轮未加载插件的通过数当作观察器的样本数。

## #1596 合入后，真人私聊能补哪段证据

后续复核版本 `485baae2eadbb917a3ef7b921e8f0d30bba099c6`。和 `a512278fd` 比，`git diff --name-only` 仅三个文件，分别是 [#1352 的核验说明](https://github.com/Hyprial/mobe/blob/485baae2eadbb917a3ef7b921e8f0d30bba099c6/docs/notes/human-dm-1352-2026-12-21/README.md)、[双账号 staging 记录](https://github.com/Hyprial/mobe/blob/485baae2eadbb917a3ef7b921e8f0d30bba099c6/docs/notes/human-dm-1352-2026-12-21/staging.md) 和 `tests/daemon/transport/inbox/test_direct_peer.py`。产品、契约、脚本和构建输入没有差异，因此保留逐项采样版本。在新工作树重新校验本地包和原生模块来源，仅复跑变更文件。

- **本次运行。** 对 `native` 和 `reference-abi` 分别使用独立临时目录，`MOBE_ACTOR_BACKEND=<后端> uv run --offline --no-sync python -m pytest -q --tb=short tests/daemon/transport/inbox/test_direct_peer.py`，各 22 项通过、2 条依赖警告。这是同一文件两种实现，不能算作 44 个不同的功能。见该文件第 225 行起的 `test_verified_accounts_share_both_directions_and_history`。用两个不同 home 的应用对象、受控成员与设备路由，旧回执端有真实查询端点。两个方向都能在目标里找到对方，`status` 仍可为 `unknown`。双方首次发送有待发项，推进后同操作重放返回原编号，双方都能读到两条消息且无残余待发。没有向旧平台查询真人投递或转发。本组没有操作真实用户账号。
- **复核已有独立记录。** 读回[工作流 50668040162](https://github.com/Hyprial/mobe/actions/runs/50668040162)的元数据，确认尝试 1 成功，源为 `befc4d471`，不是这次对 `485baae2e` 的本地运行。根据上面链接的仓库记录，该次使用两个测试账号、两个 daemon 和 Chromium，双向首发、重启读回与移除后的拒绝有证据。移除后浏览器未提供发送入口，没有提交。另经 daemon 得到 `TARGET_UNRESOLVED`，两次读取没有多出历史或待发。不能把这一段写成“浏览器提交后看到拒绝”。没有重新跑受保护环境。
- **对方法清单的意义。** 将 C060、C050、C055 各自的目标发现、发出、历史读回连起来看。M224 `targets` 的状态不直接判定 M131 `message.send` 的结果，返回已入队也不能独自证明对端历史已保存。上述两个来源不能代替全参数 CLI 与 GUI 一致、任意账号间通信或真实跨物理机验收。第 25 篇的群成员面板实验与这里的组织成员移除是两种操作。
