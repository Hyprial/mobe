# 13　新增三份旅程，哪些地方需要改变核查结论

当前状态：未实现

状态行针对拟议的检查。取 `dev@84802b5f36a05ad8c92884e262eb0dcb7948b8cc`。#1573 诊断、#1572 手机配对、#1570 多设备合入旅程说明和一条决策。三笔合入均未改入口实现。**新的决策已经足以改变验收条件。** 比如有手机确认命令和网页入口仍不够，必须问最终是本人在电脑上操作，还是 Agent 代办。

[后续实测](21-devices.md)把桌面允许和手机领取分开观察，另测撤销、重启与真实窗口内的取消授权。手机、转发和外部身份仍是受控测试。

## 本次复验的证据

同一台 macOS 机器，独立工作树、临时用户目录、回环网络、仓库可编辑环境与原生 actor 模块。浏览器 1440 × 900，使用临时 home 的真实 daemon、真实会话 host 与 Chromium，拦掉页面的跨源访问。没有使用手机、外部提供者账号、用户的日常 home 或真实组织。

```sh
uv run pytest -q --tb=short tests/shell/cli/lifecycle/doctor tests/daemon/mobile tests/shell/cli/mobile tests/daemon/cells/user/devices tests/daemon/teleport tests/shell/cli/agents/teleport tests/biz/routines/teleport tests/integration/teleport
uv run pytest -q --tb=short --basetemp="$(mktemp -d /tmp/op.XXXXXX)/c" tests/daemon/cells/user/devices/test_operator_topology.py
uv run pytest -q --tb=short --basetemp="$(mktemp -d /tmp/tp.XXXXXX)/c" tests/integration/teleport/test_logical_model.py::test_logical_session_moves_before_offline_start
npm --prefix gui run test:unit -- $(cd gui && rg --files tests | rg '(doctor|mobile|pair|teleport|device).*\.test\.tsx?$' | sort -u)
npm --prefix gui run build
```

首批 1,069 passed、1 failed、9 errors、2 warnings。短目录重跑设备拓扑文件 10 passed。短目录单独再跑迁移用例仍为 1 failed，`test_logical_model.py:124` 同一处探测记录断言，见 U15。前端单测 12 文件 89 passed，构建通过。下表保留首轮问题，不把重跑数加回首轮。

