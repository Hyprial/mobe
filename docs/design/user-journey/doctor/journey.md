# doctor 与排障用户旅程

> **状态**　草稿，待瑞华修订后共同核对。缺口编号前缀 `DR-`。

出了问题时，用户怎样发现、怎样自查、怎样修复、怎样求助。按[旅程写法](../README.md#用户旅程的写法)：每一步先写 daemon 方法，再各写一行 GUI、CLI、手机。

## 现状

| 方面 | 今天的事实 | 依据 |
| --- | --- | --- |
| `mobe doctor` | 本机检查（Tailcat 边车、设备密钥、服务文件、重复实例等）加经 daemon 读取的运行状态；`--fix` 重跑待处理的升级步骤并能接管旧版写的服务文件。首行结论、只列失败和警告（#1458） | `src/mobe/cli/commands/doctor/`；#1458、#1459 |
| GUI | 「设备 → 运行诊断」显示运行快照（`daemon.status`、`top.snapshot`）。没有 doctor 的检查列表，也没有修复按钮；`gui/src/features` 中没有「排障」入口 | `gui/src/features/settings/impl/diagnostics/` |
| 日志 | `mobe log` 按组件、级别、时间、Agent、对话筛选；GUI 经 `log.page` 读取 | `mobe log --help` |
| Agent 排障 | `mobe agent readiness`（启动前检查）、`mobe agent top`、`mobe agent unblock` | `mobe agent --help` |
| skill | `skills/mobe/references/setup.md` 写明 doctor 只读诊断，`--fix` 需要用户批准 | 同文件 |

## 常见症状

| 编号 | 症状 | 先看 |
| --- | --- | --- |
| DR-S1 | GUI 打不开或一直转圈 | DR-4 |
| DR-S2 | Agent 不回复 | DR-5 |
| DR-S3 | 模型列表读取失败 | DR-6 |
| DR-S4 | 手机连不上电脑 | DR-7 |
| DR-S5 | 升级后行为异常 | [更新旅程](../updates/journey.md) 失败汇总 |

## 旅程

### DR-1 从出错的地方进入排障

- 初态：任一症状。
- daemon：出错的那个方法的错误码与 `data`。
- GUI：错误提示里带「排查」链接，打开运行诊断并定位到相关检查（缺口 DR-G1）。
- CLI：错误输出的最后一行给出下一步命令（如 `mobe doctor`、`mobe daemon restart`）。
- 手机：连接失败页写「在电脑上打开 mobe →『设备 → 运行诊断』」。
- 期望：用户不用自己猜去哪里看。

### DR-2 运行检查

- 初态：daemon 可达或不可达。
- daemon：`ps`（本机 IPC）、`doctor.model-catalog`、`upgrade.steps.status`；本机检查不经 daemon。
- GUI：运行诊断页列出与 `mobe doctor` 相同的检查和结论，失败行排在最前（缺口 DR-G2：今天只有运行快照）。
- CLI：`mobe doctor`；`--json` 给出全部检查。
- 手机：不适用。
- 期望：GUI 与 CLI 的检查项、结论和下一步一致。
- 失败：daemon 不可达时仍报告本机检查，并把「daemon 未运行」放在第一行。

### DR-3 修复

- 初态：DR-2 有失败行且可自动修复。
- daemon：`upgrade.steps.run`（只对本机命令行开放）；服务文件由命令行重写。
- GUI：可修复的行带「修复」按钮，点击前说明会改什么（缺口 DR-G3）。
- CLI：`mobe doctor --fix`。不能自动修复时给出手工命令（如服务文件无法认定归属时的 `launchctl bootout …` 与 `mobe daemon service install --yes`）。
- 手机：不适用。
- 期望：修复后自动重跑该行；agent 代用户操作时，`--fix` 需要用户先同意。

### DR-4 daemon 没有运行

- 初态：DR-S1。
- daemon：不可达。
- GUI：页面写明「mobe 后台服务没有运行」，app 内提供「启动」；浏览器中提示运行 `mobe daemon start`（缺口 DR-G4：页面文案）。
- CLI：`mobe daemon status`；`mobe daemon start` 或 `mobe daemon restart`。
- 手机：显示「找不到这台电脑」（见 MP 失败表）。
- 期望：启动后 GUI 自动恢复，不用重新登录。

### DR-5 Agent 不回复

- 初态：DR-S2。
- daemon：`agent.list`、`top.snapshot`
- GUI：Agent 行显示状态和原因（未选 harness、未运行、被阻塞、正在工作），并给出对应操作（见 [AC](../agent-config/journey.md) C1、E4）。
- CLI：`mobe agent list`；`mobe agent readiness <名字>`；`mobe agent top`；被阻塞时 `mobe agent unblock <名字>`。
- 手机：对话页显示「Agent 暂时无法回复」及原因。
- 期望：区分「没配好」「没运行」「在忙」「卡住了」。

### DR-6 模型列表读取失败

- 初态：DR-S3。
- daemon：`doctor.model-catalog`、`user.provider.models`
- GUI：模型选择处显示原因（模型网关未运行、账号过期、网络），而不是「未配置」；提供重试。
- CLI：`mobe doctor` 的模型目录行；`mobe provider list`。
- 手机：不适用。
- 期望：原因可区分（今天所有失败都映射为 `SERVICE_UNAVAILABLE`，缺口 DR-G5）。

### DR-7 查看日志

- 初态：任一。
- daemon：`log.page`
- GUI：运行诊断 → 日志，按级别和时间筛选。
- CLI：`mobe log --level error --since 1h`；`--actor`、`--conversation` 缩小范围。
- 手机：不适用。
- 期望：普通用户默认只看到错误和警告。

### DR-8 求助

- 初态：自查无果。
- daemon：同 DR-2、DR-7。
- GUI：「复制诊断信息」：版本、轨道、检查结论和最近错误，不含凭据、令牌和消息正文（缺口 DR-G6）。
- CLI：`mobe doctor --json` 加 `mobe log --level error --json`（缺口 DR-G6：没有一条命令汇总）。
- 手机：不适用。
- 期望：用户可以直接贴给支持人员，不泄露隐私。

## 缺口

| 编号 | 层 | 缺口 |
| --- | --- | --- |
| DR-G1 | GUI | 错误提示没有通往运行诊断的链接 |
| DR-G2 | daemon、契约、GUI | GUI 看不到 doctor 的检查；需要一个对本机 GUI 开放的检查方法，或由 GUI 宿主读取 |
| DR-G3 | daemon、GUI | GUI 没有修复入口 |
| DR-G4 | GUI | daemon 不可达时的页面文案 |
| DR-G5 | daemon | 模型目录读取失败不区分原因（见 [AC](../agent-config/journey.md) 本机模型账号「现状与 bug」） |
| DR-G6 | CLI、GUI | 没有一键汇总的诊断信息 |

## 待决定

1. **DR-Q1** doctor 的检查是否搬进 daemon，让 GUI 和 CLI 读同一份结果？今天一部分检查只能在 CLI 进程里做（本机文件、服务管理器）。
