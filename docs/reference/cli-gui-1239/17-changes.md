# 17　帮助变了，组织选择也变了

当前状态：未实现

状态指建议的自动检查。实测于 2026-12-21 凌晨（上海时间），对照 [16](16-recheck.md) 后的三次合入。本篇全表抽取和进程请求固定到 `dev@befc4d4714d0c95c9e74ecf16e5b44e2c0392d28`。本篇保留同一方法在不同资料、不同终端上的差异。配套有[帮助逐条对照](../../notes/cli-gui-1239-2026-12-20/root-befc4d47.csv)、[动作表](latest-cli.csv)、[方法表](latest-methods.csv)与[任务实测](18-journeys.md)。

下一次开发分支复核见[第 23 篇](23-observations.md)。本章保留原采样。

## 先看一个会误报通过的例子

用户从旧版本带来两个组织。在命令行和网页上都能看到两行记录，两边都请求 `org.list`。如果只检查“有这个方法”和“返回 200”，这次就会判通过。实际尝试进入旧组织时，用户获得的信息不同。

| 编号 | 涉及范围 | 观察 | 建议核查动作 |
|---|---|---|---|
| A21 | C130、C131，M164、M172、M173 | #1589 让 CLI 列表给出迁移说明，显式解析旧组织失败。两个宽度的网页收到通知，却在选择器和名册观察到“名称同步中”。选中旧行后，后台当前组织保持原值 | 区分本页查看和切换默认组织。验证用户能否识别旧记录、选择后知道下一步、确认当前作用域。C131 从“有对应请求线索”调整为“仅部分或相近”，C130 仍是部分 |
| A22 | C003、根帮助与 22 个顶层名 | #1494 顶层帮助对 `help` 的短介绍容易理解成递归列出所有命令。实际只列顶层，在未初始化目录还可能先要求初始化 | 明确“所有”指哪一级，分别验证第一次打开、已有目录、文本和 JSON。保留分组与文案检查，不拿排列变化充当能力增删 |

## A21　逐步重现

1. 在 `gui/tests/acceptance/org/org-page.mjs` 的 `withOrgApp` 环境中为每个宽度准备独立私有目录。使用测试注册服务和真实 daemon，经 IPC 建组织并设为当前。停止该 daemon，按 `tests/support/gui_home/org_roster.py` 和 `tests/daemon/org_membership/migration/test_runtime.py` 的旧格式准备第二个空间。测试名称为 `group-old-audit`，用新 UUID 作空间 ID，元数据 `org=group-old-audit, kind=work`，`directory/org.json` 的 `state=active`。保留目录写入保护，停止后才操作。旧数据由夹具预置，未运行跨版本安装。
2. 以 `prepareHome=false`、`registryDouble=false` 重启，实际 GUI 用正常 daemon 模式。IPC 读 `org.list`，两条均 active，新组织 current，旧组织非 current、name 为空，有 1 条迁移提示。IPC `org.resolve` 以旧名称明确选择，返回 `INVALID_ARGUMENT` 和 1 条提示。
3. 在同一隔离目录分别跑 `mobe org list`、`mobe org use group-old-audit`，各跑一次文本、一次带 `--json`。列表退出 0，文本标准输出无迁移文案，标准错误有 1 条；JSON 含 1 条 notices，标准错误仍有引导。选择退出 1，JSON 给 `INVALID_ARGUMENT`，两种形式标准错误都有引导。分开采集两路输出，避免把诊断误识别为第二份 JSON。
4. 真 Chromium 载入页面后分别调至 1440×920 和 390×844。在选择器检查两行、点击旧行、再进“组织名册”。`org.list` 的 HTTP 200 含 2 行和 1 条提示。按钮从 `Active-Test` 变为“名称同步中”。两个宽度均未观察到 `org.use` 请求，选择器、切换后页面和名册未见对应迁移指引。名册显示“组织网络尚未就绪。请稍后重试。”，环境中也确实没有已就绪的组织网络。不能据此认定这条信息由迁移状态引起。
5. 再用独立 IPC 读，原组织仍 current、旧行仍 active。复测两次均完成读回。[桌面实景](../../notes/cli-gui-1239-2026-12-20/legacy-1440-befc4d47.png) · [窄屏实景](../../notes/cli-gui-1239-2026-12-20/legacy-390-befc4d47.png)。初次探针临时目录前缀和页面选择器有误，改用现有夹具前缀及 `.app-frame[data-shell-page="org"] [data-org-section=overview]` 再测，未修改仓库测试。

具体看 `src/mobe/cli/commands/org/commands.py:379–428`、`src/mobe/core/domain/cells/kinds/org/membership/context/resolver.py`、[迁移指引](../../guides/migration-org-identity.md)和 `gui/src/features/org/impl/` 下的 `entry/use-org-entry-controller.ts:103–112`、`api/org-request-api.ts:726`、`domain/live-source.ts:486,499`。控制器允许局部选择，读取处取 `orgs` 并在没有名称时给同步中的文案。`domain/copy.ts` 其他路径有 `ORG_CELL_UNBOUND` 相关提示，结论只覆盖上面的路径。未发现这里改变成员权限或绕过准入的证据。