| 问题号 | 位置 | 结论 |
| --- | --- | --- |
| U14 | `tests/daemon/cells/user/devices/test_operator_topology.py` | 9 次初始化失败为 macOS 本机套接字路径太长。仅缩短 pytest 临时路径后文件通过，未改断言 |
| U15 | [KP-465](../known-problems.md#kp-465-macos-双-daemon-迁移后未记录-magpie-状态探测) | `test_logical_session_moves_before_offline_start` 期望看到一次 `magpie daemon status`，记录为空。失败发生在显式启动返回预期 SERVICE_UNAVAILABLE 之后。保留原有待核实决定 |
| D09 | #1572、C231、M136 | 本人必须在电脑上允许。`skills/mobe/references/setup.md:70,75` 仍写本人核对后可运行带 ID 命令。实际方法声明的确认元数据为 none。需要区分谁核对、谁按下最后一步。未用真实绑定验证拒绝代办 |
| D10 | C005、DR-G7 | `src/mobe/cli/commands/doctor/commands.py:238,264` 的部分 daemon 失败指引是 `mobe init`。升级步骤检查指向 `mobe daemon start`。应按未初始化、已初始化但没启动、版本不符分别给出下一步 |

## 诊断　页面上叫“运行诊断”能做完体检吗

从侧栏“设备” → “这台设备 的设置” → “运行诊断”。清空先前的请求计数后，点击首次看到 **M227 `top.snapshot` 与 M120 `log.page` 各一次，均为 HTTP 200**。页面展示运行快照、日志事件摘要及翻页。分别点“刷新运行快照”和“刷新日志事件摘要”，各只新增自己对应的一个请求。没有观察到执行 C005 全部检查、修复、复制整份报告的动作。另经 IPC 分别读到运行实体、日志条目与游标、M103 `doctor.model-catalog` 的 catalog 和 members。M103 可以单独调用不代表这页调用了它。

返回设备页，再点“重启 daemon”和“查看版本记录”。两次都显示暂不可用，未出现 M099、M069 的目标请求，观察到状态读取。独立 ping 成功，原进程仍运行，重复确认了 [D08](11-followup.md)。

| [诊断蓝图](../../design/user-journey/doctor/blueprint.md) | 入口及差异 | 应补哪种证据 |
| --- | --- | --- |
| DR-1、DR-G1、G12 | 错误页跳转、带错误上下文问主 Agent 与打开通用诊断页是三个动作 | 选具体错误，核对可传字段、本人同意和无主 Agent 时的退路 |
| DR-2、G2 | C005 包含本地和在线项目。实点只取快照与日志 | 分项目比较输入、状态、原因、建议与刷新时间 |
| DR-3、G3、G11 | `doctor --fix`、M228 迁移步骤与 M099 重启占位不同 | 每个修复先预览范围，再测取消、恢复、重启后的结果告知 |
| DR-4、G13 | 主 Agent 不回答时，不能依赖它自己解释 | 由仍能运行的界面或本机命令独立显示可核实的原因 |
| DR-5、G4、G7 | daemon 不可达与未初始化要分流，见 D10 | 本地宿主能否展示恢复入口需要单独验收，不能只测已连通页面 |
| DR-6、G14 | 未实测手机找不到电脑时的提示 | 离线、未授权、版本不兼容分别检查 |
| DR-7、G8、G9、G15 | C077 `agent readiness` 帮助要求 `--role`，省略时实际返回 INVALID_ARGUMENT、退出 2。C079 解阻经 M062 无网页 HTTP。C085 的监控视图也不能直接回答原因 | 补可说明原因的查询与明确解阻的确认条件，并对照公开指引 |
| DR-8、G5 | 模型目录能请求，未用外部登录重建失败类别 | 对照账号、目录、所选模型三种原因，验证页面和 Agent 能说清下一步 |
| DR-9、G10 | C006 可查本机日志，M120 在运行中分页提供摘要 | 日志级别、时间、Agent、离线可用性分别核对 |
| DR-10、G6 | 暂未定位可一键导出、已脱敏的同份求助材料 | 核对最小字段、预览、去敏及由谁发出 |

## 手机配对　查等待与允许的权限不能合算

[手机配对蓝图](../../design/user-journey/mobile-pairing/blueprint.md)与[本人在电脑允许的决定](../decisions.md#d-pairing-allow-on-computer)。`mobe mobile status --json` 返回 targetHost、generation、pending、bindings。`mobe mobile confirm --json` 只返回 ok、waiting。没有配对对象，没有提交允许。读回空列表不能证明允许流程可用。没有用日常手机、真实转发或真实安装验证。

| 步骤和缺口 | 现状与裁定 |
| --- | --- |
| MP-1、MP-G9、G15 | 空状态的人读输出未见 TestFlight、APK 或安装指引。用户安装页和发布者指南要分开 |
| MP-2、G1、G4、G8、G10 | C229 发起，M137 现已对本机桌面开放。此前实点在无转发条件失败。终端画二维码和主 Agent 能让用户看到二维码是不同验收项，配对码不能带入协作消息 |
| MP-3、G3、G5 | 有配对链接和扫码相关实现及界面测试。未验真实相机、权限提示、手机型号命名和实际扫码。蓝图仍保留格式裁定 |
| MP-4、G11 | 手动配对与首次发起相连。状态读取没有重发二维码或短码，跨界面接续待验 |
| MP-5、G6、G12 | 无参数 C231 只查等待，带对象才走 M136。M136 没有通用确认要求。按 D09，协调者只读等待，最后一步由本人在电脑上做 |
| MP-6、G2、G4、G6 | `mobile --help` 未列 reject，四个方法中也无专门作废待确认申请的操作。撤销已绑定设备不等价 |
| MP-7 | 已有监听器和认证后请求的测试。`tests/daemon/mobile/test_listener_e2e.py` 包含协议夹具和替身，没有走真实 App 与异地转发 |
| MP-8、G14 | C230、M139 能读状态。列表中的技术字段是否应当给用户显示，需区分命令的人读格式和供工具使用的 JSON |
| MP-9、G7、G13 | C232、M138 已有撤销。帮助列 binding-id 和 client-public，没有按名字、序号或 `--yes` 参数。应验证本人选中对象、取消、绑定消失与手机后续请求被拒 |
| MP-10 | 一台手机切换多个电脑是另一组状态。未用真机验证两个电脑的数据分隔、断开与切回 |

## 多设备　列设备、切收件机、搬助手是三件事

[多设备蓝图](../../design/user-journey/multi-device/blueprint.md)。隔离浏览器设备列表一行。本机 IPC 请求 `user.device.list` 得 METHOD_NOT_FOUND，`user.device.status` 缺选择参数得 INVALID_ARGUMENT。CLI 的 `user device --help`、`user device status --help`、`agent teleport --help` 均可读。M231 有声明未实现，M238 则是按设备读。这些观察不能证明其他设备不存在。

| 步骤及缺口 | 现有对应和边界 |
| --- | --- |
| MD-1、MD-2、MD-G1 | 登录一台新电脑与同步另一台的历史分开。未测第二台物理电脑首登提示 |
| MD-3、G2、G5、G10 | C217 查单台，C218–224 的登记、配对、选择接收端也不替代列全部设备。没有定位独立的 `user device list`。需说明列表新鲜度和未知状态 |
| MD-4、G3 | 给两个主 Agent 取不同显示名与用设备身份区分不同记录要分别检查。单机改名不能作为此项验收 |
| MD-5、G11 | C060 `message targets` 与 C076 `agent list` 有各自可见范围。未建立两名不同所有者的真实组织通讯录，不承诺远端发现 |
| MD-6、G4、G6、G7、G12 | C078 指定 `--to` 节点，另有 `--dry-run` 与 `--yes`。M225 `teleport.run` 有 MethodSpec 与 IPC，没有网页 HTTP。迁移后停止、能在目标启动和能恢复工作分别验。主 Agent 禁迁规则未实机验证 |
| MD-7、G8、G9 | M105–115 有动态相关方法，如 M107 列小结块。没有独立 feed 命令组。动态、本人收件设备选择、私信历史跨设备同步不能互证 |
| MD-8 | 手机的电脑切换与电脑之间的 Agent 迁移分开，见 MP-10 |
| MD-9 | 停用旧电脑应区分停进程、取消开机启动、撤销设备或绑定、保留历史。未操作日常设备 |

**双 daemon 试验。** `tests/integration/teleport/conftest.py` 由同一工作树起两个隔离 daemon，Zenoh 回环相连。使用模型协议替身和合成会话文件。KP-465 用例走到目标会话字节一致、目标未运行、源端已移除、目标显式启动按预期拒绝，随后探测记录断言失败。它不支持“会话丢失”或“真实模型能接着工作”这两个推断。

建议把这三组差异作为常驻协调者的回归题。每次设计、决策、skill 或客户端改变，即使方法名集合没变，也要检查调用主体、授权终端、等待状态、结果如何告诉用户。保留各蓝图已有编号，不重复提单。