## A22　两种“帮助”

- `src/mobe/cli/help_panels.py:44` 写着 “List every command, including internal ones.”，`mobe help --help` 明确说顶层。`mobe help workflow` 退出 2。两版 `mobe help` 及其 JSON 形式都列 22 个顶层名，集合相同，13 个位置改变。未展开到 C039、C195、C196、C202 等隐藏的下级命令。见 `src/mobe/cli/inventory.py:158–180` 和 `tests/shell/cli/presentation/test_cli_help_inventory.py:195`。
- 新开空 HOME，显式指定不存在的 MOBE_HOME，再分别去掉目录覆盖及 HARNESS_STATE_DIR。`--help` 可读；`help`、`help --json` 退出 1，后者给 `MOBE_HOME_NOT_INITIALIZED`。仅建立权限 0700 的空私有目录后两种形式均可用。这是首次使用语义待确认，不能归因于新分组。
- 以 `b281d414f` 对照 `befc4d471`。两棵工作树各用独立 CLI 进程跑根及 288 个完整子路径的 `--help`，固定 `COLUMNS=200 NO_COLOR=1 TERM=dumb MOBE_DAEMON_AUTOSTART=0`，合并标准输出和错误并去除 ANSI 后比较。578 次退出 0，均有 Usage。288 个子路径的帮助全文相同，仅根从 7,036 字符变为 7,237。新版本再验列宽 80、120、200，Getting started 5、Everyday 7、Advanced 10，22 条短句均可读。
- `docs/reference/cli-command-inventory.json` 中 288 条有 286 条换位，以完整路径为键比较内容，0 条变化。`contract/cli/surface.json` 含根共 289 条，顺序相同，21 条仅帮助文字变化，未发现参数变化。提取的回调仅 C132 的位置从 424 移至 429。CI 应分别比较路径集合、参数和面向用户的展示，不能用数组下标关联。

## 三次合入后重跑了什么

macOS arm64，Python 3.12.14，Node 26.8.1，源码安装、隔离 HOME、关闭自动安装与日常发现。环境及三种启动方式同[执行说明](07-evidence.md)。

| 版本 | 变动 | 取证与判断 |
|---|---|---|
| `b281d414f` #1549 | 5 份术语、设计与决策资料 | [订阅与写锁设计](../../design/gui-polls-and-write-locks-2026-12-20.md)和[决定](../decisions.md#d-gui-push-polls)明确调整方向。单独跑了例行任务与 PAC，见[第 18 篇](18-journeys.md) |
| `ff1bc82fb` #1589 | 列表保留旧组织并给引导，显式选择时拒绝 | 以上 A21 在随后包含该改动的 `befc4d471` 验证。未在中间提交另跑整表 |
| `befc4d471` #1494 | 顶层 CLI 帮助分组 | A22 逐路径对比。重新提取 275 方法、重走 1,352 次请求，API 基表与探测计划跟 `a699792a1` 逐字节相同。下表是本轮运行值 |

| daemon 条件 | IPC 次数 | 同源 HTTP 次数 | 与上一轮按同方法同参数比较 |
|---|---:|---:|---|
| 未登录 | 273 | 169 | 分类变化 0 |
| 合成身份服务态 | 274 | 181 | 分类变化 0 |
| 设置绑定服务态 | 274 | 181 | 分类变化 0 |

[1,352 行逐次记录](../../notes/cli-gui-1239-2026-12-20/transports-befc4d47.csv)按条件、传输与编号查。结果包含拒绝。表内不含 A21 及[指定 Agent 的额外调用](18-journeys.md)。合计 821 次 IPC 和 531 次 HTTP。通过 `uv run --offline --no-sync python -m pytest -q --disable-warnings --tb=short tests/daemon/org_membership/context tests/shell/cli/{org_membership,presentation,surface,installation/restart/post_install}` 另获 272 通过、2 警告。含新增的 3 个分组用例。未分析警告归属，未验外部账号、生产组织网络和系统级安装。

[本地 15 项检查](../../notes/cli-gui-1239-2026-12-20/gates.csv)在 `befc4d471` 再执行，需比较分支的命令采用 `--base-ref HEAD^`（`ff1bc82fb`），不可用文案检查另加该参数核实。14 项退出 0，`check_gui_request_architecture.mjs` 退出 1。含 28 条记录的输出与 `a699792a1` 同字节，仍归 KP-434。与托管 PR 选中的检查分开。

**给 CI 的提醒。** #1549 记录了 `daemon.subscribe` 的 Agent 事件、健康订阅下收敛探测、无会话和失流回退、请求未分派才刷新重试、按会话串行写入等设计。读到决策不能直接认定已交付。M101 应按主体查订阅资格，另测手机限制。记录 `agent.list` 请求时区分首屏、唤醒、恢复和周期刷新，分别验证有流、无流和断流三个条件。跨会话并发与同会话顺序要看实际提交和读回，不能靠请求数量推断。
