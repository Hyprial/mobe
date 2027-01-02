# 已知问题（Known problems）

开发或修 bug 之前，先查本表（Allen 2026-10-31）。并非所有问题都需要修：已登记且决定为“不修”或“待测”的，不重复投入；新发现但决定暂不修的问题，也登记进来，写明理由。

每条写清：现象、影响范围、规避办法、当前决定（修 / 不修 / 待测 / 修复中）、依据、负责人。状态变化时更新本条，不删除；已修复的条目保留并注明修复版本与 PR。新条目编号先核对最新 `dev`，避免重号。

2026-12-14 核实范围为 `dev` 的 `9b4a9fff18`，截至 KP-456。各节首条决定与索引一致，下方保留原记录。引用的历史测试、分片和发布结果沿用各条原有证据。标有“核实 2026-12-14”的条目仍有未解决的问题、已接受的限制或待完成的验收。静态核对只确认代码路径或测试条件，复跑结果另列。待核实项列出所缺证据。

修复版本取包含修复提交的首个数字版本标签。迁移前的四位 PR 号均指归档仓库。版本核对时先查原发布标签，随后按[迁移记录](../guides/github-migration-cutover.md)将归档树 `991bf354c5` 与同步提交 `8ddf9bb93e` 对照。未被原标签收录、随同步带入的修复从 `v0.5.5.5` 起算。尚无版本标签的修复记为 `unreleased (dev)`。

| ID | 问题 | 决定 |
| --- | --- | --- |
| KP-001 | tailscale.com derphttp 经 HTTP 代理时，被拒区域约 5 秒才失败 | 云电脑已实测未触发；建议不 fork，待负责人确认；核实 2026-12-14 |
| KP-002 | Codex 交互 app-server 返回无终止结果 | 待查；核实 2026-12-14 |
| KP-003 | dev 全仓 `ruff check .` 存量 508 条 | 待核实 |
| KP-004 | daemon 批次占用在“插入运行中 turn”后不释放 | 已修复（v0.5.5.3，归档 #2228） |
| KP-005 | launchd 管理的安装上 `mobe daemon restart` 会产生游离 daemon | 待核实 |
| KP-006 | import ratchet 在 Python < 3.10 下读不了源码时只打印 FAIL、不阻断 | 待修；核实 2026-12-14 |
| KP-007 | session_persistence_overload 在 xdist 并发下被 fd 卫生门偶发误报 teardown 泄漏 | 已修复（v0.5.5.3，归档 #2233） |
| KP-008 | `message.send` / `message.send.lookup` 走 registry 派发，网络门 IPC root（router `handle`）看不到它们 | 待修（0.5.5.4，网络门支持声明 handler root）；核实 2026-12-14 |
| KP-009 | native actor 后端的 heartbeat 覆盖率测试因稳态唤醒与完成事件固定开销而低于门槛 | 已修复（v0.5.5.5，#117） |
| KP-010 | `test_close_finishes_all_teardown_after_active_ipc_worker_times_out` 本机偶发：sentinel 错误先于 IPC client 超时错误浮出 | 不修（时序竞争，基线同分布）；核实 2026-12-14 |
| KP-011 | `test_shutdown_fails_loud_when_active_handle_exceeds_bound` 本机偶发 DID NOT RAISE：active client worker 的 0.05s 超时窗与线程退出竞争 | 不修（时序竞争，基线同分布）；核实 2026-12-14 |
| KP-015 | 本机受限执行环境中 hosted readiness 的 spawn-error 测试在 preexec 阶段失败 | 待测（本轮不修）；核实 2026-12-14 |
| KP-016 | Claude headless connector 报 running=true 但 pid=null，使严格 ready 谓词无法满足 | 待修（独立缺陷，本轮不修）；核实 2026-12-14 |
| KP-017 | 合成 Anthropic provider 的 message_start 缺少 model，真实 Claude SDK 读 turn 失败 | 已修复（v0.5.5.5，归档 #2575） |
| KP-018 | 受限 macOS 全量验证存在共同基线失败与顺序相关超时 | 待测（本轮不修，整套不得判 PASS）；核实 2026-12-14 |
| KP-019 | 隔离全量 pytest 的关闭收尾出现长耗时与 teardown 错误，独立单例不复现 | 待核实 |
| KP-020 | 单独收集 OrgFS HTTP CLI 检查测试时，Typer 根命令未注册 | 已修复（v0.5.5.5，#74） |
| KP-021 | post-install profile 调用差异未定位，真实 CI 风险未验 | 已过时（升级告警入口已删除，归档 #2989） |
| KP-022 | 完整测试组合中子 pytest 长期驻留，外层等待无 timeout | 独立待立项；组合根因未定位；核实 2026-12-14 |
| KP-023 | GUI production-copy 校验在公共基线上命中 `fixture`、`演示` 两个禁用标记 | 已修复（v0.5.5.5，归档 #2612） |
| KP-024 | 受限沙箱/默认长 TMPDIR 下，真实 socket 测试报 bind 或 AF_UNIX 路径错误 | 环境归因（不修；换短 `/tmp` 并在有 socket 权限的宿主运行）；核实 2026-12-14 |
| KP-025 | GUI 首跑浏览器用例等待不存在的“登录 mobe”或“我的账号与连接菜单”按钮并超时 | 已过时（首跑脚本已删除，#569） |
| KP-026 | safe-r1 开发构建缺少模块索引、preview label 与 data-source notice | 已过时（开发标记已退役，归档 #2612） |
| KP-027 | Rust native engine 与现有五平台 wheel 发布、文件名消费契约不兼容 | 已修复（v0.5.5.5，#284） |
| KP-028 | message thread/history 的两条协议词汇 import 未获 CLI import ratchet 准入 | 已修复（v0.5.5.5，归档 #2597） |
| KP-029 | 本地 IPC 方法扫描器将多 IM 平台 SDK 方法与正则变量误判为 IPC 路由 | 已修复（v0.5.5.5，归档 #2606） |
| KP-030 | provider key 记录在 OrgFS 写入侧没有准入挂接点 | BLOCKED（owner-home 已有；provider 身份映射、存储适配与写入准入未接通）；核实 2026-12-14 |
| KP-031 | provider key UsageReceipt 在解封时写入，之后才失败的启动仍留 injected 行 | 不修（本版），需两阶段 seam；核实 2026-12-14 |
| KP-032 | 植入的、签名钥锚不可用的 provider-key meta 让 `user.provider.list` 与旧 provider-write 查找 fail closed | 不修（本版），由 KP-030 根治；核实 2026-12-14 |
| KP-033 | provider key 回滚标记只在本地 state 目录存活期间有效 | 不修（本版），跨设备由 KP-030 根治；核实 2026-12-14 |
| KP-034 | 组织创建长链浏览器用例在重复创建后的文件页切换超时 | 已过时（组织创建旧脚本已删除，归档 #2868） |
| KP-035 | 隔离 GUI 焦点验收的 daemon 准入启动失败 | 已过时（旧验收宿主已删除，归档 #2868） |
| KP-036 | 独立方法注册测试额外报告已迁移方法的旧路由 shadow | 已修复（v0.5.5.5，归档 #2606） |
| KP-037 | 隔离 checkout 全量 pytest 收集遇到四类既有环境与导入问题 | 待核实 |
| KP-038 | 当前 dev 的网络可达性门存在一项新路径和一项失效 baseline | 已修复（v0.5.5.5，归档 #2597） |
| KP-039 | 显式转发目标的旧进程原位升级兼容尚未验收 | 待核实 |
| KP-040 | 测试 DERP override 的 hostname 与 IPv6 不能建立拨号地址 | DNS 和 IPv6 支持留待单独修复；核实 2026-12-14 |
| KP-041 | org.join 的错误数据与声明契约失配遮住下层诊断 | 已修复（v0.5.5.5，归档 #2971） |
| KP-042 | GUI Dialog 与 Select 组合的 Esc 和 portal 层级不一致 | 已修复（v0.5.5.5，归档 #2602） |
| KP-043 | GUI Select/Field 丢失可访问名称、错误和已有描述 | 已修复（v0.5.5.5，归档 #2602） |
| KP-044 | GUI production-copy 缺产物时可能假绿 | 已修复（v0.5.5.5，归档 #2602） |
| KP-045 | GUI `org.join` 的固定 15 秒预算可能先于真实网络加入完成而中止 | 已修复（v0.5.5.7，#575） |
| KP-046 | B6 基线的本地 HTTP 夹具返回空响应 | 待核实 |
| KP-047 | agent teleport 首版不做对端认证，依赖尚未实现的 Zenoh ACL | 不修（首版，Allen 2026-11-12）；后续由 Zenoh ACL 拦截；核实 2026-12-14 |
| KP-048 | OrgFS 定时同步的 Zenoh 查询导致 pytest worker 原生崩溃 | 待核实 |
| KP-049 | GUI 自动升级只有状态查询，暂无配置入口 | 已修复（#935、#939，2026-12-15） |
| KP-050 | macOS 上 Playwright 缓存脚本的 Linux 测试失败 | 保留 Linux CI 配置，待跨平台核验；核实 2026-12-14 |
| KP-051 | adapter 旧 CLI 测试直接构造空 Typer 入口 | 已过时（绑定测试已退役，归档 #3119） |
| KP-052 | GUI 创建页的 provider 范围不等于完整启动组合 | 已过时（旧创建页已删除，#569） |
| KP-053 | GUI legacy live 测试偶发等待查询按钮超时 | 已过时（旧聊天页已退役，#569） |
| KP-054 | GUI 历史浏览器总门与当前起点不一致 | 已修复（v0.5.5.5，归档 #2727） |
| KP-055 | 历史 linked-journey 引导等待偶发超时 | 已过时（四步向导已退役，#569） |
| KP-056 | macOS 原生壳的共享登录入口未注入系统浏览器能力 | 待核实 |
| KP-057 | dev 46a29ba48 的既有验证失败阻断 GUI 集成 CI 判定 | 待核实 |
| KP-058 | provider-key HTTP 方法尚无 Contract Mock 示例（原分支 KP-047） | 已修复（v0.5.6，#233、#590） |
| KP-059 | GUI 初始化跨进程未知回执恢复缺口（原分支 KP-048） | 已修复（v0.5.5.5，归档 #2861、#2933） |
| KP-060 | 四步引导浏览器验收等待旧按钮颜色超时 | 已过时（引导脚本已删除，#569） |
| KP-061 | 云工作机并发全量 pytest 中断与基线归因限制 | 待核实 |
| KP-062 | fs purge plan 无效目标未输出 JSON 错误信封 | 已过时（清理计划命令已删除，#74） |
| KP-063 | GUI 产品代码仍保留 `/api/reference/*` 默认路径，但已无产品宿主提供 | 已修复（v0.5.5.5，归档 #2870） |
| KP-064 | 已初始化的 home 在没有 daemon 运行时 `mobe gui` 拒绝启动（`GUI_DAEMON_UNAVAILABLE`），经 GUI 初始化的 daemon 随 GUI 子进程结束 | 已修复（v0.5.5.5，归档 #2845） |
| KP-065 | 发布快照内网门在 `ci-native-conformance-routing.md` 的一行 clone 示例上命中两项，`dev` 的 shard 1 与 docs-only PR 的 `checks` 必红 | 已修复（v0.5.5.5，归档 #2833） |
| KP-066 | CI 镜像上下文清单未登记 `native-conformance / plan`，`dev` 的 shard 4 必红 | 已修复（v0.5.5.5，归档 #2833） |
| KP-067 | `gate-python / checks` 的 GUI 集成步骤启动真实 daemon 但不构建原生引擎 | 已过时（旧 GUI 集成作业已退役，`8ddf9bb93e`） |
| KP-068 | `gate-gui / gui-unit` 的 `verify:dev-browser-parity` 在 CI 上两入口组织页高度差 1px，本地不复现 | 已修复（v0.5.5.5，归档 #2842） |
| KP-069 | `pytest-shard (3)` 成功时平均约 28 分钟，约三分之一运行被 runner 的 30 分钟上限取消 | 已过时（旧分片已退役，`8ddf9bb93e`） |
| KP-070 | 本地 venv 默认落在 Python 3.14 时，两条比较线程名的用例在 native 后端下必红 | 已修复（v0.5.5.5，归档 #2837） |
| KP-071 | 缺 pi SDK、ssh 工具、TEST-NET 黑洞或带有 GitHub token 变量的环境里，10 条用例以普通失败出现而未报 BLOCKED | 待修（测试前置条件与环境隔离；见 dev 红色基线 L2–L5）；核实 2026-12-14 |
| KP-072 | owner 迁移的残留检查按子串匹配，随机 agent id 含旧 owner 字面量时迁移中止 | 已过时（迁移模块已删除，归档 #3108） |
| KP-073 | CI 上 daemon 类子进程在预算内未就绪、xdist worker 被信号终止、worker relay 返回错误帧 | 待核实 |
| KP-074 | 定时 macOS E2E 两条 lane 失败：E2E-010、E2E-024、E2E-004、E2E-006 | 部分关闭（2026-12-13 按协调者裁定关闭 E2E-024 时序子项，E2E-006 待修，其余见详情）；核实 2026-12-14 |
| KP-075 | `npm run verify` 链上的 GUI 浏览器旅程脚本与当前界面不一致，链停在 `verify:first-run-browser` | 部分处置（GUI 重构 F，2026-12-09）：首跑类脚本随向导退役，共享视图脚本已迁到新外壳但其中四个不再含旅程、组织页不再有浏览器门覆盖；旧 Agent 详情浏览器脚本已随第 9 层退役（见 dev 红色基线 B1、B2）；核实 2026-12-14 |
| KP-076 | `test:daemon-request-browser` 16 例中 10 例失败 | 已过时（原浏览器套件已拆分，归档 #3081） |
| KP-077 | external promotion 用例在应答与服务端计数之间存在竞争，`dev` push 间歇变红 | 已过时（外部提升流程已删除，归档 #2963） |
| KP-078 | `native-conformance` 的 PR lane：Linux arm64 单 runner 排队，Darwin arm64 工具链下载超时 | 已过时（原生一致性旧作业已退役，`8ddf9bb93e`） |
| KP-079 | `kill -9` 后陈旧的 `state/bootstrap.json` 使下一次 bootstrap 准入失败（“record belongs to another bootstrap instance”） | 已修复（v0.5.5.5，归档 #2858） |
| KP-080 | 安装态 `mobe gui` 在 Windows 上返回 `GUI_RUNTIME_UNAVAILABLE`（POSIX 文件锁） | 已修复（v0.5.5.5，归档 #3066） |
| KP-081 | 非默认 home 的 per-user 服务单元以 0644 写入代理变量（可含 userinfo） | 接受（owner 2026-11-15，OD-Z7 选项 a）；发布说明列为已知问题；核实 2026-12-14 |
| KP-082 | per-user 服务单元的 `PATH` 以 `~/.local/bin` 开头，非默认 home 的 daemon 按名字查找 `mobe` 或 harness 时先命中该处的另一个安装 | 待修（登记；launchd 验收 F1，读代码所得；负责人 per-home service line）；核实 2026-12-14 |
| KP-083 | ownerless home 上显式 `mobe daemon start` 留下持有锁的 bootstrap daemon，之后 `mobe gui` 约 24 秒后以 `GUI_START_FAILED` 失败 | 已修复（v0.5.5.5，归档 #2916） |
| KP-084 | bootstrap daemon 上 `mobe daemon restart` 以 `METHOD_NOT_FOUND`（`ps`）失败 | 已修复（v0.5.5.5，归档 #2925） |
| KP-085 | `mobe login` 即使设置 `MOBE_NETWORK_ISOLATED=1` 也会联系配置的身份 issuer（`mobe init` 自 Z-5 PR 2 起不再登录，不再联系） | 待修（dev 既有；隔离探测时需避开）；核实 2026-12-14 |
| KP-086 | ownerless 准入的拒绝原因（“previous process has not exited”等）只在 `daemon-launch.log`，`DAEMON_START_FAILED` 的 `recentLog` 为 null | 待修（后续；需要新错误码，涉及 `src/mobe/error/codes.py`）；核实 2026-12-14 |
| KP-087 | `kill -9` 之后管理器重启 daemon，`daemon service status` 的 `lastExitCode` 为 null，原因未查 | 待核实 |
| KP-088 | pytest 对不存在的测试路径收集 0 项，验收时误用旧路径得到 exit 5 而无明确提示 | 待核实 |
| KP-089 | systemd 上“按请求停止”与“失去监管”无法区分（`systemctl stop` 后单元仍为 loaded），`daemon service status` 仍报 `lost` | 待修（launchd 的 doctor 已区分，见 F2；systemd 需要 `SubState`/`ActiveState` 进入状态；负责人 per-home service line）；核实 2026-12-14 |
| KP-090 | `daemon stop` 超时消息固定写 “daemon socket closed but teardown did not finish”，而该处并未观察 socket 是否关闭 | 已修复（v0.5.5.5，归档 #2830） |
| KP-091 | serving 启动恢复的设备登记期间若发生 logout，设备记录可能写给已登出的 owner | 待观察，低严重度（Z-3；恢复在登记后重读 owner 并中止 initialize；任何回执都不会为其他 owner 完成；残留的 pending 设备回执在下次启动被日志重整为 unknown）；核实 2026-12-14 |
| KP-092 | `daemon stop` 的应答无法表达“存在不可归属的单元，监管者可能重启 daemon”（只在 stderr 警告） | 已修复（v0.5.5.5，归档 #2830） |
| KP-093 | 没有受支持的办法隔离由管理器启动的 daemon 的环境（只影响测试与验收，原装单元无法带隔离变量） | 待修（登记；launchd 验收 F3；负责人 per-home service line）；核实 2026-12-14 |
| KP-094 | serving 启动恢复进行设备登记期间，`onboarding.status` 的 `nextActions` 暂列 `device.ensure`，而 serving 拒绝该方法 | 不修（Z-3；瞬态，需要新增状态字段即契约变更；owner：daemon onboarding 维护者）；Z-5 起 daemon 驱动的首次登录在设备登记失败时也会停在这个状态（#2958）；核实 2026-12-14 |
| KP-095 | 原生壳每次启动换端口，GUI 的 `localStorage`（Squire 身份存储）不跨启动保留 | 不修（OD-4 默认 `--port 0`，待 owner 确认）；核实 2026-12-14 |
| KP-096 | 原生壳的 WKWebView 数据不随 `HOME` 重定向，测试与冒烟在真实账号 `~/Library` 下留下 `com.hyprial.mobe` 条目；共享默认 home 后更不能把生产状态当测试清理对象 | 不修（记录位置与选择性清理；冒烟只列出不删除；真实薄壳非服务路径与选择性清理已测，服务/GUI ready 待专用测试账户）；核实 2026-12-14 |
| KP-100 | 仓库里的 workflow 条件与策略测试不能单独保护签名凭据；正式签名、公证与 GUI 验收需要真实运行 | 2026-12-15 方案 B：正式签名迁至 GitHub 托管 macOS arm64，凭据放在仅 `dev` 可用、需 owner 审批的 `release-signing` 环境；每次作业建临时 keychain，签名后删除。2026-12-20 起 `testflight.yml::upload` 以同样方式做 iOS App Store 签名与上传（#1379）；同日起 internal / nightly 用不设审批、仅 `dev` 可用的 `macos-auto-signing` / `ios-auto-upload` 和另一套证书（P1，#1482）。真实运行 UNKNOWN |
| KP-101 | daemon 在同一进程内每经历一次登出，就多留一个 `shutdown-stall.log` 的打开句柄（每次 1 个文件描述符，线程数不增长） | 已修复（v0.5.5.6，#365） |
| KP-102 | GUI 打开时 daemon 被停掉：各情形下子进程与 GUI 的行为 | 已修复（v0.5.5.5，归档 #3059） |
| KP-103 | GUI 聊天页对 `recordAvailable: false`（daemon 读不到会话记录，只按本机队列作答）没有任何界面提示 | 已修复（v0.5.5.5，#133） |
| KP-105 | 没有任何办法取得新的 Lark 绑定证明，且以后也不会有；运行时已不按绑定行事（R1 #2970 入站、R2 #2989 出站），解析器、覆盖与账号表、证明发布与核验、`user bind` 等命令已由 R3 删除 | 已过时（绑定证明链已删除，归档 #3002） |
| KP-106 | 用户 agent 的名字形式判断只看地址文本：任何 `agent:<任意 owner>:<任意节点>:mobe-user` 都被当作某台机器的用户 agent（从列表隐藏、拒绝派工与管理），不论这条记录是否存在 | 不修（只隐藏和拒绝，不授予任何权限；PR #2941）；核实 2026-12-14 |
| KP-107 | 不认识用户 agent 的旧版本节点发来的带 role 的消息，在本节点入口不被拦截；只有本节点自己的派发与工作准入拒绝 | 不修（待所有节点升级；PR #2941）；核实 2026-12-14 |
| KP-108 | owner 切换时，若旧 owner 的用户 agent 已被内部路径销毁、只剩名字账本的冻结行，而 daemon 恰在 owner 改写提交后、重新定键前退出，下次启动无法判定该冻结行属于用户 agent，名字保持冻结，状态为 `name-frozen` | 已过时（不再按 owner 重新定键，归档 #2992） |
| KP-109 | 大小写不敏感的文件系统（macOS 默认）上，已有普通 agent `Mobe-User` 时，用户 agent 的 home 与它撞名，创建失败被当作可重试错误，6 次后状态为 `unavailable` | 不修（保留名按惯例精确比较；规避：销毁该普通 agent 后重启 daemon，改名无效；PR #2941）；核实 2026-12-14 |
| KP-110 | 发送人认证的默认 observe 模式下，本机 IPC 调用方只要指名某个 actor 而不带 `sessionRef`，就能列出该 actor 的待收消息并以它的身份发送；对所有 agent 都如此，并非本 PR 引入；对 owner 的用户 agent 更要紧：它永远不可能持有会话，所以没有围栏的调用方是它收件箱唯一可能的消费者，且它的名字在每台机器上固定可预测（id 自 UA4 起由注册表随机生成，不再可预测） | 待修（须在 owner 的会话被路由到用户 agent 自己的地址之前关闭：enforce 模式或等价收紧；负责人：实现该路由那一片的实现者；PR #2941）；核实 2026-12-14 |
| KP-111 | GUI 的登录和重新登录已交给 daemon 驱动；浏览器只读取 `auth.operation.get` 回执，登出也只在需要时读取回执 | 已修复（v0.5.5.5，归档 #3091） |
| KP-112 | 同一 owner 的重新登录已由 serving daemon 的 `auth.relogin` 驱动；L3 已删除 `--switch-account`、`--dry-run` 与 `owner_migration` | 已修复（v0.5.5.5，归档 #3108） |
| KP-113 | pin 了 adapter 的 agent 发给 `user:<owner>` 的消息不推送到 IM，有 user-proxy 也不推（含它代发的 routine / workflow 报告） | 已修复（v0.5.5.5，归档 #3122） |
| KP-114 | daemon 通知只写 `warn` 日志，`mobe log` 没有按事件名过滤 | 待做（`--event` 过滤与 GUI 日志页列为后续）；CLI 过滤已修，GUI 分类待补；核实 2026-12-14 |
| KP-115 | 根 `gui/`（共享网页 UI）不在结构门（每目录 7 个直接文件、每文件 1000 行）的扫描范围内，现有文件与目录有超限的 | 接受（owner 2026-11-20：登记为已知问题；是否纳入结构门由 GUI 维护者排期）；核实 2026-12-14 |
| KP-116 | 旧版 desired-state 里没能迁移的 adapter 固定（`channel_pins`，按名字或名字形态 URI 存）在任何 agent 创建时按名字解析，所以一个已销毁 agent 遗留的未迁移固定会落到之后用同一名字新建的 agent 上 | 已过时（旧适配器绑定存储已删除，归档 #3124） |
| KP-117 | 带 agent 选择器的 `workflow.list` 也按活 agent 的名字形态 URI 查看（workflow YAML 用它命名节点 owner），所以一个 agent 被销毁、新 agent 用了同一名字后，YAML 曾指向旧 agent 的运行会列在新 agent 下 | 接受（协调者 2026-11-19：只是列出，不是指派；正解是在运行开始时绑定 agent id，本片不做）；核实 2026-12-14 |
| KP-118 | 授权审计流水（`agent_grant_journal`）按 agent 名字读取，所以用已销毁 agent 的名字新建的 agent，其 `agent.grant ... list --audit` 也显示旧 agent 的流水行（每行带各自的 entity token） | 接受（只是显示；授权本身按化身判定，新 agent 不继承任何授权）；核实 2026-12-14 |
| KP-119 | CI 上 `mobe gui` 启动的宿主进程偶发在 60 秒内未就绪，相关真实进程测试失败 | 待核实 |
| KP-120a | 环境里设置 `MOBE_OWNER` 且 home 已没有登录时，`mobe logout` 答 `DAEMON_NOT_READY`（serving daemon 没有账号端口），不是幂等的 `not-logged-in` | 待 owner 决定（L1 发现，2026-11-21）；核实 2026-12-14 |
| KP-120b | `mobe gui --stdin-stop` 收到 `SIGHUP` 时前端子进程留在孤立会话 | 观察 / 暂不修（用关闭 stdin 停机；PR #3051 实测 F4）；核实 2026-12-14 |
| KP-121 | 升级前处于登录态、升级后未重新登录就 `mobe logout` 的老 home，同一账号再登录以 `IDENTITY_CONFLICT`（`reason=home-binding-missing`）被拒 | 接受（不在登出时自动补写绑定；迁移说明与 CHANGELOG 警告，手工补写 `homeAccount` 恢复）；核实 2026-12-14 |
| KP-122 | cell 成员 reconcile（I6-2）的一次有界漂移重启失败后，该成员在本次 daemon 运行内停在 `FAILED`（`config-digest-mismatch`），旧进程仍在运行；另有几处已知边界 | 暂缓（cell 模型线；改文档回到与运行中进程一致或重启 daemon 可恢复）；核实 2026-12-14 |
| KP-123 | Windows 上以提升权限的进程运行时，`mkdir(0o700)` 建出的目录没有当前用户 ACE，旧私有性校验报 `unsafe-acl` | 已修复；托管 Windows runner 提升与标准令牌定向验收均通过；Windows 全量和真机不在本次验收范围；负责人 Windows 可移植性线 |
| KP-124 | Windows 上 `mobe gui --no-open --json` 启动记录的 `handoff_note` 仍称「private 0600 file」，而 Windows 没有 mode 位，文件私有性靠运行时目录的账号私有访问 | 暂不修（登记；`handoff_note` 是可改写的说明文字，不影响 `handoff_path` 与文件本身；负责人 Windows 可移植性线）；核实 2026-12-14 |
| KP-125 | 同一 adapter 被两个 agent 的 cell 声明时，写入不拒绝，路由读作“未绑定” | 延后（I6-4 critic P2-3；cm 线）；核实 2026-12-14 |
| KP-126 | cell 文档里的 adapter 成员不检查 adapter 是否存在 | 延后（I6-4 critic P2-4；cm 线）；核实 2026-12-14 |
| KP-127 | `agent.cell.get` 的受众包含 `bound-agent`，可读其他 agent 的 cell 文档 | 延后（I6-4 critic P2-5，待 owner 确认受众；cm 线）；核实 2026-12-14 |
| KP-128 | Lark 入站在 daemon 不可用超过 120 秒重试预算后记为 `forward-retry-exhausted` 死信，需要手工恢复 | 延后（I6-4 critic；cm 线）；核实 2026-12-14 |
| KP-129 | cell 运行时组合失败期间，本机每个 agent 发给 `user:<owner>` 的消息都以 `USER_DELIVERY_UNAVAILABLE` 被拒绝、不入队；`cache-identity-mismatch` 等原因下一直持续到人工修复 | 接受（I3 契约 §3.2 第 6 行：读不到 cell 不选聊天；按 cell authority 迁移说明手工修复 cache 恢复）；核实 2026-12-14 |
| KP-130 | 「本机运维者」不是硬边界：agent 自己的 shell 运行 CLI 时也算未验证的运维者，可读写 user agent cell，改变 owner 副本推往哪些聊天 | 接受（I7a critic P2-4；与 I7a 之前普通 agent cell 的 `agent.cell.update` 同等强度；cm 线）；R29 拆两边删除本机 IPC 调用方分类：hc-terminal-backend 线删 10 个文件，3 个 provider-key 文件随 magpie 退役 PR 删；两边都进 dev 后由后合入的一方关闭；核实 2026-12-14 |
| KP-131 | 成员 reconcile 重启时新旧配置都起不来，agent 停到下次启动或 `mobe agent start` | 接受（I6-5 critic V3 P1-1 裁定；cm 线）；核实 2026-12-14 |
| KP-132 | 留有 user-proxy 启动记录的 home 升级后 daemon 起不来，原因只在启动日志里 | 接受，不写兼容或迁移代码；核实 2026-12-14 |
| KP-133 | `agent tiers probe` 在 CLI 进程里跑探测，绕过 daemon 请求（两行受审例外） | 暂留，待迁移至 daemon 方法；核实 2026-12-14 |
| KP-134 | Windows 上 Pi agent 起不来：npm 全局布局下找不到 Pi SDK 包根；绕过探测后 SDK worker 在 Node `Crypto.getRandomValues` 生成 session ID 时退出 | 已修复（v0.5.5.5，#69、#92） |
| KP-135 | Windows 源码开发构建：PowerShell 中 `MOBE_BUILD_NATIVE=1 uv sync` 直接执行 `.sh` 报 WinError 193；editable 安装跳过 `_stage_tailcat()`，没有 `mobe-tailcat.exe` | 第 1 点已修复（native 构建不再执行 `.sh`，#3139；GitHub 托管 Windows runner 验证；真机未测）；第 2 点 editable 缺 sidecar 待 owner 裁定；负责人 Windows 可移植性线；核实 2026-12-14 |
| KP-136 | Windows 上 `mobe gui --stdin-stop` 在 PTY 关闭方式下退出复现不稳定；管道单独关闭 stdin 正常退出（退出码 0、无残留进程） | 已复现，未修复（GitHub 托管 Windows runner：ConPTY 关闭时根进程以 `0xC000013A` 被结束，清理未运行；#3139 的控制台句柄检查不处理这一事件；另一分支上的修复尝试两次未通过，修复不在 #69 里做，另行单独处理；负责人 GUI 启动维护者 / Windows 可移植性线）；核实 2026-12-14 |
| KP-137 | Windows 上 MCP channel 的父进程监视默认用 `os.kill(pid, 0)` 查 owner 是否存活；Windows 上信号 0 即 `CTRL_C_EVENT`，发出的是 Ctrl+C 而不是存活探测 | 已修复（v0.5.5.5，#89） |
| KP-138 | Windows 命名管道服务端 `accept` 与 `close` 并发时访问违例（`0xC0000005`），整个 pytest worker 崩溃 | 已修复（v0.5.5.5，#87） |
| KP-139 | device transport 存储与 tailnet `Slot` 在 Windows 上用 POSIX 模式位判定私有性，而 Windows 上模式位不代表访问控制 | 已修复（v0.5.5.5，#93） |
| KP-140 | 管理员账户下 tailnet `Slot` 的 `operation.lock` 建好后没有加固，随后的私有性检查必然失败（`TAILNET_STORAGE_UNSAFE`） | 已修复（v0.5.5.5，#106） |
| KP-141 | Pi workspace 信任根只看 `st_mode & 0o077`：不查属主，Windows 上模式位不代表访问控制，这项判定没有意义，Windows 上 workspace 信任根恒被拒绝（推断） | 已修复（v0.5.5.5，#105） |
| KP-142 | Windows 上含 CRLF 的 agent 配置读取长度错误 | 已修复，托管 Windows 定向回归通过，真机未测 |
| KP-143 | OrgFS 的节点名与作者是自报的，签名今天不强制 | 接受（owner 2026-11-25）；核实 2026-12-14 |
| KP-144 | OrgFS 只读成员与被降级成员的写入只在写入节点本地与第一跳节点门被拒 | 接受（owner 2026-11-25）；核实 2026-12-14 |
| KP-145 | OrgFS 的 blob 拉取请求带自报的请求方，只能拦住未改动的软件 | 接受；核实 2026-12-14 |
| KP-146 | 并发写同一受保护记录时，在合并中输掉的伪造更新被接受 | 不改；核实 2026-12-14 |
| KP-147 | OrgFS 递归列目录不分页 | 不修；核实 2026-12-14 |
| KP-148 | OrgFS 统计“正文未到”的文档时周期性扫描整张节点表 | 暂不改；核实 2026-12-14 |
| KP-149 | 带 `--base-version` 的写入在同一行冲突时后写者胜，不报错 | 待负责人决定；核实 2026-12-14 |
| KP-150 | 很旧的 `--base-version` 不再能合并，返回 `stale-write` | 接受；核实 2026-12-14 |
| KP-151 | 二进制文件没有人读就不会取回，也没有到达事件；`content_pending` 不计二进制 | 接受；核实 2026-12-14 |
| KP-152 | OrgFS 删除留下的墓碑随删除次数增长 | 接受；核实 2026-12-14 |
| KP-153 | OrgFS 移动操作的时钟是进程内计数 | 不在本次修；核实 2026-12-14 |
| KP-154 | OrgFS 被拒绝的远端更新不会自动对账 | 接受；核实 2026-12-14 |
| KP-155 | 网络可达性门在同名定义超过 8 个时不连边 | 登记，待门的维护者决定；核实 2026-12-14 |
| KP-156 | `orgfs.checkout` 对未知空间报 `checkout-io`，不说明原因 | 暂不改；核实 2026-12-14 |
| KP-157 | 加入 OrgFS 空间时，供给方信任加入者自报的作者 | 待加入与身份负责人决定；核实 2026-12-14 |
| KP-158 | GUI 回收站列表只显示默认上限内的条目 | 已过时（旧回收站入口已删除，#532） |
| KP-159 | 一个对端被分区时，重启的节点连不上其他对端（不属于 OrgFS 改动） | 待核实 |
| KP-160 | 侧车停顿约 3 分钟后，转发一直宕到 daemon 重启（不属于 OrgFS 改动） | 已修复侧车积压时的重启失败（#1022，unreleased (dev)） |
| KP-161 | `org invite` 返回 `USER_DELIVERY_TIMEOUT` 但成员已经加入（不属于 OrgFS 改动） | 已过时（邀请改为签发链接，#527） |
| KP-162 | 本机 IPC 请求超过 8 MiB 时直接断开，不回错误（不属于 OrgFS 改动） | 待查；核实 2026-12-14 |
| KP-163 | 离开组织的请求在等待 owner 确认时没有日志（不属于 OrgFS 改动） | 已过时（离开确认流程已替换，#631） |
| KP-164 | 真实 daemon 上 `org join` 以 `IDENTITY_CONFLICT` 失败（不属于 OrgFS 改动） | 已修复（v0.5.5.5，#155） |
| KP-165 | 请求注册表把带数据的已声明错误改写成 `DAEMON_ERROR`（不属于 OrgFS 改动） | dev 既有问题，已报 owner；核实 2026-12-14 |
| KP-166 | 一次广播丢失后，其余节点在约一分钟内仍可能报 `synced: true` | 接受；核实 2026-12-14 |
| KP-167 | 被移出空间的成员只在未改动的软件上收不到新内容；已取到的内容不追回 | 接受；核实 2026-12-14 |
| KP-168 | 成员在被移除但尚不知情时做的写入，重新邀请后被接受 | 待负责人决定；核实 2026-12-14 |
| KP-169 | 删除迁移前的旧空间目录后，只被它引用的二进制内容不回收 | 暂不改；核实 2026-12-14 |
| KP-170 | `org fs member invite` 接受不属于该组织的用户名 | 已修复（v0.5.5.6，#513） |
| KP-171 | 接受邀请在一次性 token 消费之后失败，重试只得到 `INVITE_CONSUMED` | 接受（owner 2026-11-27：不单独修，随加入方式重做消除）；核实 2026-12-14 |
| KP-172 | 持有方不在线或组织 actor 被占用时，加入组织约 30 秒后报 `DAEMON_ERROR` | 已修复（v0.5.5.5，#258） |
| KP-173 | 加入组织后最初几毫秒，两篇必有文档之外的内容可能还没到 | 接受；核实 2026-12-14 |
| KP-174 | Lark worker 的 `online` 与 stale 健康行在 ready 观测之间存在竞态，导致 exit 75 退避偶发失效 | 已修复（v0.5.5.5，#113） |
| KP-175 | 服务授权没有在两台真实机器、真实 tailnet 与真实 sidecar 二进制上验证过 | 待测（发版前做一次两机验收）；核实 2026-12-14 |
| KP-176 | `org service unexpose` 排在其它 sidecar 命令后面，前一条不应答时多等约 5–10 秒 | 接受（只是晚成功，不失败）；核实 2026-12-14 |
| KP-177 | 被 sidecar 拒绝的准入下发要等下一次准入派生（默认至多 30 秒）才重试 | 接受；核实 2026-12-14 |
| KP-178 | 服务授权到期由每台设备按自己的时钟判断，时钟不一致时到期时刻不一致 | 接受；核实 2026-12-14 |
| KP-179 | 登出不从组织目录撤下本设备的加密公钥 | 接受（不属于服务授权这次改动）；核实 2026-12-14 |
| KP-180 | 授权人身份来自 OrgFS「作者等于路径主体」规则，作者没有签名 | 接受（与 `devices` 段同等强度）；核实 2026-12-14 |
| KP-181 | 接收方对某授权人的扫描超限时，看不到他其间的撤销 | 接受（「未知」不等于「没有授权」）；核实 2026-12-14 |
| KP-182 | E2E-015 本机工作流的首个受管节点在接收任务前到期 | 修复中，#6 受管身份投递层已通过原脚本，2026-12-21 |
| KP-183 | `test_smoke_cleanup.py::test_a_pid_that_cannot_be_signalled_is_reported_left_and_the_others_are_still_stopped` 本机全量偶发一次：`assert len(others) >= 2` 实得 1 | 待核实 |
| KP-184 | `test_enforcement_faults.py` 的 `…ends_within_a_bound[a-derivation-stuck-on-the-push-of-that-port]` 偶发失败：最后一条断言 `fault_file.exists() is False`（与同文件其余用例一起跑时约 12%–23%，单独跑约 2%） | 已修复（v0.5.5.5，#152） |
| KP-185 | `contract/run-all.sh --isolated-only` 在 dev 上固定红（11/14）：没有 daemon 时 `message send/ack/targets` 答 `NODE_ID_NOT_CONFIGURED`，runner 期望 `DAEMON_UNAVAILABLE` | 已修复（v0.5.5.6，#394、#397） |
| KP-190 | tailnet 凭据的本地登记 golden 里，已签名的 hex 报文仍带改名前的产品名 | 不修（私钥不在仓库里，无法重签；重新采集时替换）；核实 2026-12-14 |
| KP-191 | `scripts/verify/` 另有 5 个仪器的默认仓库仍是已归档的 Forgejo 仓库 | 已过时（旧验证脚本已删除，#620） |
| KP-192 | 服务管理测试的夹具用真实家目录做「假」家目录，用户名恰为旧产品名时 `installed` 误报 | 已修复（v0.5.5.5，#112） |
| KP-193 | 账号邀请拾取随 Casdoor 退役 | 已过时（账号邀请拾取已退役，#166） |
| KP-194 | 旧模型网关与新 OIDC issuer 的验收范围 | 已过时（旧模型网关已退役，#281） |
| KP-195 | 旧名门仍把 GitHub 组织路径的部分出现计入旧产品名额度 | 已过时（旧产品名检查与改名执行工具已于 2026-12-24 退役，见 [d-drop-old-name-gate](decisions.md#d-drop-old-name-gate)） |
| KP-196 | PAC 迁移测试读取活跃日志时可能读到半行 JSONL | 待修（重跑失败分片，core-restructure 跟进）；核实 2026-12-14 |
| KP-197 | 显式加入已写目录但 ACL 加入失败时，同一邀请链接无法补齐 | 已修复（v0.5.5.5，#304） |
| KP-198 | 状态 IPC 投影测试偶发超过 0.5 秒门限 | 待核实 |
| KP-199 | tailnet 凭据退役恢复测试偶发返回 `NOT_SENT`，断言期望 `UNKNOWN` | 已修复（测试，unreleased (dev)） |
| KP-202 | 转发的 `workflow.complete` 拒绝结果缺少结构化诊断 | 延后（D8 的准入归位保留现有结果格式）；核实 2026-12-14 |
| KP-203 | listener-free `request_http` 启动用例在无关 dev 提交上偶发失败 | 已修复（v0.5.5.5，#275） |
| KP-204 | 失败进程的 stop 保留与后续 full drain 用例偶发失败 | 已修复（v0.5.5.5，#275） |
| KP-205 | 已接受但未完成的 stop 用例偶发未呈现 `stopping` | 已修复（v0.5.5.5，#275） |
| KP-206 | restore gate 的 shutdown 响应测试偶发读超时 | 待核实 |
| KP-210 | 双节点会话读取测试中，第二节点显式加入并推进一个扫描周期后，会话列表偶发为空 | 已修复（v0.5.5.6，#437） |
| KP-211 | POSIX 上只改 `HOME` 跑 pytest，服务单元保护检查仍会枚举宿主账号的服务目录 | 已修复（v0.5.5.5，#275） |
| KP-212 | `org.join` 不验证加入者的 OIDC 身份：加入证明的两端已实现，尚未接线；权威端比较的是自报的 owner | 已分期（Org Cell C 片接线，依赖 UID 邀请栈）；接线前只把邀请发给可信设备；核实 2026-12-14 |
| KP-214 | 运行时守卫在 actor turn 内观测到 9 处阻塞等待（12 行），尚未做环分析 | `EffectLane.close` 位点已修复（已从基线删除）；其余位点已入 only-out 基线（4 行经 owner override 补录），环分析排在 KP-213 修复之后；核实 2026-12-14 |
| KP-215 | 本机离开停在 `orgfs-pending` 后，重新打开的离开对话框预览被判过期，GUI 无法续完离开 | 暂不修（读代码推出，未复现），排期待定；核实 2026-12-14 |
| KP-216 | org join 重试用例偶发在重试之前就抛出 `not-a-member: supplier went offline` | 已修复（v0.5.5.6，#414） |
| KP-217 | actor turn 静态扫描解不出 `self.<attr>.method(...)` 这类经实例属性持有的端口调用，只经这类边可达的阻塞等待会漏报 | 已知限制，修法见正文；KP-213 门的运行时守卫部分兜底；核实 2026-12-14 |
| KP-218 | OrgFS 远端准入契约测试 `_pair` 偶发 `no-holder-online`：首次 join 可能赶在 owner 的空间同步建立之前 | 已修复（v0.5.5.6，#458） |
| KP-219 | 离开已删除的组织时，离开预览请求就完成了本机离开，GUI 却显示报错 | 暂不修（既有，读代码推出，未复现），排期待定；核实 2026-12-14 |
| KP-220 | pytest shard 1 在 99% 时超时，缺少四个用例的完成记录 | 待核实 |
| KP-221 | Agy 1.5.25 的 ACP 会话未列出或接受自定义 Gemini 模型 | 保留启动前拒绝，待 ACP 支持；核实 2026-12-14 |
| KP-222 | home lease 续租诊断用例偶发在首次 claim 时超时 | 已修复（v0.5.5.6，#495） |
| KP-223 | 跨设备模型服务授权依赖 Magpie 授权方在转发路径上严格鉴权，撤销与到期能否生效未证明 | 已过时（授权改由服务授权机制负责，#384、#476） |
| KP-224 | `service.grant` 与同端口的 `network.unexpose` 并发时，grant 可能在撤销之后写入，端口以同一 kind 重新暴露后该 grant 重新生效 | 暂不修（读码推断，未复现）；unexpose 后按端口核对 grant；核实 2026-12-14 |
| KP-225 | Windows 上 mobe 不能替用户启动 Magpie；要先自己打开，否则 `mobe provider` 命令返回 `SERVICE_UNAVAILABLE`，绑定逻辑模型的成员启动被拒 | 已接受的限制（Magpie 在 Windows 上没有后台服务）；已打开的 Magpie 可以使用（#2821）；读码确认，未在 Windows 上实测；核实 2026-12-25 |
| KP-230 | OrgFS 加入失败后查询偶发返回 `no-holder-online` | 已修复（v0.5.5.5，#294） |
| KP-231 | Org Cell 回收测试偶发仍能在快照中看到 actor | 已修复（v0.5.5.5，#294） |
| KP-232 | OrgFS 重启后邀请成员的集成测试偶发报 `no-holder-online` | 已修复（v0.5.5.5，#294） |
| KP-233 | 签名打包中断测试在发送 SIGINT 后等待脚本退出超时 | 已修复（v0.5.5.5，#299） |
| KP-234 | 并发 `agent start` 不同 agent 时误报 `AGENT_VERSION_CONFLICT` 并丢失 `lastSessionId` | 已修复（v0.5.5.6，#363） |
| KP-235 | 在线成员越多 `agent start` 结算越慢，约 50 个成员时并发启动触发 `PORT_OVERLOADED` / `SUBMIT_OUTCOME_UNKNOWN` | 已修复（v0.5.5.6，#373） |
| KP-236 | 负载下向 daemon 高频发送 SIGUSR1 取栈，daemon 段错误退出 | 已修复（v0.5.5.6，#365） |
| KP-237 | 隔离 `HOME` 下无法验证升级后的自动重启：旧 CLI 经 supervisor 重启，按契约报 `service-account-home-mismatch` | 不修（不改产品、不新增无监管重启路径；E2E-010 该项记 BLOCKED，真实账号 home 留给真机发布验收）；核实 2026-12-14 |
| KP-238 | 从 v0.5.5.5 升级时已登记的交互会话在新 daemon 上留下无载体、永不静默的 interactive 行，`agent config rebind` 被拒 | 已修复（v0.5.5.6，#511） |
| KP-239 | 授权读取 agent 自有 `secrets.sqlite` 时不核对写入事件与指纹（S9 D 删除了唯一带核对、已无产品调用者的旧函数） | 不在 S9 修（t1rd 2026-12-09 裁定；是否补核对由 owner 另行排期）；核实 2026-12-14 |
| KP-240 | 无限重试预算测试在固定时间窗内可能只观察到两次重启 | 已修复（v0.5.5.6，#422） |
| KP-241 | CLI group help 用例主体通过后，isolated-mobe-home teardown 偶发 ENOTEMPTY | 已修复（v0.5.5.5，#275） |
| KP-250 | 发布清单恢复依赖本地候选 wheel | 待修（首次发布后增加独立恢复入口）；核实 2026-12-14 |
| KP-251 | 开发者安装（PyPI 索引、git、本地 checkout 或 wheel）的定时运行直接跳过，定时 Lark 凭据检查随之不跑 | 已知差异（owner 2026-12-10：开发者安装没有自动升级承诺；凭据检查用显式手动命令，后续评估解耦）；核实 2026-12-14 |
| KP-252 | 发布工作流的协调与中断恢复需加固 | 待修（首次发布后加固）；核实 2026-12-14 |
| KP-253 | 开发者安装的升级由开发者自己的包管理器负责，`mobe daemon upgrade` 只返回提示 | 已过时（开发者安装退出自动升级，#595） |
| KP-254 | 正式 PyPI 发布在成功冒烟后跳过上传和公网验证 | 已修复（v0.5.5.6，#330） |
| KP-255 | internal 轨道尚未以新包名发布，轨道推进缺自动化入口 | 已修复（v0.5.5.6，#383、#408） |
| KP-256 | track 推进缺自动化：internal 与 nightly 只能手工推进 | 部分修复（internal 已实施，nightly 定时编排待实测，缺口 5 保留）；核实 2026-12-15 |
| KP-258 | 签名身份 `check` 偶发误报 identity not found：`grep -q` 提前退出，pipefail 下写端 SIGPIPE | 已修复（v0.5.5.6，#488） |
| KP-259 | restore 结算测试偶发红：1 秒启动超时在 CI 负载下被超过，测试桩缺 `mark_harness_failed` | 已修复（v0.5.5.6，#521） |
| KP-260 | 强制 DERP 时 Tailcat 服务端重绑后关闭挂起 | 已修复（v0.5.5.6，#345） |
| KP-270 | 登录刷新在锁外读凭据、发请求，并发两次会重放同一 refresh token | 已修复（v0.5.5.6，#376） |
| KP-271 | issuer 已轮换但应答未写回时，本机留着旧 refresh token | 已修复（v0.5.5.6，#376） |
| KP-272 | 旧 OIDC 客户端的登录态无法生成加入证明 | 不修，不写兼容代码；核实 2026-12-14 |
| KP-273 | 凭据包的 OIDC 客户端跟随重定向，重定向目标的令牌应答可能被写回本机登录 | 已修复（v0.5.5.6，#401） |
| KP-274 | daemon 换代后重放登出会新开一次登出 | 已修复（v0.5.5.6，#415） |
| KP-275 | CLI 进程内仍有 OIDC 刷新（`mobe org member invite` 的短链） | 已修复（v0.5.5.6，#466、#469） |
| KP-276 | 设备 tailnet 重试测试 `test_post_send_interrupt_…[KeyboardInterrupt-retire]` 偶发 `AUTHORITY_UNAVAILABLE`：夹具登记阶段对本机假 authority 的 TLS 握手未在 1 s 内完成 | 暂不修，只登记（t1rd 2026-12-08）；机理未查，再出现时取证；核实 2026-12-14 |
| KP-280 | 隔离 `HOME` 下 `mobe doctor` 恒为退出码 1：`daemon-service` 按契约报 `service-account-home-mismatch` | 不修（按契约设计；隔离环境按 `--json` 的逐项检查判定）；核实 2026-12-14 |
| KP-281 | 交互式 Codex 成员刚退出就恢复，偶发 `AGENT_ALREADY_RUNNING`：harness actor 先发应答、后发布状态投影 | 已修复（v0.5.5.6，#419） |
| KP-282 | 协调器测试 `…_after_reservation_reply_times_out` 在负载下偶发失败：50 ms 应答超时也计入了预留落盘 | 已修复（v0.5.5.6，#403） |
| KP-283 | OrgFS 成员契约测试 `_joined` 偶发 `no-holder-online`：首次 join 赶在 owner 的空间同步建立之前 | 已修复（v0.5.5.6，#405） |
| KP-286 | operator 在 reconcile 效果在途时重启成员，recheck 被丢弃，cell 一直 DEGRADED 且不自愈 | 已修复（v0.5.5.6，#454） |
| KP-284 | cli-blackbox 的 live doctor 检查只认三态与退出码 0/1，产品 doctor 有第四态 `unknown` 与退出码 10 | 已修复（v0.5.5.6，#416） |
| KP-285 | `mobe doctor` 有 14 处非 ok 行构造时不带 `action`，违反 sealed schema“每个非 ok 行都带可执行 action” | 已修复（v0.5.5.6，#423） |
| KP-289 | `mobe doctor` 有 3 条既有 action 的 `command` 把日志路径写死为 `~/.mobe/state/logs/daemon.jsonl`，非默认 home 下指向另一个文件 | 已修复（v0.5.5.6，#427） |
| KP-292 | `mobe doctor` 里判定依赖 daemon 数据的行（maintenance-tick、pac-gc、lark-inbound、model_catalog、zenoh、org.network）在 CLI 里判定并生成 action，daemon 只给原始数据 | 待修（结构债，只登记不实施：判定与 action 改由 daemon 在响应里给出，CLI 只渲染；离线行留在 CLI；设计另行排期）；核实 2026-12-14 |
| KP-294 | route-session 检查读 `<home>/state/logs/daemon.jsonl`，而日志在 `_state_dir()/logs`；state 与 home 并列时该行静默不出现 | 已修复（v0.5.5.6，#439） |
| KP-293 | `test_windows_import_smoke.py` 的子解释器带 `-I`，把 `src/mobe` 下的模块全部 import 一遍，往源码树写 1,924 个 `.pyc` | 已修复（v0.5.5.6，#427） |
| KP-295 | route-session 检查被一行它没料到的日志弄崩：非对象行抛 `AttributeError`，无时区的 `ts` 抛 `TypeError`，`mobe doctor` 整体失败 | 已修复（v0.5.5.6，#439） |
| KP-296 | `test_route_session.py` 自己不装 CLI 组合根，单跑这个文件时 9 例全部失败（`CLI services are not installed`） | 已修复（v0.5.5.6，#439） |
| KP-297 | 进程 umask 为 002 时，自己造 supervisor unit 文件的测试失败：第一批 `tests/shell` 下 4 个文件 12 例（stop 不经 supervisor、start 自己 spawn），第二批 `tests/daemon/application/composition/service/` 下 4 个文件 14 例（unit 判为不归属）；umask 022 下全过，CI 绿 | 已修复（v0.5.5.6，#439） |
| KP-298 | 交互式成员程序刚结束就 `agent.create existing=reuse`，偶发 `AGENT_ALREADY_RUNNING`：desired-state 已写 stopped，绑定与状态投影还没跟上 | 已修复（v0.5.5.6，#454） |
| KP-299 | onboarding GUI 测试先绑端口 0 再关、把端口号交给 GUI 子进程，其间端口可被占，偶发 `GUI_PORT_IN_USE` | 已修复（v0.5.5.6，#454） |
| KP-430 | 残留门与 `rename.py` 的豁免规则不同步，allowlist 无法用工具重新生成 | 已过时（旧产品名检查与改名执行工具已于 2026-12-24 退役，见 [d-drop-old-name-gate](decisions.md#d-drop-old-name-gate)） |
| KP-431 | E2E-004 运维文档把实测 Linux ARM64 runner 写成 macOS；E2E-011 registry 的真实环境标记易被误读为 CI 前缀也需要生产环境 | 已修复（unreleased (dev)，#640） |
| KP-432 | macOS 薄壳被 SIGKILL 时，正在运行的独立 bootstrap 进程组会继续成为 orphan；SIGTERM/SIGINT 已走受管退出并整组回收 | 已知限制（2026-12-12 真机实测；SIGKILL 不可捕获，macOS 无 pdeathsig 保证，不硬绕；只能按已核实的测试进程身份清理）；核实 2026-12-14 |
| KP-433 | 慢网络下 uv 读取依赖响应体超时，macOS DMG 首开和 CLI 安装可能失败 | 待修（2026-12-12；进程级 `UV_HTTP_TIMEOUT` 临时规避；DMG 改离线种子，CLI 在线安装另行处理超时和镜像）；核实 2026-12-14 |
| KP-434 | GUI 请求架构检查在基线上已有差异，当前 dev 门未执行该脚本 | 已修复（2026-12-23，#1878）。`gate.yml` 的 `gui-unit` 已运行该检查、`check_gui_unavailable_copy.mjs` 和两者的自测。修正误判规则，删除 4 条过期账本；3 处合理用法登记为带理由的例外 |
| KP-436 | OrgFS join 错误排序用例偶发返回 `supplier-not-online` | 已登记（2026-12-12）。在基线和候选提交上延迟 owner mesh 初始化，各 3/3 复现同一断言失败；核实 2026-12-14 |
| KP-437 | 首次登录测试在驱动首次轮询前检查 `identity.polls`，偶发读到空列表 | 待修（2026-12-13）。在 dev 和 #743 上将驱动延后 250 ms，均复现第 93 行失败；核实 2026-12-14 |
| KP-438 | Codex 强制清理用例第二次停止进程时偶发报告 `turn runtime did not drain` | 待查（2026-12-13）。停止超时为 10 ms，本地焦点测试通过；核实 2026-12-14 |
| KP-439 | 开发工具浮动球遮挡「设备」和私聊「发送」按钮 | 已修复（unreleased (dev)，#1105） |
| KP-440 | Service Connect 启动测试扫描整个进程，可能把无关 `threading.Timer` 计入启动线程 | 待测（2026-12-13）。单跑核对并保留创建栈；核实 2026-12-14 |
| KP-441 | 回复提交超时后的回执读取报 SQLite 锁错误；重启重试测试的线程偶发未按时结束 | 锁错误已修复（unreleased (dev)）；线程超时原因待查，再次出现时采集线程栈 |
| KP-443 | Zenoh 收件箱重启测试中，接收方已确认的消息仍在发送队列 | 待查（2026-12-13）。两个版本均可通过延迟状态回复复现，首次 CI 触发原因未明；核实 2026-12-14 |
| KP-444 | E2E-001 本地诊断用 `orgfs.invite` 向组织空间添加成员，准备阶段即被拒绝 | 待修夹具（2026-12-13）。保留组织成员管理边界；核实 2026-12-14 |
| KP-446 | 转发监督器关闭时，重启定时器可能向已关闭的状态单元提交请求 | 保留线程警告，待排查关闭竞态；核实 2026-12-14 |
| KP-447 | GUI 会话转发测试偶发把后台 ping 当作最后一次业务调用 | 待测（2026-12-13）。新旧版本各单跑 5 次均通过，保留断言并记录调用时序；核实 2026-12-14 |
| KP-448 | OrgFS 创建空间的通告丢失后，读者加入未能恢复 | 已修复（本地焦点验证 2026-12-19；待 CI 与新组织实机复验） |
| KP-449 | PAC 旧投递扫描先截取 128 行，可能漏掉排在后面的有效投递 | 修复中（2026-12-22）。由卡片 `af23508b` 跟踪 |
| KP-450 | Tailnet 快速合入后，架构评审可能没有对应 PR 头的结论 | 按提交核对分片与评审，缺失结论保留 UNKNOWN；核实 2026-12-14 |
| KP-451 | 归档的 v8 演练 #826 有 21 个 pytest 用例失败 | 已修复（unreleased (dev)，#846、#851） |
| KP-452 | Discord gateway 旧连接代次关闭用例中，当前 WebSocket 提前关闭 | 待核实 |
| KP-453 | #842 的 Zenoh 发送方重启测试再次出现已确认消息仍排队 | 重复（见 KP-443） |
| KP-454 | 一批 PR 清理合入后未收到对应头提交的架构评审结论 | 重复（见 KP-450） |
| KP-455 | GUI 启动 JSON 输出前收到 SIGINT，测试子进程未在 20 秒内退出 | 已修复（只改测试，unreleased (dev)）；两次 CI 失败的归因为推断，产品影响 UNKNOWN，2026-12-21 |
| KP-456 | 退役 `INVALID_SESSION_SOURCE` 后，`message.send` HTTP 投影的两项测试摘要仍钉在旧值 | 已修复（unreleased (dev)，#850） |
| KP-457 | mount 只读不变式用例两次列目录之间 SQLite WAL/SHM 文件消失 | 已修测试（#1834；两次清单均只排除 `lifecycle-operations.sqlite3` 的 WAL/SHM 文件） |
| KP-458 | relogin 集成用例收到公共身份快照不可用 | 已登记为偶发 CI 失败；保留原断言 |
| KP-459 | Tailnet 远程待处理设备丢弃用例的暂存材料集合不稳定 | 已登记为偶发 CI 失败；保留原断言 |
| KP-460 | OrgFS 加入清理用例偶发以 `no-holder-online` 结束 | 已修复（测试，unreleased (dev)） |
| KP-461 | 默认组织失去 authority 设备后无法接纳新设备，预留仍阻挡新建 | 延后至多 authority 线（#866） |
| KP-462 | E2E-034 S3 耗尽 mailbox 创建配额，部分清理导致 S4–S9 级联失败 | HARNESS；夹具、清理与产品错误码在 0.5.6.1 后处理 |
| KP-463 | 同组织两人从名册进聊天，站内不能互发私信 | 核验邀请双机互发和回执通过；老成员自动补账号记录已合入（#3008），旧组织与发布包待复验 |
| KP-464 | 指定成员作入口后收到用户原问，直接回复被拒 | 入口按 Agent 身份回信，两种入口已通过双 Pi 复验 |
| KP-465 | macOS 双 daemon 迁移后离线启动返回 `SERVICE_UNAVAILABLE`，未记录预期的 Magpie 状态探测 | 已修复（只改测试，unreleased (dev)，#1951） |
| KP-466 | 两个测试的首次派发计数在 CI 中为 0，预期为 1（排队批次、headless 保留占用） | 登记观察，原因 UNKNOWN，2026-12-24；第二个用例由 #1814 跟踪 |
| KP-467 | 脚本安装升级失败后 `mobe` 命令消失 | 修复中，已验证重跑安装脚本可恢复，2026-12-16 |
| KP-468 | Discord 网关收到关闭码 4002 后，测试等待第二次连接超时 | 待查，原因 UNKNOWN，2026-12-17 |
| KP-469 | macOS 上 TTY 交接测试超时、主端查询报错与描述符清理失败 | 待测，2026-12-18 |
| KP-470 | Zenoh detach 测试第三个监听器绑定时报端口占用 | 单次观察，待复核，2026-12-19 |
| KP-471 | restore gate 用例在 adapter restore 开始前报 SQLITE_CANTOPEN | 单次观察，待复核，2026-12-20 |
| KP-472 | OrgFS due tick 测试在 tick 前读到 synced 已为 true | 单次观察，待复核，2026-12-20 |
| KP-473 | 旧候选 APK 换用持久签名密钥后不能覆盖升级 | 一次性，不修，2026-12-20 |
| KP-474 | Windows 套件 harness 自测 `test_shutdown_records_pytest_cleanup_and_a_worker_waiting_for_execnet` 偶发只记到 `worker-unconfigure`：pytest unraisableexception 清理的 5 次全量 GC 超过 2 秒泄漏计时 | 已修复（只改测试），2026-12-20 |
| KP-476 | 自由线程 Python（3.14t）上 daemon 导入 eclipse-zenoh 后重新开启 GIL，actor handler 仍然串行 | 暂不排期，zenoh 发布 cp314t 后重启，2026-12-20 |
| KP-477 | E2E-001 本地诊断重启时丢失启动端点 | 待修夹具，保留单次启动语义，2026-12-21 |
| KP-478 | API key 认证的 Claude 成员不加载 Channel，收件箱消息唤醒不了它 | 待测（真实 OAuth 下的主 Agent 唤醒未测），2026-12-21 |
| KP-479 | 成员通道重放测试 `test_replay_after_process_reconstruction_preserves_completed_receipts` 在 CI 偶发 `DaemonUnavailableError`（Member report refused）；macOS 本机 xdist 下该文件四个测试稳定失败 | 暂不修，待查；CI 重跑，2026-12-21 |
| KP-481 | 同一设备的两份副本（如复制的 home）同时更新纯文本设备记录时，内容可能拼接 | 暂不修，等能读两种文档的版本成为最低支持稳定版后恢复写整值（#1735），2026-12-21 |
| KP-480 | Codex 升级后写出新的自有文件，native 根允许清单不认识，Codex 成员停止后无法再启动；仓库没有可钉住的 Codex 版本来源 | 待定版本来源；0.178.0 的两类文件由 #1663 修复，2026-12-21；`.personality_migration` 由 #2584 修复（unreleased (dev)）；更新 Codex 后旧链接对不上的问题由 #2908 修复（#2903，unreleased (dev)）；Codex 降级仍会卡住，见 #2578 |
| KP-482 | 永久删除受保护目录中自己的文档时，本机成功而其他设备拒绝，此后本机的目录改动不再到达 | 暂不修；普通删除不受影响，修复方向是本机先按同一规则拒绝，2026-12-21 |
| KP-483 | 网页启动时网络变化，侧栏暂时没有组织入口 | 待测，可在用户设置手动刷新账号状态，2026-12-21 |
| KP-484 | Tailnet 设备丢弃测试的回环 TLS 等待太短，CI 偶发失败 | 已修复（只改测试，#2071，unreleased (dev)），2026-12-22 |
| KP-485 | 旧组织升级脚本无法读回目录或完成 Agent 消息往返 | 待核实，2026-12-22 |
| KP-487 | 测试遍历 `tests/` 或未跟踪文件时读到其他用例刚删除的临时 probe 目录，报 `FileNotFoundError` | 已修复（只改测试与 CI 检查，unreleased (dev)），2026-12-22 |
| KP-489 | 耗时长的入网操作会使 `status` 超时，daemon 可能因此重启边车并中断该操作 | 待测 |
| KP-490 | pycrdt 0.14.9 的订阅绑定创建线程，随共享类型对象在别的线程上释放时会泄漏并继续触发 | 不修（上游限制）；产品代码只在一次修改的前后订阅（#1667） |
| KP-491 | home 复制到没有机器标识的机器时发现不了；机器后来有了标识且改过主机名或网卡时，会误换一次身份 | 已接受的限制；等 #1938 实现后再考虑收紧 |
| KP-492 | 隔离契约检查在 daemon-lifecycle 创建状态刷新器时缺少 `actor_host` | 已修复（unreleased (dev)，#3418），2026-12-30 隔离检查通过 |
| KP-493 | 清理一个空间或退出组织时，另一个空间仍在用的相同文件可能被删除；本机是最后一份时内容丢失 | 部分修复（unreleased (dev)，#2138）；空间目录缺失、为空或停在未完成加入时仍会误删（#2103）；规避：完整修复前不要清理空间，也不要让设备退出组织；核实 2026-12-23 |
| KP-494 | `HARNESS_STATE_DIR` 经过用户自建的符号链接时，中途放弃的 OrgFS 加入留下删不掉的文件，此后加入该空间一律被拒 | 只登记，不修（#1833 不改删除逻辑）；规避：用解析后的真实路径；核实 2026-12-22 |
| KP-495 | 磁盘很忙时，收件箱命令会超过 2 秒时限（`InboxAuthorityTimeout`）；最初见于 `test_outbox_ack_or_ttl.py` 的 `[actor]` 用例 | 待排期（#2759）；人为加压时实测，真实频率 UNKNOWN；核实 2026-12-24 |
| KP-496 | 飞书已收下回复但确认丢失，且下一次重试在一小时之后时，同一条回复可能再发一次 | 只登记，暂不改代码；读代码与官方文档得出，未实测；核实 2026-12-23 |
| KP-499 | 消息状态 `fetched` 容易被当成已处理；它只表示已进入对方的收件箱 | 0.5.7 不改状态含义，拆分状态归 #17 |
| KP-500 | daemon 重启后，要等每个 Agent 都有恢复结果才回答请求；一个启动慢的 Agent 会挡住全部请求 | 已修复（unreleased (dev)，#2802）；核实 2026-12-25 |
| KP-501 | Agent 第一次启动失败后重试，或崩溃后自动重启时，`mobe agent stop` 显示成功却停不住；有时程序会一直留着 | 停止已修复（unreleased (dev)，#2765）；删除未修，归 #2455；核实 2026-12-25 |
| KP-502 | 新建并启动、但还没说过话的 Claude Agent，在 daemon 重启或更新后不会自动回来 | 已修复（unreleased (dev)，#2585）；绑定了逻辑模型的 Agent 不在内（#2581） |
| KP-503 | 更新已装好、后台还没重启时，旧后台第一次用到某些功能会报错 | 0.5.7 不修；重启后台即消失；核实 2026-12-24 |
| KP-504 | 连接或 `cell.failOpen` 指向附加 harness 成员时，`agent.reset` 被拒绝，要先手动改 cell | 暂不改，维持拒绝（不丢数据）；读代码得出，未重现；核实 2026-12-24 |
| KP-505 | 组织更换申请信箱时，少数情况下申请没有答复，或信箱关不掉 | 暂不修，已分别登记（#2738、#2755、#2756、#2767）；读代码得出，未重现；核实 2026-12-25 |
| KP-287 | 调度 offer 测试 `test_four_hung_dispatches_do_not_starve_a_healthy_worker` 中健康 worker 偶发准入超时 | 已修复（unreleased (dev)，#2682） |
| KP-288 | Lark exit 75 退避测试在把注入时钟拨过退避期后 `reconcile()` 仍答 0，没有重启第三个 worker（与 KP-174 方向相反） | 待查（退避用注入时钟，子进程退出与观测是真实时间；先登记，机理后看；KP-174 不重开）；核实 2026-12-14 |
| KP-290 | Lark 重连风暴测试偶发只扫一轮（`calls` 为 1）：第一轮 0.02 s 的 reconcile 期限包住了测试自己的 100 次回调 | 待查（读代码的假设，未实测；倾向只改测试）；核实 2026-12-14 |
| KP-291 | dispatch tick 测试 `test_blocked_harness_reconcile_does_not_stall_dispatch_tick` 偶发超出 0.3 s 墙钟门（CI 实测 0.726 s） | 待查（读代码的推断，未实测；倾向改为断言顺序）；核实 2026-12-14 |
| KP-300 | Pi 成员在 daemon epoch 变更后不重新注入 kept 消息 | 已修复（v0.5.5.6，#511） |
| KP-301 | Codex 成员：被拒的 turn report 无限重试，unavailable ack 直接记为 STATUS_UNKNOWN，日志 stage 名过时 | 已修复（v0.5.5.6，#511） |
| KP-302 | 空闲 Codex 成员没有 doorbell，每 0.5 秒列一次待收消息（约每分钟 120 次） | 只登记，发版后排（需要成员侧 doorbell 设计）；核实 2026-12-14 |
| KP-303 | `test_worker_workflow_notification_stays_from_the_worker_session` 依赖执行顺序：单文件运行失败 | 只登记，不修、不阻塞；核实 2026-12-14 |
| KP-304 | `test_the_import_smoke_leaves_no_bytecode_under_src` 在 CI 分片里偶发红：数整个 `src` 下 `.pyc`，同分片其他 xdist worker 并发写入（`assert 1876 == 1874`） | 已修复（v0.5.5.6，#514） |
| KP-305 | Codex carrier 合约测试 `test_a_delayed_turn_start_cannot_reorder_the_failed_ended_reports` 在 CI 分片负载下 2 秒 `wait_for` 超时 | 只登记，随 hc-terminal-backend 乙组进 dev 并修（倾向：2 秒等待改用本文件的 `WATCHDOG`，断言含义不变）；遇到先重跑失败作业；核实 2026-12-14 |
| KP-306 | headless carrier 测试 `test_settled_batch_result_does_not_revive_a_late_offer_claim` 在 CI 分片负载下 `IndexError`：30 毫秒 offer 超时内假 harness 还没被调用，`dispatched` 为空 | 只登记，随 hc-terminal-backend 乙组进 dev 并修（倾向：读 `dispatched[0]` 前有界等待假 harness 被调用，30 毫秒超时不变；未实测）；遇到先重跑失败作业；核实 2026-12-14 |
| KP-307 | 成员载体与 daemon 版本不一致只有载体自己知道（`hello` 应答 `ready: false`、工具调用得到 `MCP_CHANNEL_STALE`）；成员视图与 `mobe doctor` 没有信号 | 发版后排期（方向：在成员视图 `agent.member` 状态里给出 channel 失配原因，不恢复 `interactiveSessions`）；规避：按迁移指南重启该成员；核实 2026-12-14 |
| KP-308 | 成员终端 attach、成员投递重试与 owner 设备审批的进程拓扑检查（peer 是本 home 受管进程或其后代）拒绝时返回授权类码 `CALLER_NOT_AUTHORIZED`，但它不是授权判定 | 已修复（unreleased (dev)，#1593、#1637）：#1637 取消了投递重试与设备审批的拓扑检查，本机同用户调用一律放行，其他来源返回 `LOCAL_OPERATOR_REQUIRED`；成员终端 attach 只保留自环保护，用同一个码 |
| KP-341 | `test_concurrent_first_service_calls_construct_and_close_exactly_one_manager` 稳定红「进程内仍有 `service-connect-scheduler` 存活线程」：同一 worker 先跑的启动失败用例漏了一个 scheduler 线程（`_build_service_manager` 在 try 之外调 `_grant_source()`） | 已修复（v0.5.5.6，#500） |
| KP-342 | `test_confirming_a_member_whose_exit_was_handled_is_answered_at_once` 偶发 `record.process` 仍为 `ProcessOwner`：用例只做 50 次无间隔 reconcile，负载下退出还没被观察到就停了 | 已修复（v0.5.5.6，#503） |
| KP-360 | Tailcat closecheck 子测试 `TestPublicServerCloseRelayRestart/restored-no-rogue` 偶发 `stopped relay still listening` | 不修，待观察（非 org 离开改动引入：两点测试二进制逐字节相同，复现率都是 1/10；原因未证明）；核实 2026-12-14 |
| KP-365 | 已有成员在第二台设备上用邀请加入时收到 `MEMBER_CONFLICT` | 核验邀请可登记新设备。#1773 已定新编号忽略同名墓碑，原机凭所有者新邀请可重新加入，待实现。原席位缺证仍受保护。 |
| KP-366 | v2、v3 组织邀请链接携带服务端长期传输 PSK；v3 不限接收人，转发扩大影响 | 发版后改用收件箱交付，并逐项验证控制操作的传输 peer 绑定；核实 2026-12-14 |
| KP-367 | 历史账号的登录名含冒号或首尾空白时，组织加入申请返回 `ORG_REQUEST_OWNER_UNSUPPORTED` | 本版在签发前拒绝，保留原始身份；核实 2026-12-14 |
| KP-368 | 申请获批后，`org.request` 同步执行加入，耗时可超过会话 host 的 15 秒请求期限，调用方得到结果未知 | 本版保留已加入记录，再次查询返回同一结果；后台加入在 0.5.6 之后；核实 2026-12-14 |
| KP-369 | authority daemon 重启后，申请端兑换邀请约需 15 秒；推测原因是复用了池中旧的 Tailcat client | 0.5.6 之后先分段计时证实，再决定是否在对端重启后重建 client；核实 2026-12-14 |
| KP-370 | 加入的 redial 等待与同一 org actor 上的目录发布成环，偶发 10 s 超时，并被折成 `DAEMON_ERROR` | 已修复（unreleased (dev)，#615） |
| KP-371 | 新成员入链瞬间，owner 以它为 supplier 拉取，记 `orgfs.sync.failed`（`no-holder-online`） | 只登记观察，不修（不影响结果）；核实 2026-12-14 |
| KP-372 | 退出最后一个组织并重启后，本机 Go roster 仍在、`memberReady=true`，原已登记对端仍获准入，远端设备仍为 `active` | 已修复（unreleased (dev)，#631） |
| KP-373 | 退组时没有在线对端，leave 记录发不出，远端设备仍为 `active` | 不修，按设计接受；规避：authority 执行 `org.remove`；核实 2026-12-14 |
| KP-374 | 本人退组的撤销遇 revision 冲突后，离开者在下一轮 sweep 之前新登记的设备不在原目标内，sweep 完成后仍为 `active` | 不修，按设计接受；规避：owner 对该成员执行 `org.remove`；核实 2026-12-14 |
| KP-375 | OrgFS 汇总日志测试过早恢复广播，显式拉取导入数偶发为零 | 已修复（unreleased (dev)，#790） |
| KP-380 | Python 会话 host `--port 0` 可能分到 Fetch 规范的 bad port（6665–6669、6697、10080 等），浏览器拒连，GUI 打不开 | 已修复（unreleased (dev)，#618） |
| KP-309 | Codex 交互成员终端被杀、成员代数变化后，旧载体零间隔重复 `inbox-watch` register（实测 36 s 约 3.8 万行）；随后 stop 报 `HARNESS_IO_FAILED`、start 报 `TERMINAL_STILL_FINISHING`，成员无法重启 | 已修复（v0.5.5.6，#518、#524） |
| KP-310 | codex-cli 0.171 一轮后在 native 根写 `session_index.jsonl` 与 `.lock`，不在允许清单，Codex 成员再次启动被拒 `AGENT_HOME_ACCESS_FAILED` | 已修复（v0.5.5.6，#516） |
| KP-311 | 成员 turn 回执按 id 形 agent URI 解析 hooks 配置路径时抛 `InvalidAgentNameError`，回执永不确认，`hooks.member_turn_retry` 持续刷屏（实测 6 分 23 秒 63,197 行） | 已修复（v0.5.5.6，#515） |
| KP-410 | routine 的 pac-journal 源每次对 PAC 库全部图（含已关闭）做完整快照，单次约 6 分钟，占满 4 个 routine effect worker，scheduled routine 被饿死 | 已修复（v0.5.5.6，#528） |
| KP-400 | Codex 载体有待处理投递时，未在测试的 2 秒窗口内开始回合 | 已过时（旧载体已删除，#511） |
| KP-420 | E2E-004 A8 在 gateway 重启后收到原生回复，history backfill 拒绝入站，未出现 `harness.request.accepted` | 已修复（v0.5.5.6，#529） |
| KP-421 | E2E-004 A12 错用 SDK 归一化正文摘要比对 Harness 文件正文，误拒符合契约的取件提示 | 已修复（v0.5.5.6，#537） |
| KP-422 | E2E-004 A16 的 outbound daemon 身份与 UID 收件地址不匹配，且失败证据曾复制整棵状态目录 | 已修复（v0.5.5.6，#538、#540） |
| KP-402 | `HarnessRuntimeActor.close_runtime` 在 `_close_lifecycle_in_actor` 超时（`terminalized=False`）时仍无条件关闭 `_persistence`，导致后续未提交回执被拒（`HARNESS_PERSISTENCE_OVERLOADED: Harness persistence admission is closed`）、回执卡在未完成且重试 `close_runtime` 持续返回 `False` | 已修复（v0.5.5.6，#533） |
| KP-403 | 无 saga journal 的孤儿未完成删除回执，在 daemon 重启时被 `_expire_previous_generation_lifecycle_state` 经 `rollback_harness_lifecycle` 回滚，已删除的 harness 行重新写回 `desired_state.harnesses` | 暂不修（2026-12-09，发版后与 U0c 设计对齐；设计意图 UNKNOWN）；核实 2026-12-14 |
| KP-423 | Windows 上原生壳 `home_dir()` 忽略 `USERPROFILE`/`HOME`，未显式设置 `MOBE_HOME` 时与 CLI 共享真实用户目录 `<真实 profile>\.mobe`，使隔离测试可能写入生产 home | 暂不修 / 待定（显式 `MOBE_HOME` 隔离仍是硬性规避；共享默认 home 不改变该风险，Windows 共享首次安装不在 macOS 本片验收范围）；核实 2026-12-14 |
| KP-424 | 默认启动下 `/docs` 返回 200 与应用外壳，AGENTS.md 写的是一律 404 | 不改产品，待对齐说明；核实 2026-12-14 |
| KP-425 | GUI mock 来源门禁的首次落地扫描器摘要未随 `.forgejo`→`.github` 改名更新 | 已修复（v0.5.5.6，#572） |
| KP-406 | `test_serving_encryption_key.py` 的跨进程持锁用例偶发超出 5.0 秒时间预算 | 已修复（测试，unreleased (dev)） |
| KP-401 | `test_close_settles_failed_removal_on_actor_not_calling_thread` 偶发红在 `:744` `read_harness` 仍为 `version=14`：0.2 s `close_runtime` 期限到时存储已写盘，actor 回合 2 尚未更新投影 | 已修复（v0.5.5.6，#582） |
| KP-404 | `test_sync_pull_birth_is_one_created_version_with_content` 偶发红在 `:90` `assert imported > 0`（实测 `0 > 0`）：owner 后台拉取先拉走 member 出生记录（探针实测 requester-ahead 与直接后台调度，读码另有 maintain/rerun） | 已修复（v0.5.5.6，#582） |
| KP-405 | `test_pi_headless_worker_fetch_path_is_not_rejected[asyncio]` 在 `message.send` 偶发 `SUBMIT_OUTCOME_UNKNOWN`（`commandAdmission=accepted`、`outcomeKnown=false`），teardown 报 `agents.sqlite3`、WAL、SHM 3 个 fd；2026-12-25 在很慢的虚拟机上，重启后发信也出现一次，信已送达 | 待核实 |
| KP-407 | `test_forwarding_sidecar_controller.py` 的 `test_derive_client_key_rejects_uncorrelated_v5_reply` 偶发在构造控制器时报 `forwarding sidecar response timed out`：0.1 秒期限同时用于等待假 sidecar 子进程启动 | 已修复（v0.5.5.7，#547） |
| KP-408 | `test_removed_member_not_a_supplier.py::test_a_removed_member_observation_does_not_decide_synced` 在三人组队准备阶段 `bob.fs.join` 偶发 `OrgFsError: no-holder-online` | 已修复（unreleased (dev)，#1853）；产品侧 UNKNOWN |
| KP-409 | `test_routine_actor_registry.py::test_effect_queue_full_replays_every_durable_alarm` 偶发 `assert 22 == 21`（满载回放多出重复告警） | 观察（待 routine 维护者评估）；核实 2026-12-14 |
| KP-411 | `test_orgfs_redial_fixture.py::test_deadline_during_term_grace_still_kills_and_reaps_the_owned_child` 在 teardown 偶发报 1 个管道 fd 泄漏 | 待核实 |
| KP-412 | `qq/test_submit.py::test_post_body_timeout_is_unknown` 偶发得到 `failed-retryable` 而非 `unknown` | 待核实 |
| KP-413 | `test_restart_keeps_intent.py::test_a_daemon_killed_between_the_stop_and_the_start_restores_the_agent` 复制状态目录时偶发 `shutil.Error`（`lifecycle-operations.sqlite3-wal` 已不存在） | 已修测试（#1834；改用 SQLite 备份该数据库） |
| KP-414 | 升级成功后结果的 `gui` 字段仍报退役 GUI 组件的 `GUI_UNAVAILABLE`（"mobe GUI is temporarily unavailable in this build"） | 已修复（#1454：删去该步骤与 `gui` 键，2026-12-20） |
| KP-415 | 升级与重启不重写已安装的 systemd 用户 unit，新版本的 unit 模板修复（如 #600 日志路径）对已装 unit 不生效 | 暂不修（0.5.6 只登记；规避：`mobe doctor --fix`）；核实 2026-12-14 |
| KP-426 | 脚本安装（install.sh/ps1 安装的 `file://` wheel）被当作本地安装源，`mobe daemon upgrade` 报 `UPGRADE_LOCAL_SOURCE`，普通用户无法升级 | 已修复（v0.5.5.7，#595） |
| KP-427 | 升级后的自动重启按 `top` 的 `openTurnStartedAtMs`/`pendingCount` 判空闲，交互式 Claude 成员的进行中回合不在其中 | 已知差异（0.5.6 不修；等待只覆盖 worker 回合与排队消息）；核实 2026-12-14 |
| KP-428 | 三个升级跑者的候选端使用脚本轨道，旧版 CLI 自身仍使用 Git | E2E-005 本地 Linux 通过，部署连续性和自动重启待实测（2026-12-16） |
| KP-429 | 没有 systemd 用户管理器或 launchd 的环境（容器、未启用 systemd 的 WSL）：脚本安装的定时升级装好新 wheel，但自动重启失败，daemon 仍运行旧版本 | 不修（2026-12-10：不新增无监管重启路径；手动停止再启动 daemon；真实 systemd 用户管理器的隔离测试通过；2026-12-11 正式版本间的真机验收待执行）；核实 2026-12-14 |
| KP-486 | 发给另一节点上已创建但未启动的 agent，消息一直留在发送端，`run-dual-instance-roundtrip.py` 因此失败 | 待修（由[对话文件设计](../design/conversation-files-2026-12-24.md)的 C4 解决）；登记 2026-12-22 |
| KP-506 | 复制的 home 同时改写同一个 Agent 的 cell 文档时，文档可能损坏，不会自动恢复 | 不修（不支持复制正在使用的 home；S5 之后不再出现），2026-12-25 |
| KP-507 | 跨账号群聊里，成员能读到群主发的小结，动态列表里却没有这条小结 | 修复中（#3462），2027-01-02 |

## KP-001 tailscale.com derphttp 经 HTTP 代理时被拒区域慢失败

- 决定：云电脑已实测未触发；建议不 fork，待负责人确认；核实 2026-12-14
- 核实依据：#2322 拆分了代理节点并限制消费侧等待，未修改上游。见 `sidecar/mobe-tailcat/internal/outbound/client.go:8-17` 和 `sidecar/mobe-tailcat/go.mod:10`。原云电脑观察未触发慢失败，本次未重测。

- 现象：sidecar（`sidecar/mobe-tailcat`）经 HTTP 代理连接 DERP 中继时，代理对某个区域返回非 200 的 CONNECT，`tailscale.com/derp/derphttp` 不会立即失败，而是等满单节点超时（约 5 秒），也不向上层报告“所有区域都被拒”。代理挂住某个节点时，要等到超时。
- 影响：只出现在必须经 HTTP 代理出网、且代理拒绝或挂住部分区域的环境（例如云电脑）。可用区域靠前时只是变慢；被拒区域多或首节点挂住时，单次交换可能超过 30 秒预算，报 `AUTHORITY_UNREACHABLE`。无预算分配的原始基线上，“首节点挂住”和“第 4 个区域才可用”两个用例在 30 秒失败；2026-10-31 真实环境出现过一次 52 秒失败。直连环境不受影响。
- 规避：我方代码内的改进（不依赖 fork）已落在分支 `fix/tailcat-sidecar-http-proxy-nofork`：每个交换的区域预算分配、10 分钟有效的可用区域提示、控制帧换行完整性检查。沙箱 8×20 实测 139/160（`docs/evidence/tailcat-http-proxy-nofork-2026-10-31.md`）：第 4 区域才可用从基线失败变为 20/20（16–26s），提示使后续交换不再重试被拒区域，耗时降到 0.07–10.5 秒（实现方实测；独立复核测得第 2 次 0.08–7.1 秒、均值 2.0 秒，第 3 次 1.1–7.1 秒、均值 1.9 秒），不是亚秒级；残余边界：被拒区域每个仍耗约 5 秒，首节点挂住时健康节点不可达（mixed-node-hung 0/20），预算余量偶发低于 5 秒（实现方 1/20、3.51s；独立复核 2/20、3.80s 与 3.76s）。
- 原决定：待测。Allen 2026-10-31 定，先不修改 tailscale.com 基础库，用 nofork 分支在云电脑上实测后再决定是否 fork；若实测出现“首节点挂住”型失败即触发激活候选补丁。候选补丁（每节点代理拨号超时、非 200 CONNECT 立即失败、区域耗尽类型化通知）及其验证保留在 `fix/tailcat-sidecar-http-proxy`@ebb675788，证据 `docs/evidence/tailcat-http-proxy-round3-2026-10-31.md`（该分支依赖临时 fork，不能直接合入）。
- 云电脑实测（2026-11-03，cloud-claude，分支 `hotfix/tailcat-http-proxy-nofork`，证据 `docs/evidence/tailcat-http-proxy-nofork-cloud-2026-11-03.md`）：基线 0.5.5.3.3 的 daemon 剔除 sidecar 的代理变量，sidecar 直连 DERP IP，被沙箱透明拦截后循环重连，`org join` 报 `AUTHORITY_UNREACHABLE`；nofork 构建下 sidecar 全部经代理 CONNECT（0 次直连），邀请兑换成功（`org.join.reconcile ok`，开始后约 3.5 秒），对端 agent 的状态查询能到达本节点；代理无任何 CONNECT 拒绝或挂住记录，**未出现“首节点挂住”型失败，不触发候选补丁**。`org join` 仍在 OrgFS 段失败（`join-orgfs` 超时，随后 `orgfs.sync.failed: no-holder-online`，supplier 为 hq），发生在成员关系成功之后，不属于本条，原因待查。
- 首节点挂住（2026-11-03，#2322 评审阻断项）：消费侧修复，多节点区域里走代理的节点各自成为一个候选、各自分预算，直连节点保持原整区候选（复审要求未设代理时行为不变）；`TestReviewProxyFallback/mixed-node-hung` 由失败变为通过（兑换约 26 秒），仍不 fork tailscale.com。
- 负责人：R&D 负责人（emergent-org-structure-refactor）。

## KP-002 Codex 交互 app-server 返回无终止结果

- 决定：待查；核实 2026-12-14
- 核实依据：`src/mobe/core/runtime/harness/streaming/process.py:972` 仍处理无终止结果的流，Codex 交互载体仍使用该路径（`src/mobe/core/edge/adapters/harness/codex/carrier.py:350`）。具体中断原因仍待采集。

- 现象：Codex interactive 载体记录 `worker.carrier.error` / warn，错误为 `Codex interactive app-server response ended without a terminal result`，状态为 `FINAL_OBSERVED`（对账后）或 `TURN_STARTED`（待对账）。
- 影响：devusr-dev 的 codex-daemon-request 在 24 小时内出现 33 次（2026-10-31 报告方只读统计）。对应 turn 的结果交付可能需要对账或重试。
- 规避：无；载体会对账。
- 原决定：待查。与“已结算批次重放”修复（`fix/codex-carrier-settled-replay`）分开处理，已登记 OrgFS 工作项（group-internal）。
- 负责人：R&D 负责人。

## KP-003 dev 全仓 ruff 存量问题

- 决定：待核实
- 核实依据：本次在审计基线上执行 `uv run --locked --no-sync ruff check .` 通过。需比对原 56 个文件在历次发布中的告警清单，才能定位最后一组 F811、F821 消失的提交和首版。

- 现象：在 dev 上运行 `ruff check .`，报 508 条（56 个文件）：497 条 F811（测试中重复定义 fixture），11 条 F821（`src/mobe/cli/commands/routine/commands.py`，`spec` 未定义）。
- 影响：不影响产品运行。F821 是误报：外层函数只做了 `spec: RoutineSpec` 的类型声明，内层 `operation` 通过 `nonlocal` 赋值，`render` 在赋值之后才执行。
- 规避：交付时对改动文件运行 ruff；全仓 ruff 的存量问题不算本次回归。
- 原决定：不阻塞，在 0.5.5.4 清理（F811 合并重复 fixture；F821 改写法，消除误报）。
- 负责人：R&D 负责人。

## KP-004 daemon 批次占用在“插入运行中 turn”后不释放

- 决定：已修复（v0.5.5.3，归档 #2228）
- 核实依据：归档 PR #2228 在插入被接受时释放批次占用，并清理重启或已消费的占用（`1e6e8d2ef4`）。

- 现象：agent 正在跑 turn 时，又有新消息到达；daemon 的“插入运行中 turn”（steer）被接受后，被插入的消息不会单独产生结果，而 daemon 按 agent 记在内存里的批次占用只在收到结果或投递被拒时才释放。结果该 agent 再也收不到任何投递，`agent top` 显示 backlog，重启 worker 无效。
- 影响：2026-10-31 e2e-verifier 从 06:10Z 起停摆约 7 小时，29 条消息积压。
- 规避：重启 daemon（占用只在内存中，没有 CLI 可以清除）。
- 原决定：已修复，#2228 合入 release/v0.5.5.3（含后台投递超限无法溢出的第二个故障）：插入成功时释放占用；worker 重启时清掉该 agent 的占用；对应消息已消费的占用自动丢弃；在 `agent top` 中显示占用。
- 负责人：R&D 负责人。

## KP-005 launchd 管理的安装上 `mobe daemon restart` 产生游离 daemon

- 决定：待核实
- 核实依据：`src/mobe/cli/commands/daemon/service.py:366-382` 对已加载但缺文件的单元拒绝重启。`tests/daemon/application/composition/service/test_service_supervision.py:399` 覆盖异名包装脚本，但识别逻辑早于这次报告。需用原单元形态在隔离的 launchd 环境核对重启前后的进程归属。

- 现象：生产 daemon 由 launchd unit `com.hyprial.daemon` 管理时，执行 `mobe daemon restart`，新 daemon 由 CLI 直接拉起（父进程为 1，`supervision: unsupervised`），不在 launchd unit 下。之后 `launchctl bootout` 停不掉它，launchd 再拉起的 daemon 拿不到 socket。
- 影响：2026-10-31 15:00Z 的升级第一次因此自动回滚（新版本没接管，zenoh 判据超时）；系统中短暂同时存在两个 daemon 进程。
- 规避：launchd 管理的安装上，不用 `mobe daemon restart`。需要重启时用 `launchctl kickstart -k gui/<uid>/com.hyprial.daemon`；已经产生游离 daemon 时，先 `mobe daemon stop`（停掉持有 socket 的那个），让 launchd 的 daemon 接管，再做后续操作。
- 原决定：待修，归入 #2185（升级/重启只经 launchd/systemd）一线，在 slice 4B 的 CLI 路径中处理。
- 负责人：R&D 负责人。

## KP-006 import ratchet 在 Python < 3.10 下打印 FAIL 但不阻断

- 决定：待修；核实 2026-12-14
- 核实依据：`scripts/ci/check_import_ratchet.py:749-752,873` 现会把解析失败计入退出码，`scripts/ci/check_pr_hygiene.py:377-381` 据此阻断。原决定要求的低版本解释器前置诊断仍缺失。

- 现象：用系统 `python3`（macOS 自带 3.9.6）手动运行 `scripts/ci/check_pr_hygiene.py ... merge-tree` 时，import ratchet 解析到用了 `match` 语句的源码（例如 `actor.py:243`）就报 `unreadable-backend-source`，输出 `FAIL import ratchet`，但整个命令的结果仍是 `status=green`。用 3.12 及以上运行时正常。
- 影响：本地手动复跑门禁时，结论可能被误读；一个“总是 FAIL 又从不阻断”的检查，会让人习惯性忽略 FAIL。CI 用 uv 管理的 3.12，不受影响。
- 规避：一律用 `uv run --no-project --python 3.12 python scripts/ci/check_pr_hygiene.py ...`，不要用裸 `python3`（AGENTS.md 也禁止裸跑）。
- 原决定：待修。ratchet 遇到读不了的源码时应 fail-closed；解释器低于 3.10 时直接拒绝运行，并自报环境（例如 `requires python>=3.10, got 3.9.6`），不能报 `invalid syntax`，否则会被读成代码坏了。
- 负责人：R&D 负责人。依据：hq-adjutant 2026-11-01 在 #2231@7cd60fc2e 上的复跑读数。

## KP-007 session_persistence_overload 的 fd 卫生门在并发下偶发误报

- 决定：已修复（v0.5.5.3，归档 #2233）
- 核实依据：报告前以 `fstat` 复核候选描述符，过滤已经关闭的项（`242fa2861f`）。

- 现象：全量分片（`-n 2 --dist=loadfile`）里，`tests/daemon/sessions/actors/test_session_persistence_overload.py::test_deferred_completion_survives_generation_and_cannot_restore_old_route` 的 teardown 偶发报 `AssertionError: test leaked N file descriptor(s): fd=… (unresolvable)`（N=1–3，fd 号每次不同），两个参数化在同一秒内先后报；同 head 重跑或单跑该文件均绿。已记录两次：2026-10-16（`docs/notes/resident-pi-provider-credentials-rework2-2026-10-16.md`，“并发干扰，不计作产品失败”）与 2026-11-01 release/v0.5.5.3 shard 2（run 33456，job 105293，4418 passed，仅此 2 个 ERROR；同分支前一跑 33451 shard 2 全绿）。
- 影响：只影响 CI 分片的稳定性；泄漏计数器把“列出与归因之间已关闭的短命 fd”计为 unresolvable 泄漏，过载测试（真实 daemon + socket 池）放大了窗口。不指向产品 fd 泄漏（两次均 unresolvable，且同 head 重跑即绿）。
- 规避：分片红时先看是否为本条（overload 测试 + unresolvable + 同 head 重跑绿）；重跑该分片/重新触发同 head 全量即可。
- 原决定：已修复。根因是 fd 卫生门的报告窗口：候选 fd 在快照后、报告前自行关闭（异步 teardown 收尾），被计为泄漏且无法归因。`tests/conftest.py` 现在在报告期用 fstat 复核，仍打开的才算泄漏，已消失的从计数剔除（消息尾注明数量）；真实泄漏（仍打开）照旧红。若再现可归因（非 unresolvable）泄漏，按真实泄漏处理，不适用本条。
- 负责人：R&D 负责人。依据：run 42756 shard 2 同测试全绿；docs-only diff（`95333f15e6` → `732096c109`）前后一红一绿，`6b5d4b085d` 再次同签名。

## KP-008 registry 派发的方法在网络门的 IPC root 之外

- 决定：待修（0.5.5.4，网络门支持声明 handler root）；核实 2026-12-14
- 核实依据：`scripts/ci/check_network_reachability.py:41-69,554-558` 只显式补列部分注册处理器，消息发送、查询和 teleport 路径仍需人工审查。

- 现象：`message.send.lookup` 和 `message.send` 走 `METHOD_REGISTRY.invoke`，网络门（`scripts/ci/check_network_reachability.py`）只从 `router.handle` 函数体解析调用边，看不到注册 handler 的子树。移除旧 send 分支后，旧 root 的八条静态可达指纹不再出现，其中一条是 Discord heartbeat 的同名保守别名。
- 影响：lookup 当前只读本地 SQLite；send 仍可能触发网络发送。旧 root 指纹消失不表示 send 无网络效应，而是扫描器的注册派发盲区。
- 追加一例（2026-12-07，网络门按类型注解解析接收者）：`teleport.run` 的 handler 按设计经 `TeleportLink._ask` 向目标节点发 query。网络门此前只靠 staging handler `_serve` 里 `receiver.abort` 的同名匹配看见这条路径；`receiver` 注解为 `StagingReceiver`，其 `abort` 只删本地暂存，改为按注解解析后两条基线指纹（`b64ffa15…`、`e71eecdb…`）失效并删除。`teleport.run` 的真实网络路径因同一注册派发盲区对静态网关不可见；修改其网络效应时须人工审查。
- 规避：测试分别钉住真实 registry 中 send 和 lookup 的 handler，以及 handler 到各自 `submit_message` / `lookup_sent_message` 的调用边；另实测 Discord heartbeat 到其 transport 的发送。修改 send 或 lookup 子树的网络效应时须人工审查。
- 原决定：待修。网络门需把声明的 handler 也作为 root（或采用等价规则），届时恢复 root 级可见性断言。
- 负责人：R&D 负责人（emergent-org-structure-refactor）。

## KP-009 heartbeat CPU 覆盖率测试在 native actor 后端下偏低

- 决定：已修复（v0.5.5.5，#117）
- 核实依据：#117 调整原生执行器唤醒路径，按需发送完成事件，保留覆盖率门槛（`575850539d`）。

- 现象：`tests/daemon/ipc/cost/test_ipc_cost_counters.py::test_four_sides_cover_a_pure_heartbeat_load` 在默认 `native` 后端下将三个同步 actor dispatch 的固定 Rust 引擎开销计入进程 CPU 分母，但这些线程没有对应的 Python coverage span。Phase 1 的 native 基线在 macOS 单跑的 B 窗口为 `0.6492 / 0.6528 / 0.6737 / 0.7088`（min / p10 / median / max），10 次有 8 次低于 `0.70`，残余 CPU 为 `0.1487 ms/beat`（median）。Linux `taskset -c 0-3` 的 B 窗口在 daemon `-n 4` 争用下为 `0.7039 / 0.7050 / 0.7111 / 0.7165`，最低 `0.7039`，残余为 `0.1826 ms/beat`（median）。主要残差来自每次 `tell` 经 Tokio Ractor `PumpActor` 与 `oneshot` 双跳，以及每条成功命令无条件构造并发送 `command_completed` 事件。
- 影响：native actor 后端的稳态 heartbeat 覆盖率在本机与共享 4-vCPU 争用条件下可能低于既有 `>= 0.70` 契约，造成真实测试失败。Phase 1 对照的 `reference-abi` macOS B 窗口中位数为 `0.8333`，Linux `-n 4` 中位数为 `0.8517`，说明差异来自 native 引擎路径，而不是 coverage 字段计算。未计费的 `ps` fixture 调用本身只贡献约 `0.0007 ms/beat`，不是根因。
- 修复：方向 A 已完成。每代 executor 现在通过 cell generation wake signal 直接接收 mailbox 唤醒，Ractor 继续负责低频停止、失败与监督重启结果。`command_completed` 仅在存在 per-actor `spec_sink`、自定义 engine sink 或启用 `mobe.actor_runtime` INFO 日志时跨 PyO3 构造与发送。成本测试改用 `app._ipc_stats_snapshot()` 排除未计费 `ps`，并按 `ipc_stats.py:83,91` 使用契约定义的 `coverageCpuMs`。`0.70` 阈值与测量契约保持不变。
- 验证：方向 A 后 macOS native N=20 的 A/B 窗口分别为 `0.8365 / 0.8467 / 0.8532 / 0.8633` and `0.8480 / 0.8495 / 0.8534 / 0.8634`; 两者均为 `0/20` 低于 `0.70`。B 窗口残余为 `0.0415 / 0.0453 / 0.0481 / 0.0508 ms/beat`（min / p10 / median / max）。Linux powerstation fresh post-fix N=30 B 窗口为：alone `0.8284 / 0.8301 / 0.8328 / 0.8363`，daemon `-n 4` contention `0.8139 / 0.8163 / 0.8221 / 0.8419`，six CPU burners `0.8134 / 0.8155 / 0.8266 / 0.8363`，均为 `0/30` 低于 `0.70`；对应残余分别为 `0.0768 / 0.0777 / 0.0820 / 0.0880`、`0.0746 / 0.0822 / 0.0929 / 0.0998`、`0.0777 / 0.0808 / 0.0842 / 0.0942 ms/beat`。这些数字来自本轮 fresh post-fix JSONL probe，执行于 code-identical predecessor `48c0f56c1c`，最终交付即本条所属提交。此前保留的 JSONL 与旧 fixer report 中的 `0.8323–0.8426` 表来自不同验证状态，不能互相替代。Rust tests、native engine behavior、actor runtime 与 preservation 焦点套件分别完成验证，未将环境失败或未测项记为通过。
- 原决定：已修复，保留 `>= 0.70` 契约，继续以 native 后端和真实争用条件验收。
- 负责人：R&D 负责人。依据：KP-009 Phase 1 profiling report、保留的 Linux probe JSONL 与本轮 macOS probe。

## KP-010 shutdown 遥测测试断言的错误次序在本机偶发颠倒

- 决定：不修（时序竞争，基线同分布）；核实 2026-12-14
- 核实依据：`tests/daemon/application/transport/resilience/shutdown/test_shutdown.py:206-253` 仍以短超时和定时释放控制错误顺序。负载下若工作线程先退出，清理异常仍可能先出现。

- 现象：`tests/daemon/application/transport/resilience/shutdown/test_shutdown.py::test_close_finishes_all_teardown_after_active_ipc_worker_times_out` 期望 `_close()` 抛出的首错误是「IPC client workers did not stop」（client worker 超时先登记），但本机偶发改为先抛 adapter cleanup sentinel（2026-11-03 实测：单跑循环 10 次第 4 次红；在仅含前置 commit 的基线树同样复现，与 agent-git-identity 改动无关）。两个 teardown 错误的登记/浮出次序依赖线程调度时序。
- 影响：只影响本机手动复跑的偶发单红；断言的两个错误都会发生，只是次序不定。CI 未观测到变红。
- 规避：重跑或以 CI 为准；不改断言。
- 原决定：不修。错误聚合顺序的确定性化属于 shutdown 模块自身的改进，不属于本批；若 CI 出现同型失败再升级。
- 负责人：R&D 负责人。依据：agent-git-identity 分支验证记录（2026-11-03）。

## KP-011 shutdown loud-fail 测试本机偶发不抛错

- 决定：不修（时序竞争，基线同分布）；核实 2026-12-14
- 核实依据：`tests/daemon/application/transport/resilience/shutdown/test_shutdown.py:415-446` 仍用 0.05 秒关闭窗口与 2 秒释放等待，断言取决于线程退出时序。

- 现象：`tests/daemon/application/transport/resilience/shutdown/test_shutdown.py::test_shutdown_fails_loud_when_active_handle_exceeds_bound` 期望 `_close_ipc_clients()` 在被阻塞的 active IPC client worker 超过 0.05s 宽限后抛 `RuntimeError("IPC client workers did not stop")`，本机偶发 `DID NOT RAISE`（review 聚焦套件 2026-11-03 报 1 红；2026-11-04 修复头单跑 16 次 4 红、基线 `f98c63e248` 单跑 10 次 2 红，分布重叠）。被阻塞 worker 的释放与 `_IPC_CLIENT_SHUTDOWN_TIMEOUT=0.05` 窗口、join 时序竞争。
- 影响：只影响本机手动复跑的偶发单红；agent-git-identity 修复分支与基线同分布，非该改动引入。CI 未观测到变红。
- 规避：重跑或以 CI 为准；不改断言。
- 原决定：不修（同 KP-010 的时序竞争结论）；0.05s/2s 测试窗口的确定性化属 shutdown/ipc 模块自身改进，不属本批。基线对照数字见 `docs/notes/agent-git-identity-fixround1-redfirst-2026-11-04.md`。
- 负责人：R&D 负责人。依据：review GI 证据登记（18066078db）+ fix round 1 复跑对照（2026-11-04）。

## KP-015 受限执行环境中的 hosted readiness spawn-error 测试

- 决定：待测（本轮不修）；核实 2026-12-14
- 核实依据：`contract/e2e/run-hosted-registry.py:668` 仍使用 `preexec_fn=lambda: os.nice(10)`，而 `tests/integration/hosted/readiness/test_hosted_readiness_timing.py:232-240`（`test_spawn_error_is_recorded_and_reraised`）仍未像相邻用例（第 245 行）那样屏蔽 `runner.os.nice`，在禁止 `nice`/`preexec_fn` 的受限执行环境中仍会在 preexec 阶段抛出 `SubprocessError` 而非预期的 `OSError`。

- 现象：`tests/integration/hosted/readiness/test_hosted_readiness_timing.py::test_spawn_error_is_recorded_and_reraised` 期望缺失解释器抛出 `OSError`，但本机 macOS 受限执行环境先抛出 `subprocess.SubprocessError: Exception occurred in preexec_fn.`；启动器的 preexec 是 `lambda: os.nice(10)`。冻结基线 `4ffe3b789887ab46c66276be8385d501f75661d0` 的独立工作树与本轮候选均复现同一异常，涉及文件没有修改。
- 影响：本轮相邻 readiness 套件结果为 1 failed / 153 passed，不能报整套 PASS；尚未验证普通宿主或 Linux CI 是否复现，不据此推断产品启动失败。
- 规避：在允许该 preexec 操作的执行环境复验；当前只单列此失败与独立通过的焦点测试，不跳过、不放宽异常断言。
- 原决定：待测，本轮不修。当前任务仅修复 loopback 的就绪预算；preexec 失败是否由沙箱限制导致仍未脱离受限环境验证。
- 依据：[就绪预算实现证据](../notes/e2e-headless-ready-budget-2026-11-05/report.md)，包含候选与冻结基线的复现命令、异常与结果。
- 负责人：mobe-cli-developer（本轮派单方，后续环境复验）。

## KP-016 Claude headless connector 的 pid 缺值

- 决定：待修（独立缺陷，本轮不修）；核实 2026-12-14
- 核实依据：`src/mobe/core/runtime/harness/streaming/process.py:215-251,493` 在 `ClaudeAgentSdkProcess` 启动等待 `sdk-ready` 期间（`self._client` 尚未在 493 行赋值），`running` 返回 `True`（220-224 行）而 `pid` 未查询 `self._connecting_client` 直接返回 `None`（247-250 行）。`contract/e2e/run-real-harness-loopback.py:11,143-163` 仍要求 `running=true` 且 `isinstance(pid, int)` 并保留 `BUDGET_BASIS=UNMEASURED` 记录，缺陷仍在。

- 现象：冻结基线 `4ffe3b789887ab46c66276be8385d501f75661d0` 上，真实 Claude headless 在全新隔离 daemon/home 和本地合成 provider 下启动后，IPC 的 connector 为 `running:true, pid:null`，对应 agent 为 online。2026-11-05 09:11:45.569 UTC 发起启动，约 216 秒后的状态仍如此；worker 日志报告子进程 started 与 sdk-ready waiting，但没有 SDK ready 记录。
- 影响：`run-real-harness-loopback.py::_wait_headless_ready` 要求 running connector 具有 int pid，因此这一状态无法通过 ready 判定。其他依赖该 pid 的观测也缺少依据。它是状态字段缺值的独立问题，不能用加长预算或去掉断言来宣布修复。
- 规避：保留严格谓词并报告就绪测量 UNMEASURED；尚无已验证的运行规避。不推断所有机器或所有 harness 都复现。
- 原决定：待修，独立于本轮 E2E 就绪预算修复；由派单方消息 `4a7861e6-9105-530c-8437-85196d573508` 分配 KP-016，禁止本轮顺手修复或放宽 ready 断言。
- 依据：[就绪预算实现证据](../notes/e2e-headless-ready-budget-2026-11-05/report.md)，冻结基线隔离采样与实际 IPC 字段记录。
- 负责人：mobe-cli-developer（已接收并分配独立缺陷编号）。

## KP-017 合成 Anthropic 消息缺少 model

- 决定：已修复（v0.5.5.5，归档 #2575）
- 核实依据：归档 PR #2575 补齐合成 Anthropic 流的开头消息字段，见 `contract/e2e/_fake_provider.py:467-484`（`3c670fee79`）。

- 现象：`contract/e2e/_fake_provider.py:438` 的 `_anthropic_chunks` 发送不含 `model` 的 `message_start.message`。在本轮自建临时 HOME、固定 `claude-agent-sdk==0.2.125`、其内置 Claude Code 2.1.217 和 loopback provider 下，SDK ready 后的首轮 query 报 `MessageParseError("Missing required field in assistant message: 'model'")`；worker 返回 `isError:true` 并以 1 退出。
- 影响：消费该合成 Anthropic 流的真实 Claude 路径无法以此证明 turn 或会话连续性；这不是生产 provider 故障的证据。完整 loopback runner 本轮未执行，不能据此宣称其所有场景均失败。
- 规避：本轮独立会话探针使用自有 loopback provider 补足 `model`、`usage` 和终止帧，保留真实 SDK、CLI 与原生 transcript；该探针验证通过，不替代完整 E2E-006。
- 原决定：待修。本轮仅实现 Claude 原生会话的持久化与严格恢复，不修改共享 provider fixture 或放宽解析断言。
- 依据：[本轮实现与验证报告](../notes/claude-session-resume-2026-11-05/report.md)，保留原始失败、诊断、独立探针源码与成功输出。
- 负责人：mobe-cli-developer（本轮派单方，后续 fixture 修复协调）。

## KP-018 受限 macOS 全量验证的基线失败与超时

- 决定：待测（本轮不修，整套不得判 PASS）；核实 2026-12-14
- 核实依据：`tests/daemon/onboarding/first_login/first_login_support.py:192` 直接枚举 Linux 文件描述符目录。缺少该目录的 macOS 环境仍有前置条件差异，其余超时未复跑。

- 2026-12-04，RD02（PR #159） 与前置基线 `57d0ce0f` 在 macOS 隔离目录分别运行 `uv run pytest tests/daemon/onboarding/first_login/test_first_login_wait.py`，结果均为 10 passed、3 failed。三项均在夹具 `leftovers()` 枚举 `/proc/self/fd` 时收到 `FileNotFoundError`。macOS 的这三项保留 FAIL，首次登录的文件描述符验收交给具备 procfs 的 Linux 环境。RD02 执行者负责关联该提交的 CI 结果。
- 同一轮在两侧复跑，`tests/tooling/ci/acquisition/test_ci_ensure_uv.py` 各 1 passed、6 failed，`tests/tooling/ci/uv_resilience/test_download_retries.py::test_uv_archive_download_is_retried_and_the_digest_check_is_not` 均为 FAIL。这些缓存、重试和摘要断言使用 Linux 归档，安装脚本在 Darwin 按平台拒绝该缓存路径。对应验收交给 Linux CI。
- 现象：在冻结基线 `89de5d013fbcd28e0521ff25dd7589c5ae36703f` 与 Claude resume 候选上回放同一 78 个失败/错误 ID，基线 41 failed / 37 passed / 1 teardown error；修正本轮九项新增失败后的候选为 42 failed / 36 passed / 1 teardown error。额外的 Lark authorization cleanup 用例单独重复后两侧均报 `authorization worker cleanup is unconfirmed`。
- 影响：候选完整运行在收集 18500 项后按时限中断，留下部分 66 failed / 18315 passed / 39 skipped / 7 xfailed / 2 xpassed / 14 errors；不是完整全量结论。共同失败还包含 Codex 子进程提前退出、ps 与 /var/tmp 权限拒绝、hosted preexec 失败、CLI org remove --device 快照漂移、membership removal 的 IPC 字符串常量、CI/build context 清单等。会话注册超时的顺序/负载原因未定。
- 规避：只在自建 home、短 pytest 根和 loopback NO_PROXY 中回放；保留原始失败与每项 skipped/error。需要允许对应本机操作的执行环境继续验证；沙箱外复测未获批准，不跳过、不放松断言来宣告通过。
- 原决定：待测。本轮只修复 Claude native session 持久化/恢复及其引入的两类测试问题；不将共同基线失败统称环境问题，不顺手修 unrelated 功能。最终代码的完整全量仍为 NOT_RUN。
- 依据：[Claude resume 完整报告](../notes/claude-session-resume-2026-11-05/report.md) 与其中的基线回放、逐项 JUnit 投影和未报告范围。
- 负责人：mobe-cli-developer（本轮派单方，后续全量验证与问题拆分协调）。

## KP-019 隔离全量 pytest 关闭收尾异常

- 决定：待核实
- 核实依据：原报告缺少关闭阶段的完整日志。需在隔离环境按原并发方式采集各 worker 的关闭堆栈与退出顺序，区分慢清理和资源未释放。

> 编号说明：交付报告（`docs/notes/harness-args-start-2026-11-05/`，哈希已冻结）中记为 KP-018；合入 0.5.5.3.4 时与已有 KP-018 撞号，改为 KP-019。

- 现象：本单在独立 HOME/TMPDIR、去除 worker 身份与代理变量的环境运行固定源码 `f6b9dd357c49ed8cb1ec73f525803d4f6842caea` 的全量 `tests/ -n 4`，进度到 99% 后仍长时间收尾，并出现 teardown E；测试目录内日志停在 daemon 关闭资源阶段。此前受继承环境污染的全量失败栈还包含 `daemon log writer did not drain`。本单没有把两者断言为同一根因。
- 影响：该次全量执行不能给出完整 gate 结论；不建立生产 daemon 故障或 stored harness_args 新回归的结论。
- 规避：暂无验证过的全量规避。独立运行同名 ACL 入口用例在冻结基线与候选源码上各通过一次，不能以单例绿替代全量，也不能宣称全仓基线等价。
- 原决定：待测；本单只修参数持久意图与启动快照，不修改日志关闭逻辑，不延长断言预算或增加 skip。源码随后因 CLI import ratchet 修正而更新，该全量被停止并报告 INCOMPLETE。
- 依据：[参数启动报告](../notes/harness-args-start-2026-11-05/report-v2.md)，其中保留执行环境、独立对照与中断事实；具体根因 UNKNOWN。
- 负责人：mobe-cli-developer（交付协调者，后续独立排查）。

## KP-020 单独收集 OrgFS HTTP CLI 检查测试时根命令未注册

- 决定：已修复（v0.5.5.5，#74）
- 核实依据：`4e2ac2f01b` 修正 HTTP CLI 测试入口，#74 补齐 purge 测试的入口装配。本次分别单跑 `test_fs_web_check_cli` 和 `test_fs_purge_requires_yes_in_json_mode`，两项均通过（`fe5d195e83`）。

- 现象：`uv run pytest tests/daemon/orgfs/server/http/request_contracts/test_request_contracts.py::test_fs_web_check_cli` 报 `RuntimeError: Could not get a command for this Typer instance`；全 OrgFS 目录收集同样失败。测试直接把 `shell.impl.cli.commands.common.root.app` 交给 `CliRunner`；入口注册差异是待确认的原因，不将其推断为产品 CLI 故障。
- 影响：本机 Python 3.14.2 / Typer 0.27.2 的独立焦点门；未修改 dev `db184708b45ad90efa9b557314f87e1c2d099fca` 和 journal validity 候选均复现同一异常。真实入口的隔离 CLI 契约 14/14 通过；本条不能推出全量套件必然失败或通过。
- 规避：报告该独立门 FAIL 并保留基线对照；使用正式 CLI 入口的契约结果单独列出，不用其冒充该测试通过。
- 原决定：待修，独立于 `hotfix/orgfs-validity-from-journal-v2`；不为此改动产品命令注册或放宽断言。
- 补充案例（2026-11-14）：`tests/shell/cli/orgfs/test_space_purge_cli.py` 单独收集时三项同样因未装配 Typer 根入口失败；固定父 `837eaad9d` 与候选 `7484087aa` 均复现。与会装配真实 CLI 入口的 `test_cli_read.py` 合并收集为 16 PASS。此项为同类测试入口问题，不证明产品 purge 功能通过；产品无效输入 JSON 输出缺陷另见 KP-062。
- 依据：`docs/notes/orgfs-validity-from-journal-v2-2026-11-05.md`；候选全 OrgFS 读数 `1 failed, 763 passed, 3 xfailed`，基线单测 `1 failed`，显式 loopback NO_PROXY 下仍复现。
- 负责人：R&D 负责人（CLI 测试维护）。


## KP-021 post-install profile 调用差异：CI 风险未验

- 决定：已过时（升级告警入口已删除，归档 #2989）
- 核实依据：归档 PR #2989 删除原升级失败告警及 `record_alert_outcome`，原调用次数断言失去对象（`1f88d34b15`）。

- 现象：精确断言 `tests/shell/cli/installation/restart/post_install/test_post_install_fence.py::test_every_profiled_function_rejects_a_new_lazy_import_under_m2[mobe.core.app.autoupdate.alert:record_alert_outcome-child-exited]` 在候选默认调用两次出现原有 90 秒 `subprocess.TimeoutExpired`；未改 dev 自有环境单跑 1 passed/3.78s，base 源码配 candidate 项目环境 1 passed/4.04s，candidate 源码配 base 项目环境 1 passed/4.18s。两环境包名/版本集合无差分。
- 影响与边界：候选自有环境显式 `PYTHONPATH=.../dev-tree/src` 得 1 passed/3.60s；经 CI 同一 `pytest_subprocess_environment`、无 PYTHONPATH 的本机调用也得 1 passed/3.76s。因此未设 PYTHONPATH 不是充分触发条件，根因仍 UNKNOWN；不能归为已证既有红或已证本 PR 回归。真实 Linux/Python 3.12 CI 未验，本机为 macOS/Python 3.14.2。
- 规避：保持 CI 风险未验，不把本地通过、单跑通过或字节一致当放行证据。生产调用环境未读取、结论 UNKNOWN。
- 原决定：独立待立项；不在 journal validity hotfix 中改产品、断言或测试阈值。CI 恢复后的第一道门是在 PR 最终 head、真实 Linux/Python 3.12、shard 同一安全环境和 python -m pytest 形态下先跑此精确断言。合并前须取得该真实 CI 读数，或由合并权人显式接受风险；不预测其必然失败。
- 依据：`docs/notes/orgfs-validity-from-journal-v2-2026-11-05.md`；独立本地证据仓库 `/private/tmp/pac-orgfs-validity/verification-evidence` 的 profile 观察与实际命令回执。实际 CI action 401 阻断来自调度方报告，不冒充本机读取过关联 job 日志。
- 负责人：R&D 负责人（升级/profile 与 CI 验证线，待立项指派）。

## KP-022 完整测试组合中的无上界子进程等待

- 决定：独立待立项；组合根因未定位；核实 2026-12-14
- 核实依据：`tests/tooling/contracts/test_contract_python_resolver.py:900-913`（`test_key_mutations_are_killed`）的外层 `subprocess.run` 仍未设置 `timeout` 参数，子 pytest 驻留时的无上界等待触发条件仍在。

- 现象：`tests/tooling/contracts/test_contract_python_resolver.py::test_key_mutations_are_killed[regular-file-fence]` 的外层 `subprocess.run`（887–899 行）没有 timeout，等候复制目录内的子 pytest。默认全量的 case 目录建立于 2026-11-04 18:31:13 UTC；子进程 PID 30622 的原生出生时刻为 18:31:15.886187 UTC，后续仍驻留其 mutant 目录。进程链为 uv 9808 → pytest controller 10272 → worker 11801 → 子 pytest 30622，证据包含 PPID 与 cwd 快照。
- 影响：完整 tests/ 调用可能长期无法获得终态与完整计数；三种调用必须分列，不能相加为通过率。无 timeout 的代码在未改 dev 已存在，但这不证明组合阻塞与本 PR 无交互。
- 对照：同一精确 case 经 CI 同一安全环境、单 worker 单跑，在未改 dev 得 1 passed/17.79s，在候选得 1 passed/21.83s；两次外层 120s 诊断预算均未触发，未改任何测试阈值。单跑通过不排除组合条件下挂起，根因 UNKNOWN。
- 规避：调度方批准以固定请求 deadline 减 10 分钟（2026-11-04 20:56:27.275 UTC）为本轮停跑线。未获得完整终态时保留 INCOMPLETE/BLOCKED 与缺失信息；不以中途百分比推导实测测试数，不设全量 PASS 或可合并标记。
- 原决定：独立待立项。调度方另报告上午 31% 停滞/Pykka dump 与 log writer 未 drain 两起，建议按无上界等待的共同形状合并调查；这两起不是本机复现，也没有证实共同根因或第三方归因。
- 依据：`docs/notes/orgfs-validity-from-journal-v2-2026-11-05.md`、`verification-evidence/observations/process-tree-current.txt`、原生 PID 出生记录与两侧独立诊断回执。
- 负责人：R&D 负责人（测试 runner/进程退出线，待立项指派）。
## KP-023 GUI production-copy 基线命中 `fixture`、`演示`

- 决定：已修复（v0.5.5.5，归档 #2612）
- 核实依据：归档 PR #2612 清除生产包中的两处开发标记并加强产物检查（`0aef39ba98`）。

> 编号说明：release/v0.5.5.4 线上原记为 KP-009（`docs/notes/gui-m1-source-entry-20261105/`、`docs/notes/gui-model-key-composition-20261105/` 等证据中仍写 KP-009）；合入 0.5.5.3.4 时与已发布的 KP-009 撞号，改为 KP-020（per Allen 2026-11-07，合并保留两线条目）；2026-11-07 intg←dev 同步时 dev 已占用 KP-020/021/022，再改为 KP-023。

- 现象：`npm run verify:production-copy` 在构建成功后报 `Error: Production copy contains forbidden markers: fixture, 演示`。
- 影响：只影响 GUI production-copy 收尾门；不影响本包已初始化的源码入口、request-http v1、同源 Node 宿主或实际 Chromium 验收。拦截器本身仍有效，不能为通过而删除或放宽。
- 规避：本包按已知基线记录并把该门保留为红；修复 production 构建中的 fixture/演示文案后重新跑整条命令。
- 原决定（2026-11-09 更新）：已修复（集成 PR #2612）。协调者此前在 `a09eee736b10` 与 `eca622e20042` 独立复现；本包在合并目标 `ffc989bbb7c8099089fd8b0ad98c507e6f72074b` 上再次确认，证据见 `docs/notes/gui-m1-source-entry-20261105/03-evidence.md`。`verify:production-copy` 现为 GUI dev/product 等价改造三层门中的产物门（[gui-dev-product-parity-2026-11-09](../design/gui-dev-product-parity-2026-11-09.md)）；集成 HEAD `5975e9e2c9c5b361af90257cf3536b8002bc99d2` 上该门实测 0 forbidden markers，完整 `npm --prefix gui run verify` 同时通过，本条闭合。
- 负责人：GUI/前端负责人（收尾时与 R&D 负责人复核）。

## KP-024 受限沙箱/默认长 TMPDIR 下真实 socket 测试不可执行

- 决定：环境归因（不修；换短 `/tmp` 并在有 socket 权限的宿主运行）；核实 2026-12-14
- 核实依据：`tests/daemon/ipc/contracts/test_message_status_contract.py:166` 依赖真实本机 IPC。目录长度和套接字权限仍是环境前置条件，本次使用隔离短路径。

> 编号说明：release/v0.5.5.4 线上原记为 KP-010（`docs/notes/gui-settings-read-registry-20261105/`、`docs/notes/native-resident-inventory-split-20261105.md` 等证据中仍写 KP-010）；合入 0.5.5.3.4 时与已发布的 KP-010 撞号，改为 KP-021（per Allen 2026-11-07，合并保留两线条目）；2026-11-07 intg←dev 同步时 dev 已占用 KP-020/021/022，再改为 KP-024。

- 现象：在 Codex 的 workspace-write 沙箱中，任何 `bind()`（TCP 或 AF_UNIX）返回 `PermissionError: [Errno 1] Operation not permitted`；`tests/daemon/identity` 因此出现 23 failed / 1 error，`tests/integration/request_http/identity/test_identity_reads_production.py` 也 BLOCKED。另一份不受该沙箱限制、但使用 macOS 默认长 `TMPDIR` 的全量日志里，`test_message_status_cli_entries_round_trip_over_an_isolated_unix_socket` 报 `OSError: AF_UNIX path too long`，随后 fd 卫生门把未关闭的 SQLite fd 记为该测试的 teardown 泄漏。
- 影响：只影响本地验证可执行性，不指向产品逻辑；同一批非 socket 测试与真实 `DaemonApplication.handle` 测试均通过。长路径问题已有独立记录（`docs/notes/gui-http-constraints-20261104/verification.md`、`docs/notes/gui-round2-review-focus-2026-11-01.md`）。
- 规避：焦点测试设置 `TMPDIR=/tmp`；需要 socket 的用例在具备 loopback/AF_UNIX 权限的宿主运行，并给 socket 根使用短路径。沙箱内用 `--noconftest` 运行不依赖 fixture/socket 的焦点文件，结果中明确标注未跑项。
- 原决定：环境归因，不修产品；不把 `PermissionError` 或 `AF_UNIX path too long` 记为本次回归，也不以 skip 冒充 PASS。
- 负责人：R&D 负责人。依据：2026-11-05 settings reads 交接运行的 `/tmp/gui-read-registry-isolated-full-pytest.log` 与本轮 reads 焦点复跑。

## KP-025 GUI 首跑浏览器用例等待不存在的按钮

- 决定：已过时（首跑脚本已删除，#569）
- 核实依据：#569 合入新版 GUI，删除首跑向导及原浏览器脚本（`2f16bfb2ba`）。

- 现象：`npm run test:browser` 的 375/760/800/900/1440px 五个用例都在 `completeFirstRun` 等待 `getByRole('button', { name: '登录 mobe', exact: true })`，30 秒后超时；`verify:first-run-browser` 的生产场景也在账号流程等待 `我的账号与连接菜单` 超时。
- 影响：开发预览 chrome 与首跑生产浏览器门为红，不能据此判定其余 GUI 浏览器场景或生产功能失败；157 个 Vitest 文件（1661 项）与真实 daemon loopback 可独立通过。
- 规避：首跑流程与按钮契约对齐前，保留这些门为红并单独报告；不通过删除用例或放宽等待来放行。
- 原决定：待修（共同基线，本单不改首跑页面）。2026-11-08 在候选树与未修改的 `release/v0.5.5.4` @ `ff02fc5ca00c29e18b11d832876f6de334b947ec` 独立 worktree 上执行相同命令，开发预览均得到 0 passed / 5 failed；生产首跑均在相同账号菜单 locator 超时。
- 复测（2026-11-11，`feat/gui-full-acceptance` 候选工作区）：重新构建 `gui/dist` 后，`npm --prefix gui run test:browser` 的五个开发视口和 `verify:first-run-browser` 的开发/生产各四个视口均通过。`verify:first-run-browser` 的开发契约改为只排斥业务请求，允许浮动开发工具按需加载的同源静态资源。此复测不能代替真实账号/M2 验收；正式闭合仍须最终候选复跑。
- 负责人：GUI/前端负责人。

## KP-026 safe-r1 开发构建缺少开发标记

- 决定：已过时（开发标记已退役，归档 #2612）
- 核实依据：归档 PR #2612 取消产品内常驻开发标记，改由隔离检查覆盖（`0aef39ba98`）。

- 现象：`npm run verify:safe-r1-build` 报 development build 缺少 `开发模块索引` toolbar、`dev-01` 至 `dev-06`、preview label 和 data-source notice。
- 影响：safe-r1 构建门在候选与基线均为红，不能据此判定生产构建失败；普通 `npm run build` 与 production-copy 可独立通过。
- 规避：保留该构建门为红，单独报告；不为放行删除开发标记断言。
- 原决定（2026-11-09 更新；原决定“待修（共同基线）”已被 GUI dev/product 等价改造取代）：等价改造（目标见 [gui-dev-product-parity-2026-11-09](../design/gui-dev-product-parity-2026-11-09.md)，集成 PR #2612）决定 development build 不再包含产品内常驻开发标记（`开发模块索引` 工具栏、`dev-01`–`dev-06`、preview label、data-source notice 及改变产品布局的 `.dev-preview-frame`）；这些常驻组件退役，开发期附加 UI 收进产品 `#root` 之外的独立浮动工具层（默认收起、点击展开、Escape/外部点击关闭），不进入正式构建，production 不挂载开发工具 root。因此不再以“恢复这些标记”为修复方向，不得为对齐本条旧断言而恢复常驻开发组件；`verify:safe-r1-build` 已改写为检查独立浮动工具、数据来源说明与模块索引，并检查正式构建不含开发内容；`verify:safe-r1-browser` 同步改为展开/关闭浮动面板后验证，两个契约在集成 HEAD `5975e9e2c9c5b361af90257cf3536b8002bc99d2` 均实测通过，本条闭合。构建防回归由三层门承担：静态门 `verify:dev-product-parity`、浏览器门 `verify:dev-browser-parity`、产物门 `verify:production-copy`（正式 bundle 不含开发工具与 fixture 文案的既有方向由产物门继续保障），完整 `npm --prefix gui run verify` 同时通过。
- 历史事实（保留）：2026-11-08 在候选树与未修改的 `release/v0.5.5.4` @ `ff02fc5ca00c29e18b11d832876f6de334b947ec` 上复现相同缺项。
- 负责人：GUI/前端负责人（等价改造集成后复核三层门与 safe-r1 门的替换形态）。

## KP-027 native engine 的五平台 wheel 发布尚未接通

- 决定：已修复（v0.5.5.5，#284）
- 核实依据：归档 PR #2729、#2730 接通分平台构建与 ABI 校验。#284 在 `.github/workflows/wheel-release.yml:89-99` 引入五目标发布矩阵，`fa9c517889` 绑定验收产物。本次未重跑安装（`41441fa26e`）。

- 现象：#2514 的正常 wheel 构建要求目标 OS/架构等于宿主，且携带 `cp312-abi3` actor 扩展；现有 `wheel-release.yml` 却在单个 `release-ci` 作业中循环五个平台。wheel 校验器、R2 清单读取、GitHub 附件计划及 POSIX/Windows 安装器仍硬编码 `py3-none`，即使编译完成也不能消费新文件名。Linux native 还必须证明 glibc ≤ 2.17，不能以普通 Bookworm 容器代替该 ABI 验证。
- 影响：合入 actor 的 0.5.5.4 候选尚不具备完整的构建、分发和安装链路；这是已确认的实现不兼容，不只是缺一份 CI 绿。2026-11-08 的只读 job 日志仅证实近期有 Linux x86_64 和 macOS arm64 执行环境；另外三平台容量与所有 runner 当前在线情况仍 UNKNOWN。runner 清单 API 因缺少组织 owner 权限返回 403，不能据此断言 runner 不存在。
- 规避：保持 `INTERNAL_PUBLICATION_ENABLED="false"` 与 `FORMAL_PUBLICATION_ENABLED="false"`，本轮只准备候选，不移动轨道或发布新版本。不得使用 `MOBE_BUILD_SKIP_NATIVE=1`、提高 glibc 下限或伪写 `py3-none` 标签绕过发布门；这两个提交内的 hold 不等于旧 ref 上全部发布 workflow 已被管理员禁用。
- 原决定：待修，作为 0.5.5.4 发布阻断项单独完成五平台构建与兼容迁移；不阻止已授权的 dev 集成。安装器有独立 dev 自动发布路径，本轮不修改；后续必须同时兼容既有轨道的旧 wheel，不能先部署仅认识新 ABI 的安装器。
- 依据：[native wheel 发布准备与验收计划](../design/native-wheel-publication-0554.md)，记录固定审计源码、真实 run/job、API 权限边界、全部消费路径和解除冻结条件。五平台候选实测为 BLOCKED，未执行，不记 PASS。
- 负责人：R&D 负责人协调 CI/发布维护者；组织 owner 提供 runner 清单与容量确认，分发/安装维护者完成 ABI 消费契约迁移。

2026-11-09 消费兼容修复候选已准备：上述三类校验/发布消费者与两个安装脚本接受严格的
旧 `py3-none` 或新 `cp312-abi3`，发布集合不得混合 ABI；native actor 的存在/普通文件/
架构与 WHEEL 标签同步校验，旧标签隐藏 native actor 被拒绝。安装仍要求唯一目标匹配、
摘要及版本回读，新 ABI 请求 CPython ≥3.12。该候选不修改 workflow 或冻结开关；五平台
构建、真实 ABI/RECORD/GLIBC 与安装验证仍未完成，本问题继续保持发布阻断。

## KP-028 message thread/history 协议错误词汇与 import ratchet 尚未对齐

- 决定：已修复（v0.5.5.5，归档 #2597）
- 核实依据：归档 PR #2597 登记了消息历史和读取命令的两条协议例外，并更新审核摘要（`3934664097`）。

- 现象：`check_request_contracts.py` 的 importRatchet 子门拒绝 `src/mobe/cli/commands/message/threads/history.py` 与 `reader.py` 各自新增的 `from mobe.kernel import ipc_errors`；每个文件各有 `base-import-edge-growth` 和 `new-cli-backend-import`，共四项违规。`legacyMethods` 子门可独立通过，但汇总门仍为 FAIL。
- 影响：这是当前集成基线的架构准入债务，不是 #2268 单路由检查器引入的问题，也不是已证明的运行时故障。冻结基线 `cb99e39e87844cc197ea3da4f9a9baf01e1f7214` 在独立 worktree 的实跑与 #2268 集成树得到完全相同的四项违规；`a9f06ff14a1da4bf2505ede4d1baf102a1bb7278` 两处代码仍相同。不能把焦点测试通过报告为整个 request-contract 门通过。
- 依据：`fb0e53fa2aedbb868518345af1811ce4bf28a174` 为修复 canonical IPC error literal 门引入两条 import；history 使用 `INVALID_ARGUMENT`，reader 使用 `TARGET_NOT_FOUND`、`AMBIGUOUS_TARGET`，后续 `3178f32d4` 还用 `TransientDaemonError` 保持 `agent.resolve` 失败时的旧别名回退。基线实测见 [#2268 集成证据](../notes/dev-first-single-route-2026-11-08/README.md) 与同目录 `baseline-import-ratchet.json`。
- 修复：保留公开错误常量、typed transient 捕获和既有回退语义，按既有 `protocol` exception 机制仅为这两个精确路径登记一条 `ipc_errors` 词汇依赖，并同步 reviewed digest 与 `reader.py` 文件头；没有改回字符串、隐藏 re-export、扩大 import baseline 或增加业务 helper/request path。
- 验证：独立 `check_import_ratchet.py` PASS，import/IPC/CLI 相关 48 项焦点测试 PASS，全仓 Ruff PASS。`test_no_literal_proto_code_outside_the_registry` 仍报告 `process_owner.py` 的 `ACTOR_RESTARTED_UNDELIVERED` 与 `authorization/ports.py` 的 `PAYLOAD_INVALID` 两处字面量；未修改 dev `ad907cf85d418401fa60357f0b5bf658f6a4b96a` 也复现同一失败，因此不得把本项修复写成全仓 canonical 扫描 PASS。
- 原决定：本项 import-ratchet 债务已修复并闭合；上述两个非本项的存量字面量保持真实 FAIL，留待各自修复，不在本条中豁免或扩大范围。发布候选仍须记录该扫描的实际结果。

## KP-029 本地 IPC 方法门误判多 IM 平台方法命名空间

- 决定：已修复（v0.5.5.5，归档 #2606）
- 核实依据：归档 PR #2606 将外部平台 API 方法与本地 IPC 路由分开检查（`ab35406e5d`）。

- 现象：#2063 多 IM 与 #2268 单路由检查器合并后，`test_repository_router_baseline_matches` 报三个 `unregistered-router-method`（`chat.postMessage`、`files.upload`、`files.uploadV2`）及一个 Telegram transport 的 `unresolved-method-table`。固定组合源码为 `8ccc36f4bf525b5288413ffd15bb99e0bbeb7f4f`。
- 原因与边界：`check_method_registration.py` 扫描整个 `daemon.impl` 中名为 `method` 的比较，以及名字含 `METHOD` 的模块赋值。Slack 的这些值来自 outbound `OperationNode`/HTTP transport，并非 daemon IPC 名称；Telegram 的 `_METHOD` 是 `re.compile(...)` 生成的 API 方法名称校验器，并非 IPC 表。不能因此把这些 SDK 名字登记到本地 IPC baseline，也不能按整个平台目录或任意方法名关闭检测。
- 影响：当前组合的 method-registration/相关 request-contract 门为 FAIL；这是扫描命名空间与新模块组合的失配，不证明 SDK 功能坏了，也不代表所有真实 IPC 路由已经验收。独立 #2268 焦点通过的旧组合结论不能沿用到加入多 IM 后的候选。
- 规避：本轮按“先合代码、后整理 CI”的已批准边界保留明确 FAIL；不放松真实 IPC shadow 检测、猜测重建 baseline 或无依据豁免整个 adapter 子树。Slack transport 的 `method` 同时属于 Protocol/可能的关键字参数，不能仅为消除扫描结果直接改签名；发送给平台的 wire `method` 字段也必须保留。
- 原决定：已修复。Slack/Telegram 是外部 API 命名空间，本地比较变量改为 `api_method`，Telegram 正则改名为 `_API_PATTERN`，不属于本地 IPC dispatch。保留公开 `method` 参数和请求中的 `method` wire 字段，不修改 baseline、checker 或真实 IPC shadow 检测。方法注册测试包含外部 API 不被登记和真实 router 同名字面量仍被识别的负例；`check_request_contracts.py` 与 Slack adapter 焦点测试另行实测。
- 依据：[#2268 与多 IM 组合复现](../notes/method-sdk-boundary-2026-11-08/README.md)，记录固定源码、执行命令和原始失败；同批另有的 actor registry 展开格式失败不归入本条。
- 负责人：CI/请求契约维护者与多 IM adapter 维护者；发布负责人在最终候选重新跑组合门并记录真实结果。

> #2195 原分支 KP-009 至 KP-012 在 dev-first 合并时重编号为 KP-030 至 KP-033；历史证据保留原编号。

## KP-030 provider key 记录在 OrgFS 写入侧没有准入挂接点

- 决定：BLOCKED（owner-home 已有；provider 身份映射、存储适配与写入准入未接通）；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/provider/provider_key_management/ops/marks.py:4` 记录目前没有 OrgFS 写入准入。#590 退役部分旧方法，未提供该准入路径。

- 2026-11-14 清理后复核 `ccca186d5`：U2 仍只有本地验证能力；`user_key/ipc.compose` 的 signer 默认 disabled，`user_key/publication.publish` 拒绝，登录的 user-key 阶段不调用 issuer。已合入 #2195 的说明及 `contract/identity/user-key.md` 同样明确未交付生产发行/撤销/发布。T10 须先核对这组依赖，再完成 store/准入装配，不能以本地自签或手动打开 gate 作为修复。原生 Auth 文件导入不依赖该共享 Key 服务，可独立接线。

- 2026-11-13 GUI 复核补充：当前 `provider_keys/context.py` 默认 store resolver 为 UNAVAILABLE_RESOLVER，owner key port 也未装配；新 home 默认 legacy gate，登录/初始化没有自动补齐此组组件。真实 generated client→HTTP→daemon 的 `user.provider.login` 返回 `PROVIDER_STORE_UNAVAILABLE`。HTTP MethodSpec 存在不意味着 GUI 共享 Key 保存/授权可用；仅手动打开 gate 不解决正式装配。证据：[启动组合核查](https://code.hyprial.com/HyprialOS/hyprial/src/commit/51f7efd1898251e5ac04ca331a9514c8cca2e51d/docs/notes/gui-harness-credential-matrix-2026-11-13/README.md)。

- 现象：冻结契约 §4.5 要求对 `directory/provider-keys/**`、`directory/provider-grants/**` 的写入做准入（主人设备、owner 签名、seq 单调、deleted 终态、信封摘要一致）。OrgFS admission 只能看到 `(doc_id, author, update)`，看不到路径；provider 路径要么需要确定性受保护 doc id，要么需要 S3 owner-home 的 `codec.verify`，原 PR 基线尚无这些空间。当前 dev 已有 S3 owner-home，但 provider resolver、owner 标识映射和 provider-record 写入准入仍未接通；不能把空间存在等同于信任边界已就绪。
- 影响：任何对该空间有写权限的成员都能写入或删除 provider 记录。读取侧逐条验签、本地写前 transition 校验和持久回滚标记（`daemon/impl/provider_keys/ops/marks.py`）会让这类写入 fail closed（拒绝启动或报错），但无法阻止写入本身；也就是说可以造成拒绝服务，不能伪造授权。
- 规避：功能门 `providerKeys.authority` 默认 `legacy`，生产存储解析器默认不可用（`PROVIDER_STORE_UNAVAILABLE`）。在空间和准入落地之前，不打开 `owner-keys`。
- 原决定：BLOCKED，完成同一 S3 空间的 resolver/身份映射后在 `daemon/impl/orgfs/storage/store/admission_support/` 增加 provider 准入 mixin（见 #2195 review 1407、1427）。
- 负责人：provider key 后端线（#2195）。

## KP-031 provider key UsageReceipt 在解封时写入

- 决定：不修（本版），需两阶段 seam；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/provider/provider_key_management/ops/grants.py:491,496` 在解封后立即记录 `injected`，尚未等到启动结果再提交回执。

- 现象：`launch_secrets` 在所有槽位都校验通过后，一次性写入 `injected` 回执；如果在其后的旧 grant 解析或子进程环境构建阶段失败，启动被拒，但回执仍记为 `injected`，`lastUsedAt` 也会更新。
- 影响：只影响本地用量回执的精确性，不涉及明文，也不改变启动结果。
- 规避：无。
- 原决定：本版不修。要做到精确，需要把 `ProviderKeyService.launch_secrets` 改成“解封”和“提交/拒绝回执”两阶段，这会改动冻结的 seam（`daemon/impl/provider_keys/api.py`），留待后续版本。
- 负责人：provider key 后端线（#2195）。

## KP-032 植入的、锚不可用的 provider-key meta 让 list 与旧查找 fail closed

- 决定：不修（本版），由 KP-030 根治；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/provider/provider_key_management/ops/keys.py:257` 列举时仍要验证记录。签名锚不可用会阻断列举，即使部分旧写入方法已退役。

- 现象：`directory/provider-keys/<keyId>/meta.json` 如果是被植入的、签名钥在 U2 锚里查不到（unavailable）的记录，`user.provider.list` 和当时 `agent.secret.provider-write` 的 legacyRef 查找会报 `PROVIDER_STORE_UNAVAILABLE`。grant 记录的同类情况已改为逐条跳过并告警。`agent.secret.provider-write` 已于 2026-12-10 退役。
- 影响：拒绝服务，不会泄漏或伪造。契约规定 `invalid[].code` 只能是 `PROVIDER_KEY_SIGNATURE_INVALID` 或 `PROVIDER_KEY_NOT_FOUND`，§9.5.3 又不允许把 unavailable 报成篡改，因此保持 fail closed。
- 规避：由主人删除该植入文件。
- 原决定：本版不修，由 KP-030 的写入侧准入根治。
- 负责人：provider key 后端线（#2195）。

## KP-033 provider key 回滚标记只在本地 state 目录存活期间有效

- 决定：不修（本版），跨设备由 KP-030 根治；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/provider/provider_key_management/ops/marks.py:7,24,56` 只在本机状态目录保存高水位标记。目录丢失或设备更换后不能据此识别回滚。

- 现象：持久回滚标记 `state/provider-keys/high-water-*.json` 记录每条记录已见过的 `(seq, digest)`，能拒绝重启后被回放的旧记录和被删除的记录。但 state 目录被清空或换新设备后，标记从零开始。
- 影响：在没有写入侧准入的前提下，新 state 目录上第一次读取到的被回放旧记录会被接受。跨设备的回滚防护依赖 §4.5 准入。
- 规避：功能门默认 `legacy`；本阶段只支持主人自己的单设备。
- 原决定：本版不修，由 KP-030 根治。
- 负责人：provider key 后端线（#2195）。
## KP-034 组织创建长链浏览器用例在重复创建后的文件页切换超时

- 决定：已过时（组织创建旧脚本已删除，归档 #2868）
- 核实依据：归档 PR #2868 删除包含重复创建与文件页切换的旧浏览器脚本（`6fdc9ae64e`）。

- 现象：2026-11-08 在 dev `e8d38384372e06a14601090fece5833beeb92b58` 与 #2523 完整合并树上，修正 GUI 对真实隔离 `org.create` 的 nullable 发布状态消费后，`actual CLI org.create reaches the shared client for both drivers without a fake success` 的 daemon 用例在 `runOrgCreateBrowser` 等待“文件分组 → 回收站”20 秒后超时。该步骤位于文件写入/删除/恢复、文件夹恢复和重复创建流程之后。
- 影响：该完整长链为 FAIL，不能宣称完整组织/文件操作已通过浏览器验收。此次响应记录确认真实隔离 daemon 返回 `tailnetInitialized=false`、`published=null`、`devicePublished=null`，GUI 已显示本地创建成功，并真实读取 `orgfs.members`；这些局部观察不替代整条用例。
- 规避：分别运行聚焦本地创建、成员投影和幂等重复创建的真实 daemon 用例，保留长链失败；不删断言、不放宽超时、不把 nullable 标志伪造成 true。测试使用独立 home/state/socket、合成 owner 和本地 membership fixture，不接生产凭据或真实 mesh。
- 原决定：待排查。当前 locator 与组件的 aria-label 相符，根因 UNKNOWN；没有做未修改 dev 的同条件回放，不能判定为已证基线故障或本 PR 回归。本轮成员集成不扩展到文件页长链状态调查。
- 依据：[#2523 集成记录](../notes/dev-first-org-members-2026-11-08/README.md) 与同目录 `daemon-create-browser.log`，记录执行命令、失败栈和焦点验证边界。
- 负责人：GUI/组织文件流程维护者；CI 整理阶段在最终集成源码重放并定位重复创建后的选中组织/页签状态。

## KP-035 隔离 GUI 焦点验收的 daemon 准入启动失败

- 决定：已过时（旧验收宿主已删除，归档 #2868）
- 核实依据：归档 PR #2868 删除旧验收脚本及其测试宿主。新验收入口的实际启动结果需独立判断（`6fdc9ae64e`）。

- 现象：#2523 集成期间，新建 `isolated daemon local organization creation preserves nullable publication and lists its member` 焦点用例共运行三次：首轮 dev 页面等待 networkidle 超时；改用 DOM 加载及明确连接状态后，第二轮在浏览器启动前得到 `GUI_DAEMON_UNAVAILABLE`；第三轮增加有界的真实 `ping` phase 为 serving/reconciled、无 restorePending 且 catalog 同 epoch 等待后，GUI 自身准入仍返回同一错误。
- 影响：最终焦点运行 FAIL 于启动，成员/重复创建的完整浏览器行为验证 BLOCKED。先前另一完整长链曾成功启动并真实创建本地组织、读取成员（随后因 KP-034 失败）；它不能证明新焦点的完整断言已通过。没有证实共同基线故障、环境归因或本 PR 回归。
- 规避：目前没有已验证的稳定规避。保留启动失败，不提高产品准入 timeout、不替换 daemon 响应、不关闭隔离；每轮仅清理本用例的 GUI/daemon 子进程和临时目录。
- 原决定：待排查，本轮不扩展到 daemon/GUI 准入产品修改。真实服务就绪后的 CLI 准入为何失败仍为 UNKNOWN，不能把 socket 存在、单次 ping/catalog 成功或单测通过等同于 GUI 入口验收。
- 依据：[#2523 集成记录](../notes/dev-first-org-members-2026-11-08/README.md) 中三次启动日志；首次日志的短期私有 handoff grant 已脱敏。
- 负责人：GUI launcher/daemon 就绪链维护者；后续在最终候选独立复现，并保留 daemon 日志与 admission 错误原因。

## KP-036 独立方法注册测试额外报告已迁移方法的旧路由 shadow

- 决定：已修复（v0.5.5.5，归档 #2606）
- 核实依据：同一提交还引入了 `_registry_dispatch_precedes`（现见 `scripts/ci/check_method_registration.py:417`），识别已由注册表完整分派的分支（`ab35406e5d`）。

- 现象：`tests/tooling/architecture/ipc/test_method_registration.py::MethodRegistrationTests::test_repository_router_baseline_matches` 的独立检查在固定 dev `88df3a586383cc74c837505f982bedaaf76e62cd` 报 146 项，在 #2214 普通 OrgFS work 候选报 134 项。归一化新增项为空，减少项恰为本次明确退休的 12 个 `work.*` 方法。除 KP-029 的平台 SDK 项外，该入口还把已迁移方法报告为 `registered-legacy-method-shadow`。
- 影响：此 pytest 门仍 FAIL；不能将运行时焦点通过等同于整个方法注册门通过。该入口的结果与 `check_request_contracts.py` 汇总检查不同，后者必须独立运行和报告。
- 规避：保留失败与精确基线对照，不跳过测试、不扩大 legacy baseline、不豁免整个 router。当前只按已批准的接口退休缩减 work 条目。
- 原决定：已修复。检查器只识别同一函数内前置的、无 `else`、完整返回当前 `method` 给 `METHOD_REGISTRY.invoke` 的分支；此后的拒绝分支不可达已注册名称，不再误报 shadow。条件分发、转发其他 method 和不完整守卫仍拒绝。未修改 baseline 或产品路由；真实 router 字面量、shadow 和伪守卫测试保持有效，方法注册与 Slack/Telegram 共 71 项焦点测试及完整 request-contract 均 PASS。
- 依据：`docs/notes/work-orgfs-2026-11-08/` 中的方法门对照与后端验证记录；完整原始检查保存在本次任务审计目录。
- 负责人：CI/请求契约维护者。

## KP-037 隔离 checkout 全量 pytest 收集遇到四类既有环境与导入问题

- 决定：待核实
- 核实依据：本次对转发和组织成员两个现存的 `test_migration.py` 联合收集成功，共 34 项。`e9ac2b3fe1` 处理了另一组重名问题。仍需按原隔离环境逐项核对 Zenoh 入口、跨版本解释器与导入错误。

- 2026-12-06：在独立 `dev` 工作树 `e1c9f851` 执行 `uv run --with libcst==1.9.0 pytest --collect-only tests/daemon/cells/{actor,user/devices}/test_registry.py`，因两个模块都叫 `test_registry` 而报 `import file mismatch`（16 项已收集、1 项收集错误）。UC10 工作树默认全套遇到同一错误；单跑设备 registry 的 10 项通过。临时按不同 pytest 进程分别运行这两个文件；焦点结果不代表全套通过。保留原断言，交 CI 整理时修复模块重名。

- 现象：#2214 固定候选 `ac76d4ba24e425e8664c4a2215d79eb1ee109c58` 按 `uv --with libcst==1.9.0` 对 `tests/` 执行 collect-only，收集 26,133 项后因 4 个错误退出：Zenoh 测试在 import 时要求本 checkout 的 `.venv/bin/mobe`；跨版本测试默认旧解释器指向不可访问的 `/root` 路径；forwarding/membership 与 ipc/contracts/membership 两个 `test_migration.py` 在默认导入模式同名；link 集成测试从未导出 `_ipc` 的 fixture 模块导入它。
- 影响：该环境不能完成默认全套收集，因此本轮不宣称全量 pytest 通过。没有错误指向删除的 work 模块或方法。
- 规避：使用显式焦点路径验证改动，保留全量收集 FAIL；工具测试必须按 AGENTS 使用 LibCST overlay，避免把缺依赖的额外 10 项错误当成产品回归。不扩大忽略清单、不修改生产路径。
- 原决定：留待 CI 整理阶段分别修复环境入口与两处导入问题。相关 29 文件与精确 dev 基线对照确认根因代码/包结构已存在；唯一改动是测试函数内删除 work 家族期望，不涉及导入时行为。
- 依据：[收集复核](../notes/work-orgfs-2026-11-08/collection-review.md)，包含命令、真实日志位置与基线比较范围。
- 负责人：CI/测试基础设施维护者。

## KP-038 当前 dev 的网络可达性门存在一项新路径和一项失效 baseline

- 决定：已修复（v0.5.5.5，归档 #2597）
- 核实依据：归档 PR #2597 更新网络可达性基线和对应测试，替换失效的调用路径（`567b140a7e`）。

- 现象：`check_network_reachability.py` 在 dev `284dcf72942b1b1b2495c9bbddc1e646cfc386a3` 报 `newViolationCount=1`、`staleBaselineCount=1`。新 fingerprint 为 `ccf5d6a7fa919e13b652ed6b7096cbbc28cb454c65bbe4a5e2194ff3b4e9584c`：IPC send 经 agent-bot、Discord HeartbeatSupervisor 到 ForwardingSidecarController._send；失效 fingerprint 为 `eaa63db54b374230e4815187a1bccaff24e814452ca502a36a6d1afa4aed7fb1`。
- 影响：`gate-python / cli-help-inventory` 及其汇总门为 FAIL。#2586 的首次远端 run 52259 / page 41886 与未修改 dev 的独立本地运行给出相同路径和 fingerprint；该 PR 没有修改产品源码、此检查器或 baseline，不能归因于新的 dev 来源规则。
- 规避：保留真实失败和对照；不扩大 baseline、关闭门或把声明重跑的轻量绿当作完整验证。此静态路径是否代表真实同步网络调用仍需分析，不据此宣称运行时故障已被证实。
- 复核：`provider.py` 将 `HeartbeatSender` 绑定到 `DiscordTransport.send` 的 gateway op1 heartbeat，不是 `ForwardingSidecarController`；扫描器对 `self._send()` 的保守同名回退形成静态别名，并非已证实的 Tailcat 调用。
- 原决定：已复核并闭合。移除已无调用路径的 `RemoteWorkflow.send` 旧项，仅登记上述精确 fingerprint 和完整静态路径，baseline 总数保持 43，不改变运行时网络边界。`check_network_reachability.py` 实测 `newViolationCount=0`、`staleBaselineCount=0`，相关 7 项测试 PASS。
- 依据：[远端 checkout 与 baseline 对照](../notes/ci-dev-first-routing-2026-11-08/remote-followup/README.md)。
- 负责人：CI/daemon 网络边界维护者。

## KP-039 显式转发目标的旧进程原位升级兼容尚未验收

- 决定：待核实
- 核实依据：`src/mobe/core/app/configuration/impl/forwarding_config.py:17` 仍接受显式转发目标。需在旧解释器缓存和真实显式目标同时存在的隔离安装上，核验升级后的重启和数据连续性。

- 现象：真实 v0.5.1 升级器安装新包后仍在旧 Python 进程中启动新 daemon。精确旧 prime 与新文件组合证实旧 kernel/identity 公共面缓存会遇到新 lazy 模块；默认无 target 路径先报 FileLockBusy，随后提前加载 forwarding policy/tailcat 又报新预算与设备绑定符号缺失。本 WIP 复用现有可传递锁并把未使用配置依赖移回实际分支，默认旧启动器已在控制中走到真实 FD 接续。
- 影响与边界：该控制只证明精确旧启动器到 spawn 边界及当前子进程采用锁，不等于完整 E2E-010、安装后消息连续性或所有部署配置通过。显式设置 MOBE_FORWARDING_INBOUND_TARGET 时仍需加载并校验完整 forwarding/identity 依赖；旧缓存缺新符号的该分支仍会响亮失败，真实显式目标部署的完整升级尚未执行。不能把无 target 控制或现代配置测试的绿沿用到它。
- 规避：尚无经过实测的全配置升级规避；不删除用户转发配置、不增加宽泛旧接口别名或绕过 Unix target、代际与 inode/FD 校验。本轮维持发布准备 WIP 和现有 publication holds，不把聚焦绿当作升级验收。
- 原决定：待修/待测。发布前增加包含真实显式转发目标、旧解释器缓存和完整重启/数据连续性的固定候选验证，明确配置迁移与恢复安排；默认路径修复不承担未经验证的兼容承诺。
- 依据：[真实旧启动器、红绿与交接证据](../notes/e2e-upgrade-legacy-tail-2026-11-08/README.md)，[固定 41e3 macOS 失败矩阵](../notes/e2e-macos-41e3-2026-11-08/README.md)，[E2E WIP #2580](https://code.hyprial.com/HyprialOS/hyprial/pulls/2580)。旧版基线和既有升级断言保持，非空 target 冷导入失败控制也保持。
- 负责人：升级与 daemon forwarding 维护者；发布负责人在解除冻结前确认对应实测和升级安排。

## KP-040 测试 DERP override 的 hostname 与 IPv6 不能建立拨号地址

- 决定：DNS 和 IPv6 支持留待单独修复；核实 2026-12-14
- 核实依据：`sidecar/mobe-tailcat/internal/engine/engine.go:182-204`（`regionFromOverride`）仍仅在 `netip.ParseAddr(host)` 为 IPv4 literal 时填 `IPv4`，hostname 仍填 `"none"` 且 `IPv6` 硬编码为 `"none"`，触发条件完全未变。

- 现象：Tailcat `regionFromOverride` 只在 Host 是 IPv4 literal 时填 IPv4，其他情况填 none，IPv6 同样始终为 none。实际依赖的 DERP client 将双 none 解释为禁用全部拨号，而不是 DNS 解析；这不是生产默认 DERPMap 的普遍结论。
- 实测：同源真实 Go/Unix/正常组织生命周期，仅把私有 relay Host 从127.0.0.1换为localhost后，join从4步骤PASS变成DAEMON_ERROR，再换回IPv4恢复4步骤PASS。IPv6 literal具有相同静态分支，但没有单独的真实IPv6验收。939 Docker使用容器名时也失败，原现场底层同因仍UNKNOWN，不能拿受控对照代替它。
- 影响与规避：自定义/测试 override 的hostname路线不可作为正常已验收配置；本轮001 fixture用Docker inspect核验本次owned internal bridge/container/networkID/label/IPAM中的RFC1918 IPv4，没有放宽产品或绕过membership。下一候选的完整跨容器7阶段仍待实测。
- 原决定：Go override的一般DNS/IPv6支持留待网络维护者单独修复和验证，不在fixture修复中扩大产品范围；保留明确失败与实际支持边界。
- 依据：[IP/hostname真实对照与边界](../notes/e2e001-relay-ipv4-2026-11-08/README.md)，[939 Mac矩阵](../notes/e2e-macos-939-2026-11-08/README.md)。
- 负责人：Tailcat/测试网络维护者。

## KP-041 org.join 的错误数据与声明契约失配遮住下层诊断

- 决定：已修复（v0.5.5.5，归档 #2971）
- 核实依据：归档 PR #2971 补齐加入失败时各生产端的错误数据结构并增加注册表回归测试。原始现场的底层网络原因仍未知（`c80db9b590`）。

- 现象：真实hostname负控中的正常org.join返回DAEMON_ERROR，公开错误为 org.join handler attached undeclared error data；下层异常未以合法声明结构交给调用方。939 Docker原helper又只打印code，缺少error/steps，不能据其DAEMON_ERROR推断原现场具体下层原因。
- 影响：正常成功路径与错误路径必须分开验收；上层通用错误会阻碍组织加入故障定位。当前未证明数据丢失，也不据此关闭声明错误门。原939四个owned日志在只读诊断中成功读取但未选出可输出错误，底层现场仍UNKNOWN。
- 规避：001 helper仅白名单输出有限code/error与step状态，并移除完整invite、解码token、私有地址及opaque bearer；不回显原stdout/stderr或恢复未知字段。它增加诊断，不修复handler生产端的错误数据失配。
- 原决定：待复核/待修。应按真实声明整理org.join错误生产端及安全服务器诊断，保持fail closed；不放宽全局schema、不吞异常、不把fixture正常通过当作此错误契约已修。
- 依据：[hostname负控及脱敏红绿](../notes/e2e001-relay-ipv4-2026-11-08/README.md)，[939矩阵](../notes/e2e-macos-939-2026-11-08/README.md)。
- 负责人：Org membership与请求契约维护者。

## KP-042 GUI Dialog 与 Select 的 Esc 和层级组合

- 决定：已修复（v0.5.5.5，归档 #2602）
- 核实依据：归档 PR #2602 修正弹层层级和 Esc 传播顺序（`efbcfe10d7`）。

- 现象：#2579 的隔离探针中，首次 Esc 同时关闭 Select 和父 Dialog；Select portal 的 z-index 低于 Dialog backdrop。
- 影响：可能提前关闭表单或遮住选项；尚未逐一确认生产页面的消费者。
- 规避：本地候选让 Dialog 尊重子弹层已处理的 Esc，并将 Select portal 放在 Dialog 层之上。
- 原决定：本地候选已通过 5 个组合契约及 Chromium 交互探针；仍待 PR 和远端 CI 验收。
- 依据：[GUI 测试交接](../design/gui-testing-architecture-handoff-2026-11-08.md)；本地验证记录见 [实施计划](../design/gui-ci-followup-2026-11-09.md)。
- 负责人：GUI/primitives 维护者。

## KP-043 GUI Select/Field 可访问属性透传

- 决定：已修复（v0.5.5.5，归档 #2602）
- 核实依据：归档 PR #2602 将名称和错误属性传递到实际触发控件，并保留已有描述（`efbcfe10d7`）。

- 现象：Select 的可访问名称和 Field 注入的错误元数据未到达实际 trigger，Field 覆盖调用方已有描述。
- 影响：辅助技术可能缺少名称、错误状态和描述；消费者范围待逐项核实。
- 规避：本地候选转发 Select 属性并合并 Field 描述 ID。
- 原决定：本地候选 13 个定向契约通过，待完整回归与 PR 验收。
- 依据：[GUI 测试交接](../design/gui-testing-architecture-handoff-2026-11-08.md)；[实施计划](../design/gui-ci-followup-2026-11-09.md)。
- 负责人：GUI/primitives 维护者。

## KP-044 GUI production-copy 在缺产物时假绿

- 决定：已修复（v0.5.5.5，归档 #2602）
- 核实依据：归档 PR #2602 接入构建产物门，后续 `a721fc9d87` 补强产物检查（`51b39a8e23`）。

- 现象：既有测试读不到 dist/assets 就直接返回；GUI CI 在 build 前运行测试，build 后没有在 gui-unit 中执行产物校验。
- 影响：绿的测试不能证明新产物完整或不含开发内容。
- 规避：本地候选强制检查目录、入口、JS、资源引用和禁用内容；`npm test` 的 `pretest` 先构建产物供测试读取，GUI job 的现有 build 步骤随后重复执行产物校验。
- 原决定：13 个产物契约与真实构建的本地校验通过；远端 CI 尚未运行。文字扫描不能独立证明完整模块依赖图隔离。
- 依据：[GUI 测试交接](../design/gui-testing-architecture-handoff-2026-11-08.md)；[实施计划](../design/gui-ci-followup-2026-11-09.md)。
- 负责人：GUI 测试/CI 维护者。

## KP-045 GUI org.join 的固定请求预算先于真实网络加入完成

- 决定：已修复（v0.5.5.7，#575）
- 核实依据：#575 按方法声明传递时限。加入请求在 `src/mobe/core/edge/api/request_catalog/org/__init__.py:822` 声明 60 秒，`gui/src/client/generated/index.ts:826` 为浏览器传入 70 秒并禁止重试，覆盖通用的 15 秒默认值（`0b9c42c576`）。

- 现象：2026-11-10 在两个隔离 daemon、loopback DERP 和两个正式 GUI 的验收中，四轮组织加入有两轮超过浏览器默认 15 秒预算；一轮实测约 20 秒，浏览器中止请求并显示“结果未知”，daemon 随后仍完成加入。另两轮在预算内成功，其中一轮约 14.5 秒。`gui/src/features/org/impl/api/org-request-api.ts` 的 `join` 未覆盖 `gui/src/client/transport.ts` 的默认预算。
- 影响：慢速真实网络加入可能已成功，但用户看到结果未知；不能把一次 14.5 秒成功写成任意网络时延均通过，也不能把超时直接当作未加入。
- 规避：保持写入不自动重发；先通过 `org.list` 和成员视图核对本次加入的权威状态，再决定后续操作。本容器保留实际超时记录，不删除场景、不伪造成功。
- 原决定：待修，由独立 daemon request/GUI 请求预算工作包设计足够的加入预算或异步回执；不借本容器顺带修改通用 transport。
- 依据：[设置页收敛真实验收记录](../design/gui-settings-user-org-convergence-2026-11-09.md#实现与真实验收记录2026-11-10)。
- 负责人：GUI 组织页与 daemon request 维护者。

## KP-046 Local HTTP fixture failures reproduced on the B6 base

- 决定：待核实
- 核实依据：原链接复用测试随 `e728fe131b` 退役。本次隔离单跑 `tests/daemon/adapters/lark/fixtures/test_fake_lark_events.py::test_the_selfcheck_can_fail` 通过。仍需对照原 B6 环境的空响应与代理设置才能确定变化原因。

- Symptom: On 2026-11-11, `test_fake_lark_events.py::test_the_selfcheck_can_fail` and both `test_link_reuse.py::test_existing_link_examples_cross_real_http` cases failed in the isolated B6 checkout. HTTP response bodies were empty, JSON decoding failed, and the stand-in selfcheck did not emit its expected terminal marker.
- Impact: These three tests cannot provide passing fixture evidence in this environment. This is not evidence of a production Lark or daemon failure.
- Workaround: Retain failures and compare with the base using the same interpreter/dependencies. Do not skip tests or inspect production credentials to obtain a green result.
- Original decision: Defer diagnosis outside the B6 ownership migration. Candidate: 3 failed; verified base `87ad6b35`: the same 3 failed. Root cause remains UNKNOWN; do not attribute other full-suite failures to this control.
- Evidence: [B6 migration report](../evidence/b6-engine-holders-2026-11-11/report.md#full-suite-limitations-and-baseline-attribution).
- Owner: test-infrastructure maintainers; follow-up coordinated by agent-emergent-org-structure-refactor.

## KP-047 agent teleport 首版不做对端认证

- 决定：不修（首版，Allen 2026-11-12）；后续由 Zenoh ACL 拦截；核实 2026-12-14
- 核实依据：`src/mobe/core/engine/teleport/wiring/target.py:11-17` 仍明确保留无对端认证的 `_UNSIGNED_V1` 落地策略并引用 KP-047，`src/mobe/core/edge/services/tailnet/lifecycle/projection.py:268` 仍上报 `"zenohAcl": "not-implemented-0.5.5.1"`，未实现 Zenoh ACL 拦截。

- 现象：按 2026-11-12 的决定，teleport 的 `agent-teleport` Zenoh 入口不验证对端身份。Zenoh ACL 未实现（`zenohAcl: not-implemented-0.5.5.1`），key 与 payload 中的 node/host/owner 均为自报值。登记时 teleport 尚未实现，本条在入口合入 `dev` 后生效。
- 影响：mesh 内任一 peer 可以在目标 daemon 落地并启动其提供的 agent home；源 daemon 无法证明 prepare 返回的凭据加密公钥来自真实目标，冒充目标的 peer 可以收到 home 与随迁凭据。
- 规避：只在成员可信的 mesh 中使用 teleport。prepare 的 owner 比对只防误操作，不能当作访问控制。
- 原决定：不修（首版）。Allen 2026-11-12 决定先实现传输，后续通过 Zenoh ACL 拦截启动信息；keyspace 已按目标节点与操作类型分段，便于 ACL 过滤。
- 依据：[teleport handoff §6](../design/agent-teleport-handoff.md)。tailcat device 密钥不能签名，Zenoh 链路不携带可信对端身份。
- 负责人：Allen（决定）；teleport 与 zenoh-acl 维护者（后续）。

## KP-048 pytest worker 在 OrgFS 定时同步的 Zenoh 查询处原生崩溃

- 决定：待核实
- 核实依据：旧同步实现已替换，定时入口现见 `src/mobe/core/edge/adapters/storage/replicated_spaces/network/supplier_health.py:386`。需在双 worker 下复现并采集 Zenoh 原生栈，才能判定原崩溃是否消失。

- 现象：2026-11-12 至 11-13，用 CI 的分片命令（Python 3.12，`-n 2 --dist=loadfile --max-worker-restart=0`）跑同一份 417 个测试文件，`dev` `34273d9b` 4 轮中 1 轮、teleport 分支 8 轮中 5 轮出现 xdist worker 崩溃（`node down: Not properly terminated`）。留下栈的 3 次相同：`orgfs/network/supplier_health.py::_run_scheduled_sync` → `orgfs/network/sync.py::_sync_query` → `transport/zenoh/transport.py::query`，另一原生线程 `Segmentation fault`（无 Python 帧）。其余几次进程直接消失、没有栈。崩溃时正在运行的用例集中在 `tests/daemon/orgfs/mesh/test_orgfs_device_row_owner.py`、`tests/daemon/orgfs/purge/test_orgfs_purge_twonode.py` 与紧随其后的 `tests/daemon/provider_keys/service/flows/test_ipc_e2e.py`。`dev` 的 CI 运行 55811 也在同一 OrgFS 文件上出现过 worker 崩溃。
- 影响：所在分片整片判红，被打断的用例记为失败；与被打断用例本身无关。CI 不允许空提交重跑，只能等下一次真实提交。
- 规避：无可靠规避。只跑 `tests/daemon/orgfs` 或只重放崩溃前最后 12 个文件都不复现；需要完整分片才触发。不要为了变绿而跳过或隔离这些用例。
- 原决定：不在 teleport 工作内修。根因 UNKNOWN：未确认是 Zenoh 原生层在 session 关闭与查询并发时的缺陷，还是 OrgFS 定时同步在测试 teardown 后仍持有 session。teleport 分支上的发生率看起来更高，但样本小且两边文件集合差 11 个文件，不能据此归因；“去掉 teleport target 关闭时提前注销 query handler”的实验未消除崩溃（3 轮中 1 轮），已撤回。
- 依据：#2721 的 PR 正文与 CI 记录；本地对照运行的命令与轮次见该 PR。
- 负责人：OrgFS 网络同步与 transport 维护者；teleport 协调者负责在相关 PR 中引用本条。

## KP-058 provider-key HTTP 方法尚无 Contract Mock 示例

- 决定：已修复（v0.5.6，#233、#590）
- 核实依据：#233 为保留的登录、列举、登出方法补充契约示例。轮换方法已退役，#590 再移除三项旧授权方法。此结论仅覆盖示例缺口，未实测外部登录（`65d4cbcd4f`）。

2026-11-14 rebase：原集成分支编号为 KP-047；dev 已将该编号用于 teleport，故本条改为 KP-058，问题语义与状态不变。

- 现象：2026-11-12 的 `intg/gui-agent-journey` 在 dev `c9b2f33d` 上恢复 provider-key HTTP 暴露后，共有 109 个 HTTP 方法；其中 `user.provider.login/list/logout/rotate` 与 `agent.provider.allow/revoke/status` 没有 `x-mobe-examples`，Contract Mock 明确返回 `METHOD_NOT_FOUND`。
- 影响：这 7 个方法不能通过现有 Contract Mock 验收；它们已有 MethodSpec 与 HTTP binding，不能将此现象写成 daemon 方法缺失，也不能把纯前端合成 Key 成功当作后端 PASS。
- 规避：前端旅程使用明确选择的隔离 preview；现有后端语义通过隔离焦点测试验证。Mock 契约测试精确断言 7 个未覆盖方法及错误，继续校验其余 102 个示例，不扩大忽略范围。
- 原决定：待补示例与验收。用户要求先梳理前端旅程，再统一补后端/契约，本轮只恢复原 HTTP 暴露，不新增示例或业务方法。
- 依据：[集成记录](../design/gui-v0.1-method-plan-2026-11-13.md)、[用户旅程台账](../design/gui-v0.1-method-plan-2026-11-13.md)、`tests/daemon/contract_mock/test_mock_contract.py`。
- 负责人：GUI Agent 与 daemon request 维护者，后续按用户确认的旅程范围补齐。

## KP-059 GUI host 尚未开放完整初始化切换

- 决定：已修复（v0.5.5.5，归档 #2861、#2933）
- 核实依据：归档 PR #2861 补齐启动恢复，#2858 在原进程切换，#2933 删除 GUI 托管的引导路径。外部账号全旅程未复验（`9fa2d65c46`）。

2026-11-14 同步 dev：本分支历史编号 KP-048 与 dev 的 OrgFS/Zenoh 崩溃问题重号，现改为 KP-059；历史证据中的原编号保留。

- 现象：最新 dev `c917a2ba2d9a6a013ba21eccd079ce54142dc563` 的 `GuiRuntimeHost` 在 bootstrap 允许 `onboarding.device.ensure`，但 `onboarding.initialize` 仍 disabled；serving 禁用这两个 bootstrap 操作。ensure 成功只说明 deviceReady，不能说明 initialized。
- 影响：从空 home 通过 GUI 登录后，不能把“一键初始化并进入正常服务”视为已交付；单纯补按钮或放开 MethodSpec 不能代替启动 owner 的 quiesce/锁交接/generation migration/daemon ready/完成回执。
- 规避：前端预览明确使用隔离 mock；正式 GUI 检查整段方法可用性后才发写请求，只有 authoritative initialized + serving 才显示完成。不要自动改写初始化标记。
- 原决定更新（2026-11-12）：Owner 已明确授权真实接线。当前集成工作树补充 foreground lifecycle owner、HTTP 排空、连续锁移交、ready 回执和 GUI generation 重开；隔离真实 HTTP/daemon/Tailcat 循环已通过，身份提交为受控端口。外部账号注册/登录与人工全旅程仍 UNKNOWN，未将此项关闭。
- 现场补充（2026-11-13，`33ec5390e`）：4181 隔离演示环境使用 macOS 长临时目录，IPC socket 路径 110 字节；人工初始化在 ipc-server 阶段报 `AF_UNIX path too long`，backend 退出后 GUI supervisor 关闭页面服务。已将同一隔离环境迁到短路径（socket 48 字节），保留账号、设备与数据，真实 daemon ping 和 GUI health 恢复。后续普通 daemon 重启仍暴露恢复缺口：`onboarding.status` 返回 authenticated=true/deviceReady=true/initialized=false/phase=serving/nextActions=[initialize]，但 serving 不开放 initialize；旧 initialize 回执为 unknown。不能把重启/端口可访问视为初始化完成，不能改写回执。当前以用户显式退出本机登录→重新登录→初始化重新进入引导；本次人工循环待验证。后续需定义跨进程失败恢复和页面提示，不能直接放开 serving initialize 或自动重放写请求。证据见 [4181 恢复记录](https://code.hyprial.com/HyprialOS/hyprial/src/commit/51f7efd1898251e5ac04ca331a9514c8cca2e51d/docs/notes/gui-demo-4181-recovery-2026-11-13/README.md)。
- 依据：`src/mobe/core/app/application/onboarding/gui_host.py`、`service.py`、`runtime.py`；[统一旅程对账](../design/gui-v0.1-method-plan-2026-11-13.md)。最新 dev 39 个 host/gateway 测试 PASS 只证明已声明的边界。
- 指针（2026-11-15）：跨进程未知回执的自动恢复在 [daemon 先行设计](../design/daemon-first-init-login-decoupling-2026-11-15.md) 的 Z-3 中安排（serving 启动完成当前 owner 的非终态 initialize 回执，待 owner 决定 OD-Z4）；GUI 子进程内嵌 daemon 的问题见 KP-064。本条状态不变。
- Z-3 实现（2026-11-16，owner 决定：serving 启动自动补完，不改契约）：`lifecycle/recovery.py` 在 serving 就绪后于独立线程中完成当前 owner（identityMode 为 casdoor）的 promoting/unknown initialize 回执；owner 已提交但设备未登记或 initialize 从未开始时，daemon 内部完成设备登记与 initialize。`device.ensure` 与 `initialize` 仍只对 bootstrap 外部调用者开放，`request_catalog`、OpenAPI 未改动。任何异常只记日志、不改状态、不阻塞 serving 与 ready；失败后 `onboarding.status` 仍为 `initialized:false`/`deviceReady:false`，下次 serving 启动重试（同进程内不重试）。另一 owner 的回执与设备记录不被触碰；`accepted` 回执被跳过（状态机不允许 accepted→completed，日志重整已将死写者的 accepted 转为 unknown）。
- Z-3 实测（2026-11-16，native 引擎、隔离 home、`tests/integration/daemon_recovery`，受控身份与受控 provisioner，三次连续运行均 4 passed）：promoting 被杀→重启 initialized、回执 completed：PASS；authenticated 之后 initialize 之前被杀→重启自动补完（device ready、initialize completed），外部调用 `onboarding.device.ensure`/`onboarding.initialize` 仍返回 `CALLER_NOT_AUTHORIZED`：PASS；provisioner 失败→状态如实、下次启动重试成功：PASS；kill 后 owner 被改写→回执未被触碰：PASS。移除恢复启动后前三行红。真实 issuer 与真实 Tailcat sidecar 未接触：BLOCKED（需公网 issuer 与已构建 sidecar；该路径不得在测试中伪造）；损坏的操作日志无法在真实进程中单独驱动（serving 装配本身先打不开日志而拒绝启动），仅有单元覆盖。
- Z-3 复核后实测（2026-11-16，Python 3.12，`tests/integration/daemon_recovery` 三次连续均 6 passed；与 `daemon_lifecycle` 在不回收子进程的父进程下同跑 30 passed）：新增“账号切换后 kill→重启为新 owner 自动补完，上一 owner 回执逐字段不变”与“failed initialize 回执→重启后重新 initialize、旧回执不变”两行 PASS，owner 被改写一行改为等待恢复的 `recovery-finished` 记录而非固定 sleep，且现在为新 owner 自动补完。移除修复后这三行红。真实身份 issuer 与真实 Tailcat 仍为 BLOCKED。
- 残余（见 KP-091）：恢复在 provisioning 期间若发生 logout，设备记录可能被写入已登出的 owner（低严重度，见该条）。
- Z-3 复核修正（2026-11-16，三项验证发现）：(F1) `auth.logout` 从不删除 `device.json`，账号切换后该记录属于上一 owner；恢复不再跳过，而是与 bootstrap `device.ensure` 一致，经同一 `TailcatDeviceProvisioner` 为当前 owner 重新登记（沿用旧 device id、重写记录），随后 initialize；其他 owner 的回执仍不被触碰，provisioning 后重读 owner、变化即中止。上文“另一 owner 的……设备记录不被触碰”对设备记录一项由此作废。(F2) 仅有 failed/cancelled 的 initialize 回执（例如 `run_daemon` 在应用工厂抛错时写 failed）现在会以新 operation key 重新 initialize，旧回执不改动。(F3) 恢复只在当前 owner 于恢复 surface 上的 failed/unknown 设备回执少于 8 条时才写失败回执；超过后仍每次启动尝试 provisioning、失败只记日志、成功才补写 begin+ready，日志不再随重启循环无界增长，上限与记录不删改。
- 负责人：daemon onboarding/GUI 启动装配维护者；GUI 集成维护者负责门槛与状态投影。
- 状态变化（2026-11-19）：已修复，代码在 dev。本条的现象（GUI host 的 bootstrap 允许 `onboarding.device.ensure` 而 `onboarding.initialize` 仍 disabled）属于已删除的 GUI 托管 bootstrap：Z-6b（#2933）删除了它，`mobe gui` 的 GUI 子进程不再 promotion、不取锁，登录与 initialize 在 daemon 进程内完成，同一进程从 bootstrap 进入 serving（Z-2 #2858）；跨进程的 promoting/unknown initialize 回执由 Z-3（#2861）在 serving 启动时补完。未验证：真实身份 issuer 与真实 Tailcat sidecar（BLOCKED，需公网 issuer 与已构建 sidecar），macOS 与原生壳（UNKNOWN），浏览器全旅程（UNKNOWN）。残余见 KP-091 与 KP-094。
- 本次恢复结果（2026-11-13T02:33:37Z）：短路径环境经用户操作后，真实 HTTP status 返回 authenticated=true/deviceReady=true/initialized=true/phase=serving/nextActions=[]，当前 initialize 回执 completed；auth.logout 为 available。4181 当前初始化完成，恢复状态 PASS；这不关闭跨进程 unknown 回执的自动恢复缺口，也不代表新账号注册、退出后重新登录等全部场景本轮重测完成。脱敏响应见 [历史证据](https://code.hyprial.com/HyprialOS/hyprial/src/commit/51f7efd1898251e5ac04ca331a9514c8cca2e51d/docs/notes/gui-demo-4181-recovery-2026-11-13/ready-observation.json)。

## KP-049 GUI 自动升级只有状态查询，暂无配置入口

- 决定：已修复（2026-12-15）。[daemon 与契约 #935](/../../pull/935) 和 [GUI 设置 #939](/../../pull/939) 落实新的产品决定，取代 2026-11-12 的暂缓安排。
- 使用方式：从用户头像菜单进入「设置 → 应用设置 → 更新」，脚本安装可选择更新轨道、开关自动升级。轨道由同一安装的所有配置目录共享，下次升级生效，不自动降级。开关只作用于当前配置目录。开发者安装按原安装方式手动更新（见 KP-251）。
- 验证：隔离的 `mobe gui` 与 `mobe gui dev` 连接真实测试 daemon，以临时 wheel 元数据及安装回执验证单项写入、刷新持久化、CLI 换轨与开关读回。开发者 checkout 只读。未执行实际升级或降级。回执不明时先刷新，页面不会自动重发。
- 依据：`autoupdate.status`、`autoupdate.configure`、`gui/src/features/settings/impl/updates/UpdatesView.tsx` 和 [升级轨道指南](../guides/upgrade-tracks.md#自动升级)。
- 原现象（2026-12-14 核实）：GUI 只能查询调度和开关状态，设置自动升级需通过 CLI。2026-11-12 决定登记问题并暂缓 GUI 配置。
- 负责人：GUI 设备页及 daemon 自动升级维护者。


## KP-050 macOS 上 Playwright 缓存脚本的 Linux 测试失败

- 决定：保留 Linux CI 配置，待跨平台核验；核实 2026-12-14
- 核实依据：`gui/tests/playwright-cache.test.mjs` 与 `scripts/ci/ci-playwright-cache.sh:118` 仍在，脚本第 118 行仍无条件调用 `dpkg --print-architecture`，在无 `dpkg` 的 macOS 上执行 `npm test` 仍必触发 12 项失败。

- 现象：2026-11-12 的 GUI `npm test` 中 `playwright-cache.test.mjs` 有 12 项失败，全部停在 `dpkg --print-architecture failed`；当前环境为 macOS。
- 影响：本机不能把 GUI 全套记为 PASS；不影响使用已安装 Chrome 运行独立浏览器验收。
- 规避：保留失败结果、不加 skip；GUI 产品相关测试和 Chrome 验收分别报告。
- 原决定：本轮登录/设备任务不修改 Linux CI provisioning。以 HEAD `3a223760a0a585ca0b0a46a89b34ecfdb4eca3da` 的原始测试、脚本、lockfile、workflow 在同一 macOS/dependency 下复跑，同样 12 FAIL / 4 PASS / 1 SKIP。未把首次不完整基线副本的 3 个缺文件错误计入该归因。
- 依据：[登录前置证据](../notes/gui-login-access-2026-11-12/README.md)。
- 负责人：GUI CI/测试基础设施维护者。

## KP-051 adapter 旧 CLI 测试直接构造空 Typer 入口

- 决定：已过时（绑定测试已退役，归档 #3119）
- 核实依据：归档 PR #3119 移除旧 adapter pin 接口及其直接构造 Typer 的测试（`33e8363410`）。

- 现象：2026-11-13 Agent 配置验证中，`tests/daemon/application/adapters/test_daemon_adapter_pin.py`
  的四个 `test_cli_*` 报 `RuntimeError: Could not get a command for this Typer instance`。
- 影响：相关 Python 焦点集合 504 PASS / 4 FAIL，不能报告集合全绿；同轮独立 daemon+HTTP 的
  adapter.list/pin/unpin 往返通过。没有证据表明 HTTP 绑定受此测试入口问题影响。
- 原决定：本轮不改后端或历史 CLI 测试；后续迁移测试到当前 CLI 装配入口核对。本轮后端及该测试文件均未修改。
- 规避：单独报告真实 HTTP 结果与四项失败，不用删测试或 skip 掩盖；日志 `/tmp/gui-agent-config-backend-005.log`，
  汇总见 [历史证据](https://code.hyprial.com/HyprialOS/hyprial/src/commit/51f7efd1898251e5ac04ca331a9514c8cca2e51d/docs/notes/gui-agent-config-2026-11-13/verification-001/README.md)。
- 负责人：GUI lifecycle 开发线（codex-gui-orgs-review）记录，CLI 测试维护时处理。

## KP-052 GUI 创建页的 provider 范围不等于完整启动组合

- 决定：已过时（旧创建页已删除，#569）
- 核实依据：#569 删除旧 Agent 创建和详情页面，原 `startCreatedAgent` 路径已退役。新版组合仍需独立验收（`3dee37151b`）。

- 原始现象：`ContactsPage.tsx::startCreatedAgent` 对 Claude/Codex 提交空 model，mobe provider 却要求 vendor/model；Codex 默认 file 凭据模式要求 agent-owned auth.json，共享 Key 环境授权不会安装该文件；Pi 文件导入只验文件集合、不转换 Claude/Codex 格式。
- 影响：创建记录成功或兼容 provider 可选，不能保证凭据可用、启动就绪和真实回复。共享 Key 正式装配另受 KP-030 阻断。隔离启动探针还观察到 Claude 泛化 HARNESS_START_FAILED、Codex 不兼容 provider 请求 15 秒超时；后者根因及最终启动结果 UNKNOWN，不归因于厂商认证。
- 规避：当前真实 HTTP 已验证创建记录和各自原生文件安装；完整运行尚不作为可用结论。预览可继续整理，禁止合成成功回执掩盖正式失败；启动结果未知时不重发写操作。
- 进展：已取消创建时自动启动；配置后显式保存并启动；Hyprial/Codex DeepSeek 参数预检、自定义入口禁用、Codex 共享 OpenAI Key 排除、Key store 不可用时阻止写入均已加入。2026-11-14 原生 Auth 清单已通过 `agent.provider.auth.list` 接线并独立审核。Pi 新增显式 cwd/approve 后，真实 HTTP 与 Chrome 启动通过，身份/模型服务受控；基础对话因隔离用户无回复路由仍未通过，厂商认证未知。不合成 Auth 版本关联启动状态。 2026-12-10：`agent.provider.auth.list` 已删除，原生 Auth 清单随之退役（调用返回 `METHOD_NOT_FOUND`）。
- 原决定：保持部分修复；正式 Key 装配、真实模型响应和失败恢复仍需独立验收，不走环境变量或 CLI 旁路。前端及 mock 通过不关闭后端缺口。

## KP-053 GUI legacy live 测试偶发等待查询按钮超时

- 决定：已过时（旧聊天页已退役，#569）
- 核实依据：#569 删除旧聊天页和 legacy live 用例。发送恢复改由 `gui/tests/chat-channels/chat-send-recovery.test.tsx` 覆盖（`f8e13b3e22`）。

- 现象：2026-11-13 全量 GUI 首轮中，`tests/live/live-pages.test.tsx` 的 unknown-result lookup 用例在默认等待时间内未找到“查询原消息结果”；同树单独复跑及随后全量复跑均通过。
- 影响：首轮为 2092 PASS / 13 FAIL / 2 SKIP；随后全量 2093 PASS / 12 FAIL / 2 SKIP，剩余 12 项均为 KP-050。首次失败保留，不记作 PASS。
- 原规避/决定：暂不改 legacy controller 或放宽断言；再次出现时采集发送按钮可用性、请求记录和控制器时间线。根因 UNKNOWN，不能据此认定真实聊天失败或已修复。
- 依据：[历史验证结果](https://code.hyprial.com/HyprialOS/hyprial/src/commit/51f7efd1898251e5ac04ca331a9514c8cca2e51d/docs/notes/gui-agent-detail-polish-2026-11-13/RESULT.json)。
- 负责人：GUI lifecycle 开发线。
- 依据：[启动组合核查](https://code.hyprial.com/HyprialOS/hyprial/src/commit/51f7efd1898251e5ac04ca331a9514c8cca2e51d/docs/notes/gui-harness-credential-matrix-2026-11-13/README.md)，基线 7af55eb9；HTTP 探针失败、成功子集和本地 SDK 格式测试分别保留。
- 负责人：GUI lifecycle 开发线（codex-gui-orgs-review）；provider-key 装配与信任边界由后端线共同核对。

## KP-054 GUI 历史浏览器总门与当前起点不一致

- 决定：已修复（v0.5.5.5，归档 #2727）
- 核实依据：归档 PR #2727 将浏览器测试的起点与当时的旅程夹具对齐。后续向导退役见 KP-055（`9320ce4a1d`）。

- 现象：2026-11-13 清理前 `51f7efd18` 与清理后运行 `dev-product-parity-browser.mjs` 的 760px 产品矩阵，均等待默认 Squire 输入、创建 Agent、组织子导航和旧“连接”菜单超时；当前默认起点已收敛为登录/初始化空状态，菜单为“Agent 设置”。总门仍按旧场景断言。
- 影响：该历史总门不能作为当前旅程通过的证据；本轮总门 1 PASS / 11 FAIL，后续部分用例另有服务响应失败，未把其根因归入全部选择器问题。单矩阵前后对照确认上述四处超时既存。
- 规避：按 logged-in-init 显式入口独立验证共享组件；本轮 Chrome 的 development/dist-parity × 375/1440 四次凭据清单、创建、Auth 移除与空状态检查通过，无业务网络请求。
- 原决定：用户明确暂不处理四步引导，本轮保留引导实现及旧验收脚本，不删失败断言、不改变产品流程；后续同步场景和验收契约再关闭。真实后端未由这组浏览器结果验收。
- 依据：清理前后同命令对照及本 PR 验证结果；原始临时日志不入库。
- 负责人：GUI lifecycle 开发线。

2026-11-14 验证更新：在 `f280850` 产品代码上复跑 760px product matrix，复现上述四处超时。
本轮只对齐测试：业务操作明确使用已登录、有 Agent 的归档输入；菜单使用“Agent 设置”；
归档选择验证新窗口打开且不替换当前旅程；开发工具检查先等待异步挂载完成。
未修改四步引导实现，也未删除引导断言。修改后的真实 Chrome 双入口浏览器门 12/12 PASS，
含 375/760/1440 三个宽度的产品操作与四步引导；远端 GUI job 是否通过仍独立核对。
日志 `/tmp/gui-ci-current-parity-browser.log`（修改前）、`/tmp/gui-ci-parity-sync-green.log`（修改后）。

## KP-055 历史 linked-journey 引导等待偶发超时

- 决定：已过时（四步向导已退役，#569）
- 核实依据：#569 移除原四步引导，旧步骤的等待条件不再适用（`2f16bfb2ba`）。

- 现象：2026-11-13 全量 GUI 2101 PASS / 13 FAIL / 2 SKIP 中，除 KP-050 的 12 项外，J6 在首次设置辅助流程等待“初始化当前设备”超时；8 文件焦点中 J5 改为等待“下一步”超时。
- 影响：本轮全量不记 PASS；未证明真实账号或设备流程失败，也未证明不存在时序问题。
- 规避：清理前后分别单 worker 运行 linked-journey + dev-tools-floating，均 31/31 PASS；保留初次失败记录和范围，不用重跑结果抹去失败。
- 原决定：根因 UNKNOWN；与四步引导一起后续处理，本轮不放宽超时或改引导逻辑。
- 依据：本 PR 的完整与焦点测试汇总；临时日志不入库。
- 负责人：GUI lifecycle 开发线。

## KP-056 macOS 原生壳的共享登录入口未注入系统浏览器能力

- 决定：待核实（#1301 已接入系统浏览器能力，安装包真实登录点击与回跳未测）
- 核实依据：新壳在 `clients/native/src-tauri/src/main.rs:333-339` 处理异源窗口。需在 macOS 桌面点击登录按钮，确认实际登录入口调用系统浏览器并完成回跳。

- 现象：用户报告安装包点击登录及“打开登录页”均无浏览器。核对含 #2742 的 dev `46a29ba48`：
  共享页面使用 `window.open`/`target=_blank`，原生主窗口 `on_new_window` 返回 Deny，
  `createConnectedGuiCapabilities` 未提供已有的 `openAuthorization` 能力。
- 影响：HTTP 授权操作即使已受理，原生用户也可能无法打开授权网站；不是 Casdoor 注册结果的证据。
  本次为源码路径核对和用户现场描述，尚未独立重现安装包。
- 规避：本轮先用隔离 Web launcher 完成真实账号验收；不放开任意 WebView 新窗口或绕过可信 URL 边界。
- 原决定：本轮不顺带修改打包实现。打包线接入受限的系统浏览器打开能力，GUI 线复用共享页面已有端口；
  自动打开和手动重试均复测。仅安装 opener plugin 不等于页面已调用或获得权限。
- 依据：`clients/native/src-tauri/src/windows.rs`、`power_pack/mod.rs`、主窗口 capability，
  `gui/src/app/capabilities.tsx`、`features/account/impl/useAccountSettings.ts`、
  `features/onboarding/impl/AccountProgressPanel.tsx`。
- 负责人：原生打包线；GUI lifecycle 线配合能力注入和共享页面回归。
- PR 6c（2026-11-16）：上文“依据”所列文件属于已删除的旧壳。新壳（#2840）没有 IPC 与 capability：
  `on_new_window` 把其他源的 `http(s)` 地址交给系统浏览器，其余（含 `about:blank`）拒绝，
  共享页面因此走链接回退。6c 的自动冒烟不能点击，登录点击是否打开系统浏览器**未实测，仍为 UNKNOWN**；
  需要有屏幕的会话里人工点击一次。
- #1301（2026-12-19）：原生壳在 macOS、Windows、Linux 都注入 `window.mobeNativeShell`，
  其 `openAuthorization(url)` 经被拒绝的 `http://mobe-shell.invalid/` 导航通道交给壳，
  壳只放行 `https`、无 userinfo、非记录同源的地址（不设域名白名单），
  用系统浏览器打开并把真实结果回写页面；共享 GUI 据此组合 `openAuthorization`，登录时不再预开
  `about:blank`，每个授权自动打开一次，「打开授权页」改为原生按钮（重启后恢复的登录也可用）。点击外链的交接同一通道，
  不再只限 macOS。普通浏览器保持原样。实测见 PR：macOS 原生壳隔离探针页 PASS（授权打开、拒绝、
  链接交接到系统浏览器）；屏幕锁定，真实组件的可信点击与安装包登录回跳仍为 UNKNOWN，
  Windows/Linux 运行时 UNKNOWN。#906 的 macOS 点击修复首个包含版本为 v0.5.6.2，此前的桌面壳没有。

## KP-057 dev 46a29ba48 的既有验证失败阻断 GUI 集成 CI 判定

- 决定：待核实
- 核实依据：`b079ed3849` 处理了生命周期夹具的一项缺口，未覆盖原报告的整组失败。需把原 38 个失败节点和架构发现逐一映射到现行检查并复核。

- 现象：2026-11-14，在干净 worktree、Python 3.12、短临时路径复跑 GUI 分支上一轮失败所在文件，
  dev `46a29ba48a23054408106816cc6e4d967e7e2391` 为 360 PASS / 38 FAIL / 5 SKIP。
  失败覆盖 CLI inventory/post-install、原生转发/清单、凭据导入边界、Claude 上下文窗口、
  协议错误码常量、发布快照检查及 macOS 上的 Linux uv 下载测试。
  这是具体失败集合在 dev 的复现，不代表每项根因已确定，也不能推广到候选的全部失败。
- 影响：全量测试不能记 PASS。daemon request 架构门在 dev 与 GUI 候选 `f280850` 都报告相同的
  7 项原生 setup/checkpoint/process 发现；相关源文件在候选中无差异。
  独立的 daemon-lifecycle 契约 runner 也在两树同样因缺少 `actor_host` 失败。
- 规避：固定 SHA、清洁环境、独立工作树对照精确 nodeid；本轮新增回归先修，再分别报告继承失败、
  环境限制与未归属项。门中的 base-growth 比较例外清单，不能据其名称认定当前分支新增。
- 原决定：不在 GUI 清理中改写原生/CLI 断言或扩大架构 baseline；所属模块需核对后修复。
  远端 checks / cli-help-inventory 失败日志尚未取得，本地复现不能直接作为远端根因。
- 依据：本地 `/tmp/gui-ci-py312-base-attribution.log`、`/tmp/gui-ci-base-daemon-gate.log`、
  `/tmp/gui-ci-final-daemon.log`、`/tmp/gui-contract-base-lifecycle.log`；进度与后续结果维护在
  `docs/design/gui-v0.1-method-plan-2026-11-13.md`，原始证据不入库。
- 负责人：GUI lifecycle 线维护归属和候选回归证据；原生、CLI、CI 与发布各模块修复尚待协调。

2026-11-14 归属补充：候选 `f280850` 全量 27212 PASS / 101 FAIL / 4 ERROR；该轮工作树缺少
本地 venv/GUI 依赖且使用路径别名，存在验证环境问题。补齐后对失败所在文件和未收集模块复跑
742 PASS / 35 FAIL / 6 SKIP，35 个失败 nodeid 均已在上述固定 dev 失败集合中；额外 66 项与
收集错误消除。候选未因此获得全量 PASS。远端 `754e29c60` GUI push/PR 均通过，Python checks
及 CLI inventory 仍失败；具体远端日志仍未取得。原始复跑记录为 `/tmp/gui-ci-prepared-failures.log`。

## KP-060 四步引导浏览器验收等待旧按钮颜色超时

- 决定：已过时（引导脚本已删除，#569）
- 核实依据：#569 删除旧向导和 `dev01-onboarding-browser.test.mjs`，原按钮颜色等待不再运行（`2f16bfb2ba`）。

- 现象：指定系统Chrome后，`dev01-onboarding-browser.test.mjs` 在 `assertLayout` 等待主按钮颜色 `rgb(26, 22, 32)` 超时。
- 影响：7d204415b全量GUI为2142 PASS/13 FAIL/1 SKIP，其中12项是KP-050，此项额外失败；不记GUI全绿。
- 依据：相同命令在合并前e808f9a和合并后7d204415b均失败，选择器和断言相同；两头GUI产品无差异。日志 `/tmp/gui-e808-fourstep-browser.log`、`/tmp/gui-dev-sync-fourstep-browser.log`。
- 原决定：按用户明确要求暂缓四步引导；后续核对共享token与视觉基线，不删除断言或放宽超时。
- 规避：当前登录/初始化→Pi创建/启动/Chat导航另以真实隔离HTTP/浏览器验证；不以该主线PASS覆盖引导失败。
- 负责人：GUI lifecycle开发线。

## KP-061 云工作机并发全量 pytest 的中断与基线归因限制

- 决定：待核实
- 核实依据：#59 已修复 Lark 关闭路径，无法解释原全量中断的其他失败。需在同等资源限制下保留各分片退出原因和未完成节点。

- 状态更新（2026-11-27）：Lark shutdown 中 `completion()` 在 actor 已关闭后继续重试、占住 pending custody 的问题已由 PR `#59` 修复，提交 `441f5140f2`，标题为 `fix(lark): stop retrying completions after actor closure`。该修复覆盖本条登记的 `test_shutdown_reports_blocked_process_stop_until_custody_releases` failure item。
- 状态更新（2026-12-19，#1326）：仅就 `test_assertion_failure_still_closes_owned_daemon_application`，按 PR #897 提交 `32f2dda2b58c42030897794d2644c9caf33a5d24` 中 `docs/notes/kp-061-daemon-application-cleanup-2026-12-15.md` 的测量与修复计划让父进程经 `MOBE_TEST_LARK_WARMUP_SKIP_PROBE` 指名临时探针，`tests/conftest.py` 仅在该探针是唯一位置参数时省去 Lark WebSocket 预热；真实关闭、FD 复查和 30 秒上限保留，探针另断言子进程未加载 `lark_oapi.ws`。本机 macOS arm64 串行各 6 次：子进程墙钟中位数 5.685 秒降至 2.415 秒，12/12 PASS；探针注入持有的文件描述符后仍报 `ERROR at teardown` 与 `test leaked 1 file descriptor(s)`，外层失败。Linux CI 负载下的超时次数尚未观测（UNKNOWN），本条其余项不受影响，决定仍为待核实。
- 现象：2026-11-14，在当前 4 核 / 16 GiB 云工作机上，daemon request 的四个独立候选全量 `pytest tests/` 诊断运行并发且均在完成前中断。固定候选 `60a37624e`（service）记录 3926 PASS / 9 FAIL / 1 ERROR / 5 SKIP；`a30e98556`（identity）3988 PASS / 4 FAIL / 5 SKIP；`d5d27cad0`（network）1931 PASS / 3 FAIL / 1 ERROR / 3 SKIP；`c1c9812ab`（routine）896 PASS / 5 FAIL / 1 ERROR / 3 SKIP。这些是中断时的部分计数，均非完整套件结论。Service/identity 中的 `tests/daemon/contract_mock/error_data/test_catalog.py` 参数化失败和 `test_mock_contract.py::test_the_real_registered_method_projection_loads_and_serves_success` 与新增声明未同步 mock 测试有关；共用测试修复已由 #2780 合入，基线与修复候选各 555 PASS，独立 service+routine 组合 562 PASS、identity 组合 560 PASS。network/routine 的历史全量在该段之前中断，不能将焦点通过写成那些全量通过。
- 固定基线对照：在未改产品的 `2a494edccdee0135b0a4dbb6fd7f7cf755b803f0` 独立 checkout，使用已安装锁定依赖，仅对四轮中其余去重的 11 个失败 nodeid 做一次 `uv run --frozen pytest -q`，得到 5 PASS / 6 FAIL / 1 teardown ERROR（88.70 秒）。同一 nodeid 且同类症状的六项如下；它们在此控制中不能归因于上述新增 MethodSpec：
  - `tests/daemon/adapters/qq/test_token.py::test_token_stop_cancels_and_joins_background_task`：后台任务未全部完成，继发 `store.sqlite`/wal/shm 三个 fd 泄漏 teardown ERROR。
  - `tests/daemon/application/supervision/test_daemon_exit_backstop.py::test_rearm_supersedes_old_timer_and_new_timer_still_fires`：8 秒子进程 TimeoutExpired。（2026-12-22，#1837：上限改为 60 秒。390 次实测中兜底都按时触发，子进程启动最长 12.8 秒；当时那次失败的启动时间没有记录，原因为推断。）
  - `tests/daemon/channels/adapters/test_review_e1c.py::test_pi_unsupported_cache_expires_on_new_daemon_epoch`：测试明确报 `Pi protocol rig unavailable; report BLOCKED, not PASS`。
  - `tests/daemon/application/composition/application/test_daemon_application_test_cleanup.py::test_assertion_failure_still_closes_owned_daemon_application`：30 秒子进程 TimeoutExpired。
  - `tests/daemon/adapters/lark/identity/authorization/test_process.py::test_host_crash_stops_a_worker_blocked_in_sdk_io[bound]` 与 `[disabled-control]`：8 秒内未观察到 stand-in 的 hung 事件。
- 待归因：其余五项在该次基线焦点控制 PASS，但曾在候选并发全量中 FAIL：`tests/daemon/attach/test_attach_errors.py::test_attach_refuses_invalid_arguments[params5]`、`tests/daemon/adapters/lark/identity/scopes/throttle/test_throttle.py::test_throttle_claim_is_atomic_across_processes`（候选另有 teardown ERROR）、`tests/daemon/application/composition/runtime/test_daemon_runtime.py::test_supervisor_status_reports_the_process_owned_dsh_endpoint`、`tests/daemon/adapters/lark/actors/actor_domain/shutdown/test_shutdown.py::test_shutdown_reports_blocked_process_stop_until_custody_releases`、`tests/daemon/adapters/lark/identity/authorization/test_process.py::test_real_hung_sdk_is_cancelled_and_reaped`。一次基线绿既不证明这些是候选回归，也不证明它们在重负载下属于基线；归因 UNKNOWN。
- 另项环境证据：service 关联测试 `tests/integration/service_connect/test_service_connect_integration.py::test_real_ipc_socket_routes_service_request_to_manager` 在候选与同依赖的固定基线均因创建 `/private` 得到 `PermissionError: [Errno 13] Permission denied`；本 Linux 容器无该 macOS 路径。该单测是 FAIL，其他 `/tmp` 隔离 socket 焦点通过不能替代它。`contract/daemon-lifecycle` 的 `ValueError: actor_host is required` 已在 KP-057 记录并于 network 候选与无相关产品改动的对照树复现，不在本条冒充新问题。
- 影响：四个候选均不能报告全量 pytest PASS；历史 mock 测试失配已由 #2780 修复并取得焦点结果；其余五项归因仍为 UNKNOWN，需以固定候选/基线的同条件结果判定。中断、skip 或焦点通过不能抵销实际 FAIL/ERROR。
- 规避：继续用隔离 home/socket/cache 和固定 SHA；已由 #2780 修复并实测相关 mock 断言；针对未归因 nodeid 在相同资源负载下对照 base/head，不并发启动新的整套 full 以争夺 4 核 / 16 GiB。保留 `/private` 和外部 Pi rig 的环境拒绝，不以未说明的路径替换或 skip 冒充原测试通过；独立跨平台测试修复须保留原失败证据与相同隔离断言。发布前按适用门重新取得完整结果或明确 BLOCKED。
- 原决定：本轮登记验证限制，根因按项 UNKNOWN；不扩大 baseline、不改已存在测试断言以获得绿。QQ/SDK/进程时序与 runner 环境由相应维护者后续排查；新增 MethodSpec/mock 测试失配已由 #2780 修复；修复后完整候选全量仍须实测。
- 依据：`/workspace/work/w1-service-full-60a376.log`、`/workspace/work/w2-full-fixed-a30e985.log`、`/workspace/work/w2-network-full-pytest.log`、`/workspace/work/w1-routine-full-c1c981.log`、`/workspace/work/acceptance-base-remaining-failures.log`、`/workspace/work/w1-service-base-private.log`、`/workspace/work/w2-network-isolated-contract.log`、`/workspace/work/w2-network-contract-baseline.log`。登记基线 `25835754bab1994d1559fd97b9537ec86b21e7ef` 中最大编号为 KP-060；上述日志是当时工作区证据，跨环境不保证保留，本条列明固定 SHA、nodeid 和实际结果供复现。
- 负责人：Allen（协调）；Codex 实施线（mock 修复与固定候选复验），各测试基础设施/领域维护者（对应基线项）。

## KP-062 fs purge plan 无效目标未输出 JSON 错误信封

- 决定：已过时（清理计划命令已删除，#74）
- 核实依据：#74 精简 OrgFS，删除了 `orgfs.purge_plan` 及对应的 CLI 命令，保留的空间清理入口不再生成旧计划（`4f63c183c9`）。

- 现象：隔离执行 `uv run python -m mobe.cli org fs purge plan space-1 not-json --json`，以及把位置参数 `not-json` 换为 `'[1]'`，均退出 1、stdout 为空，stderr 有对应 `CliError` 信息和 Python traceback，而不是单个 JSON 错误对象。`targets_json` 是位置参数，不是 `--targets`。使用独立临时 HOME、MOBE_HOME、HARNESS_STATE_DIR 并设置 `MOBE_NETWORK_ISOLATED=1`（不证明 OS 网络隔离）；未访问真实 daemon 或凭据。
- 影响：无效输入违反 CLI 的 `--json` stdout 错误信封约束，并向调用方显示 traceback。此探测没有验收有效 purge 行为；不能以此推断该功能整体可用或不可用。
- 规避：对无效输入没有经过验证的规避；调用方可先提供 JSON 对象数组，但是否满足全部业务约束仍由产品校验。
- 原决定：待修，由 CLI 输出 / OrgFS 命令维护者单独处理；词汇登记切片不改产品行为。不得用放宽输出断言或伪造成功来关闭。
- 依据：产品源码未变的父 `837eaad9d` 与仅调整词汇台账的候选 `7484087aa`，两输入均得到 `exit 1, stdout_empty True, stderr_message True, stderr_traceback True`。原始隔离探针为当时工作区 `/workspace/work/inventory-scratch/fs-probe.py`；独立 Typer 测试入口的三项失败另归 KP-020，不将两种不同现象合并。
- 负责人：CLI 输出 / OrgFS 命令维护者（待具体指派）。
- 状态更新（2026-11-25）：已关闭。OrgFS 改为只保存当前状态的精简实现后，全网内容清除连同 `org fs purge plan`、`org fs purge status`、`org fs purge unban` 一起删除，本条描述的命令已不存在；保留的 `org fs purge run` 不接受目标列表参数。见 `docs/guides/migration-orgfs-minimal.md`。
## KP-063 GUI 产品代码仍保留 `/api/reference/*` 默认路径，但已无产品宿主提供

- 决定：已修复（v0.5.5.5，归档 #2870）
- 核实依据：归档 PR #2801 移除旧请求路径，#2870 完成门禁清单收尾（`e9ceb49dcd`）。

2026-11-14 rebase：本条在 PR 1b 原分支编号为 KP-049；#2727 合入后 dev 已将该编号用于自动升级配置入口，故改为 KP-063。GUI 启动方式收拢设计第 5 节中的“KP-049”指本条。

- 现象：`createHttpAgentProviderApi`（`gui/src/features/agent-provider/impl/api/index.ts`）、`createHttpDiagnosticApi`（`gui/src/features/settings/impl/diagnostic/api.ts`）默认指向 `/api/reference/live`；`gui/src/dev/mock/agent-provider.ts` 指向 `/api/reference/mock-<scenario>`。PR 1b 删除 reference 启动方式后，这些路径只在 `gui/tests/reference/gui-host.mjs` 的测试宿主中有应答。（`createHttpHostsApi` 所在的 `hostsApi.ts` 已随设置与账号区的无引用代码一并删除。）
- 影响：`MOBE_GUI_DEV_PREVIEW=1 npm run dev` 的 Agent provider 场景请求得不到 Contract Mock 应答（删除前同样需要手工配置 `MOBE_GUI_REFERENCE_CONFIG`）；正式入口经 daemon request，不经过这些默认路径。
- 规避：浏览器验收经 `gui/tests/reference/gui-host.mjs` 启动；不要把这些默认路径当作可用后端。
- 原决定：已修复（2026-11-16 关闭，见本条末尾）。历史：部分已修复（PR 1d、PR 1e 第一段，2026-11-14，未发版）。余下各项由 PR 1e 后续各段删除，存量逐条登记在 `scripts/ci/gui-request-paths-ledger.json` 的 `pending`，该清单只减不增（对基线分支比较）；清空时关闭本条。
- 依据：GUI 启动方式收拢设计（2026-11-14）第 4.2、5、6 节；PR 1b 正文。
- 负责人：GUI 启动收拢各 PR 负责人。
- 已修复（PR 1d）：删除 `createHttpHostsApi`、`createHttpDiagnosticApi`、`createHttpAgentsApi`；`createHttpAgentProviderApi` 不再有默认路径（调用方必须显式传入）。`/api/gui/v1/live` 与 `/__gui/auth/*` 的客户端及宿主已由 #2727 删除。
- 已修复（PR 1e 第一段）：删除 `HttpStubOperations` 与 `/api/gui/v1/not-wired` 路径常量（占位端口先改为进程内拒绝，随后整体删除，见下一条）；删除无调用方的 `createHttpAdapterStatusApi`、`createHttpMessageReadApi` 与 `runtime/backend-endpoint.ts`；会话状态轮询并入 `app/backend/browser-session.ts`。`gui/tests/unserved-host-paths.test.mjs` 由门禁 `scripts/ci/check_gui_request_paths.mjs` 取代：`gui/src` 中传输模块之外不得出现网络原语、`HttpTransport` 构造或请求路径，`gui/tests`、`gui/scripts` 与 Vite 配置不得另起数据宿主，浏览器测试不得新增 `route.fulfill`。
- 已修复（PR 1e 验证后修订）：删除无调用方的占位端口：`adapters/stub.ts`（`UnavailableStubOperations`、`StubOperations`）、`adapters/useStubAction.ts`，以及 `App`、`FixtureApp`、`AppShell` 与各页面上从未被读取的 `stub` / `stubClient` 属性链；测试中的 `RecordingStub` 与只验证该端口的用例一并删除。
- 已修复（PR 1e 验证后修订）：门禁的扫描器配置固定为数据文件并与基线分支逐项比较（只许扩大、不许缩小，其他改动需脚本内 `REVIEWED_SCANNER_SHA256`），首次落地摘要仅在基线没有清单时可用；扫描范围扩到括号/解构/`Reflect.get` 形式的请求全局、HTTP 客户端库及 `gui/package.json`、任意位置的三个旧前缀、`gui/src` 内的 `dist`/`node_modules`、内联 html 脚本，以及测试宿主的 `node:http`/`net` 各种导入形式、服务端库、带插件的 `vite.createServer`、别名 `middlewares.use` 与括号 `fulfill`。
- 已修复（功能区合并，2026-11-15，未发版）：删除无读取方的 `GuiCapabilities.agentProvider` 与 `larkBinding`，以及只为前者供数的 `createHttpAgentProviderApi`、`createAgentProviderApi` 和开发 mock `createAgentProviderMock`（`/api/reference/mock-<scenario>` 随之消失）；`gui/tests/live/browser.mjs` 已随连接区删除。清单 `pending` 由 25 行减为 19 行。
- 已修复（PR 1e-2，2026-11-15，未发版）：Contract Mock 只剩一份 JavaScript 实现 `gui/contract-mock`（Node 进程与浏览器内两种形态）；Python mock 服务（`server.py`、`service.py`、`__main__.py`）与 `gui/tests/reference/mock-host.py` 删除，`mobe gui` 的 contract-mock driver 改为启动 `node gui/contract-mock/serve.ts`；例子只经生成表 `gui/src/dev/contract-mock/contract.generated.json`（`client:reference:check` 逐字节检查）供给，`examples.generated.json` 删除；新门禁 `scripts/ci/check_gui_mock_source.mjs` 守住单一来源。`/api/reference/*` 的测试宿主代理不在本段范围，仍待 PR 1e-4。
- 待办（PR 1e-2 评审后，2026-11-15）：`scripts/ci/check_gui_request_paths.mjs` 的 `REVIEWED_SCANNER_SHA256` 在本 PR 内为非 null，仅用于放行新增的受信宿主根；豁免已收窄为单文件 `gui/contract-mock/serve.ts`（`sanctionedHostRoots`）。该 pin 只对本 PR 有效，下一个改动该扫描器配置或脚本的 PR 必须把它重置为 `null`（自检要求非 null 的 pin 必须等于当前扫描器摘要）。PR 1e-3 只改了该脚本的种子摘要与头部说明，没有重置该 pin，重置留给负责人决定。
- 已修复（PR 3，2026-11-16，未发版）：Node host `gui/server/daemon-request/` 删除（浏览器会话与 `/daemon/*` 只由 Python 会话 host 提供）；`sanctionedHostRoots` 随之只剩 `gui/contract-mock/serve.ts`（该键只许缩小，故无需 review pin），`REVIEWED_SCANNER_SHA256` 重置为 `null`，上一条待办完成。`gui/server` 仍留在 `hostRoots`，回来的服务目录是无豁免的违规。浏览器脚本 `first-run-browser-contract.mjs` 与 `contract-mock-gui.mjs` 经 `gui/tests/support/python-host.ts` 启动 Python host。
- 更正（PR 3）：下文“`host.test.ts` 的 `listen`……随 Node 宿主一起删除”不再成立：`host.test.ts` 现在是 Python host 的黑盒会话契约套件，其假上游 `listen` 随之保留，仍登记为 `pending`（清单只减不增，不能改登记为 `allowlist`）。
- 已修复（PR 1e-3，2026-11-15，未发版）：浏览器脚本改走 `gui/tests/support/contract-mock-gui.mjs`（`startContractMock` + `openContractMockView`，正式入口加会话宿主，脚本只拿到 origin / `launchUrl()` / `close()`）：`agents-second-browser.test.mjs` 与 `org-request-browser.mjs` 迁移；`first-run`、`safe-r1`、`j2`、`j10`、`dev01-onboarding` 本就不用 mock，改为直接导入 `gui/scripts/serve.mjs`；删除基线即失败且不在任何工作流的 `dev01-v17-visual-compare.mjs` 与五个无人打开的 reference 入口页。清单 `pending` 由 19 行减为 15 行。
- 历史（PR 1e-3 时点的余项，已由下一条取代）：测试宿主自身的 `/api/reference/*` 代理（`gui/tests/reference/reference-http-plugin.ts`、`gui-host.mjs`、`mock-host.mjs`）、两个测试入口（`org-entry`、`org-agent-entry`），`gui/tests/daemon-request-host/host.test.ts` 的 `listen`（返回预置 daemon 应答的假上游，随 Node 宿主一起删除，故登记为 pending 而非 allowlist），以及 `org-lifecycle-browser.mjs`、`org-rework-browser.mjs` 中的 `route.fulfill` 伪造应答。这两个脚本在 `npm run verify` 链中且基线即失败（reference 入口停在“账号状态未确认”，从不发出 org.list），迁移需要 daemon 先提供对应例子：加入成功后 org.list 变为新组织（需要状态）、步骤不合法的 join 结果、两个组织与按组织的 org.network、org.network 首次失败后恢复、org.repair 的人工/部分发布结果、link.add/link.drop 后 link.list 变化、被目录拒绝的 org.create；这些都不是现有已声明用例能产生的状态。
- 已修复（PR 1e-4，2026-11-16，未发版）：删除测试宿主自身的 `/api/reference/*` 代理与全部私有测试数据通道：`gui/tests/reference/reference-http-plugin.ts`、`proxy.test.ts`、`gui-host.mjs`、`mock-host.mjs`，以及 `gui/scripts/serve.mjs` 的 `startGuiServer({ plugins })` 选项与对应的头部条目；该启动器因此不再有带插件的 `vite.createServer`，`serve.mjs` 的 allowlist 行随之删除。入口页 `org-entry`、`org-agent-entry`（`.html` 与 `.tsx`）与两个浏览器脚本 `org-lifecycle-browser.mjs`、`org-rework-browser.mjs`（`route.fulfill` 伪造应答，基线即失败）及其 `package.json` 脚本与 `verify` 链条目一并删除；它们覆盖的八类场景保留为 Stage F 的验收清单，见 [1e-4-stage-f-acceptance.md](../design/gui-single-launch-plans-2026-11-15/1e-4-stage-f-acceptance.md)。`first-run-product-entry` 仍由 j10 使用，它只用 fixture、不经任何 HTTP，予以保留。`MOBE_GUI_REFERENCE_CONFIG` 在 `serve.mjs`、`serve.test.mjs` 与 `gui-dev-mode.md` 中的记账一并删除（Python 会话宿主 `shell/impl/gui/backend/` 对该变量的拒绝仍保留，那是产品代码，本 PR 不动）。清单 `pending` 由 15 行减为 1 行。
- 历史（PR 1e-4 合入时的余项，已由下一条关闭）：`scripts/ci/gui-request-paths-ledger.json` 的 `pending` 只剩 `gui/tests/daemon-request-host/host.test.ts` 的 `host-http-server createServer@listen`。它是 Python host 黑盒契约套件的假上游（返回预置 daemon 应答，供超大/畸形/断连等用例使用），不是 `/api/reference/*` 通道，也无法用 Contract Mock 替代这些故障注入。门禁规则下它既不能改登记为 `allowlist`（两个清单对基线只减不增），也不能靠扩大 `sanctionedHostRoots` 取得豁免（那需要改扫描器配置并设置 `REVIEWED_SCANNER_SHA256`，是 owner 的决定，本 PR 未做）。待 owner 在“放宽门禁规则 / 把假上游迁到受信宿主 / 保持 pending”之间决定后清空并关闭本条。
- 已关闭（2026-11-16，owner 决定，未发版）：`gui/tests/daemon-request-host/host.test.ts` 加入门禁扫描器的 `sanctionedHostRoots`，其 `pending` 行移除，清单 `pending` 为空。理由：该文件是 Python session host 的黑盒一致性套件，唯一的本机监听是用来产生超大、畸形与中途断开应答的假上游，不提供页面，浏览器不会访问它。`REVIEWED_SCANNER_SHA256` 按脚本自身规则固定为本次配置的摘要，只对这一次改动有效；下一次改动扫描器配置或脚本时必须重置为 `null`。产品 Python 中两处 fail-closed 拒绝清单仍保留 `MOBE_GUI_REFERENCE_CONFIG` 字面量，用于拒绝已删除的启动方式，不属于本条。

## KP-064 已初始化的 home 在没有 daemon 运行时 `mobe gui` 拒绝启动，经 GUI 初始化的 daemon 随 GUI 子进程结束

- 决定：已修复（v0.5.5.5，归档 #2845）
- 核实依据：归档 PR #2845 在 GUI 准入前确保 daemon 就绪，#2916 和 #2933 补齐无 owner 的启动路径（`aafa045ef3`）。

- 现象：从无 owner 的 home 经 GUI 登录并初始化后，daemon 就是 `request_http` 子进程本身（`daemon.json` 的 pid 等于子进程 pid，没有写任何服务单元）；子进程退出后 `daemon.sock` 与 `daemon.json` 消失。之后在同一个 home 上运行 `mobe gui`，准入返回 `GUI_DAEMON_UNAVAILABLE`（“the selected daemon is not reachable and ready”），exit 1，因为 `mobe gui` 不启动 daemon。隔离 home 上用真实 `mobe gui --no-open --json` 实测复现。
- 影响：只经 GUI 初始化、没有终端的用户，第一次会话之后的每一次启动都被拒绝；关闭 GUI 窗口会停止消息投递，因为 daemon 随窗口结束。终端路径不受影响：`init`、`login`、`daemon start` 用同一个启动原语把 daemon 作为 detached 进程（或经已安装的服务单元）启动，实测能比启动者与 GUI 子进程活得久。
- 规避：先在终端运行 `mobe daemon start`（home 已有 owner）再运行 `mobe gui`；不要依赖经 GUI 初始化时的嵌入式 daemon 持续运行。
- 原决定：修复候选在 #2845。owner 2026-11-15 决定 daemon 成为唯一常驻后端、`init` 与 `login` 解耦、关闭窗口不停 daemon；DL-1 在 `mobe gui` 准入前对已初始化的 home 复用现有启动原语确保 daemon，再按 Z-1…Z-9 实施；进程内 promotion 之后的 hand-over（DL-2）不做。
- 验证（2026-11-15）：隔离 GUI 准入测试 7 项通过，现有 CLI GUI 启动测试 2 项通过，结构限制检查通过；真实 daemon 子进程回归与 CI/合入验收由 #2845 继续记录。
- 接手后（2026-11-15，GUI 线）：钩子移入启动器，driver 解析与启动器一致（安装态未设置即 `daemon`；`contract-mock`、空值与无效值不启动），所有廉价拒绝之后才启动；启动原语的就绪不含 restore，准入对恢复中的 daemon 有界等待；真实 `mobe gui --no-open --json` 在 driver 未设置与 `daemon` 两种形态下启动 daemon，第二次复用同一 pid/epoch，GUI 退出后 daemon 仍在。结果见 #2845。
- Z-6a（2026-11-17）：`mobe gui` 的确保钩子现在对 ownerless home 同样运行（准入按 daemon 的 ping 阶段决定 bootstrap 或 serving）；子进程转发到 bootstrap daemon，关闭 GUI 不再停 daemon。见 KP-083。
- 原生壳（PR 6c，2026-11-16）：计划 6c-6 要求登记“served home 但没有 daemon”，本条即该问题，不另立编号。DL-1 已在 dev（`commands.py` 的 `ensure_daemon`），壳仍只运行 `mobe gui`，在状态页显示 CLI 的错误文本；壳不启动 daemon。含 DL-1 的捆绑运行时在 macOS 上的第二次启动**未实测，UNKNOWN**（Mac 复验清单）。
- 依据：[daemon 先行设计](../design/daemon-first-init-login-decoupling-2026-11-15.md) 第 2.3、2.4 节（事实 G3–G6）与第 6 节 PR 序列。真实 OIDC 登录、launchd、macOS 未验证，见该文第 8 节，不记 PASS。
- 负责人：daemon 生命周期与 GUI 启动装配维护者；CLI 收敛区内的部分与 CLI 收敛开发者协调。
- 状态变化（2026-11-19）：已修复，代码在 dev。#2845（DL-1）与 #2916（Z-6a）已合入：`mobe gui` 在 home 的每种状态下都先确保 daemon，关闭 GUI 不停 daemon。#2933（Z-6b）已合入：GUI 子进程不再托管 daemon，上文“daemon 就是 `request_http` 子进程本身”的情形不再存在。“规避”一节不再需要。含 DL-1 的捆绑运行时在 macOS 上的第二次启动仍 UNKNOWN（Mac 复验清单）。

## KP-065 发布快照内网门在 native conformance 路由文档上命中

- 决定：已修复（v0.5.5.5，归档 #2833）
- 核实依据：归档 PR #2833 修订路由文档中的仓库示例，消除原发布检查命中（`2ab5822ac4`）。

- 现象：`tests/tooling/release/publish/github/test_snapshot.py::test_intranet_gate_on_a_real_repo_snapshot_reports_only_pending_hits` 报 `docs/reference/ci-native-conformance-routing.md:124` 的 `intranet-git-host` 与 `staff-email` 两项命中，`PENDING_HITS` 为空集，断言失败。
- 影响：自 #2821 合入（`b55e09b14`，2026-11-15）起，`dev` 每次完整 push 的 `pytest-shard (1)` 必红；所有 docs-only PR 的 `gate-python / checks` 必红；GitHub 发布快照门同样会拒绝该行。
- 规避：无。不要把命中项加入 `PENDING_HITS` 或 allowlist。
- 原决定：修复候选已进入 #2833，clone 地址已改为占位符，未增加豁免；待合入与真实 CI 验收。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) R1：CI job 155711 的引用行，本地 4 次运行 4 次失败；修复后的最终组合提交上发布快照套件 **161 passed**。
- 负责人：CI / 发布维护者。

## KP-066 CI 镜像上下文清单未登记 `native-conformance / plan`

- 决定：已修复（v0.5.5.5，归档 #2833）
- 核实依据：归档 PR #2833 补登记原生一致性工作流的计划作业。其后的工作流退役见 KP-078（`2ab5822ac4`）。

- 现象：`tests/tooling/ci/acquisition/test_ci_dependency_caches.py::test_real_tree_denominator_and_family_witnesses` 报 `assert not ['unaccounted current image contexts']`；用同一扫描器求差集，唯一未登记项是 `native-conformance.yml` 的 `plan` job（`runner-image release-ci`）。
- 影响：自 #2821 合入起，`dev` 每次完整 push 的 `pytest-shard (4)` 必红。
- 规避：无。
- 原决定：修复候选已进入 #2833，在 `tests/support/ci_download/release_images.py` 的 `INTRODUCED_NATIVE_CONFORMANCE_IMAGE_CONTEXTS` 补登记真实 job；扫描器和断言未改，待合入与真实 CI 验收。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) R2：CI job 155714，本地 4 次运行 4 次失败；修复后的最终组合提交上镜像上下文套件 **123 passed**。
- 负责人：CI / 发布维护者。

## KP-067 `gate-python / checks` 的 GUI 集成步骤没有原生引擎

- 决定：已过时（旧 GUI 集成作业已退役，`8ddf9bb93e`）
- 核实依据：GitHub 同步未带入原 Forgejo 工作流。归档 PR #2836 曾为旧 GUI 集成步骤补建原生引擎。

- 现象：变更范围为“未选中 unit、选中 gui_integration”时，`checks` 的步骤 “Run Python GUI integration for audited GUI changes” 中 `test_cli_adapter_add.py` 1 例与 `test_cli_init.py` 2 例以 `ActorBackendUnavailableError`（native 扩展不可导入）失败。
- 影响：`9932b2b63`（#2826）与 `086070982`（#2831）两次 push 的 `checks` 均红，`unit` 随之红；同范围的 PR 同样受阻。GUI 单启动线 PR 2b 只给 `gate-gui.yml` 加构建步骤，不覆盖本项。
- 规避：无。
- 原决定：修复候选在独立 PR #2836，选择复用 `pytest-shard` 的原生引擎构建三步，不改用 `reference-abi`；workflow 变更由授权维护者合入。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) R3：CI job 155390、155863。候选在无引擎时按原文件清单复现 **3 failed, 197 passed**，构建后 **200 passed**；真实 Forgejo 结果以 #2836 为准。
- 负责人：CI 维护者。

## KP-068 `gui-unit` 的开发入口与正式入口在 CI 上相差 1px

- 决定：已修复（v0.5.5.5，归档 #2842）
- 核实依据：归档 PR #2842 将几何测量推迟至字体加载完成，见 `gui/tests/dev-product-parity-browser.mjs:144`（`a3a74c2485`）。

- 现象：`gui/tests/dev-product-parity-browser.mjs` 的 “archived tools open the same mock input separately and preserve the active journey” 报 `scenario j5=m11 org page: layout.page differs — dev=[216,32,1080,452] production=[216,32,1080,453]`。
- 影响：`f1a4caf86` 起 `dev` 每次执行 GUI 步骤的 `gate-gui / gui-unit` 都红（4 次 push，引用行相同）；此前被真实 daemon 回环用例的失败遮住。
- 规避：无。本地 `verify:dev-browser-parity` 1 次通过，不复现，不能以本地通过代替 CI 结论。
- 原决定：待修，根因 UNKNOWN。回归落在 `2e7c4e395` 与 `c4044b033` 之间，其间只有 #2825 改动 GUI 与 `gate-gui.yml`。不得加容差或删除断言。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) R4：CI job 155706、155747、155859、155932。
- 负责人：GUI 维护者。
- 2026-11-20 状态变化：关闭（owner 同意）。#2842（等待字体加载后再量几何）合入后，dev 的 152 次 push 里 `gate-gui / gui-unit` 没有再出现这一差异；其中约 51 次 push 改动了 `gui/` 并实际跑完 `verify:dev-browser-parity`，全部通过，16 次 `gui-unit` 失败逐条查过日志，都不是这一项（依赖下载失败 11 次、runner 超时 3 次、另两条无关测试各 1 次）。断言仍是逐项精确比较，没有加容差。11-15 一位开发者在自己机器上的 dev `2ab5822` 读到 451/452，此后没有新的报告；组织页在 11-16 重做过（`28fff91815`、`5bfcc7b933`、`d2588fac42`），那次与最初的 452/453 读数都是对旧页面量的。CI 之外的机器、字体与渲染环境没有验证；再出现时在本条下追加，不新开条目。

## KP-069 `pytest-shard (3)` 触发 runner 的 30 分钟上限

- 决定：已过时（旧分片已退役，`8ddf9bb93e`）
- 核实依据：原 Forgejo 分片及其 30 分钟上限随迁移退役，当前 GitHub 分片另设时限。

- 现象：runner 以 “exceeds the maximum run time” 取消 `pytest-shard (3)`，取消前进度 99%。2026-11-15 的 30 次 push 运行中 11 次被取消；成功时平均 28.1 分钟，其余 shard 为 15 至 20 分钟。
- 影响：被取消的运行使 `unit` 变红，且该 shard 的用例结果缺失。
- 规避：无；重跑不改变耗时分布。
- 原决定：主修复候选在独立 PR #2841。含探针的 shard 拆为两波，只让探针波使用 `-n 1`，其余文件保持 `-n 2`；不改 timeout、matrix、lane 或测试集合。后续五次 dev push 的耗时用于验收。权重刷新仍是独立 BLOCKED 测量项；若未来刷新把探针移入 catch-all shard，须先扩展同样的波次约束。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) R5、1.1 与 2.2 节统计；真实两波执行为探针 **8 passed**、普通文件 **2 passed**，合入最新 dev 后 `tests/tooling/pytest/` **110 passed**、Node **162 passed**；[dev CI 稳定化设计](../design/dev-ci-stability-2026-11-14.md) 工作包 A3。
- 负责人：CI 维护者。

## KP-070 Python 3.14 本地环境下比较线程名的用例失败

- 决定：已修复（v0.5.5.5，归档 #2837）
- 核实依据：归档 PR #2837 改为比较线程标识，消除 Python 版本间线程显示名的差异（`34987f0a77`）。

- 现象：`uv sync` 在没有固定版本的机器上会选中 CPython 3.14；此时 `test_state_persistence_authority.py::test_desired_and_journal_calls_share_one_owner_thread` 与 `test_launch_fencing.py::test_agent_home_lifecycle_io_does_not_hold_mailbox_or_registry_lock` 在 native 后端下各 5 次运行 5 次失败（线程名为不同的 `Dummy-N`）。同机 3.12.3 下通过；3.14 下 `reference-abi` 后端通过；CI（3.12.13）为绿。
- 影响：本地全量验证出现与改动无关的失败。其余 35 处 in-scope `current_thread()` 用法已逐一审查，没有发现另一个“同一外部线程多次进入后比较名字集合”的断言，无需批量替换。
- 规避：未合入修复前，本地可使用 `uv sync --python 3.12 --extra test` 与 `uv run --python 3.12 …`。
- 原决定：修复候选在独立 PR #2837，两条断言改用 `threading.get_ident()`；不增加 `.python-version`，以免用版本固定回避 3.13+ 兼容问题。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) L1 与 1.1；最终组合分支在 Python 3.12.16 与 3.14.4 的 native 后端上各 **27 passed**，其余相关文件也已直接复验。Python 3.13.x 本身未单独实测（UNKNOWN）。
- 负责人：daemon / identity 测试维护者。

## KP-071 环境前置条件缺失时用例以普通失败出现

- 决定：待修（测试前置条件与环境隔离；见 dev 红色基线 L2–L5）；核实 2026-12-14
- 核实依据：`tests/identity/agents/capabilities/test_agent_git_ssh_capability_e2e.py:148` 直接调用 ssh-agent，`tests/daemon/channels/adapters/test_review_e1c.py:68` 仍以普通断言处理缺少 Pi 测试环境的情况。原报告的部分环境依赖已清理。

- 现象：缺 `pi` SDK 时 `test_review_e1c.py::test_pi_unsupported_cache_expires_on_new_daemon_epoch` 失败（原同列的 `test_squire_prepare_http.py` 两例已于 2026-11-21 随 Squire 设置面删除（S2b）一并移除）；缺 `ssh-agent` 时 `test_agent_git_ssh_capability_e2e.py` 三例失败；到 TEST-NET 地址的连接被立即拒绝时 `test_peer_reachability.py::test_tcp_probe_reports_timeout_for_test_net_blackhole` 失败；环境带有 `GH_TOKEN` / `GITHUB_TOKEN` 时 `test_wheel_assets.py::test_missing_github_token_is_not_evaluable_not_failure` 失败。
- 影响：在这类机器上的全量 pytest 固定多出这些失败；除第一例外，失败信息不说明缺少什么。CI 具备这些条件，为绿。
- 规避：在具备条件的环境运行；`test_wheel_assets.py` 可在去掉两个 token 变量后运行（实测通过）。
- 原决定：待修。各用例先检测前置条件并在失败信息中写明 BLOCKED 与缺少的条件；`test_wheel_assets.py` 的子进程环境须清理继承的 token。不使用 skip 或 xfail。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) L2–L5。与 KP-024、KP-037 是不同的环境问题。
- 负责人：测试基础设施维护者与各用例所属域。

## KP-072 owner 迁移的残留检查按子串匹配

- 决定：已过时（迁移模块已删除，归档 #3108）
- 核实依据：单账号绑定取代旧 owner 迁移，归档 PR #3108 删除迁移实现和相应测试（`92b44363f8`）。

- 现象：`test_mcp_actor_by_name.py::test_owner_migration_relocated_session_refreshes_and_reads_as_same_session` 间歇以 `OwnerMigrationAborted`（“value(s) still contain the old owner”）失败并连带 fd 泄漏 teardown ERROR。用例的旧 owner 是 `op`；失败样例的随机 agent id 均含 `op` 子串。
- 影响：CI push 1 次（`f1a4caf86` 的 shard 2）；本地 10 次运行 2 次失败。推断真实的短 owner 名也可能因随机 id 而无法迁移，未在真实数据上验证。
- 规避：重新生成 id 后可能通过；不是可靠规避。
- 原决定：待修。测试先改用不会出现在 base32 字母表中的 owner 字面量；产品是否把残留判定收紧到地址段由 daemon 维护者决定，不为通过而放宽重写。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) F6；`src/mobe/core/app/owner_migration/planning.py` 的 `LIKE` 查询与 `old in rewritten` 判定。
- 负责人：daemon owner migration 维护者。
- 状态更新（L3，2026-11-23）：已关闭。L3 删除了整个 `src/mobe/core/app/owner_migration/`（含 `planning.py` 的 `LIKE` 查询与子串残留判定）和 `test_owner_migration_relocated_session_refreshes_and_reads_as_same_session`；代码中不再有任何 owner 自动改写，换账号改为离线处理（`docs/guides/migration-account-binding.md`）。

## KP-073 CI 上 daemon 类子进程在预算内未就绪

- 决定：待核实
- 核实依据：`9ee232a644` 改了中继测试的时限和诊断。原分片还有多项进程启动失败，需在受限内存下保留启动记录、退出信号与资源占用，才能逐项归因。

- 现象：`test_profile_two_homes.py::test_t11_two_homes_two_isolated_daemons` 30 秒内 `daemon.sock` 未出现（#2821 之后 7 次完整 push 中 4 次）；request-http 集成用例报 “request-http did not publish server.json” 且子进程日志为空（`2c1befe8e` 两个 shard 各 1 次）；xdist worker 被信号 9 或 11 终止（当天 5 次，5 个不同用例）；`test_worker_relay.py` 两条用例以 `KeyError: 'result'` 失败（2 次）。
- 影响：`dev` 的 shard 2、shard 4 间歇变红。本地在负载下各 3 次运行均通过，不复现。
- 规避：无。
- 原决定：待修，根因 UNKNOWN，各现象是否同因未知。先补取证（超时即输出子进程输出与线程栈、断言打印完整应答帧），再修根因；不以加长预算代替。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) F3–F5。信号 11 的崩溃与 KP-048 的关系未知。
- 负责人：daemon 生命周期与测试基础设施维护者。
- 更新（2026-11-19，PR #2960，上文保留）：只针对“xdist worker 被信号 9 终止”这一条现象，已建立的事实如下。
  - 签名：`gate-python / pytest-shard (4)` 在 `dev` 上几乎每个提交都红，xdist worker 在 shard 接近结束时被 SIGKILL（`CI_WORKER_EXIT` 的 `returncode` 为 -9、`signal` 为 9），controller 进程存活；pytest 把它记在 `tests/daemon/teleport/legacy_removal/test_source_tree.py::test_no_legacy_module_remains_under_src` 名下。产品与测试代码里没有任何一处会杀 worker，所以这是内存压力，不是该用例的逻辑。
  - 内存上限：CI runner 容器的内存上限是 4 GB（`e1d3c408d4` 的提交说明，2026-11-14，当时用它解释含两个真实 daemon 的 teleport 集成模块使 shard 超限）；shard 的 RAM 盘临时目录在运行中持续增长，它与 worker 常驻内存在同一个 cgroup 里计费。
  - 一个明确的放大因素：`tests/daemon/teleport/legacy_removal/support.py` 用 `functools.cache` 缓存全部约 1800 个 `src/mobe` 文件的 `ast` 树，在 worker 的整个生命周期里不释放。同一进程实测比不缓存多约 570 MB（该 helper 的全部公共函数跑完后 worker 峰值约 895 MB，空闲约 300 MB）。
  - 本 PR 的改动：该 helper 改为每个文件只解析一次、只保留 imports、legacy 原因和函数名，语法树随即丢弃；需要任意节点的两个全仓扫描在检查内按需解析、不缓存。检查的文件范围、断言与失败信息（名称、路径、行号）不变，全仓 helper 输出在改动前后逐字相同。实测：同一进程跑完该 helper 的全部公共函数，峰值 RSS 由约 588 MB 降到约 39 MB；`pytest -n 2` 跑 `tests/daemon/teleport/legacy_removal` 时进程树中最大的单个进程峰值由 885 MB 降到 335 MB。另外 CI 日志现在留下内存证据：`ci-step.sh` 在每个步骤开始与结束各打一行 `CI_MEMORY`（cgroup 的 `memory.max`、`memory.current`、`memory.peak`、`oom_kill` 计数，结束行带 `oom_kill_delta`；缺失或格式不对的值写 `-`，不影响步骤），`CI_WORKER_EXIT` 增加 `oom_kill` 与 `oom_kill_since_start` 两个字段（读不到为 `null`）。
  - 仍是 UNKNOWN：内核是否确实是 OOM killer 杀了该 worker（要等下一次 worker 被杀的运行里看 `oom_kill` 计数）；本改动后 shard 4 是否转绿（尚未观察到任何运行）；信号 11、daemon 未就绪与 relay 错误帧三类现象不在此更新范围内，仍按上文处理。
  - 本 PR 未采取、仍可选的做法：把 pytest 的 `tmp_path_retention_policy` 设为 `"failed"`，或把 basetemp 移出 RAM 盘，以限制 RAM 盘增长；像 teleport 那样把启动真实进程的集成目录隔离出共享 shard（见 `e1d3c408d4`）。是否采用待上述证据出现后再定。
- 状态更新（2026-12-03）：[CI run 47033657438](https://github.com/Hyprial/mobe/actions/runs/47033657438) 中 `test_worker_relay.py` 的 sender-auth 重试用例报 `KeyError: 'result'`，同期 `app._serve_connection` 写应答时出现 `BrokenPipeError`。本地受控延迟复现了 relay 先于 daemon 应答关闭连接的症状。预期成功的请求现在断言并打印完整应答帧，普通用例的 relay fixture 预算从 0.5 秒调到 5 秒，超时专项用例保留原短预算。

## KP-074 定时 macOS E2E 两条 lane 失败

- 决定：部分关闭（2026-12-13 按协调者裁定关闭 E2E-024 时序子项，E2E-006 待修，其余见详情）；核实 2026-12-14
- 核实依据：#839 已关闭 E2E-024 的时序子项，E2E-004 的后续记录见 KP-420 至 KP-422。E2E-006 在 `contract/e2e/run-resident-providers.py:581,608` 仍调用退役的顶层 `start`，E2E-010 另见 KP-428。

- 现象：2026-11-15 定时运行各 1 次。`e2e-macos-isolated`：E2E-010 报 `cannot import name 'harden_private_path' from 'mobe.kernel'`，E2E-024 报 “RED stale modes: swallow-close-delay-10-0”，其余 16 项 PASS。`e2e-macos-credentialed`：E2E-006 报 “No such command 'start'”，E2E-004 报 “timed out waiting for evidence: harness.request.accepted”。
- 影响：两条定时 lane 为红；E2E-006 与 E2E-004 的后续断言为 BLOCKED，不是 PASS。
- 规避：无。
- 原决定：待修。E2E-006 的脚本 `contract/e2e/run-resident-providers.py` 仍调用已不存在的 `start` 子命令，可独立更新；其余三项需 macOS runner 复现，根因 UNKNOWN。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) 3.S：CI job 153167、153752。只有 1 个样本，未复现。
- 后续验收：专用凭据工作流 `48320979491` 在 dev `3667ece2e0` 上的 E2E-004 PASS 16/16（见 KP-420–422）。本次未重跑旧定时 lane 或本条列出的其他场景，不据此关单。
- 2026-12-12 Linux 隔离复测 E2E-024。按 [12 月 9 日组织空间成员规则](../design/cell-permission-boundary-2026-12-09.md) 改为启动前准备既有成员，保留原计时起点和 38 秒上限。`run-peer-restart-relearn.py` 在 dev `220cd046dc` 和集成版本 `e85940ef4a` 均为 FAIL。按吞关闭零延迟、黑洞零延迟、吞关闭延迟 2 秒、吞关闭延迟 10 秒的顺序，dev 分别为 39.457、39.459、39.470、39.470 秒，集成版本为 39.436、39.446、39.440、39.430 秒。合入邀请修复后的 `16e5548724` 按相同顺序为 39.435、39.432、39.432、39.428 秒，四项仍为 FAIL。三版共 12 次双向消息均送达，重新学习均超时。接收端旧会话最后一次 `put` 到 `delete` 用时 38.863–38.950 秒，随后到新会话 `put` 用时 0.522–0.526 秒。事件间隔仅用于定位，验收仍从槽位池扩容触发时计时。转发线需排查计时与重连过程，与原 macOS 结果是否同因仍为 UNKNOWN。
- 拆分后的 v7 夹具 `9d9900c38f` 在 Linux 隔离环境中按上述顺序用时 39.496、39.489、39.473、39.484 秒。四次双向消息均送达，仍全部超过 38 秒，E2E-024 为 FAIL。同轮 E2E-021 六项通过，E2E-028 消息送达且未重拨、改映射或重配。
- 2026-12-13 在合入 #781 的 dev `6aefe2e605` 上用 v7 夹具 `0e1743d1ab` 复测（Linux 隔离环境）：吞关闭零延迟 39.451 秒、黑洞零延迟 39.444 秒、吞关闭延迟 2 秒 39.504 秒、吞关闭延迟 10 秒 39.505 秒。四项双向消息均送达，但重新学习用时均超过 38 秒，E2E-024 仍为 FAIL。同轮 E2E-021 六项通过，E2E-028 消息送达且未重拨、改映射或重配。
- 2026-12-13 在 #829 的 v7 邀请撤回实现 `e7ff932804` 上复测（Linux 隔离环境）。从槽位池扩容触发时计时，吞关闭零延迟 39.473 秒、黑洞零延迟 39.451 秒、吞关闭延迟 2 秒 39.370 秒、吞关闭延迟 10 秒 39.467 秒。四次双向消息均送达，重新学习均超过 38 秒，E2E-024 仍为 FAIL。同轮 E2E-021、025、028、029、030 通过，其中 029、030 只覆盖真实 v7 传输。已核对 PR 头 `5714c17fd9` 和合入提交 `15b83a68b2` 的 12 个文件变更与实测补丁逐字节一致，未在合入提交重跑 E2E。
- 2026-12-13 已执行决定：按协调者裁定，关闭 KP-074 中的 E2E-024 timing 子项。
  - 对照方法：在同一隔离 Linux 主机，使用同一 instrumented `run-peer-restart-relearn.py`（只增加诊断时间戳）、私有 home/socket 配置及 heavy lock 比较 daemon 可执行文件。`MOBE_BIN` 分别指向被测 daemon 的 editable-install executable；槽位池扩容触发点与 38 秒上限不变。四种模式顺序为吞关闭零延迟、黑洞零延迟、吞关闭延迟 2 秒、吞关闭延迟 10 秒。
  - 旧 daemon `4a3bf033171666ce9b86aa06eb9ce90034c138ef`：39.675、39.681、39.682、39.683 秒，四项 FAIL。四次双向消息均送达并确认；旧会话最后一次 `put` 到 `delete` 为 39.116–39.154 秒，随后到新会话 `put` 为 0.522–0.524 秒。
  - 当前 daemon `660754bec5391e285fa3a96375be04b1deb0af06`：31.565、31.556、31.558、31.542 秒，四项 PASS。双向消息均送达并确认，teardown clean；旧会话最后一次 `put` 到 `delete` 为 31.039–31.092 秒，随后到新会话 `put` 为 0.524–0.525 秒。
  - 后续复测：同一隔离 runner 使用当前 daemon，不设置 Go binary override 时为 31.548–31.580 秒；设置从当前 base 构建的 `MOBE_TAILCAT_BINARY` 与 `MOBE_TAILCAT_LABRELAY` 时为 31.555–31.565 秒，均四项 PASS。该 runner 使用 Python fixture sidecar；worker 隔离环境清除继承的 `MOBE_*` 并只设置 `MOBE_BIN`，因此 Go overrides 与此 E2E 无关。
  - 归因边界：更早归档的 39.37–39.47 秒结果虽记录 Go sidecar binaries，但 runner 日志显示 `MOBE_BIN` 指向旧 daemon checkout，sidecar 构建 revision 为 `e7ff932804af6f4abd31b4d616f5fd1eb11f768b`，不能将差异归因于 Go binaries。匹配对照显示约 8 秒差异发生在旧会话删除之前；具体根因与修复提交均 UNKNOWN，不据此断言某项代码改动为唯一修复。
  - 其他历史项：E2E-004 按原记录单独 PASS 16/16；E2E-010 由 KP-428 另行跟踪；E2E-006 与历史 macOS lane 未在本次对照重跑。具体 correcting commit 与 macOS timing 仍为 UNKNOWN。
- 2026-12-23 补充 macOS arm64 观测（#2087）。旧连接重学的 38 秒断言在同一版上有时通过、有时失败。基线 `749cda882d` 四种模式首次均为 31.741–32.125 秒，复测均为 39.751–39.959 秒。候选 `aa94d9b47d` 也出现这两档时间。两版消息都双向送达并确认。此项使用 Python 转发夹具，未运行候选的 Go 名册调度。保留超时失败，单独记录在[复测](../notes/verified-join-roster-1281-2026-12-23/README.md)，不调整时限或此前的关闭决定。
- 负责人：升级线、转发线、E2E 脚本维护者（待具体指派）。

## KP-075 `npm run verify` 链上的浏览器旅程脚本与当前界面不一致

- 决定：部分处置（GUI 重构 F，2026-12-09）：首跑类脚本随向导退役，共享视图脚本已迁到新外壳但其中四个不再含旅程、组织页不再有浏览器门覆盖；旧 Agent 详情浏览器脚本已随第 9 层退役（见 dev 红色基线 B1、B2）；核实 2026-12-14
- 核实依据：旧向导和 Agent 详情脚本已退役。`gui/tests/support/shared-views-browser.mjs:13-38` 仍标明部分旅程没有运行，预览入口也未注入组织数据源。

- 现象：`verify:j3/j5/j6/j7-browser`、`verify:linked-browser` 等待 `.chat-workspace` 或 `.org-workspace` 超时；`verify:j2-browser`、`verify:j10-browser`、`verify:safe-r1-browser` 等待 `[data-mock-scenario="j1"]` 超时；`verify:first-run-browser` 在开发模块索引计数处断言失败。
- 影响：`npm --prefix gui run verify` 停在 `verify:first-run-browser`，其后的脚本不会被执行；这些脚本不在任何 workflow 中，失败无人看见。
- 规避：单独运行仍通过的脚本（`test:browser`、`verify:dev-browser-parity`、`verify:j4-browser`、`verify:agents-second-browser`）。
- 原决定：待修。共享视图脚本的原因是场景串缺 `j1=account-ready`，临时补上后 j3、j5 实测通过，可直接修；首跑类四个脚本断言已退役的常驻开发标记（KP-025、KP-026），按浮动开发工具重写还是退役由 GUI 负责人决定。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) B1、B2。`org-lifecycle`、`org-rework` 两个脚本归 KP-063，已由 PR 1e-4 删除（场景清单见 KP-063）。
- 状态更新（GUI 重构 F，2026-12-09）：基线为未改动的 `220fc2f689`（独立 git worktree、自带依赖，日志见 GUI 重构线交接目录 `reports/evidence/F/gates/base-220fc2f-git-worktree/`），逐个脚本的处置如下。① `verify:j2-browser`、`verify:safe-r1-browser` 退役：脚本与 `gui/package.json` 的条目已删除，`npm run verify` 链不再经过它们（`scripts/ci` 与 `.github` 无引用）。两者在未改动的基线 `220fc2f689`（独立 git worktree、自带依赖）上实测均红，日志见 GUI 重构线交接目录 `reports/evidence/F/gates/base-220fc2f-git-worktree/`：`j2-browser` 等待 `[data-mock-scenario="j1"]`，`selectOption` 30 秒超时，与本条现象一致；`safe-r1-browser` 也在同一个元素上失败——`completeFirstRun` 等待 `select[data-mock-scenario="j1"]`，120 秒超时：这个选择器只在浮动开发面板的「归档场景」页签里渲染，脚本在面板打开时的默认页签「当前旅程」上等它，与 home 是否完成过首次设置无关。它还有第二个断点：过了这一步之后 `assertLabels` 要求面板含六个模块入口（`.dev-module-entry`），而模拟数据源的面板在 375 与 1440 宽实测都是 0 个，即本条原来记录的失败点。② `verify:safe-r1-build` 不退役，改为只判产品闭包（`dev-tools/` 之外的文本文件）：它在基线上红是因为读了按设计随 wheel 发布的 `dev-tools/` 层（`dev-data-source`、`dev-01`），产品闭包本身没有这些标记；对照见 `gui/tests/safe-r1-build-contract.test.mjs`。③ `verify:first-run-browser`、`verify:j10-browser` 随首次设置向导与开始页删除（原型没有首启流程），条目一并删除。④ 共享视图脚本 `verify:j3/j5/j6/j7/j4/linked-browser` 已迁到最终外壳（就绪信号改为 `.app-frame[data-shell-page]`，回聊天走外壳的「返回对话」），两入口四视口实测全部 exit 0，但**覆盖面比名字所示的小**，以结果行为准：`j3`、`linked` 含聊天旅程，只在 1440 宽真正运行（每入口 1 个阶段），其余 6 个阶段记为不可达——手机宽度下聊天旅程要从首页列表进入对话，列表由后续片提供；`j4`、`j5`、`j6`、`j7` **不含任何旅程**，只检查外壳开在聊天页、无页面错误、无非 GET 请求、无存储写入、无根横向溢出。组织旅程（成员 / 机器 / 拓扑页签）不在任何浏览器门里：F 之前它就跑不通——在未改动的 `220fc2f689` 上实测，这六个门里只有 `j4` 通过，`j3`、`linked` 停在 `.chat-workspace`、`j5`、`j6`、`j7` 停在 `.org-workspace`（各 30 秒超时），原因即上面「决定」一栏所记的场景串缺 `j1`：预览组合按未登录处理，外壳把聊天页与组织页换成「请先登录」（对照：同一旅程加上 `j1=account-ready` 后 j5、j7 的步骤全部通过，j6 仍失败，因为组织页的页签里已没有「机器」）。F 之后 `j1` 维度随首次设置流程删除，预览组合固定为已登录，「补上 `j1=account-ready`」这个修法不再适用；新外壳在预览入口下不显示「通讯录」「邀请成员」（预览组合不注入组织源，外壳按能力隐藏入口），组织页只在真实驱动的验收脚本（`npm run test:acceptance` 的 daemon 驱动）里有浏览器覆盖。要让浏览器门重新覆盖组织页，需要预览组合注入组织数据，随组织页重做（P3）处理。⑤ `verify:agents-second-browser` 在未改动的 `220fc2f689` 上实测为红：`contact-worker` 卡片里找不到 `.contact-badges .badge`，8 秒超时；F 只把它的进入路径改到新外壳（＋ 菜单的「通讯录」），失败点与基线相同，根因待查（不在 GUI 重构 F 的范围内）。本条原有的待修项只剩 ⑤；另有一个新缺口：浏览器门不再覆盖组织页（见 ④）。
- 状态更新（GUI 重构 P2 第 9 层，2026-12-09）：⑤ 的脚本与 npm 命令随旧 Agent 详情退役。共享通讯录和 Agent 对象面板的浏览器覆盖由双入口 parity 验证承担；④ 的组织页浏览器覆盖缺口继续跟踪。
- 负责人：GUI 测试维护者。

## KP-076 `test:daemon-request-browser` 16 例中 10 例失败

- 决定：已过时（原浏览器套件已拆分，归档 #3081）
- 核实依据：归档 PR #2863 删除 Node host，#3081 拆分旧浏览器验收套件。原 16 例的集合已不存在（`2efb1ec667`）。

- 现象：`gui/tests/daemon-request-host/browser-acceptance.mjs` 实测 1 次，6 通过、10 失败（824 秒）。失败分为六组：聊天入口无数据源时隐藏、组织空状态文案消失、Agent 表单目录路径无“职责”字段、“飞书渠道绑定”区块已删除、聊天提交未知结果提示位置变化，以及真实 daemon 的 `org.create` 返回 `tailnetInitialized: true`。
- 影响：该脚本不在任何 workflow 中；旧 Node 宿主路径的浏览器验收没有有效结论。
- 规避：无。
- 原决定：不修（owner 2026-11-14 裁定，随 GUI 单一启动改造与旧 Node 宿主一起退场）；不加 skip，不恢复旧宿主。`tailnetInitialized` 一组原因 UNKNOWN，建议 daemon 组织 / 网络维护者做一次定点核对。
- 状态更新（PR 3，2026-11-16）：Node 宿主已删除，该脚本现在经 Python 会话 host 运行（`mobe gui` / `mobe gui dev` 的真实命令）。实测 1 次：16 例中 6 通过、10 失败，通过与失败的用例集合和各自的首个失败位置（`chat-layout` 不可见、组织创建断言、`tailnetInitialized` 断言等）与删除前一致；没有新增失败。决定不变：仍不修，也不加 skip。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) B4 的逐例表；[dev CI 稳定化设计](../design/dev-ci-stability-2026-11-14.md) 工作包 C2。
- 负责人：GUI 单启动线；`tailnetInitialized` 核对归 daemon 组织 / 网络维护者。

## KP-077 external promotion 用例的应答与计数竞争

- 决定：已过时（外部提升流程已删除，归档 #2963）
- 核实依据：归档 PR #2963 同时移除外部提升路径和对应测试（`d1edc78b7c`）。

- 现象：`tests/shell/request_http/launch/test_external_promotion.py::test_initialize_reply_flushes_then_republishes_a_new_generation` 在读到 HTTP 应答后立即断言 `host.post_reply_takes == 1`，间歇得到 0。
- 影响：2026-11-15 的 `dev` push 中 5 次使 shard 变红；本地 10 次运行 1 次失败。
- 规避：无。
- 原决定：不修（owner 2026-11-14 裁定）。该用例仍在 `dev` 上并持续制造红色，建议向 owner 复核；复核前不改。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) F2；[dev CI 稳定化设计](../design/dev-ci-stability-2026-11-14.md) 的最新裁定段落。
- 负责人：request_http 宿主维护者（待 owner 复核）。
- 状态变化（Z-7 A1，#2963）：external promotion 随 `serve_external`、`nativeHost` 配置分支与 `tests/shell/request_http/launch/test_external_promotion.py` 一并删除，该竞争用例不再存在，问题随删除关闭；本条保留为历史。

## KP-078 `native-conformance` PR lane 的排队与下载超时

- 决定：已过时（原生一致性旧作业已退役，`8ddf9bb93e`）
- 核实依据：原 Forgejo 原生一致性工作流及其专用 runner 队列未随 GitHub 同步保留。

- 现象：`native-linux-arm64` 由单个 runner 串行执行，2026-11-15 从 00:41 到 19:05 首尾相接，单次 40 至 65 分钟（22 次成功、4 次取消）；`native-darwin-arm64` 在 PR 上 9 次失败，抽查的 2 次均为 Rust 工具链清单下载超时。
- 影响：PR 的 `native-summary` 长时间 pending 或为红；#2821 按变更范围路由后队列仍在。push 运行不含该 workflow。
- 规避：无。
- 原决定：Darwin arm64 待修（设计稿已有下载策略候选）；Linux arm64 只调查、不修、不删，等 owner 的平台决定。
- 依据：[dev 红色基线 2026-11-15](dev-red-baseline-2026-11-15.md) 2.4 节：CI job 155554、155614；其余 7 次 Darwin 失败未读。
- 负责人：CI 维护者；平台取舍归 owner。

## KP-079 bootstrap host 被 `kill -9` 后，陈旧的 `bootstrap.json` 使下一次准入失败

- 决定：已修复（v0.5.5.5，归档 #2858）
- 核实依据：归档 PR #2858 补齐已退出进程和 PID 复用时的陈旧启动记录回收（`94b869d945`）。

- 现象：ownerless 的 bootstrap host（GUI 托管的 `GuiRuntimeHost`，以及 Z-1 的 `BootstrapWireHost`）被 `kill -9` 后，`state/bootstrap.json` 留在原地；下一次 `BootstrapRuntime.admit` 以 “record belongs to another bootstrap instance” 失败，而两把锁此时已释放。Z-1 独立复核实测，GUI 路径同样如此。（Z-6b 删除 GUI 托管路径之后，只有 `BootstrapWireHost` 还会留下该记录。）
- 影响：手工删除该文件之前，该 home 无法再进入 bootstrap；在服务管理器（`KeepAlive`、`Restart=`）下表现为无法自愈的重启循环。
- 规避：确认没有 daemon 在运行后，删除该 home 的 `state/bootstrap.json`。
- 原决定：已修复（Z-2，两步）。第一步：准入确认 `bootstrap.json` 中的进程已退出（出生标识逐位一致）后删除陈旧记录，再重新获取准入。第二步（评审发现的回归）：为让 `daemon start` 认出 bootstrap，Z-2 新增了带 `phase: "bootstrap"` 的 `state/daemon.json`，它没有心跳，被杀后 `previous.py` 拒绝它（`previous daemon birth identity cannot be verified`），home 卡死；现在该标记记录自己的 `birthIdentity`，仅当操作系统明确报告该出生标识已不存在（且与 `bootstrap.json` 一致）时才与 `bootstrap.json` 一并删除。存活进程（出生标识一致）、缺少出生标识的标记、平台读不到出生标识的情形仍然 fail closed；serving daemon 的 `daemon.json`（无 `phase`）与 `.active_daemon` 心跳的校验没有放宽。第三步（Z-2 修复轮 3）：pid 被复用（出生标识与该 pid 上的存活进程不同，常见于重启后）视为已记录的 bootstrap 进程已退出，在准入锁内回收两份记录，不接管也不向任何进程发信号；此前该情形以 “PID has been reused; refusing takeover” 拒绝，在服务管理器下同样是重启循环。仍需手工清理的情形：标记缺少 `birthIdentity`，或平台无法读取出生标识；这两种情形仍 fail closed，需确认无 daemon 后手工删除 `state/daemon.json` 与 `state/bootstrap.json`。其余情形均自动回收。
- 实测（native 引擎，隔离短路径 home，`MOBE_OWNER` 未设置）：`daemon start` 后 `kill -9` 再 `daemon start` 退出码 0、`phase: bootstrap`、新 pid；经 `daemon run` 在 `awaiting-auth` 与 `authenticating` 阶段 `kill -9` 后重启均进入 bootstrap，随后 SIGTERM 退出码 0 且文件清理干净。回退 `previous.py` 的修复，上述三条集成测试与九条单元测试变红。真实 OIDC 登录与真实 Tailcat sidecar 未参与（用受控 identity 端口）。
- 依据：[daemon 先行设计](../design/daemon-first-init-login-decoupling-2026-11-15.md) 6.3 节第 1 条；Z-1 独立复核记录。
- 负责人：daemon 先行方案 Z-2 的实现者。

## KP-080 安装态 `mobe gui` 在 Windows 上不可用

- 决定：已修复（v0.5.5.5，归档 #3066）
- 核实依据：归档 PR #3066 引入跨平台锁、目录检查和标准输入停机。Windows 11 的历史复验见本条第二轮记录（`d7491409e6`）。

- 现象：wheel 的 `mobe gui` 现在与源码入口一样经 admission、`request_http` 与 Python 会话 host 启动，运行时目录用 `fcntl.flock` 与 `os.getuid`（`backend/platform_support.py`）。没有它们的平台在启动前得到 `GUI_RUNTIME_UNAVAILABLE`。此前 wheel 走无后端的静态服务，不需要这些能力，Windows 上可以打开占位页。
- 影响：只有 Windows 的 wheel；Linux 与 macOS 不受影响。Windows 原有的测试、门禁与 CI 目标保持不变，本条不删除任何一项。
- 规避：无；在 Linux 或 macOS 上使用 `mobe gui`。
- 原决定：不修。owner 2026-11-15 裁定当前只构建与验证 Linux 与 macOS（macOS arm64、Linux x64）；Windows 只登记不排期，不新增 Windows 代码或测试。
- 依据：[GUI 单入口计划 host-2-3](../design/gui-single-launch-plans-2026-11-15/host-2-3.md) 的 OD-4 与 2026-11-15 owner 决定段落；`tests/shell/gui/installed/test_installed_admission.py` 钉住无 `fcntl`、无 `getuid` 时的拒绝。
- 负责人：GUI 启动维护者；PR 6 之前把运行时锁改为 `kernel.ProcessFileLock`，之后再复核是否收录 Windows。
- 状态更新（2026-11-21，W1C）：owner 2026-11-21 解除「Windows 不排期」，并裁定业务代码不得「判断平台后直接 raise 拒绝 Windows」。
  `backend/platform_support.py` 及其 preflight 已删除：运行时单实例锁（`supervisor.lock`）改用 `kernel.ProcessFileLock`（POSIX flock / Windows LockFileEx，一次非阻塞尝试，第二个前台 GUI 仍得 `GUI_RUNTIME_BUSY`）；
  仅当 `<state_dir>/gui` 确实位于已验证的 Home 边界之内（且中间无逃逸出 Home 的 symlink/reparse）时只查形状（真实目录、非 symlink/reparse），不再重复 `st_uid`/`0o077`；
  凡 `home` 为空（如 Contract Mock）、显式 `HARNESS_STATE_DIR` 位于 Home 之外的外置状态根、以及没有 state 目录的临时目录兜底根，一律保留硬门（新建即 `harden_private_path`，状态根/兜底根与运行时子目录都过形状校验与 `private_tree_violation`，Windows 上为 DACL）；
  `--stdin-stop` 不再拒绝无 `signal.pthread_kill` 的平台，改经 `kernel.manysys`（`StdinStopWatcher` 与 `deliver_main_termination`：POSIX `pthread_kill`，无 `pthread_kill` 时 `_thread.interrupt_main(SIGTERM)`）投递同一清理控制流。
  `GUI_RUNTIME_UNAVAILABLE` 仍是已发布错误码，继续由运行时目录/日志/锁的真实失败产生，只是不再因平台产生。
  测试改为钉住「无 `fcntl`/`getuid`/`pthread_kill` 时不拒绝」（`tests/shell/gui/backend/test_source_platform_import.py`、`tests/shell/gui/installed/test_installed_admission.py`、`tests/shell/gui/startup/`）。
  Windows 真机结果：UNKNOWN，按 `scripts/verify/test-wheel-on-windows.ps1` 的 GUI 段验收（启动记录、`--stdin-stop` 退出且无残留子进程、第二实例被锁拒绝）；真机通过后再把本条改为已修复。

- 状态更新（2026-11-24，第二轮 Windows 11 真机验收，dev @ 14d37d8142，PR #3106 评论）：已修复。实机通过的项：
  `mobe init`、home/state 的 DACL（未出现 `unsafe-acl`）、198 字符深路径下 init/start/status/stop、`state\daemon.sock` 为 `windows-pipe-v1` 端点且 daemon 重启后 Named Pipe 名称轮换；
  GUI v1 启动 JSON、`url`、Windows 绝对 `handoff_path`、daemon 连接、第二实例 `GUI_RUNTIME_BUSY`，`--stdin-stop` 在管道单独关闭 stdin 时退出码 0 且无残留进程；
  `mobe login` 在进程内完成提交（辅助完成登录后 identity 为 authenticated，`daemon status --json` 退出码 0，无 `auth.login.begin failed`；首次无人辅助登录因超时得 `DEVICE_CODE_EXPIRED`），放入 sidecar 后设备注册生成 device identity、device、machine binding 与 device key；
  `tests/kernel/ipc/local_ipc` 25 passed / 21 skipped，`test_win32_pipe.py` 4 passed，无 `No module named 'pwd'`；Rust native launcher `cargo test` 52 passed / 0 failed。
  尾部问题另行登记：PTY 关闭方式下的 `--stdin-stop` 见 KP-136；Pi agent 见 KP-134；源码开发构建与 sidecar 见 KP-135。

## KP-081 非默认 home 的 per-user 服务单元以 0644 写入代理变量（可含 userinfo）

- 决定：接受（owner 2026-11-15，OD-Z7 选项 a）；发布说明列为已知问题；核实 2026-12-14
- 核实依据：`src/mobe/core/app/operations/service/types.py:28,137` 保留代理环境变量，`src/mobe/core/app/operations/service/manager.py:769` 仍按 0644 写入单元。沿用原接受决定。

- 现象：Z-8b 把 HTTP_PROXY / HTTPS_PROXY / NO_PROXY（含 URL userinfo）渲染进每-home
  的 launchd plist / systemd unit；单元文件仍按既有 `_atomic_write` 以 0644 写入。
- 影响：同机其他用户可读到代理凭据（当代理 URL 含 userinfo 时）。仅涉及配置了带凭据
  代理的非默认 home；默认 home 的固定单元名与既有模板行为不变。
- 规避：代理凭据使用仅本机可读的配置，或避免在代理 URL 中嵌入 userinfo。
- 原决定：接受（owner 2026-11-15，OD-Z7 选项 a）：照样渲染并保持 0644，不做过滤，
  不改 0600。
- 依据：PR #2830 Z-8 实施与 owner 决策记录（2026-11-15）。
- 观察（launchd 验收 2026-11-16）：该次验收渲染出的代理值不含 userinfo，所以只验证了渲染形态，没有验证含凭据时的暴露面；本条的决定不变。
- 负责人：daemon 生命周期维护者；发布说明列为已知问题。

## KP-082 per-user 服务单元的 `PATH` 以 `~/.local/bin` 开头

- 决定：待修（登记；launchd 验收 F1，读代码所得；负责人 per-home service line）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/operations/service/types.py:130-135` 中的 `ServiceConfig.path_env` 仍将用户的本地可执行目录排在前面。非默认 home 的子进程可能先找到另一套安装。

- 现象：`ServiceConfig.path_env` 以 `~/.local/bin` 开头（为了让 uv tool、pipx、codex shim 的 harness 可执行文件可被找到），非默认 home 的 daemon 经 `PATH` 按名字查找 `mobe` 或 harness 时，先命中该处的安装，而不一定是本单元所属的安装。
- 影响：同机存在多个安装时，daemon 派生的子进程可能运行另一个安装的 `mobe`；单元自身的程序路径不受影响（单元用绝对路径，见 D1/D3）。
- 规避：非默认 home 的子进程不依赖按名字查找 `mobe`；需要时在单元环境显式指定。
- 原决定：待修，未在 D1–D3 修复批次内处理；读代码所得，未实测。
- 依据：launchd 验收报告 F1（PR #2830，2026-11-16）。
- 负责人：per-home service line。

## KP-083 ownerless home 上显式 `daemon start` 之后 `mobe gui` 启动失败

- 决定：已修复（v0.5.5.5，归档 #2916）
- 核实依据：归档 PR #2916 使 GUI 子进程能够转发至处于引导状态的 daemon（`3396924ec5`）。

- 现象：本 PR 之后，ownerless home 上显式 `mobe daemon start`（或 `daemon run`）会留下一个持有该 home 两把锁的 bootstrap daemon；随后在同一 home 上 `mobe gui` 约 24 秒后以 `GUI_START_FAILED`（`request-http exited before publishing its private capability`）失败。dev 上是 `daemon start` 本身失败，GUI 反而可用。
- 影响：只有显式 `daemon start` / `daemon run` 能走到这条路径（`init`、`login` 与 GUI 自身的启动不会创建 bootstrap daemon）；仅限 ownerless home。
- 规避：`mobe gui` 之前先 `mobe daemon stop`。
- 原决定：待修，由 Z-6a（GUI 准入与 bootstrap daemon 的衔接）处理；本 PR 不触碰 `shell/impl/gui` 与 `request_http`。
- 依据：Z-2 第三轮独立复核的真实运行；[daemon 先行设计](../design/daemon-first-init-login-decoupling-2026-11-15.md) 6.3 节 GUI 准入一行。
- 负责人：daemon 先行方案 Z-6a 的实现者。
- 修复候选（Z-6a，2026-11-17，分支 `feat/z6a-gui-child-forwards-bootstrap`，#2916，待 CI/合入验收）：`GuiRuntimeHost` 先探测 home 的 daemon socket，daemon 以 bootstrap 应答时转发（不取锁、不写 `bootstrap.json`、不开日志、不 promotion），`serve_gui` 观察到 daemon 阶段或 epoch 变化时换端口与 bearer 重新发布，logout 之后只要所附 daemon 进程还活着就不接管锁；`mobe gui` 在 ownerless home 上同样先确保 daemon，并按 daemon 的 ping 阶段准入。回归测试：`tests/integration/gui_daemon_first`（真实进程、native 引擎：子进程附着、HTTP 登录与 initialize 在同一 daemon pid 内完成、logout 回到 bootstrap 后重新附着、真实 `mobe gui` 在 ownerless home 上启动 daemon 并在 GUI 结束后保留）在 dev 源码上红、本分支绿。已知限制：从未成功 ping 过的 daemon 没有记录 pid，之后的重开可能在 daemon 关闭与重开锁的间隙里托管；转发前只做一次 ping 校验，不是原子栅栏。未实测（UNKNOWN）：浏览器侧、真实 OIDC、macOS 与原生壳（Mac 复验清单见 Z-6a 计划）；owned home 上启动的 daemon 在 logout 后仍退出（计划 Q2），修复候选见下一条 Z-6pre。
- 修复候选（Z-6pre，2026-11-17，分支 `feat/z6pre-owned-start-survives-logout`，#2927，待 CI/合入验收）：owned home 上的 `daemon run` 以 `exit_unless_logout` 启动应用；纯 logout 停止后在同一进程进入同一条生命周期循环（不重复检查期望 identity generation，logout 后 login 记录已不存在）并回到 bootstrap，之后的 login 由同一 PID 服务。owner 在 logout 后仍存在的 home（`MOBE_OWNER`、部分移除）不能被 bootstrap 准入，维持原行为：进程以 0 退出。其余停止原因不变。回归测试：`tests/shell/cli/daemon/lifecycle/test_owned_start_logout.py`、`tests/integration/daemon_lifecycle/test_owner_homes.py`、`tests/integration/gui_daemon_first/test_owned_logout_reattach.py`（在 dev 源码上红、本分支绿；另含不同账号二次登录同一 PID 的测试）。未实测（UNKNOWN）：macOS、service unit 下的 `daemon service status`、真实 OIDC。
- 修复候选（Z-6b，2026-11-17，分支 `refactor/z6b-delete-gui-hosted-bootstrap`，待 CI/合入验收）：删除 GUI 托管 bootstrap。`local-gui` 子进程在任何阶段都不取 `daemon.lock` 与 identity 事务锁、不写 `state/bootstrap.json`、不开 onboarding 日志、不构造 `DaemonApplication`，也不再 promotion；无 daemon 应答的 ownerless home 上启动即以既有的 `BACKEND_UNAVAILABLE`（退出码 3）拒绝，重开阶段等不到 daemon 同样如此（见 KP-102）。因此 Z-6a 条目里的已知限制（从未成功 ping 过的 daemon 没有记录 pid，之后的重开可能在 daemon 关闭与重开锁的间隙里托管）不再存在：没有任何路径托管，`daemon_alive()` 不是 `True` 时只会在预算耗尽后拒绝。启动器的准入对 ownerless home 无钩子时也先探测 daemon，无应答为 `GUI_DAEMON_UNAVAILABLE`。仍保留：转发前只做一次 ping 校验，不是原子栅栏；`rotated_config`、`new_host` 与 `serve_external`、`nativeHost`、`bootstrap/response.py` 留给 Z-6c/Z-7。回归测试：`tests/integration/request_http/test_lifecycle.py`（真实子进程，ownerless 无 daemon：退出 3、无 `server.json`、锁未被取）、`tests/integration/gui_daemon_first/test_logout_reattach.py`（bootstrap 阶段 logout 后重新发布）及转发、启动器准入、架构测试。同一 PR 还修了被托管回退掩盖的 daemon 缺陷：bootstrap 阶段（登录后、initialize 前）的 logout 会让 daemon 以状态 1 退出（`previous process has not exited`，同进程重开 bootstrap 前没有删除自己的 `daemon.json` bootstrap 标记），回归测试 `tests/integration/daemon_lifecycle/test_same_pid_lifecycle.py::test_a_logout_before_initialize_keeps_the_process_and_serves_the_next_login`（在 dev 源码上红、本分支绿）。修复候选未经 CI，浏览器侧、真实 OIDC、macOS 与原生壳未实测（UNKNOWN）。
- 限制变化（Z-6c，2026-11-18，#2946，修复候选）：`rotated_config` 的换端口与每个阶段一个监听器的做法已删除，initialize 与 logout 在同一子进程、同一 endpoint 上原地换主体（新 bearer 与 generation，旧 bearer 401）；“转发前只做一次 ping 校验，不是原子栅栏”仍成立，换主体本身由一个不可变绑定的单次替换保证不跨主体分发。
- 限制变化（Z-7 A1，#2963，修复候选）：Z-6b 条目里留给 Z-7 的 `serve_external`、`nativeHost` 与 `bootstrap/response.py` 已删除，同一 PR 还删除了 `request_http bootstrap`（无主 home 上的 HTTP 登录进程）、`BootstrapHttpHost` 与终端登录循环 `launch_bootstrap_daemon`；`daemon run --bootstrap` 选项仍被接受、不再产生效果（删除该选项另行处理）。
- 状态变化（2026-11-19）：已修复，代码在 dev。#2916（Z-6a）、#2927（Z-6pre）、#2933（Z-6b）、#2946（Z-6c）与 #2963（Z-7 A1）均已合入，上文各“修复候选”行中的“待 CI/合入验收”不再适用。仍保留的限制：转发前只做一次 ping 校验，不是原子栅栏。未验证（UNKNOWN）：浏览器侧、真实 OIDC、macOS 与原生壳。
- 2026-11-19 更新（#2822 步骤 1–4，#2985、#2995、#2996 已合入）：daemon driver 下 `request_http` 由会话 host 在自己的进程内提供，`mobe gui` 只起一个 Python 子进程，不再有独立的 `local-gui` 子进程（`python -m mobe.core.edge.api.request_http serve` 作为独立入口仍在，仍接受 `local-gui` 配置，是否保留待 owner 决定）。上文各行里“子进程转发”“子进程附着”所描述的行为由该 host 进程承担；原地换主体的规则不变：新主体有新 bearer 与新 generation，旧 bearer 被拒，只是 bearer 在进程内由 watcher 交给 host，不再经过独立 endpoint，也不再写 `server.json`。启动记录的 `backend_pid` 为 `null`、`backend_endpoint` 为空串。上面的旧文字保留，描述 #2822 之前的行为。
- 2026-11-20 状态变化（owner 批准）：`python -m mobe.core.edge.api.request_http serve` 现在拒绝 `local-gui` 配置，以既有的 `CONFIG_INVALID` 退出码 2 退出，只服务 `local-operator`；前台的 GUI serve（`serve_gui`）已删除，`local-gui` 主体只由会话 host 在自己的进程内提供。上面 2026-11-19 更新里“仍接受 `local-gui` 配置，是否保留待 owner 决定”已不再成立。同批删除了 request_http 配置的 `transport` 块，配置文件里残留的 `transport` 键现在按未知键拒绝（`CONFIG_INVALID`，退出码 2）。

## KP-084 bootstrap daemon 上 `mobe daemon restart` 失败

- 决定：已修复（v0.5.5.5，归档 #2925）
- 核实依据：归档 PR #2925 在状态查询不可用时通过 ping 识别引导进程（`b19aefb44a`）。

- 现象：bootstrap 阶段的 daemon 不服务 `ps`，`mobe daemon restart` 以 `METHOD_NOT_FOUND`（`ps`）失败。
- 影响：仅 ownerless home 上正在运行的 bootstrap daemon。
- 规避：`mobe daemon stop` 之后 `mobe daemon start`。
- 原决定：待修，由 Z-4 处理。
- 依据：Z-2 第三轮独立复核的真实运行。
- 负责人：daemon 先行方案 Z-4 的实现者。
- 修复候选（Z-4，2026-11-17，分支 `feat/z4-cli-ensure-daemon`，#2925，待 CI/合入验收）：`daemon restart` 的状态闸门在 `ps` 以 `ACCOUNT_REQUIRED`、`METHOD_NOT_FOUND` 或 `CALLER_NOT_AUTHORIZED` 被拒时，用一次 `ping` 确认 daemon 处于 bootstrap，并以 `{daemon, agents: [], connectors: []}` 继续（没有可被打断的 turn）；结果的 `before`/`after` 对 bootstrap daemon 增加 `phase: bootstrap`。回归测试：`tests/shell/cli/ensure/test_restart_bootstrap.py`、`tests/integration/cli_ensure/test_bootstrap_restart.py`（在 dev 源码上红）。未实测（BLOCKED）：此容器里 `daemon restart` 的停止/启动段在隔离 home 上以 `SERVICE_SUPERVISION_LOST`（`service-account-home-mismatch`）结束，serving daemon 在未修改的 dev 上同样如此（KP-093 一类的隔离限制），所以受监管的整段重启只由单元测试覆盖，未在真实进程上验证。
- 修复候选（Z-4b，2026-11-17，分支 `fix/z4b-account-required-router-only`，#2944，待 CI/合入验收）：bootstrap daemon 对 serving router 自身分支应答的所有方法名（含 `ps`）返回 `ACCOUNT_REQUIRED`，不再是 `METHOD_NOT_FOUND`；`daemon status`、`daemon restart`、`doctor` 本来就接受两种码。回归测试：`tests/daemon/onboarding/wire`、`tests/daemon/ipc/router_only`、`tests/integration/daemon_lifecycle/test_ownerless_cli.py`。
- 状态变化（2026-11-19）：已修复，代码在 dev。Z-4（#2925）与 Z-4b（#2944）均已合入：`daemon restart` 的状态闸门对 bootstrap daemon 用一次 `ping` 确认后继续，bootstrap daemon 对 router 自身分支的方法名一律答 `ACCOUNT_REQUIRED`。上文“待修”“修复候选”各行描述的是合入前的状态。受监管整段重启只有单元测试覆盖，真实进程上的验证仍为 BLOCKED。

## KP-085 `login` 在网络隔离设置下仍联系身份 issuer

- 决定：待修（dev 既有；隔离探测时需避开）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/user/onboarding/credentials/oidc.py:225-258` 的登录请求未检查 `MOBE_NETWORK_ISOLATED`。该变量在 `src/mobe/core/app/application/onboarding/bootstrap/wire.py:192` 用于另一条路径。

- 现象：`mobe login` 即使设置 `MOBE_NETWORK_ISOLATED=1`，也会向配置的（公共）身份 issuer 请求 device code。Z-5 PR 2 之前 `mobe init` 在没有 owner 的 home 上也会（它内部运行登录）；现在 `init` 不再登录，只启动 bootstrap daemon，不联系 issuer（#2967）。没有账号的 home 上的首次登录现在由 daemon 联系 issuer，不再是 CLI 进程；`MOBE_NETWORK_ISOLATED` 对它仍不构成约束。
- 影响：dev 上既有行为，不是本 PR 引入；在隔离环境里探测 ownerless home 的人会无意触达公共 issuer（之前有两个 agent 因此误触）。
- 规避：在没有 owner 的 home 上不要运行 `mobe login`，除非 issuer 是受控的（测试 harness 的 `child_entry.py` 或 fake OIDC）。
- 原决定：待修（dev 既有，独立于 Z-2）。
- 依据：Z-2 第三轮独立复核；`MOBE_NETWORK_ISOLATED` 只约束 daemon 网络，不约束登录 CLI。
- 负责人：identity / login 维护者。

## KP-086 ownerless 准入的拒绝原因没有进入 `DAEMON_START_FAILED`

- 决定：待修（后续；需要新错误码，涉及 `src/mobe/error/codes.py`）；核实 2026-12-14
- 核实依据：`src/mobe/cli/commands/common/daemon_start.py:40-60,180-238` 的启动事件列表未包含 `BOOTSTRAP_LIFECYCLE_FAILED`，启动摘要仍不传递引导准入被拒的原因。

- 现象：ownerless 准入的每一种 fail-closed 拒绝（“previous process has not exited”、“PID has been reused”等）都让 `daemon start` 返回 `DAEMON_START_FAILED "daemon exited during startup with status 1"` 且 `recentLog: null`；真实原因只在 `state/daemon-launch.log` 中以 `BOOTSTRAP_LIFECYCLE_FAILED` 的自由文本出现。
- 影响：诊断需要读日志；行为与退出码正确。
- 规避：读 `state/daemon-launch.log`。
- 原决定：待修（后续）。`recentLog` 由 `daemon_start.py` 的 `_daemon_launch_log_summary` 有意恒置 null（任意 daemon 输出从不进入 CLI JSON）；它只透传白名单错误码与有类型的字段。让原因可见需要为这些拒绝定义新的稳定错误码并登记到 `src/mobe/error/codes.py`（并由 `kernel` 的 `ipc_errors.py` 转出），再加入该白名单，这两处超出本轮可改范围。另有一条不需要 `ipc_errors.py` 的路径：在 `common/daemon_start.py` 的 `_SAFE_DAEMON_STARTUP_EVENTS` 中增加一个只增不改的命名拒绝事件，由 daemon 写入 `daemon-launch.log`、CLI 透传；它是可行的，本轮有意推迟而不是被阻塞，未实现。两条路径都会改变 `DAEMON_START_FAILED` 数据的发布形状（Contract-Impact）。
- 依据：Z-2 第三轮独立复核；`daemon_start.py` 中 `_daemon_launch_log_summary`。
- 负责人：daemon 先行方案 Z-5 之前的 CLI 维护者。

## KP-087 `kill -9` 之后 `lastExitCode` 为 null

- 决定：待核实
- 核实依据：`src/mobe/core/app/operations/service/supervisor.py:83,96` 只解析数值退出码。需用隔离的 macOS 服务记录被强制终止后的 `launchctl print` 输出，判断缺失发生在报告还是解析阶段。

- 现象：管理器因 `kill -9` 重启 daemon 后，`daemon service status` 的 `lastExitCode` 为 null。
- 影响：状态里缺少上一次退出的信息；不影响监管判定。
- 规避：无。
- 原决定：待测，原因未查（launchd 的 `last exit code` 行在被信号杀死时的形态未知）。
- 依据：launchd 验收报告 F5（PR #2830，2026-11-16）。
- 负责人：per-home service line。

## KP-088 pytest 对不存在的测试路径收集 0 项

- 决定：待核实
- 核实依据：本次用锁定环境和 `pytest -q` 指向原错误路径 `tests/daemon/composition/service`，得到明确的路径不存在提示及退出码 4。需还原原命令和收集设置，解释当时的退出码 5。

- 现象：给 pytest 一个不存在的路径时验收得到收集 0 项、exit 5；交接任务给的路径 `tests/daemon/composition/service` 实际为 `tests/daemon/application/composition/service`。
- 影响：路径写错时只有 exit 5，没有“路径不存在”的明确提示，容易被当成“通过”。
- 规避：运行后核对收集到的数量；本批验证命令使用现有路径。
- 原决定：待测；未调查 pytest 配置（`-q` 或 addopts 是否吞掉 “file or directory not found”）。
- 依据：launchd 验收报告 F6（PR #2830，2026-11-16）。
- 负责人：per-home service line。

## KP-089 systemd 上“按请求停止”与“失去监管”无法区分

- 决定：待修（launchd 的 doctor 已区分，见 F2；systemd 需要 `SubState`/`ActiveState` 进入状态；负责人 per-home service line）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/operations/service/types.py:95-110` 未保留 systemd 的详细状态。`src/mobe/cli/commands/daemon/service.py:862-870` 要求单元已卸载才判为按请求停止。

- 现象：launchd 上 `daemon stop` 即 bootout，单元“已安装、未加载、无 daemon 服务”，doctor 现在把它报为 warn（`stopped-on-request`）。systemd 上 `systemctl stop` 之后单元仍是 loaded，状态里没有 `ActiveState/SubState`，与崩溃循环无法区分，仍按 `lost` 报失败。`daemon service status` 的 `supervision` 在两个平台上仍为 `lost`（契约的三值不变）。
- 影响：systemd 上一次有意的停止在 doctor 中仍显示红。
- 规避：`mobe daemon start` 之后恢复。
- 原决定：待修；需要把 systemd 的 `ActiveState/SubState` 放进 `ServiceStatus`。
- 依据：launchd 验收报告 F2（PR #2830，2026-11-16）；`tests/shell/cli/lifecycle/service/test_program_and_install.py`。
- 负责人：per-home service line。

## KP-090 `daemon stop` 超时消息在未观察 socket 的情况下声称 socket 已关闭

- 决定：已修复（v0.5.5.5，归档 #2830）
- 核实依据：归档 PR #2830 的停机超时应答改为报告实际观察到的 socket 状态（`ef997a1110`）。

- 现象：`common/daemon_stop.py` 的 `DAEMON_STOP_TIMEOUT` 消息固定为 “daemon socket closed but teardown did not finish within …”。launchd 验收中，已装但未加载的单元旁边有 detached daemon 时，`daemon stop` 既不 bootout 也不发 IPC shutdown，102 秒后以该消息失败，而 socket 从未关闭。
- 影响：消息误导（已修）。
- 规避：不再需要。
- 原决定：已修（PR #2830 修复轮，2026-11-16）：D2 路由修复消除了未发 shutdown 的路径，消息本身改为 “daemon teardown did not finish within Ns (<detail>; the control socket is gone | is still present | could not be checked)”，在超时时观察 socket；`daemon_stop.py` 属 `daemon_stop.py` 允许范围。
- 依据：launchd 验收报告 D2（PR #2830，2026-11-16）；`tests/shell/cli/lifecycle/service/test_stop_timeout_message.py`。
- 负责人：per-home service line。

## KP-091 serving 启动恢复的设备登记与 logout 竞态

- 决定：待观察，低严重度（Z-3；恢复在登记后重读 owner 并中止 initialize；任何回执都不会为其他 owner 完成；残留的 pending 设备回执在下次启动被日志重整为 unknown）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/application/onboarding/lifecycle/recovery.py:307-319` 在设备登记返回后重读 owner，能中止后续操作。登记与登出尚未共用同一事务锁。

- 现象：Z-3 的 serving 启动恢复在独立线程中登记设备（可能涉及网络）。若此时用户 logout，provisioner 仍可能把设备记录写给原 owner；恢复在登记返回后重读 owner，发现已变化即中止、不写 initialize 回执，但不删除这条设备记录。
- 影响：登出后 home 里可能残留旧 owner 的设备记录；其他 owner 登录时 `deviceReady` 因 owner 不符保持 false，恢复遇到他人设备记录会整体跳过。未观测到数据损坏，也没有真实 issuer/Tailcat 下的复现，竞态本身 UNKNOWN。
- 规避：logout 后重新登录前不依赖该设备记录；必要时手工清理设备记录。
- 原决定：待观察，不在 Z-3 内扩大范围；需要 identity 的 logout 与 provisioning 共享事务锁才能根治。
- 依据：`src/mobe/core/app/application/onboarding/lifecycle/recovery.py` 文件头决策块。
- 负责人：daemon onboarding 维护者。
- 更新（2026-11-16，验证复核，上文保留）：竞态本身严重度低。恢复在 provisioning 后重读 owner，owner 已变则不推进任何回执，故不存在为其他 owner 完成的回执；被中断时遗留的 pending 设备回执在下次启动由日志重整为 unknown。provisioning 是本地 `genkey` 子进程（15 秒上限），不访问网络，窗口很短。上文“恢复遇到他人设备记录会整体跳过”已不成立：现在恢复与 bootstrap `device.ensure` 一样为当前 owner 重新登记旧记录。残留的仅是已登出后可能多出一份旧 owner 的设备记录，登录新 owner 时会被改写。

## KP-092 `daemon stop` 的应答无法表达“存在不可归属的单元，监管者可能重启 daemon”

- 决定：已修复（v0.5.5.5，归档 #2830）
- 核实依据：归档 PR #2830 新增 `supervisorMayRestart`，可表达监管者可能重启的状态，未改变归属规则（`2d8f9f8816`）。

- 现象：本 home 已安装或已加载的单元若不可归属（外来、不安全、或另一安装的解释器），`installed_supervisor()` 返回 None，`daemon stop` 只做 IPC shutdown 并返回 `ok: true`、`teardownCompleted: true`；KeepAlive/`Restart=always` 会在数秒后重启 daemon（launchd 验收 N1 中 `runs` 1→2）。
- 影响：应答的 `ok`/`teardownCompleted` 对“服务已停止”给出错误印象。N1 之前同一安装的另一种解释器拼写被误判为外来，现已修复；真正外来的单元仍会出现这种情况。
- 规避：stderr 仍输出 `warning: ... not attributable ...`；用 `mobe daemon service status --json` 查看 `attributed`/`ownershipReason`。
- 原决定：方案 B（所有者，2026-11-17）：保持 `ok: true` 与 `teardownCompleted`（语义不变：daemon 已完成拆除），对“已加载且不可归属”的单元新增加性字段 `supervisorMayRestart: true` 与 `unattributedSupervisor`（`platform`/`unit`/`attributed: false`/`ownershipReason`，字段名同 `daemon service status --json`，不含单元路径）。无此类单元时两个键都不出现（与 `survivingPid` 的可选字段做法一致）。读法：`teardownCompleted: true` 只说明这次停止完成了拆除，`supervisorMayRestart: true` 才说明管理器可能随后重启 daemon。契约见 `contract/daemon-lifecycle/service-supervision.md` 的 Stop routing。
- 状态：已缓解。剩余：只读 `ok` 的调用方仍不会被告知；仅“已安装未加载”或“已加载但无单元文件”的情形仍只有 stderr 警告或无信号，不出字段。
- 依据：launchd 验收报告 N1（PR #2830，2026-11-16）；`tests/shell/cli/lifecycle/service/test_same_installation_stop.py`。
- 负责人：per-home service line。

## KP-093 没有受支持的办法隔离管理器启动的 daemon 的环境

- 决定：待修（登记；launchd 验收 F3；负责人 per-home service line）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/operations/service/identity.py:121` 仍拒绝与账号目录不符的隔离 HOME。原服务管理器启动路径没有提供独立的验收环境。

- 现象：原装单元以真实账号 `HOME` 启动 daemon，不带任何隔离变量；usage 采集会读取 `$HOME` 下各 harness 的凭据文件，home 级没有开关可关，只有环境变量 `MOBE_USAGE_DISABLE`。
- 影响：只影响测试与验收：在共享机上无法用原装单元启动一个不触碰真实凭据的 daemon。验收只能经放在 `PATH` 最前的 launcher，因而“原装 console script 经 launchd 运行”未实测。
- 规避：验收用 launcher 固定设置隔离变量；单元测试用 fake。
- 原决定：待修，未在本批次处理。
- 依据：launchd 验收报告 F3（PR #2830，2026-11-16）。相关条目：KP-280、KP-237（隔离 `HOME` 下 supervisor 按契约拒绝，doctor 与升级自动重启都无法在隔离环境验证）。
- 负责人：per-home service line。

## KP-094 恢复期间 status 暂列 device.ensure

- 决定：不修（Z-3；瞬态，需要新增状态字段即契约变更；owner：daemon onboarding 维护者）；Z-5 起 daemon 驱动的首次登录在设备登记失败时也会停在这个状态（#2958）；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/api/request_catalog/onboarding/projection/__init__.py:35` 在设备未就绪时仍可列出 `device.ensure`，而 `src/mobe/core/app/application/onboarding/account_lifecycle.py:845` 拒绝在服务状态下调用它。

- 现象：serving 启动恢复正在登记设备时，`onboarding.status` 返回 `deviceReady:false`、`nextActions:["device.ensure"]`，而 serving 阶段拒绝 `device.ensure`（`CALLER_NOT_AUTHORIZED`）。恢复完成后 `deviceReady:true`、`initialized:true`、`nextActions:[]`。
- 影响：短暂窗口内提示的下一步不可执行；provisioning 失败时（日志只在恢复面记录至多 8 条失败回执）该提示持续到下次成功启动，此时也是 serving 拒绝的状态。
- 规避：等待恢复完成或重启 daemon 触发下一次尝试；以 `deviceReady`/`initialized` 而非 `nextActions` 判断是否完成。
- 原决定：Z-3 不修。要让 status 表达“恢复进行中”需要新增状态字段，属于契约变更（`request_catalog`、OpenAPI），不在本任务的协调区之外改动。
- 依据：Z-3 独立验证发现 F4；`lifecycle/recovery.py` 文件头决策块。
- 负责人：daemon onboarding 维护者。
- Z-5 更新（#2958）：daemon 驱动的首次登录（`auth.login.begin` 带 `until: serving`）在设备登记失败时仍然成功：登录结果的 `completion.device.ready` 为 `false`、`retry` 为 `serving-start`，初始化回执停在 `promoting`，同一进程进入 serving，此时 `onboarding.status` 就是本条描述的状态（`deviceReady:false`、`initialized:false`、`nextActions:["device.ensure"]`，serving 拒绝该方法）。恢复在 promote 之后的启动里也会运行（以前只在普通启动里运行），每次 serving 启动仍只尝试一次，所以这次登录所导向的启动里，登录结果之后几秒就有一次尝试，只有它也失败时才停在该状态直到下次 serving 启动；设备登记成功后 `initialized` 才变 `true`。GUI 在这个状态下的实际显示未运行（UNKNOWN）。决定不变：不修，未新增状态字段。

## KP-095 原生壳每次启动换端口，GUI 的 `localStorage` 不跨启动保留

- 决定：不修（OD-4 默认 `--port 0`，待 owner 确认）；核实 2026-12-14
- 核实依据：`clients/native/launcher/src/child.rs:55` 仍传 `--port 0`。端口变化会改变浏览器源，依赖 localStorage 的状态不能假定跨启动可用。

- 现象：原生壳以 `mobe gui --port 0` 启动，每次得到新的回环端口，即新的源；GUI 唯一写入 `localStorage` 的值（Squire 身份存储，`gui/src/app/capabilities.tsx`）按源保存，所以每次启动都从空开始。
- 影响：只影响原生壳；浏览器里固定端口的 `mobe gui` 不受影响。会话本身在 host 内存中，本来就不跨启动。
- 规避：无。
- 原决定：不修，按计划 OD-4 的默认值（`--port 0`）；固定端口回退方案的取舍待 owner 确认。
- 依据：`docs/design/gui-single-launch-plans-2026-11-15/shell-6.md` F7、OD-4；由代码推得，PR 6c 未单独测量。
- 负责人：原生壳维护者与 GUI 线。

## KP-096 原生壳的 WKWebView 数据不随 `HOME` 重定向

- 决定：不修（记录位置与选择性清理；冒烟只列出不删除；真实薄壳非服务路径与选择性清理已测，服务/GUI ready 待专用测试账户）；核实 2026-12-14
- 核实依据：`clients/native/src-tauri/src/main.rs:11,115` 处理应用日志位置，未为 WKWebView 指定独立数据目录。原真机记录中的缓存限制仍须纳入隔离方案。

- 现象：即使覆盖 `HOME`（以及 `MOBE_HOME`），WKWebView 仍把数据写到真实账号的 `~/Library/WebKit/com.hyprial.mobe`、`~/Library/Caches/com.hyprial.mobe`、`~/Library/HTTPStorages/com.hyprial.mobe.binarycookies`；壳自己的 `launcher.log` 随 `HOME` 写到 `<HOME>/Library/Logs/com.hyprial.mobe`。共享安装后的薄壳按当前代码在同一目录写 `bootstrap.log`；#2840、PR 6c 与 2026-12-11 旧候选的隔离运行实测了 `HOME`/WKWebView 重定向边界，薄壳真实 DMG 尚未复测。
- 影响：在开发机或共享 runner 上跑冒烟，会在该账号下留下（或改写）这些条目；它们与 mobe home 无关。2026-12-11 起 app 与 CLI 默认共享同一个 `~/.mobe`、脚本安装回执和 uv tool 环境，不能再沿用“app 有独立 home，卸载时连 home/daemon 一起删”的假设。显式非空 `MOBE_HOME` 仍是隔离入口；测试还必须隔离 XDG/uv/tool 路径，并只停止本次运行的进程和服务。
- 规避：只删除有前后记录证明由本次测试新建的条目，删除前逐项核对精确名称和 birth time；不要删除整个 WebKit/cache 目录，也不要在 app 移除或测试清理时删除共享的生产 `~/.mobe`、安装回执、console script 或 uv tool 环境。daemon 只能用隔离 home 自己的记录与测试解释器核对后停止；测试创建的 launchd 项必须核对 label、plist、program 与 home 后单独移除。选择性步骤见 `packaging/clients/README.md` 的 App data and selective cleanup。
- 本地 Tauri 验收路径：macOS 的 `/tmp` 是指向 `/private/tmp` 的 symlink。2026-12-11 实测，同一 app 经 `/tmp/...` 启动时，Tauri `StartingBinary` 在 launcher 子进程之前拒绝含 symlink 祖先的路径，未产生 GUI child、home 初始化或 launcher log；改经 `/private/tmp/...` 后同一 app 正常启动。这是测试路径陷阱，不通过开启 dangerous symlink-relaunch 特性掩盖。本地验收的 app 必须使用无 symlink 祖先的 physical path，同时 socket parent 仍需足够短。
- 原决定：不修。壳不配置 webview 数据目录；打包脚本只列出可能留下的条目，不删除。`smoke_bundle.py` 清理自己启动的进程与隔离根，不推断无关账号状态的所有权。2026-12-12 真实薄壳候选已完成非服务安装故障、missing-interpreter、外部 SIGTERM/SIGINT 与选择性清理；服务/GUI ready 因 launchd 必须属于真实账户而仍待专用测试账户（BLOCKED/UNMEASURED）。不能把 fake-app 测试当作真机验收通过。
- 依据：#2840 合入评论第 3 项；PR 6c 证据；2026-12-11 共享安装 phase-1 的物理路径对照与选择性清理实测。历史 bundled-runtime 的验证记录不构成现行薄壳验收证据。
- 负责人：原生打包线。

## KP-100 仓库里的 workflow 条件不是签名凭据的安全边界

- 决定：采用 2026-12-15 owner 方案 B，替换下方的 S4a 专用 runner 与持久 keychain；真实正式签名和公证仍为 UNKNOWN。
- 核实依据：`.github/workflows/package-clients.yml` 的 `desktop-macos-signed` 声明托管 macOS runner 和 `release-signing` 环境。仓库内的条件判断不能单独证明外部审批或密钥访问控制已生效。

- 现象：Forgejo 运行的是被推送或被派发的那个 ref 上的 workflow 文件，workflow 里的触发条件与 `if:` 只约束这一份文件。有写权限的人推一个新分支，带一份改过的或全新的 workflow（`runs-on: [release-macos-arm64]`），就能在发布 Mac 上运行任意代码并读取任何仓库 secret；`secrets` 是仓库级的，只对 fork 来的 `pull_request` 置空。Forgejo 文档（admin/actions/security.md "Preventing Arbitrary Workflow Execution"）明说分支保护不是 workflow 的安全边界。
- 实例读数（2026-11-17，只读 API，Forgejo 16.0.5）：dev、main 的分支保护设了 `protected_file_patterns: .github/workflows/**`，但 `apply_to_admins: false`；没有 tag 保护；`release-macos-arm64` 是实例级 runner（owner、repo 都为 0）；`workflow_dispatch` 在本仓库用于过未受保护的分支。
- 影响：如果把 Developer ID 证书或公证凭据配成本仓库的 secret，或让 CI job 能用 runner 账号 keychain 里的签名身份，就等于交给每一个有写权限的人和实例上每一个能用该 runner 标签的仓库。
- 现状：没有任何 workflow 签名或公证，Forgejo 上没有配置签名 secret；`tauri.conf.json` 只做 ad-hoc 签名。`tests/tooling/release/shell/signing/test_no_signing_in_ci.py` 防止 workflow 重新出现签名凭据名、`notarytool`/`stapler`、keychain 导入或非 ad-hoc 的 `codesign --sign`，但它只是本仓库文件的回归检查，同样不是安全边界。打包脚本的 tauri-cli 默认装到新的临时目录并在退出时删除（CI 调用时是 `RUNNER_TEMP` 下的每次运行目录），不再复用持久的 `~/.cache` 工具目录；2026-11-17 起候选 workflow 只由 `workflow_dispatch` 手动触发，是该脚本的薄调用，打包期间由开发者本地运行脚本。
- 原决定：签名不进 CI。Developer ID 证书留在打包用的 Mac 上；签名与公证推迟到另行规划的工作。如果将来要自动签名，必须先在 Forgejo 与 runner 一侧解决（例如签名 runner 只注册给一个只有 owner 有写权限的独立仓库，或使用不跑 CI 的独立 macOS 账号），仓库里的 workflow 条件不是安全边界。runner 账号是否持有签名身份的只读核对由 owner 另行处理。
- 安装签名身份（owner 2026-11-18）：owner 决定把 Developer ID Application 身份装进打包 Mac 的登录 keychain，并接受由此带来的后果——该 Mac 上的 CI runner 与它是同一个 macOS 账号，keychain 解锁期间，任何能用该 runner 的仓库、任何被推送分支上的 workflow 都能用它签名。安装由 owner 手动运行引导脚本 `./scripts/build/import-app-dev-id.sh`（它只驱动 `scripts/build/setup-macos-signing-identity.sh` 的子命令；`packaging/clients/README.md` “Installing the signing identity”）；代价更小的缓解是用 `--keychain` 放进不在搜索列表里、只在签名时解锁的单独 keychain。签名与公证本身仍推迟，workflow 仍不签名。
- 依据：PR #2889 评论 37622、37765；PR #2899 评论 37804、37806、37808、37809；Forgejo 文档 admin/actions/security.md、user/actions/reference.md、admin/actions/registration.md。
- 负责人：owner（Forgejo 设置与 runner 注册）；原生打包线（workflow）。
- 原决定反转（2026-11-19，owner；Developer ID 签名里程碑 2）：上文“签名不进 CI”作废。owner 选择在 runner 上签名：runner 账号的登录 keychain 里已装有一个有效的 Developer ID Application 身份和 notarytool 凭据 profile，探测 run 证明 `release-macos-arm64` 的 job 能非交互地签名（hardened runtime + timestamp）并查询公证历史；runner 跑在已登录的 Aqua 会话里，keychain 已解锁。理由：签名与公证由同一台打包 Mac 上的同一份脚本完成，产物可以由 CI 手动产出并留证据，不再依赖有人在终端里手动运行。签名只有一个入口：`scripts/build/package-macos-shell.sh --developer-id`（显式身份 `--identity <40 位 SHA-1>` 或 `--discover-identity`、显式 `--notary-profile`、必须 `--source-sha`），它调用 `packaging/clients/sign_bundle.py`，所有 `codesign --sign`、`notarytool`、`stapler`、`spctl` 调用都只在这个文件及其 `packaging/clients/signing/` 下的 `modes.py`、`notary.py` 里；只有一个 workflow `shell-macos-signed.yml` 传这个开关，只有 `workflow_dispatch` 触发，不读任何 Apple 相关 secret（Forgejo 上仍未配置），`shell-macos-candidate.yml` 仍是 ad-hoc；不带开关时脚本的阶段、产物与文件名与之前完全相同；`tauri.conf.json` 仍为 `signingIdentity "-"`、`hardenedRuntime false`。失败即失败（fail closed）：任何签名、公证或检查失败都让整次运行失败，没有退回 ad-hoc 的路径，失败的签名运行不收集任何 dmg，只留 `NOT-SIGNED.txt`、`BUILD-INFO.txt` 与证据（`packaging/clients/README.md` “Developer ID signing”）。
- 仓库检查拦不住这件事：手动触发的 workflow 使用被触发提交上的 workflow 文件（其内联步骤也来自它），而之后执行的脚本来自输入 `source_sha` 的检出；能推分支的人可以同时改这两者；真正的控制点在仓库之外——Forgejo 上谁能推分支、谁能触发 workflow、哪些 job 跑在这台 Mac 的同一账号下，以及 keychain 允许哪些程序使用私钥（见下方 2026-11-19 PR #2980 评审记录）。`tests/tooling/release/shell/signing/test_signing_only_by_switch.py`（原 `test_no_signing_in_ci.py`）只防止签名被**意外**打开（开关只在一个手动 workflow 里出现、其他 workflow 仍不签名、不引用 Apple secret、不改 keychain、打包脚本自己不调用 Apple 工具），不防故意滥用；`test_identity_setup_policy.py` 不变，安装身份的脚本仍不得出现在任何 workflow 里。
- 重启：登录 keychain 只在已登录的桌面（图形界面）会话里是解锁的。Mac 重启后若没有人在图形界面登录，登录 keychain 是锁着的；这种情况**未测试**（没有为此重启过）。此时 workflow 的行为必须是**失败，而不是挂起等待**：`sign_preflight` 在长构建之前用该身份给一个临时文件试签名（`codesign --timestamp`，上限 120 秒，之后删除），锁着的 keychain 让它失败，若 `codesign` 等待对话框则 120 秒上限到期，同样失败；`sign_bundle.py` 的每个子进程都有超时、stdin 为 `/dev/null`，不可能回答任何提示，并在第一次真正签名前再试签一次（长构建期间钥匙串重新上锁时约 2 分钟内失败）；job 上限 180 分钟。整次运行失败，不产出任何 dmg。以上“失败而非挂起”由设计与假 keychain 测试保证（推断），真实重启场景未实测。之后如何解锁（谁、在什么会话里、是否允许无人值守解锁）是未决问题，本次不解决，也不在 workflow 或脚本里解锁 keychain。
- 源 remote 与分发（owner 2026-11-19 决定）：签名 workflow 把 `MOBE_BUILD_SOURCE_REMOTE` 固定设为 `PUBLIC_SOURCE_REMOTE`（`resources.py` 的常量，构建钩子唯一接受的值），不是 workflow 输入。全部代码将镜像到 GitHub，仓库很快从内部服务器迁到 GitHub。迁移完成之前，签名包**仅供内部验证，不得对外分发**：包里记录的提交在 GitHub 上可能不存在，安装后的 `mobe gui dev` 会取不到源码。迁移之后的规则：对外分发的包必须用 GitHub 上已经存在的提交构建。`BUILD-INFO.txt` 写明“仅供内部验证”（或 wheel 没有记录公开 remote 时写“不可分发”），并说明对外分发要求记录的提交存在于公开 remote、构建本身无法核对；构建不会联系 GitHub。
- 外部依赖：每次签名运行依赖 Apple 的公证服务与时间戳服务（每次两次提交：app 的 zip 与 dmg）。实测一次早期提交等待了 62 分钟，此后测得的每一次都在 2–4 分钟；`sign_bundle.py` 默认等待 30 分钟，签名 workflow 传 20 分钟（时间预算见下方 PR #2980 评审记录），job 上限 180 分钟。等待超时不会重新提交，失败信息里给出提交 id。服务不可用时签名运行失败，不降级。
- PR #2980 评审记录（2026-11-19，GUI 线设计评审 38554 与 #2965 复评 38551）：
  - 哪些代码在钥匙串解锁时运行（更正上文“能推分支的人”的说法）：签名 workflow 的文件与内联步骤来自被触发的提交（`GITHUB_SHA`，派发时该 ref 的顶端）；之后执行的每个文件来自 `source_sha`。检出步骤先以深度 1 抓取被触发的提交，`source_sha` 不是它时再加深到 20 代，在运行检出里的任何文件之前，要求 `source_sha` 是该提交本身或其 20 代以内的祖先（`git merge-base --is-ancestor`，抓不到即拒绝），否则失败。因此被执行的代码处在某个由有写权限的人推送、由能派发的人选中的 ref 的历史里；只存在于 fork 的 PR ref 或别的分支上的提交会被拒绝。它挡不住有写权限的人把任意提交（包括第三方的）推进一个分支再派发。`shell-macos-candidate.yml` 与 `kp027-native-candidate.yml` 的 `source_sha` 仍可是任意可抓取的提交，且跑在同一台 Mac 的同一账号下（本 PR 未改，是否加同样的检查由 owner 定）。
  - 风险范围（读 workflow 文件得出）：落在这台 Mac 上的 job——`native-conformance.yml` 的 `native-darwin-arm64`（`release-macos-arm64`；`pull_request` 指向 dev、main、`intg/**`、`release/**`、`refactor/reconstruct-modules`，以及 push 到 dev：PR 的代码在这里运行）；`kp027-native-candidate.yml` 的 `native-darwin-arm64`（`release-macos-arm64`；push 到 `kp027/**`，以及手动派发）；`e2e-macos-credentialed.yml` 的 `controlled-real-env`、`e2e-macos-isolated.yml` 的 `isolated-macos`（`macos-host`；push `v*` tag、定时、手动）；`e2e-provider-calibration.yml` 的 `calibrate`（`macos-host`；push `v*` tag 且命中路径、手动）；`shell-macos-candidate.yml` 与 `shell-macos-signed.yml` 的 `package`（`release-macos-arm64`；只手动）。实测（planner，按 runner 列表与进程名）：`release-macos-arm64` 与 `macos-host` 是同一台机器、同一个 macOS 账号下的两个 runner 进程，共用登录钥匙串；所以以上每个 job 在钥匙串解锁期间都能使用签名身份与公证凭据。
  - Forgejo（owner 决定，2026-11-19）：实例只在内部使用，只有内部账号能开 PR 或推送，owner 据此接受目前的暴露；fork PR 的审批设置未查看（不是一个声称的值）。
  - 仓库公开之前必须满足的条件（本次不解决）：开发迁移计划（PR #2849，`docs/design/github-development-migration-2026-11-15.md`）的 D3 等决定没有提到 Developer ID 签名、登录钥匙串里的身份或公证 profile。今天的做法（身份放在同时为 PR 跑 CI job 的账号的登录钥匙串里，例如 `release-macos-arm64` 上的 `native-darwin-arm64`）只在每个能推送或开 PR 的账号都是内部账号时可接受；仓库公开后，一个由 PR 触发、跑在这台 Mac 上的 job 会让未经审查的外部代码使用签名身份与公证凭据，仓库里的检查防不住。公开之前必须二选一（不在此选定方案）：要么持有身份的机器 / 账号上不运行任何由 fork 或 PR 触发的 job（专用签名 runner 或专用 macOS 账号、只跑可信 ref、手动审批），要么身份离开 CI 账号。
  - 时间与取消：Forgejo runner 的 `runner.timeout` 与实例的 job 超时默认都是 3 小时，这台 runner 实际配置的值未知（问 owner）。因此 job 上限 180 分钟（job 准备 5、检出 15、打包 140、上传 15、尾部 5），公证等待每次 20 分钟（两次完整提交各按 20 分钟等待加 10 分钟上传上限、2 分钟等待余量、2 分钟取日志计算；run 65142（深度 100）与 65221（深度 1）的检出都在 5 分钟上限处被杀，当时主机负载 220–385，同一提交从主机经 ssh 以深度 1 抓取用了 46 秒、118 MiB；测试按文件里的数字核对总和）；等待更久则失败并记下提交 id。实测（2026-11-19 本机）：409 MB 的 app 上传超过 5 分钟，Apple 的 history 在第 1 秒就列出了该提交，而不带 `--wait` 的 `notarytool submit --output-format json` 在这 300 秒里什么也没打印（该提交因此用掉、id 未进证据，是改为轮询 history 的原因）。runner 取消或超时时对步骤的整个进程组发 SIGKILL（runner v13.0.0 源码 `act/common/cmdgroup.go`；版本号取自本仓库 job 日志的首行），任何处理函数都不会运行：`sign_bundle.py` 在每一步之后原子地重写证据 JSON；提交改为不带 `--wait` 的 `submit`，上传期间每 15 秒查一次 `notarytool history`，Apple 一列出新提交就记下 id 并写盘，然后 `wait`；打包脚本在输出目录一建立就写一份“未完成”的 `NOT-SIGNED.txt`，只在全部通过时删去。并发组改为固定的 `shell-macos-signed`，不与 candidate 共用（candidate 的 `cancel-in-progress: true` 可能在公证等待中取消签名运行）。
  - 冒烟落在最终产物上：`--verify-only --extract-to` 只读挂载最终 dmg，用 `ditto` 拷出 app，加上浏览器下载形式的 `com.apple.quarantine`，校验后卸载；两个冒烟都对这份拷贝运行；被挂载 dmg 的 SHA-256 必须等于收集到输出目录的那份（连同 manifest 与 SHA256SUMS，都要等于 `--verify-only` 核对过的值）。冒烟直接执行二进制，不经 LaunchServices：没有 app translocation，也没有首次打开的对话框，所以这不等于经 Finder 的首次启动（仍由 owner 验证）。
  - 静态库（`ar`、`*.a`）：保持拒绝（签名前失败）。理由：静态库运行时不加载，发出的 app 不需要它；codesign 无法签它里面的目标文件；Apple 公证服务是否反对 `.a` 里未签名的目标文件**未实测**（实测的 bundle 里没有）。若将来出现：实测公证是否原样接受（接受则放行并记录），或在 staging 时去掉该文件；两者都未实现，没有剪掉它们的决定。归档扫描也在不带开关的 `verify_bundle` 阶段运行，依赖一变普通构建就会失败。
- 原决定再次反转（2026-11-20，owner）：打包完全离开 CI。上文 2026-11-19 的“只经手动 workflow `shell-macos-signed.yml` 签名”作废，ad-hoc 的 `shell-macos-candidate.yml` 也一并删除；没有任何 workflow 打包、签名或公证。macOS 包（ad-hoc 或 Developer ID）只由操作者在打包 Mac 上手动运行 `scripts/build/package-macos-shell.sh`（签名用 `--developer-id`，脚本与 `packaging/clients/sign_bundle.py`、`packaging/clients/signing/` 行为不变），步骤写在 `packaging/clients/README.md` “Package by hand”。这推翻了 GUI 线此前要求的“单独的签名 workflow”。
  - “CI 不签名”靠的是没有 workflow，而不是隔离：签名身份与公证 profile 仍在登录 keychain 里，runner 进程用的也是这个账号；keychain 解锁期间，这台 Mac 上任何 job（包括由 PR 触发的 `native-conformance.yml` 的 `native-darwin-arm64`）在技术上仍能使用它们。`tests/tooling/release/shell/signing/test_signing_only_by_switch.py` 改为断言没有 workflow 调用 `package-macos-shell.sh` 或 `sign_bundle.py`、传 `--developer-id`、签名或公证；它只是本仓库文件的回归检查，不是安全边界。
  - 源提交的选择改为操作者流程：已删除的签名 workflow 里的祖先检查（`source_sha` 必须是被派发提交或其祖先）不再存在，脚本只要求 `--source-sha` 等于 `HEAD` 且工作区干净，不检查它是否在主线上。操作者负责选择主线上的提交并在构建前自行核对（README 给出 `git merge-base --is-ancestor` 命令）；评审意见 A（任意 `source_sha`）由此转为流程，而非检查。
  - 源 remote：脚本仍不设置 `MOBE_BUILD_SOURCE_REMOTE`；手动运行时由操作者把它设为 `PUBLIC_SOURCE_REMOTE` 的值（README 的命令里写明），否则 `BUILD-INFO.txt` 写“不可分发”。
  - 分发规则不变：仓库迁到 GitHub 之前打出的包只供内部验证；迁移之后，对外分发的包必须用 GitHub 上已存在的提交构建，构建本身不联网核对。
  - 仓库公开之前的条件不变（开发迁移计划 PR #2849）：身份所在账号上不得运行由 fork 或 PR 触发的 job，或者身份离开这个账号；删除打包 workflow 不改变这一点。重启后 keychain 如何解锁仍未决（手动运行时由操作者在已登录会话里处理）。
  - 公证等待（2026-11-20，PR #2980 复评第 4 条）：上文每次 20 分钟的等待是按已删除签名 workflow 的 job 时间预算算的，手动运行没有这个预算；README 的命令不再传 `--notary-timeout-minutes`，用 `sign_bundle.py` 的默认 30 分钟（实测出现过 62 分钟的等待，需要时用该选项加长）。超时的运行在 `NOT-SIGNED.txt` 与 `sign-bundle.json` 里留下提交 id：不重新提交，稍后用 `notarytool info` 查看结果。
  - 钥匙串与 job token（owner 裁定 2026-11-20，GUI 线在 PR #2980 评论中转记）：签名身份与公证 profile 不必放入单独的钥匙串，维持现状，风险按本条已登记的条件接受（仓库公开之前仍须按上文处理）；“Mac job 只读 job token”的检查不扩展到 `macos-host`，`test_signing_only_by_switch.py` 文件头写明的缺口保留。
- 状态变化（2026-12-09，owner 裁定与 S4a 接入）：五端打包与 macOS 正式签名回到 GitHub Actions，集中在一个 `workflow_dispatch`-only 的 workflow `.github/workflows/package-clients.yml`（旧 `shell-macos-candidate.yml`、`shell-macos-signed.yml` 保持删除）。候选打包（`signing=candidate`）跑在 GitHub 托管 runner 上，仅 ad-hoc / 本地临时 keystore、不引用任何 secret；macOS 正式签名与公证（`signing=formal`）仅在单作业 `desktop-macos-signed` 执行，使用独立签发账号 `mobe-release-ci` 的专用 runner（`runs-on: [macos-signing]`，不含 `self-hosted`）、独立 keychain `/Users/mobe-release-ci/signing.keychain-db`（仅在解锁步骤 `env` 中以 `MACOS_SIGNING_KEYCHAIN_PASSWORD` 解锁并加入用户搜索列表，作业 `if: always()` 退出时上锁并恢复原搜索列表）、公证 profile `mobe-notary` 与 Team ID `X477ZWLC8H` 核对，经 `scripts/build/package-macos-shell.sh --developer-id --discover-identity --notary-profile mobe-notary` 调用 `sign_bundle.py`。本条风险性质不变：**仓库里的 workflow 条件与策略测试（`test_signing_only_by_switch.py`、`gate_scope_policy.py`）只防误开启，不是安全边界**；真正的控制点仍在仓库之外——专用 runner 账户 `mobe-release-ci` 与普通 PR CI 隔离、GitHub `release-signing` environment 的 owner 手动审批、以及 `dev` 分支保护（仅受保护分支可用该 environment，且无 `pull_request*` 触发）。
- 共享安装状态（2026-12-11）：macOS 包改为不含 PBS/Python runtime、wheel 或 uv 的薄原生壳，编译时内嵌仓库 `install.sh` 的精确字节；签名与收集证据由 `bootstrap-manifest.json`（`sourceCommit`、stable track、`installerSha256`）核对同一安装脚本，不再收集或重新生成 bundled-runtime 的文件清单或解释器启动证据。`--build-only` → `--developer-id --from-staged ... --skip-prenotarize-launch` → 锁定 keychain 后 `--smoke-signed` 的三段接口、`verify-staged.json`/`verify-bundle.json`/`sign-preflight.json`/`sign-bundle.json`/`verify-signed.json`/`smoke-sigterm.json`/`smoke-kill9.json` 证据名、Developer ID/notary/Team ID 与最终摘要核对均保留。app 与 CLI 共享脚本安装和默认 `~/.mobe`，daemon script-kind 自动升级替换共享 tool 环境而非签名原生可执行文件。
- 当前阻塞（2026-12-11）：上述旧 bundled-runtime 的签名/公证实测不能外推为薄壳通过。薄壳真实 Developer ID 签名、公证、staple、最终 DMG 验证与 GUI 验收均为 **BLOCKED/UNMEASURED**，其中正式签名/公证 E2E 归发布签名 Gap 4；本线不读取真实身份、keychain 或凭据，也不调用 Apple notary 服务。离线法律资源由 PR #627 生成的 `packaging/legal/dmg/` 提供；该 PR 已合入 dev（merge `01ebf75014`），本线已 rebase 到该依赖之上。S4a 的 runner/environment 限制与上文公开发布条件继续有效。

- 发布编排补充（2026-12-12，Gap 4）：`release-desktop.yml` 与 `scripts/ci/desktop_release.py` 不持有签名凭据、不调用签名入口、不选择签名 runner，也不创建或移动 tag；它们只以固定 stable/formal/macos 输入 dispatch 既有 `package-clients.yml`，并要求该 run/attempt 的未过期 bundle artifact 与预发布 Release 的四个对象逐字节相同，防止同提交的后续 run 覆盖预发布后造成串 run 附加。签名信任边界仍完全由上一条的专用 runner、独立 keychain、环境保护与 owner 审批承担，编排层的策略测试不替代这些外部控制。

- 状态变化（2026-12-15，owner 方案 B）：`desktop-macos-signed` 改用 GitHub 托管 macOS arm64（`macos-15`）；不再使用专用 runner 或其持久 keychain。仅凭据准备步骤读取 `release-signing` 环境的 Developer ID `.p12`、密码与公证 Team API key，在 `RUNNER_TEMP` 新建临时 keychain，保留 `mobe-notary` 和 Team ID 核对。`if: always()` 在签名后、验证与冒烟前恢复原搜索列表并删除临时凭据；构建阶段不持有签名身份。`workflow_dispatch`、`dev` 和 `signing=formal` 的准入不变；实际边界是 GitHub 上的环境审批、部署分支限制和 `dev` 分支保护，非仓库内测试。配置见 [macOS 签名凭据指南](../guides/macos-signing-secrets.md)；新路径未做真实签名、公证或发布，结论为 **UNKNOWN**。

- 状态变化（2026-12-20，TestFlight，#1379，owner 方案 B）：`release-signing` 环境的第二个、也是唯一另一个使用者是 `testflight.yml::upload`（托管 `macos-15`，Xcode 26，仅 `dev` 派发）。`prepare_app_store_credentials` 步骤独享 Apple Distribution `.p12`、密码、App Store 描述文件与 Team ID，在 `RUNNER_TEMP` 新建临时 keychain 并安装描述文件；`upload_to_testflight` 独享三个 `ASC_API_*` 值，用 `xcodebuild -exportArchive` 手动签名并上传；`if: always()` 的 `cleanup_app_store_credentials` 恢复搜索列表、删除 keychain、描述文件、`.p8` 与导出目录。`test_signing_only_by_switch.py`、`policy/test_app_store_upload.py` 与 `policy/test_repository_scan.py` 把 App Store 开关与凭据限定在这些步骤，仍只防误开启，不是安全边界；控制点同上。真实签名与上传尚未运行，结论为 **UNKNOWN**，操作见 [iOS TestFlight 指南](../guides/ios-testflight.md)。

- 状态变化（2026-12-20，自动轨道签名，P1 of #1482，owner 裁定）：internal 与 nightly 也签名。`desktop-macos-signed` 与 `testflight.yml::upload` 的 `environment` 改为各自 admit 输出的 `signing_environment`：stable 仍是需审批的 `release-signing`，internal / nightly 是不设审批、仅 `dev` 可用的 `macos-auto-signing` / `ios-auto-upload`，凭据是自动轨道专用的另一套 Apple 证书与 API key。admit 只允许签 track tag 指向的那个提交，`gate_scope_policy.py` 只许这两个作业用该表达式、其他作业不得提三个签名环境之一。签名作业在用证书前把导入证书的公钥 SHA-256 与 `packaging/clients/signing-certificates.json` 比对（`release-signing` 两行暂无值，只打印不强制），admit 遇到过期证书即失败。本条风险性质不变：不设审批的两个环境把控制点完全放在 `dev` 分支保护与环境的分支限制上，仓库里的条件与测试仍不是安全边界。真实自动轨道签名、公证与上传 UNKNOWN。

## KP-101 同一进程内每次登出多留一个 `shutdown-stall.log` 句柄

- 决定：已修复（v0.5.5.6，#365）
- 核实依据：#365 改由后台线程按需打开和关闭日志文件，见 `src/mobe/core/app/processes/shutdown_stall.py:160-296`（`fed0fa992a`）。

- 现象：daemon 在同一进程里从 serving 回到 bootstrap（登出）时，`daemon/impl/processes/shutdown_stall.py` 的 `register_stall_signal` 为卡死转储再打开一次 `<state>/shutdown-stall.log` 并交给 `faulthandler.register`，之前那次打开的句柄不关闭。实测（2026-11-17，Linux，读 `/proc/<pid>/fd`）：bootstrap 阶段的打开文件描述符数随登出次数为 16、17、18；六轮为 16 到 21。线程数每轮都是 6。
- 范围：ownerless 启动的同进程循环（Z-2）已有此行为；Z-6pre（#2927）让 owned 启动的 daemon 在登出后也留在同一进程，因此也会走到。未在未改动的 `dev` 检出上单独复测 ownerless 路径。
- 影响：每次登出泄漏 1 个文件描述符。常规使用下登出很少，离进程的描述符上限很远；长期运行且反复登出的进程会缓慢累积。不影响正确性，不泄漏数据。
- 规避：重启 daemon 即释放。
- 原决定：登记，不在 Z-6pre 中修。修法须保持 `faulthandler` 信号处理的异步信号安全（该文件的决策记录说明了为何句柄要长期持有），应在重新注册前注销并关闭上一次的句柄，或让句柄在进程内只打开一次；需要带描述符计数的多轮回归测试。
- 依据：Z-6pre 独立验证与实施者的 `/proc` 读数（PR #2927 正文）。
- 负责人：daemon-first 线。

## KP-102 GUI 打开时 daemon 被停掉：各情形下子进程与 GUI 的行为

- 决定：已修复（v0.5.5.5，归档 #3059）
- 核实依据：归档 PR #2946 修复重绑，#3059 让终端登出走 daemon 的 `auth.logout`。手动停服期间的页面提示仍需单独验证（`4a05444fe8`）。

- 现象（按情形，来自源码 `bootstrap/gui.py` 的 `serve_gui`/`reopen` 与 `gui_host.py`，其中第 2 条另有真实进程测试）：`serve_gui` 只在 `daemon_changed()` 为真（静默的 daemon 不算变化）或 serving 时 owner 消失时离开监听循环。
  1. 终端执行 `mobe logout`（进程内停掉 daemon、再移除 owner，不经 `auth.logout`）：子进程看到 owner 消失，进入重开，在 `shutdownDrainSeconds`（默认 5 秒）内等不到 daemon，以 `BACKEND_UNAVAILABLE`（退出码 3，stderr 一行 JSON）退出，启动器随即以 `GUI_BACKEND_EXITED` 结束 GUI。Z-6b 之前子进程会自己托管 bootstrap，GUI 回到登录页。
  2. `mobe daemon stop`（owner 仍在）：子进程**不退出**，GUI 保持打开。业务请求被拒：真实进程测试 `tests/integration/gui_daemon_first/test_child_attaches.py::test_a_daemon_stop_leaves_a_serving_child_open_and_it_recovers_when_a_daemon_returns` 读到 HTTP 错误 `CATALOG_STALE`（`dispatch: not-dispatched`，消息 “daemon contract changed; restart the request-http process”），不是 `DAEMON_UNAVAILABLE`。经 HTTP 的 `ping` 以及 `agent.list`、`onboarding.status` 同样读到 503 `CATALOG_STALE`（2026-11-17 独立验证的真实进程探针，未入库）：宿主内部的 `_serving_ping` 会回落到本地的 “serving” 投影，但本地回落目录的摘要与启动时不同，请求在 `_apply_view` 被拒，用户看不到这个回落。错误消息里的 “restart the request-http process” 在这里是错误的建议：daemon 回来后子进程自行恢复，不需要重启。
  3. daemon 崩溃：与第 2 条相同（子进程不看 pid，只看 ping 与 owner）；只有崩溃发生在重开窗口内才像第 1 条那样以 `BACKEND_UNAVAILABLE` 结束。转发 bootstrap 的子进程同样不退出，daemon 静默不算变化；它的请求读到的是 `DAEMON_UNAVAILABLE`，不是 `CATALOG_STALE`（同一次真实进程探针，未入库）。
  4. 之后又有 daemon 回来：同一 owner 的 serving daemon 回来后，同一个子进程与同一个 bearer 的请求恢复成功（上述测试在 daemon 重新 serving 后读到 `daemon.status` 成功，子进程没有重启）；bootstrap 转发子进程在新 daemon 的 epoch 与旧的不同时会重新发布（`daemon_changed`），该路径由 `test_gui_forwarding_loop.py` 的假宿主测试覆盖；独立验证的真实进程探针见到它成立（同一个子进程、新 token、`phase: bootstrap`），但仓库里没有固定它的真实进程测试。
- 既有行为：第 2、3、4 条在 Z-6b 之前就是这样（第 2、4 条的真实进程测试在 Z-6b 之前的源码 `432ffb5653` 上同样通过；其余为源码对照）：循环的离开条件、serving 的 ping 回落与逐请求转发都没有改动。Z-6b 改变的只有第 1 条（以及重开窗口内 daemon 消失）：原先托管，现在以 `BACKEND_UNAVAILABLE` 结束。
- 影响：第 1 条只在 GUI 打开期间用 CLI 登出时出现；GUI 内的登出走 daemon 的 `auth.logout`，daemon 在同一进程回到 bootstrap（Z-2、Z-6pre），不受影响。第 2 条 GUI 停留在不可用的页面，直到 daemon 回来；页面在 `CATALOG_STALE` 之后显示什么未在浏览器中验证（UNKNOWN）。daemon 仍活着但没在预算内回来曾是 `GUI_LOGOUT_DRAIN_TIMEOUT`（Z-6c 修复候选已删除该错误码，见下方修复候选）。
- 规避：第 1 条再次运行 `mobe gui`（启动器会先确保 daemon）；第 2 条 `mobe daemon start`（或重新运行 `mobe gui`）。要在 GUI 打开时登出，用 GUI 内的登出。
- 原决定：登记；修复是让 CLI `logout` 经 `auth.logout` 由 daemon 自己完成（daemon 先行方案 §4.3，目前不在任何 PR 行里），尚未排期。Z-6b 按其计划 Q2 的推荐答案接受第 1 条的行为；第 2 条的“停着但请求失败”是既有行为，不在本条修。
- 依据：[daemon 先行方案](../design/gui-single-launch-plans-2026-11-15/daemon-first.md) §4.3 与 Z-6b 一行（Z-6b 计划 Q2）；`src/mobe/cli/commands/login/commands.py` 的进程内 logout；`tests/shell/request_http/bootstrap/test_gui_forwarding_loop.py::test_a_child_whose_daemon_is_gone_stays_until_stopped_and_never_hosts`。macOS 真实运行未验证（UNKNOWN）。
- 负责人：daemon-first 线。
- 修复候选：CLI `logout` 改走 `auth.logout`（尚无 PR）；第 2 条的 `CATALOG_STALE` 消息文案应另行更正（尚无 PR）。
- 修复候选（Z-6c，2026-11-18，分支 `feat/z6c-rebind-in-place`，PR #2946，未经 CI）：第 1 条在子进程一侧不再出现（真实进程测试里 CLI logout 之后子进程保持打开，daemon 以 bootstrap 回来后原地换主体；但 CLI `logout` 自身要在 `DAEMON_STOP_SURVIVOR` 修复之后才能完成，见下一条）：`reopen` 等 daemon 不设期限，`GUI_LOGOUT_DRAIN_TIMEOUT` 与重开期限处的 `BACKEND_UNAVAILABLE` 退出已删除，终端 `mobe logout` 之后子进程保持打开、请求答 503 `DAEMON_UNAVAILABLE`，daemon 以 bootstrap 回来后原地换主体（同一 endpoint 与进程，新 bearer 与 generation）；真实进程测试 `tests/integration/gui_principal_change/test_daemon_absent.py`。第 2、3 条：serving 宿主不再回落到本地投影，daemon 静默时答 `DAEMON_UNAVAILABLE`，`CATALOG_STALE` 只剩真正的契约漂移，其消息不再建议重启进程；第 4 条由同一文件里的真实进程测试固定（同一 daemon 的 serving 重启沿用 bearer，bootstrap 转发子进程在新 epoch 下换 bearer 且 endpoint 不变）。CLI `logout` 仍不经 `auth.logout`。页面在 `DAEMON_UNAVAILABLE` 时显示什么、macOS 与原生壳均未实测（UNKNOWN）。
- 同一修复候选里的另一处缺陷（2026-11-18 验证中发现）：`mobe gui` 以 `start_new_session` 启动 daemon，而启动它的长寿命进程（启动器）从不 wait 这个子进程，所以 GUI 打开期间 `mobe logout --yes` 等到 daemon 退出后，CLI 的 `_stopped_process` 仍把这个已退出、未被回收的僵尸进程当成存活，最终以 `DAEMON_STOP_SURVIVOR` 失败（真实启动器路径上复现：`tests/integration/gui_principal_change/test_launcher_reaps_daemon.py`）。修复候选（Z-6c）在源头：`common/daemon_start.py` 在创建 Popen 的地方起一个 daemon 线程阻塞在 `Popen.wait()`，daemon 退出即被回收；线程不发信号、不停 daemon（“关闭 GUI 不停 daemon”不变）、不阻止启动器退出，短寿命 CLI 父进程照旧退出后由 init 回收，与平台无关。单元测试 `tests/shell/cli/daemon/lifecycle/test_spawner_reaps.py`。未修复的盲区：`_stopped_process` 对“由某个**其他**长寿命父进程启动、已退出但未被回收”的 daemon 在所有平台上仍判为存活（Linux 之外内核的 `process_exited_unreaped` 也不可用）。启动器之外的 harness 测试里的 daemon 由测试 harness 启动，harness 在线程里回收它。
- 2026-11-19 更新（#2822，宿主进程内直接服务 daemon 驱动）：daemon 驱动不再有 request-http 子进程，第 1 条里的 `BACKEND_UNAVAILABLE` 子进程退出与启动器的 `GUI_BACKEND_EXITED` 不再适用于该驱动；daemon 的主体监视（watcher）丢失会使 GUI 宿主以退出码 3 结束，启动器以同一状态退出，并在 stderr 解释一次（`gui-host-exited`，含已脱敏的宿主日志尾部），stdout 不增加行。上面的旧文字保留，描述 #2822 之前的行为。

- 状态变化（2026-11-19）：#2946（Z-6c）已合入 dev。上文“现象”一节描述的是 Z-6b 之后、Z-6c 之前的行为，现状如下：第 1 条（终端 `mobe logout`）子进程保持打开，请求答 503 `DAEMON_UNAVAILABLE`，没有 `GUI_LOGOUT_DRAIN_TIMEOUT`，重开阶段不再有等待期限（`bootstrap/gui.py` 文件头：`reopen` 等 daemon 不设期限）；第 2、3 条答 `DAEMON_UNAVAILABLE`，`CATALOG_STALE` 只剩真正的契约漂移；第 4 条 daemon 回来后同一子进程恢复，同一 daemon 的 serving 重启沿用 bearer，bootstrap 转发子进程在新 epoch 下换 bearer 且 endpoint 不变；启动器启动的 daemon 在退出后由启动器进程回收（`common/daemon_start.py`）。仍未做：CLI `logout` 经 `auth.logout` 由 daemon 自己完成；`_stopped_process` 对由其他长寿命父进程启动、已退出未回收的 daemon 仍判为存活。未验证（UNKNOWN）：页面在 `DAEMON_UNAVAILABLE` 时的显示、macOS 与原生壳。
- 2026-11-19 更新（#2822 步骤 1–4，#2985、#2995、#2996 已合入）：daemon driver 下不再有独立的 `request_http` 子进程，上述“子进程”的行为（保持打开、答 `DAEMON_UNAVAILABLE`、原地恢复）由会话 host 进程承担，GUI 进程在 daemon 消失期间同样保持打开、请求答 503 `DAEMON_UNAVAILABLE`；上面各条里“子进程”“endpoint”的说法描述 #2822 之前的行为，不改写。
- 2026-11-20 状态变化：`serve_gui` 已删除，`python -m mobe.core.edge.api.request_http serve` 拒绝 `local-gui` 配置（`CONFIG_INVALID`，退出码 2），上文“现象”里的 `serve_gui`/`reopen` 描述的前台 GUI serve 不再存在，该行为只由会话 host 承担。“依据”里引用的测试 `test_a_child_whose_daemon_is_gone_stays_until_stopped_and_never_hosts` 已改名为 `test_a_host_whose_daemon_is_gone_stays_until_stopped_and_never_hosts`（`tests/shell/request_http/bootstrap/test_gui_forwarding_loop.py`）。
- 2026-11-21 状态变化（L1，分支 `refactor/logout-via-auth-logout`，待 CI/合入）：终端 `mobe logout` 不再在进程内停 daemon、取身份锁或删凭据，只向 daemon 发一次 `auth.logout`（没有 daemon 时先启动），与 GUI 内的登出走同一路径：serving daemon 删除登录产物后在同一进程回到 bootstrap，GUI 原地换主体。上文“决定”与“修复候选”里“CLI `logout` 改走 `auth.logout`（尚无 PR）”即此改动；第 1 条只在登出后仍有 owner 解析（`MOBE_OWNER`）、daemon 因而退出时出现，行为同第 2 条。真实进程测试：`tests/integration/daemon_lifecycle/test_same_pid_lifecycle.py::test_the_cli_logout_is_one_daemon_request_and_the_process_returns_to_bootstrap`（dev 源码上以 `DAEMON_STOP_SURVIVOR` 失败，本分支通过）。浏览器、macOS 与原生壳未实测（UNKNOWN）。同一分支随后（cm-l1-fix）改写了两条仍假定 CLI logout 让 daemon 退出的真实进程测试：`gui_principal_change/test_daemon_absent.py::test_a_cli_logout_with_the_gui_open_leaves_the_host_running` 改为验证 GUI 打开时 CLI 登出后同一 daemon 进程回到 bootstrap、宿主（同 pid 与出生标识）原地换成 `anonymous-bootstrap` 主体、旧请求头答 401，并在旧的重开期限之后仍在；`daemon stop` 造成的缺席与恢复仍由同文件前两条固定。`test_launcher_reaps_daemon.py` 改名为 `test_a_cli_logout_keeps_the_launcher_daemon_and_its_stop_is_reaped`：CLI 登出后 daemon 仍是启动器的子进程、同 pid 回到 bootstrap，随后的 `mobe daemon stop` 退出由启动器回收、不留僵尸（`daemon stop` 用 `require_exit=False`，不再出现 `DAEMON_STOP_SURVIVOR`，进程仍在时报告 `survivingPid`）。同时修正 `daemon.stopRequested` 只认 ping phase `serving`、对已完成首轮 reconcile 的 serving daemon（phase `reconciled`）误报 `false` 的缺陷。
- 2026-11-20 macOS 实测（ad-hoc 包，dev `4297ab4e49`，结果贴在 #2980 评论）：单一宿主进程下停掉 daemon，GUI 不退出，用 CLI 启动的宿主经 HTTP 读到 503 `DAEMON_UNAVAILABLE`，daemon 回来后原地可用；没有再读到 `CATALOG_STALE`，上文“现象”第 2 条的 `CATALOG_STALE` 是改造前的行为。未测：app 页面内此时显示什么（BLOCKED，未能在 app 内读到业务错误）、Finder 首次打开（owner 定现阶段不探查）。

## KP-103 GUI 聊天页对 `recordAvailable: false` 没有界面提示

- 决定：已修复（v0.5.5.5，#133）
- 核实依据：#133 在 `gui/src/features/chat-channels/impl/history-progress.ts:58-59` 对历史记录不可用的情况生成提示，聊天视图将其显示在消息列表（`730a1b109a`）。

- 现象：`conversations.list` 与 `conversations.history` 的应答带 `recordAvailable: false` 时（OrgFS 未就绪或读取失败、没有 recorder 组合），daemon 只按本机投递队列作答。GUI 聊天页（`gui/src/features/chat-channels/impl/connected-chat.ts`）照常显示这份历史，不显示任何标记。
- 影响：用户看不出这次看到的历史只来自本机队列：别的设备记录、而本机队列没有的消息不会出现，已从本机队列清走的消息也不会出现。页面本身可用，不报错、不阻塞。
- 规避：无界面规避；需要时在 daemon 侧确认会话记录是否可读。
- 原决定：不修（第一片接受）。以后按现有状态约定加一个不惊扰的提示；新增文案须过不可用文案账本规则（账本只减不增）。
- 依据：PR #2936 的 GUI 线评审（2026-11-18，“`recordAvailable: false` 没有界面提示：第一片可以接受，请登记”）；交接记录 `gui/docs/business-lines/chat-channels-conversation-document-handoff.zh-CN.md` 第 7.3 节。
- 负责人：GUI 线与产品。

## KP-105 没有取得新绑定证明的办法，也不会再有；绑定代码已删除

- 决定：已过时（绑定证明链已删除，归档 #3002）
- 核实依据：归档 PR #3002 删除身份解析器和绑定证明链，原证明获取路径已退役（`7f39d028a3`）。

- 现象：`mobe login` 与 `mobe org join` 不再发起第二次设备确认，因此不再取得 `settings.identityBinding`（绑定证明）；原计划的显式确认步骤（`mobe user bindings confirm`，即“PR B”）已于 2026-11-18 取消，以后也不会有。owner 的模型是：mobe 用户不绑定 IM 身份，与 IM 相关的是 adapter。R1（PR #2970）让入站发送人只呈现 adapter 给出的平台事实，登录不再写 `settings.identityClaims`；R2（PR #2989）删除了按 owner 的 open_id 私信的两条出站路径与 `state/users.json` 的 `ownerOpenId`；R3 删除了其余部分：`IdentityResolver`、本地覆盖库（`state/identity.sqlite3`）与用户库的账号表 API（`state/users.sqlite3` `user_accounts`）、证明的发布与核验（OrgFS `directory/people/<slug>/binding.json` 的发布、撤回、加入后发布与发布时间门，`state/verified-org-bindings.json`、`state/identity-binding-suppression.json`）、方法 `identity.resolve`、`identity.override.set|clear`、`identity.bindings.list|audit`、`identity.binding.publish|withdraw`、CLI `mobe user bind|unbind|whois|bindings …` 与 `user list --source`，以及 `adapter.identities.list` 的 `mobeOwner`。只有名字的人员登记（`mobe user add|show|list`、`identity.users.add|list`）与 `identity.whoami` 保留。
- 影响：新版本不读、不写上面列出的文件与字段；它们可以手工删除（迁移说明第 9 节）。旧版本的组织成员仍按已发布的绑定行识别该用户的飞书账号；新版本没有撤回命令。GUI 的「配置绑定」「查询绑定」与身份绑定列调用已删除的方法，R3 合入之前须由 GUI 线删除（清单见 R3 的 PR）。
- 规避：想撤回已发布的绑定行，须在**升级之前**、在旧版本上运行 `mobe user bindings withdraw --all`；见 `docs/guides/migration-im-push-by-agent-binding.md` 第 10 节。
- 原决定：已关闭（R3）。GUI 两个面板的删除是 GUI 线的后续工作。
- 依据：owner 2026-11-18、2026-11-19 的裁定；计划 [login-without-adapter-binding](../design/login-without-adapter-binding-2026-11-18.md)；tier 2 设计 PR #2950；PR #2970、#2989 与 R3。
- 负责人：会话线（R3，已完成）；GUI 线（两个面板）。

## KP-106 用户 agent 的名字形式判断只看地址文本

- 决定：不修（只隐藏和拒绝，不授予任何权限；PR #2941）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/user_agent/naming.py:93-104` 按 URI 末段的保留名识别名字形式，不核对记录是否存在。

- 现象：`user_agent.naming.is_user_agent_address` 对名字形式的地址只比较最后一段是否为保留名 `mobe-user`，所以任何 `agent:<任意 owner>:<任意节点>:mobe-user` 都被认作某台机器上的用户 agent，不论这条记录是否存在。自 UA4 起它只认名字形式：id 形式的地址按普通 agent 地址处理，本机的用户 agent 由注册表标记识别。
- 影响：匹配上的地址只会被隐藏（listings、targets）、被拒绝派工（`DISPATCH_ROLE_MISMATCH`）和管理（`USER_AGENT_IMMUTABLE`），不授予任何权限；对端可以借此让一个名为 `mobe-user` 的地址被拒绝，但做不了别的。本机上普通 agent 不能取这个名字（所有公开创建与改名入口都拒绝）。
- 规避：无需规避。
- 原决定：不修（UA1c 评审决定只登记）。
- 依据：PR #2941；`src/mobe/core/domain/cells/user_agent/naming.py` 文件头决策块。
- 负责人：用户 agent（UA）线。

## KP-107 旧版本节点发来的带 role 的消息在入口不被拦截

- 决定：不修（待所有节点升级；PR #2941）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/user_agent/naming.py:29-32` 保留对旧节点消息的说明。入口不拦截，后续派发和工作准入拒绝执行。

- 现象：不认识用户 agent 的旧版本对端可以向某台机器的用户 agent 发送带 role 的消息；本节点的入口不按用户 agent 拦截，只有本节点自己的派发（`dispatch_gate`）与工作准入（routine、workflow、远端借用）拒绝。
- 影响：混合版本期间，旧节点发出的带 role 消息可能进入用户 agent 的收件队列；用户 agent 没有 harness，不会执行它。
- 规避：升级所有节点。
- 原决定：不修（UA1c 评审决定只登记）。
- 依据：PR #2941；`src/mobe/core/domain/cells/user_agent/naming.py` 文件头决策块。
- 负责人：用户 agent（UA）线。

## KP-108 owner 切换与重新定键之间退出时，旧用户 agent 的冻结名字本 PR 不认领（已关闭）

- 决定：已过时（不再按 owner 重新定键，归档 #2992）
- 核实依据：归档 PR #2992 改用独立生成的用户 agent ID，删除原重定键路径（`e3af1212ba`）。

- 现象：owner 切换在一次启动中先提交 owner 改写（`apply_plan`），再单独提交用户 agent 的重新定键。现在每次启动都会重跑幂等的重新定键，所以活着的用户 agent 记录与其 home 回执镜像在下一次启动时会被修好。但如果旧 owner 的用户 agent 记录此前已被内部路径销毁、只在名字账本里留下按旧派生 id 冻结的一行，而 daemon 恰好死在两次提交之间，下一次启动已看不到旧 owner（账本行的 owner 列也已被改写），无法区分这一行属于旧用户 agent 还是曾用过这个名字的普通 agent。
- 影响：该机器上名字 `mobe-user` 保持冻结，ensure 回答 `name-frozen`，`ps` 的 `userAgent` 块与 `mobe doctor` 显示该状态；这台机器上没有用户 agent。
- 规避：本 PR 内无安全的自动规避；需要人工确认后清理账本行。
- 原决定：本 PR 未修（需要记录被销毁 + owner 切换 + 恰在窗口内崩溃三者同时发生）。这个窗口可以关掉，两种做法任选其一：(1) 把账本行的重新定键放进 owner 改写的 plan（`build_plan`/`apply_plan`），与 owner 改写同一次提交；(2) 在 `apply_plan` 之前把旧 owner 持久化，下一次启动据此认出旧派生 id 的账本行。
- 依据：PR #2941 评审第 2 项与第二轮复核；`src/mobe/core/app/owner_migration/user_agent.py` 文件头决策块（UA4 已删除该模块）。
- 关闭（UA4，2026-11-19 owner 决定：每台机器上的用户 agent 是独立 agent）：用户 agent 的 id 由注册表像其他 agent 一样随机生成，不再由 owner 派生；owner 切换只由通用 owner 改写移动地址里的 owner 段，id 不变，重新定键步骤（`owner_migration/user_agent.py`）已删除，所以两次提交之间的窗口不再存在。NF1（2026-11-19 owner 决定：不再冻结已销毁 agent 的名字）删除了名字账本与 `name-frozen` 状态：用户 agent 若被内部路径以正向销毁删除（所有公开入口都拒绝销毁它），下一次 ensure 以新 id 重建它。
- 负责人：用户 agent（UA）线。

## KP-109 大小写不敏感的文件系统上 `Mobe-User` 与用户 agent 撞 home

- 决定：不修（保留名按惯例精确比较；规避：销毁该普通 agent 后重启 daemon，改名无效；PR #2941）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/user_agent/naming.py:113-121` 仍按大小写精确比较保留名。大小写不敏感的文件系统可能把不同拼写映射到同一目录。

- 现象：保留名检查按仓库惯例精确比较（`bootstrap/names.py` 与注册表的保留内部名都是精确比较），所以 `Mobe-User` 可以作为普通 agent 名创建。在大小写不敏感的文件系统（macOS 默认）上，两者的 home 目录同名：用户 agent 已存在时，创建 `Mobe-User` 被 home 预留拒绝（`AGENT_ERROR`，`name-collision`）；反过来，普通 agent `Mobe-User` 先存在时，用户 agent 的创建以同样的错误失败，ensure 把它当作可重试的 `deferred`，6 次后状态为 `unavailable`。大小写敏感的文件系统上两者互不影响。
- 影响：极少见；只有用户自己取了这个仅大小写不同的名字才会出现。
- 规避：销毁该普通 agent（`mobe agent destroy Mobe-User`），然后重启 daemon；改名无效，`agent.rename` 只改显示名，actor 键与 home 目录不变。
- 原决定：不修。
- 依据：PR #2941 评审（不阻塞项“保留名区分大小写”）；2026-11-18 在 macOS（APFS，大小写不敏感）上对两个方向各做一次实测：用户 agent 先在时创建 `Mobe-User` 得到 `AGENT_ERROR`（home `name-collision`）；`Mobe-User` 先在时 ensure 得到 `deferred`（同一错误），销毁它之后 ensure 得到 `created`。
- 负责人：用户 agent（UA）线。

## KP-110 observe 模式下无 `sessionRef` 的本机调用方可消费用户 agent 的收件箱并以它发送

- 决定：待修（须在 owner 的会话被路由到用户 agent 自己的地址之前关闭：enforce 模式或等价收紧；负责人：实现该路由那一片的实现者；PR #2941）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/application/__init__.py:370` 默认采用 `observe`。`src/mobe/core/app/application/messaging/visibility.py:491` 仅在强制模式下拒绝缺少会话引用的调用方。

- 现象：发送人认证的默认 observe 模式下，本机 IPC 调用方指名某个 actor 而不带 `sessionRef`，就能列出该 actor 的待收消息，并以该 actor 的身份发送。这对每个 agent 都成立，并非本 PR 引入。`fetched=true` 仍然需要会话。enforce 模式下以 `SENDER_NOT_AUTHENTICATED` 拒绝。
- 影响：对 owner 的用户 agent 更要紧：它没有 harness，永远不可能持有会话，所以没有围栏的调用方是它收件箱唯一可能的消费者；它的名字（`mobe-user`）在每台机器上固定且可预测。自 UA4 起它的 id 由注册表随机生成，不再可预测（此前由 owner 派生、每台机器相同）；名字仍可预测，所以暴露面不变。当前限制暴露面的事实：本分支不把任何消息路由到用户 agent（发送路径未改动），所以它的收件箱目前不会收到 owner 的会话消息。
- 规避：启用发送人认证的 enforce 模式。
- 原决定：待修。在 owner 的会话被路由到用户 agent 自己的地址之前必须关闭（enforce 模式或等价收紧）。
- 依据：PR #2941 评审（owner 2026-11-18 批准登记）。
- 负责人：实现把 owner 的会话路由到用户 agent 的那一片的实现者。

## KP-111 GUI 以只读回执观察 daemon 登录

- 决定：已修复（v0.5.5.5，归档 #3091）
- 核实依据：归档 PR #3091 将登录和复登过程交给 daemon，浏览器只观察回执。未重跑外部账号旅程（`157efa79f9`）。

- 现象：当前 GUI 在 `auth.login.begin` 或 `auth.relogin` 中声明 `until: "serving"`，daemon 负责发行方轮询、身份提交、设备恢复和 initialize。浏览器端 `connected-account-actions.ts` 只按回执读取 `auth.operation.get`，必要时读取 `auth.logout` 的结果，不提交设备或 initialize 步骤。
- 影响：当前 daemon 驱动操作在 GUI 关闭后仍可完成，页面只会失去实时展示并在重新打开后读取 durable receipt。
- 规避：无。若页面在提交后关闭，重新打开 GUI 并读取账号状态或操作回执。
- 原决定：已修复。L2 将登录与重新登录的完整 serving 流程收回 daemon，浏览器保留只读回执观察。真实 issuer、真实 Tailcat、macOS 与浏览器全旅程仍为 UNKNOWN。
- 依据：当前 head `29f6830e51dae304b7cab7d2798cb1154628fc4f` 的 `connected-account-actions.ts`、`ServingReloginDriver` 与 `tests/daemon/onboarding/relogin/`；历史定位保留旧 head `564337f810`。
- 负责人：daemon onboarding 与 GUI account 维护者。

## KP-112 同一 owner 的重新登录由 daemon 驱动（L3 已关闭 `--switch-account` 与 `owner_migration`）

- 决定：已修复（v0.5.5.5，归档 #3108）
- 核实依据：归档 PR #3108 完成单 home 单账号绑定，移除账号切换入口，保留同账号重新登录（`92b44363f8`）。

- 现象：L2 将同一 owner 的重新登录收口为 serving daemon 的 `auth.relogin`（`until: "serving"`）；L3 进一步确立「单 `MOBE_HOME` 永久绑定单 uid（`settings.homeAccount`）」，删除 `--switch-account`、`--dry-run` 与 `owner_migration/`（含 `migrate_owner_if_needed`、CLI 进程内登录管线与三个 `OWNER_MIGRATION_*` 错误码）。
- 影响：同一 `(issuer, userId)` 下即便上游 `preferred_username` 改名，也保留绑定 `owner` 并仅更新 `settings.username` 与 GUI 显示名；不同 uid 且存在遗留业务数据时在写入前以 `IDENTITY_CONFLICT` 拒绝，换账号需使用独立 `MOBE_HOME` 或按 `docs/guides/migration-account-binding.md` 离线清理。
- 规避：无需 `--switch-account` / `--dry-run`。同 uid 复登直接运行 `mobe login`；跨账号隔离使用独立 `MOBE_HOME`。
- 原决定：已关闭。L2 收回 daemon `auth.relogin`，L3 落盘单 home 绑定与清理 closure。真实 issuer、真实 Tailcat、macOS 与原生壳全旅程仍为 UNKNOWN/BLOCKED。
- 依据：`src/mobe/core/domain/cells/kinds/user/onboarding/home_binding.py`、`src/mobe/core/domain/cells/kinds/user/onboarding/credentials/flow.py`、`docs/guides/migration-account-binding.md` 与 `tests/identity/onboarding/home_binding/`、`tests/integration/home_binding/`。
- 负责人：登录 / 身份维护者与 daemon onboarding 维护者。

## KP-113 pin 了 adapter 的 agent 发给用户的消息不推送到 IM

- 决定：已修复（v0.5.5.5，归档 #3122）
- 核实依据：归档 PR #3122 根据发送方 cell 中声明的聊天投递 owner 副本（`71c694f46b`）。

- 状态（2026-11-23，I3）：已关闭。发送方的 cell 有 adapter 角色成员时，daemon 把发给 `user:<owner>` 的副本推到该 cell 写明的聊天（发出成员在保留标签 `user` 上的连接；cell 里没有任何 `user` 连接时推到每个 adapter 成员所在网关的 `defaultRoute`），结果 `pushed: true`、`via: "cell"`；routine / workflow 报告同样推送。这份副本是尽力而为：发送时内联尝试一次，不因推送失败让已入队的发送失败，也不重试（owner A-7）。测试改为 `tests/daemon/conversations/user_target/push/test_daemon_notices.py::test_a_report_from_an_adapter_bound_agent_is_pushed_to_its_chat` 与 `test_cell_push.py`。I7b-2（2026-11-24）已删除 user-proxy，下文「规避」中的 user-proxy 交接不再存在。下文是登记时的原记录。

- 现象：本机 agent 发给 `user:<owner>` 的消息入队并记入对话；只有发送方没有 pin 任何 adapter、且本机恰好有一个 user-proxy 时，才另交 user-proxy 推一份到 IM。pin 了 adapter 的 agent 一律不推：结果为 `pushed: false`、`pushCode: TARGET_UNRESOLVED`，日志 `send.user_push` 带 `pushSkipped: sender-pinned`；有 user-proxy 也一样。由这类 agent 代发的 routine / workflow 报告同样不推。
- 影响：依赖在飞书里收到这类 agent 主动消息的用户，只能在 GUI、CLI 的对话里看到。
- 规避：在 GUI 或 CLI 里看；或从该 agent 的 cell 去掉 adapter 成员（`mobe agent cell apply`；I6-4 起 `adapter unpin` 已退役，绑定只写在 cell 文档里）。
- 原决定：接受（owner 2026-11-19 两次确认：「先删除并接受空档」「维持原决定，接受这个更大的空档」）。「推到 agent 绑定的聊天」由 cell 模型的切片（#2712）实现，届时结束。
- 依据：PR #2989；测试 `test_a_report_from_an_adapter_pinned_agent_lands_in_the_accepted_gap`；迁移说明 `docs/guides/migration-im-push-by-agent-binding.md` 第 3 节。
- 负责人：cell 模型线（#2712）。

## KP-114 daemon 通知只写日志，`mobe log` 没有按事件名过滤

- 2026-12-16 补充。组织邀请在本机完成成员接纳后，组织所有者可在铃铛查看新增成员通知。列表、未读数和已读进度按本机账号、身份签发方和用户 ID 分库存储。历史日志不会补录到铃铛。设备离线、平台重新授权和下列运维告警仍需分别核实事件来源。

- 决定：待做（`--event` 过滤与 GUI 日志页列为后续）；CLI 过滤已修，GUI 分类待补；核实 2026-12-14
- 核实依据：`133f996156` 已为 CLI 添加 `--event`。GUI 日志所用的 `src/mobe/core/edge/api/request_catalog/maintenance/logs.py:17,89` 仍按固定列表归类，通知事件仍会归入 `other`。

- 现象：daemon 不再向用户发送任何东西（owner 2026-11-19）。配额与收件箱看门狗、运维告警、OrgFS 通知、agent 被阻塞、模型提供方需要重新登录、其他 owner 告警，以及没有本机 agent 可代发的报告，都只写一条 `warn` 级、component `daemon` 的日志（事件名 `quota_watchdog.notice`、`inbox_watchdog.notice`、`daemon.operator_alarm.notice`、`orgfs.owner_notice`、`agent.blocked.notice`、`provider_auth.notice`、`owner.notice`、`workflow.user_report.unsent`），带全文 `text`。升级失败告警与重启前通知已删除。`mobe log` 只能按 component、name、level、actor、conversation、时间与 correlation id 过滤，没有 `--event`；GUI 日志页（`log.page`）的事件 allowlist 里也没有这些事件名（`request_catalog/maintenance/logs.py`）。
- 影响：不主动查日志就不会知道这些通知；查时要在 JSON 输出里按 `event` 字段自己筛。
- 规避：`mobe log --component daemon --level warn --since <RFC 3339 时间> --json`，再按 `event` 筛。
- 原决定：待做（`mobe log --event` 过滤与 GUI 日志页的 allowlist 条目列为后续；IMAP 等日志转发渠道 owner 说「现在不做」）。
- 依据：owner 2026-11-19 的两条裁定；PR #2989；迁移说明第 5、6 节。
- 负责人：daemon 维护者（日志查询）。

## KP-115 根 `gui/` 不在结构门的扫描范围内

- 决定：接受（owner 2026-11-20：登记为已知问题；是否纳入结构门由 GUI 维护者排期）；核实 2026-12-14
- 核实依据：`scripts/ci/check_structural_limits.py:8-9,35-38` 的产品目录范围未包含根 `gui/`。GUI 另有模块边界检查。

- 现象：`scripts/ci/check_structural_limits.py` 只扫描产品源码根 `src/mobe/`、`tests/` 以及活动 `scripts/`、`contract/`、`sidecar/`；根 `gui/` 不是它的产品根（Z-7 A3 移除已不存在的旧 GUI 根时在文件头写明）。按同一口径手工统计（2026-11-20，不含 `node_modules` 与构建产物）：超过 1000 行的代码文件 4 个（生成的 `gui/src/client/generated/types.ts`、`gui/tests/daemon-request-host/browser-acceptance.mjs`、`gui/src/styles/app.css`、`gui/src/styles/primitives.css`）；126 个含代码目录中直接文件数超过 7 的有 23 个（最多的是 `gui/tests`、`gui/tests/modules/dev04`、`gui/src/features/onboarding/impl`、`gui/src/dev`、`gui/tests/support`）。
- 影响：AGENTS.md「每个含代码目录最多 7 个直接文件、每个代码文件最多 1000 行」对 `gui/` 没有 CI 约束，新增超限不会被拦截；GUI 模块边界（跨边界只导入各自 `index.mjs`）由 GUI 自己的检查负责，不受本条影响。
- 规避：评审 `gui/` 改动时人工看新增文件的行数与目录文件数；不新增超限。
- 原决定：接受（owner 2026-11-20：登记为已知问题）。本条不改结构门，也不为现有超限登记例外；把 `gui/` 纳入结构门（含生成文件与样式文件的口径）需另行裁定。
- 依据：`scripts/ci/check_structural_limits.py` 文件头；上述手工统计。
- 负责人：GUI 维护者。

## KP-116 未迁移的旧版 adapter 固定按名字落到同名新 agent 上

- 决定：已过时（旧适配器绑定存储已删除，归档 #3124）
- 核实依据：归档 PR #3119 将绑定迁到 cell 文档，#3124 删除旧版 `channel_pins` 存储和按名恢复路径（`62c79ade62`）。

- 状态（2026-11-23，I6-4）：已消失。adapter 绑定只写在 agent 的 cell 文档里，创建 agent 不再按名字迁移旧版 `channel_pins`，暂存项保留但不读作路由，也不绑定到同名新 agent；`adapter.pin|pins|unpin` 已退役。下文是登记时的原记录。测试改为 `test_kp116_legacy_channel_pin_never_binds_a_new_same_name_agent`。

- 现象：旧版 desired-state 的 `channel_pins` 表（`channel` → `agent`，值是保存时的拼写：裸名字或名字形态 URI）在 adapter 未配置或目标 agent 不存在时保留不迁移（`desired_state/documents.py`、`application/actors/sessions/registry.py` 的 `_migrate_legacy_channel_pins`）。每次创建 agent 都会重跑这次迁移（`agents_admin/registry_ops.py` 创建路径），它用 `agents.get(value)` 按名字解析目标，并把 adapter 固定到此时持有该名字的 agent。agent 销毁不清理这张表。
- 影响：NF1 删除名字账本后，已销毁 agent 的名字可以再用。若某个旧版固定在原 agent 存在期间一直没能迁移（例如当时 adapter 未配置），原 agent 被销毁、之后又用同一名字新建 agent，这个固定会落到新 agent 上。只影响升级前留下、至今未迁移的旧数据；当前的 `adapter.pin` 写注册表的 `pins` 表（按 actor 键，随 agent 删除级联），不会产生这种行。
- 规避：新建同名 agent 前用 `mobe adapter unpin <adapter>` 去掉未迁移的旧固定（`adapter.unpin` 同时清理旧版暂存项）。
- 原决定：不修（协调者 2026-11-19）：旧版 `channel_pins` 数据与其迁移由另一条线删除，那时本条随之消失。当前行为由 `tests/daemon/application/restore/test_daemon_desired_state.py::test_kp116_legacy_channel_pin_resolves_by_name_to_a_new_same_name_agent` 固定。
- 依据：NF1 按名字继承检查（`desired_state/sqlite.py` 的 `channel_pins` 表；`_migrate_legacy_channel_pins` 按名字解析）。
- 负责人：删除旧版 `channel_pins` 的那条线。
- 状态更新（F1b，2026-11-23）：已关闭。I6-4 起 adapter 绑定只在 agent cell 文档里，创建 agent 不再解析旧固定；F1b 删除了 `channel_pins` 的全部读写（`DesiredState.channel_pins`、`set_channel_pin`/`remove_channel_pin`/`remove_matching_channel_pins`、`SetChannelPin`/`RemoveChannelPin`/`RemoveMigratedChannelPins` 命令、SQLite 建表与读写）。旧文档里的 `channelPins` 键与升级后数据库里遗留的 `channel_pins` 表行不再读取，也不自动删除；该表不要手工删除，回滚前提见 `docs/guides/cell-authority-migration.md` 第 7 节。上文提到的测试已替换为 `test_kp116_legacy_channel_pin_never_binds_a_new_same_name_agent`。adapter removal 日志仍保留恒为空的 `legacyPin` 字段，随日志 schema 升级在后续切片删除。

## KP-117 `workflow.list` 把旧同名 agent 的运行列在新 agent 下

- 决定：接受（协调者 2026-11-19：只是列出，不是指派；正解是在运行开始时绑定 agent id，本片不做）；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/api/request_catalog/agent/relations.py:851-871` 仍按名字形式的地址匹配工作流，见 `tests/daemon/ipc/contracts/agent/selector_fence/test_reused_name_workflow_listing.py:21`。

- 现象：workflow YAML 用名字形态 URI（`agent:<owner>:<node>:<name>`）命名节点 owner。带 agent 选择器的 `workflow.list` 除了 agent 的 id 地址，也按活 agent 的名字形态 URI 查看（`request_catalog/agent/relations.py`）。NF1 之后已销毁 agent 的名字可以再用，所以旧 agent 的运行在同名新 agent 的 `workflow.list` 里可见。routine 绑定按同样的名字映射比较（`_routine_binding_key`），公开的销毁会删除绑定在该 agent 上的 routine。
- 影响：只是列出，不是指派：PAC 节点的授权按入口令牌核对，新 agent 不会被授权处理旧运行的节点。
- 规避：无需规避；按运行 id 查看时以运行自身记录为准。
- 原决定：接受（协调者 2026-11-19）。正解是在运行开始时把名字形态 owner 解析并绑定到 agent id，本片不做。当前行为由 `tests/daemon/ipc/contracts/agent/selector_fence/test_reused_name_workflow_listing.py::test_kp117_workflow_list_lists_an_earlier_same_name_agents_run` 固定。
- 依据：NF1 报告。
- 负责人：PAC / workflow 维护者。

## KP-118 授权审计流水按名字读取，同名新 agent 看到旧 agent 的流水

- 决定：接受（只是显示；授权本身按化身判定，新 agent 不继承任何授权）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/agent/registry/_records.py:696-701` 按名字查询审计流水。同名新 agent 可见历史记录，不继承旧授权。

- 现象：`agent_grant_journal` 按 agent 名字（actor）存取，读取不要求 agent 存在（运维可以查看已销毁 agent 的历史）。NF1 之后已销毁 agent 的名字可以再用，所以同名新 agent 的审计视图里先是旧 agent 的流水行，再是自己的。
- 影响：只是显示。每行带各自的 entity token；生效的授权按 `agent_capability_grants` 与当前化身的 entity token 联结判定，新 agent 不继承任何授权。
- 规避：按行里的 `entityToken` 区分化身。
- 原决定：接受（NF1，2026-11-19）；若要分开，需把流水改为按 agent id 读取，本片不做。
- 依据：`identity/impl/agents/registry/_records.py` 的 `grant_journal`；`tests/daemon/configuration/capabilities/test_agent_capability_grants.py::test_ledger_revision_revoke_restart_destroy`（重新邀请同名 agent 后断言旧流水在前）。
- 负责人：身份（identity）维护者。

## KP-119 CI 上 GUI 宿主进程偶发 60 秒内未就绪

- 决定：待核实
- 核实依据：`tests/integration/gui_daemon_first/support.py:45,110,125` 保留就绪超时与日志入口。需复现时保存启动记录与 host 日志，确认卡在哪个阶段。

- 现象：`tests/integration/gui_daemon_first` 里以真实进程启动 `mobe gui` 的测试，在 CI 上偶发等不到宿主就绪（60 秒期限）。确认 1 次：#2995 合入 dev 那次运行里的 `test_gui_command_ownerless`。本地没有专门复跑过。
- 影响：只是 CI 偶发红；没有证据表明用户环境里启动变慢。
- 规避：重跑该任务。
- 原决定：观察，不改时限。原因未知，那次失败的启动记录没有被读过。下次出现时先读那次运行的真实启动记录与宿主日志（`HostGui.logs()` 自 #3020 起按启动记录里的 `handoff_path` 取日志），确定卡在哪一步再处理；不以延长超时作为修复。
- 依据：#2995 合入后的 dev CI 运行；dev CI 分片自 2026-11-19 起另有 worker 被内存超限杀掉，两者是否相关未验证。
- 负责人：GUI 维护者（GUI 启动线已于 2026-11-21 结束，交接见 `docs/design/ops-upgrade-smoke-macos-plan-2026-11-20.md` 与看板）。

## KP-120a `MOBE_OWNER` 设置时，已登出的 home 上 `mobe logout` 答 `DAEMON_NOT_READY`

- 决定：待 owner 决定（L1 发现，2026-11-21）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/application/onboarding/__init__.py:196-243` 的 `_assemble_onboarding` 仅在 `startup_decision` 为 `serving` 时装配账号端口。设 `MOBE_OWNER` 且 home 已无登录时未装配端口，`auth.logout` 在 `src/mobe/core/edge/api/request_catalog/onboarding/handlers.py:50-56` 返回 `DAEMON_NOT_READY`（"onboarding services are not assembled"），触发条件仍在。

- 现象：`mobe logout` 只发一次 `auth.logout`（L1）。调用环境里设置了 `MOBE_OWNER`、home 里已没有登录（无 `secrets/login.json`、settings 无 Casdoor owner）时，命令启动或找到的 daemon 以环境里的 owner 进入 serving，但 `_assemble_onboarding` 只在公开身份快照有 owner 时装配账号端口（`src/mobe/core/app/application/onboarding/__init__.py`），于是 `auth.logout` 以 `DAEMON_NOT_READY`（"onboarding services are not assembled"）拒绝，命令退出 1。同一设置下第一次登出（还有登录时）正常完成，daemon 随后退出而不回到 bootstrap。
- 影响：只出现在以环境变量固定 owner 的 home（测试、e2e、黑盒契约夹具）上重复登出；没有 `MOBE_OWNER` 的 home 第二次登出走 bootstrap 的空 home 幂等路径，返回 `not-logged-in`。dev 上的旧 CLI 在进程内判定、此情形返回 `not-logged-in`，所以这是 L1 的行为变化。
- 规避：登出时不设置 `MOBE_OWNER`（`contract/cli-blackbox/run.py` 的登出检查即如此）；或在已无登录时不再登出。
- 原决定：待 owner 决定。可选做法：serving daemon 在没有账号端口时也对空 home 的 `auth.logout` 答完成回执，或保持现状只登记；L1 不擅自扩大到 serving 装配逻辑。
- 依据：L1 实测（隔离 home 手工复现：有 `MOBE_OWNER` 时第二次登出 `DAEMON_NOT_READY`，无时 `not-logged-in`）；`contract/cli-blackbox/run.sh --isolated-only` 的登出检查在带 `MOBE_OWNER` 的夹具上复现。
- 负责人：登录线（L1 实现者报协调者，待 owner 裁定）。

## KP-120b `mobe gui --stdin-stop` 收到 `SIGHUP` 时前端子进程留在孤立会话

- 决定：观察 / 暂不修（用关闭 stdin 停机；PR #3051 实测 F4）；核实 2026-12-14
- 核实依据：`src/mobe/gui/termination.py:81-128` 仅接管 `SIGTERM` 未处理 `SIGHUP`。`src/mobe/gui/backend/lifecycle/process.py:420` 经 `spawn_kwargs()`（`src/mobe/kernel/impl/manysys/process/spawn.py:221,238` 默认 `start_new_session=True`）在独立会话拉起子进程，父进程收 `SIGHUP` 退出时不会清理子进程，触发条件仍在。

- 现象：在真实 macOS 27.0.1 ARM64 独立 home 实操中（PR #3051 实测发现 F4），当 `mobe gui --no-open --json --port 0 --stdin-stop` 进程收到 `SIGHUP` 被终止时，其拉起的前端/宿主子进程未随父进程一同退出，而是留在自己新建的进程会话中继续监听原 loopback 端口并持有该 home 的 GUI 运行时锁；相比之下，通过关闭 `--stdin-stop` 标准输入停机可以干净清理子进程并释放运行时锁。
- 影响：仅影响以 `SIGHUP`（例如终端挂断或信号误杀）终止 `mobe gui --stdin-stop` 的场景；残留子进程会继续占用原监听端口与 `<home>/state/gui` 运行时锁，导致同一 home 后续启动 `mobe gui` 或 `dev_upgrade_smoke.py apply --gui` 在启动前探测阶段即报 `GUI_RUNTIME_BUSY`。`dev_upgrade_smoke.py` 正常路径通过关闭标准输入停机（失败超时时对进程组发 `SIGTERM`/`SIGKILL`），不触发该缺陷。Linux 同路径尚未实测（UNKNOWN）。
- 规避：始终通过关闭 stdin 停止 `mobe gui --stdin-stop`，或显式向其进程组/前端子进程发送 `SIGTERM`/`SIGKILL` 清理后再启动新 GUI；避免直接向其发送 `SIGHUP`。
- 原决定：暂不修（观察登记）。在后续 GUI 启动/信号清理工作切片统一处理，实测覆盖 macOS 与 Linux 下的 `SIGHUP` 子进程清理。
- 依据：PR #3051 comment `39184`（2026-11-21 真实 macOS 27.0.1 ARM64 实操 F4）；证据见 `../notes/ops-upgrade-smoke-macos-evidence-2026-11-22.md`。
- 负责人：GUI 维护者 / Mac 打包线（待后续排期认领）。

## KP-121 升级后未重新登录就登出的老 home，同一账号再登录被拒

- 决定：接受（不在登出时自动补写绑定；迁移说明与 CHANGELOG 警告，手工补写 `homeAccount` 恢复）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/user/onboarding/logout.py:180-206` 的 `remove_logout_artifacts` 仅删 `LOGIN_SETTINGS_FIELDS` 不补写 `homeAccount`。`src/mobe/core/domain/cells/kinds/user/onboarding/credentials/flow.py:168-181` 在未绑定且存在存量业务数据时仍报 `HOME_ACCOUNT_CONFLICT`（`reason=home-binding-missing`）。

- 现象：L3 之前创建、升级时仍处于登录态的 home 没有 `settings.homeAccount`。新版本只在登录提交时写入 `homeAccount`；`mobe logout` 删除 `owner`、`userId`、`identityIssuer` 而不补写绑定。若升级后第一次操作是登出，之后以同一账号 `mobe login`，提交前的检查看到「未绑定 + 目录里有计入的业务数据（如 `state/agents.sqlite3`）」，以 `IDENTITY_CONFLICT`（`data.reason = "home-binding-missing"`，带 `loginUserId` 与 `issuer`）零写入拒绝。
- 影响：仍可升级的存量 home 若在首次重新登录前登出，可能需要离线补写 `settings.homeAccount`。在登录态重新登录会从原 `identityIssuer`、`userId` 和 `owner` 补齐绑定。
- 规避：升级后先以同一账号执行一次 `mobe login`，确认 `settings.json` 出现 `homeAccount` 后再登出。已经被拒的，按[账号绑定迁移指南第 5 节](../guides/migration-account-binding.md#5-被拒且-reasonhome-binding-missing含登出态老-home-与缺少-userid-的-s4-存量-home)核对归档 issuer 和 subject 后决定是否补写。Casdoor 旧 home 按[专用迁移指南](../guides/migration-casdoor-to-oidc.md)切换到新 home。
- 原决定：接受，不修。协调者 2026-11-23 选定选项 2：不在登出时从现有登录字段自动写入 `homeAccount`，遵守「不写迁移代码、不做自动改写」原则；以迁移说明、CHANGELOG 警告与本条登记代替。
- 依据：L3 critic 报告 P1-2（隔离 home 探针：登录 → 去掉 `homeAccount` → 放入 `state/agents.sqlite3` → `remove_logout_artifacts` → 同 uid 登录，得 `HOME_ACCOUNT_CONFLICT`、`reason=home-binding-missing`）；`src/mobe/core/domain/cells/kinds/user/onboarding/credentials/flow.py` 未绑定分支；`identity/impl/onboarding/logout.py`。
- 负责人：登录线（L3）。

## KP-122 cell 成员 reconcile 一次有界漂移重启后停在 FAILED，及其余边界

- 决定：暂缓（cell 模型线；改文档回到与运行中进程一致或重启 daemon 可恢复）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/composition/cells/reconcile.py:64-88` 仍保留 `adopted-spec-drift` 有界重启与 `config-digest-mismatch` 失败锁存。`src/mobe/core/domain/cells/reconcile/actor.py:242-249` 的 `can_admit_work` 仍无 reconcile 之外的生产调用方，所记多处边界行为均未变更。

- 现象：只涉及在 `cell.members` 里声明的成员（自定义模板或手改的 cell 文档）。
  - 有界重启之后卡住：reconcile 对运行规格与文档不一致的成员只做一次停止再启动。如果停止没有生效，或者有别的启动方在停止和再次 ensure 之间按旧行拉起了进程，成员就记为 `FAILED`（`config-digest-mismatch`），旧进程继续运行。之后再改文档（换一个 model，或者再声明一次）都只是接管活进程，然后再次失败，不会再停。快照如实显示 `FAILED`、cell `DEGRADED`，但 reconcile actor 之外没有代码读 `can_admit_work`，这个 agent 仍会收到工作。
  - 失败后退役 cell：处于上述 `FAILED`、标记为未运行的槽位，退役时直接弹出，不发停止，进程继续运行。
  - 先停后起：漂移重启在确认新规格能启动之前就停掉了正在工作的 agent。如果启动失败，成员处于 `FAILED` 并停机，desired-state 行仍是 `running`，要等下一个 revision 或者 daemon 重启才会回来。
  - 回写的 model 不会自动撤回：先声明 `model: opus` 并到达 READY，再声明 `{}`，成员仍跑 `opus`，行里原来的 `sonnet` 已经被覆盖。
  - 文档的 `kind` 与本地行的 harness 不同：本地行仍按原 kind 存储（行以 harness kind 为键），所以每次 daemon 恢复都会先启动原 kind，reconcile 随即停掉它、启动文档的 kind，每次开机替换一次。新 kind 启动时不带原行的 `session_ref`。
  - 存储的参数里有裸位置参数（如 `('positional',)`）时，参数合并不是幂等的。活进程摘要永远不等于期望摘要，于是重启一次后进入 `FAILED`。受管 Claude 启动本来就拒绝这类参数；codex、pi 是否接受未知。
  - 上一轮 critic 记录、本片未处理的其余边界：恢复策略留在停机状态、但声明为 `running` 的行，会在 barrier 打开时启动；daemon 自己写 cell 也算一个新的 revision；reconcile 之外停掉的成员，快照里仍显示 READY；barrier 打开时的 tell 顺序；接管一个处于 `starting` 的 harness 会占住一个 effect 线程；`env_ref`/`policy_digest` 取自 intent；`_stop_member` 回退到 URI；被持有的行在后来的 revision 里释放后，daemon 重启又会被持有。
- 影响：只有声明了 `cell.members` 的 cell 受影响；内置模板与未声明成员的 cell 仍由 daemon 恢复负责，不受影响。卡住时快照如实显示 `FAILED`，但实际运行的进程与文档不一致，且仍然接收工作。
- 规避：把文档改回与运行中进程一致的规格（成员回到 READY、清除重启标记，之后的修改恢复正常），或者重启 daemon（标记只在内存中，每次开机允许一次重启）；退役 cell 之前，先手动停掉该成员的 harness。
- 原决定：暂缓（defer）。I6-2 只修了 critic V5 的 P1-A（kind 不一致导致一个成员同时跑两个 harness）和 P2-3（漂移重启中的重新启动没有写入 journal）。是否在新 revision 改变期望摘要时清除重启标记、退役时是否对 `FAILED` 槽位补发停止、是否改成先起后停，留给 cell 模型线后续切片（I6-4 起）决定。
- 依据：I6-2 critic V5 报告的 P2-1、P2-2、P2-4、P2-5、P2-6、P2-7（基于 `_World` 夹具的 14 个探针）；`src/mobe/core/app/composition/cells/reconcile.py` 文件头的决策块。
- 状态更新（I6-5 合入 I6-2，2026-11-24，integration critic P2-5）：
  - 范围扩大：上文「只有声明了 `cell.members` 的 cell 受影响、内置模板不受影响」已不成立。I6-5 的 registrar 把 `managed-worker` 模板规则写进每个 claude agent 自己成员的声明，所以**每个 claude agent** 都在本条范围内。
  - kind 不一致分两种：agent 自己的成员（以 agent URI 命名、即 `mobe agent start` 启动的那个 harness）拒绝（`OWN_MEMBER_HARNESS_MISMATCH`），什么都不停、什么都不启动，cell 为 `degraded`，直到文档改回或用 `mobe agent start --harness` 切换；上文「每次开机替换一次」只适用于非自己的声明成员。
  - 被持有的行（coordinator 裁定 P2-1）：持有只看行状态。任何文档修订（包括 registrar 自己写的模板种子与 owner 的修改）都不会再启动 `failed` 行，只有显式的 `mobe agent start` 能放行（确认后的生命周期把行改回 `running` 并触发 reconcile）。上文「被持有的行在后来的 revision 里释放后，daemon 重启又会被持有」已不再发生。非 agent 自己的声明成员没有能放行它的命令（`agent.start` / `lifecycle.start` 没有 `member` 参数），生产中是否存在这类成员行未知。reconcile 仍记为运行中的成员在行变成 `failed` 后（harness 已耗尽重启预算、进程已不在）会收到一次普通的停止；非自己成员的这次停止会删掉这一行（按阅读，未探针）。
  - 漂移重启的上限（coordinator 裁定 P2-2）：agent 自己的成员按**期望摘要**各重启一次：重启后仍不一致时记下该期望摘要，之后不改变它的修订都不再重启，成员保持 `FAILED`（`config-digest-mismatch`）；改变配置的修订再得到一次重启。非自己成员保持 I6-2 的更严格规则（每个成员一次，直到某次 ensure 达到期望摘要；配置变化本来就走计划内的停止再启动）。
  - 新的进入方式（integration critic P2-3）：非自己成员的新启动未确认策略时，成员为 `FAILED`，新起的进程不停、重启标记不清，之后的修订接管它又失败。生产可达性未知，大概率没有。
  - 已确认的策略被报为「无策略」（P2-4）：一个按带规则的文档启动、之后被不带规则的文档首次观察到的接管进程，成员的 `policy_digest` 显示为空。claude 成员会被 registrar 重新写入种子，窗口在非种子成员或 registrar 推迟时。
  - 非自己成员的新启动失败时（包括「无策略」），已发布的策略条目不撤回（P2-7，按阅读）；agent 自己的成员会释放。
- 负责人：cell 模型线（cm）。

## KP-123 Windows 提升权限进程下 `mkdir(0o700)` 目录被判 `unsafe-acl`

- 决定（2026-12-16）：修复产品，不要求用户自行准备目录或修改 ACL。
- 定向验收（2026-12-16）：修复提交 `41742360eef521e8710c49619f40dc47d72890d6` 集成到基线 `dd074d79ac84070afbe02317095e8a72eb8a5c2f`，产品树为 `249f5d010ac9ff366a6ffcef3489e9f33fe6365d`；探针提交 `c5999237b306cc9c466038f880d0940b80de76c0` 只追加探针与工作流。GitHub 托管 Windows runner 实测 `49705613356`（Windows Server 2025 x64、CPython 3.12.10）：提升令牌 5/5、标准令牌 5/5，两个进程退出码均为 0。后续原子锁修复 `de4eb2eabb` 在托管运行 `49710393718` 的两种令牌下也各通过 5 项，代理设置可写。两腿都验证了 CPython 私有目录准入、新建产品目录的受保护 DACL、既有合规目录下 `Store.ensure()` 两次成功且目录 ACL 不变、拒绝既有继承宽授权且 ACL 不变、拒绝缺少当前账号授权的锁文件。仅为定向验收，不代替 Windows 全量、ARM 或真机测试。
- 已实现：私有目录仅接受当前用户属主，或进程令牌确实提升且启用 Administrators 时的 Administrators 属主。目录 DACL 只允许当前用户、SYSTEM、Administrators，以及解析为已验证属主的 OWNER RIGHTS；宽授予（包括继承）、无 DACL、重解析点、无法核实的 ACE 或无法读取的描述符仍拒绝。文件（含锁）的私有性规则和 POSIX 权限规则不变。首次运行尝试、用户密钥及 request-http 运行目录复用内核的私有目录创建逻辑，在 Windows 上创建时带受保护的 DACL；既有和并发创建成功的目录仅校验，不覆盖 ACL。下述现象与对照是修复前的历史证据。

- 现象：CPython 3.12.4+（gh-118486）在 Windows 上对 `os.mkdir(path, 0o700)` 写入受保护的 DACL `D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)`。提升权限的进程（管理员 PowerShell、内置 Administrator、关闭 UAC 的管理员账户）新建对象的默认 owner 是 `BUILTIN\Administrators`，不是用户本人。这样建出的目录没有当前用户 ACE，`OWNER RIGHTS` 又只在 owner 等于当前用户时才计为当前用户可读，`private_metadata_violation` 返回 `unsafe-acl`。被 `secure_private_directory(create=True)` 建出并 harden 的 home 与 state 不受影响；之后用普通 `mkdir(mode=0o700)` 建、随后被校验的目录受影响，例如 `src/mobe/core/app/onboarding/first_run_attempt.py:791`（`FIRST_RUN_STORE_UNAVAILABLE`）与 `src/mobe/core/domain/cells/kinds/user/user_key/store.py:61`（`USER_KEY_QUARANTINED`）。这些目录下新建的文件继承同一 DACL，owner 同样是 Administrators。
- 影响：只有 Windows、Python 3.12.4 及以后、且进程处于提升状态。bootstrap 在 admission 通过后的下一个私有目录上失败。此前在提升状态下运行失败而留下的 home，其 `state\` 已存在，launcher 不改写，仍被拒。非提升进程不受影响；POSIX 不受影响。
- 规避：用非提升的 shell 运行 mobe。真机验收须记录 `whoami /groups` 的输出，确认 `BUILTIN\Administrators` 不是 enabled 状态。已被提升进程建坏的 home 换一个新目录重新 `mobe init`。
- 原决定：暂不修（PR `fix/windows-bootstrap-private-acl` 只登记）。待真机证据确认提升状态下的实际 owner 与失败点后再定方案；候选是把这些 `mkdir` 改为创建后 harden，或在 owner 为 Administrators/SYSTEM 且当前令牌已启用该组时把对应 ACE 计为可读。
- 依据：CPython `Modules/posixmodule.c` 在 v3.12.4 起的 `mode == 0700` 分支及下方历史实测。修复后的回归见 `tests/kernel/platform/test_private_access.py`（令牌、OWNER RIGHTS、拒绝矩阵和文件锁）与 `tests/daemon/onboarding/lifecycle/test_windows_state_dacl.py`（模拟的安全描述符、新建与既有路径）。
- 状态更新（2026-11-26，PR #69 的后续调查，只探测、没有改代码）：上面“真机 UNKNOWN”的两点在 GitHub 托管 Windows runner 上测到了（不是 Windows 11 真机）。runner 账户是提升权限的管理员（默认属主 `BUILTIN\Administrators`，`Administrators` 组启用）。① 位置（`%USERPROFILE%` / `RUNNER_TEMP`）× 建法（pwsh `New-Item` / 普通 `os.mkdir` / `os.mkdir(…, 0o700)` / pytest `tmp_path`）八格逐格实测：用 0o700 建的目录（含 `tempfile.mkdtemp`、pytest 的 `tmp_path` 与 xdist 目录）描述符是受保护的 SYSTEM / Administrators / OWNER RIGHTS 三项，在用户目录下属主是 `Administrators`、被拒；pwsh 建的或继承了 pwsh 所建父目录的目录带着账户自己的 ACE，在用户目录下通过。`RUNNER_TEMP` 下任何建法的目录都被拒：未受保护的会从那里继承 `BUILTIN\Users` 等条目，0o700 建的虽然挡住了继承，但在标准账户的宽测里同样未通过。② 用户目录下同样的 0o700 目录在标准账户（非提升，属主是账户自己）下通过。③ 全量运行里 bootstrap / agent home 这一类 `unsafe-acl` 失败（四个目录宽测，x64，307 个失败里占 127 个）在标准账户下归零。所以只把 pytest 的 `--basetemp` 挪到用户目录不解决问题：在用户目录下，决定结果的是 `mkdir` 的 mode 参数加提升权限的账户。另外两类同名公开错误的失败与临时目录无关：transport 存储目录和 tailnet 的锁文件在 Windows 上拿 `stat` 的模式位去比 `0o700` / `0o600`（目录恒为 `0o777`、文件恒为 `0o666`），标准账户下照旧失败（宽测里分别为 104、73 个），属于产品问题。换标准账户还新出现 8 个 “changed while being read”（`config.py:814`），未定位。全套没有在标准账户下跑过，不能按比例外推；真机未测。决定不变：待负责人定。可选方向有两个：把产品里这些 `mkdir(0o700)` 改成创建后加固（KP-123 原有的候选）；或者让 Windows 上的测试在非提升账户下运行——后者只消得掉第一类。运行 https://github.com/Hyprial/mobe/actions/runs/45651791091 与 https://github.com/Hyprial/mobe/actions/runs/45656522065 ，临时分支已删除。
- 负责人：Windows 可移植性线。

## KP-124 Windows 上启动记录的 `handoff_note` 仍称「private 0600 file」

- 决定：暂不修（登记；`handoff_note` 是可改写的说明文字，不影响 `handoff_path` 与文件本身；负责人 Windows 可移植性线）；核实 2026-12-14
- 核实依据：`src/mobe/gui/install/report.py:98-100` 的 `handoff_note` 及 `contract/cli/gui-startup-record.v1.json:156,224,292` 示例仍写死 `Open the absolute URL in this private 0600 file.`，未改为平台中性文案。

- 现象：`mobe gui --no-open --json` 的启动记录里，`handoff_note` 在所有平台上都是同一句「Open the absolute URL in this private 0600 file. The host removes it after the launch grant is consumed or expires; Ctrl-C also removes it.」（`src/mobe/gui/install/report.py:99-100`），人读输出的 `open` 行也打印它。Windows 没有 mode 位，交接文件的私有性靠运行时目录的账号私有访问（DACL），不是 0600。契约 `contract/cli/gui-startup-record.v1.json` 的 `consumerChecks` 已按平台分别说明，但其 Windows 形态示例的 `handoff_note` 与 POSIX 示例保持同一句缩写，照 host 的现状写「0600」。
- 影响：只是说明文字不准确。`handoff_path`、交接文件的内容与访问控制、launcher 的解析都不受影响；`handoff_note` 不在 `startupRecord.required` 内，consumer 不应解析它。在 Windows 上读启动记录或契约示例的人会看到与实际机制不符的「0600」说法。
- 规避：Windows 上以契约 `consumerChecks` 与 `contract/cli/README.md` 的 `--no-open` 条目为准，忽略 `handoff_note` 里的「0600」。
- 原决定：暂不修（登记）。修改 host 文案属于 `src/` 改动，不在放宽 `handoff_path` pattern 的契约 PR 范围内；`handoff_note` 按 `contract/cli/README.md` 可以改写而不升版本，后续在 Windows 可移植性线改为不含 mode 的平台中性说法，并同步契约示例。
- 依据：`fix/windows-handoff-path-contract` 的 critic 审查 S2（2026-11-23）；`src/mobe/gui/install/report.py:99-100`；Windows 真机上的实际输出未实测（UNKNOWN）。
- 负责人：Windows 可移植性线。

## KP-125 同一 adapter 被两个 agent 的 cell 声明时，写入不拒绝，路由读作“未绑定”

- 决定：延后（I6-4 critic P2-3；cm 线）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/application/actors/cell_admin/service.py:396-475` 的 `update_agent_cell` 不检查跨 cell 的 adapter 冲突。`src/mobe/core/domain/cells/adapter_routing/index.py:87-105` 虽计算 `status="conflict"`，但 `src/mobe/core/app/application/actors/agents_admin/adapters.py:420-427` 只调 `index.lookup(adapter)` 返回 `None`，对外仍表现为未绑定。

- 现象：adapter 绑定写在 agent cell 文档的 `role: "adapter"` 成员里（I6-4）。`agent.cell.update` 写入时不检查别的 agent 的 cell 是否已声明同一 adapter。路由索引发现两份声明时按冲突 fail-closed（`src/mobe/core/domain/cells/adapter_routing/index.py` 的 `status="conflict"`），但对外只表现为未绑定：`adapter.list` 的 `agent` 为 `null`，入站发送者收到“没有绑定的 agent”。
- 影响：一次误写就会让原来已绑定 agent 的入站流量停下，且没有明确提示冲突。写入只允许本机运维者（local-operator），路由不会把消息投给错误的 agent。
- 规避：改绑前先用 `mobe adapter list` 确认该 adapter 当前绑定的 agent，并从旧 agent 的 cell 去掉该成员再写新 agent；`adapter.list` 出现 `agent: null` 而 cell 里明明声明了该 adapter 时，检查是否有第二个 agent 也声明了它。
- 原决定：延后。下一片在 `adapter.list` 或 `agent.cell.update` 里公开冲突状态（索引已计算 `status="conflict"`），属于小的契约增补。
- 依据：I6-4 V2 critic（P2-3）；`cells/adapter_routing/index.py` 冲突判定。
- 负责人：cell model（cm）线。

## KP-126 cell 文档里的 adapter 成员不检查 adapter 是否存在

- 决定：延后（I6-4 critic P2-4；cm 线）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/application/actors/cell_admin/service.py:199-217,246-259,396-464` 的 `_parse_members` 与 `_validate_candidate_cell` 仅校验结构与格式，不核对 `cell.members.<ref>.adapter` 对应的 adapter 是否已配置。

- 现象：`agent.cell.update` 接受 `cell.members.<ref>.adapter` 指向任意名字，不核对本机是否配置了该 adapter。已退役的 `adapter.pin` 会拒绝未知 adapter。
- 影响：拼错名字时不绑定任何东西也不报错；之后用旧名字重新添加 adapter，会重新接到仍列着它的那个 agent 上。
- 规避：写入后用 `mobe adapter list` 核对该 adapter 的 `agent`；删除 adapter 时同时从 agent cell 去掉对应成员。
- 原决定：延后。后续切片在写入时校验 adapter 存在（或给出警告）。
- 依据：I6-4 V2 critic（P2-4）。
- 负责人：cell model（cm）线。

## KP-127 `agent.cell.get` 的受众包含 `bound-agent`，可读其他 agent 的 cell 文档

- 决定：延后（I6-4 critic P2-5，待 owner 确认受众；cm 线）；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/api/request_catalog/agent/cell/specs.py:284` 声明 `agent.cell.get` 的 `audience=("local-operator", "bound-agent")`，已绑定 agent 仍可读取同 owner 下其他 agent 的 cell 文档。

- 现象：`agent.cell.get` 的受众是 `local-operator` 与 `bound-agent`（`src/mobe/core/edge/api/request_catalog/agent/cell/specs.py`）；`agent.cell.update` 只有 `local-operator`。任何已绑定的 agent 都能读取其他 agent 的 cell：成员、adapter 名字与权限列表。不含凭据。
- 影响：同一 owner 下 agent 之间可见彼此的组织结构；写入没有放宽。
- 规避：无。
- 原决定：延后，待 owner 确认 `agent.cell.get` 的预期受众；没有找到写明受众的设计文本。
- 依据：I6-4 V2 critic（P2-5）。
- 负责人：cell model（cm）线（owner 裁定受众）。

## KP-128 Lark 入站在 daemon 不可用超过 120 秒重试预算后记为 `forward-retry-exhausted` 死信，需要手工恢复

- 决定：延后（I6-4 critic；cm 线）；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/platform/lark/inbound/adapter.py:305` 与 `src/mobe/core/edge/adapters/platform/lark/inbound/pipeline.py:139,293` 仍按默认 120 秒 `_transient_retry_budget` 超时后记 `forward-retry-exhausted`。`src/mobe/core/edge/adapters/platform/lark/inbound/reconcile.py:173` 的 `recover_message` 在 `src/` 内仍无自动调用方。

- 现象：I6-4 让 daemon 的 cell 运行时不可用时 `adapter.list` 返回 `DAEMON_NOT_READY`。Lark worker 对它按瞬时错误重试，有界：`_transient_retry_budget` 默认 120 秒，指数退避（`src/mobe/core/edge/adapters/platform/lark/inbound/pipeline.py`）。超过预算后该入站消息记为 `forward-retry-exhausted`，正文保留，发送者收到注明 `DAEMON_NOT_READY` 的“未送达”回复。`src/` 里没有代码自动调用 `recover_message`（`inbound/reconcile.py`）。
- 影响：短于 120 秒的不可用不会产生死信；更长的不可用会留下需要手工恢复的消息。与现有 `DAEMON_RESTORING` 的行为一致，消息不会记为 `no-target`。
- 规避：daemon 恢复后对 `forward-retry-exhausted` 的消息手工执行恢复。
- 原决定：延后。自动恢复与预算调整由后续切片处理。
- 依据：I6-4 V2 critic（Lark 注意事项）。
- 负责人：cell model（cm）线。

## KP-129 cell 运行时组合失败期间，本机 agent 发给 owner 的消息被拒绝

- 决定：接受（I3 契约 §3.2 第 6 行：读不到 cell 不选聊天；按 cell authority 迁移说明手工修复 cache 恢复）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/application/messaging/inbox_surface/send_targets/user.py:199-208,291` 在 cell 运行时不可用时仍返回 `pushSkipped="cell-unavailable"` 与 `USER_DELIVERY_UNAVAILABLE`，消息不入队，需恢复组合或人工修复缓存。

- 现象：cell 运行时组合失败后（日志 `cell.runtime_unavailable`，`app._cell_runtime_failed_at` 已设），`recording_available` 为假，发给 `user:<owner>` 的消息不再入队，只走推送（`src/mobe/core/domain/cells/user_agent/local_target.py`）。推送路径上读不到发送方的 cell，本机每个 agent（绑定 adapter 的与未绑定的都一样）都落在契约 i7-0 v2 §3.2 第 6 行：`message.send` 以 `USER_DELIVERY_UNAVAILABLE` 失败，`send.user_push` 带 `pushSkipped: "cell-unavailable"`，不转交 user-proxy（`send_targets/user.py` 的 `_hand_off_unqueued`）。不是本机 agent 的发送者（operator 等）仍转交 user-proxy。I7a（2026-11-24）起 user-proxy 交接已删除：operator 等发送者改由 user agent cell 推送，组合失败时同样读不到 user agent cell，也以 `USER_DELIVERY_UNAVAILABLE` 失败（`pushSkipped: "cell-unavailable"`）。
- 影响：持续到组合成功为止；daemon 每 `COMPOSE_RETRY_S`（30 秒）重试一次，瞬时原因（如 OrgFS 一时不可用）消失后的下一次重试即自动恢复。`cache-identity-mismatch`、持续的 `cache-unreadable` 与 `authority-uid-missing` 需要人工修复，在那之前本机所有 agent 发给 owner 的消息一直失败。消息没有入队，也不进对话记录；发送方收到错误，可用同一个 key 重发。workflow 报告把该错误码视为可重试并保留（`delivery/sends.py` 的 `_REPORT_RETRYABLE`），重试上限未核实（UNKNOWN）。
- 规避：按 `docs/guides/migration-cell-authority-uid.md` 第 4 节处理日志中的 `reason`（移走冲突的 `state/cells.sqlite3` 三文件，或补齐 uid 后重启 daemon）；`docs/guides/migration-im-push-by-agent-binding.md` 第 3 节第 7 条写明了操作员视角的现象与恢复。
- 原决定：接受。读不到 cell 时不猜测绑定、不选聊天、不退回 user-proxy，是契约 §3.2 第 6 行与 §3.4 的明确规定，失败是闭合且有日志的。它收窄了设计 §10.0 关于 owner 消息照常入队的承诺，需告知 owner。
- 依据：I3 critic（cm-coord3，P2-1 / Q3）。
- 负责人：cell model（cm）线。

## KP-130 「本机运维者」不是硬边界：agent 自己的 shell 可读写 user agent cell

- 决定：接受（I7a critic P2-4；与 I7a 之前普通 agent cell 的 `agent.cell.update` 同等强度；cm 线）；R29 拆两边删除本机 IPC 调用方分类：hc-terminal-backend 线删 10 个文件，3 个 provider-key 文件随 magpie 退役 PR 删；两边都进 dev 后由后合入的一方关闭；核实 2026-12-14
- 核实依据：#511 移除了部分本机调用方限制，`src/mobe/core/edge/api/ipc/router.py:173,227` 仍有身份绑定相关分支。原记录要求继续核对的密钥管理路径尚存。

- 现象：I7a 起 `agent.cell.get` / `agent.cell.update` 在允许清单内接受 user agent cell，受众是本机运维者（`src/mobe/core/app/application/actors/cell_admin/service.py` 的 `_local_operator`）。运维者判定由 `_identity_binding_operator`（`src/mobe/core/edge/api/ipc/router.py`）给出，其 docstring 已写明：agent 自己的 shell 运行 CLI 时算未验证的运维者。daemon 能识别的调用方（worker origin、`actor`/`sessionRef`、已登记的交互 peer）会被拒绝，识别不了的进程不会。
- 影响：这样的进程可以读 user agent cell，并改写其 adapter 成员与 `user` 连接，从而改变 owner 副本推往哪些聊天（只能是本机已配置的 adapter）。与 I7a 之前对任何普通 agent cell 执行 `agent.cell.update` 的强度相同；同一进程本来也能直接读磁盘上的 `channels.json`。
- 规避：无；不要把「只有本机运维者」读成硬边界。
- 原决定：接受（继承的限制，I7a 只扩大了它的作用面）。
- 状态变化（2026-12-09，R29）：负责人决定删除本机 IPC 上全部 agent/operator 调用方分类与依赖它的本地拒绝（`docs/design/hc-terminal-backend-2026-11-27.md` 的 R29 决定）。同一 OS 用户下，peer pid 区分不了 agent 自己的 shell 与运维者，AI 的行为由 harness 工具权限约束。daemon worker 仍只能经 `worker.channel.request` 信封调用其 15 个方法的允许清单，`local-bootstrap` / `local-gui` 面隔离不变。本条不再描述一个缺陷，而是这一决定的现行表述；按协调者裁定拆两边执行：
  1. hc-terminal-backend 线的 R29 层删除 10 个文件里的分类与拒绝：`agent.cell.get` 对 user agent cell 的读者拒绝与 `agent.cell.update` 的运维者检查（两者在契约里声明的 `USER_AGENT_IMMUTABLE` / `CALLER_NOT_AUTHORIZED` 一并删除，openapi 与 GUI 生成客户端已重生成），adapter 注册/路由/授权/onboard/身份、`agent.harness-args.set|clear`、成员终端 attach、删除预览、`userKey` 的交互 peer 判定与投递重试里的辅助调用。
  2. `provider_key_management/{ipc,legacy}.py` 与 `agents_admin/provider_credential.py` 三个文件里的本地非运维者拒绝随 magpie 退役 PR 随删随清；`router.py` 的 `_identity_binding_operator` 与 `_interactive_identity_binding_peer` 在 R29 层保留，只剩这三处调用。
  3. 两边都合入 dev 之后，由后合入的一方删除这两个函数并关闭本条。
- 依据：I7a critic（cm-coord3，P2-4）。
- 负责人：cell model（cm）线；R29 拆分由 hc-terminal-backend 线与 magpie 退役线分担。

## KP-131 成员 reconcile 重启时新旧配置都起不来，agent 停到下次启动或 `mobe agent start`

- 决定：接受（I6-5 critic V3 P1-1 裁定；cm 线）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/composition/cells/own_member/effects.py:406-460` 在策略或模型重启时仍先以 `keep_intent=True` 停机再启新配置，失败后尝试回滚旧配置。两次启动均失败则停机待下次 daemon 启动、修订或 `mobe agent start`，停止自身失败仍经 `src/mobe/core/app/state_persistence/ports.py:313` 的 `fail_harness_removal` 结算。

- 现象：reconcile 为策略或 `model` 变化重启 agent 自己的成员（或首次接管未确认策略的运行中 harness）时，先停 harness，再以新配置启动；新配置失败后以失败前运行的配置重拉。两次启动都失败（例如同一个原因导致的进程起不来）时，agent 不在运行，成员为 `failed`，cell 为 `degraded`。
- 影响：该 agent 停到下一次 daemon 启动、下一个改变其配置的文档修订，或操作者执行 `mobe agent start`。重启时 desired-state 行不删除（`keep_intent` 停止，`lifecycle_ops.lifecycle_down`），所以启动恢复会按该行重新拉起；daemon 在停与启之间被杀同样如此（`tests/daemon/application/actors/harness_args_lifecycle/test_restart_keeps_intent.py`）。例外：重启的停止本身报错、随后两次启动也失败时，停止经 `fail_harness_removal` 结算，行仍被删除（I6-5 critic V4 P2-1）。两次启动失败后到恢复之前，行状态为 `running` 而没有进程，只读行状态会误以为 agent 在运行；成员（`failed`）与 cell（`degraded`）的状态是准确的。
- 规避：`mobe agent start <agent>`。
- 原决定：接受。保留启动意图后状态可见、可自愈；同一次重启内不再自动重试。
- 依据：I6-5 critic V3（P1-1 裁定：保留 desired-state 行后可作为已知问题）。

## KP-132 留有 user-proxy 启动记录的 home 升级后 daemon 起不来，原因只在启动日志里

- 决定：接受，不写兼容或迁移代码；核实 2026-12-14
- 核实依据：`src/mobe/kernel/impl/facts/launch_spec/spec.py:263` 仍拒绝 `user-proxy` 等非声明 harness 并报错 `has an invalid harness。expected codex, claude, pi, jev, or agy`。`src/mobe/cli/commands/common/daemon_start.py:188,258` 的 `recentLog` 仍恒为 `None`，终端仍不回显启动日志原因。

- 现象：I7b 删除了 `user-proxy` harness。升级前没有销毁 user-proxy 的 home，desired state（`state/lifecycle-operations.sqlite3` 的 `harnesses` 表，或未导入的 `state/desired-state.json.v1`）里仍有 `harness = 'user-proxy'` 的一行；新版本读 desired state 时拒绝它，daemon 启动即退出。终端只显示 `DAEMON_START_FAILED`（`daemon exited during startup with status 1`，`recentLog` 为 `null`），原因在 `state/daemon-launch.log` 最后一行（`providers[N] has an invalid harness; expected codex, claude, pi, jev, or agy`），只给序号不给 agent 名。
- 影响：手工修复之前，需要 daemon 的所有命令都失败；`mobe daemon status` 不受影响。修复后 `lifecycle_resources` 表留下一行 `harness:user-proxy:<proxy 名>`（active），实测无害（两次停启、`agent list`、`agent destroy` 都正常）。
- 规避：升级前按 `docs/guides/migration-im-push-by-agent-binding.md` 第 14 节销毁 user-proxy；已升级的按同节「手工修复」删掉 `harnesses` 表里那一行再启动 daemon。
- 原决定：接受（A-4，Allen 批准：不写兼容或迁移代码，迁移指南是唯一的安全网）。`daemon start` 不把启动日志的原因带到终端是 I7b 之前就有的行为（`daemon_start.py` 的 `recentLog`），另行处理。
- 依据：I7b critic（cm-coord3，P1-1 / P2-1 / P2-3），隔离 home 实测。
- 负责人：cell model（cm）线。

## KP-133 `agent tiers probe` 在 CLI 进程里跑探测，绕过 daemon 请求（两行受审例外）

- 决定：暂留，待迁移至 daemon 方法；核实 2026-12-14
- 核实依据：`src/mobe/cli/commands/agent/runtime/tiers.py:79-85` 仍直接导入并调用 `mobe.daemon:probe_capabilities`，绕过 daemon 请求。`scripts/ci/check_daemon_request_architecture.py:116-120` 仍保留对应的两条 `REVIEWED_CLI_EXCEPTIONS` 受审例外。

- 现象：S3c 起 `mobe agent tiers probe` 直接导入 `mobe.daemon:probe_capabilities`，在 CLI 进程内运行 harness 探测并写 `state/runtime-capabilities.json`，不发任何 daemon 请求。daemon-request 架构门因此在 `src/mobe/cli/commands/agent/runtime/tiers.py` 报 `backend-import` 与 `command-without-request` 各一行，登记在 `scripts/ci/check_daemon_request_architecture.py` 的 `REVIEWED_CLI_EXCEPTIONS`（各以 1 为上限，内容由测试固定）。
- 影响：运行能力缓存有两个写者进程（daemon 的 provider-auth 标记与 CLI 的显式探测），只靠文件锁协调；先读后写不在锁内，并发时 CLI 的探测可能覆盖 daemon 刚写的账号标记。没有可用的 daemon 方法替代：契约里没有运行探测或读写运行能力的方法。
- 规避：避免在 daemon 处理 provider-auth 故障/恢复的同时运行 `agent tiers probe`；被覆盖时重跑一次 probe。
- 原决定：暂留为债。退出条件：新增 daemon 方法 `agent.tiers.probe`（探测可能持续 `timeout × 组合数` 秒，需流式或作业形态；记录视图由读方法提供），daemon 成为缓存唯一写者，届时删除这两行例外及 `dispatch.py` 余下的后端行。新增方法是新的已发布面，需 owner 批准。
- 依据：S3c critic（cm-coord3，P1-1 / P2-4）。
- 负责人：cell model（cm）线。

## KP-134 Windows 上 Pi agent 起不来：SDK 包根探测失败，绕过后 worker 在生成 session ID 时退出

- 决定：已修复（v0.5.5.5，#69、#92）
- 核实依据：#69 修复 SDK 包根探测，`ec481f9bb9` 补传 `SYSTEMROOT`。仅据实现和既有验证判断，本次未在 Windows 真机复跑。

- 现象：Windows 11 第二轮真机验收（dev @ 14d37d8142，PR #3106 评论）中，DeepSeek key 已写入 agent secret store 并授权，worker environment receipt 显示 grant 已投影；未带 `--approve` 时按预期返回 `PI_P2_LAUNCH_UNTRUSTED`。带上批准后有两处失败：
  1. SDK 包根探测：npm 全局安装在 Windows 上把 `pi` 装成 `%APPDATA%\npm\pi.cmd` 一类的 shim，SDK 包在旁边的 `node_modules\@earendil-works\pi-coding-agent`。`find_pi_package_root`（`src/mobe/core/edge/adapters/harness/pi/loader.py`）只沿 `shutil.which` 结果的父目录向上找 `package.json`，shim 的父目录链上没有该包，于是报「Pi SDK package root not found」。此原因按阅读代码推断，真机只观察到探测失败，未逐步核对。
  2. 用临时 shim 绕过探测后，Pi SDK worker 实际启动，但在 Node `Crypto.getRandomValues` 生成 session ID 时退出，未进入模型请求。具体原因未定位（UNKNOWN）；mobe 的 Pi 资源（`resources/*.ts`、`pi_controlled_loader.mjs`）使用 `node:crypto` 的 `randomUUID`，失败点可能在 SDK 自身或 worker 的 Node 运行环境。
- 影响：只有 Windows。登录后无法在 Windows 上运行 Pi agent；Linux 与 macOS 不受影响。
- 规避：无可用规避（绕过探测后仍在第 2 步失败）。
- 原决定：待修。复现线索：Windows 11、npm 全局安装 `@earendil-works/pi-coding-agent`，`mobe agent start` 一个 Pi agent（带 `--approve`）；worker 日志见 `<MOBE_HOME>\state\logs\workers\<agent>.jsonl`。修复方向：探测时识别 npm `.cmd`/`.ps1` shim 并解析到 `node_modules` 下的包根；再按 worker 日志定位 `getRandomValues` 失败的调用栈与 Node 版本。
- 状态更新（2026-11-24，PR #3139）：第 1 点代码已修，Windows 未实测（UNKNOWN）。`find_pi_package_root` 在父目录链之后再检查命令所在目录下的 `node_modules/@earendil-works/pi-coding-agent`（仍校验包名，不做更大范围搜索，不读 npm 配置）；回归测试 `tests/daemon/harnesses/pi/configuration/launch_trust/test_pi_sdk_package_root.py` 在 Linux 上修复前红、修复后绿。第 2 点未处理：读代码发现 worker 子进程环境词表 `BASE_CHILD_ENVIRONMENT_NAMES`（`src/mobe/core/runtime/agent/home/environment.py`）不含 `SYSTEMROOT` 等 Windows 系统变量，可能是 Node 取随机数失败的原因（推断，未验证）；是否扩充该词表待 owner 裁定。
- 状态更新（2026-11-25，PR #69）：两点都在 runner 上取得实测。GitHub 托管 Windows runner（Windows Server、管理员账户，作业运行在该账户的交互式会话里，进程链在 `services.exe` 之下、标准句柄是管道、没有控制台窗口；不是 Windows 11 真机），运行 https://github.com/Hyprial/mobe/actions/runs/45601792986（提交 f7dc519b2b），工作流 `.github/workflows/windows-followup.yml`，`npm install -g @earendil-works/pi-coding-agent@0.85.1` 后运行 `scripts/verify/windows_followup_probe.py`，Node 20.20.2、22.23.5、24.22.3 各一次。第 1 点：`pi` 解析为 npm 前缀目录下的 `pi.cmd`，只沿父目录查找（修复前的逻辑）找不到包根，`find_pi_package_root` 返回 `<npm 前缀>\node_modules\@earendil-works\pi-coding-agent`，三个 Node 版本结果相同。第 2 点：`whitelist_replacement_environment` 过滤 runner 环境后只剩 `PATH`。在这个只有 `PATH` 的环境下，Node 22 与 24 启动即以退出码 134 结束（`Assertion failed: ncrypto::CSPRNG(nullptr, 0)`，`node -e` 取随机数与运行 Pi 的 CLI `--version` 相同）；只加回 `SYSTEMROOT` 两者都通过，单独加回 `WINDIR`、`COMSPEC`、`PATHEXT`、`TEMP`、`TMP` 中任一个都不通过。Node 20 在只有 `PATH` 的环境下取随机数正常（Pi 0.85.1 的 CLI 在 Node 20 下任何环境都以退出码 1 结束，与本问题无关）。读代码确认真实启动路径不会补上 `SYSTEMROOT`：`compose_worker_child_launch` 只取 `BASE_CHILD_ENVIRONMENT_NAMES` 中的名字，唯一会复制这些系统变量的 `native_profile_environment` 没有调用方。所测的是 Node 能否启动；一次真实的 worker 会话（启动 shell、写临时文件）没有运行，其余五个名字是否需要未测。真机上的现象是 worker 启动后在 `Crypto.getRandomValues` 处退出，与此处的启动即断言不同，两者是否同一原因仍是推断，取决于真机的 Node 版本，未知。子进程环境词表是冻结表，未改动，待 owner 裁定。未在 Windows 11 真机复测。
  读代码另发现两处同类问题，均未改、未实测：`src/mobe/core/edge/adapters/provider/provider_auth/helper.py` 的 `find_pi_package_root` 假设 `<root>/dist/bundle/cli.js`，在 shim 布局下返回 `None`，Pi OAuth 类 provider 的重新登录会得到 spawn error；`loader.py` 中 workspace 信任根的 `st_mode & 0o077` 检查在 Windows 上恒为非零，不带 `--approve` 的 workspace 范围启动会被拒绝。
- 状态更新（2026-11-26，PR #69）：第 1 点状态改为“已修复（GitHub 托管 Windows runner 验证；真机未测）”，依据是上一条的修复前后对比：只沿父目录查找时找不到包根，修复后找到，三个 Node 版本结果相同。回归测试 `test_pi_sdk_package_root.py` 里 POSIX 符号链接布局的用例原先按裸名在 `PATH` 上找 npm 的 bin，Windows 的 `PATHEXT` 查找找不到无扩展名的文件；现在直接以符号链接本身的路径作为命令，仍覆盖符号链接解析和向上查找，账户不能建符号链接时跳过并写明原因。该文件在 runner 上的结果见 KP-135 的 2026-11-26 更新。第 2 点状态不变。
- 依据：PR #3106 第二轮真机验收评论（2026-11-24）第 4 项；跟进 WIP PR `fix/windows-followup-pi-and-dev-build`。
- 负责人：Windows 可移植性线。

## KP-135 Windows 源码开发构建：PowerShell 下 native 构建报 WinError 193，editable 安装缺 `mobe-tailcat.exe`

- 决定：第 1 点已修复（native 构建不再执行 `.sh`，#3139；GitHub 托管 Windows runner 验证；真机未测）；第 2 点 editable 缺 sidecar 待 owner 裁定；负责人 Windows 可移植性线；核实 2026-12-14
- 核实依据：`a1dab49489` 将归档 PR #3139 的改动迁至 GitHub PR #69（`bb74c4b015`，`v0.5.5.5`）。`src/mobe/gui_build_hook.py:326-328` 改为进程内构建，但第 243 至 249 行仍在 editable 安装时跳过 sidecar。

- 现象：Windows 11 第二轮真机验收（dev @ 14d37d8142）中，源码树上的开发安装有两个问题：
  1. 在 PowerShell 中执行 `MOBE_BUILD_NATIVE=1 uv sync --extra test --reinstall-package mobe` 报 `WinError 193`。构建钩子 `_build_editable_native`（`src/mobe/gui_build_hook.py:331`）以 `subprocess.run([str(script)])` 直接执行 `scripts/build/build_native_engine.sh`，Windows 不能把 `.sh` 当可执行文件启动。
  2. editable 构建在 `CustomBuildHook.initialize` 里走 `_verify_editable_native` 后直接返回，不调用 `_stage_tailcat()`，所以 `uv sync --reinstall-package mobe` 之后源码树里没有 `_bin\mobe-tailcat.exe`。`locate_tailcat_sidecar`（`src/mobe/core/edge/adapters/transport/network/tailcat/binary.py:103`）只查 `MOBE_TAILCAT_BINARY`、wheel 内 `mobe\_bin` 与 `<MOBE_HOME>\bin`，有意不查 `PATH`；首次设备注册因此返回 `DEVICE_ENSURE_FAILED`。
- 影响：只影响 Windows 上从源码做 editable 开发安装；wheel 安装不受影响（wheel 构建会 stage sidecar）。第 2 点的 editable 跳过 sidecar 与平台无关，但 POSIX 开发者通常另有 sidecar 来源，本次只在 Windows 真机上观察到。
- 规避：在 Git Bash 中执行 native 构建；把版本校验通过的 Windows sidecar 放进 `<MOBE_HOME>\bin`，或用 `MOBE_TAILCAT_BINARY` 指定。真机验收以此完成了 device provisioning。
- 原决定：待修。修复方向：Windows 上经 `bash` 调用构建脚本（或提供 PowerShell 等价脚本），并在 editable 构建时给出 sidecar 的来源或明确提示。
- 状态更新（2026-11-24，PR #3139）：第 1 点代码已修，Windows 未实测（UNKNOWN）。editable 的 native 构建改为构建钩子在进程内调用 `src/mobe/cli/packaging/native_editable.py` 的 `build_editable`，不再执行 `.sh`；暂存文件名取自解释器的扩展后缀（Windows 为 `actors.pyd`）；`scripts/build/build_native_engine.sh` 的默认路径委托给同一入口。Linux 实测（[redacted]，x86_64，提交 cf3741dcc2，2026-11-24）：`MOBE_BUILD_NATIVE=1 uv sync --extra test --reinstall-package mobe` 退出码 0，随后 `from mobe._core import actors` 导入 `src/mobe/_core/actors.abi3.so`、`ENGINE_ABI_VERSION` 为 1；切片提交 f829121fa9 上直接运行该脚本同样通过（输出未入库）。预计的限制（推断，未实测）：Windows 上 daemon 正加载 `actors.pyd` 时重建会因文件占用失败，需先停 daemon。第 2 点（editable 不 stage sidecar）未处理，待 owner 裁定。
- 状态更新（2026-11-25，PR #69）：第 1 点在 runner 上实测通过，两次完整运行结果相同。GitHub 托管 Windows runner（Windows Server、管理员账户，作业运行在该账户的交互式会话里，进程链在 `services.exe` 之下、标准句柄是管道、没有控制台窗口；不是 Windows 11 真机），运行 https://github.com/Hyprial/mobe/actions/runs/45601792986（提交 f7dc519b2b），工作流 `.github/workflows/windows-followup.yml`：同一条命令 `MOBE_BUILD_NATIVE=1 uv sync --locked --python 3.12 --extra test --reinstall-package mobe`（pwsh）在 `dev` 头提交上退出码 1、输出含 `WinError 193`；在本 PR 上退出码 0，随后 `from mobe._core import actors` 导入 `src\mobe\_core\actors.pyd`、`ENGINE_ABI_VERSION` 为 1。未在 Windows 11 真机复测。同一运行中本 PR 新增的三个测试文件 6 failed / 44 passed：`test_editable_build.py` 5 条，其中 4 条报 `Rust 1.93.1 is not available`、1 条报 `WinError 193`，这些用例用 `#!/bin/sh` 脚本充当假的 `rustup`/`cargo`/`rustc`（原因是读测试代码的推断）；`test_pi_sdk_package_root.py` 1 条是 POSIX 符号链接布局的用例。均待修。第 2 点未处理，待 owner 裁定。
- 状态更新（2026-11-26，PR #69）：第 1 点状态改为“已修复（GitHub 托管 Windows runner 验证；真机未测）”，依据是上一条的修复前后对比：同一条命令在 `dev` 上报 `WinError 193`，在本 PR 上构建并导入 `actors.pyd`。上一条记录的 6 条测试失败已修。`test_editable_build.py` 的假 `cargo`、`rustup`、`rustc` 改为同一个 Python 脚本，配一对 npm 式入口：无扩展名的文件给 POSIX shell，`.cmd` 给 Windows 的 `PATHEXT` 查找；两种入口在所有平台上都写出，由平台自己的查找选一个，测试里没有平台分支。`test_pi_sdk_package_root.py` 的改动见 KP-134。在 GitHub 托管 Windows runner（`windows-latest`，Windows Server 2025 x64；不是 Windows 11 真机）上，本 PR 新增的三个测试文件从 6 failed / 44 passed（运行 https://github.com/Hyprial/mobe/actions/runs/45603339438）变为 0 failed / 50 passed（运行 https://github.com/Hyprial/mobe/actions/runs/45643144561，临时验证分支）；Linux 上同一批测试 116 passed。工作流里两个 pytest 步骤的 `--basetemp` 从 `RUNNER_TEMP` 移到用户目录：移动前后，改动目录里因私有目录检查失败的都是同样 10 条测试（8 条 `FAILED` 报 `agent home unsafe-acl`：`test_pi_provider_credentials.py` 6 条、`test_pi_sdk_required.py` 2 条；2 条 `ERROR` 是两个 headless e2e 的 fixture 起 daemon 时输出 `mobe: unsafe-acl`），移动没有改变这一结果。原因见 KP-123 的 2026-11-26 更新。第 2 点状态不变。
- 依据：PR #3106 第二轮真机验收评论（2026-11-24）的「sidecar 调查结论」与「其他环境问题」；跟进 WIP PR `fix/windows-followup-pi-and-dev-build`。
- 负责人：Windows 可移植性线（构建与打包）。

## KP-136 Windows 上 `mobe gui --stdin-stop` 在 PTY 关闭方式下退出复现不稳定

- 决定：已复现，未修复（GitHub 托管 Windows runner：ConPTY 关闭时根进程以 `0xC000013A` 被结束，清理未运行；#3139 的控制台句柄检查不处理这一事件；另一分支上的修复尝试两次未通过，修复不在 #69 里做，另行单独处理；负责人 GUI 启动维护者 / Windows 可移植性线）；核实 2026-12-14
- 核实依据：`src/mobe/kernel/impl/manysys/signals/stdin_stop.py:25-28,86,379` 检查控制台模式，未接管控制台关闭事件。ConPTY 退出码沿用原记录。

- 现象：Windows 11 第二轮真机验收（dev @ 14d37d8142）中，`mobe gui --no-open --json --port 0 --stdin-stop` 以管道启动、单独关闭 stdin 时正常退出（退出码 0、无残留子进程）；在 PTY（终端会话）关闭方式下，退出行为复现不稳定。哪种 PTY 宿主、关闭方式与失败表现（不退出、退出码异常或残留进程）评论里没有写明（UNKNOWN）。
- 影响：只有 Windows，只涉及由终端/PTY 宿主托管、靠关闭 stdin 让 GUI 退出的调用方。launcher 等经管道托管的调用方不受影响（已实机通过）。
- 规避：用管道托管 `--stdin-stop`，或用 Ctrl-C 结束前台 GUI。
- 原决定：待测。先在 Windows 真机上固定 PTY 宿主（ConPTY / Windows Terminal / Git Bash mintty）与关闭方式，记录 `StdinStopWatcher` 是否读到 EOF 以及 `deliver_main_termination` 的投递路径（无 `pthread_kill` 时为 `_thread.interrupt_main(SIGTERM)`）。
- 状态更新（2026-11-24，PR #3139）：状态仍为待测。读代码认为 PTY 关闭方式对应三种机制（均为推断）：优雅关闭控制台或 ConPTY 时系统发 `CTRL_CLOSE_EVENT`，默认处理器以 `0xC000013A` 结束进程，`--stdin-stop` 不参与，退出码不是 0；控制台宿主被硬杀时 watcher 原先只轮询 `kbhit`，GUI 不退出；mintty 的管道写端仍被其他进程持有时 `PeekNamedPipe` 一直返回 0，GUI 不退出。本 PR 只针对第二种加了检查：控制台分支每轮复查 `GetConsoleMode`，失败即按 EOF 停止（伪造 kernel32 的单元测试 `tests/kernel/manysys/test_stdin_stop_windows_branches.py` 证明；真机上宿主消失后 `GetConsoleMode` 是否失败 UNKNOWN）。诊断脚本 `scripts/verify/stdin_stop_windows_probe.py` 打印 stdin 句柄事实并跟踪进程树退出码。是否加 `CTRL_CLOSE_EVENT` 处理器待真机结果后由 owner 决定。
- 状态更新（2026-11-25，PR #69）：状态仍为待测，runner 上没有取得证据。GitHub 托管 Windows runner（Windows Server、管理员账户，作业运行在该账户的交互式会话里，进程链在 `services.exe` 之下、标准句柄是管道、没有控制台窗口；不是 Windows 11 真机），运行 https://github.com/Hyprial/mobe/actions/runs/45601792986（提交 f7dc519b2b），工作流 `.github/workflows/windows-followup.yml`：runner 的三个标准句柄都不是控制台。在预先建好的隔离目录上以 `gui --no-open --json --port 0 --stdin-stop` 启动（源码安装，经管道和经 ConPTY 各一次），两次都在启动阶段返回 `GUI_HOME_UNSAFE`、退出码 1，没有运行到 stdin 监听。哪些目录会被这项检查拒绝，见下一条更新。真实终端宿主下的行为仍需真机矩阵。
- 状态更新（2026-11-26，PR #69）：状态改为“已复现，未修复”。以下都在 GitHub 托管 Windows runner 上测得（`windows-latest` 是 Windows Server 2025 x64，`windows-11-arm` 是 Windows 11 Enterprise ARM64、在仿真下运行 x64 wheel；都不是 Windows 11 真机）。
  - 复现：wheel 安装后，以 `mobe gui --no-open --json --port 0 --stdin-stop` 在 ConPTY 里启动，再关闭 ConPTY。根进程 `mobe.exe`（console-script 启动器）在 0.047–0.062 秒内以退出码 `0xC000013A`（3221225786，进程被控制台关闭事件结束）退出；其下的 python 进程，包括 GUI 宿主，全部同样以 `0xC000013A` 退出，没有一个以 0 退出，清理没有运行。运行 https://github.com/Hyprial/mobe/actions/runs/45624289669 只有 x64 跑到关闭这一步（0.062 秒，`0xC000013A`；ARM 那个作业在启动阶段因 `DAEMON_START_FAILED` 退出，没有运行到关闭）；运行 https://github.com/Hyprial/mobe/actions/runs/45625537163 的 x64 与 ARM 都跑到关闭这一步，结果相同（均为 0.047 秒，`0xC000013A`）。同样启动、只关闭管道 stdin 时，根进程在 0.31–0.45 秒内以 0 退出。两种关闭方式之后都剩 2 个 `python.exe`：一个是 daemon（`--stdin-stop` 只结束 GUI，不停 daemon），另一个的身份未查明。本 PR 加的 `GetConsoleMode` 复查不处理这个事件，本 PR 不修复 KP-136。
  - 修复尝试（另一个分支，未并入本 PR）：stdin 是控制台时注册一个只处理 `CTRL_CLOSE_EVENT` 的处理函数，走与 stdin 读到 EOF 相同的停止路径，并让 GUI 宿主子进程不再共用控制台。两次 runner 运行（https://github.com/Hyprial/mobe/actions/runs/45638227710 只有 x64 跑到关闭这一步；https://github.com/Hyprial/mobe/actions/runs/45640875858 x64 与 ARM 都跑到）结果相同：GUI 宿主进程树在关闭后 0.1–0.2 秒内被正常清理收掉，有一个 python 进程在 0.34–0.42 秒时以 0 退出，但根进程 `mobe.exe` 和另一个 python 仍以 `0xC000013A` 退出（x64 0.391 秒，ARM 0.343 秒）。日志没有记录父进程和命令行，哪个 python 是运行命令的解释器、哪个是 venv 的跳板没有区分；“以 0 退出的是解释器”是推断。绕开启动器直接用解释器启动的对照未测。修复不在 #69 里做，另行单独处理。
  - 私有目录检查：用 pwsh `New-Item` 建的 GUI home，放在 `RUNNER_TEMP` 下被拒（`GUI_HOME_UNSAFE`，上一条的运行 45601792986），放在用户目录 `%USERPROFILE%` 下通过（上面两次复现运行）。由 pytest 新建的目录在两个位置都被私有目录检查拒绝（见 KP-135 的 2026-11-26 更新）。运行 https://github.com/Hyprial/mobe/actions/runs/45645487342 读取了 Python 在两个位置新建的目录的安全描述符：属主都是 `BUILTIN\Administrators`，只有 SYSTEM、Administrators、OWNER RIGHTS 三条访问项，两个位置逐项相同。这一项的原因已查明，写在 KP-123 的 2026-11-26 更新里。
  - 未测（没有真机）：Windows Terminal、mintty（Git Bash）、可见 conhost 窗口点关闭、标准用户账户。
- 依据：PR #3106 第二轮真机验收评论（2026-11-24）第 2 项；KP-080 的 2026-11-21 状态更新；跟进 WIP PR `fix/windows-followup-pi-and-dev-build`。
- 负责人：GUI 启动维护者；Windows 可移植性线。

## KP-137 Windows 上 MCP channel 父进程监视用 `os.kill(pid, 0)` 查 owner，实际发出 Ctrl+C

- 决定：已修复（v0.5.5.5，#89）
- 核实依据：`3c47b3e7bb`（PR #89）将 `src/mobe/core/edge/api/mcp/channel/loops.py:332` 的 `signal_process` 默认值改为 `None` 以默认走 `mobe.kernel.probe_process`，不再对 Windows 发 `os.kill(pid, 0)`（`CTRL_C_EVENT`），已含于 `v0.5.5.5`。当前代码保持该修复（Windows 真机验证记录仍缺失）。

- 现象：修复前（`5201456950`）：`src/mobe/core/edge/api/mcp/channel/loops.py:322 @ 5201456950` 的 `signal_process` 默认值是 `os.kill`，经 `src/mobe/core/edge/api/mcp/channel/ownership.py:310` 以 `signal_process(pid, 0)` 查 owner 进程是否存活；生产路径 `src/mobe/core/edge/api/mcp/channel/session.py:203-208` 调用时同样不传这个参数，走的就是默认值。POSIX 上信号 0 只做存在性检查；Windows 上 Python 把 0 当作 `signal.CTRL_C_EVENT`，这次调用向目标发出控制台 Ctrl+C，而不是探测存活。同一函数在 `signal_process is None` 时已有走 `mobe.kernel` 的 `probe_process` 的分支，只是默认值没有用它。
- 影响：只有 Windows。产品的 owner 存活判定本身仍然成立（调用正常返回，目标进程继续存活），但这次调用不是无害的存在性检查，而是向控制台发 Ctrl+C。信号 0 在 Windows 上的行为在 GitHub 托管 Windows runner 上实测过（https://github.com/Hyprial/mobe/actions/runs/45651791091，x64 与 ARM64 结果一致）：目标不在新进程组里时，与它共用控制台的其他进程收到 `CTRL_C_EVENT`，没有装处理函数的进程被结束；目标在新进程组里启动、或有独立控制台时，其他进程不受影响。被监视的是启动 daemon 的 owner 进程，产品里实际会影响哪些进程取决于 daemon 与 owner 的控制台与进程组布局，这一点没有在产品路径上实测。测试里这条路径的默认参数在模块加载时已绑定原始 `os.kill`，运行期替换 `os.kill` 的拦截桩拦不到它，标 xfail 也照样会发 Ctrl+C，所以它是 Windows 全量测试的前置修复。
- 规避：无。
- 原决定：先修，不用 xfail，修复：`signal_process` 默认值改为 `None`，走 `probe_process`，不加平台分支；在 `tests/daemon/channels/mcp/lifecycle/supersession/handoff/test_handoff.py` 追加一条修复前失败、修复后通过的测试，证明默认路径不再调用 `os.kill`。合入时以 Linux 验收为准；Windows 上的验收（该文件全部用例出结果、没有归因于它的 worker 自行退出或挂起）要等这个测试文件进入 Windows 的 CI 运行后补做。修完把本条状态改为“已修复（GitHub 托管 Windows runner 验证；真机未测）”，并如实写未测范围。
- 状态：已合入（PR #89，合并提交 `3c47b3e7bb`）。Linux 测试机上新增的用例先失败后通过，`test_handoff.py` 25 条全部通过；Windows 上没有运行过这条用例，也没有在产品路径上验证过修复的效果（信号 0 的行为只在 runner 上用自建的进程布局单独实测过，见上文影响段）；Windows 11 真机未测。
- 依据：2026-11-26 Windows 测试分诊时读代码核对上述行号。
- 负责人：Windows 可移植性线。

## KP-138 Windows 命名管道服务端 `accept` 与 `close` 并发时访问违例，pytest worker 崩溃

- 决定：已修复（v0.5.5.5，#87）
- 核实依据：`1030b8da1b`（PR #87）重写 `src/mobe/kernel/impl/manysys/ipc/windows_pipe.py` 中 `PipeListener.accept`（`:426`）与 `close`（`:532`）的并发同步与 overlapped 句柄释放，已含于 `v0.5.5.5`。当前代码保持该修复（Windows 全量分片与真机验收仍未完整执行）。

- 现象：修复前（`5201456950`）：GitHub 托管 Windows runner 全量试跑 https://github.com/Hyprial/mobe/actions/runs/45627738457（`windows-latest`，Windows Server 2025 x64，管理员账户；不是 Windows 11 真机）中，分片 2 与分片 3 的日志都记录了 `Windows fatal exception: access violation`（`0xC0000005` / 3221225477），崩溃栈在 `src/mobe/kernel/impl/manysys/ipc/windows_pipe.py:331 @ 5201456950` 的 `accept`（`GetOverlappedResult`），主线程同时在测试 teardown 里调用服务端的 `close()`。`accept` 在 `:331` 用 `self.handle`、`self.operation` 等待，`close()`（`:346-358`）不加锁地取消、关闭 `hEvent` 并把两者置空。崩溃是实测；它由这一竞态造成是读码推断，未实测。
- 影响：只有 Windows。崩溃的是整个 xdist worker 进程，不只是一条用例；上述运行的分片 2、3 因崩溃与挂起没有产出结果文件，其中测试在 Windows 上的真实状态未知。产品里并发关闭服务端时同样可能崩溃（推断，未实测）。
- 规避：无。
- 原决定：先修，不用 xfail，修复：`accept` 与 `close` 用同一把锁保护 `operation`/`handle`，`close` 取消后等 `accept` 退出 overlapped 等待，再释放 `hEvent` 与 `handle`；在 `tests/kernel/ipc/local_ipc/test_win32_pipe.py` 追加伪造 overlapped 加 `threading.Event` 栅栏的确定性测试，修复前失败。合入时以 Linux 上的栅栏测试为准；Windows 上原生 worker 崩溃数为 0 的验收要等 Windows 上的全量测试进入 CI 后补做。修完更新本条状态，并如实写未测范围。
- 状态：已合入（PR #87，合并提交 `1030b8da1b`）。GitHub 托管 Windows runner 上（https://github.com/Hyprial/mobe/actions/runs/45811284348 的 w1-x64 作业，windows-latest）这个测试文件 11 条全部通过，其中 4 条用真实的命名管道；崩溃由这一竞态造成是读码推断，没有单独复现；Windows 上全量分片的原生崩溃数是否归零没有验证（Windows 上的全量测试还没有 CI 运行）；Windows 11 真机未测。
- 依据：上述 runner 运行的分片 2、3 原始日志；读代码核对上述行号。
- 负责人：Windows 可移植性线。

## KP-139 device transport 存储与 tailnet `Slot` 在 Windows 上用 POSIX 模式位判定私有性

- 决定：已修复（v0.5.5.5，#93）
- 核实依据：`583218e7b4`（提交 `289fcc2996`）移除 `transport_storage.py` 与 `slot.py` 的 POSIX `st_uid` / `S_IMODE` 直接比较并改走内核私有性辅助。当前代码 `src/mobe/core/domain/cells/kinds/user/device/transport_storage.py:72-86,105-133` 与现路径 `src/mobe/core/edge/services/tailnet/credentials/runtime/slot.py:100-108` 均统一使用 `secure_private_directory` 与 `private_metadata_violation`，首次稳定版本 `v0.5.5.5`。

- 现象：Windows 上模式位不代表访问控制，GitHub 托管 Windows runner 上实测目录恒报 `0o777`、文件恒报 `0o666`。下列产品代码拿模式位（以及 `st_uid`）做私有性判定：
  1. `src/mobe/core/domain/cells/kinds/user/device/transport_storage.py:84-85`：`_secure_directory` 对末级目录比较 `S_IMODE != 0o700`；`:120-127`：`_complete_paths_present` 比较 `st_uid` 与 `S_IMODE != mode`。
  2. `src/mobe/core/domain/cells/kinds/user/device/tailnet/runtime/slot.py:61-65`：`_file_safe` 比较 `st_uid != current_uid()` 与 `S_IMODE != mode`；它在读写文件、写后自检、`_existing_target` 以及 `locked()` 前后对 `operation.lock` 的检查中被调用。同文件 `:35` 的 `_directory_safe` 已经用 `private_metadata_violation`。
- 影响：只有 Windows，两种账户下拦路点不同。标准账户下实测 transport 104 条、tailnet 73 条失败，原因是模式位比较，这是本条要修的对象。管理员账户（提升令牌，即托管 runner 的实际账户）下，全量试跑 https://github.com/Hyprial/mobe/actions/runs/45627738457 分片 1、4 的 163 条 `transport storage directory is unsafe` 全部止于 `transport_storage.py:70` 的描述符检查 `unsafe-acl`（`src/mobe/kernel/impl/manysys/fs/private_access.py:334`，被拒的是测试建的继承目录），没有走到 `:84` 的模式位比较；54 条 `TAILNET_STORAGE_UNSAFE` 全部落在经 `Slot` 存储的两个测试文件里（`tests/identity/devices/tailnet/runtime/test_journal.py` 23 条、`tests/identity/devices/tailnet/authority/test_receipt.py` 31 条），拦路点是锁文件描述符（见 KP-140）。这一点取自管理员账户下的分诊实测，该运行的结果文件里只有这一个错误码、看不到原因（`public_gate` 换掉了底层异常链，`src/mobe/core/domain/cells/kinds/user/device/tailnet/runtime/schema.py:26-38`）。修完之后 Windows 上转绿多少条未实测；在托管 runner 上，本条单独修完转绿的条数可能是 0，要等测试夹具的私有目录加固与 KP-140 也修完才显出效果。
- 规避：无。
- 原决定：先修，不用 xfail，修复：无条件调用 `mobe.kernel` 公共面，不写平台分支：删除 `transport_storage.py:84-85`（前一行 `secure_private_directory(create=True)` 默认 `mode=0o700`，返回前已用同一模式做过 `private_metadata_violation`，POSIX 上这是不可达的重复检查；调用方本来就把 `PrivateAccessUnsupported` 包装成同一个公开错误）；`_complete_paths_present` 把 `st_uid` 加模式位比较换成 `private_metadata_violation(path, metadata, mode=mode)`，符号链接、类型与 `st_nlink` 判断保留；`slot._file_safe` 增加 `path` 参数，保留 `S_ISREG` 与 `st_nlink == 1`，以 `private_metadata_violation` 替换 `st_uid` 加模式位比较。公开错误码与消息不变，POSIX 语义不变（属主加精确模式位，`private_access.py:173-178`），Windows 可移植性门禁基线不新增条目。现有用例里 `chmod(0o644)`/`chmod(0o755)` 仍须被拒（如 `tests/identity/devices/tailnet/runtime/test_slot.py:64-66`），作为回归保护。修完后更新本条状态，并如实写 Windows 上实测转绿的条数或未测范围。
- 依据：上述 runner 运行分片 1、4 的结果文件；GitHub 托管 Windows runner 上标准账户与管理员账户的私有目录分诊实测（https://github.com/Hyprial/mobe/actions/runs/45651791091、https://github.com/Hyprial/mobe/actions/runs/45658042708）；读代码核对上述行号。
- 负责人：Windows 可移植性线。

## KP-140 管理员账户下 tailnet `Slot` 的 `operation.lock` 建好后没有加固，私有性检查必然失败

- 决定：已修复（v0.5.5.5，#106）
- 核实依据：PR #106（`b3e18260b7`，提交 `ecaf96b0fe`）在 `Slot.locked()` 取得锁后、首次 `_file_safe` 前加固 `operation.lock`。现路径 `src/mobe/core/edge/services/tailnet/credentials/runtime/slot.py:3-36,181-189` 保持该修复，首次稳定版本 `v0.5.5.5`。

- 现象：`src/mobe/core/domain/cells/kinds/user/device/tailnet/runtime/slot.py:117-127` 的 `locked()` 里，`operation.lock` 由 `filelock` 以 `mode=0o600` 新建，Windows 上得到受保护的描述符，只有 SYSTEM、Administrators、OWNER RIGHTS 三条访问项。提升令牌下新建对象的默认属主是 `BUILTIN\Administrators`，`OWNER RIGHTS` 不算当前用户可读，随后的 `_file_safe(path.lstat(), 0o600)` 必然失败。GitHub 托管 Windows runner 上实测：管理员账户下 `Slot` 的 `locked()`、`write()`、`read()` 全部报 `TAILNET_STORAGE_UNSAFE`，原因正是锁文件描述符；标准账户下描述符检查通过，失败在模式位比较（即 KP-139）。
- 影响：只有 Windows 管理员账户（提升令牌），包括 GitHub 托管 runner。全量试跑 https://github.com/Hyprial/mobe/actions/runs/45627738457 分片 1、4 的 54 条 `TAILNET_STORAGE_UNSAFE` 的拦路点即此（归因见 KP-139）。
- 规避：无。
- 原决定：先修，不用 xfail，修复：`locked()` 在 `lock.acquire()` 成功之后、第一次 `_file_safe` 之前，对锁文件调一次 `harden_private_path(path, mode=0o600)`。此刻本进程持有该锁，加固自家锁文件的访问控制表不改变互斥语义；`src/mobe/core/edge/adapters/provider/provider_key_management/storage/local.py:292-299` 对 `.cas.lock` 已是同样做法。这是修正访问控制表，不放宽检查，`_file_safe` 原样保留。它是这几条里唯一要改产品“建完再加固”行为的一处，所以单列；若 owner 认为应归入 KP-123，可整体挪走，不影响 KP-139。修完后更新本条状态，并如实写未测范围。
- 依据：GitHub 托管 Windows runner 上管理员账户与标准账户的私有目录分诊实测（https://github.com/Hyprial/mobe/actions/runs/45651791091、https://github.com/Hyprial/mobe/actions/runs/45658042708）；读代码核对上述行号。
- 负责人：Windows 可移植性线。

## KP-141 Pi workspace 信任根只看 `st_mode & 0o077`，不查属主，Windows 上这项判定没有意义

- 决定：已修复（v0.5.5.5，#105）
- 核实依据：PR #105（`d1209dda8b`，提交 `e02976eeb3` 等）将 `src/mobe/core/edge/adapters/harness/pi/loader.py:441` 改为调用 `mobe.kernel.private_tree_violation(root, metadata)`，不再用 `st_mode & 0o077` 判定信任根私有性，首次稳定版本 `v0.5.5.5`。

- 现象：`src/mobe/core/edge/adapters/harness/pi/loader.py:394` 以 `root.stat().st_mode & 0o077` 判定 workspace 信任根是否私有：只看组与其他用户位，不看属主；Windows 上 `stat` 的模式位不代表访问控制，这项判定没有意义：该式恒为非零（目录模式位为 `0o777`），workspace 范围的信任根会被拒绝（读码推断，未在 GitHub 托管 Windows runner 上实测）。KP-134 的 2026-11-25 更新已记下这处同类问题。
- 影响：POSIX 上属主不是当前用户的目录也可能被当作私有信任根。Windows 上的具体后果是推断，未在全量试跑里分出这一类：`tests/daemon/harnesses/pi/configuration/launch_trust/test_pi_workspace_trust.py:89` 用 `chmod(0o755)` 构造的拒绝用例与接受私有 workspace 的用例不能按预期区分。
- 规避：无。
- 原决定：先修，不用 xfail，修复：无条件改为 `private_tree_violation(root, metadata) is not None`（`mobe.kernel` 已导出，`src/mobe/kernel/__init__.py:84`）。POSIX 上它正是“属主为当前 uid 且 `S_IMODE & 0o077 == 0`”，模式位语义与原式逐位相同；Windows 上走同一套安全描述符判定。不用 `private_metadata_violation(..., mode=S_IMODE & 0o700)`：那是相等比较，会多拒带 setgid 或 sticky 位的目录（如 `0o2700`）。POSIX 上唯一的变化是新增属主检查（变严），owner 已于 2026-11-26 批准。Windows 可移植性门禁基线不新增条目。修完后更新本条状态，并如实写未测范围。
- 依据：2026-11-26 Windows 测试分诊时读代码核对上述行号；KP-134 的 2026-11-25 更新。
- 负责人：Windows 可移植性线。

## KP-142 Windows 上含 CRLF 的 agent 配置读取长度错误

- 决定（2026-12-16）为已修复，托管 Windows 定向回归通过，Windows 真机未测。
- 现象与影响见 `src/mobe/core/runtime/agent/home/config.py:788,810–814`。只读描述符以文本方式打开时，含 CRLF 的文件会在读取时折叠换行，字节数校验把静态文件判作 `changed while being read`。原有身份、大小和时间戳漂移检查继续生效。
- 修复前的托管 Windows 运行 `49702659510` 在 `34e219545e` 的 `test_freeze_manifest_preserves_config_bytes` 中 LF 通过、CRLF 在第 814 行失败。修复后的托管运行 `49704977074` 在 `952467508a` 以同一对输入校验原始长度和 SHA-256，均通过。该次选择还剩四个权限断言失败。使用平台相应的私有性判据后，托管运行 `49707568548` 覆盖的本文件 25 项均通过。
- 修复为 `beaf6b2aa5`，在可用时加二进制打开标志。旧版本可暂用 LF 文件。此前的 15 条报告是否全部同源仍为 UNKNOWN。
- 现象：`src/mobe/core/runtime/agent/home/config.py:787-815` 的 `_read_regular_file` 报 `config item … changed while being read`。GitHub 托管 Windows runner 全量试跑 https://github.com/Hyprial/mobe/actions/runs/45627738457（管理员账户）分片 1、4 实测 15 条，全在 `tests/identity/agents/configuration/test_agent_config_loading.py`，全部停在 `:814` 的 `len(body) != after.st_size` 或 `st_mtime_ns` 比较（前一道 `:794-798` 的 inode 比较通过）；标准账户下另见 8 条（`test_pi_provider_credentials`、`test_pi_sdk_required`）。
- 原决定：待探测：先探测再修；探测确认后再修，不用 xfail。首个提交在 `test_agent_config_loading.py` 加一条用例：写入含 `\r\n` 的源文件后断言读回字节与 `lstat().st_size` 相等（Linux 上本来相等），在 GitHub 托管 Windows runner 上实测先失败。假设成立则把标志改为 `flags |= getattr(os, "O_BINARY", 0)`（与同一行的 `O_NOFOLLOW` 同形，非平台分支；POSIX 上 `getattr` 返回 0，行为不变），修完把本条状态改为“已修复（GitHub 托管 Windows runner 验证；真机未测）”；假设不成立则把实测到的比较项写进本条，关闭本条并退回分诊。
- 依据：上述 runner 运行分片 1、4 的结果文件；标准账户下的分诊实测（https://github.com/Hyprial/mobe/actions/runs/45651791091、https://github.com/Hyprial/mobe/actions/runs/45658042708）；读代码核对上述行号。
- 负责人：Windows 可移植性线。
**OrgFS 精简实现的已知限制（2026-11-25 起）**

下面 KP-143 至 KP-158 是 OrgFS 改为“只保存当前状态”的精简实现之后仍然存在、并且决定暂不修的问题。术语：**空间**是一个 OrgFS 文件空间；**节点门**是每个节点在与对端交换某空间的数据之前做的检查（对端在线，且对端节点所属的用户是该空间的当前成员）；**准入**是接收方在应用一个远端更新之前，比较应用前后的结果状态、拒绝违反规则的更新；**blob** 是二进制文件内容。设计见 `docs/design/orgfs-minimal-design-2026-11-25.md`，迁移见 `docs/guides/migration-orgfs-minimal.md`。

## KP-143 OrgFS 的节点名与作者是自报的，签名今天不强制

- 决定：接受（owner 2026-11-25）；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/membership/contract.py:98-101` 的 `UnavailableRecordVerifier` 与 `membership/snapshot/__init__.py:105` 仍恒返回 `"unavailable"`，`membership/admission.py:116-117` 默认不强制签名校验，节点名与作者仍自报。

- 现象：传输层不提供已认证的对端身份。节点门、准入与写进文档和目录行的作者字段，用的都是对端自己报出的节点名与用户名。仓库里有签名原语，记录格式也预留了签名字段，但生产上注入的校验实现恒返回“不可用”，没有任何记录被要求带有效签名。
- 影响：这些检查防的是如实报告身份的节点，不防伪造身份的节点。一个仍是成员的节点可以把写入署成另一个成员的名字。旧实现同样如此，不是回归。
- 规避：不要把 OrgFS 的作者字段当作身份证明或审批证据；需要可验证的审批时用显式的 PAC 审批节点。
- 原决定：接受（owner 2026-11-25）。签名强制等用户密钥签发上线后另行接入，不需要改磁盘格式与同步协议。
- 依据：设计 §0.1–§0.3、§3.1、§3.8。
- 负责人：OrgFS 维护者。

## KP-144 只读成员与被降级成员的写入只在写入节点本地与第一跳节点门被拒

- 决定：接受（owner 2026-11-25）；核实 2026-12-14
- 核实依据：OrgFS 节点门与远端准入仍不按内容作者跨跳复核读写模式，仅在写入本地（`src/mobe/core/edge/adapters/storage/replicated_spaces/membership/policy.py:443`）与第一跳拦阻。`tests/daemon/orgfs/contracts/multinode/test_remote_admission.py:76` 仍为既有 XFAIL。

- 现象：只读成员与非成员的写入，在写入节点本地被拒，并在第一跳的节点门被拒；节点门只看对端节点所属的用户是否是成员，不看读写模式。接收节点不依据内容里的作者再查当前成员资格与模式。因此：被降为只读的成员，在它的节点得知降级之前写的内容会被接受；某个写入一旦被任何一个成员节点合并，之后随该节点转发，不再被拦。被移除的成员在分区期间的新写入会被节点门拒绝。
- 影响：读写模式不是跨节点强制执行的边界。旧实现同样接受降级之前的写入，不是回归。
- 规避：需要硬隔离的内容放进只有可信成员的空间。降级或移除成员后，检查该成员在变化前后写入的内容。
- 原决定：接受（owner 2026-11-25：成员资格的变化在各节点得知之后才生效）。
- 依据：设计 §3.1、§3.5；旧实现上的同场景对照测试。
- 负责人：OrgFS 维护者。
- 2026-12-13 复核。#823 和 #830 的 pytest (4) 报告均将 `test_writes_of_a_member_demoted_while_apart_do_not_change_the_owner[state]` 列为既有 XFAIL。原决定不变。

## KP-145 blob 拉取请求带自报的请求方，只能拦住未改动的软件

- 决定：接受；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/sync/blobs.py:106-109,224` 仍读取请求方自报的 `requester.author` 调用 `requester_allowed`，无传输层对端认证，仅能拦住未改动软件。

- 现象：二进制内容按内容摘要拉取。请求帧带请求方的节点名与作者，应答方拒绝作者不是该空间当前成员的请求。节点名与作者是请求方自己填的，应答方无法核实。
- 影响：未改动的软件在被移出空间后取不到二进制内容（真实三节点实测）。改动过的客户端如果仍能连到持有该内容的节点、又知道摘要，可以冒用成员的作者取到内容（推断，未实测）。
- 规避：把成员移出组织，使其设备离开组织网络；不属于任何组织的空间没有这一层。
- 原决定：接受，与 KP-143 同一限制。
- 依据：设计 §9.2“真实节点第三、四轮之后的裁定”；`contract/wire/orgfs-sync.md`。
- 负责人：OrgFS 维护者。

## KP-146 并发写同一受保护记录时，在合并中输掉的伪造更新被接受

- 决定：不改；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/membership/admission.py:142-162` 仍先在 `staged` 副本应用更新再比较 `before`/`after` 物化状态，CRDT 合并中输掉的伪造更新因结果状态不变仍被接受。

- 现象：准入比较的是合并之后的结果状态。两个写者并发修改同一条受保护记录（例如设备记录）时，如果伪造的一方在 CRDT 合并中输掉、结果状态不变，这次更新被接受、不计入 `rejected_updates`。输掉的那部分结构留在目录文档里，不改变任何可见的行。
- 影响：可见数据不受影响；目录文档里多留一点不可见的结构。
- 规避：无需处理。
- 原决定：不改。
- 依据：设计 §9.2“准入规则的补充”末段。
- 负责人：OrgFS 维护者。

## KP-147 递归列目录不分页

- 决定：不修；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/document/operations/content.py:105-130` 的 `listdir(..., recursive=True)` 仍无分页参数，一次性扫描并返回整棵目录树。

- 现象：一次递归列出整个空间的目录树没有分页。实测根目录递归列出 25 100 项约 174 ms，耗时与返回项数成正比。
- 影响：极大的空间里，一次递归列出的结果与耗时随空间大小线性增长。CLI 的 `org fs ls` 只列一层，不受影响。
- 规避：按层列出。
- 原决定：不修（测量后决定不加分页）。
- 依据：写入成本调查中的只读测量（计划 §9 写入成本一行）。
- 负责人：OrgFS 维护者。

## KP-148 统计“正文未到”的文档时周期性扫描整张节点表

- 决定：暂不改；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/document/coordinator/remote.py:420-431` 的 `_pending_content_locked` 每次核对一批未验文档（`SYNC_CONTENT_DOCUMENT_LIMIT=128`）后仍全表遍历 `space.nodes.values()` 统计待到正文。

- 现象：OrgFS 维护“本地还没拿到正文的文本文档”的集合（`org fs space status` 的 `content_pending` 由它得出）时，每核对 128 篇文档扫描一次整张节点表。2.5 万篇文档的空间合计约 0.8 秒。
- 影响：核对一个大空间的积压时有一段与空间大小成正比的额外 CPU 开销。
- 规避：无需处理。
- 原决定：暂不改，空间规模明显更大时再看。
- 依据：同 KP-147 的测量。
- 负责人：OrgFS 维护者。

## KP-149 带 `--base-version` 的写入在同一行冲突时后写者胜，不报错

- 决定：待负责人决定；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/document/operations/content.py:66-89,155-171,253-257` 的 `_merge_lines` 仍按行三方合并，同一行冲突时取后写者且不报 `stale-write`。

- 现象：`org fs write --base-version <版本>`（以某个旧版本为基准做三方合并的写入）按行合并：两边在基准上修改了不同的行时都保留；修改了同一行时取后写者的这一行，先写者对这一行的修改被丢弃，不报错。同一行里两处互不重叠的字符修改也算冲突。
- 影响：并发编辑同一行时，一方的修改会无声地消失。
- 规避：不能接受丢失修改的场合用 `--expect-version`（版本不符时返回 `stale-write`，调用方重读后再写）。
- 原决定：待负责人决定是否改为对重叠行返回 `stale-write`。
- 依据：设计 §9.2“真实节点第二轮之后的裁定”第 2 行；真实多节点验证中发现的旧算法文本损坏已改为按行合并。
- 负责人：OrgFS 维护者。

## KP-150 很旧的 `--base-version` 不再能合并，返回 `stale-write`

- 决定：接受；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/document/coordinator/registry.py:77-78` 仍限定进程内基准缓存为 `BASE_TEXT_ENTRIES = 256` 与 `BASE_TEXT_BYTES = 16 MiB`。`document/coordinator/tree_ops.py:275-283` 未命中且非当前版本时仍抛 `stale-write`。

- 现象：OrgFS 不再保存历史，三方合并所需的基准正文只来自一个进程内缓存：保存本进程交给过调用方的正文，最多 256 条、合计 16 MiB，最久未用者先淘汰。基准不在缓存里时（被淘汰、daemon 重启之后，或基准版本是在别的节点上读到的）返回 `stale-write`。最后一种情形是从“只缓存本进程交出的正文”推断的，未单独实测。
- 影响：以前很旧的基准版本也能合并，现在不行。
- 规避：收到 `stale-write` 后重读，再基于新版本重写。
- 原决定：接受。
- 依据：设计 §9 表格第 1 行。
- 负责人：OrgFS 维护者。

## KP-151 二进制文件没有人读就不会取回，也没有到达事件；`content_pending` 不计二进制

- 决定：接受；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/composition/state/content.py:239,244-260` 仅在读取或导出时按需拉取二进制并触发 `blob_arrived`。`document/coordinator/remote.py:43,298,319` 的 `content_pending` 仍不计二进制。

- 现象：远端写入的二进制文件按需取回：只有本机有人读取或导出它时才去拉。取回入库之后，为引用它的每个节点发一次 watch 的 `modified` 事件；没有人读就不会取回，因此也没有事件。`org fs space status` 的 `content_pending` 只统计文本文档，不统计二进制文件，所以 `content_pending` 为 0、`synced` 为 `true` 并不表示二进制文件都已在本地。
- 影响：订阅方不能靠 watch 得知远端二进制何时可读；断网前若要保证二进制在本地，需要先读一遍。
- 规避：需要本地副本时显式 `org fs read` 或 `org fs export`。
- 原决定：接受（不做后台补齐）。
- 依据：设计 §9.2“真实节点第二轮之后的裁定”第 3 行；真实多节点验证。
- 负责人：OrgFS 维护者。

## KP-152 删除留下的墓碑随删除次数增长

- 决定：接受；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/document/coordinator/registry.py:115,203,348,364` 与 `document/model.py:409,572` 仍用 `pycrdt.Doc` 默认 GC，删除键仍留下 CRDT 墓碑并随删除次数增长。

- 现象：文档开启垃圾回收，被覆盖与被删除内容的正文在下一次合并后不再占用磁盘，但每个被删除的键仍留下约 15 字节的墓碑；被多次覆盖过的行删除后留下更多（实测覆盖过 20 次的行约 137 字节）。
- 影响：长期频繁删除的空间，状态文件会缓慢增长。
- 规避：无需处理。
- 原决定：接受（量级小）。
- 依据：设计 §6；规模测试。
- 负责人：OrgFS 维护者。

## KP-153 移动操作的时钟是进程内计数

- 决定：不在本次修；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/document/coordinator/commit.py:224-234` 仍以进程内自增计数器 `self._clock += 1` 写入 `space.tree.record_move(..., timestamp=clock)`，无跨重启或跨节点一致时钟。

- 现象：决定并发移动先后的时钟值 `ts` 是进程内的计数，不是跨重启、跨节点一致的时钟。这是旧实现就有的问题，精简实现沿用。
- 影响：并发移动同一节点时，哪一次生效可能与真实时间顺序不一致（推断，未验证）。
- 规避：避免在多个节点上同时移动同一节点。
- 原决定：不在本次修。
- 依据：设计 §9 表格 R10 行。
- 负责人：OrgFS 维护者。

## KP-154 被拒绝的远端更新不会自动对账

- 决定：接受；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/document/coordinator/remote.py:156-160`、`sync/space.py:385-419` 与 `document/coordinator/registry.py:67,216` 仅在 `RejectionMemory` 有界记忆中丢弃被拒更新并计 `rejected_updates` 与日志，无自动对账。

- 现象：准入拒绝的远端更新不应用、不落盘，计入该空间的 `rejected_updates` 并记日志 `orgfs.update.rejected`。同样的内容对端每次同步都会再提供，本节点只在有界的记忆里静默丢弃。被拒绝的内容使该文档在本节点上无法与该对端收敛，没有自动修复。
- 影响：`rejected_updates` 大于 0 的空间可能有文档在不同节点上长期不一致。
- 规避：用 `org fs space status <空间> --json` 查看 `rejected_updates`，按日志里的 `docId`、`peer` 找到来源，在对端修正或永久删除（`org fs rm --permanent`）该文档。
- 原决定：接受（没有逐提交历史的代价）。
- 依据：设计 §3.7。
- 负责人：OrgFS 维护者。

## KP-155 网络可达性门在同名定义超过 8 个时不连边

- 决定：登记，待门的维护者决定；核实 2026-12-14
- 核实依据：`scripts/ci/check_network_reachability.py:482` 仍以 `elif parts[-1] not in ambiguous_names and len(candidates) <= 8:` 截断，同名定义超过 8 个时静默不连边且无告警。

- 现象：`scripts/ci/check_network_reachability.py` 按方法短名把调用连到定义；某个名字的定义超过 8 个时，门不为它连边。类层次里重复的方法名（例如 mixin 与子类各定义一次）会让门静默地漏掉经过它的路径，表现只是基线条目变成“陈旧”，不会报新违规。
- 影响：门的覆盖面可能悄悄变窄。OrgFS 切换时出现过一次：两套实现并存让若干名字越过 8，基线中 20 条变为陈旧，合并重复定义后恢复。
- 规避：门报陈旧条目时，先查是否有方法名的定义数刚越过 8，不要直接删条目。
- 原决定：登记，待门的维护者决定是否改为报警。
- 依据：OrgFS 切换时对可达性门的查证（设计 §9.2 末段）。
- 负责人：CI / daemon 网络边界维护者。

## KP-156 `orgfs.checkout` 对未知空间报 `checkout-io`，不说明原因

- 决定：暂不改；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/composition/checkout.py:3-5,121` 仅透传 `ORGFS_LAYOUT_UNSUPPORTED`，`projection/checkout_authority.py:205` 对未知空间等其余失败仍包装为 `checkout-io`（与 `src/mobe/core/edge/api/request_catalog/org/orgfs/write_examples/values.py:234-235` 一致）。

- 现象：checkout 的权威层把所有失败包装成 `checkout-io`。旧格式空间现在单独透传 `ORGFS_LAYOUT_UNSUPPORTED`，但空间不存在等其他查找错误仍报 `checkout-io`，没有能区分原因的错误码。
- 影响：调用方分不清“空间不存在”和真实的读写故障。
- 规避：先 `org fs space list` 确认空间存在。
- 原决定：暂不改（改了会变更已发布的请求例子 `orgfs.checkout:missing-space`），待 OrgFS 负责人决定。
- 依据：公共面收窄时的查证。
- 负责人：OrgFS 维护者。

## KP-157 加入空间时，供给方信任加入者自报的作者

- 决定：待加入与身份负责人决定；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/sync/pull.py:366-368` 仍按请求体自报的 `request.requester_author` 校验成员资格。`tests/daemon/org/test_org_join_identity.py:385-394` 仍保留非严格 XFAIL 标记该缺口。

- 现象：加入（join）一个空间时，供给方根据加入者自己报出的作者判断它是否已被邀请。今天经组织邀请加入时，冒名会被组织成员授权的邀请兑换规则挡住：兑换绑定的是会话所属设备的 owner，而不是 daemon 自报的作者。测试 `tests/daemon/org/test_org_join_identity.py::test_another_identity_declaring_itself_the_invitee_is_refused` 标为非严格 xfail，实际通过（XPASS），原因就在这里。
- 影响：去掉兑换规则的对照实验里，自称为受邀者的另一台机器经 OrgFS 完成了加入。直接经 OrgFS 加入而绕过组织邀请的路径上，这个缺口仍在。
- 规避：成员只经组织邀请加入。
- 原决定：待加入与身份负责人决定：是否拆分该测试，一条钉住兑换规则，另一条以严格 xfail 钉住 OrgFS 的缺口。
- 依据：加入身份测试的对照实验（去掉兑换规则后该测试变为 “DID NOT RAISE”）。
- 负责人：org 加入与身份维护者。
- 2026-12-13 复核。#823 和 #830 的 pytest (3) 报告均将 `test_another_identity_declaring_itself_the_invitee_is_refused` 列为既有 XFAIL。原决定不变。

## KP-158 GUI 回收站列表只显示默认上限内的条目

- 决定：已过时（旧回收站入口已删除，#532）
- 核实依据：#532 删除旧组织工作区和回收站入口，现有文件页仅提供只读列表（`1246bbfe28`）。

- 现象：GUI 读取回收站时不传条数上限，使用 daemon 的默认上限（旧注释写的是 100 条）。
- 影响：条目多的空间里，一部分回收站条目不出现在 GUI 列表中，也就无法从 GUI 恢复。
- 规避：用 CLI `mobe org fs trash list <空间> --limit <N>` 列出，再 `mobe org fs trash restore <空间> <节点>`。
- 原决定：原有行为，登记；是否分页由 GUI 维护者决定。
- 依据：GUI 回收站改接时的查证。
- 负责人：GUI 组织页维护者。

**多节点验证中发现、不属于 OrgFS 改动的问题**

下面 KP-159 至 KP-165 是 OrgFS 精简实现的真实多节点验证中观察到、但原因在 OrgFS 之外的问题。**它们不是这次 OrgFS 改动引入的**，也不随这次改动修复；已报 owner。

## KP-159 一个对端被分区时，重启的节点连不上其他对端

- 决定：待核实
- 核实依据：原问题仅在真实三节点分区试验中观察到且未定位根因。当前 `src/mobe/core/edge/services/forwarding/slots/reconcile.py:5-11` 仍采用单边拨号与周期性 liveness 回退，且 sidecar 已演进至 v8，未见专门修复提交。缺真实三节点分区 owner 后重启成员节点的复测与拨号/槽位日志，需在隔离三节点环境复现并检查 `reconcile_slot_bindings` 与 sidecar 连接日志核实。

- 现象：三节点 A、B、C，A 是 owner。停 C；A 被分区；再启动 C。C 在 60 秒（第二次试验 180 秒）内都连不上 B，读取 B 已有的文件一直失败；A 恢复后约 1 秒 C 就拿到了内容。同时观察到：全员在线时 C 也不主动拨任何对端，B 与 C 之间的连接只靠 B 一侧拨号。
- 影响：owner 不在时，重启的成员节点可能与其余成员失联。
- 规避：重启成员节点时保证 owner 在线。
- 原决定：待查（传输层的对端发现；推断：重启的节点只经 owner 得知其他对端）。
- 依据：真实三节点验证第二轮。
- 负责人：传输与 tailnet 维护者。

## KP-160 侧车停顿约 3 分钟后，转发一直宕到 daemon 重启

- 决定。已修复侧车积压时的重启失败（#1022，unreleased (dev)）。已合入 dev `13ef071bb`，见 [#903 合入后复验](../notes/gui-repair-2026-12-15/post-merge.md#post-1022)。保留原重启次数和退避策略。
- 根因。转发请求超时后，已接收的工作仍占用队列。16 个位置占满时，连续三次状态查询失败会触发重启，但旧进程的关闭请求也被满队列拒绝。旧进程仍持有 `membership.json.lock`，后续两次启动都拿不到锁并报 `MEMBERSHIP_STORE_INVALID`。这个错误也有其他成因，排查时先核实锁的持有者，不要删除成员文件或锁文件。
- 修复。为关闭操作单留一个位置。关停开始后拒绝新工作，重复关闭等待同一个结果。正常情况按顺序处理，关停超时才终止本次托管的子进程，由原执行者收尾。主动终止不会重复计入崩溃次数。
- 复验。2026-12-16，`uv run pytest -q tests/daemon/forwarding/controller/test_forwarding_shutdown.py` 修前 4 例失败，修后 4 例通过。在独立目录冻结真实 v8 侧车 180 秒、积压 16 个请求并触发三次状态探测。修前旧进程仍在，重启两次失败。修后第一次重启成功，可读状态，交接时成员文件摘要一致。未验证原三节点拓扑、发布包升级或真正损坏的成员文件。私信回执问题另计。
- 原核实依据。当前 `src/mobe/core/edge/services/forwarding/supervisor.py:702-737,941-983` 仍保留 `status-unreachable` 计入重启预算、耗尽后停转发至 daemon 重启的逻辑，`sidecar/mobe-tailcat/internal/membership/validation.go` 仍可能报 `MEMBERSHIP_STORE_INVALID`。但原记录未查明冻结约 3 分钟为何导致该存储错误且 sidecar 已升级 v8。需在隔离环境冻结真实 `mobe-tailcat` 约 3 分钟并抓取重启日志与 `membership.json` 状态核实。

- 现象：把一个节点的转发侧车（sidecar）冻结约 3 分钟后，daemon 先报转发应答超时、`forwarding.failed status-unreachable`，随后两次重启侧车都以 `start_failed MEMBERSHIP_STORE_INVALID` 失败，接着报 “sidecar relaunch budget exhausted; forwarding stays down until the daemon restarts”。之后该节点的转发状态为 failed，直到 daemon 重启。冻结不超过 20 秒时没有这个现象。
- 影响：侧车长时间卡住一次之后，节点长期失联。
- 规避：出现后重启 daemon。
- 原决定：待查（侧车内部原因没有查）。
- 依据：真实三节点验证第二轮。
- 负责人：转发侧车维护者。

## KP-161 `org invite` 返回 `USER_DELIVERY_TIMEOUT` 但成员已经加入

- 决定：已过时（邀请改为签发链接，#527）
- 核实依据：#527 把带收件人的邀请改成签发一次性链接，不再等待向指定用户送达（`9234509d2d`）。

- 现象：邀请成员时命令返回 `ok:false`、`USER_DELIVERY_TIMEOUT`，而成员实际上已经加入。
- 影响：调用方会把成功误判为失败，可能重复邀请。
- 规避：收到这个错误后先查成员表再决定是否重试。
- 原决定：待查。
- 依据：真实三节点验证第二轮。
- 负责人：org 成员与用户投递维护者。

## KP-162 本机 IPC 请求超过 8 MiB 时直接断开，不回错误

- 决定：待查；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/api/ipc/server.py:428-448` 的 `_serve_connection` 仍以 `while len(buffer) <= 8 * 1024 * 1024:` 读取，请求超过 8 MiB 后跳出循环直接返回关闭连接，不发送错误响应。

- 现象：发给 daemon 的本机 IPC 请求超过 8 MiB 时，连接被直接关闭，客户端只看到 BrokenPipe，没有错误应答。
- 影响：调用方不知道失败原因，例如用 `org fs write` 写入很大的文本时。
- 规避：大文件用 `org fs import`（二进制，上限 64 MiB，经本地文件路径传递）。
- 原决定：待查。
- 依据：真实三节点验证第二轮。
- 负责人：daemon IPC 维护者。

## KP-163 离开组织的请求在等待 owner 确认时没有日志

- 决定：已过时（离开确认流程已替换，#631）
- 核实依据：#631 将合法离开记录视为确认，#856 统一离场流程。原本等待 owner 确认的阶段已经移除（`1631223b89`）。

- 现象：成员离开组织后，owner 一侧把该请求记为“待确认”（自 2026-10-27 起离开需要 owner 确认才撤销成员资格），处理循环遇到未确认的请求直接跳过，不写任何日志。owner 上看不到任何 `org.leaves.*` 事件，成员资格也不撤销。
- 影响：看起来像是离开请求丢失了；验证者曾误判为 OrgFS 缺陷。
- 规避：owner 确认离开请求。
- 原决定：待 org 负责人决定是否补一条“待确认”日志（需要避免每 30 秒重复打印）。
- 依据：真实三节点验证第二轮与随后的代码查证。
- 负责人：org 维护者。

## KP-164 真实 daemon 上 `org join` 以 `IDENTITY_CONFLICT` 失败

- 决定：已修复（v0.5.5.5，#155）
- 核实依据：#155 修正首次加入对本机尚未持有的 owner cell 的依赖。此次核实仅覆盖原 `IDENTITY_CONFLICT` 路径，OIDC 证明接线另见 KP-212（`2b9cbf4725`）。

- 现象：旧版 `org join` 要求 serving daemon 提供已验证的 OIDC 声明，再查找受邀方本机尚未持有的 owner cell。两道门都能在兑换前触发 `IDENTITY_CONFLICT`。
- 影响：受邀方首次加入受阻。M5 staging 的 E2E-025 已复现该失败。
- 规避：在包含修复的版本上重新签发邀请并执行首次加入。
- 原决定：修复候选改用 serving daemon 的本机设备、受邀 owner 和祖先 OrgFS 校验，再消费本机 token 并向 Tailnet authority 兑换。部分完成后的同票重试仍见 KP-171。
- 依据（2026-12-03）：真实双 `DaemonApplication` 回归在旧版失败、修复后通过。隔离 E2E-025 由两台 daemon 进程和真实 Tailcat sidecar 跑完四个加入步骤。受邀方目录权限为 `rw`、ACL 权限为 `ro`，邀请方副本读回的两把设备公钥与受邀方一致，OrgFS 双向读写通过。
- 待复验：真实 staging 登录后的 E2E-025 与后续 E2E-033。
- 负责人：org 加入与身份维护者。

## KP-165 请求注册表把带数据的已声明错误改写成 `DAEMON_ERROR`

- 决定：dev 既有问题，已报 owner；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/api/request_catalog/registry.py:327-336` 仍将携带不合 schema 数据的已声明错误折叠改写为 `DAEMON_ERROR`（"error data violates its declared schema"）。注：`_folded`（`:82-102`）现已在 daemon 日志记录 `daemon.request.error_folded` 及原始 `code`（仍不记 `data`），但客户端线路应答仍被改写。

- 现象：处理函数抛出的错误码已在方法里声明、但带的数据与声明的 schema 不符（例如数值字段以字符串到达）时，注册表把整个错误改写为 `DAEMON_ERROR`（“error data violates its declared schema”），原始错误码与数据不进日志。
- 影响：调用方看不到真实的失败原因。与 KP-041 是同类现象。
- 规避：查 daemon 日志里处理函数一侧的事件。
- 原决定：dev 上既有的问题，已报 owner，不在 OrgFS 改动里修。
- 依据：真实三节点验证第一轮的最小复现。
- 负责人：daemon 请求契约维护者。

**OrgFS 精简实现：真实多节点验证第三至五轮之后登记的限制**

## KP-166 一次广播丢失后，其余节点在约一分钟内仍可能报 `synced: true`

- 决定：接受；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/composition/vocabulary.py:135` 与 `composition/directory.py:64-78,471` 仍按 `ORGFS_DIRECTORY_SYNC_INTERVAL_SECONDS = 60.0` 加抖动周期对账，`sync/space.py:51` 的 `synced` 仅反映已知对端观测，广播丢失后至下一周期前仍可能报 `synced: true`。

- 现象：`org fs space status` 的 `synced` 依据本节点已经拿到的对端观察。一个节点持有别人没有的更新、而它的广播丢了时，其余节点在下一次与它交换向量之前仍报 `synced: true`。
- 影响：窗口至多约一个定时周期（60 s ± 20%）。之后领先的节点向落后的节点发起拉取，对方反向取回缺的更新。真实三节点实测：重新邀请后约 1 s 触发、约 4 s 内容一致；会话断开 60 s 后恢复用 3–5 s。“会话保持而广播丢失、只靠定时周期补齐”的路径只有进程内测试，没有在真实节点上造出来。
- 规避：需要确认某次写入已到达对端时，在对端读取该文件，不要只看 `synced`。
- 原决定：接受。
- 依据：设计 §4.6 末段；真实三节点验证第五轮。
- 负责人：OrgFS 维护者。

## KP-167 被移出空间的成员只在未改动的软件上收不到新内容；已取到的内容不追回

- 决定：接受；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/sync/pull.py:23-28,366-368` 与 `sync/blobs.py:106-109` 仅在未改动软件上依据自报的 `requester_removed` / `requester_allowed` 拦截新内容，广播未加密且已拉取到本地的数据不追回。

- 现象：成员被移出空间后，它的节点只继续收到成员表（以便得知自己被移除），不再收到目录、正文与二进制内容；读本地没有的内容报 `not-a-member`。这些规则由各节点上未改动的软件执行。移除之前已经取到本地的内容仍然可读。
- 影响：广播不加密，节点名与作者自报。改动过的客户端只要还连在同一网络上，就可能继续收到广播。成员得知移除之前有一个很短的传播窗口（实测约 0.13 s），窗口内它仍可取到移除之前的内容。
- 规避：需要真正切断时，把成员移出组织，使其设备离开组织网络。不属于任何组织的空间没有传输层的切断。
- 原决定：接受，与 KP-143 同一限制。
- 依据：设计 §9.2“真实节点第三、四轮之后的裁定”；真实三节点验证第三至五轮。
- 负责人：OrgFS 维护者。

## KP-168 成员在被移除但尚不知情时做的写入，重新邀请后被接受

- 决定：待负责人决定；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/membership/admission.py:142-162` 仍按合并后结果状态与当前成员表准入（`sync/pull.py:64` 亦明示重邀后接受），成员被移除但尚不知情时本地写入的内容在重邀后仍被接受。

- 现象：成员的节点在分区期间被移出空间，它还不知道，本地写入成功。此后如果它被重新邀请，这些写入按当前成员表通过准入，同步到所有成员，作者是该成员。
- 影响：其他成员会看到一批“移除期间”写下的内容。如果不重新邀请，这些写入一直被拒绝，只留在该成员的节点上。
- 规避：重新邀请之前，请该成员确认本地在移除期间有没有改动。
- 原决定：这是“按结果状态准入”的既定语义，本次不改；是否应当丢弃这类写入，待负责人决定。
- 依据：设计 §9.2“真实节点第三、四轮之后的裁定”；真实三节点验证第四、五轮。
- 负责人：OrgFS 维护者。

## KP-169 删除迁移前的旧空间目录后，只被它引用的二进制内容不回收

- 决定：暂不改；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/adapters/storage/replicated_spaces/storage/blobs.py:344` 仍维护 `orgfs/blob-refs.sqlite3`，仓库内无命令清理手工删除旧格式空间目录后残留的孤立二进制与引用记录。

- 现象：按迁移指南手工删除旧格式的空间目录之后，只被旧空间引用的二进制内容仍留在 `<state>/orgfs/blobs/` 里，`blob-refs.sqlite3` 里也留着已删空间的记录。没有命令可以清理。
- 影响：只占磁盘空间，不影响使用。
- 规避：无。
- 原决定：暂不改。
- 依据：迁移指南 `docs/guides/migration-orgfs-minimal.md` 第 10 节；真实节点上的迁移演练。
- 负责人：OrgFS 维护者。

## KP-170 `org fs member invite` 接受不属于该组织的用户名

- 决定：已修复（v0.5.5.6，#513）
- 核实依据：PR #513（`88fb64e61f`，提交 `5fcf0b5822`，首次版本 `v0.5.5.6`）在 `src/mobe/core/app/application/messaging/orgfs_bridge.py:423-431` 拒绝组织目录空间（含子组织）上的 `orgfs.invite` 并返回 `ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG`（ACL 空间由 `:417-422` 拒绝），`mobe org fs member invite` 不再能向组织空间写入非成员行（非组织个人空间仍保留该原语）。

- 现象：向组织里的一个空间邀请一个不是该组织成员的用户名，命令返回成功，成员表里出现这一行。
- 影响：这个用户没有组织网络里的设备，实际同步不到任何内容；成员表里多一行无效成员。
- 规避：邀请前对照组织的成员名单核对用户名。
- 原决定：是否应当拒绝，待负责人决定。
- 依据：真实三节点验证第五轮的附带观察（一次）。
- 负责人：OrgFS 与 org 成员维护者。

## KP-171 接受邀请在一次性 token 消费之后失败，重试只得到 `INVITE_CONSUMED`

- 决定：接受（owner 2026-11-27：不单独修，随加入方式重做消除）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/org/network/join/__init__.py:33-68,99-115` 支持目录已加入后的续跑（KP-197）。兑换成功到持久化部分结果之间失败，仍有重放被拒的窗口。

- 现象：`org join` 在身份校验通过、一次性 token 已消费之后的某一步失败（例如设备登记失败、持有方在加入后掉线），再用同一链接重试报 `INVITE_CONSUMED`。
- 影响：这次邀请作废，需要邀请方重新发邀请。OrgFS 精简实现里"join 未完成、再接受一次续做"的恢复在身份门开启时因此走不到；已登记但缺常驻同步的空间仍由维护 tick 自行补建。
- 规避：请邀请方重新邀请。
- 原决定：不在现有邀请流程上单独修（负责人 2026-11-27）。加入方式将改为链接即凭证、兑换时绑定公钥，一次性由组织一侧记账，届时这个问题随旧流程一起消失。校验先于读取接受记录的顺序在 OrgFS 精简之前就有。按本机接受记录放行重试的修法（包 F9）实测可重放已消费的邀请，未合入；正确的修法需要把接受记录与 token、身份绑定，并且不在校验之前写记录。
- 依据：真实三节点验证第六轮（R6-1）；包 F9 及其只读复审。
- 负责人：org 成员与身份维护者。

## KP-172 持有方不在线或组织 actor 被占用时，加入组织约 30 秒后报 `DAEMON_ERROR`

- 决定：已修复（v0.5.5.5，#258）
- 核实依据：#258 随 #244 合入，加入等待超时改用已声明的 `ORG_ACTOR_TIMEOUT`。#575 后续调整请求时限，见 KP-045（`481d7f6f9f`）。

- 现象：接受邀请或加入组织时，持有方一直不在线，约 30 秒后线路上返回 `DAEMON_ERROR`（"handler raised an undeclared error code"），不是 `no-holder-online`。同一组织的 actor 被另一条命令占用 20 多秒、而持有方在加入后掉线时也是如此。
- 影响：调用方拿不到准确的失败原因。加入动作在后台继续跑到自己的超时，本机接受记录随后才落到 `partial`。
- 规避：确认持有方在线后用新邀请重试。
- 原决定：修，排在 OrgFS 精简合入之后（负责人 2026-11-27）：让加入类命令在组织 actor 上的等待上限与 join 预算对齐。原因是 join 的重试上限与组织 actor 的调用等待上限同为 30 秒，actor 先超时，而 `ORG_ACTOR_TIMEOUT` 不在这些方法声明的错误码里。修它要改 actor 的等待上限或把这个错误码加进冻结的词表。持有方一直不在线的情形在 OrgFS 精简之前就有；actor 被占用的情形在精简之前返回 `no-holder-online`，加入后的正文等待（最多 5 秒）使它越过了上限。
- 依据：包 F10、F10b 及其只读复审的进程内实测。
- 负责人：org 成员维护者。

## KP-173 加入组织后最初几毫秒，两篇必有文档之外的内容可能还没到

- 决定：接受；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/org/network/binding.py:1-38,52-55` 仍只对 `directory/org.json` 与 `policy/role-grants.json` 两篇必有文档做最多 5 秒的 best-effort 等待，其余成员设备记录等正文异步到达并在 `directory.py:160-165` 以 `contentPending` 标出。

- 现象：OrgFS 的 join 在目录到齐后返回，正文随后送达。组织层只等组织元数据与权限文档两篇；其他成员的设备记录等内容可能晚几毫秒到，加入后立刻映射到的成员设备可能偏少。持有方在加入后恰好掉线时，`org join` 等满 5 秒后仍然成功，权限文档要等持有方回来才补齐，这段时间权限判断会拒绝。
- 影响：短暂；常驻同步与周期刷新会补齐。
- 规避：稍后重试；设备列表里的 `contentPending` 字段标出了尚未到达的行。
- 原决定：接受。这是"目录先到、内容按需"的既定语义。
- 依据：设计 §9.2"真实节点第六轮之后的裁定"；包 F10、F10b 的只读复审。
- 负责人：OrgFS 维护者。

## KP-174 Lark worker 的 ready 观测与 stale 健康状态存在竞态

- 决定：已修复（v0.5.5.5，#113）
- 核实依据：PR #113（`6689590263`，首次版本 `v0.5.5.5`）修改 `src/mobe/core/edge/adapters/platform/lark/worker/process.py:241` 的 `LarkWorkerProcess._run_ready` 在解除 `wait_ready()` 前先消费同批缓冲健康行，当前代码保持该修复（症状相反的 KP-288 另案跟踪）。

- 现象：`test_exit_75_worker_is_restarted_with_supervisor_backoff` 在并发或调度受限环境中偶发在第二个 exit 75 worker 后错误地再次启动 worker，`reconcile()` 返回 `1` 而不是退避窗口内的 `0`。
- 影响：CI 合并门可能间歇失败，且 Lark adapter 的失败计数与退避状态可能被一次尚未完整观测的 `online` 状态清除。
- 规避：无；不跳过、不放宽断言。
- 原决定：已修复。`LarkWorkerProcess._run_ready` 现在先消费同一读取批次中已完整缓冲的健康行，再解除 `wait_ready()`；测试假 worker 将 `online` 与 `health(streamHealth="stale")` 合并为一次原子管道写入。`handler.py` 保持不变，健康 worker 上线后立即清除失败与重试状态的既有契约仍由 `test_quarantine_retries_then_online_clears_all_failure_state` 固定。另有独立的产品语义候选：健康状态驻留一段时间后再执行 `_clear_failures`，该候选需要单独评审，不在本修复中实现。
- 依据：`src/mobe/core/edge/adapters/platform/lark/worker/process.py` 的 ready 与健康流读取顺序；`src/mobe/core/edge/adapters/platform/lark/runtime/effects.py` 的 ready 后观测；本条新增的确定性回归测试与 exit 75 退避测试。
- 负责人：Lark adapter 生命周期维护者 / CI 稳定性线。

## KP-175 服务授权没有在两台真实机器、真实 tailnet 与真实 sidecar 二进制上验证过

- 决定：待测（发版前做一次两机验收）；核实 2026-12-14
- 核实依据：`contract/e2e/33-service-grant.md` 运行于单机本机 `labrelay` 而非两台真实机器与真实 tailnet，且 `docs/evidence/tailnet-v8-acceptance-2026-12-13.md:156` 记录值守 staging `E2E-033` 仍为 `BLOCKED`，两台真实机器、真实 tailnet 与真实 sidecar 二进制的服务授权验收尚未完成。

- 现象：服务授权的全部实测都在单机上：真实 OrgFS 存储、真实 daemon 应用与 supervisor、带名册的 stdio sidecar 夹具、真实加密信封。没有两个 daemon 通过真实网络复制授权文档，也没有真实 `mobe-tailcat` 二进制在入站时按 `keys` 集合放行或拒绝。
- 影响：以下几点只有读代码或读 sidecar 源码的依据：授权文档在两个 daemon 之间的复制与接收副本的作者校验；非 owner 成员在 owner 建的父目录下写自己的子目录；暴露方 sidecar 入站看到的对端公钥等于名册里的 `clientPublicByServer[暴露方 serverPublic]`；升级说明里端口不可用窗口的长度；回退后旧行为恢复、再次升级后授权立即生效。
- 规避：第一次在生产 org 上升级前，先在一个可丢弃的两到三台设备的 org 上按 `docs/guides/migration-service-grants-upgrade.md` 走一遍，并做一次授权、连接、撤销。
- 原决定：待测。发版前做一次两机验收，结果更新到本条。
- 依据：`docs/design/service-grant-2026-11-27.md`「Not verified on two real machines」一节；各迁移说明的「未验证」段。
- 负责人：service grant 线。

## KP-176 `org service unexpose` 排在其它 sidecar 命令后面，前一条不应答时多等约 5–10 秒

- 决定：接受（只是晚成功，不失败）；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/services/forwarding/controller.py:455-465` 仍以单锁 `self._lock` 串行发送 sidecar 命令，`src/mobe/core/domain/cells/service_grants/enforcement/enforcer.py:51-57` 的 unexpose 仍排在先前未应答命令后等待超时。

- 现象：转发层一次只向 sidecar 发一条命令。unexpose 取下端口这一步排在它前面每一条命令后面；前一条迟迟不被应答时，unexpose 等它超时：名册读取约 5 秒，一次端口下发约 10 秒（实测）。前面排着多条不应答的命令时，等待按条累加（读代码推断）。
- 影响：unexpose 晚几秒成功。这一段不受 unexpose 自己的 15 秒上限约束，也不会让它失败。
- 规避：无需操作。sidecar 长期不应答时先看 `mobe daemon status`。
- 原决定：接受。
- 依据：`docs/guides/migration-service-exposure-default-deny.md` 第 5 节「已知限制」。
- 负责人：service grant 线。

## KP-177 被 sidecar 拒绝的准入下发要等下一次准入派生（默认至多 30 秒）才重试

- 决定：接受；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/service_grants/enforcement/enforcer.py:151-154,250,627` 在 sidecar 拒绝准入下发时仅记录 `network.exposure.admission_rejected`，不立即重试，待下次周期派生（默认 `DEFAULT_INTERVAL_SECONDS = 30.0`）再重推。

- 现象：一次 `expose` 准入下发被 sidecar 拒绝，或没等到应答，记 `network.exposure.admission_rejected`；daemon 不立即重试，而是在下一次准入派生时重新下发（实测会重推；30 秒是默认配置值，未实测）。
- 影响：这段时间内端口保持上一版集合：新授权的设备暂时连不上，刚撤销的设备暂时还能连。
- 规避：无需操作。持续出现时按迁移说明第 5 节查 `code`。
- 原决定：接受。
- 依据：`docs/guides/migration-service-exposure-default-deny.md` 第 5 节。
- 负责人：service grant 线。

## KP-178 服务授权到期由每台设备按自己的时钟判断，时钟不一致时到期时刻不一致

- 决定：接受；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/service_grants/queries.py:99-106`、`consumer/maintenance.py:227-240,477` 与 `service.py:286-288` 仍各自将 `expires_at_ms` 与本机时钟比较，跨设备时钟偏差仍使到期判定时刻不一致。

- 现象：授权文档的 `expiresAtMs` 由暴露方、接收方各自与本机时钟比较。暴露方据此收紧端口，接收方据此收回条目与 Key；授权时只检查 `expiresAtMs` 晚于授权人的时钟。
- 影响：两台机器时钟相差多少，到期时刻就相差多少。端口上的放行以暴露方的时钟为准；接收方时钟偏快时会提前收回 Key，偏慢时会多保留一段时间的条目，但端口已经关闭。
- 规避：保持设备时钟同步；需要准确的截止时刻时，到点由授权人撤销。
- 原决定：接受。
- 依据：`contract/service-grants/README.md`「Meaning」。
- 负责人：service grant 线。

## KP-179 登出不从组织目录撤下本设备的加密公钥

- 决定：接受（不属于服务授权这次改动）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/user/onboarding/logout.py:180-231` 的 `remove_logout_artifacts` 仅清除本机登录凭据与设置字段，不删除本机设备加密钥文件，也不从组织目录撤下设备行里的 `encryptionPublicKey`。

- 现象：登出后 daemon 不再给出加密钥，但它没有写目录的权限，刷新被拒绝，目录里原有的设备行（包括 `encryptionKeyId`、`encryptionPublicKey`）原样保留；本机的加密钥文件也不删除。
- 影响：留在目录里的是公钥，不是私钥。授权人仍可以给这台已登出的设备授权并把 Key 封给它的公钥；这台设备登出期间不推导任何授权。
- 规避：不再使用的设备，由授权人撤销给它的授权。
- 原决定：接受，不属于服务授权这次改动。是否在登出时撤下目录行另行决定。
- 依据：`docs/guides/migration-device-encryption-key.md` 第 7 节。
- 负责人：service grant 线。

## KP-180 授权人身份来自 OrgFS「作者等于路径主体」规则，作者没有签名

- 决定：接受（与 `devices` 段同等强度）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/org/org_directory/models.py:399-400,423-424` 仍以路径主体的 OrgFS 作者匹配保护 `directory/service-grants/<owner>/...`，`src/mobe/core/domain/cells/service_grants/models.py` 仍无授权人文档签名字段，属已接受的既有设计边界。

- 现象：`directory/service-grants/<owner>/...` 的创建与更新只在作者为 `user:<owner>` 时被副本接受。规则假定更新报文里的作者是真实的；授权文档与 OrgFS 更新都没有签名。
- 影响：与 `devices` 段同等强度。能以他人身份向 OrgFS 写入的一方，也能伪造他名下的授权。密封的 Key 不受影响：它只封给接收设备的加密公钥，且绑定授权文档的 org、授权 id、授权人、端口与接收方。
- 规避：无。
- 原决定：接受。
- 依据：`docs/design/service-grant-2026-11-27.md`「Trust」；`contract/service-grants/README.md`「Protected section」。
- 负责人：service grant 线。

## KP-181 接收方对某授权人的扫描超限时，看不到他其间的撤销

- 决定：接受（「未知」不等于「没有授权」）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/service_grants/queries.py:49-51` 仍设 256 份、512 KiB、1024 授权人上限，`src/mobe/core/domain/cells/service_grants/consumer/maintenance.py:53-59,150` 仍为 2.0 秒预算且超限时沿用上次结果，`src/mobe/core/domain/cells/service_grants/service.py:768` 仍输出 `limitedGrantors`，超限期间看不到撤销的机制未变。

- 现象：接收方读授权有上限：每个授权人目录 256 份、按列举大小合计 512 KiB；每个 org 1024 个授权人目录、周期性扫描 2 秒预算。某授权人超限时他的授权按「未知」处理，周期性维护保留上一次的结果；整个 org 超限时，该 org 的所有授权人都如此。
- 影响：保留上一次结果意味着其间被撤销的授权在接收方继续推导条目、保留 Key，直到目录回到上限以内。`mobe org service grants` 不列出这个授权人的授权，而是打印 `Not read: … is over a read limit`（`--json` 的 `limitedGrantors`），所以列表与本机仍持有的条目可能不一致。暴露方端口不受影响：它只读本机自己名下的授权，本人超限时按读不到收紧（`step` 为 `grants-limited`）。
- 规避：授权人撤销不用的授权；已撤销或已过期超过 7 天的文档在他下一次授权或撤销时自动删除。
- 原决定：接受。「未知」既不放行也不收回，是有意的取舍。
- 依据：`docs/guides/service-grants-recipient.md` 第 7 节；`contract/service-grants/README.md`「Limits」。
- 负责人：service grant 线。

## KP-182 E2E-015 本机工作流的首个受管节点在接收任务前到期

- 决定：修复中。2026-12-21 在 `2c0c52b31` 复现。任务进了逻辑名称对应的收件队列，worker 按正式 ID 领取。#6 的投递修复按当前注册实体、启动回执和名册确认正式地址，同步核对失败回执与收件过期。原生失败用例按同一启动回执核对唯一回合。macOS 隔离环境执行 E2E-015 本机和跨节点入口均通过，见[复现记录](../notes/pac-recovery-6-2026-12-21/delivery.md)。由 #6 负责人跟进合入和版本。已过期节点的重启另测。
- 以下保留最初核实记录。
- 核实依据：`contract/e2e/run-pac-workflow.py` 与 `contract/e2e/run-pac-workflow-unified.py:169` 的 `isolated-chain` 仍在，git 历史无针对 build 节点 30 秒 `pac:deadline-expired` 的定位或修复提交，缺本次基线 在隔离 macOS home 实跑该脚本的运行结果与 worker turn 投递日志。需在隔离 macOS home 复跑 `run-pac-workflow.py` 并核对 worker 回执与 watchdog 日志。

- 现象：在隔离的 macOS home 运行 `uv run python contract/e2e/run-pac-workflow.py`，首图 `isolated-chain` 的 build 节点在 30 秒时以 `pac:deadline-expired` 失败。worker 回执显示已启动并完成原生 thread/start，未观测到 turn/start。watchdog 随后记录该节点工作消息到期。
- 影响：本机脚本在第一张图退出，后续 routine 断言和串行入口里的跨节点场景无法执行。真实 provider 和其他平台的影响尚待核实。
- 规避：分别运行 `contract/e2e/run-pac-cross-node.py` 与本机末绑定进程验收来核对对应场景。本机首图仍须沿原入口验证。
- 原决定与依据：待查。RD01 `57d0ce0f`、RD02 `538271a9`、RD03 `add6d7e3` 三次在同一节点以相同原因到期。RD03 单独运行跨节点脚本通过，本机直接验收也观察到自有进程退出、借用进程存活。复验记录见 PR #161。
- 跟踪：由 #161 作者保留复现和日志，PAC 与本机消息接收路径的根因待定位。

## KP-183 `test_a_pid_that_cannot_be_signalled_is_reported_left_and_the_others_are_still_stopped` 本机全量偶发一次：`assert len(others) >= 2` 实得 1

- 决定：待核实
- 核实依据：`tests/tooling/release/shell/daemon/test_smoke_cleanup.py:154-179` 的用例及 `assert len(others) >= 2` 断言仍在，历史记录在空闲与高压均未复现且缺 `evidence["steps"]` 与 ledger 现场，根因未明。需下次复现时保存 `evidence["steps"]` 与 `ledger.describe()` 输出以定位缺失的子进程。

- 现象：`tests/tooling/release/shell/daemon/test_smoke_cleanup.py` 的这个用例在 hc-intg 收口的全量里失败一次（分支 `intg/hc-terminal-backend` 的 `9e2423ae6a`，`-n 4`）：`AssertionError: the fake app and the second daemon were not seen`，`assert 1 >= 2`，其中 `1 = len([3172548])`。同一轮里同文件的其余用例通过。
- 影响：只是全量偶发一条红；没有证据表明产品的 smoke 或清理行为有问题（该用例跑的是真实的 `smoke_bundle.py` 与假 app，失败在测试自己的计数断言上）。
- 规避：重跑该用例或该文件。
- 原决定：观察，不改断言，不加等待。原因未知。
- 依据：该文件及其目录与 dev 逐字节相同（`git diff --quiet 4996472318 <分支> -- tests/tooling/release/shell/daemon/`）。之后的运行都没有再出现：同一分支 `a7c536bb9a` 的本机全量一次；公开 CI 在 `a7c536bb9a` 上的全量（4 片）一次；空闲时整文件 8 次（每次 10 passed，约 124 秒）；64 个占满 CPU 的进程下该用例 20 次（每次约 45 秒）。「CPU 负载下第二个子进程来不及被看到」这个猜想因此不成立，没有采用。代码里读到的事实：`smoke_bundle.py` 在 `stop_daemon` 等到第一个 daemon 退出之后才第一次调用 `carriers()`，而测试替身每次调用都先记录再抛错，所以计数只来自这一次枚举；它需要在那一次枚举里看到两个进程。哪两个进程、那次少的是哪一个，没有确定。
- 负责人：CI / 发布维护者。发现于 hc-intg 收口（#112）。下次出现时先保存那次运行的 `evidence["steps"]` 与 ledger 的 `describe()` 输出，再判断。

## KP-184 `test_enforcement_faults.py` 的 unexpose 上界用例偶发失败：`assert daemon.fault_file.exists() is False`

- 决定：已修复（v0.5.5.5，#152）
- 核实依据：`70d5b5d1faa3`（PR #152）在 `tests/daemon/service_grants/enforcement/wiring/test_enforcement_faults.py:555` 发起 `unexpose` 前调用 `daemon.wait_for_fault_consumed()` 等待一次性故障被 sidecar 消费，本次基线 仍保留该等待，首次稳定版为 `v0.5.5.5`。

- 现象：`tests/daemon/service_grants/enforcement/wiring/test_enforcement_faults.py::test_an_unexpose_during_a_maintenance_derivation_stuck_in_one_step_ends_within_a_bound[a-derivation-stuck-on-the-push-of-that-port]` 偶发失败。前面的断言都通过（`taken < bound`、wire 上该端口的最后一条命令是 `unexpose`、它之后没有别的命令、grant 的撤销与保留），只有最后一条失败：`AssertionError: assert True is False`，即测试武装的一次性故障文件 `daemon/fault.json` 在用例结束时还在。失败的那次运行明显更短：用例单独计时 1.5 秒对通过时的 10.9 秒，连同同文件的其余用例 41.7 秒对 51 秒，差的正好是一个 sidecar 响应超时。公开 CI 上失败 1 次。
- 影响：全量偶发一条红，会把无关 PR 的 CI 打红。失败的是测试自己的收尾断言，被测的 unexpose 上界与端口状态在该次运行里都符合预期；读到的失败现场里产品行为也是对的（见依据）。
- 规避：修复前可重跑该用例、该文件或失败的分片。
- 原决定：已在 #152（`70d5b5d1fa`）修复。两个参数化用例都等这次武装的一次性故障被 sidecar 消费，再开始计时和执行 `unexpose`。修复前，候选修法在一个受控实验里验证过：17 个用例原样重复 40 次，这一条失败 9 次；只把这一条用例的等待换成「故障文件已被 sidecar 消费」、其余不变，再重复 40 次，失败 0 次（每次运行的日志都记有替换生效的标记）。这个替换只用测试进程内的插件完成，没有改仓库里的文件。
- 依据：相关目录与 dev 逐字节相同（`tests/daemon/service_grants/enforcement/`、`tests/fixtures/network/fake_forwarding_sidecar.py`、`src/mobe/core/domain/cells/service_grants/`、`src/mobe/core/edge/services/forwarding/`，`git diff --quiet origin/dev <分支> -- <路径>`）。与同文件其余 15 个用例和 `test_two_node_conversation_reads.py` 的 1 个一起运行（共 17 个，单进程）：dev 的 `2b9cbf4725` 上 25 次里失败 4 次，`intg/hc-terminal-backend` 的 `99cfec0310` 上 25 次里失败 3 次，同一分支另 40 次里失败 9 次，每次都是这一条用例、这一条断言。单独运行这一条用例 43 次，失败 1 次。失败现场是这样读到的（在仓库之外用一份加了记录的夹具副本，仓库未改）：测试为 PORT 上的 `expose` 武装一次 `drop` 故障，然后调用 `wait_for_wire("expose")`，意思是等派生卡在对 PORT 的下发上；但启动时的重放和前面的 `network.expose` 已经把 `expose`（和 `membership-status`）写进 wire 记录了，所以这一步立刻返回，什么也没有等。接着测试的 `unexpose` 和派生的下发赛跑：派生先认领 PORT，下发才会发出、被故障丢弃、等满响应超时，用例通过；`unexpose` 先进入 `begin_removal`，派生的 `claim_port(PORT)` 返回 `False`，按设计不再下发一个正在撤销的端口，于是那条被丢弃的下发根本没有发出，没有谁去消费故障文件，PORT 在这次运行里没有被下发过，所以它在这个用例里收到的第一条命令就是 `unexpose`；那次现场里 `unexpose` 用了 5 毫秒就完成，端口与 grant 的状态符合预期，报出的失败只有最后这一条断言。两种顺序下产品行为都符合 enforcer 文件头写明的规则（派生不重开列表之后已开始撤销的端口）。同一参数化的另一个用例（`…on-the-roster-read`）的 `wait_for_wire("membership-status")` 出于同样的原因也等不到任何东西，那一条没有见到失败。同两轮 CI 里另有两个用例各失败过一次，原因都没有查，所在目录同样与 dev 逐字节相同：`tests/daemon/conversations/two_node/test_two_node_conversation_reads.py::test_second_node_reads_first_nodes_conversation_only_after_an_explicit_join`（把时钟拨过 sweep 间隔后 `assert cell in _listed(reader)` 得到空集合；它包含在上面那 17 个用例里，本机 170 次里没有复现），`tests/daemon/harnesses/actors/authority/lifecycle/test_lifecycle.py::test_failed_process_stop_is_retained_for_later_full_drain`（第二次 `stop(timeout=1.0)` 之后 `drain_complete` 仍为 `False`；没有在本机重复过）。同一次提交的 CI 重跑第 2 次、第 3 次之后全绿。
- 负责人：CI / 发布维护者，与服务授权（service grants）强制执行线的维护者。发现于 hc-intg 收口（#112）。

## KP-185 `contract/run-all.sh --isolated-only` 在 dev 上固定红：三条消息命令答 `NODE_ID_NOT_CONFIGURED`，不是 `DAEMON_UNAVAILABLE`

- 决定：已修复（v0.5.5.6，#394、#397）
- 核实依据：`948038525bb0`（PR #394）在 `contract/daemon-lifecycle/run.py:115` 传入 `cell_delivery=HeadlessCellDelivery(...)` 修复 `TypeError`。`10e26d4bec21`（PR #397）在 `contract/cli-blackbox/run.py:138` 为隔离环境设置 `MOBE_DAEMON_AUTOSTART=0` 并补充无 node-id 隐式拉起检查，本次基线 均在位，两提交首个共同稳定版为 `v0.5.5.6`。

- 现象：`./contract/run-all.sh --isolated-only` 报 `RESULT FAIL 11/14`。失败的是 `isolated message send fails before delivery`、`isolated message ack fails before acknowledgement`、`isolated targets fails before discovery`：runner 期望没有 daemon 的隔离 home 上这三条命令答 `DAEMON_UNAVAILABLE`。2026-12-03 在 dev `4996472318` 上实测，`mobe message send … --json` 与 `mobe message targets --json` 答的是 `NODE_ID_NOT_CONFIGURED`（`node id file is missing: <home>/node-id`），同时在 stderr 打印 `{"event": "daemon-ensure"}`。
- 影响：跨实现契约入口在本机恒红，不能当作合入门使用；后 10 项之后的校验（wire golden、e2e 场景清单、daemon-lifecycle、http-request、mcp-tools、python-worker）因 `run-all.sh` 的 `set -eu` 根本不执行。`.github/workflows` 里没有 job 运行 `run-all.sh`，所以 dev 上没有任何门拦住它。跳过首段单独运行时还有第二处：`contract/daemon-lifecycle/run.py` 以 `TypeError: DaemonEventBridge.__init__() missing 1 required keyword-only argument: 'cell_delivery'` 退出（dev `4996472318` 同样如此；runner 文件两棵树是同一个 blob，`runtime/bridge.py` 的签名也相同）。其余五项单独运行通过：wire golden（25 个 envelope fixture、34 个 expectation、31 个 coverage tag）、e2e 场景清单（26）、http-request corpus、mcp-tools（29/29）、python-worker（frames=4 negative=14）。
- 规避（修复前）：把这几条当作已知红；需要那几项校验时分别运行 `contract/wire/golden/validate.py`、`contract/e2e/validate.py`、`contract/daemon-lifecycle/run.py`、`contract/http-request/validate.py`、`contract/mcp-tools/run.py`、`contract/workers/python-worker/validate.py`。
- 原决定：待修，不在 #112 内修。#112（hc terminal backend）不涉及消息命令、node id 与 `DaemonEventBridge` 的构造参数；改它等于改变已发布的报错先后（node id 缺失先于 daemon 不可达），需要消息/身份线决定以哪边为准：让 runner 的隔离 home 先有 node id，或让 CLI 先答 `DAEMON_UNAVAILABLE`。
- 2026-12-07 复核（dev `69546d4a00`）：`run-all.sh --isolated-only` 仍是 `RESULT FAIL 11/14`，失败的仍是上面三条消息命令。
  - 复现：建两个空目录（不运行 `init`），按 runner 的 `env(isolated=True)` 设置 `MOBE_HOME=<空目录 1>`、`HARNESS_STATE_DIR=<空目录 2>`、`MOBE_OWNER=e2e`、`MOBE_USER_ID=ou_e2e0e2e0e2e0e2e0e2e0e2e0e2e0e2e0`、`MOBE_NETWORK_ISOLATED=1`，HOME 与 XDG 目录也指向临时目录，然后依次运行：
    - `mobe message send --from @contract-source --to @contract-unreachable --summary probe probe --json`
    - `mobe message ack --from @contract-source 00000000-0000-4000-8000-000000000000 --json`
    - `mobe message targets --json`
  - 期望（`contract/cli-blackbox/run.py` 的 `unavailable_command`）：退出码 1，`ok:false`，`code` 为 `DAEMON_UNAVAILABLE`，`error` 含 `daemon.sock` 且不含 `mobe init`。
  - 实际：三条都是退出码 1，`ok:false`，`code` 为 `NODE_ID_NOT_CONFIGURED`，`error` 为 `node id file is missing: <MOBE_HOME>/node-id; see docs/guides/migration-im-push-by-agent-binding.md (section: node id file)`，`data` 为 `{path: <MOBE_HOME>/node-id, guide: docs/guides/migration-im-push-by-agent-binding.md}`。stderr 先打印 `{"event": "daemon-ensure"}`。运行后 `HARNESS_STATE_DIR` 里只多了 `daemon-launch.lock` 与 `daemon-launch.log`（只有一行 launch boundary），没有留下进程，`MOBE_HOME` 仍是空目录。
- 第二处已修复（#394，2026-12-07）：`contract/daemon-lifecycle/run.py` 给 `DaemonEventBridge` 传入 `cell_delivery=HeadlessCellDelivery(...)`，两个回调都返回 `None`（任何 worker 都不属于 cell，不构建 headless envelope）。修复前在 dev `69546d4a00` 上单独运行以上述 `TypeError` 退出，退出码 1；修复后退出码 0，输出 `RESULT PASS daemon lifecycle: restore 2/2; status freshness/settlement; run-state 23/23; display 13/13; turn-refresh 12/12; gap-ack 4/4`。其余五项同日单独运行仍通过，e2e 场景清单现为 27 个。
- 三条消息命令已修复（本 PR，2026-12-07，t1rd 裁定改 runner、不改产品）。
  - 根因：漂移的是 runner，不是 CLI。这三条期望写于 2026-08-07（`d37ab66ef9`）。之后 Z-4（2026-11-17，`contract/cli/README.md`「Implicit daemon start」）让业务命令在 socket 连不上时先拉起一次 daemon，node id 改为来自 home 文件（owner 2026-11-20，`docs/design/node-id-from-home-file-2026-11-20.md`）又规定拉起在 spawn 之前解析 node id，缺文件就失败。runner 的隔离 home 是空目录，于是隐式拉起报出 `NODE_ID_NOT_CONFIGURED`（调用链：`cli/commands/common/support.py` 的 `_execute` → `ensure/launch.py` 的 `ensure_listening` → `common/daemon_start.py` 的 `resolve_node_id`）。CLI 没有替消息命令读本地配置做业务判断。Z-4 的提交改了 `contract/cli/README.md`，没有改 `contract/cli-blackbox/`；主测试套件（`tests/conftest.py`）和 `contract/e2e/_gui_browser` 早已设置 `MOBE_DAEMON_AUTOSTART=0`，只有这个 runner 没设。
  - 修复：runner 的 `env(isolated=True)` 设置 `MOBE_DAEMON_AUTOSTART=0`，也就是契约写明的 opt-out，三条命令重新落在「daemon 没在跑」的分支上，答 `DAEMON_UNAVAILABLE`。新增检查 `implicit daemon start without a node id fails before spawning`：仅在隔离 home 没有 node-id、也没有 socket 时去掉 opt-out，断言 `message targets --json` 退出码 1、`code` 为 `NODE_ID_NOT_CONFIGURED`、`data.path` 指向该 home 的 `node-id`，并且运行后既没有生成 node id 也没有留下 socket。`contract/cli-blackbox/README.md` 的安全边界同步更新。`tests/tooling/contracts/test_contract_python_resolver.py` 里替身 CLI 也补上隐式拉起：未设 opt-out、home 里没有 `node-id` 时，消息命令答 `NODE_ID_NOT_CONFIGURED` 并带 `data.path`。原来的替身对消息命令一律答 `DAEMON_UNAVAILABLE`，新检查在它上面失败（3 failed / 53 passed）；补上后 56 passed。主测试套件的环境已经带 `MOBE_DAEMON_AUTOSTART=0`（`tests/conftest.py`），所以只有新检查会走到这一分支。产品行为不变。
  - 证据（dev `d71abe7b6f`，`env -i` 沙箱）：`./contract/run-all.sh --isolated-only` 在 dev 上为 `RESULT FAIL 11/14`；只加新检查时为 12/15（新检查通过，三条仍失败）；再加 opt-out 后为 `RESULT PASS 15/15`，`run-all.sh` 退出码 0，后续各步全部通过。新检查固定的是现行行为，所以一开始就通过；让产品的 `ensure_listening` 直接返回（关掉隐式拉起）时它失败（14/15），产品文件随后逐字节还原。
- 依据：`contract/cli-blackbox/run.py` 的 `unavailable_command`（断言 `code == "DAEMON_UNAVAILABLE"`、错误串含 `daemon.sock`）；`docs/guides/migration-im-push-by-agent-binding.md`「node id file」一节；`src/mobe/core/app/runtime/bridge.py` 的 `DaemonEventBridge.__init__`。dev 与 #112 合并树（`cdafa098d3`）逐行相同：黑盒各 11/14，daemon-lifecycle 各以同一 `TypeError` 退出。
- 负责人：消息/身份线（node id 前置条件的所有者）。发现于 hc-intg 收口（#112）。暂无专门的消息/身份线，由 t26d 按 t1rd 裁定修复。

## KP-190 tailnet 凭据的本地登记 golden 里，已签名的 hex 报文仍带改名前的产品名

- 决定：不修（私钥不在仓库里，无法重签；重新采集时替换）；核实 2026-12-14
- 核实依据：`contract/tailnet-credentials/golden/local-enroll-v1.json:3-5` 的已签名请求和响应仍保留旧版协议标记，依原决定待重新采集时替换。

- 现象：`contract/tailnet-credentials/golden/local-enroll-v1.json` 的四个十六进制字段（`requestHex`、`responseHex`、`businessRejection.requestHex`、`businessRejection.responseHex`）解码后，版本串与签名后的凭据里仍是改名前的产品名，共 6 处：传输版本串在每个字段各 1 处，`responseHex` 里另有凭据版本串与关联版本串各 1 处。同一个文件的明文部分（`association.version`）已是新名。
- 影响：产品改名时派生了新的版本串，这份 golden 不再是现行报文的样本。它是一份历史记录，产品不读它；没有测试按名读取它。对照它去理解现行报文会得到错误的版本串。
- 规避：需要现行报文样本时，不要用这份 golden；以 `src/mobe/identity/` 里的版本常量为准。改名收尾时对全仓库做过一次十六进制与 base64 解码扫描：解码后仍带旧产品名的只剩这一个文件（4 个字段、6 处）。
- 原决定：不修。报文带签名，签名用的私钥从未入库（`contract/tailnet-credentials/README.md` 记的是「private keys remain under /tmp」），所以改不了版本串再重签；把十六进制里的产品名直接替换会留下一份签名对不上的样本。
- 依据：产品改名（2026-12-03，`docs/design/product-rename-mobe-2026-12-03.md`）；t1rd 代表负责人裁定（2026-12-03）：这类签名覆盖旧域名、又无法重签的样本登记为已知问题，不卡改名合入。文本规则够不到十六进制编码的内容，所以它不在防回流门的白名单里：门按明文扫描，这个文件里没有明文旧名。
- 负责人：rename 线登记；裁定归负责人。下次有人能重新采集本地登记报文时，用新版本串重新生成这份 golden 并删除本条。

## KP-191 `scripts/verify/` 另有 5 个仪器的默认仓库仍是已归档的 Forgejo 仓库

- 决定：已过时（旧验证脚本已删除，#620）
- 核实依据：#620 删除了五个旧验证脚本及配套的发布工具（`37ca7e051a`）。

- 现象：`scripts/verify/` 的 `intggate.sh`、`onbranch.sh`、`postmerge.sh`、`premerge.sh`、`tagaccept.sh` 里各写死了一个 Forgejo 仓库：组织是 Forgejo 上的旧组织，仓库名是产品更早的名字（改名前 `devcheck.sh` 的默认值也是它）。其中 `intggate.sh` 可以用环境变量 `INTG_REPO` 覆盖，其余 4 个不能。`devcheck.sh` 的默认值已改为现仓库（见该脚本头部的决定记录）。
- 影响：这些仪器靠 `tea api` 读 Forgejo、靠 `docker` 读 Forgejo 的任务日志（`tagaccept.sh`）。Forgejo 已归档（R9），按读码它们在现行 checkout 上取不到读数、给不出判决；**实际运行未测（BLOCKED）**：需要已登录的 `tea` 与 Forgejo 容器，这两样在归档后都不再提供。它们不在任何 CI 工作流里（`.github/workflows/` 没有调用），所以合并门不受影响。`scripts/verify/README.md` 仍把它们列为现行工具，`INTG_REPO` 的默认值也还写着旧仓库。
- 规避：改用 GitHub 上的对应读数（PR 页、Actions 页、分支保护页）；`intggate.sh` 可设 `INTG_REPO`，但读数仍来自 Forgejo，设了也解决不了。
- 原决定：已关闭。2026-12-11 t1rd 裁定随 Forgejo 一起退役并直接删除这 5 个仪器：它们已不能工作，git 历史保留原字节，归档副本没有读者；不为死代码给残留门新增机制。同一条裁定删除 `scripts/ci/github_publish.py` 及其四个策略模块（原 D9 退役的收尾）。`scripts/verify/README.md` 只留 `devcheck.sh` 与 `vlib.sh`；`devcheck.sh` 帮助文本里指向 `premerge.sh` 的两行一并删除。上面的现象与影响按删除前的情况记录。
- 依据：`scripts/verify/README.md`；`docs/design/product-rename-mobe-2026-12-03.md` R9；改名 PR #152；release-gaps Gap 3（2026-12-11）。
- 负责人：rename 线登记；release-gaps Gap 3 于 2026-12-11 执行删除，本条关闭。

## KP-192 服务管理测试的夹具用真实家目录做「假」家目录，用户名恰为旧产品名时 `installed` 误报

- 决定：已修复（v0.5.5.5，#112）
- 核实依据：`de940008c53c`（PR #112）将 `tests/daemon/application/composition/service/test_service_supervision.py:676-689` 的 `_systemd_manager` 改为接受 `tmp_path` 作为 `home` 与 `service_home`，不再写死真实家目录，并在 `:776-793` 参数化覆盖单元文件缺失与存在未加载两态。

- 现象：`tests/daemon/application/composition/service/test_service_supervision.py` 的 `_systemd_manager` 给 `ServiceManager` 传的 `service_home` 是写死的 `/home/<旧产品名>`，不是 `tmp_path`。`test_exit_four_without_any_fragment_output_reports_not_loaded` 断言 `status.installed is False`，而 `installed` 的定义是单元文件是否存在于磁盘（`manager.status()` 里 `self.unit_path.is_file()`）。在一台用户名就是这个旧产品名、并且装过旧名 systemd 用户单元的机器上，这个文件真实存在，断言失败。改名把夹具里的字面值换成了新名字，那个目录在现有机器上不存在，测试转绿。
- 影响：这个测试的结果取决于运行它的机器。旧名下已实测：在一台用户名是旧产品名、旧单元装在 `~/.config/systemd/user/` 下的机器上，dev 基线全量运行里它失败。新名下是推断、未实测（NOT_RUN）：代码路径没有变，在一台用户名是新名字、同样装了新单元的机器上会以同样的方式失败。改名只是把夹具里的字面值换成了新名字，隐患原样保留：`_systemd_manager` 仍然指向一个写死的真实路径，而不是临时目录。受影响的只有经由 `_systemd_manager` 的这一个测试；同文件其它断言 `installed is False` 的测试都以 `tmp_path` 作 `service_home`，不受影响。它只做存在性探测（`is_file()`），不写；`status()` 对外的两条命令都经打桩的 runner，不会真的调用 `systemctl` 或 `loginctl`。
- 规避：修复前可用 `loaded` 与 `status()` 的其余字段判断结果。
- 原决定：#152 记录现象。#112 的 `de940008c5` 已让 `_systemd_manager` 使用 `tmp_path`，并分别覆盖单元文件缺失和存在但未加载。两个参数下 `loaded` 都为 `False`，`installed` 反映测试临时目录中的文件状态。
- 依据：dev 基线全量运行的失败输出（`ServiceStatus(unit_path=…/.config/systemd/user/…)`，`installed` 为 `True`）；`src/mobe/core/app/operations/service/manager.py` 的 `status()` 与 `identity.unit_path()`；改名 PR #152 的基线对比记录；#112 的 `test_exit_four_without_any_fragment_output_reports_not_loaded`。
- 负责人：rename 线登记，hc-intg 收口时确认修复随 #112 合入。

## KP-193 账号邀请拾取随 Casdoor 退役

- 决定：已过时（账号邀请拾取已退役，#166）
- 核实依据：#166 移除原身份服务的账号邀请拾取路径（`89893c635a`）。

- 现象与影响：旧授权站记录到账号属性的邀请无法在设备上列出或接受。CLI 与 daemon request 已移除相应入口。
- 规避：组织 owner 发出邀请链接，收件人显式执行 `mobe org join <链接>`。
- 原决定与依据：Casdoor 退役裁定移除账号属性和专用 API。账号邀请拾取需要另行声明数据源并验证。
- 负责人：mobe 组织成员链路维护者。

## KP-194 旧模型网关与新 OIDC issuer 的验收范围

- 决定：已过时（旧模型网关已退役，#281）
- 核实依据：#281 移除旧模型网关，原网关验收条件不再适用（`5c91ac138e`）。

- 现象与影响：候选配置曾把旧模型网关指向新的 OIDC issuer。Staging 的设备登录和换 token 已成功，随后网关 JWT 校验拒绝了 access token 的签名或格式，未进入 audience 和其他声明的校验。Issuer 的契约说明 access token 为 opaque，由 UserInfo 校验。
- 依据：2026-12-05 的无凭据 discovery 检查确认生产与 staging 的 issuer 精确匹配，device authorization、token、UserInfo 和 JWKS URL 同源。生产公告的 `/api/auth/jwks` 与旧 Worker 配置的 `/.well-known/jwks` 不同。当时未查询生产的这两个 URL。
- 原决定：负责人确认旧 Worker 未使用，交由 magpie-next D3 删除。#166 撤回网关改动。Staging OIDC 验收涵盖设备登录、换 token 和 UserInfo `sub` 校验。
- 负责人：身份线负责 staging 验收，magpie-next D3 负责旧 Worker 退役。

## KP-195 旧名门仍把 GitHub 组织路径的部分出现计入旧产品名额度

- 决定：已过时（旧产品名检查与改名执行工具已于 2026-12-24 退役，见 [d-drop-old-name-gate](decisions.md#d-drop-old-name-gate)；原记录为 2026-12-14 延后，以下现象与核实依据均为历史记录，不再描述当前树）
- 核实依据：`scripts/verify/check_mobe_merge_residuals.py:57-59` 仍仅在 `npx skills add` 参数位置免计公开仓库路径（另仅定点豁免 Go import 前缀与公开下载域名），`scripts/verify/mobe_rename_allowlist.json:50,66` 等处仍将 GitHub 组织路径计入旧名额度，全仓免计规则尚未实施。

- 现象：旧名门按文件和拼写为已有的 GitHub 组织路径计数。#271 的 README 安装命令原本会把大写开头的拼写从 5 处增到 6 处，触发超额与 `STALE` 诊断。
- 影响：新增或移除合法的 GitHub 仓库引用也可能触发旧名门。
- 规避：本轮仅在 `npx skills add` 的仓库参数位置免计本仓库的精确路径。已有历史引用继续按 ledger 计数。
- 原决定：全仓规则延期。后续按[术语表中的 GitHub 组织名](../../GLOSSARY.md)全仓免计 `<GitHub organization>/<repo>` 组织路径，同步缩减 ledger 对应条目，正式重算并更新历史布局证明的固定摘要，记录摘要变更对应的规则与理由。
- 依据：负责人 2026-12-05 裁定沿用现有 GitHub 组织名。#271 README 命令的回归测试覆盖合法参数和普通旧名增长。
- 负责人：rename 线。

## KP-196 PAC 迁移测试读取活跃日志时可能读到半行 JSONL

- 决定：待修（重跑失败分片，core-restructure 跟进）；核实 2026-12-14
- 核实依据：`tests/daemon/pac/workflows/runtime/test_pac_workflow_upgrade_safety.py:513-515` 的 `_daemon_events` 仍对 `path.read_text().splitlines()` 逐行 `json.loads`，未过滤未以换行结尾的半行，`:469` 用例读取活跃 `daemon.jsonl` 时读到半行 JSONL 的触发条件仍在。

- 现象与影响：`tests/daemon/pac/workflows/runtime/test_pac_workflow_upgrade_safety.py::test_daemon_logs_one_cutover_cancellation_per_run` 在 #280 的 pytest 第 1 分片报 `JSONDecodeError: Unterminated string`，分片失败，取消事件断言未执行。
- 根因：daemon 仍在写入 `daemon.jsonl` 时，测试 helper `_daemon_events` 读取整份文件，对 `splitlines()` 得到的每个非空行执行 `json.loads`。如果读到尚未写完的末行，helper 会将它当作完整 JSON 解析。
- 规避：重跑失败的 pytest 分片，保留首次失败与重跑的结果。
- 修复方向：读取活跃日志时只解析以换行结尾的完整行，或等待写入方 flush 后再读。完整行中的无效 JSON 仍应报错。
- 原决定与依据：待修。#280 的 gate `47519251486` 第 1 次运行、作业 `145671661554` 的 JUnit 记录了截断行。对应 `dev=f42835fa1f` 的 gate `47518376496` 中该用例通过。#280 的差异未涉及 PAC 测试及日志写入代码。
- 负责人：core-restructure。

## KP-197 显式加入在目录已加入、ACL 加入失败时无法用同一链接补齐

- 决定：已修复（v0.5.5.5，#304）
- 核实依据：`fe8ebd35b351`（PR #304）在 ACL 空间加入前持久记录邀请、设备与目录成员绑定以允许同链接续跑，回归用例 `tests/daemon/org_membership/invites/test_join_late_bodies.py:560`（`test_partial_join_survives_actor_reclamation`）仍在位，首次稳定版为 `v0.5.5.5`。

- 现象：显式 `org.join` 会在执行前持久消费一次性 token。目录空间已加入、ACL 空间加入失败时，本机保留目录成员记录，重放原链接返回 `INVITE_CONSUMED`。这是 KP-171 在目录与 ACL 分步加入场景中的具体表现。
- 影响：留下部分成员状态。`org.repair` 只处理未完成的组织创建；`publish_self` 可补登记设备，但不会补加入 ACL 空间。
- 规避：修复前已消费且缺少续跑记录的链接，或已过期的链接，由邀请者重发。保留第一次失败及重试的错误码，便于确认目录与 ACL 的实际状态。
- 已修：2026-12-06 合入 PR #304，dev 合并提交 `fe8ebd35b351b1c389026198245e0fa3d3ccdc95`。显式加入在开始 ACL 空间加入前持久记录原邀请、设备与目录成员记录的绑定。ACL 加入失败后，同一设备可用仍有效的原邀请续跑；ACL 加入完成后，该 token 仍按已消费处理。`tests/daemon/org_membership/invites/test_join_late_bodies.py::test_partial_join_survives_actor_reclamation` 覆盖 actor 与 service 重建、再次遇到 ACL 故障、补完与重放拒绝。
- 负责人：core-restructure。

## KP-198 状态 IPC 投影测试偶发超过 0.5 秒门限

- 决定：待核实
- 核实依据：`tests/daemon/status/test_projection_only_status.py:217-242` 的用例与 `assert time.monotonic() - started < 0.5` 门限未变且无修复提交，首次 CI 超时未保存区间计时与线程调度现场。需在下次复现时记录各调用区间耗时与线程调度栈以区分负载抖动与产品阻塞。

- 现象：2026-12-06，#284 的 `pytest (3)` 首次运行 `tests/daemon/status/test_projection_only_status.py::test_black_holed_transport_cannot_delay_or_enter_status_ipc_owner` 时，断言计时区间约为 `0.769125127s`，超过 `<0.5s` 门限。分片执行完 8191 个用例后退出 1。
- 影响：单次时序断言失败会阻断合入。首次失败发生在后续断言之前，尚无证据表明产品出现相同时延、daemon 挂死或状态 IPC 进入传输 owner。
- 规避：仅当候选与对照之间的状态 IPC 实现、测试及夹具均无变化时，在同一 SHA 对失败作业重跑一次，并保留两次结果。再失败时采集计时区间及线程和调度证据。
- 原决定：登记一次偶发，保留首次失败的结果。暂不调整产品实现、测试门限或 CI 判定，实际原因 UNKNOWN。
- 依据：#284 的 Gate `47620715471` attempt 1，分片 3 job `145990941105`，JUnit `15976160393`。同一 head `21b708781a3e11412ff4b546fb2ae20daccf41bb` 的 attempt 2 仅重跑失败分片及汇总，分片 3 job `145998353785` 通过，JUnit `15976981688` 记录该用例总时长 `0.185s`。基线 `a088c17b0608d2a02e34dbb550cd6ad024cffeb0` 的 Gate `47618380536`，job `145983623354`，该用例通过，总时长 `0.124s`。两份通过记录的 JUnit 时长涵盖整条用例，首次失败的断言仅计其中一个区间。
- 负责人：发布线（release-0555）。有复现或稳定证据时，与 daemon 状态投影维护者一起排查。

## KP-199 tailnet 凭据退役恢复测试偶发返回 `NOT_SENT`

- 决定：已修复（测试，unreleased (dev)）
- 复发。2026-12-16，`dev` 的 `d5057d910d`，gate `49632705687` attempt 1，pytest (4) 作业 `152870755817` 与 JUnit `16925294747` 记录同一断言失败。两次 CI 均未记录首个传输错误码和夹具连接数，现场触发原因仍为 UNKNOWN。
- 隔离复现。在该提交的 Linux 测试中，首次退役前延迟 0.7 秒，`LoopbackAuthority` 在入网后等了 0.5 秒便退出服务线程，只接收 1 个连接、1 个请求。随后客户端 TLS 握手超时，退役请求尚未发送，按 `contract/identity/transport-client.md` 返回 `AUTHORITY_UNAVAILABLE` / `NOT_SENT`。只延迟重放也会错过续接窗口。
- 修复。该用例让夹具等到后续连接就绪、达到 3 次会话上限或退出上下文。首次退役丢失应答时核对 `TRANSPORT_RESPONSE_UNKNOWN` / `UNKNOWN`、2 个连接和 2 个请求，重放后核对 3 个连接和 3 个请求，保留冻结目标、请求一致性和本地凭据不变的断言。退役和重放前分别注入 0.7 秒或 4.5 秒延迟均通过。其他用例的默认窗口与产品行为不变。

- 现象：2026-12-06，#315 的 `tests/identity/devices/tailnet/test_retire_recovery.py::test_retire_unknown_replays_frozen_target_without_cleanup` 首次运行时，`remoteOutcome` 实得 `NOT_SENT`，断言期望 `UNKNOWN`。
- 影响：`pytest (4)` 因唯一失败用例阻断合入。测试未执行后续重放与本地未清理断言；没有证据表明真实 tailnet 出现相同故障。
- 原规避：相关实现、测试与夹具未改时，在同一 SHA 仅重跑失败作业一次，保留两次结果。若再失败，先记录首个 `TransportClientError` 的错误码和发送结果、夹具观察到的连接与请求数，并核对续接窗口；不继续重跑。
- 原决定：登记偶发，暂不改产品、测试窗口或门禁。隔离实验在首次退役前人为延迟 0.7 秒：`LoopbackAuthority` 的默认 0.5 秒续接窗口下只收到入网请求，实得 `AUTHORITY_UNAVAILABLE` / `NOT_SENT`，复现同一断言。相同延迟、仅把夹具窗口设为 4 秒时，夹具收到退役请求，用例通过。该实验说明续接窗口能产生同样现象；首次 CI 未记录首个错误与夹具观察值，原因仍为 UNKNOWN。
- 依据：#315 的 gate `47633744056` attempt 1，分片 4 job `146031963791`、JUnit `15981554046` 记录失败。同一 head `f5217b3d1d3d70829faf4f8d623ce4140fb85817`、同一 base 的 attempt 2，分片 4 job `146040842540` 及汇总 gate 通过，JUnit `15983355794` 记录同名用例通过。#314 的基线 `b100aa43e0eab41bdf901834e9c7ab8d61c5b4e7` 上同名用例通过（run `47632030599`）；#315 未改产品或该夹具。隔离运行退役恢复测试文件，19 项通过。
- 负责人：身份与设备传输凭据线（tailnet 退役恢复；该测试的维护提交 `faf8a47632` 属于 `test(identity)`）。

## KP-202 转发的 `workflow.complete` 拒绝结果缺少结构化诊断

- 决定：延后（D8 的准入归位保留现有结果格式）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/messaging/dispatch/remote/__init__.py:254-259,924-925` 仍只将拒绝结果的 `code` 与 `message` 存入 outbox 并据此抛出 `PacError`，不传递 `data` 中的 `field` 与 `reason`（`ece252f5cb9f` 仅覆盖 `pac.flag.set` 冲突与 creator 错误），转发 `workflow.complete` 仍缺结构化诊断。

- 现象：扩展子节点的显式模型组合无效时，图 origin 以 `PAC_EXPANSION_INVALID` 拒绝。远端 `workflow.expansion.plan` 返回 `data` 中的 `field` 和 `reason`。转发 `workflow.complete` 时，executor outbox 的拒绝结果只保存 `code` 和 `message`，App IPC handler 返回的错误没有 `data`。
- 影响：转发完成的调用方无法按 `field` 和 `reason` 程序化处理拒绝。错误码和消息仍可用。拒绝不会发布子图、扩展记录或成功回执，现有 grant 可用于修正后重试。
- 规避：需要结构化诊断时先调用远端 `workflow.expansion.plan`；提交时使用与 harness 兼容的模型组合。
- 原决定：D8 的准入归位沿用现有转发结果格式。结构化字段的传递另行处理。
- 依据：在 #246 基线 `7e303340c864` 仅叠加回归测试，用 reference ABI 和内存签名传输覆盖两种 graph authority 路径。提交 `launch: {harness: codex, provider: other, model: gpt-5.6-luna}`，远端预览保留 `field=nodes[0].launch`、`reason=syntax`，转发完成丢失两字段。将 provider 改为 `openai` 后重试成功。用例为 `tests/integration/pac/expansion/test_remote.py::test_two_daemon_remote_expansion_is_preflighted_on_origin`。
- 负责人：Core PAC 和消息分发维护者。

## KP-203 listener-free `request_http` 启动用例在无关 dev 提交上偶发失败

- 决定：已修复（v0.5.5.5，#275）
- 核实依据：`5c91360f3bab`（PR #275）改写 `tests/shell/request_http/launch/test_embedded.py:35-54`，不再比较进程级线程枚举，改为直接拦截 `server._start_uvicorn` 与 `socket.socket.bind` 并保留对象与文件树断言，首次稳定版为 `v0.5.5.5`。

- 现象：`tests/shell/request_http/launch/test_embedded.py::test_start_binds_no_socket_and_writes_no_file` 在 dev push Gate `47401183423`（#231）和 `47497578945`（#273）各失败一次；两个提交改动互不相关，负责人 2026-12-05 裁定为偶发问题。
- 影响：全量合并门在比较前后两次进程级线程枚举时可能受无关线程影响。两次托管失败都出现一个新增和一个消失的线程；其来源仍 UNKNOWN。
- 规避：保留原 run 和 job-scoped JUnit；重跑结果用于记录间歇性。
- 原决定：回归直接拦截该 HTTP 实例进入监听器启动路径，同时保留 socket 绑定、监听器字段、ASGI 对象和文件树断言。候选通过本机焦点，待托管 Gate 验证。
- 依据：GitHub Actions run `47401183423`、`47497578945`。原测试循环 200 次通过；在实际握手期间让无关线程退出或换班，原测试均在枚举断言失败。候选通过这两个调度对照及稳定对照，共 9 项焦点通过；强制该实例进入监听器启动路径时，新增断言成功拦截。
- 负责人：core-restructure。

## KP-204 失败进程的 stop 保留与后续 full drain 用例偶发失败

- 决定：已修复（v0.5.5.5，#275）
- 核实依据：`d91fc7d1d85d`（PR #275）修改 `src/mobe/core/runtime/harness/actor/io_port.py`（当前 `:303` 仍在位）与 delivery 行为，使停止排空判定仅统计未确认完成回执、关闭仍等全部 worker 结算，并加强 `tests/daemon/harnesses/actors/authority/lifecycle/test_lifecycle.py` 回归，首次稳定版为 `v0.5.5.5`。

- 现象：`tests/daemon/harnesses/actors/authority/lifecycle/test_lifecycle.py::test_failed_process_stop_is_retained_for_later_full_drain` 在 dev push Gate `47493490395`（#268）失败一次；同 SHA 的其他运行通过，负责人 2026-12-05 裁定为偶发问题。
- 影响：上一项完成已由 actor 确认时，I/O worker 可能尚未结算它的占用计数。后续 stop 已成功却可能据此报告排空未完成，跳过 runtime 关闭。单核负载中还复现了调用确实用尽一秒预算的情况。托管失败的具体时序仍 UNKNOWN。
- 规避：保留原 run 和 job-scoped JUnit；遇到未完成的排空可按既有路径再次尝试。
- 原决定：actor 的停止判定按尚未处理的其他完成回执判断。实际 runtime 关闭仍等待所有 worker 占用结算，并沿用原有截止时间。候选通过本机焦点，待托管 Gate 验证。
- 依据：GitHub Actions run `47493490395`（#268）。无负载调度对照在保留已确认回执的占用期间复现原断言失败，调用约 2 毫秒即返回。加强后的回归实测第二次停止发出结果时仍有两个占用，原实现两种 ABI 都失败，修复后 reference ABI 和 Linux 原生各通过 56 项 authority 焦点。
- 负责人：core-restructure。

## KP-205 已接受但未完成的 stop 用例偶发未呈现 `stopping`

- 决定：已修复（v0.5.5.5，#275）
- 核实依据：#275 在 `src/mobe/core/app/lifecycle/lifecycle_coordinator.py:441-443,473-474,630-631` 调整进行中请求的匹配与派发前观测顺序（`ddfe275918`）。

- 现象：`tests/daemon/cells/observability/publication/test_pending_stop.py::test_unresolved_stop_is_stopping` 在 dev push Gate `47497578945`（#273）失败一次；同 SHA 的其他运行通过，负责人 2026-12-05 裁定为偶发问题。
- 影响：恢复扫描在受理回执前认领同一耐久操作时，可以先触发停止，导致原进程的 Cell 观测仍为 `idle`。托管失败的具体时序仍 UNKNOWN。
- 规避：保留原 run 和 job-scoped JUnit；已接受的操作可按原操作 ID 查询耐久结果。
- 原决定：恢复认领 `RUNNING` 的记录时，按 journal 的请求摘要匹配尚在受理中的请求，并在派发前捕获当前实例的观测。旧代补偿继续处理，迟到回执保持已有的观测和实例 fence。候选通过本机焦点，待托管 Gate。
- 依据：GitHub Actions run `47497578945`（#273）。真实恢复入队先于受理回执的对照使原测试在 `idle != stopping` 失败；候选在相同调度中原测试 20 次通过。reference ABI 和 Linux 原生各通过 123 项焦点，覆盖回复超时、摘要冲突、旧代补偿，以及迟到回执时保留原实例 fence。
- 负责人：core-restructure。

## KP-206 restore gate 的 shutdown 响应测试偶发读超时

- 决定：待核实
- 核实依据：`9cd8324be1d1`（PR #339）仅在 `tests/daemon/application/restore/test_daemon_restore_gate.py:275-310` 补齐超时时的线程栈采集与 `finally` 清理，`:286` 仍保留 0.5 秒超时且未定位或修复托管 CI 读超时根因。需复发时依据写入的 `daemon-restore-gate-shutdown` 栈与状态证据核实。

- 现象：dev push Gate `47667016251` 的 shard 4 job `146137210568` 中，`tests/daemon/application/restore/test_daemon_restore_gate.py::test_shutdown_is_served_while_restore_is_blocked` 连接并写入 shutdown 请求后，在 `readline()` 的 socket read 达到 0.5 秒限时，后续关闭断言未执行。相邻 Gate `47664071964` 和后续 Gate `47672615249` 的该用例均通过。
- 影响：该次分片唯一失败。原夹具在超时退出时可能留下 daemon 和 restore 线程。隔离环境人为把 shutdown handler 延迟 0.7 秒，复现同样的读取超时，并观察到用例退出时 daemon 仍活着、restore 未完成。此验证只说明夹具清理缺口，托管实际延迟分布和产品影响仍为 UNKNOWN。`SQLITE_CANTOPEN` 夹具警告也出现在本地通过的用例中。
- 原决定：在 `finally` 收回尚未退出的 daemon；超时先记录 daemon 与 IPC 线程栈、stop 和 restore 状态，再保留原失败。保留原 0.5 秒限时、shutdown 成功响应及 restore 和 daemon 退出断言。
- 依据：失败产物 `15995712428`。后续通过 job `146154996720`，产物 `15998456342` 中该用例总时长 0.358 秒。
- 负责人：core-restructure。

## KP-210 第二节点显式加入后，双节点会话读取测试偶发返回空列表

- 决定：已修复（v0.5.5.6，#437）
- 核实依据：`3a10fb131a6a`（PR #437）将 `tests/daemon/conversations/two_node/test_two_node_conversation_reads.py:129` 的时钟推进改为 `swept_at + SWEEP_S + 1.0`，避免浮点加法向下舍入导致周期判定不触发扫描，首个稳定版为 `v0.5.5.6`。

- 用例 `tests/daemon/conversations/two_node/test_two_node_conversation_reads.py::test_second_node_reads_first_nodes_conversation_only_after_an_explicit_join`。
- 现象与影响：第二节点显式加入后，`content_arrived` 已返回，冻结时钟下的列表检查通过。推进 `SWEEP_S` 后，第 129 行期望 `conversations.list` 包含第一节点创建的会话，实际取到的 ID 集合为 `set()`，导致 CI 分片失败。第 130 行读取历史的断言尚未执行，历史内容及实际用户影响均为 UNKNOWN。
- 依据：2026-12-03 的 #112（run `47187028029`，job `144541732531`）与 2026-12-04 的 #244 第二轮（gate `47360794586`，分片 1）均在同一行观察到空集合。同期 dev `5814dfbb07` 的 gate `47356062148` 中此用例通过。
- 本地对照：在 #244 第二轮合成树 `fcc5980be3` 和同期 dev 上分别以四个 xdist worker 单跑原用例，各 10/10 通过。单用例运行未覆盖 CI 整个分片的调度与负载。
- 原规避与决定：托管自然触发条件尚未确认，也没有已验证的规避方法。按 #244 之前已出现的间歇性失败登记，根因 UNKNOWN，暂不修，保留原断言。下次自然复现时保留该轮分片日志、时钟起点与计算间隔、扫描到的 segment 路径及列表筛选前后的会话 ID，供定位。
- 负责人：org-cell 线。
- 2026-12-06 取证：#304 首轮 Gate `47605955867` 的 shard 3 job `145944483358` 再次在第 129 行取到空集合。原 dev 的受控时钟对照中，起点 `120.00000000000001` 使计算间隔为 `29.999999999999986`，原断言失败；起点 `120.0` 的精确间隔为 `30.0`，用例通过。托管运行未记录实际时钟值，不能确认这就是该次触发机制。
- 同一 PR 的独立 CI 偶发记录（不归因于 KP-210）：Gate `47619488670` 的 shard 4 job `145987098936` 中，`test_closed_actor_backlog_cannot_starve_an_open_graph` 的 `reconciled_open.wait(0.5)` 超时。精确 dev 通过，候选和 dev 的本地隔离重复各 30 PASS；同一 head 的失败作业单次重跑 job `145993154797` 也通过。#304 未改 PAC 时钟路径；根因 UNKNOWN。
- 2026-12-07 出现记录：dev 的 push gate `e2e74aee24`（run `47931495704`）的 pytest (1) job `147021095369` 再次出现，pytest 汇总 `1 failed / 9410 passed`；用例 `test_second_node_reads_first_nodes_conversation_only_after_an_explicit_join` 第 129 行同样是空集合（`AssertionError: assert 'c.vz3gqfa37ilunlhxjgovc6clqy' in set()`）。托管运行仍没有记录时钟值：失败输出只有断言与空集合，没有起点与计算间隔。同一 gate 的 pytest (4) 另有两条红，属于 #410 的 native 回归，不归因于 KP-210。
- 机制验证（2026-12-08）：缺陷在测试，产品不改。`test_two_node_conversation_reads.py` 的用例把时钟钉在 `swept_at + SWEEP_S`，并把这个值当成恰好一个扫描周期之后；产品的到期比较（`src/mobe/core/domain/messaging/conversations/document.py` 的 `ConversationDocuments.known_cells`，`now - swept_at >= sweep_s`）在浮点加法把和向下舍入时判为不到期，不扫描，下一行读到空集合。这样的起点落在 2 的幂之前 30.0 秒的带里（最小的一个是 16 到 32 秒那一段，比一个扫描周期窄；再往前的带比例不同）；从那一段起，带内起点有四分之一会触发（每个 binade 实测；带外各抽样 1280128 个点，无一触发）。例如 `120.00000000000001 + 30.0 = 150.0`，差为 29.999999999999986。只固定时钟起点、其余调用原用例的对照，在 dev `20605f4246` 上确定性复现：起点 `120.0` 时 20/20 通过，起点 `120.00000000000001` 时 0/20 通过。真实单调钟读数下，比例等于这些带占运行时长的份额乘以带内比例：运行 30 天的时钟约每 20541 次读取触发一次。产品影响：探针取 2^4 到 2^50 这 47 个 binade 各自的带，共 3008 个起点，钉住时刻不到期的 750 个在下一个可表示时刻全部到期，其后 64 个 double 也全部到期；所以最坏情况是某一次列表读取没有看到刚加入的会话，下一次读取即可见，不会晚一个扫描周期。更大的量级没有算。托管那次失败是否就是这个机制仍是推断，日志没有时钟值。
- 原决定（2026-12-08）：只改测试，断言不动。用例把时钟推到严格越过区间之后（`swept_at + SWEEP_S + 1.0`）；修复后两种起点各 20 次都通过（40/40）。不采用「加一个略小的数」：在 3008 个起点里有 2236 个，加出来的值与 `swept_at + SWEEP_S` 是同一个 double，并不更安全。不采用「把起点固定成 `120.0`」：那只是绕开，用例仍然假定和是精确的。

## KP-211 只改 `HOME` 跑 pytest，服务单元保护检查仍会枚举宿主账号的服务目录

- 决定：已修复（v0.5.5.5，#275）
- 核实依据：`217dcf60e4c1`（PR #275）改为无参注册 `ServiceUnitTripwire()`（`tests/conftest.py:773`），并在 `tests/support/runtime/environment.py:252-274` 仅对显式 `watch(home)` 夹具目录采样，不再经 `real_account_home()` 枚举宿主账号服务目录。

- 现象：在 POSIX 上，`tests/conftest.py` 注册 `ServiceUnitTripwire(real_account_home())`。`real_account_home()` 用 `pwd.getpwuid(os.getuid()).pw_dir` 而非 `HOME` 取账号目录。即使 `HOME`、`XDG_*` 和测试数据都指向临时目录，只要 passwd 指向宿主 home 且该目录可见，pytest 在会话开始、结束时仍会访问其中的 `.config/systemd/user` 和 `Library/LaunchAgents`。`--collect-only` 同样会触发会话钩子。
- 影响：保护检查枚举服务目录中的文件名，并对匹配的服务单元读取修改时间。这些是宿主用户级配置的元数据；没有证据表明此次检查读取过文件内容或改写过配置。向临时 `HOME` 写入测试结果不能证明这些元数据已隔离。
- 规避：在 Linux 上用非特权 bwrap 提供假 passwd 和假 home，不挂载真实 home。启动 pytest 前，在该环境内验证当前 UID 解析到假 home，保护检查只能看到假 home 中的测试单元。保留保护检查，不以关闭钩子规避问题。
- 依据：`tests/support/runtime/environment.py` 中的 `real_account_home()`、`service_unit_snapshot()`、`ServiceUnitTripwire.pytest_sessionstart()` 和 `pytest_sessionfinish()`；#244 第三轮后的本地隔离核查。
- 原决定：core-restructure 的候选让保护检查使用显式夹具 home。POSIX 保留描述符相对路径与禁止跟随符号链接的检查；Windows 枚举时持有组件句柄并使用 SDK 的 `FILE_FLAG_OPEN_REPARSE_POINT`。
- 实测：Windows 托管红验 `47496386253` 出现 15 项缺少 pywin32 常量的 setup ERROR。绿验 `47497506939` 为 15 PASS、6 项 POSIX 符号链接用例按预期跳过、零 ERROR。#275 首个 Windows smoke `47500269180` 五项作业均通过。
- 负责人：core-restructure 线。

## KP-212 `org.join` 不验证加入者的 OIDC 身份（加入证明已有端口，尚未接线）

- 决定：已分期（Org Cell C 片接线，依赖 UID 邀请栈）；接线前只把邀请发给可信设备；核实 2026-12-14
- 核实依据：`mint_org_join_proof`（`src/mobe/core/domain/cells/kinds/user/onboarding/credentials/mint.py:189`）与 `verify_org_join_proof`（`src/mobe/core/domain/cells/kinds/org/network/join/proof/proof.py:228`）仍无产品调用方，`sidecar/mobe-tailcat/internal/membership/runtime.go:526` 仍按自报 `s.Owner` 校验，`tests/daemon/org/test_org_join_identity.py:394` 的 xfail 仍在位，OIDC 加入证明尚未接线。

- 现象（行号按 dev `5eee8d9f28`）：
  - 加入证明两端都已实现，但没有产品调用方。成员端是 `mint_org_join_proof`（`src/mobe/core/domain/cells/kinds/user/onboarding/credentials/mint.py:183`；`IdentityCredentialService.mint_org_join_proof` 只是转发，本身也没有调用方）。权威端是 `verify_org_join_proof`（`src/mobe/core/domain/cells/kinds/org/network/join/proof/proof.py:228`）、`serving_principal`（`src/mobe/core/app/identity/org_join/principal.py:67`）和 `issuer_keys_source`（`src/mobe/core/app/identity/jwks/__init__.py:97`）。`src/` 里对它们只有定义、包内导出和文档引用。
  - `invite-redeem` 帧只有 `operationId` 和 `invite`（`src/mobe/core/edge/services/forwarding/membership/migration.py:181`）。Go 侧 `RedeemParams`（`sidecar/mobe-tailcat/internal/membership/types.go:170`）只有 `operationId`、`invite` 和 `clientPublicByServer`，没有证明字段。
  - 原来的 claims 检查 `validate_oidc_join`（`src/mobe/core/domain/cells/kinds/org/org_directory/invite.py:390`）还在，但只剩导出，没有调用点。
- 影响：权威端兑换邀请时，设备密钥是密码学绑定的：`sidecar/mobe-tailcat/internal/membership/operations.go:500` 要求帧里的 `clientPublicByServer[本端 serverPublic]` 等于对端的连接公钥。但同一处理中 `operations.go:462` 的 `s.Owner != invite.Owner` 比较的是发送方自报的 owner 字符串，没有绑定已验证的 OIDC 主体。因此真实 daemon 的 `org.join` 不登录也能成功，持有邀请的设备可以用邀请上的 owner 加入。`tests/daemon/org/test_org_join_identity.py:360` 的 xfail `test_another_identity_declaring_itself_the_invitee_is_refused` 记录的就是这个缺口：加入者的身份是自声明的。
- 规避：只把邀请发给可信设备。接线之前，邀请本身就是唯一的准入凭证。
- 原决定：已分期，不是遗漏。接线在 Org Cell 的 C 片：成员端 `org.join` 调 mint，证明分两跳写入帧，权威端 handler 调 `verify_org_join_proof` 和 `serving_principal`。C 片依赖 UID 邀请栈：旧式邀请没有 org 绑定和目标 uid，权威端没有可写入的 UID 席位；只接旧式邀请时，验签只能证明加入者在该 issuer 有有效登录，绑定不到 org、邀请或席位。接线后 mint 固定用客户端 `mobe`，本机登录的客户端必须与之一致，见 KP-272。
- 依据：上面列出的定义与调用点；`tests/daemon/org/test_org_join_identity.py` 的 xfail。
- 实测：E2E-025（`contract/e2e/run-tailcat-org-invite-join.py`）在 loopback 上不登录即可加入，PASS。staging 验收按现状记录：该提交上未实现已验证的加入身份。
- 负责人：Org Cell 线。

## KP-214 actor turn 内观测到的 9 处阻塞等待尚未做环分析

- 决定：`EffectLane.close` 位点已修复（已从基线删除）；其余位点已入 only-out 基线（4 行经 owner override 补录），环分析排在 KP-213 修复之后；核实 2026-12-14
- 核实依据：#535 消除了 `EffectLane.close` 的等待。`scripts/ci/actor-turn-waits-baseline.json:271` 起的 `sites` 中仍有 11 条理由引用本项，需逐一完成环分析。

- 现象：KP-213 CI 硬门的运行时守卫（`MOBE_TURN_GUARD=observe`，阈值 0.5 ms）在全量 pytest（2026-12-07，dev `d15844d4d8` 上的守卫分支，`-n 4`，42 份报告，438812 个 turn）中，在 actor turn 线程上观测到下列 7 处阻塞等待，`authority.py:276` 按 actor 分两行，共 8 行：
  - `src/mobe/core/app/state_persistence/authority.py:276`（`StatePersistenceAuthority._call`，`Event.wait`），actor `agent-registry-authority`，命中 1295 次
  - `src/mobe/core/app/state_persistence/authority.py:276`（同上），actor `cell-reconcile-*`，命中 116 次
  - `src/mobe/core/domain/cells/kinds/agent/state/read_port.py:194`（`AgentReadEffectPort._call`，`Event.wait`），actor `cell-reconcile-*`，命中 1 次
  - `src/mobe/core/app/processes/orphan_processes.py:871`（`OrphanProcessAuthority._call`，`Event.wait`），actor `harness-runtime`，命中 1 次
  - `src/mobe/core/domain/cells/kinds/org/network/status/__init__.py:84`（`BoundedProjection.result`，`Event.wait`），actor `org-cell-*`，命中 8 次
  - `src/mobe/core/edge/adapters/storage/replicated_spaces/composition/lifecycle.py:345`（`RuntimeLifecycle._ask_lifecycle`，`Event.wait`），actor `org-cell-*`，命中 34 次
  - `src/mobe/core/domain/messaging/inbox/actor/internal/projection.py:41`（`_SystemReply.wait`，`Condition.wait`），actor `presence`，命中 1 次
  - `src/mobe/core/engine/effects.py:340`（`EffectLane.close`，`Thread.join`），actor `dispatch-offers`，命中 1 次；关停路径，上限 1 s；审计 §2.5 之外新观测到的位点
- 补录（2026-12-08）：#450 的两次 CI（run `48019554483`、`48024407229`）运行时比对又观测到 4 行，均有上限，是上面那次全量运行漏记的：
  - `src/mobe/core/domain/messaging/dispatch/runtime/state.py:114`（`DispatchStateAuthority.call`，`Event.wait`，默认上限 5 s），actor `inbox-hold-refresh`，第一次分片 1 命中 1 次，第二次未出现
  - `src/mobe/core/domain/pac/actors/worktrees/git.py:105`（`_run` 内 `subprocess.run`，记为 `Popen.wait`，上限取 deadline 余量），actor `remote-workflow-authority`，两次分片 2 各命中 4 次
  - `src/mobe/core/domain/cells/kinds/agent/state/read_port.py:194`（`AgentReadEffectPort._call`，`Event.wait`，默认上限 5 s），actor `agent-registry-authority`，第一次分片 3 命中 1 次，第二次未出现；触发测试为 `tests/daemon/application/actors/harness_args_lifecycle/test_policy_reconcile.py::test_a_failed_apply_rolls_back_to_no_policy_without_reading_the_new_rules`（阈值 0 下命中 2 次）
  - 同一位点，actor `pac-graph-authority`，两次分片 3 命中 5 次与 6 次
  - 分片 3 全部 644 个文件在阈值 0 下跑了一次（记录任何时长的等待，CI 合并提交 `cf89cacf12`）：账本外只有上面后两行，触发测试是上面那个和 `tests/daemon/pac/authority/test_managed_owner.py` 的 13 个用例（共 15 次）；没有发现别的新位点。2 个需要真实 Pi SDK 的用例本地未运行（UNKNOWN）。
  - 漏记原因是时序：这些等待的时长贴近 0.5 ms 阈值（CI 记录的最长 0.57–2.2 ms），是否越过阈值随 CPU 竞争变化。本地对照（同一触发测试集，每组 10 轮）：阈值 0 时第 1、2、4 行每轮都到达；真实阈值下不限 CPU 时 10 轮中 1 轮记下，限 4 个 CPU 时 4–9 轮记下。播种运行执行了同样的 turn，只是那次没有越过阈值。贴近阈值的其他等待以后仍可能首次出现。
- 影响：每处都在 turn 线程上等另一方完成，均带超时（观测到的单次最长 0.273 s）。若被等的一方需要排回同一个 actor 或与它成环，等待会耗尽超时，turn 期间该 actor 的其他消息也被阻塞。目前没有证据表明这 9 处成环；也没有证据排除。
- 规避：首批 8 行与补录的 4 行已写入 `scripts/ci/actor-turn-waits-baseline.json`，理由为「已观测、环分析待做（KP-214）」（`effects.py:340` 另注「关停路径，上限 1 s」；补录的 4 行理由写明出处与上限，并带 owner override 行）。基线只出不进：这些位点可以消失，不能增长；新位点不能进入基线，除非 owner 强制合并并写 override 行。
- 依据：kp213 审计 §2.5；守卫汇总报告（`actor_turn_waits.py aggregate`/`runtime`）；2026-12-07 裁定 `effects.py:340` 并入本条。
- 原决定：环分析排在 KP-213 修复之后。KP-213 修复会改变 org turn 内的等待（A1、A2、A5），先修再分析，避免分析对象随修复变化。分析后逐行决定修复或保留，并更新基线行与本条目。
- 实测：上面的命中次数取自上述全量守卫运行。环分析未做（UNKNOWN）。
- 进度（2026-12-09，`EffectLane.close` 位点已修复）：
  - 新现象：gate `48252878346`（dev `799543a8d3`，`harness-runtime`，1 hit，1.16 ms）与 #489 gate `48194000449` 两次出现 `EffectLane.close`（`Thread.join`）；#518 的 `pytest(3)` 两次红（`orgfs-space-*-state`，`hits=3`）。
  - 两类根因：(1) `dispatch-offers`：`src/mobe/core/domain/messaging/dispatch/runtime/offers.py` 的 `_receive` → `_EffectLanes.acknowledge` 在 worker lane 排空时直接调 `lane.close(0.05)`，在回合线程内 join；(2) `harness-runtime` / `orgfs-space-*-state` 等随机 actor：回合线程分配内存触发 GC，终结器（`__del__` / `weakref.finalize`）在回合线程上调用完整 `close()`/`close_effects()`，进而进入 `EffectLane.close` 等阻塞等待。
  - 修法：(1) `EffectLane` 新增只发信号的 `stop()`（置 `_closed` 并唤醒，不 join），`close()` 保持原语义；`_EffectLanes.acknowledge` 改调 `lane.stop()` 并将退役 lane 移入 `_retired`，由回合外的 `_EffectLanes.close()` 统一 join；(2) 新增进程级终结器释放器 `src/mobe/core/engine/off_turn_release`（`release_off_turn`）：主线程就地同步执行以保留 `_fd_hygiene` 与 Windows 临时目录清理语义（native 与 reference 两种引擎的 actor 回合均不在主线程运行），非主线程经 `queue.SimpleQueue` 交由惰性启动的 daemon 线程顺序释放、异常记日志后继续处理、`os.register_at_fork` 重置子进程状态；将 `DaemonApplication` 的 3 处 `weakref.finalize` 以及 `FacadeEffects`、`BlobAuthority`、`OrgFsRuntime`、`OrgContextMesh`、`LarkAdapter` 的 `__del__` 统一经 `release_off_turn` 释放；(3) 从 `scripts/ci/actor-turn-waits-baseline.json` 删除 `dispatch-offers` / `EffectLane.close` 基线行。KP-214 其余位点状态不变。
- 负责人：org-cell 线（t2dp 协调）。

## KP-215 本机离开停在 `orgfs-pending` 后，重新打开的离开对话框预览被判过期，GUI 无法续完离开

- 决定：暂不修（读代码推出，未复现），排期待定；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/org/network/lifecycle/leave.py:361-364` 在 `orgfs-pending` 状态下仍对未确认预览抛 `REMOVAL_CONFIRMATION_STALE`。`gui/src/features/org/impl/api/org-request-api.ts:762-786` 仍仅在内存缓存 `operationId`、`gui/src/features/org/impl/domain/live-source.ts:218,663-668` 仍将该错误作失败处理，CLI `src/mobe/cli/commands/org/member/commands.py:222` 亦走同一预览确认链路，原对话框 `SettingsDialogs.tsx` 虽已随 `a6556b8a16` 删除，无法续完离开的底层缺陷仍在。

- 来源：本机离开的改动（提交 `fix: complete member org departure locally`）引入。行号按登记本条的提交。
- 现象：
  - 成员确认 `org.leave` 后，daemon 先把离开记录写成 `phase: orgfs-pending`，再调 `_finish` 丢弃本机副本（`src/mobe/core/domain/cells/kinds/org/network/lifecycle/leave.py:155-160`）。`_finish` 失败时（例如副本清理不可用，`leave.py:97-98` 抛 `unavailable`），或进程在两步之间中断时，记录停在 `orgfs-pending`。
  - 记录停在 `orgfs-pending` 时，不带确认的预览（`confirmed=false`）一律被判 `REMOVAL_CONFIRMATION_STALE`（`leave.py:136-139`）。只有同一节点带同一 `operationId` 和 `deviceIds` 的确认才会续完。
  - GUI 把预览返回的过期错误当作失败（`gui/src/features/org/impl/domain/live-source.ts:199-204`、`612-615`）。离开对话框的 `loadPreview` 只显示消息、不设预览（`gui/src/features/org/impl/dialogs/SettingsDialogs.tsx:374-382`），没有预览时确认按钮禁用（同文件 `:427`）。所以关掉对话框再打开，无法续完离开。
  - 不关对话框、直接再点确认，会带着原 `operationId` 再确认，可以续完。
  - 原 `operationId` 只存在 GUI 进程内存里（`gui/src/features/org/impl/api/org-request-api.ts:598`）。GUI 重启后，本地也没有可以再次确认的预览。
- 影响：
  - 离开没有完成，组织没有记入 `leftOrgs`。
  - 重新加入同一组织会被 `require_settled_departure` 拒绝（`leave.py:47-52`，由 `src/mobe/core/domain/cells/kinds/org/network/service.py:467` 在加入校验时调用）。
  - `mobe org leave` 同样先预览、再确认（`src/mobe/cli/commands/org/member/commands.py:145`）；按同一段代码推断，预览同样会被判过期，未实测。
  - daemon 重启后是否会续完这条离开记录：未核对（UNKNOWN）。
- 规避：确认失败时不要关对话框，直接再点确认。对话框已关掉时，目前没有经过验证的规避。
- 依据：上面列出的代码位置。本条由读代码推出，没有在真实 daemon 上复现。
- 原决定：暂不修（2026-12-08），排期待负责人决定。
- 实测：未复现（UNKNOWN）。
- 负责人：org-cell 线。

## KP-216 org join 重试用例偶发在重试之前就抛出 `not-a-member: supplier went offline`

- 决定：已修复（v0.5.5.6，#414）
- 核实依据：`2be9234b9f0e`（PR #414）在 `src/mobe/core/edge/adapters/storage/replicated_spaces/composition/state/sync.py:881,909-914` 用 `_supplier_offline_error` 按单次离线观测直接构造可重试错误并补回归测试。`fde019641dd0`（PR #414）将 `tests/daemon/orgfs/join/test_supplier_presence.py:156` 的 `join_timeout_seconds` 调为 `30.0` 去除真实时钟依赖，本次基线 均在位。

- 用例 `tests/daemon/orgfs/join/test_supplier_presence.py::test_org_join_retries_mid_page_presence_loss_without_half_joined_state[callbacks-incomplete-2]`。
- 现象：用例在第 142 行调用 `OrgNetworkService._join_with_retry`。预期是第一次 join 因 holder 中途离线而失败，注入的 `sleep` 被调用一次并恢复 presence，第二次 join 成功。实际上 `OrgFsError: not-a-member: supplier went offline` 直接从 `_join_with_retry` 抛出（经 `OrgFsRuntime._ask_lifecycle` 转抛），用例失败。日志只打印了错误码和消息，没有打印 `details`，所以 `reason` 字段未知。
- 依据：2026-12-07 #383（不改 `src/`）的 Gate `47812524576` 第 1 次尝试，`pytest (3)` job `146606332986`：本分片 1 failed、8076 passed。用 `--failed` 只重跑失败作业的第 2 次尝试通过。作业日志没有这条用例的耗时；JUnit 产物（分片 3，产物 `16056723890`）记录了它：这条用例用时 1.141 s，同文件其余 7 条为 0.081–0.179 s，第 2 次尝试（产物 `16059791546`）里同一条用时 0.109 s。
- 影响：目前只见于这条测试，CI 分片偶发变红。(b) 在生产路径上的影响为 UNKNOWN：窗口是同一次 join 里对同一 presence 的两次连续读取之间，已证明可达，未测量出现频率。#383 那次失败归于 (a)，见下。
- 结论（2026-12-07，两个候选机制都已查清）：
  - (b) 已由确定性测试证明，并已修复。`composition/state/sync.py` 的 `_fill_joined_space` 在拉取结束后发现 holder 离线时，原先调用 `_join_error`，它会再查一次 `_supplier_online(holder)`；两次检查之间 supplier 恢复在线，错误码仍是 `not-a-member`、消息不变，但不带 `reason: supplier-not-online`，`_join_with_retry` 把它当作不可重试并立即抛出。修复后该分支直接用第一次的观察构造可重试错误（`_supplier_offline_error`），不再查第二次；`_join_error` 只剩同步失败那条路径的调用，行为不变。新测 `tests/daemon/orgfs/join/test_join_error_classification.py` 把恢复注入两次检查之间，在未修复的代码上 20 次运行全部失败，修复后 20 次全部通过。
  - (b) 不能解释 #383 那次失败。更正：原先写的「`callbacks-incomplete` 这一类中断由 reader 的传输重建引起，重建可能在用例调用 `recover()` 之前自行完成」不成立。这条用例的测试支撑里没有让重建自行结束的来源：`StateNetwork.rebuilding` 只由用例的 `begin_rebuild` 和 `recover()` 改写，而 `recover()` 只在注入的 `sleep` 里运行，`sleep` 又只在第一次 join 抛出可重试错误之后才被调用。所以第一次 join 期间 presence 对所有 peer 恒为离线，不存在由离线变在线的翻转。
  - #383 的失败归于 (a)：用例的 `join_timeout_seconds=1.0`，`_join_with_retry` 遇到可重试的错误时，如果已过截止时间就原样抛出、不再 `sleep`；JUnit 记录的 1.141 s 大于 1.0 s。这是推断：失败记录只打印了错误码和消息，没有打印 `details`，`reason` 未知；依据是用时，以及同一用例在截止时间为 0 时抛出同样的错误且带 `reason: supplier-not-online`。
- 原规避与决定：暂不修，保留原断言；再次复现时查根因（2026-12-07 决定）。复现时先取 `details`（有没有 `reason`）和第一次 join 的耗时，前者区分 (b)，后者区分 (a)。不靠放宽断言或只加大超时来消除失败。
- 更新（2026-12-07，负责人裁定）：(b) 按上文修复。(a) 只改用例：`join_timeout_seconds` 由 `1.0` 改为 `30.0`。这条用例测的是重试分类与 join 之后的完整性，不是截止时间；`sleep` 是注入的，改大不增加任何实际等待，只是去掉用例对真实时钟（`time.monotonic()`）和 CI 负载的依赖。其余断言一字未改：仍然要求恰好重试一次，仍然检查完整性。这不违反「不靠只加大超时来消除失败」：被禁止的是用更大的超时掩盖产品问题，这里没有放宽任何断言，把 `_join_with_retry` 改成遇到可重试错误也直接抛出时用例照样失败。不为测试给产品代码注入时钟。生产路径上 (a) 的含义：真实的 join 慢于截止时间时不重试。这是既有设计语义，本条不改。
- 负责人：org-cell 线。

## KP-217 actor turn 静态扫描解不出经实例属性持有的端口调用

- 决定：已知限制，修法见正文；KP-213 门的运行时守卫部分兜底；核实 2026-12-14
- 核实依据：`scripts/ci/actor_turn_waits_ast.py:438-458` 的 `resolve_call` 自引入后未改，wiring receiver 与 `self/cls` 解析规则均限于 `len(parts) == 2`，仍解不出 `self._store.put_device(...)` 等经实例属性持有的三段端口调用。

- 现象：`scripts/ci/actor_turn_waits_ast.py` 的 `resolve_call` 按严格规则解析调用边。`self.method()`（两段）按所在类解析；wiring 的 receiver 提示只匹配两段拼写（如 `service.x`）。`self._store.put_device(...)` 这种三段调用两条都不适用；最后的按方法名猜测只在全树同名方法恰好一个时成立。端口加实现的写法天然有两个同名定义，所以这条边被当成解不出，丢弃。例：`src/mobe/core/domain/cells/kinds/org/network/service.py` 的 `OrgNetworkService._publish_into` 调用 `self._store.put_device(org, device)`。`put_device` 在 `org_directory/ports.py`（端口 `DirectoryStore`）和 `org/network/directory.py`（实现）各有一个定义，扫描图里没有 `_publish_into → put_device` 这条边。
- 影响：只经这类边可达的阻塞等待不会出现在静态可达集里。新增的这类等待静态门放行，判定不会失败。已有账本行不受影响：基线键 `(actor, path, function, primitive)` 不含路径，判定只比较键。KP-213 的 A2 代表路径就是这样的例子。A2 在账本里有两行，键为 `(org-cell-*, src/mobe/core/edge/adapters/storage/replicated_spaces/document/model.py, _facade_locked.<locals>.locked, helper:_wait_for_effect)` 和同一位置的 `helper:_submit_space_state`。扫描图里这两行有 4 个直接调用者在可达集中：`src/mobe/core/domain/cells/kinds/org/cell_actor/sync.py` 的 `_directory_roles`、`_org_meta_deleted`，以及 `src/mobe/core/domain/cells/kinds/org/cell_actor/sub_org.py` 的 `_read_meta`、`_is_member_confirmed_in_space`。从根出发的简单路径里，经过 `_publish_into`、`put_device` 或 `write_text` 的一条也没有。运行时真正的入口在静态图里不存在。
- 规避：KP-213 门的运行时守卫（每个 pytest 分片 `MOBE_TURN_GUARD=observe`）只看实际执行到的等待，不依赖静态解析。测试覆盖到的路径照样拦得住，没覆盖的仍会漏。评审触及 org network、org directory 等经 `self._<port>` 持有端口的代码时，人工核对被调方里有没有阻塞原语。
- 原决定：登记为已知限制，不在 KP-213 三层栈里修。修法：wiring 新增 `self.<attr>` 拼写的 receiver，按所在类加属性名匹配，指向实现类；head 侧同样要求每条 receiver 都能解析，解析不了就失败关闭，与现有 wiring 规则一致。修复时把 `OrgNetworkService._store` 这类已知属性补进 wiring，并加回归测试：`_publish_into → put_device` 这条边可达。
- 依据：KP-213 CI 硬门最终报告第八节（A2 代表路径）；t2dp 2026-12-07 裁定登记为 KP 条目，入 L3。
- 实测：在登记本条目的提交的树上，用 `scripts/ci/actor_turn_waits_ast.py` 的扫描图对上面两行各统计一次，结果相同：直接调用者 4 个（即上面列出的 4 个），从 19 个根出发的简单路径 131 条，经过 `_publish_into`、`put_device` 或 `write_text` 的 0 条。根数和路径数随代码变化，本条目依赖的是两点：这 4 个直接调用者，以及经过那三处的路径数为 0。修复未做（UNKNOWN）。
- 负责人：org-cell 线（t2dp 协调）。

## KP-218 OrgFS 远端准入契约测试 `_pair` 偶发 `no-holder-online`：首次 join 可能赶在 owner 的空间同步建立之前

- 决定：已修复（v0.5.5.6，#458）
- 核实依据：`7a07f1882558`（PR #458）在 `tests/daemon/orgfs/contracts/multinode/test_remote_admission.py:37` 与 `test_convergence.py:37` 的 `_pair` 中首次 join 前断言 `owner.runtime._mesh(space.space_id) is not None`，消除早于 owner 空间同步建立触发 `no-holder-online` 的时序窗口。

- 用例 `tests/daemon/orgfs/contracts/multinode/test_remote_admission.py::test_writes_of_a_member_removed_while_apart_do_not_change_the_owner[state]`。同一文件的 `test_a_read_only_member_cannot_change_the_owner_state[state]` 和 `multinode/test_convergence.py` 的 7 个用例经过同一种 `_pair`，有同样的风险。
- 现象：辅助函数 `_pair` 在 `owner.facade.create_space` 和 `invite` 之后立即调用 `member.facade.join`，这次 join 抛出 `OrgFsError: no-holder-online: no holder of the space is online`（经 `composition/lifecycle.py` 的 `_ask_lifecycle` 转抛），用例在写入和分区之前就失败了。
- 依据：2026-12-07 #415（不改 OrgFS）的 Gate `47940295532` 第 1 次尝试，`pytest (4)` job `147051966690`，头 `369092df9be1`：本分片 1 failed、9071 passed。
- 本地对照（2026-12-07，Linux 本机，dev `bf80fa7b0a`，隔离的 home、临时目录与网络命名空间，无代理变量，不写字节码）：整个文件（3 个用例，其中一个是 strict xfail）串行跑 20 遍，每遍 2 passed、1 xfailed，合计 40 passed、20 xfailed、0 failed；`-n 4` 跑 10 遍，合计 20 passed、10 xfailed、0 failed。失败的用例 30 次全部通过，没有复现。登记前另有一次本机对照，3/3 通过。
- 原因（2026-12-08 已证）：owner 回答成员 holder 查询所用的常驻空间同步，由 post-commit 网络效果（`document/coordinator/commit.py` 的 `_execute_network_effect` → `_mesh`）在 owner 的 lifecycle actor 上异步建立，`invite` 不等它。`_pair` 紧接着 join；owner 的同步还没建时，成员的 `sync_from` 立刻得到「supplier did not answer」，`_fill_joined_space` 抛出默认的 `no-holder-online: no holder of the space is online`，即 CI 的文本。与 KP-283、KP-230、KP-232 同类。
- 机制验证（2026-12-08，Linux 本机，每组整个文件串行，umask 0022，不写字节码，无代理变量；探针是仓库外的 pytest 插件，只在 owner 的 `_create_mesh_sync` 前睡 2.0 s）：CI 源码树（`369092df9b`）不注入 10 遍中 10 遍「2 passed, 1 xfailed」，注入后 10 遍中 10 遍「2 failed, 1 xfailed」；removed 用例的 E 行和整条帧 `:92 > :31 > model.py:301 > spaces.py:251 > lifecycle.py:467 > lifecycle.py:364` 10/10 与 CI 逐字一致；成员第一次查询得到「supplier did not answer」30/30，查询时 owner 的同步未建 30/30。dev `6b502332fa` 上注入 10/10 同样失败。同样的延迟只加在成员节点：10/10 全过。join 前先断言 owner 的同步已建、延迟不变：10/10 全过，余量为负 0/30。不注入时的自然余量（30 次 join）：min 0.009 s、median 0.011 s、max 0.023 s，没有负值。
- 修复验证（2026-12-08，基 `17a8c900d3`，同样的探针）：修复前 `test_remote_admission.py` 10 遍中 10 遍「2 failed, 1 xfailed, 2 warnings」，`test_convergence.py` 10 遍中 10 遍「7 failed, 2 warnings」，共 90 条 E 行，全是上面的 CI 文本，第一帧都是 `_pair` 里的 join（第 31 行）。修复（`7a07f18825`）后注入 10 遍中 10 遍「2 passed, 1 xfailed, 2 warnings」与「7 passed, 2 warnings」；不注入各 10 遍「2 passed, 1 xfailed, 2 warnings」与「7 passed, 2 warnings」。
- 影响：只影响 `multinode/` 下经过 `_pair` 的用例。产品行为符合设计：没有在线 holder 时，join 应当失败。
- 规避：修复后不再需要；修复前在 CI 上重跑失败的作业。
- 原决定：已修复（2026-12-08 裁定只改测试）。两个 `_pair` 在第一次 join 前先断言 `owner.runtime._mesh(space.space_id) is not None`，写法同 KP-283 修复后的 `members/test_members.py`；不改产品的 holder 查询语义，不靠放宽断言或加大超时。
- 负责人：org-cell 线。

## KP-219 离开已删除的组织时，离开预览请求就完成了本机离开，GUI 却显示报错

- 决定：暂不修（既有，读代码推出，未复现），排期待定；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/org/network/lifecycle/leave.py:368-370` 仍在确认校验前调用 `depart_deleted_org`，`src/mobe/core/domain/cells/kinds/org/network/lifecycle/deletion.py:648-653` 直接完成本机离开并返回无 `operationId` 的对象，`gui/src/features/org/impl/api/org-request-api.ts:576-586,762-765` 的 `leavePreview` 仍校验 `operationId` 非空并抛 `bad('leavePreview')`。

- 来源：既有，本机离开的改动之前就有这条路径。行号按登记本条的提交。
- 现象：
  - `leave_org` 在检查确认之前先调 `depart_deleted_org`（`src/mobe/core/domain/cells/kinds/org/network/lifecycle/leave.py:143`）。如果组织已有 `deleted` 标记，或者它的 tailnet 已关闭，这个函数直接把组织记入 `leftOrgs`，并返回不带 `operationId` 的 `{org, spaceId, phase: 'complete', reason: 'org-deleted'}`（`src/mobe/core/domain/cells/kinds/org/network/lifecycle/deletion.py:503-510`、`521-526`）。预览请求（`confirmed=false`）也走这条路径。
  - GUI 的 `leavePreview` 要求 `operationId` 等字段，缺字段时抛 `bad('leavePreview')`（`gui/src/features/org/impl/api/org-request-api.ts:519-529`）。用户看到的是报错，实际上本机已经离开。
- 影响：只在离开已删除、或 tailnet 已关闭的组织时出现。离开本身已完成，界面给出的提示却相反。`mobe org leave` 的表现未核对（UNKNOWN）。
- 规避：出现报错后刷新组织列表，以列表为准（未实测）。
- 依据：上面列出的代码位置。本条由读代码推出，没有在真实 daemon 上复现。
- 原决定：暂不修（2026-12-08），排期待负责人决定。
- 实测：未复现（UNKNOWN）。
- 负责人：org-cell 线。

## KP-220 pytest shard 1 在 99% 时超时，缺少四个用例的完成记录

- 决定：待核实
- 核实依据：`13d74a0afa8d`（PR #336，首个稳定版 `v0.5.5.6`）仅修复了后附 #265 与 `2026-12-06` 在 `test_orgfs_rebuild_catchup.py` 复现的 OrgFS supplier 索引锁环，原条目 #257 分片 1（`test_orgfs_holder_catchup.py` 与 3 条 `test_pac_restate.py`）及 #317 分片 4 的超时均无线程栈，实际挂点与根因未知。需复发时采集 worker 线程栈与卡死阶段日志核实。

- 现象：2026-12-05，#257 在 `2cf148c86d` 上重跑第 1 片，pytest 在 99% 时超过 3180 秒预算，退出码 124。中断 JUnit 记录了 8280 个完成 teardown 的用例（含 25 个跳过）及一个 `ci.gate::shard_interrupted` 错误。对照同 SHA 首次运行的 8284 个用例，缺少以下四个完成记录：
  - `tests/daemon/orgfs/presence/test_orgfs_holder_catchup.py::test_four_member_sequential_join_converges_by_announce_catch_up_without_f2`
  - `tests/daemon/pac/projection/test_pac_restate.py::test_flag_events_alone_restate_the_expected_flow`
  - `tests/daemon/pac/projection/test_pac_restate.py::test_live_notifications_table_equals_the_fold`
  - `tests/daemon/pac/projection/test_pac_restate.py::test_restatement_uses_only_the_event_stream`
- 影响：该片只能发布部分 JUnit，gate 报失败。日志无法定位挂在哪个用例、哪个 worker 或哪个执行阶段。
- 规避：保留两次尝试各自的 JUnit，按用例 ID 对照完成记录。上述四例在首次尝试及 `dev@b4e8290d1a` 均通过，在原 SHA 的隔离环境中与 transfer landing 一起复验为 5/5 通过。尚无稳定复现或已验证的预防措施。
- 原决定：待调查。复发时比对超时预算、退出码、缺失 ID 及 worker 日志。#257 由负责人按两次尝试的合并证据单次放行；首次失败的 landing 在第二次尝试通过。
- 依据：第 1 片首次 JUnit 产物 `15910392877`，重跑产物 `15918703245`。GitHub Actions run `47466784597`，第 2 次尝试的作业 `145556984594`。
- 负责人：core-restructure。

### 0.5.5.5 发布准备中的两次分片超时

#265 的提交 `28164d805439a2f9b823ac4652cecd767aeb8a14` 在 gate run `47519077504` 的两次尝试均以 124 退出。分片 1 首轮在 3,179 秒中断，8,851 项通过、15 项跳过。第二轮在 3,180 秒中断，8,854 项通过、15 项跳过。两份 JUnit 各有 1 个合成超时错误。与同一文件清单比对，`test_orgfs_rebuild_catchup.py` 分别有 10 和 7 项缺少完成记录。原始产物 ID 为 `15935086327`、`15936273624`。两次托管作业都没有留下线程栈，具体挂点 UNKNOWN。

在隔离候选上，该文件以默认调度运行 20 轮，400 项全过。将 CPython 线程切换间隔调为 10 微秒后，在候选和干净的 dev `f42835fa` 都捕获了同一对锁反向等待的现场。目录扫描进入 `facade.read_text` 时持有空间锁，调用 `supplier_allowed` 等待 supplier 锁。同步线程持有同一把 supplier 锁，安装 `facade.watch_meta` 时等待该空间锁。对两个线程的锁对象比对，在同一进程的两次采样中均相符。该锁环会阻塞并发的 OrgFS 目录读取和同步，尚未验证用户侧的规避措施。这个本地复现与两次托管超时分别留证，#257 的具体挂点仍待调查。

由 core-restructure 和 OrgFS 维护者跟进锁顺序、回归测试及修复。发布执行人保留 #265 两次 FAIL，并对正式候选单独记录 CI。负责人的本次发版裁定允许候选 CI 红，正式发布仍须遵守静态门禁和审批。

### #317 固定 head 的分片 4 超时

#317 在固定 head `2160a5f5` 的 gate run `47635192397` attempt 1 中，分片 4 job `146036603697` 以 full 模式运行 627 个文件，超过 3150 秒预算并以退出码 124 中断。JUnit 产物 `15983283721` 记录 7975 PASS、24 skipped、0 个断言失败，另有 1 个合成 `ci.gate::shard_interrupted` error；三条 Windows、Linux、macOS 路径回归均 PASS。对照 dev `fd8814dd` 的 gate run `47633214291` 及其 PASS JUnit 产物 `15981177732`，四个在 dev 通过的用例在中断 JUnit 中缺少完成记录：

- `tests/daemon/orgfs/presence/test_orgfs_holder_catchup.py::test_four_member_sequential_join_converges_by_announce_catch_up_without_f2`（与 KP-220 原记录重合）
- state DB 的 `test_open_waits_for_in_process_close_without_replaying_sql[read]`
- 同用例的 `[transaction]` 参数
- `test_read_body_remains_concurrent_with_in_process_writer`

#317 仅修改 wheel workflow 及其回归测试，这些路径无 diff。按仅重跑失败作业一次的授权，同一 head 同一 run 的 failed-jobs-only attempt 2 已 PASS，分片 4 job `146052814683` 的 JUnit 产物 `15984925186` 记录 8004 条、25 skipped、0 error、0 failure，三条新回归与上述四个用例均 PASS。保留 attempt 1 的 FAIL 与原始附件；没有线程栈，托管首次挂点与根因仍为 UNKNOWN。

### 2026-12-06 dev push 的 shard 2 超时

- Gate `47667016251` 的 job `146137210881` 在 99% 后约 40 分 32 秒无输出，超过 3,179 秒预算并以 124 退出。提交 `6db1b5c5904ae1008b4ab179b2ab9b8107003aa6` 和直接父提交的 PASS Gate `47664071964` 使用相同的 630 个分片文件、9,603 个执行 ID 和相同的 collection digest。事故 JUnit `15997102559` 有 9,593 个完成 teardown（含 22 个 skip）和一个中断记录。对照 JUnit 另有一个模块级 collection skip，不计入执行 ID。
- 缺失的十个执行 ID 全部是 `tests/daemon/orgfs/presence/test_orgfs_rebuild_catchup.py` 的末尾。`--dist=loadfile` 按文件分配，前十项均完成。首个未完成用例为 `test_four_member_sequential_join_earliest_joiner_converges_without_restart[0]`。没有托管阶段日志或线程栈可确定实际阻塞点。
- #265 第一轮的缺失集合与本次逐 ID 一致。#265 第二轮完成了三个四成员参数，首个未完成用例为 `test_concurrent_joiners_converge_on_each_other_by_anti_entropy[0]`。在本次 dev 的隔离重放中，把 CPython 线程切换间隔调为 10 微秒，第二轮首个未完成用例出现空间锁与 supplier 锁反向等待。#257 缺失的是不同的四成员用例和三个 PAC 用例，旧四成员用例在本次 shard 1 通过。三个托管现场均缺少线程栈，具体阻塞点仍为 UNKNOWN。
- 修复候选移除 supplier 索引缓存安装 meta watch 的反向加锁边。索引继续按目录的 meta/tree vectors 失效，扫描在缓存锁外完成。新增回归在原 dev 的 `watch_meta` 路径触发锁顺序断言，修复后通过，并验证新增设备行使索引刷新。

## KP-221 Agy 1.5.25 的 ACP 会话未列出或接受自定义 Gemini 模型

- 决定：保留启动前拒绝，待 ACP 支持；核实 2026-12-14
- 核实依据：`src/mobe/core/runtime/agent/model_binding/logical.py:61-62` 对 Agy 逻辑模型绑定仍显式拒绝。要验证上游能力变化，需复查 ACP 列举和选中结果。

- 现象：2026-12-06，在隔离 home 中按[官方设置文档](https://antigravity.google/docs/settings/#custommodelsconfig-and-gcp)配置 `modelProvider=gemini`、测试用 API Key、回环端点和 `gemini-api://<base_url>/models/group/work` 后，`agy acp` 完成认证和 `session/new`。返回的 25 个模型中没有自定义项。`session/set_config_option` 与 `session/set_model` 对列表内原生模型都成功，对自定义项均返回 `-32602`。
- 实测边界：分别以完整 HTTP URL 和 host:port 填写 `<base_url>`，分别用别名和完整模型标识作为 `customModels` 的键，四组结果一致。单独向 Magpie `0.1.5692` 的 `/v1beta/models/group/work:generateContent` 发送 Gemini 请求，固定本地合成上游收到调用，网关返回 HTTP 200 且 `candidates[].content.parts[].text` 含预期回复。此项只证明非流式协议转换，不是 DeepSeek 真实 turn。
- 影响：无法在已测 ACP 会话中确认选中该逻辑模型；Agy 的真实 DeepSeek 首轮及恢复 BLOCKED。普通 CLI、TUI 或其他版本不能据此判定。
- 原规避与决定：保留 D3 的启动前明确拒绝 `MODEL_COMBINATION_UNSUPPORTED`，不静默切换到原生模型；需要逻辑绑定时使用已验通的 Claude、Codex 或 Pi。待 ACP 能公开列出并选中该项，再接入投影并重跑真实首轮与同会话恢复。
- 负责人：Magpie 接入线。

## KP-222 home lease 续租诊断用例偶发在首次 claim 时超时

- 决定：已修复（v0.5.5.6，#495）
- 核实依据：`faa123a381a1`（PR #495）将 `tests/daemon/home/test_home_lease_renewal_diagnostics.py:10-25` 改为使用 `manual_schedulers` 与固定 `monotonic_clock` 驱动续租与到期回调，消除首次 `claim()` 受真实墙钟波动超时的问题。

- 用例 `tests/daemon/home/test_home_lease_renewal_diagnostics.py::test_stalled_file_renewal_reports_io_stage_at_original_fence` 使用 30 ms 的 keepalive。#341 gate `47690496083` 首轮第 4 分片在 `owner.claim()` 抛出 `TimeoutError: home lease expired before claim settled`，尚未执行续租 I/O 阶段的断言。同一提交重跑失败作业通过。
- 同机对照使用精确提交、相同解释器、依赖与 native 引擎，整批持重测试互斥锁，设置 `umask 0022` 和 `-p no:randomly`。每轮两侧各启一个 pytest 进程并使用独立的 HOME、XDG 和临时目录，奇偶轮交换先后顺序。D6 `08cbb9d90c` 为 20/20 通过（失败率 0%），基线 `1955a9964c` 为 19/20 通过（失败率 5%），基线第 3 轮在同一处报同一异常。此前探索批次候选 1/4 失败、基线 0/5 失败，单独计数。
- 原影响与决定：该用例可以在验证续租之前导致 CI 分片失败。基线已有相同现象，具体触发延迟的原因待查。保留原 TTL、断言和租约实现。再次发生时保留初始 claim 的时序和失败日志，在原 SHA 重跑失败作业并与基线对照。
- #495 的第 3 分片在初次 claim 再现同一超时（run 48221253885）。诊断测试现使用受控的租约时钟，等待续租 I/O 进入后触发原定到期回调，并校验续租与到期的调度间隔。
- 跟踪负责人：Magpie 接入线（#341 发现并登记）。

## KP-223 跨设备模型服务授权依赖 Magpie 授权方在转发路径上严格鉴权，撤销与到期能否生效未证明

- 决定：已过时（授权改由服务授权机制负责，#384、#476）
- 核实依据：2026-12-07 负责人裁定废弃“依赖 Magpie 授权方转发路径 key 鉴权”前提，改以 mobe `service grant` 与 sidecar 准入集合作为唯一授权边界。`a3110b890945`（PR #384）与 `1b4fd4a174e0`（PR #476）已合入按 `model-gateway` kind 准入与到期/撤销清退实现。

- 现象与依据：D4（跨设备模型服务授权）计划让接收方经服务映射，把模型请求转发到授权方暴露的 Magpie 端口，授权方本机的 sidecar 再从回环地址连接 Magpie。2026-12-03 的历史隔离探测在 Magpie 0.1.4708 上测得四组结果：
  - 有效的 scoped caller key 请求越权模型，回环上同样返回 403；
  - 已禁用或已删除的 key 发纯回环请求，仍返回 200；
  - 同样的 key 走带转发头的非回环认证路径，返回 401；
  - 已过期或被 issuer 拒绝的 key，在任何路径上都返回 401。
  上游 [v0.1.4777 `internal/gateway/lan.go`](https://github.com/yetone/magpie/blob/v0.1.4777/internal/gateway/lan.go) 的源码表明，回环客户端可以使用任意 token，包括已失效的具名 key；只有非本地的未认证请求才统一返回 401。
- 2026-12-07 复测，Magpie 0.1.5861：使用上游发布的 linux-amd64 CLI，SHA-256 与发布记录一致；隔离 HOME 与端口，配假上游，不接触生产网关。
  - **纯回环**（请求不带转发头）：仍接受任意 token。无 key、未知或占位 token、已禁用或已删除的 key 都返回 200；已失效的 key 也不再受原模型范围约束，请求越权模型同样得到 200。只有有效 key 请求越权模型返回 403，已过期的签发 key 返回 401。
  - **回环上带转发头**（`X-Forwarded-For` 等）：按来自另一台机器处理。
    - 未开启共享时，一律返回 403。
    - 开启共享（设置项 `lan`），并用 `MAGPIE_ADDR` 把监听固定在 127.0.0.1（实测监听没有扩大）后：有效 key 返回 200，越权模型返回 403；无 key、未知或占位 token、已禁用或已删除的 key 都返回 401，过期 key 返回 401。
    - 源码显示，设置 `MAGPIE_TRUST_PROXY=1` 会关闭这一判定。
  - **PROXY protocol v2**：不解析。带 v2 头的连接一律返回 400。
  - **两机**：授权方为 Linux，调用方为 macOS，经 tailnet 访问。三种转发进程均为 Python 替身，不是 mobe sidecar：
    - 原样 TCP 转发（现行 sidecar 的方式）：结果与纯回环相同，调用方不带 key、或用已撤销的 key，都能调用任意模型；
    - TCP 转发并在流前写 PROXY v2 头：全部 400；
    - 逐请求注入 `X-Forwarded-For` 的 HTTP 转发：结果与上面的严格路径相同，禁用或删除 key 后，下一次请求即返回 401。
  - **签发 key**：用 `gateway-key issue --ttl` 签发（1 分钟到 30 天），到期后在所有路径上返回 401。列表显示为 expired，配置里保存到期时刻。
  - 源码 [v0.1.5861 `lan.go`](https://github.com/yetone/magpie/blob/v0.1.5861/internal/gateway/lan.go) 的 `lanGuard`、`local`、`proxied` 与上述结果一致。
  - 未测：撤销对进行中的流式请求的影响；开启共享但未固定 `MAGPIE_ADDR` 的情形（源码显示会监听 0.0.0.0）。
- 影响：经原样 TCP 转发到达的流量，在授权方 Magpie 看来是回环请求。这时问题不只在撤销：调用方不带 key 就能越过 key 的模型范围；撤销或禁用后，旧 key 照样能用授权方的模型和额度。接收方删掉托管 provider 或关闭映射，只能证明接收方自己完成了清理。签发 key 到期在所有路径上都生效。综合来看，经现行转发路径，模型服务授权既不能保证范围，也不能保证撤销。普通服务授权不受影响，其两机验收见 KP-175。
- 规避（关闭前）：不发布跨设备模型授权。每台设备各自录入自己的模型凭据，本机模型功能不受影响。
- 原决定：BLOCKED，属上游依赖（协调者，2026-12-07）。mobe 不为通过此项而增加替代转发路径或本地鉴权补丁。D4 先做不依赖上游的部分：暴露的 kind 声明、grant 文档版本，以及接收方的活动映射与托管 provider 归属恢复。关闭条件满足前，模型分支不发布，E2E-033 的模型分支保持 BLOCKED。需要上游提供的接口与行为另行整理，由负责人决定如何向 Magpie 上游提出。
  2026-12-07 复测后出现一条候选路径：授权方 Magpie 开启共享并把监听固定在回环；mobe 对模型服务改用逐请求注入转发头的 HTTP 转发，不再原样转发 TCP。这条路径有三个问题：要改授权方 Magpie 的全局配置；依赖的转发头判定上游没有承诺为契约；与上文“不增加替代转发路径”的决定冲突。协调者已于同日裁定不采用，状态维持 BLOCKED。需要上游提供什么，由负责人决定是否向上游提出：把“带转发头即视为非本地”写成承诺的契约，或者提供一个不依赖共享的严格入口。
- 原关闭条件（已由下文负责人决定取代，不再要求授权方 Magpie 拒绝旧凭据的证据）：授权方与接收方各在独立的测试环境中运行，经实际交付的服务转发路径验证以下各项：
  - 授权范围内的调用成功，超出范围的调用被拒；
  - 撤销和到期分别验证，各自取得授权方拒绝旧凭据的脱敏证据；
  - 另外独立核对接收方的托管 provider 和活动映射均已清退；
  - 记录 Magpie 版本、结果，以及对应 origin 的非秘密关联标识。
  缺少授权方证据时，本条保持 BLOCKED。
- 关闭（负责人决定，2026-12-07，经协调者转达）：模型服务的授权由 mobe service grant 机制负责。谁能用，就是谁持有有效 grant；撤销就是撤 grant，暴露方停止向该接收设备转发（准入集合不再含它的公钥）。Magpie 的 key 与身份防御不作为授权边界，不依赖 Magpie scoped key，也不需要上游约定，因此不再向上游提出任何需求。上文逐请求注入转发头（`X-Forwarded-For`）的 HTTP 转发，负责人认可可用，但本轮不采用，因为它要改授权方 Magpie 的全局配置。
  - 依据：上文复测表明，在原样 TCP 转发路径上，Magpie key 本来就不构成边界；而 grant 的准入与撤销由暴露方的 sidecar 准入集合执行，不经过 Magpie。这条执行路径与普通服务授权相同，普通服务的两机验收见 KP-175。
  - 已知后果（负责人接受）：
    - grant 持有者可以使用该网关暴露的全部模型，不受 Magpie key 的模型范围约束；
    - Magpie 侧的用量与额度按授权方自己的身份记账，不区分是哪台接收设备调用的；
    - 随 grant 下发的凭据不是访问边界：撤销后接收方失去准入、无法再经转发到达该端口，凭据本身在授权方回环上是否仍有效与此无关；
    - 撤销对已建立的连接与进行中的流式请求的影响未测（UNKNOWN），由 E2E-033 的模型分支取证。
  - 后续：D4 模型分支解除阻塞。grant 文档不升版本：对 `model-gateway` 暴露照普通服务签发 grant，文档在 v1 内以可选的 `service.kind` 记录种类，grant 只对同种类的暴露生效（D4 slice 2）。E2E-033 的模型分支照常执行，验证授权范围内调用成功，以及撤销、到期后接收方被拒、托管 provider 与活动映射清退。
- 负责人：Magpie 接入线（D4）。

## KP-224 grant 与 unexpose 并发时，grant 可能在撤销之后写入并在同 kind 重新暴露后生效

- 决定：暂不修（读码推断，未复现）；unexpose 后按端口核对 grant；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/service_grants/service.py:263,315,433` 的 `grant()` 在 `lookup_exposure` 与 `put_service_grant` 之间仍无与 `unexpose` 共用的互斥锁，`src/mobe/core/domain/cells/service_grants/enforcement/wiring.py:201,260` 在移除暴露后调 `forget_port`，并发窗口仍在。

- 现象（读码推断，未复现）：`service.grant` 先经 `lookup_exposure` 确认端口已暴露，再读组织目录、写 grant 文档，两步之间不持有与 `network.unexpose` 共用的锁。若同一端口的 unexpose 恰好在这两步之间完成（移除暴露、`revoke_all_for_port` 撤销当时已有的 grant），之后写入的新 grant 不会被撤销，unexpose 的 `unrevoked` 里也看不到它。
- 影响：端口未暴露期间，这份 grant 不会使任何设备获得准入。端口以相同 kind 再次暴露时（例如同 kind 换 target），派生会把它推入准入集合，接收方随即可以连入新目标。以另一种 kind 暴露时，D4 slice 2 起按 kind 准入，它不生效。
- 同类、已修：unexpose 中 `revoke_all_for_port` 失败的 grant 以前只记日志，现在逐条列在 `network.unexpose` 的 `unrevoked` 中，`mobe org service unexpose` 会打印出来并提示如何撤销（D4 slice 2）。这些 grant 在被撤销前，同样会在同 kind 重新暴露后生效。
- 规避：unexpose 之后、以同一 kind 重新暴露同一端口之前，用 `mobe org service grants --port <port>` 核对仍有效的 grant，并用 `mobe org service revoke <grantId> --org <org>` 逐条撤销。
- 原决定：暂不修，只登记（协调者 t1rd，2026-12-07）。要修，需要让 grant 写入与同端口 unexpose 串行，或在写入后复查暴露仍在、kind 未变；这会改动两条路径的加锁顺序，不在 D4 slice 2 的范围内。
- 依据：`src/mobe/core/domain/cells/service_grants/service.py` 中 `grant()` 的暴露查询与 `put_service_grant` 之间没有 unexpose 的互斥；`enforcement/wiring.py` 的 `unexpose_port` 只在移除成功后调用 `forget_port`，后者调用 `revoke_all_for_port`。
- 负责人：Magpie 接入线（D4）。

## KP-225 Windows 上 mobe 不能替用户启动 Magpie

- 决定：已接受的限制（[设计第 17 条的修订](../design/provider-magpie-2026-11-27.md#windows-open-magpie)，2026-12-25）。已经打开的 Magpie 可以使用（#2821）。
- 核实依据：`src/mobe/core/edge/adapters/provider/magpie/service.py` 的 `_catalog()` 先连接正在运行的网关，连不上或超时，并且 `user_service_manager()` 为 `None` 时才报 `service_manager_unavailable`。读码确认，未在 Windows 上实测；核实 2026-12-25。

- 现象：Magpie 没有打开时，`user.provider.*`（`mobe provider` 命令）返回 `SERVICE_UNAVAILABLE`，绑定逻辑模型的成员在校验或启动准入时以 `SERVICE_UNAVAILABLE`（`gateway-unavailable`）被拒。命令、`mobe doctor` 和界面都会提示怎样打开。macOS 和 Linux 上 mobe 会启动 Magpie 的后台服务，Windows 上不会。
- 上游原因（读 Magpie 0.1.7481 的源码和说明，未运行）：说明写明 Windows 上 “not a service”，`magpie daemon` 返回不支持。`magpie autostart on` 写当前用户的 Run 注册表项，只在登录桌面时打开应用，并且需要带界面的 Magpie 应用。Windows 上不另设文件权限，依靠用户目录继承的权限。
- 影响：仅 Windows。用户要自己打开 Magpie 并保持打开。
- 规避：打开 Magpie 应用，或在终端运行 `magpie serve` 并保持打开。想在登录时自动打开，运行 `magpie autostart on`。
- 原决定：暂不修（设计第 17 条，2026-11-27），当时连已打开的 Magpie 也不使用。2026-12-25 由上面的决定取代。Magpie 在 Windows 上有后台服务之后，再扩展 `user_service_manager()`。
- 依据：`tests/core/edge/adapters/provider/magpie/test_lifecycle.py` 里没有服务管理器的几条用例；`src/mobe/core/runtime/agent/model_binding/logical.py` 的 `gateway-unavailable` 拒绝；Magpie 源码 `internal/daemon/daemon.go` 与 `docs/reference.md`（0.1.7481）。
- 负责人：Magpie 接入线（provider-magpie）。

## KP-230 OrgFS 加入失败后查询偶发返回 `no-holder-online`

- 决定：已修复（v0.5.5.5，#294）
- 核实依据：`c8f273266b02`（PR #294，合并提交 `281dafc403aa`）在 `tests/daemon/orgfs/runtime_state/join_crash/test_join_tail.py:283` 首次 join 前调用 `owner.sync(space_id)` 等待 owner 查询处理器就绪，保留 `not-a-member` 断言。

- 测试 ID：`tests/daemon/orgfs/runtime_state/join_crash/test_join_tail.py::test_a_failed_join_leaves_no_sync_registered`。
- 现象与影响：#285 run `47525459272`，pytest (1)，job `145690913618`。加入失败后，用例期望 `not-a-member`，实际得到 `no-holder-online`，导致该分片失败。
- 对照：在 PR 提交 `34109d49be` 和对应 `dev@bae8fd1333` 各用独立临时目录，仅运行本次失败的三个节点，两次均为 `3 passed`。
- 历史规避：在同一提交重跑失败的 pytest (1) 作业一次，保留两次失败节点清单。
- 状态：已修。#294（`281dafc403`）在首次 join 前用 `owner.sync` 等待 owner 的查询处理器就绪，保留 `not-a-member` 断言。延后异步注册时旧断言复现 `no-holder-online`，同一受控时序下修正版通过；无强制调度 50/50 PASS，托管 Gate `47539034925` 通过。
- 负责人：core-restructure。

## KP-231 Org Cell 回收测试偶发仍能在快照中看到 actor

- 决定：已修复（v0.5.5.5，#294）
- 核实依据：`c8f273266b02`（PR #294，合并提交 `281dafc403aa`）修改 `tests/daemon/org/cell_actor/test_actor_retirement.py:35` 用例，等待原 generation 空闲后再显式 prune 并检查快照与 native key，消除回执早于 native 结算的竞态。

- 测试 ID：`tests/daemon/org/cell_actor/test_actor_retirement.py::test_prune_leaves_request_between_lookup_and_admission`。
- 现象与影响：#285 run `47525459272`，pytest (3)，job `145690913701`。请求已返回，随后检查回收结果时，`registry.snapshots()` 仍含 `group-acme`，导致该分片失败。
- 对照：在 PR 提交 `34109d49be` 和对应 `dev@bae8fd1333` 各用独立临时目录，仅运行本次失败的三个节点，两次均为 `3 passed`。较早的 #285 run `47519041417` 首轮也出现该节点，同一提交重跑通过。
- 历史规避：在同一提交重跑失败的 pytest (3) 作业一次，保留两次失败节点清单。
- 状态：已修。#294（`281dafc403`）保留成功回执可以早于 native 结算的语义，测试等原 generation 空闲后显式 prune 并检查 registry 快照与 native key。受控暂停在同一断言复现旧失败，修复后同一时序通过，结算后的下一次 prune 有正向对照；无强制调度 50/50 PASS，托管 Gate `47539034925` 通过。
- 负责人：core-restructure。

## KP-232 OrgFS 重启后邀请成员的集成测试偶发报 `no-holder-online`

- 决定：已修复（v0.5.5.5，#294）
- 核实依据：`c8f273266b02`（PR #294，合并提交 `281dafc403aa`）在 `tests/daemon/orgfs/mesh/test_orgfs_p1_integration.py:131` 首次 join 前调用 `owner.sync(space.space_id)` 等待 owner 处理器就绪，保留重启与写入断言。

- 测试 ID：`tests/daemon/orgfs/mesh/test_orgfs_p1_integration.py::test_restart_file_first_then_invite_preserves_member_writes_everywhere`。
- 现象与影响：#285 run `47525459272`，pytest (3)，job `145690913701`。用例在执行重启之前，第一次 `third.fs.join` 抛出 `OrgFsError: no-holder-online: no holder of the space is online`，导致该分片失败。
- 对照：在 PR 提交 `34109d49be` 和对应 `dev@bae8fd1333` 各用独立临时目录，仅运行本次失败的三个节点，两次均为 `3 passed`。
- 历史规避：在同一提交重跑失败的 pytest (3) 作业一次，保留两次失败节点清单。
- 状态：已修。#294（`281dafc403`）在第一次 `third.fs.join` 前用 `owner.sync` 等待 owner 的处理器就绪，保留重启和后续写入断言。延后异步注册时旧测试复现失败，同一受控时序下修正版通过；无强制调度 50/50 PASS，托管 Gate `47539034925` 通过。
- 负责人：core-restructure。

## KP-233 签名打包中断测试在发送 SIGINT 后等待脚本退出超时

- 决定：已修复（v0.5.5.5，#299）
- 核实依据：`089f1de5e6cb`（PR #299）修复 `tests/tooling/release/shell/candidate/signed/test_signed_collect.py:147` 夹具，先安装 SIGINT 处理器并确认 sleep 子进程已进入睡眠再写就绪文件，同时补充超时进程组诊断。

- 测试 ID：`tests/tooling/release/shell/candidate/signed/test_signed_collect.py::test_an_interrupt_during_a_smoke_leaves_the_signed_work_marked_unfinished`。
- 现象与影响：#297 的两个提交在 pytest (4) 的该节点超时，等待脚本退出超过 30 秒。作业分别为 `47541606046/145740880319` 和 `47543863256/145755322242`（attempt 2）。旧日志只记录了测试发出 SIGINT，没有记录模拟 smoke 是否收到。
- 依据：旧夹具先创建就绪文件，再执行 `sleep 60`。在隔离测试中暂缓执行真正的 sleep，可以观察到就绪文件已存在。相同时序下，修正后的夹具等到子进程实际进入睡眠才公布就绪，随后记录一次 SIGINT。历史 CI 失败时的进程状态未知。
- 修复与排查：模拟 smoke 安装 SIGINT 处理器，核对 sleep 子进程的状态后才通知测试。超时信息记录打包进程、同组子进程的状态、已发送信号和模拟 smoke 实收的信号。复发时保留这些信息及作业编号，用本条测试 ID 单独复验。原有 30 秒退出期限和签名产物断言保留。
- 负责人：hc-next。

## KP-234 并发 `agent start` 不同 agent 时误报 `AGENT_VERSION_CONFLICT`

- 决定：已修复（v0.5.5.6，#363）
- 核实依据：`221530b2d70b`（PR #363）将 agent 快照 CAS 改为按目标 agent 存量字段比较（忽略 `last_active_at_ms`）而非全域版本，并新增 8 路并发回归 `tests/daemon/application/actors/snapshot_swap/test_concurrent_snapshot_swap.py`。

- 测试 ID：`tests/daemon/application/actors/snapshot_swap/test_concurrent_snapshot_swap.py`。
- 现象与影响：同一 daemon 上并发 `agent start` 不同的 agent 时，部分请求返回 `AGENT_VERSION_CONFLICT`（"codex session '…' could not update the agent snapshot"）。返回失败时 worker 已经在运行，`message targets` 中为 online，但 `agent list` 的 `lastSessionId` 为 null，因此调用方看到假失败，native session 记录也丢了，影响之后的 resume。隔离 daemon 加 fake codex 复现：8 个 agent、8 线程并发启动，ok=6、conflict=2；同样 8 个串行启动，8/8 ok。脚本、PAC 批量派单与 GUI 多开都可能触发。
- 依据：启动成功后，`_record_native_session` 用 `AgentRegistryView.compare_and_swap` 写入 `last_session_id`。该方法以 agent 域的全局版本作 `expected_version`：从读取版本到域应用更新之间，任何其他 agent 的写入都会让本 agent 的交换被拒。
- 历史规避：S8b 把 E2E-021 迁移到 `agent start` 的过程中，改为逐个串行启动 65 个成员，总时限由 240 秒提高到 420 秒。
- 状态：已修。快照交换改为按 agent 判定：更新命令携带调用方期望的快照，域在应用更新时与存量 agent 比较（忽略 `last_active_at_ms`），不再使用全域版本；同一 agent 的较晚写入仍会拒绝交换并保留该写入。回归测试在命令边界注入其他 agent 的写入，并让 8 路并发启动在快照写入前汇合于 barrier；修复前 2 例失败（8 路中有 `AGENT_VERSION_CONFLICT`），修复后通过。E2E-021 的串行规避随 KP-235 修复撤销，恢复 8 路并发启动。
- 负责人：hc-next。

## KP-235 在线成员越多，`agent start` 结算越慢，并发启动触发背压

- 决定：已修复（v0.5.5.6，#373）
- 核实依据：`590bfbea7169`（PR #373，配测试 `2b1e1aaf047d`）在 `src/mobe/core/app/composition/cells/agents.py:187` 新增 `reconcile_changed`，agent 变更监听器仅增量 reconcile 被指名 agent，消除 O(n²) 结算退化与并发背压。

- 现象与影响：KP-234 修复后，E2E-021 迁移版在同一 daemon 上 8 路并发 `agent start` 65 个成员（fake codex，headless）。daemon 大致逐个结算启动，单次结算时间随在线成员数增长：前几个约 0.7 秒，约 48 个成员时 8 路并发单次 10–29 秒，超过 CLI 默认 30 秒等待。约 50 个成员时出现 `PORT_OVERLOADED`（"agent command admission is overloaded"）或 `SUBMIT_OUTCOME_UNKNOWN`（reservation 提交 2 秒超时）；后者的启动之后仍会完成，例如某成员约 24 秒后才 connector-ready，调用方看到的是未知结果而不是失败。同一场景串行启动 65 个成员约 140 秒，3/3 通过。成员较多的批量派单与脚本并发启动都会受影响。
- 依据：隔离 daemon 的 `daemon.jsonl` 中 `daemon.lifecycle.operation.settled` 的 `elapsedMs` 随成员数增长；0.7 秒到 10–29 秒的增长看起来超过线性。
- 计时（2026-12-07；隔离 daemon，fake codex，64 个成员逐个 `agent create` + `agent start`，无并发、无信号）：探针包装 `AgentCellRegistrar.reconcile` / `reconcile_changed`、`AppLocalMemberFacts.facts_for`、`launch_row`、lifecycle 各步骤与 `_notify_mutation`，逐次写计时（探针不入库）。修前跑两次（A、B），修后跑一次：

  | 指标 | 修前 A | 修前 B | 修后 |
  |---|---|---|---|
  | 64 次 `agent start` 合计（CLI） | 119.9 s | 117.7 s | 64.9 s |
  | 第 64 个成员的 `agent start`（CLI） | 4.00 s | 3.93 s | 1.14 s |
  | 64 次 `agent create` 合计（CLI） | 42.5 s | 41.6 s | 36.0 s |
  | agent 变更监听器 513 次合计（agent 域线程） | 86.0 s | 86.7 s | 5.8 s |
  | 单次变更的 reconcile 均值，8 / 16 / 32 / 48 / 64 个 agent | 16 / 46 / 118 / 265 / 534 ms | 13 / 41 / 109 / 245 / 533 ms | 4 / 5 / 8 / 13 / 16 ms |
  | 单次变更的 `facts_for` 调用数 | agent 数 − 1 | agent 数 − 1 | 1 |
  | `agent.create` 步骤，最后 8 个成员均值 | 794 ms | 823 ms | 33 ms |
  | `agent.bind` 步骤，最后 8 个成员均值 | 413 ms | 425 ms | 26 ms |

  - 每次 start 约 8 次 agent 变更（513 次 / 64 个成员）。修前单次 `facts_for` 自身也随 agent 数增长（8 个 agent 时约 2 ms，64 个时约 8 ms：每次读取 `agents.list()`、desired state 与 `launch_row`），所以单次变更约为 O(n²)。
  - 只有改动 agent 的步骤（`agent.create`、`agent.bind`、会话快照写入）随成员数变慢；`route.persona.ensure`、`route.managed.ensure` 各约 5 ms，不随成员数变化。
- 根因（已证实）：每次 agent 变更都在 agent 域线程上经 `composition/domains.py` 的 `_notify_mutation` 同步调用 `composition/cells/agents.py` 的 `reconcile()`。它遍历全部 agent；对已登记的 agent，`_current` → `_unseeded` → `_member_harness` → `AppLocalMemberFacts.facts_for`。`SEED_HARNESS = "claude"`，codex 成员永远不会被播种，所以每次变更都要为每个 codex 成员重新读取启动事实。agent 域线程是串行的，监听器的耗时由排在它后面的所有 agent 命令承担，start 吞吐随成员数下降；并发时表现为逐个结算，预留排在推进之后，超过 2 秒即为 `SUBMIT_OUTCOME_UNKNOWN`，队列满即为 `PORT_OVERLOADED`。
- 修复：变更监听器收到被变更 agent 的 actor，登记器的 `reconcile_changed` 只 reconcile 这一个 agent。事件不指名 agent、或有重试待执行（上一轮留下了未完成的 agent）时仍走全量；attach、cell runtime 的 `on_index` 钩子与重试计时器保持全量，它们兜底不经 agent 域线程的变化，且都不在 agent 域线程上。未新增缓存层，未移线程。回归测试 `tests/daemon/composition/cells/test_agent_cell_registration.py::test_one_agent_mutation_reads_launch_facts_for_that_agent_only` 断言单次变更在 agent 域线程上只为被变更的 agent 调用一次 `facts_for`，4 个与 32 个 agent 相同；修前为 4 次与 32 次。
- 修后仍随成员数增长、但不在 agent 域线程上的部分：cell runtime 线程的 `on_index` 全量 reconcile（64 个成员的运行中 66 次，64 个 agent 时单次 448 ms，合计 12 s，与 agent 域线程共用登记器的锁），以及 `harness.ensure` 步骤（均值 181 ms，最后 8 个成员 322 ms）。下面的 E2E-021 复测显示已足够，按 t1rd 裁定不再继续。
- E2E-021 复测（迁移到 `agent start` 的版本，同一 daemon 8 路并发启动 64 个成员，总时限 240 秒，bwrap 隔离 home，normal 与 guard 各两次）：修后 4/4 PASS，用时 89–96 秒。对照（同一树去掉修复提交、其余相同，normal 与 guard 各一次）2/2 FAIL：第 42、43 个成员的 `agent start` 超过 CLI 30 秒等待，约 98 秒处失败。修前串行启动（总时限 420 秒）的通过用时约 231 秒。
- 规避：已撤销。修复前 E2E-021 串行启动、总时限 420 秒；修复后恢复 8 路并发启动与 240 秒（随 E2E 迁移 PR 一并恢复）。部署修复前，调用方批量启动时仍应串行或限制并发，`SUBMIT_OUTCOME_UNKNOWN` 之后以 `agent list` / `message targets` 核对实际结果，不要直接重试启动。
- 状态：已修（t1rd 2026-12-07 裁定：先计时证实，再按增量 reconcile 最简修复）。
- 负责人：hc-next。

## KP-236 负载下向 daemon 高频发送 SIGUSR1 取栈，daemon 段错误退出

- 决定：已修复（v0.5.5.6，#365）
- 核实依据：`fed0fa992a62`（PR #365，配回归 `bdb5d7dc2b`）修改 `src/mobe/core/app/processes/shutdown_stall.py:151-187`，不再将 SIGUSR1 注册给 `faulthandler.register`，改为信号处理器向 `queue.SimpleQueue` 投递请求并由专用线程 `mobe-stall-dump` 在 GIL 下转储全线程栈。

- 现象与影响：daemon 启动日志 `daemon.stall.dump.armed` 提示"向 daemon 发送该信号即可把所有线程的栈写入 `<state>/shutdown-stall.log`，无需权限、无需重启"。2026-12-07 为 KP-235 剖析，在隔离 home 的 daemon 上串行启动成员，同时每 0.1 秒向 daemon 发一次 SIGUSR1 采样，3 次剖析中 daemon 3 次段错误退出（内核日志记录 3 次 segfault），其中一次只有 4 个成员在线。CLI 随即自动拉起新 daemon，旧进程的现场被覆盖。按日志提示取证的操作员会打死正在服务的生产 daemon，所有在线成员随之中断。
- 依据：`register_stall_signal`（`src/mobe/core/app/processes/shutdown_stall.py`）对 SIGUSR1 调用 `faulthandler.register(..., all_threads=True)`。faulthandler 在 C 层的信号处理器里、不持有 GIL 地遍历所有线程的帧；其他线程此时正在创建、退出或改写帧，遍历会读到正在变化的内存。之后再链式调用 Python 处理器 `write_all_thread_stacks`（主线程、持有 GIL、用 `sys._current_frames()`）。隔离复现（不起 daemon，进程内调用同一个 `register_stall_signal`；16 个线程持续递归，48 个线程不断创建并回收短命线程；每 0.01 秒发一次 SIGUSR1，持续 10 秒）：
  - 现行代码：3/3 段错误（退出码 139），分别在第 285、134、300 次信号时。
  - 对照一，不发信号：2/2 正常退出。
  - 对照二，同样负载与频率，只装 Python 处理器、不调用 `faulthandler.register`：3/3 正常退出，各收到 777、739、742 次信号。
  - 结论：崩溃来自 faulthandler 在信号处理器中的全线程转储；持有 GIL 的 `sys._current_frames()` 路径在同样负载下不崩。
- 规避（修复合入并部署前）：生产 daemon 不发 SIGUSR1，不按 `daemon.stall.dump.armed` 的提示取栈。需要现场时，在隔离 home 上复现后再取。
- 范围外：`arm_shutdown_stall_dump` 的 `faulthandler.dump_traceback_later`（关停卡住 30 秒才触发）与退出兜底处的 `dump_live_threads`（`faulthandler.dump_traceback`）同属 C 层全线程遍历，但只在关停卡死时各触发一次，不由外部信号驱动；本条不改。
- 状态更新（2026-12-22，#1836）：`faulthandler` 的转储在写入卡住时一直占着解释器锁，其他 Python 线程都不能运行。退出兜底因此在转储之前启动最后保障：5 s 后由独立线程以退出码 75 离开，再过 1 s 由操作系统定时器（SIGALRM）结束进程。已知限制：Windows 没有该定时器，转储在写入时卡住仍可能退不出。
- 状态：已修。SIGUSR1 不再交给 `faulthandler.register`；Python 信号处理器只向 `queue.SimpleQueue` 放一个请求（`put` 可重入，嵌套的信号处理器不会像 `threading.Event` 那样卡在自身的锁上），专用守护线程 `mobe-stall-dump` 取出请求、合并排队中的请求后，在 GIL 下用 `sys._current_frames()` 写全部线程的栈。转储文件不再常开，只在每次转储时打开。代价：解释器卡死、主线程不再执行字节码时，信号拿不到转储；关停卡死时的定时转储与退出兜底转储仍用 faulthandler。回归测试 `tests/daemon/shutdown/test_stall_signal_under_load.py`：64 个忙线程（其中 48 个不断创建并回收短命线程）、每 5 毫秒一次 SIGUSR1、至多 6 秒，修复前 4/4 段错误（第 18、65、367、113 次信号），修复后 3/3 通过；另有用例断言转储由 `mobe-stall-dump` 线程而非信号处理器中的主线程写出，且 SIGUSR1 未注册给 faulthandler。上文隔离复现在修复后 3/3 正常退出（各 749、790、763 次信号）。
- 负责人：hc-next。

## KP-237 隔离 `HOME` 下无法验证升级后的自动重启

- 决定：不修（不改产品、不新增无监管重启路径；E2E-010 该项记 BLOCKED，真实账号 home 留给真机发布验收）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/operations/service/identity.py:111-121` 与 `src/mobe/core/app/operations/service/supervisor.py:269` 仍按契约执行 `require_account_home` 并在隔离 `HOME` 返回 `service-account-home-mismatch`，`contract/e2e/_upgrade_continuity/installation.py:138-141` 据此将自动重启记为 `BLOCKED`（已裁定不修，真机发布验收覆盖）。

- 现象：E2E-010（`contract/e2e/run-upgrade-continuity.py`）在隔离 `HOME` 下从 v0.5.5.5 升级到候选版本。旧 CLI 的 `mobe daemon upgrade --json` 换完磁盘上的包后，经 supervisor 重启 daemon，在任何真实管理器命令之前被拒：退出码 1，`code` 为 `UPGRADE_RESTART_FAILED`，`data.upgradeCompleted` 与 `data.upgraded` 为 true，`data.restart` 为 `attempted: true`、`restarted: false`、`supervision: lost`、`supervisionReason: service-account-home-mismatch`，只有 `before`、没有 `after`，旧 daemon 仍在运行。2026-12-07 S8b 第 7 次全链实测（分支 `test/e2e-runners-attach-and-start`）：升级前各项（升级差、安装启动、连接器在线、旧 Channel、会话登记、升级前驱动投递）全部 PASS，在这一步停下。
- 影响：只影响测试与隔离验收。隔离 `HOME` 下看不到“升级后自动重启”这一项，E2E-010 在隔离环境里的总结论最多是 BLOCKED，不会是 PASS。真实账号 home 不受影响。
- 规避：runner 只在上述完全一致的拒绝形态下（升级已完成、旧 daemon 未动）把 `upgrade-auto-restart` 记为 BLOCKED，然后自己按旧 epoch 停掉旧 daemon（`mobe daemon stop --json --expected-epoch`），用新 CLI 以 detached 方式拉起新 daemon（`mobe daemon start --json`，与 `init` 同一启动原语），再继续连续性断言。其他任何升级失败照常 FAIL。判定逻辑见 `contract/e2e/_upgrade_continuity/installation.py` 的 `restart_blocked_by_isolation`，单测见 `tests/integration/upgrades/continuity/test_upgrade_continuity_runner.py`。
- 原决定：不修（t1rd 2026-12-07 裁定）。不改产品，不为隔离环境新增绕过 supervisor 的无监管重启路径。真实账号 home 下的自动重启留给真机发布验收。
- 依据：`contract/daemon-lifecycle/service-supervision.md` 第 39–44 行（真实管理器命令之前，两个 operating home 都必须等于当前账号的 home）；v0.5.5.5 `src/mobe/cli/commands/daemon/service.py` 的 `restart_supervised_daemon` 经管理器检查走到 `src/mobe/core/app/operations/service/identity.py` 的 `require_account_home` 而被拒。相关条目：KP-280（同一契约下隔离 `HOME` 的 doctor 恒为退出码 1）、KP-093（管理器启动的 daemon 无法隔离）。
- 负责人：per-home service line（真机发布验收）。登记人：S8b（2026-12-07，t1rd 裁定）。

## KP-238 从 v0.5.5.5 升级时已登记的交互会话留下永不静默的 interactive 行

- 决定：已修复（v0.5.5.6，#511）
- 核实依据：`fe8e628dc7fd`（PR #511，S9 F3）删除 `interactive_sessions` 与 `pending_session_agent_effects` 表并在 store 打开时丢弃旧表，回归用例 `tests/daemon/desired_state/state/process/test_retired_interactive_tables.py:83-112` 仍在位，升级后 `agent config rebind` 不再被残留 interactive 行阻塞。

- 现象：旧 daemon 上以 `session.register` 登记、升级时仍未结束的交互会话，被升级后的新 daemon 迁成 desired state 里的 interactive 行。没有本版载体接续它，这一行却永远不静默：`mobe agent config rebind <名>` 返回 `AGENT_CONFIG_REBIND_NOT_QUIESCENT`，静默证明为 `desired: true`（`desiredRows` 里 `kind: interactive`）、`supervisorRunning: true`、`binding` 仍在。`mobe agent stop <名>` 对没有 headless spec 的名字只释放 binding，不删 interactive 行；候选上能删这一行的只有 `session.unregister`，而它在 S9 的退役名单里。2026-12-07 S8b 的 E2E-010 第 9 次全链实测（分支 `test/e2e-runners-attach-and-start`）：升级与其后 4 项 PASS，在新侧 session agent 的 rebind 处失败。
- 影响版本：从 v0.5.5.5（以及更早以 `session.register` 登记交互会话的版本）升级到 S9 之前的版本。真实用户路径：升级前有已登记的交互会话，升级后要对该 agent 做 `agent config rebind`（例如改为 daemon 管理的 headless 成员）时被拒，且没有不经退役入口的公开办法解开。
- 规避：升级前结束交互会话（让载体正常退出，或用旧版自己的 `session.unregister`），或等 S9。E2E-010 的 runner 在升级前用旧版 `session.unregister` 结束 session agent 的会话，这是规避，不是产品行为（见 `contract/e2e/_upgrade_continuity/scenario.py` 文件头）。
- 原决定：不修（t1rd 2026-12-07 裁定）。S9 删除 `interactive_sessions` 存储后这一行不复存在。S9 必须在发版前合入，且 S9 的验收包含此升级场景不再出现该行（`docs/design/hc-terminal-backend-plan-2026-11-27.md` S9 验收条件）。
- 依据：`config_rebind_quiescence`（`src/mobe/core/domain/cells/kinds/agent/migration/actor.py`）把任何 interactive desired 行、运行中的 supervisor 或残留 binding 都判为不静默；`lifecycle_down`（`src/mobe/core/app/application/actors/lifecycle_ops.py`）的按名分支只匹配 headless spec，未匹配时只释放 binding。相关条目：KP-237（同一升级场景在隔离 HOME 下的自动重启）。
- 负责人：S9（hc-terminal-backend 线）。登记人：S8b（2026-12-07，t1rd 裁定）。
- 修复（S9 F 层 F3，2026-12-09）：`interactive_sessions` 与 `pending_session_agent_effects` 两张表、`InteractiveSession` 与会话 effect 写入口一并删除，不写迁移代码。store 打开时对升级前 home 执行 `DROP TABLE IF EXISTS` 丢弃这两张表；`config_rebind_quiescence` 不再产出 `interactive` 与 `pending-session-effect` 两类 `desiredRows`。desired state 文档仍保留 `interactiveSessions` 键（读时须为数组、条目忽略，写出为空数组）。回归测试：`tests/daemon/desired_state/state/process/test_retired_interactive_tables.py`（以旧 DDL 预置一条 interactive 行与一条待办会话 effect，改动前红、改动后绿）。升级场景的 E2E-010 全链复测随其后的 E2E-010 层进行，结果回写本条。
- E2E-010 复测（E2E-010 层，2026-12-09，Linux 测试主机，umask 0022，剔除 CLAUDE*/ANTHROPIC* 环境变量）：
  1. 候选为 E2E-010 层提交 `c1328b8a7a`，产品代码与 intg `96738ced00` 相同。从 v0.5.5.5（`5a4a15dd50`）升级，升级时 session agent 有一个已登记且未结束的交互会话。场景已去掉 `session.unregister` 规避。结果：`pass=14 fail=0 blocked=1`。唯一的 BLOCKED 是 `upgrade-auto-restart`（KP-237，隔离 HOME 下旧 CLI 的 supervisor 拒绝接管，由 runner 代为重启）。
  2. 新增的 `session-agent-quiescent` 一项 PASS：升级后的 desired state 与 `ps` 都没有 interactive 行；`agent config rebind <session agent> --dry-run` 的静默证明通过（`quiescent: true`、`desiredRows: []`），不再返回 `AGENT_CONFIG_REBIND_NOT_QUIESCENT`。之后 `session-reregistered` 由新 daemon 以新签发的会话起来，PASS。
  3. 旧 Channel 按 t1rd 裁定 3 被明确拒绝，`old-channel-rejected` PASS：`heartbeat` 与 `register` 被拒，返回 `METHOD_NOT_FOUND`；whoami 返回 `sessionRegistered=false`，所报 epoch 为新 daemon 的 epoch；没有 interactive 行；新 epoch 下没有 current-generation 调用。
  4. 对照：同一产品代码上运行旧场景（基线 `44453a1701`，仍带规避）为 `pass=7 fail=1 blocked=1`，红在 `old-channel-tool-on-new-daemon`：旧场景仍期待旧 Channel 在新 daemon 上接续，而 S9 已退役这条路径。
  5. 本地跑需要：非浅克隆；旧版 wheel 的 tailcat 用离线 go1.27.4（`MOBE_GO`，`GOTOOLCHAIN=local`，`GOPROXY=off`，模块缓存为私有，从本机已有缓存播种并由 go.sum 校验）；`MOBE_BUILD_ALLOW_GLIBC_RAISE=1`（本地 wheel，不发布）。

## KP-239 授权读取 agent 自有 `secrets.sqlite` 时不核对写入事件与指纹

- 决定：不在 S9 修（t1rd 2026-12-09 裁定；是否补核对由 owner 另行排期）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/agent/runtime/secrets.py:489-504` 的 `SecretResolver._read_agent_value` 仍直接调用 `AgentSecretStore(home, read_only=True).get(...)`，未校验写入事件（`history()`）与指纹（`fingerprint_matches()`），触发条件仍在。

- 现象：成员启动经 `agent-private` 授权读取 agent 自有 `secrets.sqlite` 时，`SecretResolver._read_agent_value`（`src/mobe/core/domain/cells/kinds/agent/runtime/secrets.py`）用 `AgentSecretStore.get` 直接取当前表行，不对照该行的写入事件（`set`/`rotate`/`remove`）与指纹。S9 D 层之前，`materialize_agent_secret_environment`（`agents_admin/provider_credential.py`，唯一调用者是已退役的 `agent.runtime-launch.acquire`）逐行核对：没有对应写入事件或指纹不符的行判 `rejected:no-write-event`，指纹无法计算判 `rejected:fingerprint-unavailable`，保留名判 `rejected:reserved-name`，均记一条 `rejected` 事件且不注入。授权路径仍校验授权里的环境变量名（保留名在授权时就被拒），缺的是写入事件与指纹两项。
- 影响：绕过正式写入入口（`mobe agent secret set` 等）直接改写某 agent `secrets.sqlite` 表行的本机进程，可让改写后的值随授权进入成员启动环境，且不留 `rejected` 事件。该文件在私有 agent home 下，前提是已能以属主身份写它。自 S5–S8 交互成员改走 daemon 成员终端起，现行启动路径即是如此；S9 D 删除的是最后一处带核对的代码，不改变现行路径的行为。`docs/guides/agent-secrets.md` 验收清单的 4、5 两项因此没有可运行节点，6、8、8b 只留存储与命令面一侧的节点。
- 规避：保持 agent home 与 `secrets.sqlite` 的私有权限；只经 `mobe agent secret set` 等正式入口写值；怀疑被改写时删除该值，经正式入口重写并重新授权。
- 原决定：不在 S9 修（t1rd 2026-12-09 裁定 A）。S9 D 随 `agent.runtime-launch.acquire` 删除 `materialize_agent_secret_environment` 与只经该方法观察的 18 条测试（`tests/identity/agents/home/migration/test_sqlite_secret_launch.py` 12 条、`test_interactive_secret_launch.py` 5 条、`tests/identity/agents/secret_storage/provider_routes/test_records.py::test_interactive_consumer_refuses_configured_user_grant`）。是否在授权读取上补写入事件与指纹核对，由 owner 另行排期（t1rd 转报）。
- 依据：基线 `6de5ae1654` 上 `materialize_agent_secret_environment` 只由 `registry_ops.py` 的 acquire 处理调用；CLI 前置启动器在 `src` 内无调用者，`mobe agent start` 交互模式只发 `agent.start`；`SecretResolver.resolve` 对 `AgentSecretStore.get` 的读取不经 `history()` 与 `fingerprint_matches()`。裁定原文见 `docs/design/hc-terminal-backend-plan-2026-11-27.md` S9 节。
- 负责人：待 owner 排期（t1rd 转报）。登记人：S9 D（hc-terminal-backend 线，2026-12-09）。

## KP-240 无限重试预算测试在固定时间窗内可能只观察到两次重启

- 决定：已修复（v0.5.5.6，#422）
- 核实依据：`000b2ce869d9`（PR #422）改写 `tests/daemon/harnesses/actors/retry/test_short_lived_restore.py:103-126`，每轮持续 `reconcile()` 直至观测到新进程启动（10 秒期限断言 `budget 0 must keep restarting`），去掉固定 10 ms 墙钟窗口。

- 现象：#162 的 CI run `47381690974` attempt 1 pytest (2) 中，`test_budget_zero_keeps_the_infinite_retry_opt_in` 在时间窗内只观察到 2 次重启，而断言要求至少 4 次，出现 `assert 2 >= 4`。
- 影响：`budget = 0` 的无限重试 opt-in 测试可能在 CI 上偶发误红。该次结果不是产品行为回归的证据；同一代码与测试在授权重试中通过。
- 规避：出现时保留确切 run、attempt、shard 和失败断言，在同一 SHA 上做独立本地复现，并由负责人裁定是否为时序波动；不要为了取得绿色结果盲目重跑，也不要仅因偶发而放宽重启次数或时间窗断言。
- 原决定：t1rd 接受 #162 这一次为时序波动，并仅授权重跑 pytest (2)。保留本条目供后续进程监管与 CI 维护者评估是否需要独立增强测试的时间测量方式。
- 依据：失败 run `47381690974` attempt 1 pytest (2) 的 `assert 2 >= 4`；该 PR 未修改测试或 `core/app/processes` 实现；精确 SHA `1ee46c19ee2440af11512a0883e1830c63be810c` 上 12/12 独立本地 pytest 进程通过；授权 attempt-2 job `145225169769` 通过。
- 负责人：进程监管与 CI 维护者。
- 再次出现（2026-12-07，同一天两次，都在 pytest (2)，都卡住合并队列一轮）：#414 的 gate run 47915483472 attempt 1（job 146964058338）`assert 2 >= 4`；#416 的 gate run 47919789701 attempt 1（job 146979379138）`assert 3 >= 4`。两个 PR 都不碰这个测试或进程监管代码，重跑失败作业后都通过。
- 原因（2026-12-07，t26d）：测试每轮把最新的进程标为退出，再调 10 次 `reconcile()`、每次睡 1 ms，即每轮只给约 10 ms 墙钟。退出要等进程 owner 的 facts poll 在它的 I/O worker 上落定、再经 observer 回到 harness actor 才被观测到，`reconcile()` 只提交 poll、不等结果（与 KP-281 查明的窗口同族）。负载下 poll 落定晚于这 10 ms，下一轮又把同一个旧进程标为退出，这一轮就白费了，6 轮只数到 2 或 3 次重启。产品行为符合设计：退出终将被观测，budget 0 照常无限重试。
- 机制验证（2026-12-07，Linux 本机，dev `119da783d4`）：用 pytest 插件探针在每次 `PollFacts` 读完 facts 后睡固定时长，只改时序，不改逻辑。不注入：10/10 通过。20 ms：3 次中 2 次失败，都是 `assert 3 >= 4`。50 ms：3/3 失败，都是 `assert 2 >= 4`，与两次 CI 的断言一致。同一文件里另外两个测试每轮余量更大，在 50 ms 与 100 ms 注入下都通过，不在本条范围。
- 后续决定：已修复（t1rd 2026-12-07 把本条提前处理，判定为只改测试）。每轮记下被标为退出的进程，持续 `reconcile()`，直到出现新进程才进入下一轮，墙钟上限 10 s，超时就以「budget 0 must keep restarting」失败。原来数重启次数的断言 `>= 4` 去掉：每一轮都必须产生新进程，否则在期限处失败。不改产品的观测与重试语义。
- 修复验证（2026-12-07，Linux 本机）：新测试在注入 0、20、50、100 ms 下各 5/5 通过。变异：就地改产品，跑完还原并核对。让 budget 0 立刻判为失败（`_is_failed` 中 `> 0` 改为 `>= 0`）、让 budget 0 按有限预算 3 处理，新测试都失败，都在 10 s 期限处报「budget 0 must keep restarting」；不改时通过。整个文件不注入串行跑 20 遍，全部通过。
- 登记人（再次出现与修复）：t26d（2026-12-07，t1rd 派单）。

## KP-241 CLI isolated-mobe-home teardown 偶发 ENOTEMPTY

- 决定：已修复（v0.5.5.5，#275）
- 核实依据：#275 隔离 `tests/shell/cli/surface/test_cli_group_help.py:87-120` 的服务和进程调用，避免并发写入干扰临时目录清理（`9404451155`）。

- 现象：`tests.shell.cli.surface.test_cli_group_help::test_every_group_prints_help_and_exits_two` 的用例主体通过后，`tests/conftest.py:isolated_mobe_home` 在退出 `TemporaryDirectory` 时偶发 `OSError: [Errno 39] Directory not empty`。无关的 #233 曾出现一次同一失败；#221 的 CI run `47399773281` attempt 1 pytest (2)、job `145274753133` 也出现一次，临时目录为 `/tmp/mobe-unit-pll54shr/state`。
- 影响：该问题把已经通过断言的用例标为 teardown ERROR，使 gate 变红；现有证据不指向 CLI 产品行为回归。
- 规避：保留确切 run、attempt、job、JUnit 与临时目录诊断，区分用例主体失败和 fixture teardown 失败，不要为了转绿盲目重跑或放宽清理断言。
- 原决定：由 core-restructure 线调查并修复 isolated-mobe-home 的并发清理问题。#221 的该次候选因 dev 前进而未使用获准的单 shard 重试；刷新后的完整 gate 已通过，但这不证明根因已消除。
- 依据：#221 run `47399773281` shard 2 的 JUnit teardown ERROR；该用例主体通过，且精确旧候选在 13 次独立本地调用中通过；t1rd 报告 #233 的一次相同失败。
- 负责人：core-restructure 线。

## KP-250 发布清单恢复依赖本地候选 wheel

- 决定：待修（首次发布后增加独立恢复入口）；核实 2026-12-14
- 核实依据：`scripts/ci/attach_wheel_assets.py:461-492` 的 `main()` 仍先调用 `wheel_objects(args.directory, ...)` 读取并校验本地五平台候选 wheel，直到 `:488` 才调用 `_repair_missing_manifest` 尝试远端恢复 `SHA256SUMS`，缺少不依赖本地候选的独立远端恢复入口。

- 现象：`scripts/ci/attach_wheel_assets.py` 在尝试从发布附件备份恢复 `SHA256SUMS` 之前，先读取本地候选 wheel。
- 影响：提升中断后，正式清单缺失且候选暂存产物已过期或不可取得时，即使远端备份和附件完整，恢复仍会先因本地 wheel 不全退出。
- 规避：首发前留存完整并已校验的暂存产物和旧备份。提升失败后先核对轨道、附件及固定候选，再按维护流程续跑。
- 原决定：不阻断首发。后续增加只依赖完整且已验证远端备份的恢复入口，并覆盖本地候选缺失的场景。
- 依据：#284 的 B2 静态评审确认了读取候选和远端恢复的先后顺序。现有恢复测试从本地候选已经存在的状态开始。产物过期后的远端恢复未实测。
- 负责人：发布线（release-0555）。

## KP-251 开发者安装的定时运行直接跳过，定时 Lark 凭据检查随之不跑

- 决定：已知差异（owner 2026-12-10：开发者安装没有自动升级承诺；凭据检查用显式手动命令，后续评估解耦）；核实 2026-12-14
- 核实依据：`src/mobe/cli/commands/upgrade/autoupdate.py:388-389,414-434` 仍先判断安装类型（非脚本安装直接跳过）与 `autoUpgrade` 开关，`_lark_auth_timer_check()` 仍在 `:434` 两者之后，开发者安装与关闭自动升级时定时 Lark 凭据检查仍不运行（已知设计差异）。

- 现象：2026-12-10 起只有脚本安装（install.sh/ps1）自动升级。PyPI 索引、git 与本地 checkout 或 wheel 安装都是开发者安装，`autoUpgrade` 对它们恒为关，定时运行在 Lark 凭据检查之前以 `skipped` 返回并写入 `installKind` 与开发者提示。脚本安装关掉 `autoUpgrade` 时同样在检查之前返回。本条原记录的“PyPI 索引安装在升级提示后跳过检查”扩大到全部开发者安装。
- 影响：开发者安装与关闭了自动升级的脚本安装不再经定时器检查 Lark 用户凭据，也不更新 `last-run.larkAuth`。维护者可能错过手动检查或待授权提示。
- 规避：需要检查时，在获准的账号和 home 中显式运行 `mobe adapter user-auth check`。该命令在需要时会发起授权，并按已配置的路由发送提示。
- 原决定：已知差异（owner 2026-12-10：开发者安装没有自动升级承诺）。后续评估把凭据检查从自动升级中解耦。
- 依据：`src/mobe/cli/commands/upgrade/autoupdate.py` 定时入口先判安装类型与 `autoUpgrade`，`_lark_auth_timer_check` 在两者之后；#284 的 D1 静态评审核对了原索引分支。真实账号及 Lark 场景未实测。
- 负责人：自动升级线，与客户端及 Lark 维护者协作。

## KP-252 发布工作流的协调与中断恢复需加固

- 决定：待修（首次发布后加固）；核实 2026-12-14
- 核实依据：虽 `878096d267` 与 `fa9c517889` 已补充 R2 并发排队与排练产物绑定，但 `.github/workflows/release-tag.yml:31-33`、`.github/workflows/wheel-release.yml:235-237` 与 `.github/workflows/pypi-publish.yml:35-37` 仍分属独立并发组，跨工作流轨道/附件协调、排队期政策新鲜度及中断恢复仍未加固与实测。

- 现象：#284 独立评审记录了轨道与附件作业协调、排队运行的政策新鲜度、发布审批及中断恢复方面的后续加固项。
- 影响：作业竞争、政策变更或流程中断时，维护者需要核对顺序和当前状态。完整重跑可能重复已完成的发布动作。
- 规避：同一时间只运行一条发布链。提升失败后先核对轨道和产物。恢复时保持候选不变，并按维护流程从原运行中的失败作业续跑。
- 原决定：不阻断首发，由发布线后续加固。
- 依据：#284 独立评审 B1、B3、C1、C2、C3 的静态核对。发布中断和恢复场景未实测。
- 负责人：发布线（release-0555）。

## KP-253 开发者安装的升级由开发者自己的包管理器负责

- 决定：已过时（开发者安装退出自动升级，#595）
- 核实依据：2026-12-10 裁定仅脚本安装走自动升级，`79dde6a7d899`（PR #595）在 `src/mobe/cli/commands/upgrade/commands.py:203-204` 与 `src/mobe/core/app/updates/installation.py:55-59` 将全部开发者安装统一改为 `skipped: true` 并返回包管理器提示，原索引安装升级与调度/回执验证范围随之退役。

- 现象：原记录：索引来源 CLI 的升级可在请求 serving daemon 前返回，按精确版本约束安装时普通 `uv tool upgrade mobe` 保留原约束，调度与 `last-run` 回执缺端到端验证。2026-12-10 起索引安装属于开发者安装：`mobe daemon upgrade` 对开发者安装返回 `ok: true`、`skipped: true`、`installKind` 与 `skipReason` 提示（索引安装为 `uv tool upgrade mobe`），不报错、不安装、不请求 daemon；定时运行同样跳过。
- 影响：开发者安装不会被 mobe 升级。版本约束、安装来源与 daemon 是否随之更新都由开发者自行处理。
- 规避：按包管理方式显式指定目标版本。uv tool 使用 `uv tool install --upgrade "mobe==<目标版本>"`，pip 使用 `pip install --upgrade "mobe==<目标版本>"`，之后运行 `mobe daemon restart`。需要自动升级时改用安装脚本安装。
- 原决定：不修（owner 2026-12-10：普通用户只经安装脚本安装，pip/uv/git 安装由开发者自理）。原“明确版本约束、补调度与回执验证”不再适用于开发者安装；脚本安装的调度与回执由本 PR 的焦点测试与隔离 E2E 覆盖。
- 依据：`src/mobe/cli/commands/upgrade/commands.py` 的 `_developer_install_skip` 与 `src/mobe/core/app/updates/installation.py` 的 `DEVELOPER_UPGRADE_HINTS`；#284 的 D2、D3、X2 静态评审核对了原分支。
- 负责人：自动升级线。

## KP-254 正式 PyPI 发布在成功冒烟后跳过上传和公网验证

- 决定：已修复（v0.5.5.6，#330）
- 核实依据：`2b89b6be5706`（PR #330，合并提交 `6db1b5c5904a`）在 `.github/workflows/pypi-publish.yml:183,210,230` 为 `publish`、`public-digests`、`public-install` 显式检查 `!cancelled()` 与直接依赖 `result == 'success'`，修复 `candidate` 跳过连带跳过 PyPI 上传的问题且经 0.5.5.5 正式发布验证。

- 现象：正式 `target=release` 运行中，`candidate` 按条件跳过，`release` 和五个 `smoke` 成功。`publish` 的隐式 `success()` 受已跳过的祖先作业影响，导致上传及后续 `public-digests`、`public-install` 均跳过，整轮仍显示成功。
- 影响：`pypi` 环境没有待审批部署或批准记录，PyPI 的 `mobe==0.5.5.5` 版本端点返回 HTTP 404。默认 R2 stable 安装不受影响。
- 规避与恢复：可继续从默认 R2 stable 安装。发布负责人核对 `v0.5.5.5`、`stable`、GitHub Release 与 R2 的原始五个 wheel 及清单均绑定源码 `5a4a15dd5031d5c88d6c11c02142878058b7b09e` 后，按裁定从包含修复的 `dev` 新派发 PyPI 发布并完成原有环境审批。旧运行仍使用旧工作流。恢复仅限 PyPI，保留现有 tag、轨道、安装器和已发布字节。
- 原决定：三个作业显式检查工作流未取消和所需直接依赖成功。`publish` 继续要求 `dev` 上的正式非 dry run、`pypi` 环境审批及 OIDC 权限。托管 Actions 已在 0.5.5.5 正式发布中验证审批、上传与公网校验。
- 依据：维护方核对了正式 run `47662787633` 及跳过的 `publish` job `146125138728`。原工作流源码为 `9e0f4f09b1bc5df47897da41619d4ba6af0ed0b1`。本机静态回归由红转绿，覆盖 `candidate` 跳过、取消及上游失败。
- 实测：修复经 #330 合入 `dev` 后，正式 run `47667123997` 进入 `pypi` 环境待审批并获批准，`publish` job `146138770722` 上传五个 wheel，`public-digests` 三方摘要一致，五个平台 `public-install` 在 R2 与 PyPI 两渠道均通过。该 run 的 attempt 2 只重跑失败的 `public-install`，`publish` 未重复执行。
- 负责人：发布线（release-0555）。

## KP-255 internal 轨道尚未以新包名发布，轨道推进缺自动化入口

- 决定：已修复（v0.5.5.6，#383、#408）
- 核实依据：#383 和 #408 分别提供 internal 轨道推进和发布工作流。其余自动化范围见 KP-256（`e0542cfa46`）。

- 现象：产品改名后（设计 [product-rename-mobe-2026-12-03.md](../design/product-rename-mobe-2026-12-03.md)），公网安装器 `install.sh` / `install.ps1` 只接受 `mobe-` 前缀的 wheel。stable 在 0.5.5.5 正式发布时切到新名；nightly 与 internal 的 R2 清单与 GitHub 滚动 Release 停在改名前的旧包名 `py3-none` 构建（2026-11-08），`MOBE_TRACK=nightly|internal` 的一次行安装报 `Expected exactly one wheel for <平台> in track <轨道>; found 0`。
- 进展：2026-12-07 nightly 已经 `wheel-release.yml` 正式流程重新发布（stage run `47742922489` → publish run `47744232249`，源 `5a4a15dd5031d5c88d6c11c02142878058b7b09e`，即 `v0.5.5.5`），R2 清单为五个 `mobe-0.5.5.5+g5a4a15d-cp312-abi3-*`，Linux x86_64 隔离实装 PASS；其余四平台 nightly 实装未测。GitHub nightly Release 标题由手工改为 `mobe nightly (rolling)`。
- internal 仍不可用：发布流程 publish job 在上传前要求 `refs/tags/internal` 等于发布 SHA（`require_current_track`），而 internal tag 仍指向 main（historical）的旧提交；`.github/git-flow.json` 定义 `tracks.internal = validated-dev-push`。推进 internal 需要移动受 ruleset 保护的 track tag，待 owner 批准后以管理员身份执行，之后再发布。
- 工具缺口（不在本次实施，另有方案）：
  1. 没有在 dev push gate 全绿后自动推进 internal、以及在 isolated+credentialed 双 E2E 通过后自动推进 nightly 的工作流；当前只能手动派发 `wheel-release`（[release-rules.md](../guides/release-rules.md) 已写「留待后续迁移」）。
  2. `scripts/ci/release_tracks.py` 只有 `--release` 与 `--nightly`，没有推进 internal 的入口。
  3. 发布脚本只替换 Release 资产，不更新 Release 标题与说明，改名后旧名标题需手工修改。

  以上三项见 KP-256。
- 影响：默认 stable 与 `mobe daemon upgrade`（走 Git tag，不读 R2 清单）不受影响；只有 `MOBE_TRACK=internal` 的一次行安装失败。
- 规避：使用默认 stable 或 `MOBE_TRACK=nightly`。
- 原决定：过渡期在 README、分发指南登记一句说明；internal 发布通过后撤掉说明并把本条改为已修复。说明已撤，工具缺口转 KP-256。
- 依据：2026-12-07 的 nightly 正式发布及 Linux x86_64 隔离实装；internal tag 与 `require_current_track` 的静态核对。internal 的发布与实装未实测。
- 实测：2026-12-07 owner 批准后，`refs/tags/internal` 由 main（historical）的旧提交移到 dev 上 push gate 全绿的 `7e47dcd4895a1165d2ff2e234585bfd45ccb5b77`；internal 经 `wheel-release.yml` 正式流程发布（stage run `47747641411` → publish run `47755688884`），R2 清单为五个 `mobe-0.5.5.5+g7e47dcd-cp312-abi3-*`，清单字节摘要与 stage 一致，Linux x86_64 隔离 `MOBE_TRACK=internal` 实装 PASS（其余四平台未测）。GitHub internal Release 标题手工改为 `internal @ 7e47dcd4`。
- 负责人：发布线。

## KP-256 track 推进缺自动化：internal 与 nightly 只能手工推进

- 决定：部分修复（internal 已实施，nightly 定时编排待实测，缺口 5 保留）；核实 2026-12-15
- 核实依据：缺口 1–4、6 均已合入实现（#383 `6bbc25ae46a8`、#408 `722e6df11c6d`、#421 `bf80fa7b0a72`、#632 `2536117dc711`、#640 `c81a11180896`），但缺口 5 未闭环：`scripts/ci/attach_wheel_assets.py:411-431` 的 `release_name_for`/`_name_release` 仅在 `tag == "internal"` 时改标题，不更新 Release 正文说明，也不改 `nightly` 标题。2026-12-15 复核，独立晋升 run `49471277271` 的 admit 通过、后两项跳过，run `49471447544` 的三个作业均通过。新增 `nightly-auto.yml` 取代 D7 的人工派发要求，用当次三项运行 ID 绑定准入，定时链路实测仍为 UNKNOWN。

- 现象：`.github/git-flow.json` 定义 `tracks.internal = validated-dev-push`、`tracks.nightly = same-sha-isolated-and-credentialed-e2e`，但 GitHub 上没有任何作业实现这两条。12 个工作流中只有 `release-tag.yml` 写 track tag（版本 tag、stable、nightly 保底），从不写 internal；`gate.yml` 只读。迁移前的 CI 在 dev push 的 unit job 里有 internal mover（`scripts/ci/ci-conditions.sh` 的 `mover` 阶段、`scripts/verify/tagaccept.sh` 可证），0.5.5.4 准备期被冻结（[release-0.5.5.4-preparation.md](../guides/release-0.5.5.4-preparation.md)「冻结 internal 的 tag writer」），迁移时未搬。结果 internal 自 2026-11-08 停在 main 旧提交，直到 2026-12-07 由管理员手工移动。
- 缺口清单：
  1. 没有 dev push gate 全绿后推进 `refs/tags/internal` 的作业。
  2. 没有 internal tag 前进后重新发布 R2 `wheel/internal/` 与 GitHub internal Release 的作业。
  3. 没有推进 internal 的入口；按 owner 2026-10-26 裁定 `release_tracks.py` 只写 stable/nightly（由 `tests/tooling/release/track/test_stable_track_pointer.py` 守护），不在其中增加。
  4. 没有 nightly 的 isolated+credentialed 双 E2E 自动晋升。
  5. 发布脚本只替换 Release 资产，不更新 Release 标题与说明（nightly、internal 标题均曾手工修改）。
  6. `docs/guides/upgrade-tracks.md` 写「`internal`：由现有 dev 更新流程自动建立」，与现状不符（本次提交同时修正）。
- 影响：`mobe daemon upgrade` 的 internal 轨道用户（解析 Git tag）停在旧提交；internal 一次行安装需手工发布；owner 对现状的认知与实际不符。
- 方案（owner 2026-12-07 批准，分两个 PR，依次进行）：
  1. 新增独立脚本 `scripts/ci/internal_track.py`，复用 release_tracks 的 Tracks lease/重试，只快进、必须在 dev 历史上、落后或分叉 NO-PROMOTE 退 0；由新增的 `.github/workflows/internal-track.yml` 调用，`release_tracks.py` 不改。该工作流由 `workflow_run`（gate，completed）触发，仅当 `conclusion == success`、`event == push`、`head_branch == dev`；用 release App token（track-tags ruleset 的 Integration 绕过者）推进；独立并发组、不取消。不放进 `gate.yml`，避免 PR 路径接触 App 私钥。先红后绿测试。
  2. internal tag 前进后自动 stage+publish internal wheel，节流为每日一次，取当日最后一个已推进的 internal SHA。
- 手工发布与 mover 赛跑：第 1 步合入后，internal tag 会随 dev 前进；手工派发的 internal `wheel-release` 若在 stage 与 publish 之间遇到 tag 前进，`require_current_track` 报 `stale run` 并在上传/写清单前中止，轨道与 R2 不会被写坏。处置：不重试旧 stage；以当时 internal tag 的 SHA 重新 stage 再 publish；第 2 步上线后原则上不再手工发布 internal，确需手工时先确认 tag 当前值。不得为此临时停用 mover 或手工回拨 tag。补充（2026-12-07，第 2 步合入后）：internal 的发布由 `internal-publish.yml` 每日负责；确需手工补发时派发该工作流的 `workflow_dispatch`（与定时触发走同一个脚本和同一套竞速规则），不再手工派发 internal 的 `wheel-release`。
- 规避：在第 1 步合入前，internal 推进只能由管理员按 owner 批准手工移动 tag，再手工派发 `wheel-release`（stage→publish）。
- 依据：上述文件与 2026-12-07 的手工推进和发布记录（KP-255）。
- 进展（2026-12-07，第 1 步已实施）：新增 `scripts/ci/internal_track.py` 与 `.github/workflows/internal-track.yml`，`release_tracks.py` 未改（owner 2026-10-26 裁定与 `tests/tooling/release/track/test_stable_track_pointer.py` 的守卫保留）。dev push gate 全绿后，工作流用 release App token 把 `refs/tags/internal` 快进到该 run 的 head SHA，只前进不回拨；作业条件在方案三项之外另要求 `head_repository.full_name == github.repository`。缺口清单第 1 项（推进作业）与第 3 项（推进入口）随之关闭；第 6 项（`upgrade-tracks.md` 的过时表述）已随本条目登记的提交修正；本次改动只把该行更新为自动快进的现状。上文「现象」「方案」「规避」保留为当时的记录。第 2 项（internal wheel 重发布）、第 4 项（nightly 双 E2E 晋升）、第 5 项（Release 标题与说明）仍待修。工作流在本仓库的首次真实触发与 App 推送越过 track-tags ruleset 待合入后实测（UNKNOWN）。
- 进展（2026-12-07，第 2 步已实施）：新增 `.github/workflows/internal-publish.yml` 与 `scripts/ci/internal_publish.py`，`attach_wheel_assets.py` 增设 Release 标题。节流为每日一次：`schedule` 在 UTC 15:50（Asia/Shanghai 23:50，该时区无夏令时）触发（GitHub 的定时触发不保证准点，高峰时段可能延迟或跳过，跳过的一天由下一次运行补上），取当时的 internal SHA；是否已发布以公网 `wheel/internal/SHA256SUMS` 里五个 wheel 名的 `+g<sha7>` 为准，与 internal 一致即 `NO-PUBLISH`、不派发，清单 404 视为尚未发布，其余读取失败、清单不成形或五个名字的 stamp 不一致一律让运行失败。脚本每轮派发 wheel-release 两次（stage、publish），`track=internal` 在源码里写死，没有参数或环境变量可改；写 R2 与 Release 的仍是 wheel-release 的 publish 作业及其既有闸门，`require_current_track` 未绕过。竞速规则：stage 之后 internal 前进（已 stage 的 SHA 是新 tag 的祖先）则按新 SHA 重新 stage；publish 失败且 internal 已前进同样重新 stage；每次运行最多 3 次 stage，超过即失败并留给次日；tag 后退或分叉立即失败；tag 从不被回拨，mover 不停用。run 以派发接口返回的 id 识别并逐字段核对，清单摘要按下载得到的 `SHA256SUMS` 文件字节计算，所有等待有上限。门例外（owner 2026-12-07 批准）：`internal-publish.yml` 的 `publish` 作业是「`actions: write` 只给手工 dev 发布」这条权限门（`tests/support/ci_download/gate_scope_policy.py`）的唯一登记例外，因每日自动发布必须由定时作业派发；例外按该文件的整体形状成立——触发恰为 `schedule` 与 `workflow_dispatch`、作业条件逐字为 `github.ref == 'refs/heads/dev'`、顶层 `permissions: contents: read`、全文不引用任何 secret、只派发 internal 轨道——既有 6 对授权（`release-tag.yml` 的 tags、releases、dispatch，`wheel-release.yml` 的 admit、publish，`pypi-publish.yml` 的 candidate）及其条件不变，仍要求触发恰为 `workflow_dispatch`。缺口清单第 2 项（internal wheel 重发布作业）随之关闭；第 5 项中 internal 的标题部分关闭：资产替换成功后 Release 名称设为 `internal @ <构建 SHA 前 8 位>`，已是该名称不改，dry-run 只打印，Release 说明正文仍不更新，nightly 标题仍为固定名称。第 4 项（nightly 双 E2E 晋升）仍待修。定时触发、由 `GITHUB_TOKEN` 派发的 run 通过 wheel-release 的 admit、以及 stage 与 publish 的真实时长和竞速，待合入后实测（UNKNOWN）。
- 进展（2026-12-08，第 2 步首次实测假绿，已修）：现象：`internal-publish.yml` 首次 `workflow_dispatch` 的 run 显示 success，但发布步骤 0.2 秒结束、零输出、没有派发 wheel-release；没有写入发生，R2 与 Release 未变。根因：`scripts/ci/internal_publish.py` 没有 `if __name__ == "__main__":` 入口，工作流以 `python scripts/ci/internal_publish.py` 执行文件，文件只定义函数即以 0 退出；`tests/tooling/release/publish/test_internal_publish.py` 全部 import 模块后直接调 `run()`/`main()`，没有一条按工作流的方式执行文件，变异测试与审阅都看不到。修法：补上入口；新增 `tests/tooling/release/publish/verify/test_internal_publish_entry.py`，从工作流 `run:` 步骤读出命令原样以子进程执行（`gh`、公网清单、git remote 均为本地替身），无入口时红、有入口时绿；新增 `tests/tooling/ci/workflow/test_run_scripts_have_entry_points.py`，对全部工作流 `run:` 的 Python 脚本做入口结构断言（ast 判定，集合非空且含已知脚本），在 dev `99819de1` 上只报 `internal_publish.py` 一个。教训：新增被工作流执行的脚本，至少一条测试按工作流命令执行文件，import 后调函数的测试看不到缺入口；首次实测读步骤输出而非只看作业结论，success 而无预期输出行即失败。修复合入后的真实 `workflow_dispatch` 实测待补（UNKNOWN）。
- 进展（2026-12-08，第 2 步实测 2）：internal=797721ce；stage 47955276596 与 publish 47956690154 均由 GITHUB_TOKEN 派发并过 admit、success；R2 五个 wheel `+g797721c`，Release 名 `internal @ 797721ce`，隔离 Linux 安装通过；时长 stage ≈9.5 min、publish ≈1.5 min；发布器 run 47955224980 因派发后首读 404 失败（现象：publish 派发后同一秒首读，`gh api` 读 `actions/runs/47956690154`，gh 的 stderr 为 `gh: Not Found (HTTP 404)`、退出 1，`read_run` 抛 `CalledProcessError`，发布器以 traceback 退出 1，没写 summary 与 `published=`；publish run 自身随后 success，R2 与 Release 已更新。根因：run 由派发接口返回 id，刚派发时该 id 尚不可读，而发布器把任何 gh 失败都当作立即失败，首读 404 即崩；stage 的首读恰好赢了同一竞速。修法：只对「本次等待中尚未成功读到过」的 run 容忍 HTTP 404，且仅当 gh 退出 1 且 stderr 恰为那一行；按 `POLL_SECONDS` 重读，上限 `MAX_UNSEEN_READINGS = 8`，即第 8 次 404 失败、其间 7 次等待共 3.5 分钟，计入 `MAX_POLLS`；读到过之后的 404 与其它任何失败——非 404 的 gh 失败、超时、JSON 错——照旧立即失败；gh 的 stderr 原样写回，不吞），定时触发首次实测待 2026-12-08 15:50Z（UNKNOWN）。
- 进展（2026-12-11，nightly 自动晋升已实现，Gap 1）：新增 `.github/workflows/release-nightly-promote.yml` 与 `scripts/ci/nightly_promote.py`，`e2e-lark-credentialed.yml` 增加 `run-name: E2E Lark credentialed ${{ inputs.sha }}` 供证据匹配。维护者在 dev 上手动 dispatch（D7），`dry_run` 默认 true 只读证据。`admit` 核实候选在 dev 历史里并读四项证据：候选上完成的 nightly-full 成功 run（schedule 或 dispatch，D5）、最近一个已完成的 dev push gate 必须绿且候选是其 head 的祖先（进行中的 run 不作裁决，最近完成为红即 RED，D4）、同一 SHA 上标题精确匹配的成功 E2E-004 与 macOS isolated E2E（D6）；不设时间窗（D13）。四项全 PASS 才 `ready=true`；`promote` 经 step 内 mint 的 release App token 调 `Tracks.nightly(候选)`（唯一写者，stable floor、只快进、lease 不变），随后读回 tag；`publish` 以读回的 nightly（不是候选、不用 promoted 当闸门）按既有 stage→publish 两段式派发 `wheel-release.yml`，公网 manifest 决定 NO-PUBLISH，轨道在 stage 期间前进则最多 3 次重 stage，回拨或分叉即失败。证据在 admit 只读一次（Q1-1），promote 不重读；证据不全退出 0、NOT-READY、tag 不动，promoter 不代发 nightly-full。缺口清单第 4 项（nightly 双 E2E 自动晋升）的实现随之落地；在 Gap 2（macOS isolated E2E 迁入 CI）落地前 macOS 一项恒为 MISSING，只能 dry run 且结果 NOT-READY，这是 fail-closed 的预期行为（D8）。首次真实 dry run 需 t1rd 另行批准，证据 API 的实际应答与 App 推送越过 track-tags ruleset 待实测（UNKNOWN）。
- 负责人：发布线。

## KP-258 签名身份 `check` 偶发误报 identity not found：`grep -q` 提前退出，pipefail 下写端 SIGPIPE

- 决定：已修复（v0.5.5.6，#488）
- 核实依据：#488 修正签名检查在 pipefail 下提前关闭读取端的行为，#489 处理相关脚本（`b1627df83f`）。

- 现象：dev `ff983f1b07` 的 gate run `48102833188` attempt 1、job `147621741781`（pytest (4)）中，`tests/tooling/release/shell/signing/test_identity_setup_behaviour.py::test_check_fails_when_the_key_cannot_sign` 断言 `'unlock' in result.stdout` 失败：`check` 打印 `non-interactive signing: FAIL (identity <sha1> not found in <keychain>)`，没有走到 codesign，也就没有解锁提示。attempt 2 通过。
- 影响：真实 Mac 上的 `scripts/build/setup-macos-signing-identity.sh check` 可能在身份确实存在时误报 identity not found 并以 1 退出；`check` 只读，不写钥匙串，也不改任何状态，重跑即可通过。同一形状还在 `identity_section`（`security find-identity | awk '/Valid identities only/{exit} …'`）、`identity_is_valid`（`security find-identity -v | grep -q`）与 `intermediate_present`（`security find-certificate -a -Z | grep -q`）：输出超过写端一次写完的量时，`check` 会因 `set -e` 在 `section=$(identity_section …)` 处无提示退出，或把有效身份报成 not valid、把已有的 G2 中间证书报成 missing，`import` 会以 "is not valid for code signing" 失败。
- 根因：脚本在 `set -euo pipefail` 下运行。原第 697 行 `printf '%s\n' "${section}" | grep -q "^ *[0-9][0-9]*) ${identity} "` 中，bash 的 printf 往管道按行各写一次（strace：5 行的 section 共 5 次 `write`）；`grep -q` 读到第一处匹配就退出，printf 的下一次写收到 SIGPIPE（退出码 141），pipefail 让整条管道失败，于是 `elif !` 分支把「找到了」当成「没找到」。另外三处的写端是 `security` 本身，输出分多次写时同理。
- 实测：把第 697 行的结构放在 fake 的 section 上，`taskset -c 3` 钉在一个核上跑 20000 次，失败 2 次，`PIPESTATUS` 为 `[141 0]`；去掉 pipefail 的对照 0 次；不钉核 0 次。本机把原测试 8 路并行各跑 200 次、整个签名目录 `-n 8` 跑 3 轮（每轮 307 passed、4 skipped）均为绿，说明靠时序复现不可行。改用加长列表的新测试后，未修复脚本上连跑 20 次，每次 4 例全红，失败信息分别为 not found in、not valid、intermediate: missing。
- 修复：上述四处的读端改为读到输入结尾：`grep -q` 换成 `grep -c` 再比较计数，awk 的 `exit` 换成标志变量；`team_from_subject` 的 `| head -n 1` 同形（其失败状态被参数位置的命令替换丢弃，输出不变），一并换成 `sed -n 1p`。here-string 可以去掉管道，但脚本既有规则禁止 here-document 与 here-string（bash 3.2 用临时文件承载），由 `test_forbidden_constructs_are_absent` 守护，故不用。脚本文件头决策块记录此规则。测试侧 fake `security` 增加 `FAKE_PAD`，把列表加长到远超管道缓冲（20000 行），并以默认动作接收 SIGPIPE，与真实工具一致；新增的三个测试由此确定性地复现，不依赖时序。同一结构也出现在 `scripts/ci/ci-ensure-rust.sh`（`verify_tools` 的 rustc host 检查，会拒绝匹配的 host）与 `scripts/verify/tagaccept.sh`（条件 ③ 的摘要检查，会把带摘要的绿运行报成 NO summary line），已由 #488 之后的跟进 PR（分支 `fix/ci-scripts-sigpipe`）改为从 here-string 读取已捕获的值，并各有一个先红后绿的测试（这两个文件不禁止 here-string）。
- 规避：修复前遇到该误报时重跑 `check`。
- 依据：gate run `48102833188` attempt 1、job `147621741781`；上述 strace 与钉核计数；本 PR 的先红后绿与变异对照。真实 macOS 上的 `check` 未在本次运行（UNKNOWN）。
- 负责人：发布线（release-0555）。

## KP-259 restore 结算测试偶发红：1 秒启动超时在 CI 负载下被超过，测试桩缺 `mark_harness_failed`

- 决定：已修复（v0.5.5.6，#521）
- 核实依据：`tests/daemon/application/restore/test_daemon_restore_settlement.py:115,210,250` 已为 `_StubDesiredState` 补齐 `mark_harness_failed` 与 `load` 契约方法，并将慢启动用例超时由 1 s 提升至 `_RESTORE_START_TIMEOUT_SECONDS`（30 s），同时新增签名对齐守护测试（`979f7a44bc`）。

- 现象：#489 的 gate run `48194000449`（job `147928874796`）与 dev `ad04d3df48` 的 gate run `48241829442`（job `148090500338`，pytest (2)，1 failed / 8623 passed）中，`tests/daemon/application/restore/test_daemon_restore_settlement.py::test_restore_returns_when_a_lifecycle_effect_owns_one_target` 报 `RuntimeError: AttributeError: '_StubDesiredState' object has no attribute 'mark_harness_failed'`；#489 所在 dev 提交 `422ae1d91f` 自身的 gate 为绿，`ad04d3df48` 的 gate 未重跑。
- 影响：只影响测试，产品行为不变；会挡住 dev push gate，从而挡住 internal 指针前进。
- 根因：该用例 `start_timeout_seconds=1.0`，CI 负载下启动计时器超时使一个目标判失败，restore 经 `_persist_restore_failure` 提交 `MARK_HARNESS_FAILED`，而桩没有这个方法。只补桩不够：桩按生产语义在无行时返回 `False`，restore 判 `"Failed restore status was not committed"` 并拒绝整批；探针中启动慢 1.5 秒时，1 秒超时抛该错误，30 秒超时返回 `(3, 2, 0, 1)`。
- 修复：桩补 `mark_harness_failed` 与 `load`，签名与行为对齐 `DesiredStateStore`，并修正现有返回注解；新增确定性启动失败测试；新增契约检查（桩的公开方法签名须与 `DesiredStateStore` 一致，且覆盖 restore 可达方法，操作名取自 `DesiredStateOperation`）；用例启动超时改为 30 秒，新增慢启动测试（1 秒红、30 秒绿）。
- 规避：修复前遇到时重跑失败作业。
- 依据：上述两次 gate run；探针；本 PR 的先红后绿与两次变异对照。
- 负责人：发布线（release-0555）。

## KP-260 强制 DERP 时 Tailcat 服务端重绑后关闭挂起

- 决定：已修复（v0.5.5.6，#345）
- 核实依据：#345 在 `sidecar/mobe-tailcat/go.mod` 引入含上游修复 `1daa21f553de` 的依赖版本，覆盖强制 DERP 下重绑后关闭挂起的路径（`69af8c6b0c`）。

- 现象：Android G0 的宿主探针已完成认证收发和 TCP 半关闭，但触发 `tailcat.Server.Close()` 后未正常退出；原中继恢复也没有解除挂起。关闭前打印的标记不代表进程已退出。
- 影响：在验证过的 macOS 宿主强制 DERP 路径，关闭会一直等待 WireGuard 的两个 UDP 接收协程。在默认网络配置和其他平台上的触发范围未验证；移动端 G0 的客户端验收结论不因此改变。
- 规避：旧版本没有验证过能保留强制 DERP 的干净关闭规避。探针应以真实退出码为准，超时保留协程栈并记录失败；强制回收测试进程不算干净关闭。
- 原决定：采用含上游修复 [`1daa21f553de`](https://github.com/tailscale/tailscale/commit/1daa21f553deb5abdbfdec6c97fc7254b44a7782) 的固定依赖 `tailscale.com v1.107.0-pre.0.20261206151203-1daa21f553de`，构建 Go 钉为 1.27.4，Tailcat API 和版本不变。重绑持锁时先关旧连接，再发布新连接；不以超时返回掩盖遗留协程，不使用 fork 或 overlay。候选尚未合入或发布。
- 依据：旧锁 `tailscale.com v1.103.0-pre.0.20260929142145-a0e471a35b8f` 的强制 DERP 分支在 `magicsock.bindSocket` 替换 UDP 占位连接时未关闭旧值。不重绑时关闭返回；等两个 UDP 接收协程就绪后只增加一次 `Rebind`，即可复现 `Device.BindClose` 挂起。新增回归还覆盖真实 `tailcat.Server` 的认证收发、TCP 半关闭、停中继负对照、同端口恢复后的再次收发，以及有无陌生客户端的对照。旧锁在这些收尾场景失败；新锁下 `Server.Close` 返回，原两个接收协程退出，测试子进程正常退出。
- 负责人：Tailcat sidecar 与依赖维护者。

## KP-270 登录刷新在锁外读凭据、发请求，并发两次会重放同一 refresh token

- 决定：已修复（v0.5.5.6，#376）
- 核实依据：#376 已合入并后经 `bfe1e026bc1a` 迁入 `src/mobe/core/domain/cells/kinds/user/onboarding/credentials/refresh.py:207-372`，读凭据、discovery、token 刷新与写回全段持 `IdentityTransactionLock` 单飞，并发刷新不再重放同一 refresh token（`15d902f658`）。

- 现象：`core/app/login/flow.py::refresh_access_token` 先在锁外读 `secrets/login.json`、再在锁外向 token 端点发 `grant_type=refresh_token`，只有写回轮换值时才取身份事务锁（默认最多等 15 s）。两次刷新同时进行时，会各自读到同一个旧 refresh token 并各发一次；第二次写回因比较不一致被丢弃。
- 影响：BetterAuth（`@better-auth/oauth-provider` 1.7.28，`refreshTokenReuseInterval` 为默认 0）对已轮换 token 的第二次使用回 `invalid_grant`，并按 `(clientId, userId)` 吊销该用户在 `mobe` 客户端下的全部 refresh token，所有设备都要重新登录。现实触发路径是 `mobe org member invite`：短链线程在 3 s 后被放弃但刷新仍在后台跑，用户再发一次邀请即形成并发。
- 规避：修复前避免短时间内连续执行邀请命令。
- 原决定：修复中。读凭据、discovery、token 请求、写回整段在 `IdentityTransactionLock` 内进行；等锁有上限（`lock_timeout` 默认 10 s，且不超过调用方预算），拿不到锁时报 `CREDENTIAL_BUSY`，不发任何请求。写回前的比较保留为最后一道防线；比较不一致时报 `CREDENTIAL_WRITE_CONFLICT`，不静默丢弃。持锁时长从原来的毫秒级变为一次网络往返，最长约 30 s；期间以 `timeout=0` 取锁的首次运行身份栅栏和 bootstrap 锁会直接失败，属已知代价。
- 依据：`tests/shell/login/refresh/test_single_flight.py`，假 issuer 按 BetterAuth 语义实现单次使用、轮换和重放后整族吊销。修复前两路并发时 issuer 收到 `['rt-0', 'rt-0']`；修复后收到两个不同的值，本地与 issuer 当前值一致，没有整族吊销。⑤ L2 删除 CLI 刷新包装后，该文件的两路竞争方改为 daemon 的邀请短链（`mint_invite_short_link`），断言不变。⑤ L1（2026-12-08）把邀请短链的刷新迁进 daemon 后，现实触发路径变成 daemon 内的线程互斥：`tests/daemon/identity/invite_short_link/test_refresh_semantics.py` 钉住两个并发短链、短链与 mint 并发时发出的 refresh token 不同，锁忙时什么都不发。锁在同一进程的线程之间也互斥，只在 macOS 上实测过；Linux 由公开 CI 覆盖，Windows 未测。
- 负责人：User Cell 身份线。

## KP-271 issuer 已轮换但应答未写回时，本机留着旧 refresh token

- 决定：已修复（v0.5.5.6，#376）
- 核实依据：#376 已合入并迁至 `src/mobe/core/domain/cells/kinds/user/onboarding/credentials/refresh.py:264-372`，发送刷新前将待消耗 token 摘要写入 `refresh-intent.json`，仅在明确结果时清除，中断后下次直接报 `REFRESH_INTERRUPTED` 避免整族吊销。CLI 短链退出等待已随 #466/#506 移除（`15d902f658`）。

- 现象：token 请求已被 issuer 接受并轮换，客户端却没收到或没保存应答（应答丢失、客户端超时、写盘失败、进程退出）。本机仍持旧 refresh token，下次刷新就是重放。不需要崩溃也能触发：短链预算 3 s，邀请命令把它直接用作 token 请求的超时；token 端点慢于 3 s 时，CLI 会正常退出而 issuer 仍完成轮换（2026-12-07 用隔离 home 和本机假 issuer 实测：token 端点延迟 6 s，CLI 3.15 s 后退出，本地停在旧值）。
- 影响：与 KP-270 相同，下次刷新会触发整族吊销，该用户所有设备都要重新登录；用户只看到“短链不可用”。
- 规避：修复前遇到短链超时后，在本机重新登录一次，不再用旧值刷新。
- 原决定：修复中，分两部分。(1) token 请求有自己的预算（30 s），短链的 3 s 只决定是否显示短链；刷新在独立线程跑，首次刷新时注册退出钩子，CLI 输出结果后在退出前最多再等 30 s，等刷新写回。(2) 发请求前把要花掉的 token 的 SHA-256（不存 token 本身）持久写进 `secrets/refresh-intent.json`。只有应答能证明结果时才删除：写回成功、确实未轮换，或 4xx 的 OAuth 错误 JSON。传输错误、5xx、非 JSON 应答和写盘失败都保留意图。下次刷新若发现意图仍指向当前 token，不再发送，报 `REFRESH_INTERRUPTED` 并提示 `mobe login`；邀请命令把它显示为 `SHORT_LINK_RELOGIN_REQUIRED`。意图指向别的 token（新登录或已写回）时视为过期并删除。discovery 失败时还没写意图，离线不会废掉本机登录。代价：issuer 前面的网关返回一次 5xx，本机也要重新登录。
- 依据：`tests/shell/login/refresh/`（⑤ L2 起经邀请短链驱动，第二次刷新为 `SHORT_LINK_RELOGIN_REQUIRED`）。应答丢失、5xx、写盘失败三种情况下，第二次刷新不发请求，issuer 只收到一次，没有整族吊销。慢响应按比例缩小到 0.5 s 预算、1.0 s 应答，在进程内和真实 CLI 子进程里都验证了本地最终等于 issuer 当前值。⑤ L1（2026-12-08）删除了 CLI 短链逻辑及其退出前等待，也删除了验证它的 `tests/shell/invites/test_shortlink.py` 与 `tests/shell/login/refresh/test_shortlink_budget.py`：短链改由 daemon 刷新，刷新线程在常驻进程里跑完 30 s 预算并写回，不再需要退出钩子。对应用例迁到 `tests/daemon/identity/invite_short_link/`：`test_budget_and_proxy.py` 的慢响应（0.5 s 显示预算、1.0 s 应答，之后本地等于 issuer 当前值），`test_refresh_semantics.py` 的应答丢失与 5xx（首次即 `SHORT_LINK_RELOGIN_REQUIRED`，第二次不重放）。修复前这些用例全部按断言失败。BetterAuth 1.7.28 支持 `refreshTokenReuseInterval`：在这个秒数内，用已轮换 token 发同样的请求会拿回存档的同一份应答，可从服务端缓解本问题。本仓库的 BetterAuth 配置未设置该项（为 0），本修复不依赖也不修改它。该结论只读了 dist 源码，未实测。
- 补充（#2504）：登录服务明确答复「繁忙」时，请求没有被受理，refresh token 未被使用，因此清除意图、保留登录，稍后再试；只认该服务自己的答复格式。其他结果未知的情形（超时、5xx、重定向、无法识别的答复）仍按本条处理，意图保留并要求重新登录。
- 负责人：User Cell 身份线。

## KP-280 隔离 `HOME` 下 `mobe doctor` 恒为退出码 1：`daemon-service` 按契约报 `service-account-home-mismatch`

- 决定：不修（按契约设计；隔离环境按 `--json` 的逐项检查判定）；核实 2026-12-14
- 核实依据：按契约刻意不修。`src/mobe/core/app/operations/service/identity.py:111-121` 的 `require_account_home` 仍依据 `contract/daemon-lifecycle/service-supervision.md:42-43` 对非 passwd 账号目录的 `HOME` 报 `service-account-home-mismatch`，使隔离 `HOME` 下 `mobe doctor` 的 `daemon-service` 恒为 `fail`（退出码 1）。

- 现象：只要 `HOME` 不是当前账号在 passwd 里的 home，`mobe doctor --json` 的 `daemon-service` 检查就报 `status: fail`，`metrics.reason` 为 `service-account-home-mismatch`，`detail` 为 “HOME does not match the supervisor account home; changing HOME does not isolate the per-user service manager”，于是整体 `ok:false`、退出码 1。2026-12-07 在 dev `69546d4a00` 上用 `env -i` 沙箱实测（HOME、XDG、TMPDIR、`MOBE_HOME` 都指向临时目录，`MOBE_NETWORK_ISOLATED=1`）。空 home 上的结果是 0 ok / 4 warn / 2 fail，另一条 fail 是 `daemon`（还没有 daemon，属预期）。`mobe init --no-service --json` 之后是 0 ok / 6 warn / 1 fail，唯一的 fail 就是这一条。其余 warn 都来自未登录或源码 checkout 没有 sidecar，属预期。#152 的 wheel 冒烟也看到了同一条 fail。
- 影响：只影响测试、冒烟与隔离验收。隔离 home 下 doctor 的退出码不能当作绿门，因为它永远是 1。真实账号 home 不受影响。
- 规避：隔离 `HOME` 下按 `--json` 的逐项检查判定，不看退出码。`daemon-service` 报 `service-account-home-mismatch` 视为预期，其余各项照常判定。
- 原决定：不修，这是契约规定的行为。拒绝在任何真实管理器命令（包括只读探测）之前发生，doctor 不会替一次性的 `HOME` 去查询真实用户的管理器。要让隔离环境下 doctor 变绿，就得把这一条改成 `unknown`，这是契约变更，需要 owner 决定。
- 依据：`contract/daemon-lifecycle/service-supervision.md` 第 39–44 行（第 43 行：“Doctor reports this as a failed `daemon-service` check with `metrics.reason`”）；`src/mobe/core/app/operations/service/identity.py` 的 `require_account_home`；`tests/daemon/application/transport/test_daemon_zenoh_failloud.py` 断言 `metrics.reason == "service-account-home-mismatch"`。相关条目：KP-093（管理器启动的 daemon 无法隔离）、KP-237（同一契约下隔离 `HOME` 无法验证升级后的自动重启）。
- 负责人：per-home service line。登记人：t26d（2026-12-07，t1rd 裁定不修）。

## KP-281 交互式 Codex 成员刚退出就恢复，偶发 `AGENT_ALREADY_RUNNING`：harness actor 先发应答、后发布状态投影

- 决定：已修复（v0.5.5.6，#419）
- 核实依据：`src/mobe/core/app/application/actors/agent_start/preflight.py:143` 已在预检看到同成员投影为 running 时于调用方线程调用 `confirm_member_observation` 并重读 `status()` 才决定是否报 `AGENT_ALREADY_RUNNING`，消除了 reconcile 应答与 facts 观测落定之间的时序窗口（`61989a3c35`）。

- 现象：`tests/daemon/ipc/contracts/agent/inventory/test_unified_member_start.py::test_immediate_codex_resume_after_fresh_launch` 偶发失败。第一次 `agent.start` 成功后，测试把进程置为已退出、执行 `_shelve` 与 `app._harnesses.reconcile()`，再带 `sessionRef` 恢复；恢复请求回 `AGENT_ALREADY_RUNNING`（“Member already running. Use 'mobe agent tui attach' for an interactive member.”），断言在第 952 行失败。CI 上见于 dev `d71abe7b6f` push 的 gate run 47843556214 第 1 次运行（pytest(2)，Linux `-n 4`，1 failed / 9986 passed），第 2 次运行通过。#394 只改了 contract runner 与文档，`src/`、`tests/`、`pyproject.toml`、`uv.lock` 相对 `69546d4a00` 都没有变化。
- 复现率（2026-12-07，Linux 本机，`uv run --with pytest-repeat`，每次运行使用独立的 basetemp）：串行各 0/50（`d71abe7b6f` 与 `69546d4a00` 各跑一次）；4 个进程同时运行并用 `taskset -c 0-1` 绑在 2 个核上，每个进程 25 次，`d71abe7b6f` 为 2/100，`69546d4a00` 为 1/100，失败信息与 CI 相同。#394 之前的 dev 同样复现，不是 #394 引入的。
- 原因：`HarnessActor` 在 `_dispatch_command` 里就发出应答。`_on_reconcile` 在 `src/mobe/core/runtime/harness/actor/behaviors/reconcile.py` 末尾发出 `HarnessTimerCompleted`，而状态投影要等 `_dispatch_command` 返回之后才由 `src/mobe/core/runtime/harness/actor/actor.py` 的 `self._publish()` 发布。`reconcile()` 的调用方收到应答就返回。如果 actor 线程在发出应答和发布投影之间被调度出去，调用方接着读 `status()`，读到的还是上一次发布的快照。快照里的 `running` 是在发布那一刻按 `process.running` 算出来的，那时进程还在运行。`agent.start` 的前置检查 `check_member`（`src/mobe/core/app/application/actors/agent_start/preflight.py`）看到这一行 `running` 为真，就答 `AGENT_ALREADY_RUNNING`。
- 机制验证：在 `d71abe7b6f` 上就地修改真实文件，每种变体串行跑 10 次，跑完用 `git checkout` 还原并核对 `src/` 无差异。(a) 在 `_dispatch_command` 返回之后、`_publish()` 之前，对 `HarnessTimerElapsedCommand` 睡 0.3 s：10/10 失败，都是第 952 行的 `AGENT_ALREADY_RUNNING`；另有 9 个 teardown 错误（“harness domain did not drain before deadline”），是睡眠拖慢后续 tick 的副作用，CI 的失败里没有。(b) 把同样的 0.3 s 放在 `_dispatch_command` 之前，应答和发布一起推迟：10/10 通过。(c) 不改：10/10 通过。
- 影响：只要调用方先等到 harness actor 的应答、再读它的投影，就有这个窗口。表现为刚退出的成员立即恢复时，偶发一次 `AGENT_ALREADY_RUNNING`，稍后重试即可。其他在 `_dispatch_command` 内发应答的命令是否有同样的后果，没有逐一核对。
- 规避：遇到这次 `AGENT_ALREADY_RUNNING` 时稍后重试；CI 上重跑失败的作业。
- 原决定：待定，交 harness actor 负责线裁定。候选修法是先发布投影、再发应答：例如 `_on_reconcile` 在发出应答前调用 `_publish()`，或者让 actor 在本轮发布之后再投递应答。不在测试里加等待来掩盖。PR #305（交互式 Codex 改为由 daemon 管理的终端对，open）修改了这个测试，修复时需要和它协调。
- 依据：CI run 47843556214 的 pytest(2) 日志；`reconcile.py` 中 `_on_reconcile` 末尾的 `_emit_event(HarnessTimerCompleted(...))`；`actor.py` 中 `_dispatch_command` 之后的 `self._publish()`；`contracts.py` 中 `HarnessProjection.publish` 按 `process.running` 计算 `running`。
- 负责人：harness actor / 成员生命周期线（待指定）。登记人：t26d（2026-12-07，t1rd 加急派单）。
- 原因更正（2026-12-07，t26d）：上面“先发应答、后发布投影”不是主要窗口。在这处先发布再应答的修法（未合入）上，T1 在 4 个进程绑 2 个核、每个进程 25 次时仍有 1/100 失败，没有可见改善。真实窗口在更前面：`_on_reconcile` 对 `ProcessOwner` 只调 `refresh()`，提交 `PollFacts` 后不等结果，本轮的判定、投影与应答都用 owner 缓存的 facts，此时仍是 `running=True`。poll 稍后在 owner 的线程落定，再由 observer 发 `ProcessFactsObserved`，actor 处理之后投影才变成 `running=False`。窗口从 reconcile 应答一直延续到这条事件被处理。原有的确定性测试先 join 了 `observe_facts()`，构造的是 facts 已更新的状态，没有覆盖这个窗口。
- 修复（2026-12-08，t1rd 裁定修法 A）：`agent.start` 的预检只在看到同成员投影为 running 时做一次确认观测（`preflight.py` 的 `_confirmed_status`）。确认在调用方线程上等待，不在任何 actor 回合内同步等待（KP-213 规则）；等待上限为从 `agent.start` 起算的剩余预算，最多 10 s。确认之后重读 `status()`，仍 running 才答 `AGENT_ALREADY_RUNNING`；超时或任何异常都按原样拒绝，不放行。harness 门面新增 `confirm_member_observation`（`ManagedHarnessRuntime` 与生产接线用的 `HarnessPortClient` 都有），只回答“已确认”，不暴露 owner 内部。actor 收到确认命令后，在 I/O worker 上跑一次 `process.observe_facts()`，完成后先 `_publish()` 再应答；没有记录或进程时立即发布并应答。预检是否放行只看确认之后重读的 `status()`，不看确认本身是否完成；所以即使确认的是旧代进程、其间同成员已被另一次 start 拉起，重读到 running 仍然拒绝。正因为如此，确认完成不受“stale process I/O completion”检查约束：带 trace 的 600 次 T1 中，窗口命中 11 次，有 5 次是因为成员退出处理已把 `record.process` 置空并递增 generation，确认被当作过期而拒绝；I/O 错误仍按失败处理。确认完成时不应用 facts，facts 只经 owner 自己的观测进入（t1rd：不留防御性代码）。
- 修复验证（2026-12-08，Linux 本机）：新测试 `tests/daemon/harnesses/actors/observation/test_preflight_member_confirmation.py` 有 10 个用例，各按 `ManagedHarnessRuntime` 与 `HarnessPortClient` 两种组合跑，共 20 个，全部通过；修复前这个文件无法收集。其中一个用例在确认旧代进程期间由另一次 start 拉起同成员，断言确认本身完成、请求仍答 `AGENT_ALREADY_RUNNING`。12 个变异各跑 3 次，都按预期被杀死：改为依据确认结果放行、去掉确认、不重读、忽略期限、对不在运行的成员也确认、在 actor 回合内观测、先应答后发布、去掉端口入口、对确认也做 stale 拒绝、去掉无进程时的直接应答、同时去掉无记录与无进程时的直接应答、I/O 错误也算确认。焦点集合（`tests/daemon/harnesses`、`agent` 契约、`dispatch`、`lifecycle`）修复前后对照没有新增失败，两边都有同样 58 个环境性失败。T1 在测试锁下 6 轮、每轮 4 个进程绑 2 个核、每个进程 25 次，共 600 次全部通过，`AGENT_ALREADY_RUNNING` 为 0；trace 显示窗口命中 12 次，12 次都在确认后放行。
- 依据（修复）：`preflight.py` 的 `_confirmed_status`；`reconcile.py` 的 `_on_confirm_member_observation` 与 `_settle_member_observation`；`delivery/__init__.py` 的 `_on_call_completed` 中 `confirm_observation` 分支；`harness_ports.py` 的 `HarnessPortClient.confirm_member_observation`。

## KP-282 协调器测试 `test_coordinator_observes_recovered_work_after_reservation_reply_times_out` 在负载下偶发失败：50 ms 应答超时也计入了预留落盘

- 决定：已修复（v0.5.5.6，#403）
- 核实依据：`tests/daemon/lifecycle/process/manager/coordinator/test_coordinator.py:185` 已包装 `_store.reserve` 并在代理 `tell(BeginOperation)` 中等待预留提交事件后再开始 50 ms 应答计时，负载下预留落盘耗时不再计入应答超时窗口（`26761305b2`）。

- 现象：`tests/daemon/lifecycle/process/manager/coordinator/test_coordinator.py` 的这个测试偶发失败：`submitter.join(2)` 之后 `answers == []`（第 571 行）。提交线程并没有卡住。同一份日志里的 `PytestUnhandledThreadExceptionWarning` 显示，`submit` 在超时分支抛出了 `LifecycleReservationOutcomeUnknown`，线程因此没有往 `answers` 里追加结果。CI 上见于 gate run 47837500712（PR 分支，pytest(1)，Linux `-n`，job 146692181633，1 failed / 8145 passed），第 2 次运行通过。
- 复现率（2026-12-07，Linux 本机，方法同 KP-281）：`d71abe7b6f` 与 `69546d4a00` 各跑串行 200 次，另各跑 4 个进程绑 2 个核、每个进程 100 次，合计 0/1200，本机没有复现。CI runner 上更容易出现，推测和 runner 的磁盘与调度有关，未证实。
- 原因：测试把 `reservation_timeout` 设为 0.05 s。这段计时从 `submit` 把 `BeginOperation` 交给 actor 之后开始，覆盖了 effect worker 取到 `_ReserveWork`、在 SQLite 事务里写入预留并提交的全过程。测试的本意是：预留落盘之后，由 `hold_reservation` 扣住 `ReservationCompleted`，让应答超时，再由超时分支从日志读回预留，答 `ACCEPTED`。负载下 50 ms 内预留还没提交，超时分支里的 `load_reservation` 查不到这一行（`KeyError`），按设计报 outcome unknown。
- 机制验证：在 `d71abe7b6f` 上就地修改真实文件，每种变体串行跑 10 次，跑完还原并核对 `src/` 无差异。(a) 在 `_LifecycleStore.reserve` 开头（提交之前）睡 0.2 s：10/10 在第 571 行失败，都伴随 `LifecycleReservationOutcomeUnknown`。(b) 同样的 0.2 s 放在提交之后、投递应答之前：10/10 通过。(c) 不改：10/10 通过。
- 影响：只影响这个测试，也就是 `reply_times_out=True` 这条路径。产品行为符合设计：超时那一刻预留还没落盘，结果确实未知。生产默认的 `reservation_timeout` 为 2.0 s。
- 规避：CI 上重跑失败的作业。
- 原决定：已修复（t1rd 2026-12-07 裁定只改测试）。测试包住 `_store.reserve`，提交完成后置一个事件；`coordinator._cell` 换成代理（`ActorCell.tell` 是只读属性，不能直接替换），交出 `BeginOperation` 之后先等这个事件再返回，所以 `submit` 的 50 ms 应答计时只从预留提交之后开始。不改产品的超时语义，也没有加大 0.05。
- 修复验证（2026-12-07，Linux 本机，在 `_LifecycleStore.reserve` 开头就地注入 0.2 s 睡眠，跑完还原并核对）：旧测试 10/10 失败（都是 `LifecycleReservationOutcomeUnknown`）；新测试 10/10 通过。不注入时新测试串行 20/20 通过，整个文件 24 passed。变异：注入不变，把代理里等提交事件的那一行删掉，10/10 失败，说明通过靠的正是这次等待。
- 依据：CI run 47837500712 的 pytest(1) 日志（含线程异常的完整栈）；`src/mobe/core/app/lifecycle/lifecycle_coordinator.py` 中 `submit` 的超时分支与 `_work` 的 `_ReserveWork` 处理；`src/mobe/core/app/lifecycle_manager/store.py` 中的 `reserve` 与 `load_reservation`。
- 负责人：lifecycle coordinator 线（待指定）。登记人：t26d（2026-12-07，t1rd 加急派单）。

## KP-283 OrgFS 成员契约测试 `_joined` 偶发 `no-holder-online`：首次 join 赶在 owner 的空间同步建立之前

- 决定：已修复（v0.5.5.6，#405）
- 核实依据：`tests/daemon/orgfs/contracts/members/test_members.py:165` 的 `_joined` 已在首次 `join` 前等待 `owner.runtime._mesh(space.space_id) is not None`，确保 owner 的常驻空间同步就绪后再加入，消除了竞态导致的 `no-holder-online`（`b38074b904`）。

- 现象：`tests/daemon/orgfs/contracts/members/test_members.py::test_joined_non_owner_cannot_change_members_or_meta[state]` 偶发失败：辅助函数 `_joined` 里第一次 `member.facade.join` 抛出 `OrgFsError: no-holder-online`。CI 上见于 #397 的 gate run 47856188341 第 1 次运行（pytest(2)，Linux `-n`），重跑失败作业后通过。#397 没有改 OrgFS 的产品代码或这个测试文件。
- 复现率（2026-12-07，Linux 本机）：`10e26d4bec` 上整个文件串行跑 20 遍，420 passed，没有复现。
- 原因：`create_space` 返回之后，owner 回答成员 holder 查询所用的常驻空间同步（`_new_sync` 建立的 `StateSpaceSync`）是异步建立的。`_joined` 紧接着就让成员 join；负载下 join 先到，owner 还没有能回答的同步，成员端按设计报 `no-holder-online`。机理与 KP-230、KP-232 同类。
- 机制验证（2026-12-07，Linux 本机，dev `ce3f6a0df1`，就地修改真实文件，跑完还原并核对 `src/` 无差异）：在 `src/mobe/core/edge/adapters/storage/replicated_spaces/composition/state/sync.py` 的 `_new_sync` 开头，只对 `node-owner` 睡 0.5 s 或 2.0 s，整个文件各跑 2 遍：旧测试都是 22 failed / 20 passed，22 个失败全是 `no-holder-online`；新测试都是 42 passed。不注入时新旧测试各 5 遍都是 105 passed。
- 影响：只影响这个测试文件里经过 `_joined` 的用例。产品行为符合设计：没有在线 holder 时，join 确实应当失败。
- 规避：CI 上重跑失败的作业。
- 原决定：已修复（t1rd 2026-12-07 裁定只改测试）。`_joined` 在第一次 join 前先断言 `owner.runtime._mesh(space.space_id) is not None`，即等到 owner 的空间同步建立后再 join，与 #294 为 KP-232 加的等待同类（那里用的是 `owner.sync`）。不改产品的 holder 查询语义。
- 依据：CI run 47856188341 的 pytest(2) 日志；`sync.py` 中的 `_new_sync`；本条的注入结果。
- 负责人：OrgFS 线。登记人：t26d（2026-12-07，t1rd 派单）。

## KP-286 operator 在 reconcile 效果在途时重启成员，recheck 被丢弃，cell 一直 DEGRADED 且不自愈

- 决定：已修复（v0.5.5.6，#454）
- 核实依据：#454（`842f0b368c5c`、`fdb19735b4ef`）已修复：在途效果期间到达的 recheck 在 `core.py` 合并记录并于效果结算后同回合补做，`src/mobe/core/app/composition/cells/own_member/effects.py:149` 改用调用上下文判定 `own_launch_in_progress`，避免将 operator 重启误判为 reconcile 自启动而丢弃 recheck（`424f0471d5`）。

- 现象：`tests/daemon/application/actors/harness_args_lifecycle/test_policy_reconcile_real_manager.py::test_a_member_kept_unacknowledged_stays_degraded_across_an_unrelated_edit_and_restart` 偶发失败：第 4 阶段关掉确认故障、operator stop/start 之后，等 cell 回到 ACTIVE 的 `wait_until`（30 s）超时，cell 停在 DEGRADED。CI 上见于 dev `b38074b904` 的 push gate run 47904588266 第 1 次运行（pytest(3)，job 146925828322，1 failed / 8568 passed），第 2 次运行通过。
- 复现率（2026-12-07，Linux 本机）：串行 20/20 通过，4 个进程绑 2 个核、每个进程 25 次，100/100 通过，本机不加注入时没有复现。
- 原因：两处叠加。(1) 测试：第 3 阶段等待的条件「degraded 且 ready」在动作之前就已成立，`wait_until` 立即返回，这时 operator 重启引起的 recheck 链（ENSURE adopted → `adopted-spec-drift` STOP → reconcile 自己拉起的 ENSURE，确认失败后回滚重拉）才刚开始，本机约 0.93 s，测试只睡 1.0 s。负载下第 4 阶段与这条链重叠。(2) 产品：重叠时 operator start 的 recheck 被丢弃，丢弃有两个出口。nudge 端按 actor 名判断「reconcile 自己正在启动」，reconcile 正在拉起同一成员时，operator 的启动被误判为 reconcile 自己的启动，nudge 不带 recheck。core 端 `_members_to_recheck` 要求成员没有在途效果，在途期间到来的 recheck 名被忽略。随后在途的 ENSURE 带着故障仍开着时的确认结果完成，成员回到 ready + policy_failed，之后再没有 recheck，cell 一直 DEGRADED，直到下一个 revision 或再一次 operator 重启。
- 机制验证（2026-12-07，Linux 本机）：用 pytest 插件探针在每次 ENSURE 执行后睡 0.6 s，只改时序，不改逻辑。旧码 3/3 失败，都在第 4 阶段超时，单次约 36.5 s，与 CI 一致。追踪显示第 4 阶段 operator 的 nudge 带 `own_launch=true`，第 3 阶段的 ENSURE 在其后以 `POLICY_NOT_ACKNOWLEDGED` 完成，之后没有 recheck。
- 与 KP-281 的比较：不同类。KP-281 是预检读到的 harness 状态投影落后于进程 facts；本条不涉及投影或 facts 的时序，而是 recheck 在效果在途时被丢弃。
- 影响：真实缺陷。operator 在 reconcile 效果在途时重启成员（例如在策略确认失败后修好 harness 再重启），即使新进程确认了正确的策略，cell 也保持 DEGRADED、不接活。
- 规避（修复前）：再做一次 operator 重启，或推进一次 cell revision。
- 原决定：已修复（t1rd 2026-12-07 裁定改产品，测试修法同 PR）。
  - core（`src/mobe/core/domain/cells/reconcile/core.py`）：recheck 点名的成员若有在途效果、且不在移除中，就记一个待 recheck 标记，多次 recheck 合并为一个，不排队。效果完成后，若成员没有待执行的重启，就清掉标记，并在同一个 actor 回合内以最近一次应用的文档补做一次 recheck，不同步等待。若完成时又发出了下一个效果，补做的 recheck 会发现它在途并重新记标记。漂移重启在等 carrier 时没有在途效果，靠「有待执行的重启」这一条把标记留到重启的 ENSURE 完成。
  - nudge（`src/mobe/core/app/composition/cells/own_member/effects.py`）：「reconcile 自己的启动」改为按调用上下文判定。`_own_start` 调用 `_ipc_lifecycle_start` 期间设一个 `ContextVar`，nudge 与这次调用在同一调用栈上同步执行，所以只有 reconcile 自己那次启动的 nudge 不带 recheck。operator 的启动在别的调用栈上，即使与之同时发生也照常 recheck。不形成循环的依据（Critic V2 P1-B）不变：reconcile 自己的启动不会再触发 recheck。决策块写明为何不按 actor 名判定。
  - 测试：第 3 阶段在 operator stop/start 之后先等成员离开 ready，确认 recheck 已开始，再等「degraded 且 ready」。
- 修复验证（2026-12-07，Linux 本机）：
  - 先红后绿：新增 core 单测（`tests/daemon/cells/reconcile/recheck/test_deferred_recheck.py`）与两条集成测试。集成测试分别扣住在途 ENSURE 的完成和 reconcile 自己的 `_ipc_lifecycle_start`，期间 operator stop/start，放行后断言 cell ACTIVE 且 digest 为模板策略。旧码上 5 条为红。补做条件的单测（漂移重启等 carrier）在去掉补做或去掉标记时为红。
  - 同样 0.6 s 注入、修复后的产品代码：原测试（不含第 3 阶段修法）3/3 通过，改后的测试 3/3 通过。追踪显示 operator 的 nudge 为 `own_launch=false`，recheck 因 ENSURE 在途被记下，该 ENSURE 完成后补做的 recheck 发出 ENSURE 并确认成功。
  - 变异：每个变异就地改真实文件，跑完还原并核对；不改时 19 passed。去掉完成时补做：6 failed；去掉记标记：6 failed；标记不清除：1 failed；改为每次都补（不合并）：1 failed；补做时不看「待执行的重启」：1 failed；改回按 actor 名判定：1 failed；判定恒为 false（去掉防循环）：4 failed。
  - 焦点：`tests/daemon/application/actors/harness_args_lifecycle/` 与 `tests/daemon/cells/` 共 648 passed。
  - 重新验证（2026-12-08，搬到 `intg/t26d-fixes` 的 `35c65fe0b7` 之上，umask 0022，`env -i`）：三个产品文件换回基线版本时，新单测与 `test_policy_reconcile_real_manager.py` 共 6 failed / 13 passed，失败的是 4 条新单测（含漂移重启等 carrier 那条）与两条新集成测试；修复后 19 passed（`kp286-redgreen.log`）。比上面「旧码上 5 条为红」多 1 条：等 carrier 那条在这个基线上也为红。焦点：上述两个目录加 `tests/tooling/architecture/lint`，818 passed（`focus-kp286-intg.summary`）。
- 依据：CI run 47904588266 第 1 次运行的 pytest(3) 日志；`core.py` 中的 `apply_document`、`_members_to_recheck`、`complete_effect`；`own_member/effects.py` 中的 `own_launch_in_progress` 与 `_own_start`；本条的追踪与注入结果。
- 负责人：cell reconcile 线。登记人：t26d（2026-12-07，t1rd 裁定）。

## KP-272 用旧 OIDC 客户端 `hyprial-cli` 登录的设备无法生成加入证明

- 决定：不修，不写兼容代码；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/cells/kinds/user/onboarding/credentials/mint.py:171-178` 固定使用当前客户端标识，未为旧登录态加入兼容逻辑。证明的产品接线情况见 KP-212。

- 现象：成员端加入证明 mint（`IdentityCredentialService.mint_org_join_proof`）固定以客户端 `mobe` 发 refresh grant，因为权威端只接受 `aud == "mobe"` 的 id_token。本机若仍是旧客户端 `hyprial-cli` 签发的 refresh token，issuer 回 `invalid_grant`（客户端不符），mint 报 `NotLoggedIn`（`JOIN_NOT_LOGGED_IN`）。
- 影响：该设备不能加入 org，直到重新登录。不会掉线：BetterAuth 1.7.28 在客户端不符时于吊销 refresh 族之前就拒绝（只读 dist 源码确认，未实测），本机其他用旧 token 的功能不受影响。
- 规避：执行一次 `mobe login`，换成 `mobe` 客户端签发的凭据。
- 原决定：不修，不写兼容代码（t1rd 2026-12-07，符合 owner「不写迁移代码」原则）。合并两个 OIDC 客户端（身份线步骤 ④）后两条路径同样要求重新登录，修复仍是 `mobe login`：CLI 刷新用 profile 的 `client_id`，mint 用固定的 `mobe`，旧 `hyprial-cli` 凭据在两条路径上都会被拒（t1rd 2026-12-08 Q4）。
- 依据：`tests/daemon/identity/org_join_mint/test_mint_errors.py` 覆盖 4xx 拒绝映射为 `NotLoggedIn` 且不触发整族吊销。
- 关联：KP-212。加入证明接线前 `org.join` 不调 mint，本条只在接线后才影响加入；接线后本机登录的客户端须为 `mobe`。
- 负责人：User Cell 身份线。

## KP-273 凭据包的 OIDC 客户端跟随重定向，重定向目标的令牌应答可能被写回本机登录

- 决定：已修复（v0.5.5.6，#401）
- 核实依据：`src/mobe/core/domain/cells/kinds/user/onboarding/credentials/oidc.py:117,178` 已通过 `_RefuseRedirect` 禁止跟随 3xx 重定向并返回 `ISSUER_UNREACHABLE`，且 `mint.py:102,230` 在 refresh 意图落盘后的 3xx 直接报 `NotLoggedIn("relogin-required")`，重定向目标不再被访问或写回本机登录（`94500a0537`）。

- 现象：`core/domain/cells/kinds/user/onboarding/credentials/oidc.py` 的 `OidcClient` 用 urllib 默认 opener，discovery、device 与 token/refresh 请求都会跟随 3xx。issuer 源若返回重定向，目标的应答只要能解析，就会被当成 issuer 的应答：discovery 文档可被替换；成员端加入证明 mint 的 refresh 请求被 302 后，urllib 改用 GET 访问目标，目标给出的 `refresh_token` 会经单飞写回 `secrets/login.json`（org-cell 发现，2026-12-08 用本机假 issuer 复现：mint 访问了重定向目标）。
- 影响：本机登录被换成不可用或外来的 refresh token，之后刷新失败或要求重新登录。旧版 CLI 登录客户端（`core/app/login/oidc.py`）早已以 `follow_redirects=False` 打开，CLI 刷新不受影响；受影响的是 daemon 内经身份凭据服务的 mint 与设备码登录。
- 规避：无需用户操作；修复前 issuer 源不应返回重定向。
- 原决定：已修复（t1rd 2026-12-08）。`OidcClient` 一律不跟随重定向，3xx 报 `ISSUER_UNREACHABLE`，重定向目标不会被访问。token 请求收到 3xx 时按「结果未知」处理：refresh 意图保留，下次刷新报 `REFRESH_INTERRUPTED` 要求重新登录（与 KP-271 一致）。「验签前写回轮换值」保持不变：issuer 一旦轮换，旧值在服务端已作废，不写回只会丢掉登录；理由写在 `credentials/mint.py` 文件头。成员端 mint 在 refresh 意图已落盘后失败（token 3xx、5xx、超时、应答丢失）时，首次即报 `NotLoggedIn("relogin-required")` 要求重新登录，不再先报「稍后重试」：依据 KP-271 的意图语义，下一次必是 `REFRESH_INTERRUPTED`（t1rd 2026-12-08）；意图未落盘的失败（discovery 失败含 3xx、连不上、锁忙）仍是 `IssuerUnavailable`。CLI 刷新也已走同一客户端（步骤 ④ 删除了旧 CLI 客户端，t1rd 2026-12-08 Q1），3xx 同样报 `ISSUER_UNREACHABLE`。
- 依据：`tests/daemon/identity/oidc_client/test_no_redirect.py`：discovery 与 token 请求遇 302 都报错且重定向目标未被访问；mint 经 token 端点 302 时失败，本机 refresh 仍是原值。修复前三条按断言失败。CLI 刷新的 3xx 用例 `tests/shell/login/oidc_merge/test_refresh_redirect.py` 已随 ⑤ L2 删除 CLI 刷新包装而删除；daemon 内的邀请短链见 `tests/daemon/identity/invite_short_link/test_refresh_semantics.py` 的 `test_kp273_a_token_redirect_is_not_followed_and_is_relogin`，`/j` 自身的 3xx 见 `test_outcomes.py` 的 `test_a_redirect_is_refused_and_the_token_is_not_forwarded`。mint 映射见 `tests/daemon/identity/org_join_mint/test_mint_errors.py` 的 `test_token_redirect_is_relogin_required`、`test_token_timeout_is_relogin_required`、`test_server_error_is_relogin_required`、`test_lost_answer_is_never_replayed` 与 `test_discovery_redirect_is_issuer_unavailable`。
- 负责人：User Cell 身份线。

## KP-284 cli-blackbox 的 live doctor 检查只认三态与退出码 0/1，产品 doctor 有第四态 `unknown` 与退出码 10

- 决定：已修复（v0.5.5.6，#416）
- 核实依据：`contract/cli-blackbox/run.py:27-29,714` 与 `contract/cli-blackbox/README.md` 已同步 sealed doctor 四态（`ok`/`warn`/`fail`/`unknown`）与退出码规则（有 fail 退 1、无 fail 有 unknown 退 10、否则退 0），与产品实现对齐（`b2dd9c718b`）。

- 现象：`contract/cli-blackbox/run.py` 的 live doctor 检查要求 `summary` 恰好等于 ok/warn/fail 三项计数、`ok:false` 时退出 1；`contract/cli-blackbox/README.md` 也写着 doctor 的 `ok:false` 退出 1。产品的 doctor（`src/mobe/cli/commands/doctor/commands.py` 的 `_doctor_exit_code` 与 `doctor`）有第四态 `unknown`（检查根本没能问到），`summary` 恒含 `unknown` 键，fail 为 0 且 unknown 大于 0 时退出 10、`exitCode` 为 10。只要 `summary` 含 `unknown` 键，runner 的相等断言就必然失败。`unknown` 与 exit 10 约在 2026-11-02 进入产品，`contract/cli` 与 cli-blackbox 都没有记载。
- 影响：只影响 cli-blackbox 带 live 检查的完整运行（`--isolated-only` 不跑 live 检查）。产品行为不受影响。
- 规避：修复前按 `--json` 的逐项结果判定 doctor，不看这条 live 检查。
- 原决定：已修复（t1rd 2026-12-07 裁定：写进契约，不退回三态）。sealed doctor 的四态为 ok/warn/fail/unknown，`summary` 恒含四个键；有 fail 退出 1，否则有 unknown 退出 10，否则退出 0；`exitCode` 等于退出码，`ok` 当且仅当退出 0；`unknown` 也是非 ok 行，同样要带 action。legacy schema 不变（退出 0 或 1）。契约文字在 `contract/cli-blackbox/README.md`，runner 同一 PR 同步。
- 依据：`src/mobe/cli/commands/doctor/commands.py` 的 `_doctor_exit_code` 与 `doctor` 中 `typer.Exit(code=10)`；`contract/cli-blackbox/run.py` 的 `live_doctor_contract`；清单 `live5-cli-blackbox-inventory-2026-12-07.md` 的 L3b。
- 负责人：CLI 契约线。登记人：t26d（2026-12-07，t1rd 裁定）。

## KP-285 `mobe doctor` 有 14 处非 ok 行构造时不带 `action`，违反 sealed schema“每个非 ok 行都带可执行 action”

- 决定：已修复（v0.5.5.6，#423）
- 核实依据：#423 已为实际缺失的 13 处非 ok 检查构造点在各自检查模块内补全可执行 `action`（恢复模型目录状态规则、改称模型网关并去掉 zenoh action 中的文本管道），由 `tests/shell/cli/lifecycle/doctor/test_doctor_actions.py` 全量守护（`0fdc37db8e`）。

- 现象：sealed doctor schema v1 要求每个非 ok 行都带 `action`（非空的 `command` 与 `description`）。2026-12-07 在 dev `fb08c1db32` 上用 `env -i` 沙箱跑 cli-blackbox（runner 自建隔离 home 与 daemon）：有 daemon 时 `pac-gc` 的 warn 行没有 `action`（`detail` 里写了命令，但没放进 `action`）；没有 daemon 时 `upgrade-steps` 的 warn 行也没有。按 AST 扫描 `src/mobe/cli/commands/doctor`，构造时不带 `action`、之后也没有统一补默认值的非 ok 行共 14 处：`checks/names.py` 3 处、`checks/org_metadata.py`（之后只在部分分支补上）、`commands.py` 的 maintenance-tick（fail）、pac-gc（warn）、lark-inbound、`model_catalog.py` 2 处、`route_session.py`、`upgrade_steps.py`、`zenoh.py` 3 处。
- 影响：用户看到非 ok 的检查，却不知道下一步该做什么。cli-blackbox 的 live doctor 检查因此保持红色（其余 live 检查已绿）。
- 规避：按 `detail` 文字自行判断下一步。
- 原决定：已修复（t1rd 2026-12-07 先裁定产品逐项补 action、不放宽契约，并要求文案写具体下一步（命令或要改的东西）；2026-12-08 裁定落点：文案写在产出该行的检查模块里，与原有约 20 条同处，`commands.py` 不补默认值、不拼通用文案）。原登记里的「daemon 侧产出」与现状不符：doctor 的检查全部在 CLI 进程里（`src/mobe/cli/commands/doctor/`），daemon 只给数据，`names`、`upgrade_steps` 还有无 daemon 的离线路径；那一层结构问题另记 KP-292。
- 修复时的更正（2026-12-08）：逐行用测试核对后，缺 action 的构造点是 13 处而不是 14 处。`checks/names.py` 3 处、`commands.py` 3 处（maintenance-tick 的 fail、pac-gc、lark-inbound 的 starting warn）、`model_catalog.py` 3 处（fail/warn 一个判定函数、unknown 一个）、`route_session.py` 1 处（healed 的 warn；fail 那条原本就有）、`upgrade_steps.py` 1 处（unavailable；pending/legacy 那条原本就有）、`zenoh.py` 3 处（not-reported、rebuild 无起始时间、never-connected）。`checks/org_metadata.py` 是原扫描的误报：它的两个 warn 分支和 `routine-addresses` 的 warn 分支原本都带 action；lark-inbound 的 unknown-telemetry warn 也原本就有。模型目录 `fail` 同时命中 `model-not-found` 与 `catalog-unavailable` 时，action 指向前者（更具体），状态不变。
- 修复验证（2026-12-08，base `5ceb717e0f`，即 #416 的 head；首轮数字，评审修正后的数字见下一条）：新测试 `tests/shell/cli/lifecycle/doctor/test_doctor_actions.py` 首轮共 30 例，逐个覆盖 13 个构造点，另 8 例守住原本就有 action 的行。未改动的 base 上 22 failed / 8 passed，22 条失败全部是 `has no action` 断言；修复后 30 passed。同一组测试文件在分支与干净 base 上对比：228 个共同 node id 状态零变化（219 passed → 219 passed，9 failed → 9 failed，逐 id 相同），那 9 条在 `tests/shell/cli/lifecycle/service/`（daemon stop 路由），干净 base 上同样失败，与本修复无关。action 里点名的 17 条命令逐条对真实 CLI 核过 `--help`（exit 0）；核对中改掉两处写错的命令（`mobe upgrade` 不存在，应为 `mobe daemon upgrade`；`doctor --json` 是单行输出，不能靠 grep 定位行）。门禁：structure 0、boundaries（完整 base SHA）0、ruff 通过。全量 pytest 本地未跑，由 CI 四个分片跑。
- 评审修正（2026-12-08，PR #423 首轮 CI 红，两处都是本修复引入的）：
  - 模型目录行的状态被改坏：加 action 时的判定把「网关不可用」一律升为 `fail`，而原有规则是只有成员出现 `model-not-found` 或 `catalog-unavailable` 才 `fail`，网关不可用而成员只是未绑定或为空时是 `warn`。经 HTTP 的用例 `test_model_catalog_reports_offline_and_unbound_over_http` 因此断言 `fail == warn` 失败。本地没拦住的原因是新增测试只断言「有 action」，没有断言状态。修正：恢复原有三条状态规则，先定状态再选 action；网关不可用时不论状态 action 都指向网关（`magpie daemon status`），因为网关不列出任何模型时无法保存选择。新增 17 例状态表与 2 例 action 指向的测试，新测试文件共 49 例：在未改动的 base 上 38 failed / 11 passed，38 条全是 `has no action`；在修正前的提交 `22c3450bf6` 上 5 failed / 44 passed，其中 4 条是 `assert 'fail' == 'warn'`（输入都是网关不可用且无失效成员），1 条是 action 命令仍写着 `mobe user provider list`；修正后 49 passed。
  - 术语门失败：`model_catalog.py` 里 3 行出现了 `provider`。`tests/tooling/architecture/lint/test_provider_term_lint.py` 不在通常的本地门禁清单里，首轮没跑。修正：改称模型网关（magpie 服务），命令换成 `magpie daemon status`，没有加白名单。
  - 顺带换掉一条既有 action 的命令：zenoh「重建卡住」的 warn 原本是 `grep 'zenoh.session' ~/.mobe/state/logs/daemon.jsonl`（写死 home），改为 `mobe log --component daemon | grep zenoh.session`，与同文件新增的 action 用同一个命令。这是本次唯一改动的既有 action。其余 3 处写死 home 的既有命令没有动，另记 KP-289。这个带管道的形式在下一条「二次修正」里又换掉了。
- 二次修正（2026-12-08，PR #423 首轮绿后自查，t1rd 裁定）：上一步换上的 `mobe log --component daemon | grep zenoh.session` 在真实日志上丢信息。
  - 现象：`mobe log` 的文本输出走通用渲染器（`src/mobe/cli/output/render.py`）。列表放得进 120 列才是表格，否则每条记录一个 `key: value` 块，值不截断。结果集里只要有一条记录渲染后超过 120 列（一条 `detail` 长过约 80 个字符就够），整个结果集都变成块状，管道后的 `grep` 只留下命中的那一个字段行。实测（隔离 home、state 与 home 并列、无 daemon；日志 4 条 daemon 记录，其中 2 条带 140 个字符的 `detail`，另有 6 行非 JSON 或非对象的行）：`| grep zenoh.session` 只输出 `event: zenoh.session.closed` 与 `event: zenoh.session.opened` 两行，`| grep ROUTE_IO_FAILED` 只输出 `errorCode: ROUTE_IO_FAILED` 一行，`ts`、`correlationId`、`detail` 都没了。列数、行数、长事件名都不触发（6 个字段、111 列仍是表格）。脚本 `/var/tmp/t26d-kp289/json_shape.sh`，输出 `/var/tmp/t26d-kp289/evidence/log-json-shape.log` 的 E、F 两项；渲染边界的探针是 `/var/tmp/t26d-kp289/render_bound.py`，输出 `/var/tmp/t26d-kp289/evidence/render-bound.log`。
  - 没拦住的原因：当时只在一个窄夹具上实跑过这条管道（结果集是表格，`grep` 留下整行），就报了「实测可用」；新测试对这两条 action 只断言「有非空命令与说明」，没有断言命令的形式。
  - 修正（t1rd 2026-12-08 裁定：不用管道，也不引入 `jq`，action 只用 `mobe log` 自带的过滤，要找的事件名写进 description）：两条 rebuild 的 warn 改为 `mobe log --component daemon --level info`，description 写明这条命令输出的是全部 info 级 daemon 记录，并列出要找的 `zenoh.session.rebuilt`、`zenoh.session.reopened`、`zenoh.session.replay_failed`。`mobe log` 现有的 8 个过滤（`--component`、`--name`、`--level`、`--actor`、`--conversation`、`--since`、`--until`、`--correlation-id`）里没有按 event 的，而这些事件是 info 级，`--level info` 是现有选项里最窄的一个；按 event 前缀过滤另出 PR。
  - 实测：同一类宽记录夹具上 `mobe log --component daemon --level info` 退出码 0，6 条 info 记录逐条完整输出（含带 140 个字符 `detail` 的那条），error 级记录被过滤掉（`/var/tmp/t26d-kp285/evidence/kp285b-live-after.log`）。
  - 修复验证：新增 2 例测试钉住命令的原样与 description 里的事件名。改动前 2 failed / 49 passed（两例都红在旧命令不等于新命令），改动后 51 passed。zenoh 模块新旧逐输入对比（旧版取自 `212e85c953`）：1,872 例里非 `action` 键零差异，1,422 例 `action` 逐字不变，240 例（全部是 warn，即这两条 rebuild 行）的 `command` 与 `description` 变了（`evidence/kp285b-zenoh-cmp.log`）。
  - 只改 action 的证明（原模块取自 base `5ceb717e0f`，与新版逐输入对比现有键）：模型目录 68 例、升级步骤 22 例、zenoh 1,872 例、名字冲突 33 例、`commands.py` 的 3 个检查 1,490 例，现有键零差异；zenoh 里 60 例命中上面那条既有 action 的变更，`commands.py` 里原本带 action 的 887 行逐字节保留；所有非 ok 行都带非空 `command` 与 `description`，ok 行不带 action。修正后的代码上重跑同一组 23 个测试文件：分支 277 例 = base 的 228 例 + 新测试文件的 49 例，228 个共有 node id 状态零变化，9 条失败仍是 `tests/shell/cli/lifecycle/service/` 下同一组。
- 依据：`contract/cli-blackbox/README.md`（每个非 ok 行必须带可执行 action）；`contract/cli-blackbox/run.py` 的 `live_doctor_contract`；清单 `live5-cli-blackbox-inventory-2026-12-07.md` 的 L3a。
- 负责人：doctor 各检查所在模块的负责线；本线（t26d）出 PR。登记人：t26d（2026-12-07，t1rd 裁定）；修复 t26d（2026-12-08）。

## KP-274 daemon 换代后重放登出会新开一次登出

- 决定：已修复（v0.5.5.6，#415）
- 核实依据：#415 已修复登出跨代重放：`operationKey` 已有终态或吊销已进入 `attempted` 及之后状态时跨 `transport_generation` 返回原回执且不再重复吊销，bootstrap 路径亦改为经 journal 恢复，由 `tests/daemon/onboarding/logout_revocation/test_cross_generation.py` 守护（`f1c485ca65`）。

- 现象：登出回执按 `operationKey` 记在 onboarding journal 里，但查找时要求 `transport_generation` 相同。daemon 重启或 serving 登出后换成 bootstrap daemon（两者共用 `state_dir`），同一个 `operationKey` 重放时：同 key 报 `STALE_DAEMON_GENERATION`；换 key 则新开一次登出，凭据仍在时会再删一遍。bootstrap 路径只认内存里的 `_logout_record`，不从 journal 恢复。
- 影响：GUI 或 CLI 在 daemon 换代后重试登出拿不到既有结果。登出加入 issuer 吊销后，新开的登出还可能对已吊销的 refresh token 再发一次吊销，触发 BetterAuth 整族吊销，该账号所有设备都要重新登录。
- 规避：无需用户操作；修复前换代后重试登出要看账号页确认状态。
- 原决定：已修复（t1rd 2026-12-08）。登出的 `operationKey` 已有终态，或记录的吊销已为 `attempted` 及之后的值时，不论 `transport_generation`，都返回该记录的既有结果，不报 `STALE_DAEMON_GENERATION`，不新开登出，不再吊销。只放宽登出；其他操作换代后仍报 `STALE_DAEMON_GENERATION`。bootstrap 路径改为经 journal 按 key 恢复。
- 依据：`tests/daemon/onboarding/logout_revocation/test_cross_generation.py`：serving→serving、bootstrap→bootstrap、serving→bootstrap（共用 `state_dir`）三种换代重放都返回原回执且吊销计数为 1；两个崩溃点（吊销已返回后删除凭据时、吊销 POST 发出后写回结果前）重放分别返回 `revoked` 与 `unreachable`；非登出操作的换代拒绝保持不变。修复前跨代重放用例因 `STALE_DAEMON_GENERATION` 失败。
- 负责人：User Cell 身份线。

## KP-275 CLI 进程内仍有 OIDC 刷新（`mobe org member invite` 的短链）

- 决定：已修复（v0.5.5.6，#466、#469）
- 核实依据：#466 将短链签发迁入 daemon，#469 删除 CLI 刷新入口。#506 后续退役托管短链（`4025d76f49`）。

- 现象：`mobe org member invite` 生成短链时，CLI 进程经 `core/app/invites/shortlink.py` 调 `core/app/login/flow.py::refresh_access_token`，在 CLI 进程里读本机凭据，并向 issuer 发 discovery 与 refresh grant。步骤 ④ 之后它用的是身份凭据服务里唯一的 OIDC 客户端，但仍在 CLI 进程里运行。登录、重登、登出、mint 与吊销都已是 daemon 操作。
- 影响：与「daemon 拥有业务逻辑，CLI 只请求与呈现」的裁定不一致。CLI 进程需要读凭据和访问 issuer；代理由 CLI 自己的环境推导，而不是 daemon 的环境；刷新在后台线程跑，CLI 退出时最多再等 30 s（KP-271）。
- 规避：无需用户操作。刷新仍持身份事务锁、写刷新意图，与 daemon 内的刷新互斥，不会重放同一 refresh token（KP-270、KP-271）。
- 原决定：另起 ⑤ 迁入 daemon（t1rd 2026-12-08）。④ 只登记现状。⑤ 的裁定（t1rd 2026-12-08）：不新增 daemon 方法，短链并入 `org.invite` 的应答（`short`、`shortLinkReason`），默认开启；access token 不出 daemon 的凭据包。
- 已修复（2026-12-08）：
  - ⑤ L1 迁入 daemon。daemon 在 `ipc_org_invite` 返回后、org actor 之外，经身份凭据端口的 `mint_invite_short_link` 刷新并 POST `/j`，只交回短链或 14 个固定原因码之一（契约 `contract/wire/org-invite-short-link.md`）。CLI 只透传并在 stderr 呈现原因码，不再读凭据，也不访问 issuer 与 `/j`；`core/app/invites/shortlink.py` 缩成只剩端点常量 `SHORT_LINK_ENDPOINT`（rename allowlist 只减不增，t257 2026-12-08）。
  - ⑤ L2 删除 CLI 刷新包装：`flow.refresh_access_token`（连同 `_require_issuer`、`REFRESH_LOCK_TIMEOUT_SECONDS`）与 `IdentityCredentialService.refresh_access_token`。`core/app/login/flow.py` 只剩 `open_verification_uri`、`USER_AGENT` 与 T11 锚点 docstring；T11 名单与模式不变，名字仍在扫描里，防止重建。原先经包装驱动的测试改为经 `mint_invite_short_link` 驱动，断言不变。
- 依据：施工图 ④ 的 Q3 裁定；原调用链 `cli/commands/org/member/commands.py` → `shortlink.py::_access_token` → `flow.refresh_access_token`。L1 的先红测试：`tests/daemon/identity/invite_short_link/`、`tests/daemon/org/invite_short_link/`、`tests/shell/invites/test_invite_daemon_short.py`（CLI 子进程绊线：不打开登录凭据，不发起任何网络连接）。L2 的守护测试：`tests/daemon/identity/invite_short_link/test_port_and_logout_window.py`（身份凭据服务与 `flow` 都没有刷新包装，`src` 里没有 `refresh_access_token` 的定义）。只设 `ALL_PROXY` 时 discovery、token、`/j` 都经代理：`tests/daemon/identity/invite_short_link/test_budget_and_proxy.py`，daemon 装配点从自身环境推导代理：`tests/daemon/org/invite_short_link/test_assembly.py`。
- 负责人：BA 身份线。

## KP-276 设备 tailnet 重试测试 `test_post_send_interrupt_…[KeyboardInterrupt-retire]` 偶发 `AUTHORITY_UNAVAILABLE`：夹具登记阶段对本机假 authority 的 TLS 握手未在 1 s 内完成

- 决定：暂不修，只登记（t1rd 2026-12-08）；机理未查，再出现时取证；核实 2026-12-14
- 核实依据：登记为暂不修，夹具仍维持原状：`tests/identity/devices/tailnet/support.py:55` 仍以 `DeviceAuthorityConfig(..., 1, 1, 1, 1)` 将 TLS 握手及请求超时设为 1 s，`tests/identity/devices/tailnet/discard/__init__.py:45-48` 设 `accept_timeout=0.5` 并经 `enroll_ready` 预登记。高负载下 `tests/identity/devices/tailnet/discard/test_retry.py:186` 仍有 TLS 握手超时触发 `AUTHORITY_UNAVAILABLE` 的窗口。

- 现象：dev push gate `20605f4246`（run 47955299727，job 147103616799，pytest 分片 3，Linux）上，`tests/identity/devices/tailnet/discard/test_retry.py::test_post_send_interrupt_preserves_unknown_and_material_then_exactly_recovers[KeyboardInterrupt-retire]` 失败，报 `TransportClientError: AUTHORITY_UNAVAILABLE`。失败发生在夹具 `operation_authority` 的 `enroll_ready` 里，被测的中断场景还没开始：`client/http.py::_exchange` 对本机假 authority（`https://127.0.0.1:<随机端口>`，各超时 1 s）做 TLS 握手时抛 `ssl.SSLError`/`OSError`/`ValueError`，按 `OUTCOME_NOT_SENT` 报不可用。该分片结果 `1 failed, 8118 passed, 15 skipped`。
- 影响：只影响测试。产品在握手失败时按「未发送、可重试」报不可用，行为符合设计。gate 偶发变红。
- 规避：重跑失败作业。同一 SHA 上 run 47955299727 第 2 次尝试重跑失败作业后通过。
- 原决定：暂不修，只登记（t1rd 2026-12-08）。机理未查：候选是负载下本机 TLS 握手超过 1 s 的夹具超时，未证。再出现时取证（握手耗时、分片负载）。
- 依据：本机对照（dev `b2dd9c718b`，Darwin arm64）：整文件串行 20 遍、`-n 4` 10 遍，30/30 全部 `20 passed`，未复现。CI 日志的调用栈：`operation_authority` → `enroll_ready` → `workflow.enroll` → `http.request_certificate` → `_exchange`（`client/http.py:350`）。
- 负责人：BA 身份线（设备/tailnet）。登记人：t257（2026-12-08，t1rd 转来）。

## KP-289 `mobe doctor` 有 3 条既有 action 的 `command` 把日志路径写死为 `~/.mobe/state/logs/daemon.jsonl`

- 决定：已修复（v0.5.5.6，#427）
- 核实依据：#427 将三处硬编码日志路径的诊断命令改为使用 `mobe log` 及其过滤选项（`b2d8103010`）。

- 现象：`mobe doctor` 有 3 条既有 action 的 `command` 直接写了 `~/.mobe/state/logs/daemon.jsonl`：`route_session.py` 的 fail 行（`grep 'ROUTE_IO_FAILED' …`）、`commands.py` 里 lark-inbound「生命周期转换超过期限」的 fail 行（`grep '<correlation>' …`）、`zenoh.py` 里 session 关闭的 fail 行（`grep 'zenoh.session' …`）。检查本身读的是当前 home 下的数据（`route_session` 读 `services._mobe_home()` 下的 `state/logs/daemon.jsonl`；另外两条读 daemon 返回的 `ps` 报告），但让用户执行的命令写的是固定路径。
- 影响：用非默认 home（`MOBE_HOME` 或隔离环境）运行时，这 3 条 action 的命令读的是默认 home 的日志，或者报文件不存在，用户按 action 执行后看不到 doctor 依据的那批事件。默认 home 下不受影响。
- 规避：直接运行 `mobe log --component daemon`，按级别、时间窗或 `--correlation-id` 过滤，在输出里找要查的事件。`mobe log` 读的是 `_state_dir()/logs`（`HARNESS_STATE_DIR` 优先，否则 `<MOBE_HOME>/state`），不需要 daemon 在运行。不要把命令里的 `~/.mobe` 换成当前 home：state 目录与 home 并列时，`<home>/state/logs` 里没有日志。也不要在 `mobe log` 后面接 `| grep`：输出变宽后它只留下一个字段行（见 KP-285 的「二次修正」）。
- 原决定：已修复（t1rd 2026-12-08 裁定：单独一个小 PR，只改这 3 条命令；不用管道，也不引入 `jq`，action 只用 `mobe log` 自带的过滤，要找的事件名或错误码写进 description）。3 条命令分别是：lark 生命周期超期 `mobe log --component daemon --correlation-id <id>`（按结构化字段过滤）；route-session fail `mobe log --component daemon --level error`（`ROUTE_IO_FAILED` 的生命周期失败是 error 级）；zenoh session 关闭或降级 `mobe log --component daemon --level info`（session 事件是 info 级，`mobe log` 现有的 8 个过滤里没有按 event 的，级别是现有选项里最窄的一个）。3 条的 description 都改了：写明命令输出的是哪个级别的全部记录，并点名要找的 correlation id、`ROUTE_IO_FAILED`、`zenoh.session.closed`。按 event 前缀过滤另出 PR，合入后 zenoh 的 action 再换成那个形式。route-session「自愈过」的 warn 行不在这 3 条之内，没有动：它的命令是检查实际读到的文件路径，不写死 home。
- 修复验证（2026-12-08，改动前的代码取自 #423 的 head `f692c49d8a`）：
  - 测试：`tests/shell/cli/lifecycle/doctor/test_doctor_actions.py` 从 51 例变成 55 例。新增 6 例：扫描式断言「没有任何 action 命令写死默认 home」、lark、route-session fail、zenoh closed 与 degraded 各一例、route-session healed 行；去掉原来的 2 例参数化测试（fail 与 healed 共用一条 `startswith("grep ")` 断言，它对写死 home 的命令也是绿的）。最终的测试文件放到未改动的 #423 头 `f692c49d8a` 上：5 failed / 50 passed，5 例各红在一处写死路径上（扫描式那例抽到 3 条命令；lark、route-session、zenoh 两例红在旧命令不等于新命令）；改动后该文件 55 passed。
  - 只改 action 的证明：3 个模块新旧逐输入对比（旧版取自 `f692c49d8a`），`action` 以外的键零差异。原本带写死命令的行全部换成新命令：lark 81 例、route-session 6 例、zenoh 100 例，合计 187 例；同一次对比里原本不带写死命令的 757 行 action 逐字不变；非 ok 行都带非空 `command` 与 `description`，ok 行不带 action，没有一条命令含管道。
  - 实测（隔离 home、state 与 home 并列、无 daemon；日志 7 条 daemon 记录，其中 3 条带 140 个字符的 `detail`，另有 6 行不是日志条目）：3 条命令退出码都是 0，命中记录逐条完整输出，`ts`、`correlationId`、`detail` 都在；`--correlation-id` 输出 1 条，`--level error` 2 条，`--level info` 5 条。
  - doctor 源码目录里 `~/.mobe` 零命中（`git grep '~/\.mobe' -- src/mobe/cli/commands/doctor`），由扫描全部 action 命令字面量的测试守住。
- 首次 CI 红（PR #427，头 `5ffd352c5e`）：分片 1 `1 failed, 9383 passed, 33 skipped`，失败的是 `tests/daemon/adapters/lark/lifecycle/test_lark_lifecycle_guards.py::test_t4_doctor_diagnoses_an_over_deadline_lock`。它断言超期诊断的 `repr` 里含 `daemon.jsonl`，即拿旧命令的文件名当「给出了下一步」的标志；命令换成 `mobe log …` 后标志不在了。本地复现同一断言：改动前（`f692c49d8a`）该测试 1 passed，KP-289 之后 1 failed。漏在验证范围：焦点集只跑了 doctor 目录、术语 lint 与 CLI 输出，没有跑 doctor 目录之外调用这三个检查的测试文件。补一个提交把断言改成 action 的命令本身（`mobe log --component daemon --correlation-id lark:start:abc123`），低于期限的那一半断言不含 `mobe log`；改写后的测试配旧产品（`f692c49d8a` 的 `commands.py`）1 failed，红在 `grep …` 不等于新命令，配 KP-289 的产品 1 passed。之后把调用这三个检查的测试文件全部跑一遍：`test_lark_lifecycle_guards.py`、`tests/shell/cli/lifecycle/test_cli_doctor.py`、`tests/shell/cli/lifecycle/doctor/`，148 passed。证据 `/var/tmp/t26d-kp289/evidence/` 下的 `ci-repro-1.summary`、`ci-fix-red-old-product.summary`、`ci-fix-green-1.summary`、`ci-fix-producers.summary`。
- 依据：KP-285 修复时逐输入对比原模块与新版，差异清单里出现 zenoh 一条既有 action 的变更，据此核对了全部 doctor 模块里的写死路径（`git grep '~/\.mobe' -- src/mobe/cli/commands/doctor`）。事件级别读自发出点：`core/app/application/actors/lifecycle_ops.py` 的 `daemon.lifecycle.operation.failed` 是 error 级，`transport/zenoh/transport.py` 的 `_emit_diagnostic` 是 info 级。
- 负责人：CLI 契约线（doctor 所在模块）。登记人：t26d（2026-12-08）；修复 t26d（2026-12-08）。

## KP-294 route-session 检查读 `<home>/state/logs/daemon.jsonl`，而日志在 `_state_dir()/logs`；state 与 home 并列时该行静默不出现

- 决定：已修复（v0.5.5.6，#439）
- 核实依据：#439（`dd0e0df9d209`）已将 `src/mobe/cli/commands/doctor/route_session.py:63` 改为经 `get_services()._state_dir() / "logs" / "daemon.jsonl"` 解析日志路径并移除多余的 `home` 参数，与 `mobe log` 对齐，state 与 home 并列时不再静默丢失该检查行（`6b502332fa`）。

- 现象：`mobe doctor` 的 route-session 检查（`src/mobe/cli/commands/doctor/route_session.py`）用 `services._mobe_home() / "state" / "logs" / "daemon.jsonl"` 读日志；文件打不开就返回 `None`。日志实际写在 `services._state_dir() / "logs"`：`HARNESS_STATE_DIR` 设了就用它，否则才是 `<MOBE_HOME>/state`。两者不一致时检查读不到文件，route-session 这一行既不 ok 也不 fail，直接不在报告里。`mobe log` 用的是后者，同一个 `mobe doctor` 里两条路径对「日志在哪」的理解不一致。
- 影响：state 与 home 并列是仓库的一等布局（`src/mobe/cli/commands/common/support.py` 的 `_state_dir` 文档：单元 conftest 的 autouse 夹具、E2E `IsolatedDaemon`）；`contract/cli-blackbox/run.py` 的隔离运行也把 `HARNESS_STATE_DIR` 指到独立的 state 目录。这些环境下 route-session 该报 fail 时静默不出现。默认安装（`<MOBE_HOME>/state`）不受影响。
- 规避：把 state 目录放在 home 之内（不设 `HARNESS_STATE_DIR`），或直接运行 `mobe log --component daemon --level error`，在输出里找 `errorCode` 是 `ROUTE_IO_FAILED` 的记录。
- 原决定：已修复（t1rd 2026-12-08 裁定并排期，t26d 2026-12-08 修）。这是「该报 fail 却静默不出现」的真缺陷，不是测试问题。检查改用与 `mobe log` 同一个 state 目录解析（`get_services()._state_dir() / "logs" / "daemon.jsonl"`，`HARNESS_STATE_DIR` 优先），不另写路径拼接；`home` 参数去掉（产品里唯一调用 `doctor/commands.py` 本来就不传，留着它就是第二条路径解析），测试改设 `HARNESS_STATE_DIR`。healed（warn）行的 action 同一提交里改成 fail 行的形式（`mobe log --component daemon --level error`，description 点名 `ROUTE_IO_FAILED`）；它原来是 `grep 'ROUTE_IO_FAILED' <这次检查读到的文件>`。与 KP-295 在同一个 PR 里，各自独立提交。
- 修复验证（2026-12-08，基线 `5ffd352c5e`，即 #427 的头）：
  - 红（最终的测试文件放在干净的基线检出 `5ffd352c5e` 上，只拷两个测试文件，`src` 零改动）：12 failed / 55 passed。三例各自红在一处（两例新测试红在目录上，一例改写的测试红在命令文本上）：`test_route_session_reads_the_state_directory_the_log_command_reads`（`MOBE_HOME` 与 `HARNESS_STATE_DIR` 指向两个目录，日志里一条 `ROUTE_IO_FAILED`，不带参数调用）`assert None is not None`；`test_route_session_failure_outside_the_home_reaches_the_whole_report`（同一布局，经 `_doctor_result()`，daemon 报运行）`[] == ['fail']`；`test_route_session_healed_row_names_the_log_to_read` 在 `"grep 'ROUTE_IO_FAILED' …" == 'mobe log --component daemon --level error'` 上红。另 9 例是迁移后的旧测试（8 例在 `test_route_session.py`、1 例 fail 行 action 测试），它们现在走 `HARNESS_STATE_DIR`，基线不读它，所以没有行。只加新测试、旧测试尚未迁移时是 3 failed / 64 passed。
  - 绿：67 passed（修复与迁移后的测试在同一棵树上）。
  - 没有修复也通过的：`test_route_session_still_reads_the_default_layout`（不设 `HARNESS_STATE_DIR`，日志在 `<home>/state/logs`）与 `test_route_session_doctor_check_is_unjudged_without_a_log`，它们是护栏，不是红。
  - 证据 `/var/tmp/t26d-kp294/evidence/` 下的 `kp294-red-final.summary`、`kp294-red2.summary`、`kp294-green2.summary`。
  - 真实 CLI（隔离 home、无 daemon，`env -i`）：action 的命令 `mobe log --component daemon --level error` 在 state 与 home 并列的布局下 exit 0、2 条（其中 `errorCode` 是 `ROUTE_IO_FAILED`）；默认布局（不设 `HARNESS_STATE_DIR`）同样 2 条；对照——日志只放在 `<home>/state/logs` 而 `HARNESS_STATE_DIR` 指向别处——`entries: (none)`，这正是修复前这个检查读的位置。无 daemon 的 `mobe doctor --json` 到不了 route-session（该行只在 daemon 运行时构造，rc=1），所以整份报告的行为以测试里经 `_doctor_result()` 的那一例为准。证据 `kp294-live.log`。
- 依据（实测，2026-12-08）：隔离 home、无 daemon、`MOBE_HOME=<root>/home`、`HARNESS_STATE_DIR=<root>/state`，真实日志里放一条当时的 `ROUTE_IO_FAILED`：doctor 的默认调用返回 `None`；同一次调用把日志所在目录当 `home` 传入（文件存在）返回 `fail`。脚本 `/var/tmp/t26d-kp285/route_state_dir_probe.sh`，输出 `/var/tmp/t26d-kp285/evidence/route-state-dir-probe.log`；同一结论在 `/var/tmp/t26d-kp289/evidence/route-probe-kp294-295.log` 的第一段。那一行不在 #423 的改动里（#423 的 head `f692c49d8a` 上它就是这样）。`contract/cli-blackbox` 下没有任何文件点名 route-session，所以没有检查因此变红。
- 负责人：CLI 契约线（doctor 所在模块）。登记人：t26d（2026-12-08，t1rd 裁定）；修复 t26d（2026-12-08）。

## KP-293 `test_windows_import_smoke.py` 的子解释器往源码树写 `.pyc`

- 决定：已修复（v0.5.5.6，#427）
- 核实依据：#427 为导入探针的子解释器加上 `-B`。并发写入影响计数的另一问题见 KP-304（`b2d8103010`）。

- 现象：跑 `tests/tooling/architecture/platform/test_windows_import_smoke.py` 之后，`src/mobe` 下出现 1,924 个 `.pyc`（`core` 1,612、`cli` 175、`kernel` 89、`gui` 35、`skills` 1，`biz`、`daemon`、`error`、`identity`、`shell` 与顶层模块各 2 个）。外层 pytest 设了 `PYTHONDONTWRITEBYTECODE=1` 也一样。`.pyc` 被 gitignore，`git status` 看不出来。
- 影响：被钉住的树（需要核对文件清单的证据树、导出的基线树）被污染，而 `git status` 不显示。对产品运行没有影响。
- 规避：跑完这个文件后清掉 `src` 下的 `.pyc`；需要保持干净的树不要跑这个文件。
- 原决定：已修复（t1rd 2026-12-08 裁定：登记并顺手修，并入 KP-289 的 PR）。子解释器命令从 `sys.executable -I -c …` 改成 `sys.executable -I -B -c …`，两处（`_import_failures` 与 `test_the_simulation_does_break_a_module_level_posix_access`）。
- 机理（实测，2026-12-08）：该测试用 `sys.executable -I -c _SMOKE` 起子解释器，把 `src/mobe` 下除 `_gui` 与 `__main__` 之外的全部模块 import 一遍，共 1,924 个模块（`src/mobe` 下 1,928 个 `.py`）。`-I`（隔离模式）让解释器忽略包括 `PYTHONDONTWRITEBYTECODE` 在内的环境变量，所以外层设了也无效；`-B` 是解释器自己的开关，`-I -B` 下不写。只跑一次不带 `-B` 的 plain 模式就写出 1,924 个（对应 1,924 个不同的 `.py`），之后同一批文件被反复覆盖，所以数字不再增长（`/var/tmp/t26d-kp289/evidence/kp293-one-run-1924.log`）。验证用一个私有的三模块替身包（`env -i`、`PYTHONDONTWRITEBYTECODE=1`）：无标志 0 个，`-I` 3 个，`-I -B` 0 个，对照 `-I` 且不带变量 3 个。证据 `/var/tmp/t26d-kp289/evidence/pyc-mechanism.log`。
- 归属：17 个嫌疑测试文件逐个单独跑，只有这一个写 `.pyc`，其余 16 个为 0（`/var/tmp/t26d-kp285/evidence/pyc-attrib2.log`）。线索里点名的 `tests/daemon/network/test_network_isolated.py` 不在其中：两次归属运行都没有跑那个文件。`tests/support/runtime/environment.py` 的 `isolated_environment()` 是 `dict(os.environ)` 起步、只删 `MOBE_`、`HARNESS_`、`DBUS_` 前缀，它本身不丢 `PYTHONDONTWRITEBYTECODE`。
- 另一个来源，不是缺陷：外层 pytest 进程自己的 import 也会写字节码。环境里不带 `PYTHONDONTWRITEBYTECODE` 时（CI runner 就是这样），任何测试文件、甚至只做 `--collect-only`，都会在 `src` 下写出 1,165 个 `.pyc`；带上这个变量或给外层解释器加 `-B` 就是 0 个（`/var/tmp/t26d-kp289/evidence/kp293-outer-process.log`）。这是 Python 的默认行为，与 KP-293 的 `-I` 子进程是两回事，数字也不同（1,924 对 1,165）。
- 修复验证：新增 `test_the_import_smoke_leaves_no_bytecode_under_src`，数一次 import 前后 `src` 下的 `.pyc`。只把这条测试注入未改动的文件：1 failed，`assert 1924 == 0`；加上 `-B` 后 1 passed，`src` 下 0 个。整个文件在修复后 3 passed（两条原有测试不受 `-B` 影响），外层环境带与不带 `PYTHONDONTWRITEBYTECODE` 各跑一次：带变量时 `src` 下 before 0 / after 0；不带时 after 1,165，全部来自外层 pytest 进程（见上一条），新测试在这两种环境下都通过，因为它数的是子进程那一次 import 前后的差。证据 `/var/tmp/t26d-kp289/evidence/` 下的 `red-final-pyc.log`、`kp293-green.summary`、`kp293-file-set.summary`、`kp293-file-unset.summary`。
- 负责人：测试基础设施线（`tests/tooling/architecture/platform`）。登记人：t26d（2026-12-08，t1rd 裁定）；修复 t26d（2026-12-08）。
- 2026-12-09 追加（测试竞态，协调者派修）：
  - 现象：dev e690419e91，gate 运行 48238762296 的 pytest (4) 红在 `test_the_import_smoke_leaves_no_bytecode_under_src`，`assert 1855 == 1854`。这一分片用 `-n 4 --dist=loadfile` 跑，环境里没有 `PYTHONDONTWRITEBYTECODE`。
  - 原因：测试数的是整个共享 `src` 的 `.pyc` 前后差。上文「另一个来源」一条记的外层写入在 CI 上一直存在：外层 pytest 与其他 xdist worker 的 import 同时往同一棵 `src` 写 `.pyc`，子进程跑的那几秒里多出 1 个，测试就红了。子进程本身带 `-I -B`，没有写；这是测试的竞态，不是 KP-293 回退。
  - 修复（只改测试）：把 `src` 复制到 `tmp_path`（不带 `__pycache__` 与 `.pyc`），用与真实冒烟相同的 `_import_failures` 命令对这份副本 import 一遍，要求副本里没有 `.pyc`。副本只有子进程会写，别的进程写共享 `src` 不再影响结果；子进程命令仍是同一条，去掉 `-B` 测试照样红。
  - 验证（2026-12-09，基线 dev ad04d3df48；`umask 0022`；同时开一个模拟外层 worker 的写入进程：不带 `-B` 与 `PYTHONDONTWRITEBYTECODE`，逐个 import `src/mobe` 下 1,949 个模块，往共享 `src` 写 `.pyc`）：
    - 改前（dev 的测试文件），有写入进程，`-n 4` 重复 20 次：20 failed，全是 `assert <after> == <before>` 计数不等。
    - 改前，无写入进程，重复 20 次：20 passed。红来自并发写入。
    - 改后，有写入进程，`-n 4` 重复 200 次：200 passed（247.47 s，写入进程跑满 4 轮）。
    - 负对照：只把 `_import_failures` 里的 `-B` 去掉：1 failed，副本里 1,949 个 `.pyc`；恢复后文件与修复版逐字节相同。
    - 每次运行后共享 `src` 下的 `.pyc` 清零。证据 `/var/tmp/kp293-race-evidence/`（`negctl.log`，`runs/` 下的 `old-writer-r2`、`old-nowriter`、`new-writer-200`，CI 作业日志 `job-148080337380.log`，`SHA256SUMS`）。

## KP-295 route-session 检查被一行它没料到的日志弄崩：非对象行抛 `AttributeError`，无时区的 `ts` 抛 `TypeError`

- 决定：已修复（v0.5.5.6，#439）
- 核实依据：#439（`c847773c6881`）已让 `src/mobe/cli/commands/doctor/route_session.py:47,83` 复用 `mobe log` 的 `_is_log_entry` 与 `_entry_timestamp` 过滤每行日志，非对象 JSON 行与无时区 `ts` 行均被跳过，不再抛出 `AttributeError` 或 `TypeError` 导致 `mobe doctor` 崩溃（`6b502332fa`）。

- 现象：`src/mobe/cli/commands/doctor/route_session.py` 的 `_route_session_doctor_check` 对每行做 `json.loads` 后直接 `item.get("ts")`。`json.loads` 抛错（非 JSON）与 `ts` 缺失或不是字符串这两种情况都处理了，但有两种没处理：
  - 一行是合法 JSON 而不是对象（裸字符串、数字、数组、`null`、`true`），`item` 没有 `.get`，抛 `AttributeError: '<type>' object has no attribute 'get'`。
  - 一行是对象、`ts` 能解析但没有时区（如 `2026-12-08T00:00:00`），检查把它和带时区的 cutoff 比较，抛 `TypeError: can't compare offset-naive and offset-aware datetimes`。这一形态登记时没写，修的时候实测到（t1rd 2026-12-08：并进 KP-295，不另登；目标是任何形状的日志行都不能让 doctor 崩）。
  `mobe log` 的读取器（`src/mobe/cli/commands/log/history.py` 的 `_is_log_entry`）对这两类都返回 False 并跳过，同一个文件在两条命令里的处理不一致。
- 影响：`_doctor_result` 只捕获 `services.CliError` 与 `ipc_errors.TransientDaemonError`，这个调用又在 `try` 之内、且只在 daemon 运行时才执行。按代码读，daemon 日志里出现这样一行之后，整条 `mobe doctor` 以 traceback 失败，其它检查的结果一并丢失。登记时只测到函数级；修复的测试经 `_doctor_result()`（daemon 报运行）走了一遍整份报告，真实 daemon 上的端到端没有测。
- 规避：从 `daemon.jsonl` 里删掉那一行。daemon 的日志写入器（`src/mobe/kernel/impl/log/__init__.py` 的 `log()`）每条记录都是先组成对象再 `json.dumps`，`ts` 由 `datetime.now(UTC)` 写出，它自己不会写出这样的行。
- 原决定：已修复（t1rd 2026-12-08 裁定并排期，t26d 2026-12-08 修）。按 `mobe log` 的 `_is_log_entry` 同一判定跳过，不另写一套；`ts` 的解析与「带不带时区」也用 `mobe log` 读取器已有的 `_entry_timestamp`，不在 route-session 里另写。与 KP-294 是同一个函数、同一个 PR，各自独立提交。
- 修法：`json.loads` 之后 `when = _entry_timestamp(item) if _is_log_entry(item) else None`，`when is None` 或早于窗口的行跳过。原来是文件里自带的一个 `parse()`。随之收敛一处：判断 heal 时 `item.get("level") in (None, "info")` 改成 `== "info"`，因为不带 `level` 的行现在整条被跳过，`None` 那一支走不到了。
- 变窄的部分（裁定可以接受）：没有 `level` 或 `component` 的对象行以前会计入，现在不计入，route-session 数的条目与 `mobe log` 显示的条目是同一个集合。真实日志不受影响：两个事件都经 kernel 的同一个写入器，它总是写 `level` 与 `component`（`daemon.lifecycle.operation.failed` 是 error 级、`component="daemon"`；`inbox.fetch_receipt.publish_failed` 是 warn 级、`component="inbox"`）。
- `mobe log` 自己要不要修：不用。实测 `_read_log_history()` 遇到无时区的 `ts` 不出错，`_entry_timestamp` 返回 None，该行计入 `skipped`（日志 5 行：2 条显示、3 行跳过，其中一行就是无时区 `ts`）。证据 `/var/tmp/t26d-kp294/evidence/log-naive-ts.log`。
- 修复验证（2026-12-08，基线是 KP-294 的提交 `c979d7525a`）：
  - 红（最终的测试文件放在干净的 `c979d7525a` 检出上，只拷两个测试文件，`src` 零改动）：8 failed / 67 passed。非对象行 5 种各红在 `AttributeError`（str、int、list、NoneType、bool）；无时区 `ts` 红在 `TypeError: can't compare offset-naive and offset-aware datetimes`；缺 `component` 的 `ROUTE_IO_FAILED` 红在出了一条 `mobe log` 不显示的 fail 行；经 `_doctor_result()` 的一例红在 `AttributeError`。
  - 绿：75 passed。
  - 「同一判定」写成了断言：测试里直接调 `mobe log` 的 `_read_log_history()`，断言它显示的事件与 route-session 计入的一致（非对象行与无时区行这两种：显示 1 条、计入 1 条；缺 `component`：显示 0 条、不出行）。
  - 现有测试手写的条目原来不带 `level`、`component`（19 条都不满足 `_is_log_entry`，AST 数过），同一提交里按发出点补齐：failed 是 `error`/`daemon`，settled 是 `info`/`daemon`，inbox 是 `warn`/`inbox`；「error 级的 settled 不算 heal」那一例的 `level` 保持 `error`。补齐后的旧条目在未改动的产品文件上仍全部通过，说明补键没有改变旧测试的判定。
  - 证据 `/var/tmp/t26d-kp294/evidence/` 下的 `kp295-red-final.summary`、`kp295-green1.summary`；崩溃形态的实测 `/var/tmp/t26d-kp289/evidence/kp295-malformed-lines.log`。
- 依据（函数级实测，2026-12-08）：日志目录传对之后，五种非对象行各自与一条 `ROUTE_IO_FAILED` 记录并置：五种都 `RAISES AttributeError`，`_is_log_entry` 对它们都是 False；非 JSON 行、没有 `ts` 的对象、`ts` 不是字符串的对象，现有代码都已处理；对象内字段类型不对（`event` 是列表或 `null`、`ts` 是列表、`errorCode` 是对象）不抛错。脚本 `/var/tmp/t26d-kp289/route_probe.py`，输出 `/var/tmp/t26d-kp289/evidence/route-probe-kp294-295.log` 的第二、三段。
- 负责人：CLI 契约线（doctor 所在模块）。登记人：t26d（2026-12-08，t1rd 裁定）；修复 t26d（2026-12-08）。

## KP-296 `test_route_session.py` 自己不装 CLI 组合根，单跑这个文件时 9 例全部失败

- 决定：已修复（v0.5.5.6，#439）
- 核实依据：#439（`fc3976999fb2`）已在 `tests/shell/cli/lifecycle/doctor/test_route_session.py:14` 顶层导入 `mobe.cli.runtime.entry` 安装 CLI 组合根，单文件运行不再报 `CLI services are not installed`（`6b502332fa`）。

- 现象：`tests/shell/cli/lifecycle/doctor/test_route_session.py` 经 `_doctor_result()` 与 `_route_session_doctor_check()` 调用 `get_services()`，但文件自己不装 CLI 的组合根（`src/mobe/cli/runtime/entry.py`）。同一个 pytest 进程里只要有别的文件在模块顶层 `import mobe.cli.runtime.entry`，组合根就被顺带装上，它就是绿的（实测：与同目录的 `test_doctor_actions.py` 同一次运行）。单独运行这一个文件时 9 例全部失败，报 `RuntimeError: mobe.cli.commands.common.services: CLI services are not installed; run the composition root or install a test double`。
- 影响：这个文件自己的 9 例能不能通过，取决于同一进程里别的文件有没有先装上组合根，而不取决于它自己。单独跑它（`pytest <这一个文件>`、按 `-k` 收窄、IDE 里点单例）得到 9 例全红，读起来像产品坏了；反过来，以后若没有别的文件再顺带装组合根，这 9 例会在同一次运行里一起变红，而失败原因指向的是哪个文件先被导入。其它文件不受影响。
- 规避：与 `test_doctor_actions.py` 一起跑，或在同一进程里先跑任何一个在顶层导入 `mobe.cli.runtime.entry` 的测试文件。
- 原决定：已修复（t1rd 2026-12-08 裁定：登记并顺手修，作为 KP-294/295 那个 PR 里第三个独立提交，只改测试）。修法是让这个文件自己装好组合根，用的是别的文件用的同一行写法（模块顶层 `import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)`，修之前仓库里已有 195 个测试文件带这一行），不复制安装逻辑，也不另写夹具。
- 发现经过：基线上这个文件就没有这一行（`git show 5ffd352c5e:<文件>` 里 `runtime.entry` 零命中），KP-294 与 KP-295 的提交里也没有。修 KP-295 时在工作副本里一度加过这一行，随后当成「多余的」拿掉了，文件只在与 `test_doctor_actions.py` 同一次运行里通过；单跑时 20 例全部红在同一条 `RuntimeError` 上，那一次红因此无效（`kp295-red1.summary`）。回头在干净的基线 `5ffd352c5e` 上单跑未改动的文件，才量到原本就有的 9 例。
- 修复验证（2026-12-08）：
  - 红（基线）：干净的基线检出 `5ffd352c5e`（`git status` 零改动），单跑未改动的 `test_route_session.py`：9 failed / 0 passed，9 例全红在 `CLI services are not installed`。证据 `/var/tmp/t26d-kp294/evidence/kp296-red-base.summary`。
  - 红（加这一行之前）：这个提交的父提交 `f8297c738d`（即 KP-295 的提交）干净检出，单跑这个文件，20 failed / 0 passed，20 例全红在同一条 `RuntimeError` 上。证据 `kp296-red-parent.summary`。（变基之前在 `eba5cd80e5` 上量过同样的 20 failed / 0 passed，`kp296-red1.summary`。）
  - 绿：只加这一行之后，带上本条登记的提交上单跑，20 passed（`kp296-green-final.summary`）；红与绿两个提交在测试文件上的差异恰好是这一行（`git diff`：1 insertion）。
- 依据（实测，2026-12-08）：`git grep -l 'import mobe.cli.runtime.entry' -- tests` 在父提交 `f8297c738d` 上命中 195 个文件（加上本文件是 196 个）。`tests/shell/` 下带这一行的 conftest 只有 `tests/shell/cli/users/provider/conftest.py`，它只管那个子目录，对 `lifecycle/doctor/` 不生效；`tests/conftest.py` 里与组合根有关的夹具是给真实 daemon 用的，不是 CLI 组合根。`test_doctor_actions.py` 是同一目录里带这一行的文件之一。
- 负责人：测试基础设施线（`tests/shell/cli/lifecycle/doctor`）。登记人：t26d（2026-12-08，t1rd 裁定）；修复 t26d（2026-12-08）。

## KP-292 `mobe doctor` 里判定依赖 daemon 数据的行在 CLI 里判定并生成 action，daemon 只给原始数据

- 决定：待修（结构债，只登记不实施：判定与 action 改由 daemon 在响应里给出，CLI 只渲染；离线行留在 CLI；设计另行排期）；核实 2026-12-14
- 核实依据：登记为待排期结构债。`src/mobe/cli/commands/doctor/commands.py:65`、`model_catalog.py:32`、`zenoh.py:103` 等模块仍在 CLI 进程内读取 daemon 原始数据并自行计算状态与构造 `action`，daemon 尚未直接返回判定结果与可执行动作。

- 现象：`mobe doctor` 的全部检查都在 CLI 进程里（`src/mobe/cli/commands/doctor/`）。maintenance-tick、pac-gc、lark-inbound、model-catalog、zenoh、org-metadata（`org.network`）这些行的判定依据是 daemon 返回的数据（`ps` 的 `maintenance`/`pacGc`/`adapters`/`zenoh`、`doctor.model-catalog`、`org.network`），但状态、`detail` 与 `action` 都是 CLI 读到原始数据后自己算的。daemon 只提供数据，不提供判定。
- 影响：同一份 daemon 数据，旧 CLI 配新 daemon（或反过来）会给出过时或错误的判定与建议；KP-285 补的 action 文案因此落在 CLI 一侧，随 CLI 版本而不是随 daemon 的行为变化。`cli-blackbox` 这类契约检查只能从输出反推，无法直接对 daemon 的判定下断言。
- 规避：升级时 CLI 与 daemon 一起升级（`mobe daemon upgrade` 管理的安装本来如此）；需要确定判定时以当前版本的 doctor 输出为准。
- 原决定：待修，结构债，只登记不实施（t1rd 2026-12-08 裁定）。方向：凡是判定依赖 daemon 数据的行（maintenance-tick、pac-gc、lark-inbound、model_catalog、zenoh、org.network），判定与 action 由 daemon 在响应里给出，CLI 只渲染。离线行（`names`、`upgrade_steps` 的无 daemon 路径）留在 CLI，因为 doctor 要能在 daemon 不在时诊断。设计另行排期，不与 KP-285 同一个 PR。
- 依据：KP-285 修复时核对的事实（doctor 检查全部在 CLI，见该条的「修复时的更正」）；t1rd 2026-12-08 裁定原话。
- 负责人：待排期（设计阶段确定）；登记人：t26d（2026-12-08，t1rd 裁定）。

## KP-297 进程 umask 为 002 时，自己造 supervisor unit 文件的测试失败（第一批 12 例、第二批 14 例）；umask 022 下全过，CI 绿

- 决定：已修复（v0.5.5.6，#439）
- 核实依据：#439（`a57733beaeca`、`c6a569b72143`）已为全部两批受影响测试夹具（CLI supervisor 路由与 `tests/daemon/application/composition/service/` 共 26 例及关联调用方）固定 `mkdir(mode=0o700)` 与 `chmod(0o644)`，不再因进程 umask 002 触发目录/文件权限不安全误报（`6b502332fa`）。

- 现象：下面 12 例在 umask 为 002 的进程里稳定失败，在 umask 为 022 的进程里全部通过，同一棵树、同一条命令，只换 umask 结果就反过来（实测见「依据」）。
  - `tests/shell/cli/daemon/test_supervisor_routing.py`：`test_start_with_installed_service_asks_the_supervisor`、`test_endpoint_overrides_cannot_reach_a_supervised_launch`、`test_daemon_stop_with_installed_service_stops_the_supervisor`（3 例）。
  - `tests/shell/cli/lifecycle/service/test_stop_routing.py`：`test_a_loaded_unit_beside_a_detached_daemon_is_stopped_so_it_cannot_relaunch`、`test_installed_unit_with_a_supervised_daemon_stops_through_the_manager`（各 `[systemd]`、`[launchd]`，共 4 例），`test_the_epoch_fence_travels_with_the_ipc_stop_of_a_detached_daemon`（1 例）。
  - `tests/shell/cli/lifecycle/service/test_same_installation_stop.py`：`test_stop_by_the_console_script_spelling_goes_through_the_manager`（`[systemd]`、`[launchd]`，2 例）。
  - `tests/shell/cli/lifecycle/service/test_stop_unattributed_fields.py`：`test_an_attributable_unit_stopped_by_custody_has_no_restart_fields`（`[systemd]`、`[launchd]`，2 例）。
  - 失败形态：stop 一侧是 `assert [] == [('systemctl', '--user', 'stop', …)]` 或 `assert [] == [('launchctl', 'bootout', …)]`（supervisor 没被调用），以及 `DID NOT RAISE … CliError`（本应 `DAEMON_EPOCH_MISMATCH`）；start 一侧是 `the CLI spawned a daemon beside the installed supervisor`。
  - 第二批 14 例（修复第一批之后，t1rd 要求查清同一机理的范围时找到，都在 `tests/daemon/application/composition/service/` 下）：
    - `test_service_supervision.py`（9 例）：`test_a_derived_home_addresses_its_own_unit_everywhere`、`test_a_foreign_labelled_launchd_job_is_found_and_restarted`、`test_reconcile_stops_stray_reinstalls_with_backup_and_verifies_pid`、`test_service_custody_requires_safe_filesystem_ownership`（`[unit-mode-unit-permissions-unsafe]`、`[unit-owner-unit-owner-mismatch]`）、`test_supervised_restart_can_use_a_longer_custody_timeout`、`test_supervised_restart_reports_lost_when_socket_pid_is_not_job_or_child`、`test_supervised_restart_uses_launchd_and_verifies_serving_pid`、`test_systemd_restart_rejects_a_direct_child_of_the_manager_job`。
    - `install_startup/test_startup_progress.py`（3 例）：`test_a_job_that_ran_and_exited_is_lost_within_the_short_grace[True]`、`test_an_unchanged_install_during_a_start_waits_and_changes_nothing`、`test_rewriting_a_loaded_unit_succeeds_after_a_14_second_start`。
    - `test_daemon_service.py`（1 例）：`test_default_and_derived_homes_own_distinct_units_and_uninstall_removes_only_its_own`。
    - `venv_program/test_venv_program.py`（1 例）：`test_lost_custody_after_replacing_a_unit_restores_the_previous_one`。
    - 共同原因与第一批相同：`_ownership_reason()` 因 unit 目录或 unit 文件带组可写位返回不安全原因，unit 被判为不归属。
- 影响：这 12 例测的是「装了 per-user 服务时 start/stop 必须经 supervisor」，在 umask 002 的开发机上读起来像路由坏了，其实是夹具造出来的 unit 目录被判为不安全。只影响这 12 例的本地读数（目录由 mobe 自己建时；由别的程序建时产品也会受影响，见「更正」）。这 12 例里的 9 例（`tests/shell/cli/lifecycle/service/` 下的）在 #423 的 PR 正文里已经记过：基线与分支上都是 219 passed / 9 failed，当时没有定位；`test_supervisor_routing.py` 的 3 例是这次整个 `tests/shell/cli` 目录跑下来新看到的。
- 规避：修复前，跑测试的进程用 umask 022（`umask 022` 后再跑 pytest），这 12 例即全部通过；修复后不再需要。
- 原决定：已修复，只改测试（t1rd 2026-12-08 裁定选 (a)）。登记时先只登记；随后裁定在两个方向里选「测试造 unit 目录与文件时按产品自己的写法固定权限」，不选「在夹具里固定 umask」，不改进程 umask。第二次裁定（t1rd 2026-12-08）：同一机理另有 14 例，在 `tests/daemon/application/composition/service/` 下；同法再出一个提交，只改这些测试里造 unit 的夹具（`mkdir(mode=0o700)` + `chmod(0o644)`，按产品写法），不改进程 umask。
- 修复：三个夹具（`test_supervisor_routing.py` 的 `_manager`、`test_stop_routing.py` 的 `stop_env` 里的 `build`、`test_same_installation_stop.py` 的 `_install_unit`）把 `mkdir(parents=True)` 改为 `mkdir(parents=True, mode=0o700)`，`write_text` 之后加 `unit_path.chmod(0o644)`，与产品 `_atomic_write` 的写法相同。`mode=0o700` 经 umask 002 或 022 过滤后都仍是 0700，`chmod` 不受 umask 影响，所以读数不再随跑测试的进程 umask 变。`test_stop_unattributed_fields.py` 经 `_install_unit`、`tests/shell/gui/lifecycle/service/test_gui_never_installs_service.py` 经 `_manager` 一并修好（后者 2 例登记时没有列入，修复时用 `git grep` 找调用方时找到，失败原因相同）。
- 第二批的修复（9 处，4 个文件，都在 `tests/daemon/application/composition/service/` 下；写法同上，新建目录加 `mode=0o700`，新写的 unit 文件之后加 `chmod(0o644)`）：
  - `test_service_supervision.py` 5 处：`manager()` 夹具；`test_systemd_restart_rejects_a_direct_child_of_the_manager_job` 里自建的 systemd unit（它不经 `manager()`）；`test_a_foreign_labelled_launchd_job_is_found_and_restarted` 里的 `foreign_plist`（所在目录由 `manager()` 建好，只缺文件的 `chmod`）；`test_a_derived_home_addresses_its_own_unit_everywhere` 里的 `systemd_service` 与 `launchd_service` 两个 unit（`mkdir` 带 `exist_ok=True`，同样加 `mode=0o700`）。
  - `install_startup/test_startup_progress.py` 2 处：`preinstall` 辅助函数；`test_an_unchanged_install_during_a_start_waits_and_changes_nothing` 的函数体。
  - `test_daemon_service.py` 1 处：`test_default_and_derived_homes_own_distinct_units_and_uninstall_removes_only_its_own` 里的循环；同时删掉循环之前那一行不带 `mode` 的 `default.unit_path.parent.mkdir(parents=True, exist_ok=True)`，否则目录已按 umask 建好，循环里带 `mode` 的 `mkdir(exist_ok=True)` 不再起作用。
  - `venv_program/test_venv_program.py` 1 处：`test_lost_custody_after_replacing_a_unit_restores_the_previous_one`。
  - `test_service_custody_requires_safe_filesystem_ownership` 的 `[unit-owner-…]`、`[unit-mode-…]` 两例：测试先用 `manager()` 装一个正常 unit，再只弄坏它要测的那一样（文件属主或文件权限）。`_ownership_reason()` 先查目录再查文件，umask 002 下目录先被判不安全，拿到的是目录级原因；夹具修好后目录是 0700，两例回到各自期望的文件级原因。`[directory-…]` 两例由测试自己改目录，含义不变。
  - 同一批文件里没有改的写法（不属于这 14 例，umask 002 下都通过）：`test_daemon_service.py` 的 `test_uninstall_refuses_a_mobe_home_outside_the_operating_home` 与 `_collision_manager` 的 `local_unit=True` 分支；`venv_program/test_venv_program.py` 的 `test_reverting_an_install_that_changed_nothing_touches_nothing`。后者与那个失败例写法相同，属于同一隐患，这里只记录。
  - `test_home_isolation.py::test_failloud_environment_isolates_home_and_xdg` 在 umask 002 与 022 下都失败，原因是工作树里没有 `.venv/bin/mobe`，与 umask 无关；t1rd 裁定不处理。
- 机制（读代码并实测）：`ServiceManager.inspect()` 的 `attributed` 要求 `_ownership_reason()` 返回 None，而它在 `posix_metadata_enforced()` 为真时检查 unit 目录与 unit 文件的属主和权限位，目录或文件带组可写/其他可写位（`st_mode & 0o022`）就返回 `unit-directory-permissions-unsafe` 或 `unit-permissions-unsafe`。`installed_supervisor()`（`src/mobe/cli/commands/daemon/service.py`）遇到 `attributed is not True` 返回 None。`mobe daemon stop`（`src/mobe/cli/commands/common/daemon_stop.py` 的 `_stop_daemon_for_operator`）拿到 None 就走 IPC `shutdown` 而不调 supervisor，所以 fake runner 的 `mutations()` 是空的、`ipc == [("shutdown",)]`；带 `expected_epoch` 的调用没有 supervisor 可问，也就没有 `DAEMON_EPOCH_MISMATCH` 那条拒绝路径。start 一侧（`daemon_start.py`）拿到 None 就走 CLI 自己 spawn。`test_supervisor_routing.py`、`test_stop_routing.py`、`test_same_installation_stop.py` 三个文件用不带 `mode` 的 `mkdir(parents=True)` 和 `write_text` 造 unit 目录与文件，权限位由进程 umask 决定：umask 002 得到目录 0775、文件 0664，被判不安全；umask 022 得到 0755、0644，通过。`test_stop_unattributed_fields.py` 自己不造 unit，它从 `test_same_installation_stop.py` 导入 `_install_unit`（同一处 `mkdir(parents=True)` 与 `write_text`）造；同文件里那几例本来就期望 `attributed is False` 的（foreign unit），在 umask 002 下照样通过。
- 与原推断的关系：登记前 t1rd 的初步线索是「powerstation 宿主有 `systemd --user` 会话，CI 没有」，这是推断。登记时写明：实测不支持这个线索。
  - 测试不碰真实会话：`status()` 里的 supervisor 命令（`systemctl --user show`、`loginctl`、`launchctl`）都经 `ServiceManager` 的 `runner` 发出，三个文件里送进 `ServiceManager` 的 `runner` 都是假的（`FakeRunner`、`ManagerFake`）。
  - 把会话变量从环境里拿掉也一样红：pytest 用 `env -i` 启动，只给 `PATH`、`HOME`、`PYTHONPATH`、`PYTHONDONTWRITEBYTECODE`，子进程里 `XDG_RUNTIME_DIR`、`DBUS_SESSION_BUS_ADDRESS`、`USER`、`LOGNAME` 都没有设置（`kp297-env-i.log`），umask 002 下仍是 12 failed / 24 passed。
  - 差别是进程 umask：这台机器上 agent 进程链的 umask 是 002。
- 依据（实测，2026-12-08；证据在 `/var/tmp/t26d-kp294/evidence/`）：
  - 四个文件单跑，串行，`env -i`：干净基线 `5ffd352c5e` 上 umask 002 → 12 failed / 24 passed，umask 022 → 36 passed（`kp297-base-002.summary`、`kp297-base-022.summary`）；`intg/t26d-fixes` 头 `fc3976999f`（即 dev `b2d8103010` 加 KP-294/295/296 三个提交）上同样 002 → 12 failed / 24 passed，022 → 36 passed（`kp297-umask-002.summary`、`kp297-umask-022.summary`）。
  - CI 同款参数（`-n 4 --dist=loadfile`）：umask 002 → 12 failed / 24 passed，umask 022 → 36 passed（`kp297-xdist-002.summary`、`kp297-xdist-022.summary`），所以「本地串行、CI 并行」不是差别所在。
  - 12 个失败用例的完整 id 在三次运行里逐一相同：umask 002 的单跑、intg 头上的单跑、干净基线上整个 `tests/shell/cli` 目录的一次运行（后者 12 failed / 1879 passed，`kp296-svc-shellcli.log`）。id 对照文件 `ids-umask002.txt`、`ids-intghead.txt`、`ids-shellcli.txt`。
  - 机制直测：同一个探针在 umask 002 下得到目录 0775、文件 0664、`_ownership_reason` 为 `unit-directory-permissions-unsafe`、`attributed` 为 False；umask 022 下 0755、0644、None、True（`kp297-modes-002.log`、`kp297-modes-022.log`，探针 `/var/tmp/t26d-kp294/probe_dir_modes.py`）。
  - CI 绿是直接读到的：#427 头 `bd86012e38` 的 gate 运行 `47962693939` 的 JUnit 里这 12 例全部 `passed`（分在 shard 1、2、3），四个 shard 0 failure、0 error（`ci-junit-47962693939/summary.txt`）。这次运行的四个测试文件与它们测的产品目录，和 dev 头 `b2d8103010` 上的逐字节相同（`kp297-blobs-cigreen-vs-devtip.log`）。
  - 没有直接测到的：CI runner 进程的 umask。CI 日志里没有打印 umask 的行；仓库里唯一设 umask 的 CI 脚本是 `scripts/ci/ci-ensure-rust.sh`（E2E 构建 wheel 用，在自己的脚本进程里 `umask 077`），pytest step 的命令行是直接起 pytest，不经它。按「本地 umask 022 时 36 例全过、与 CI 结果一致」推断 CI 的 umask 是 022，这一步是推断，不是实测。
  - 宿主 umask 分布（本机 uid 的进程，2026-12-08T03:08Z）：0002 × 201、0022 × 57、0077 × 5（`kp297-host-umask.log`）；跑测试的 shell 继承的是 002。
  - 产品自己写 unit 的方式（读代码，`src/mobe/core/app/operations/service/manager.py` 的 `_atomic_write`）：目录 `mkdir(…, mode=0o700)`，文件 `os.chmod(…, 0o644)`，不随进程 umask 变，所以这 26 例的失败来自测试夹具依赖 umask。
  - 更正（2026-12-25）：这里原来还写着「真实安装的 unit 不会命中这条检查」，不对。`~/.config/systemd/user` 已由别的程序建好时，`mkdir` 不会改它的权限；Ubuntu 默认 umask 是 0002，建出来就是 775，mobe 会拒绝安装服务。这是产品缺陷，见 #2884。
  - 修复的先红后绿（2026-12-08，焦点 5 个文件：上面四个加 `test_gui_never_installs_service.py`，串行，`env -i`，驱动 `/var/tmp/t26d-kp294/kp297_fix_redgreen.sh`）：修复前的父提交 `ae7b2508b8`（一次性工作树）umask 002 → 14 failed / 26 passed（`kp297-fix-red-002.summary`）；修复后 umask 002 → 40 passed（`kp297-fix-green-002.summary`），umask 022 → 40 passed（`kp297-fix-green-022.summary`）。四个文件里的 12 例 → 0，另 2 例是 `test_gui_never_installs_service.py`。
  - 第二批的范围（2026-12-08，在第一批修复后的 `a57733beae` 上跑 `tests/daemon/application/composition/service/`、`tests/shell/cli/daemon/startup`、`tests/shell/gui/lifecycle/service`、`tests/shell/cli/installation/restart` 四个目录）：umask 002 → 15 failed / 410 passed，umask 022 → 1 failed / 424 passed（`kp297-scope-fix-002.summary`、`kp297-scope-fix-022.summary`）。两次都失败的 1 例是上面那个 `.venv/bin/mobe`；其余 14 例只在 umask 002 下失败。
  - 第二批修复的先红后绿（2026-12-08，焦点 6 个文件：上面 4 个，加导入 `manager()` 夹具的 `test_launchd_jobs.py`，加对照 `test_home_isolation.py`；串行，`env -i`，驱动 `/var/tmp/t26d-kp294/kp297_fix14_redgreen.sh`）：修复前的父提交 `a57733beae`（一次性工作树）umask 002 → 15 failed / 98 passed（`kp297-fix14-red-002.summary`）；修复后 umask 002 → 1 failed / 112 passed（`kp297-fix14-green2-002.summary`），umask 022 → 1 failed / 112 passed（`kp297-fix14-green2-022.summary`）。修复后两次唯一的失败都是对照 `test_home_isolation.py::test_failloud_environment_isolates_home_and_xdg`。按完整 id 对照：修复前失败、修复后通过的正好是上面 14 例，与范围运行里只在 umask 002 下失败的 14 例逐一相同；修复后没有新增失败。
- 负责人：测试基础设施线（`tests/shell/cli/daemon`、`tests/shell/cli/lifecycle/service`、`tests/daemon/application/composition/service`）。登记人：t26d（2026-12-08，t1rd 裁定）；修复：t26d（2026-12-08，t1rd 裁定 (a)；第二批同日，t1rd 第二次裁定）。

## KP-298 交互式成员程序刚结束就 `agent.create existing=reuse`，偶发 `AGENT_ALREADY_RUNNING`：desired-state 已写 stopped，绑定与状态投影还没跟上

- 决定：已修复（v0.5.5.6，#454）
- 核实依据：#454（`33426751a27a`）已修改 `src/mobe/core/app/application/actors/agents_admin/destroys.py:181,200` 的 `_refuse_if_running`，对 running 的交互成员调用 `confirm_member_observation` 并重读 `live_binding`，消除了 `shelve` 写 stopped 与 `release`/投影发布之间的 `AGENT_ALREADY_RUNNING` 竞态窗口（`424f0471d5`）。

- 现象：`tests/daemon/ipc/contracts/agent/inventory/test_unified_member_start.py::test_default_interactive_member_handover[program-ended]` 偶发失败：成员程序结束、desired-state 行已是 `stopped` 之后，`agent.create`（`existing=reuse`，换成 headless pi）答 `AGENT_ALREADY_RUNNING`（“… already has a live connector on claude (interactive); mobe agent start will not attach to a running agent …”）。CI 上见于 #437 的 CI（t1rd 2026-12-08 转达）。
- 原因：成员程序结束时，harness runtime 的 I/O 轮询在 `process.liveness()` → `_settle_end` → `shelve_member_launch`（`src/mobe/core/app/terminals/members.py`）里先把 desired-state 行写成 `stopped`，再 `release` 绑定；状态投影在这次轮询结束后才发布。在这之间，`agent.create` 的 `_refuse_if_running`（`src/mobe/core/app/application/actors/agents_admin/destroys.py`）经 `live_binding` → `verdict` 读 `_harnesses.status()` 投影，读到的仍是 running，于是拒绝。与 KP-281 同族（投影落后于已发生的退出），路径不同：KP-281 是 `agent.start` 的预检，这里是 `_refuse_if_running`，KP-281 的修复不覆盖它。
- 机制验证（2026-12-08，Linux 本机，就地修改真实文件，每种变体串行跑 10 次，跑完还原并核对无差异）：在 `shelve_member_launch` 的 shelve 与 release 之间睡 0.3 s：10/10 失败，报错与 CI 相同；同样的 0.3 s 放在 shelve 之前：0/10；不改：0/10（`kp298-mechanism2.log`）。最初怀疑的「actor 先应答、后发布投影」窗口在 `actor.py` 上三种变体都是 0/10（`kp298-mechanism.log`），已排除。
- 影响：交互式成员刚退出就把这个 agent 换到别的 harness 时，偶发一次 `AGENT_ALREADY_RUNNING`，稍后重试即可。`_refuse_if_running` 的四个调用点（`registry_ops.py` 两处、`agents_registry.py`、`sessions/registry.py`）都有同一窗口。
- 规避：修复前稍后重试；CI 上重跑失败的作业。
- 原决定：已修复（t1rd 2026-12-08 裁定修法 D，沿用 KP-281 的做法）。`_refuse_if_running` 只在活绑定是 interactive、且 harness 状态里同一成员为 running 时，调用 KP-281 已有的 `confirm_member_observation`（期限 `LIFECYCLE_WAIT_MARGIN_SECONDS`），之后重读 `live_binding`；仍是活绑定、超时或确认失败都照旧拒绝。其他情况不确认、不额外等待。四个调用点共用这个方法。未采用：把 shelve 与 release 调换顺序（只是挪动窗口，并改变 shelve 失败时的清理分支）；让拒绝判断去读 desired-state（与 runtime 投影各说各话）。
- 修复验证（2026-12-08，Linux 本机，umask 0022，mobe 取自被测树；证据在 `/var/tmp/t26d-kp298/evidence/`）：
  - 新测试 `tests/daemon/ipc/contracts/agent/inventory/handover_window/test_shelve_release_window.py`（`inventory/` 已满 7 个文件；`test_unified_member_start.py` 不改）。窗口用例不用睡眠：desired-state 写完后挂住 shelve 线程，另一线程在窗口内执行 reuse；修复后的确认会等这次被挂住的轮询，所以确认请求发出时解除挂住。另有：成员仍在运行时确认后仍拒绝；没有 harness 行的绑定（interactive 与 headless）、stopped 行上手工加的 interactive 绑定、运行中的 headless worker，这几种都不进入确认。
  - 修复前：窗口用例 10/10 失败，都是 `AGENT_ALREADY_RUNNING`；原 handover 两个参数化 10/10 通过（`kp298-window-red-x10.summary`）。
  - `tests/shell/request_http/test_server.py` 的 HTTP 冲突用例在替身对象上调用 `_refuse_if_running`，替身的绑定是 interactive；修复后替身补上 `_confirm_running_member`（答 False），拒绝仍带它要核对的绑定数据。不补时该用例答 500 `DAEMON_ERROR`（替身缺这个方法，`AttributeError`）。
  - 修复后 8 passed（6 个新用例加原 handover 2 例）；干净环境（`env -i`，`PATH=/usr/bin:/bin`）3 轮，这 8 例与 HTTP 冲突 4 例每轮都通过（`kp298-envi-green-envi.summary`）。变异各跑 3 次都被杀死（`kp298-mutants2.log`）：去掉修复，窗口用例与仍运行用例失败；不限 interactive，headless worker 用例失败；去掉 running 检查，stopped 行用例失败；不重读，仍运行用例与原 handover 2 例失败；不调用确认，窗口用例与仍运行用例失败。
  - 焦点集合（HEAD `33426751a2`，umask 0022，`env -i`，Pi SDK 0.85.1 放在私有前缀里并设 `MOBE_REQUIRE_PI_SDK=1`）：`git grep` 找出的调用方 20 个文件（15 个单独传入，另 5 个已在给定目录下），加上目录 `tests/daemon/ipc/contracts/agent/inventory`、`tests/daemon/harnesses/actors/observation`、`tests/integration/request_http/onboarding`、`tests/tooling/architecture/lint`：780 passed，0 failed，0 error（`focus-kp298-299d.summary`）。
- 依据：`members.py` 的 `shelve_member_launch`；`connector/process.py` 的 `liveness` 与 `_settle_end`；`destroys.py` 的 `_refuse_if_running`；`agents_registry.py` 的 `_managed_worker_running`；`liveness.py` 的 `verdict`；KP-281 的 `confirm_member_observation`。
- 负责人：成员生命周期线。登记人与修复：t26d（2026-12-08，t1rd 裁定）。

## KP-299 onboarding GUI 测试先绑 0 再关、把端口号交给 GUI 子进程，其间端口可被占，偶发 `GUI_PORT_IN_USE`

- 决定：已修复（v0.5.5.6，#454）
- 核实依据：#454（`69232cdb0207`）已删除 `tests/integration/request_http/onboarding/` 中的 `_free_port` 预绑释放写法，改为由 GUI 子进程自行 `--port 0` 绑定并从启动记录或 `session.plan.port` 回读端口，消除了端口抢占导致的 `GUI_PORT_IN_USE`（`424f0471d5`）。

- 现象：`tests/integration/request_http/onboarding/test_gui_relaunch.py::test_gui_starts_the_owned_daemon_and_exit_leaves_it_running[driver-unset]` 偶发失败：GUI 启动答 `GUI_PORT_IN_USE`。CI 上见于 #437 的 CI（t1rd 2026-12-08 转达）。
- 原因：测试的 `_free_port` 先绑端口 0、读出系统分配的端口号再关掉，然后把这个号交给 GUI 子进程去绑。关掉之后、子进程绑上之前，别的进程可以拿走这个端口。`test_gui_installed_live.py` 用同样的写法。
- 机制验证（2026-12-08，Linux 本机）：pytest 插件 `/var/tmp/t26d-kp298/probe/occupy_port_plugin.py` 包住每个模块的 `_free_port`，在它返回的端口上 bind+listen。两个文件在基线上：3 failed / 1 passed，日志里 `GUI_PORT_IN_USE` 7 次（`kp299-red2-occupied.summary`）；同一基线不注入：4 passed（`kp299-base-control.summary`）。通过的 1 例本来就用 `--port 0`。
- 影响：只影响这两个测试文件的读数；产品的 `--port 0` 路径不受影响。
- 规避：CI 上重跑失败的作业。
- 原决定：已修复，只改测试（t1rd 2026-12-08 裁定：端口由被测进程自己选 `--port 0` 后回读）。`test_gui_relaunch.py` 的 GUI 子进程用 `--port 0`，端口从启动记录的 `port` 读回，并核对 `url`；`test_gui_installed_live.py` 的 plan 用 `port=0`，端口从会话的 `session.plan.port` 读回。两个文件都删去 `_free_port`。
- 修复验证（2026-12-08，Linux 本机，umask 0022，mobe 取自被测树）：同一插件注入时 4 passed，插件对每个用例都记 `NO-FREE-PORT`，即已没有可占的预选端口（`kp299-green-occupied.summary`）；不注入 4 passed（`kp299-green-plain.summary`）。
- 同一写法的其他位置（未改，只记录）：`tests/daemon/application/transport/test_daemon_zenoh_failloud.py` 与 `tests/daemon/organizations/zenoh/test_org_zenoh_integration.py` 也用 `_free_port` 先绑后关，再把端口交给 zenoh 端点；没有观测到失败。
- 负责人：GUI 启动线。登记人与修复：t26d（2026-12-08，t1rd 裁定）。

## KP-287 调度 offer 测试 `test_four_hung_dispatches_do_not_starve_a_healthy_worker` 中健康 worker 偶发准入超时

- 决定：已修复（unreleased (dev)，#2682）
- 核实依据：`tests/daemon/dispatch/offers/test_dispatch_offers_actor.py:222–262` 保留四个阻塞派发各自的 20 ms 超时断言，等四个派发都进入回调后，再以 1,500 ms 的期限向健康 worker 派发。同文件第 266–286 行的异常释放用例也采用 1,500 ms，仍检查未完成的任务数归零、活动槽已释放。此次调整仅涉及测试，未改变产品的派发期限。

**修复前的记录**

- 现象：`tests/daemon/dispatch/offers/test_dispatch_offers_actor.py::test_four_hung_dispatches_do_not_starve_a_healthy_worker` 在第 152 行给健康 worker 的 `owner.offer_sync(..., timeout_ms=20)` 抛 `DispatchAgentTimeout: dispatch offer dispatch-offer-admission timed out after 20ms`（`src/mobe/core/domain/messaging/dispatch/runtime/offers.py:226`）。前面 4 个挂住的 offer 各自按预期在 20 ms 后超时。CI 上见于 #414 的 gate run 47915483472 attempt 1，pytest (2)，job 146964058338：`2 failed, 9131 passed, 20 skipped, 1 xfailed, 10 warnings in 1121.47s (0:18:41)`；同一作业的另一条失败属 KP-240，KP-240 条目已有这次的出现记录。PR head `c22ce36861`，GitHub 托管 runner；attempt 2 全绿；dev 在 `722e6df11c` 与 `b38074b904` 的 push gate 也绿。
- 已知事实：`offer_sync` 把同一个 `timeout` 既作为 `_submit` 的准入等待（`wait_seconds=timeout`），也作为整个 offer 的期限；`_submit` 返回 None 且已过 `timeout_ms` 时抛 `dispatch-offer-admission`。所以失败点是健康 offer 在 20 ms 内没有被 actor host 接纳，而不是健康 worker 的 dispatch 本身变慢。
- 本机对照（t2gq，2026-12-07，Linux 本机）：PR head 与冻结基线 `0c5f13c830` 上各串行跑 10 次，不加 `-n`，两边都 10/10 通过；单进程墙钟约 0.3 s；两边测试文件逐字节相同，#414 改动的函数在这几次运行里调用 0 次。
- 推断（t2gq，未实测）：结果取决于几个约 20 ms 期限之间的先后；负载下健康 offer 的准入等待也被吃掉。机理 UNKNOWN。
- 影响：只影响这条测试的读数；CI 上偶发卡住合并队列一轮。
- 规避：CI 上重跑失败的作业。
- 原决定：先登记（t1rd 2026-12-08：墙钟断言，机理在 KP-286 之后看）。不放宽断言、不跳过。
- 依据：`offers.py` 的 `offer_sync` 与 `_submit`；上面 job 日志里的 traceback 与汇总行。
- 负责人：调度线 / CI 稳定性线。登记人：t26d（2026-12-08，t1rd 指派）。

## KP-288 Lark exit 75 退避测试在把注入时钟拨过退避期后 `reconcile()` 仍答 0，没有重启第三个 worker（与 KP-174 方向相反）

- 决定：待查（退避用注入时钟，子进程退出与观测是真实时间；先登记，机理后看；KP-174 不重开）；核实 2026-12-14
- 核实依据：`tests/daemon/adapters/lark/lifecycle/worker/configuration_and_status/test_configuration_and_status.py:409-421` 在 `second._process.wait(timeout=2)` 后未等待 `AdapterRuntime` 观测到退出即连续调用 `supervisor.reconcile()`，高负载下第 421 行拨过注入时钟后仍可能因退出尚未被观测而返回 0。

- 现象：`tests/daemon/adapters/lark/lifecycle/worker/configuration_and_status/test_configuration_and_status.py::test_exit_75_worker_is_restarted_with_supervisor_backoff` 第 420 行 `assert supervisor.reconcile() == 1` 得到 `assert 0 == 1`。前面的断言都过了：两个 worker 都以 75 退出，退避窗口内的 `reconcile()` 答 0，spawn 日志是两行 `spawn`；把时钟拨过 `retry_interval=0.25`（`now[0] += 0.3`）后，`reconcile()` 仍答 0，没有启动第三个 worker。CI 上见于 #414 的 gate run 47915483472 attempt 1，pytest (3)，job 146964058470：`1 failed, 8725 passed, 5 skipped, 3 xfailed, 13 warnings in 716.32s (0:11:56)`。PR head `c22ce36861`，GitHub 托管 runner；attempt 2 全绿。
- 时钟：退避用的是注入时钟（`AdapterRuntime(..., clock=lambda: now[0])`），由测试拨动；真实时间只在子进程退出（`_process.wait(timeout=2)`）与 supervisor 观测到退出这两段里。t1rd 转达时写作“真实时钟”，按代码更正为此。
- 与 KP-174 的关系：同一条测试，症状相反。KP-174 是退避窗口内多启动一次（`reconcile()` 答 1 而不是 0），已修复；这里是退避期过后没有启动（答 0 而不是 1）。KP-174 不重开，本条单独跟踪。
- 本机对照（t2gq，2026-12-07，Linux 本机）：PR head 与冻结基线 `0c5f13c830` 上各串行跑 10 次，两边都 10/10 通过；单进程墙钟约 0.4 s；两边测试文件逐字节相同。
- 推断（t2gq，未实测）：断言那次 `reconcile()` 时 supervisor 也许还没观测到第二个 worker 的退出；这样第 407 行的 0 也可能不是“在退避期内”，而是“还不知道它退出了”。机理 UNKNOWN。
- 影响：只影响这条测试的读数；CI 上偶发卡住合并队列一轮。
- 规避：CI 上重跑失败的作业。
- 原决定：先登记（t1rd 2026-12-08：墙钟断言，机理在 KP-286 之后看；与 KP-174 互链、不重开）。不放宽断言、不跳过。
- 依据：本条测试第 361–422 行；`src/mobe/core/edge/adapters/platform/lark/runtime/runtime.py` 的 `AdapterRuntime.reconcile`；上面 job 日志里的 traceback 与汇总行；KP-174。
- 负责人：Lark adapter 生命周期维护者 / CI 稳定性线。登记人：t26d（2026-12-08，t1rd 指派）。

## KP-290 Lark 重连风暴测试偶发只扫一轮（`calls` 为 1）：第一轮 0.02 s 的 reconcile 期限包住了测试自己的 100 次回调

- 决定：待查（读代码的假设，未实测；倾向只改测试）；核实 2026-12-14
- 核实依据：`tests/daemon/adapters/lark/lifecycle/worker/support.py:256` 仍将 `_recovery_timing_from_environment` 固定为 0.02 s `reconcile_timeout`，`tests/daemon/adapters/lark/lifecycle/worker/coordination/test_coordination.py:85-90,103` 在扣住首轮 sweep 期间发 100 次 `on_reconnect` 计入该 20 ms 期限，负载下首轮仍可超时并按 fail-closed 停在 `calls == 1`。

- 现象：`tests/daemon/adapters/lark/lifecycle/worker/coordination/test_coordination.py::test_worker_main_reconnect_storm_coalesces_one_final_required_sweep` 第 103 行 `assert seam.adapter.calls == 2` 得到 `assert 1 == 2`。CI 上见于 dev `ce3f6a0df1`（#399，只改 GLOSSARY）的 push gate run 47874513931 attempt 1，pytest (4)，job 146822767074：`1 failed, 9218 passed, 19 skipped, 12 warnings in 1292.69s (0:21:32)`。CI 用 `-n 4 --dist=loadfile`。
- 读代码得到的假设（未实测）：seam `_worker_main_callback_seam`（`tests/daemon/adapters/lark/lifecycle/worker/support.py`）把 `_recovery_timing_from_environment` 固定为 `(900.0, 3600.0, 0.02, 0.02)`，第 4 项是 `reconcile_timeout`，经 `src/mobe/core/edge/adapters/platform/lark/worker/entry.py` 传给 `ReconnectSweepCoordinator(timeout=...)`。`sweep.py` 的 `_call_once` 每轮 `completed.wait(self.timeout)`，超时按失败处理，不再跑最终那一轮（产品按设计 fail closed）。测试让第一轮停在 `release_first.wait(timeout=2)`，连发 100 次 `on_reconnect` 后才放行，这段时间全部算进 0.02 s 的期限；负载下超过 20 ms，第一轮就超时，`calls` 停在 1。读代码时其余能让 `calls == 1` 的路径只有第一轮失败一种。
- 影响：只影响这条测试的读数；产品超时语义按设计。
- 规避：CI 上重跑失败的作业。
- 原决定：先登记（t1rd 2026-12-08）。倾向只改测试：seam 增加 `reconcile_timeout` 关键字（默认仍 0.02，其他测试不变），本测试给足够大的值；先实测确认机理，先红后绿。不改产品超时语义。
- 依据：`support.py` 的 `_worker_main_callback_seam`；`entry.py` 的 `_recovery_timing_from_environment` 与 `ReconnectSweepCoordinator` 构造；`sweep.py` 的 `_call_once`；上面 job 日志。
- 负责人：Lark adapter 生命周期维护者 / CI 稳定性线。登记人：t26d（2026-12-08，t1rd 指派）。

## KP-291 dispatch tick 测试 `test_blocked_harness_reconcile_does_not_stall_dispatch_tick` 偶发超出 0.3 s 墙钟门（CI 实测 0.726 s）

- 决定：待查（读代码的推断，未实测；倾向改为断言顺序）；核实 2026-12-14
- 核实依据：`tests/daemon/dispatch/runtime/test_dispatch_runtime_state_owner.py:126,197`（及同文件第 268、346 行）仍使用硬墙钟门 `assert time.monotonic() - started < 0.3`，将 `on_timer` 约十个同步阶段与线程调度延迟全部计入 0.3 s，CI 高负载下仍可能超时误报。

- 现象：`tests/daemon/dispatch/runtime/test_dispatch_runtime_state_owner.py::test_blocked_harness_reconcile_does_not_stall_dispatch_tick` 第 197 行 `assert time.monotonic() - started < 0.3` 失败：`assert (1012.904095436 - 1012.177707053) < 0.3`，约 0.726 s。CI 上见于 dev `ce3f6a0df1` 的同一 push gate run 47874513931 attempt 2，pytest (4)，job 146840657836：`1 failed, 9218 passed, 19 skipped, 12 warnings in 1067.26s (0:17:47)`。attempt 1 同一分片失败的是 KP-290 那条。CI 用 `-n 4 --dist=loadfile`。
- 读代码的推断（未实测）：测试把 harness 的 reconcile 与 inbox 的 prune 各扣住最长 2 s（`release_*.wait(2)`）。actor 模式下 `src/mobe/core/app/runtime/bridge.py` 的 `on_timer` 把 reconcile 交给 lane 后不等；若 `on_timer` 真被其中之一挡住，耗时应接近 2 s，而不是 0.73 s。`on_timer` 仍同步执行约十个阶段，0.3 s 的墙钟门把这些阶段与线程调度延迟也算了进去。同一文件第 268、346 行也有同样的 0.3 s 门。
- 影响：只影响这条测试的读数。
- 规避：CI 上重跑失败的作业。
- 原决定：先登记（t1rd 2026-12-08）。倾向改为确定性写法：断言 `on_timer` 返回时 reconcile 与 prune 还没有返回（各加一个 returned 事件），另给一个远小于 2 s 的宽松上限防挂死；先用受控时序实测（在一个同步阶段睡 0.5 s，旧测试应红、新测试应绿；把 reconcile 改成在 `on_timer` 内同步调用，新旧测试都应红），先红后绿。
- 依据：`bridge.py` 的 `on_timer`；本条测试第 126–200 行；上面 job 日志。
- 负责人：调度运行时线 / CI 稳定性线。登记人：t26d（2026-12-08，t1rd 指派）。
- 负责人：doctor 各检查所在模块的负责线；本线（t26d）出 PR。登记人：t26d（2026-12-07，t1rd 裁定）。

## KP-300 Pi 成员在 daemon epoch 变更后不重新注入 kept 消息

- 决定：已修复（v0.5.5.6，#511）
- 核实依据：#511（`b0876f18c419`）已在 `src/mobe/core/edge/adapters/harness/pi/resources/pi_harness_attach.ts:217,518` 修复 re-wake 清空 `kept` 时同步置空 `chainHead`（丢弃 `afterCursor`），使 daemon epoch 变更后 `kept` 消息重新拉取并恰好再注入一次，并补齐跨 epoch 合约测试 P7（`e7711f4d09`）。

- 现象：Pi 扩展对一条消息得到 settle hint `keep` 后不再注入它（`pi_harness_attach.ts` 的 `kept` 集合）。按设计，daemon epoch 变更允许把 kept 的消息再注入一次（`applyChangeRows` 在 `rewakeReason` 非空时清空 `kept`）。成员模式下这一次不会发生。探针（2026-12-08，基于 `tests/daemon/harnesses/pi/extension/_pi_attach_support.py` 的成员模式 rig）：在 `epoch-1` 让 `m-1` 得到 `keep`，确认只注入过 1 次，然后把 daemon epoch 改为 `epoch-2`。10 秒内仍只注入 1 次（`sent_after_epoch=1`），而扩展已在新 epoch 发出 private turn refresh。S9 之前的源码上同样失败，所以这是既有缺口；S9 把成员模式定为唯一模式后，它就是生产行为。
- 影响：一条被 harness 判为 `keep` 的消息，在 daemon 重启或 epoch 变更后不再交给 Pi 处理，而只停留在 pending 里，直到别的消息引起一次新的注入，或者成员重启。这是投递正确性问题。
- 规避：重启该 Pi 成员（`mobe agent stop` 后 `mobe agent start`）。新扩展进程会重新捕获该消息。
- 原决定：待修（t1rd 2026-12-08 裁定）。进 S9 之后的回归层，不排到发版后。先红后绿：上述探针作为失败用例，修复后转绿。`test_pi_carrier_contract.py` 的 P7 现在只钉同 epoch 这一半，文件头写明了这一点；修复时把跨 epoch 那一半补回 P7。
- 依据：探针用例 `test_probe_kept_message_reinjected_after_epoch_change` 在成员模式下给出 `assert 1 == 2`。成员 re-wake 不重放 cursor，后继捕获也排除了 kept 批次（`pi_inbox_watch.ts` 的 `rewakeReason` 与 `pi_harness_attach.ts` 的 `applyChangeRows`）。
- 负责人：hc-terminal-backend 线（S9 之后的回归层）。登记人：hc-next（2026-12-08，t1rd 裁定）。
- 状态变化（2026-12-09，回归层）：已修复，代码在 intg/hc-terminal-backend。re-wake 清空 `kept` 时，若此前确有 kept 消息，同时丢弃后继 cursor（`pi_harness_attach.ts` 的 `applyChangeRows` 把 `chainHead` 置空），下一次 `message.pending.batch` 不带 cursor，daemon 返回全部未消费消息，kept 消息因而再注入一次，并由新的 settle hint 重新决定。daemon 侧语义不变：不带 cursor 的捕获取全部未消费消息，`afterCursor` 的后继从不重复前驱成员（`inbox/service/projection.py`）。修复前还有一个附带现象：re-wake 把 kept 消息放回待注入队列，而后继捕获又排除它，扩展因此每次轮询都开一个空 turn 再结束（`agent.member.turn.started` / `ended` 成对重复）；修复后不再出现。验证（Linux 本机，umask 0022）：P7 补回跨 epoch 一半 `test_kept_message_is_reinjected_once_after_a_daemon_epoch_change`（`tests/daemon/harnesses/pi/extension/test_pi_carrier_contract.py`，断言新 epoch 下恰好再注入一次、仍不 ack 不 reply、turn.started 共 2 次），修复前以 `TimeoutError: no injection` 失败，修复后通过；变异“只丢 cursor、不清 kept”被该用例杀死。焦点集 `tests/daemon/harnesses/pi`、`tests/daemon/harnesses/interactive` 与 `test_harness_capabilities.py`：672 passed, 2 skipped（两处均要求 Windows 文件系统）。真实 Pi TUI 与真实 daemon 重启下的端到端未实测（UNKNOWN）。

## KP-301 Codex 成员：被拒的 turn report 无限重试，unavailable ack 直接记为 STATUS_UNKNOWN，日志 stage 名过时

- 决定：已修复（v0.5.5.6，#511）
- 核实依据：#511（`58d8ba17565c`）已修复第 1、3 项：`src/mobe/core/runtime/harness/carrier/codex_carrier_support.py:16,124` 对 `REFUSED_REPORT_CODES` 立即丢弃记录、其他失败上限 `REPORT_ATTEMPT_LIMIT` 次，`_settle_status_unknown` 日志改为 `stage="message.ack"` 并清理残留常量。第 2 项经核实（`b0e6c6b637eb`）非缺陷，`MESSAGE_ACK_UNAVAILABLE` 在三端载体均按终态处理（`e7711f4d09`）。

- 现象：S9 起交互 Codex 载体只剩成员模式（`src/mobe/core/edge/adapters/harness/codex/carrier.py`），随之有三处行为：
  1. `TurnReportRelay.flush`（`src/mobe/core/runtime/harness/carrier/codex_carrier_support.py`）发送 turn report 时，任何异常都保留该 report，并按指数退避重试（上限 5 秒）。daemon 以已发布错误码明确拒绝的 report 也一样，所以会无限重试，并且挡住后面的 report。
  2. 成员模式下，`message.ack` 答 unavailable 的单条消息由 `_settle_ack_unavailable`（`src/mobe/core/edge/adapters/harness/codex/settlement.py`）直接记为 STATUS_UNKNOWN。旧模式的 `message.status` 查询预算与 settled-elsewhere 判定已随 S9 删除。
  3. `_settle_status_unknown` 的日志仍写 `stage="message.status"` 和 `limit`（status 查询预算），但成员模式已不发 `message.status`。
- 影响：
  1. 第 1 处：一条永远会被拒的 report（例如成员已被接替）让 relay 每 5 秒重试一次并写一行 warn，直到成员结束，之后的 turn report 也送不出去。
  2. 第 2 处：一次瞬时的 ack 不可用就把消息终结为 STATUS_UNKNOWN，不再确认它实际是否已被结算。
  3. 第 3 处：日志的 stage 与 limit 会误导排障。
- 规避：重启该 Codex 成员。排障时按 `daemonCode` 判断，不看 `stage`。
- 原决定：待修（t1rd 2026-12-08 裁定）。进 S9 之后的回归层，先红后绿：
  - turn report 重试设上限，遇到已发布错误码的拒绝时终止并记录，不新增错误码；
  - unavailable ack 的处理与日志字段同层修正。
- 依据：上述三处源码，交互 Codex 载体 S9 层 `3ceea0c525`（intg/hc-terminal-backend）。
- 负责人：hc-terminal-backend 线（S9 之后的回归层）。登记人：hc-next（2026-12-08，t1rd 裁定）。
- 状态变化（2026-12-09，回归层）：已修复，代码在 intg/hc-terminal-backend。逐处：
  1. 已修复。`TurnReportRelay.flush` 遇到 `agent.member.turn.started` / `ended` 已声明的拒绝码（`INVALID_ARGUMENT`、`CALLER_NOT_AUTHORIZED`、`STALE_SESSION`、`SESSION_SUPERSEDED`，即 `REFUSED_REPORT_CODES`；测试核对它与 `REPORT_REGISTRY` 的声明一致）时丢弃该 report，写一行 `worker.carrier.error`（`stage="turn-report"`、`daemonCode`、`attempts`），接着送下一条。其他失败（daemon 未确认、连接错误）照旧退避重试，连续 8 次（`REPORT_ATTEMPT_LIMIT`）仍失败则丢弃并记录；送达一次即清零。不新增错误码。
  2. 核实后不是缺陷，不改行为（协调者 2026-12-09 确认）。登记时的前提“瞬时的 ack 不可用”不成立。依据：
     - 返回码：daemon 对已结算的行再次 ack 答 `acknowledged: true`（`MESSAGE_ALREADY_SETTLED`）；只有该行不存在、已由失败路径终结结算，或在查询与更新之间被别处消费时，才答 `MESSAGE_ACK_UNAVAILABLE`（`src/mobe/core/domain/messaging/inbox/service/delivery/retry.py` 的 `ack`）。这几种情况再 ack 都不能结算该行。Codex 载体只有这个码进 STATUS_UNKNOWN（`codex_carrier_support.py` 的 `HintPort`）；连接错误和其他失败进 `_defer_settlement` 退避重试。
     - 三处载体处理一致：共用的 `IpcCarrierPort.ack`（`runtime/harness/carrier/contract.py`）、Pi 扩展（`pi_harness_attach.ts` 的 `CODE_ACK_UNAVAILABLE`）与 Claude Channel（`edge/api/mcp/channel/adapter.py`）都把该码当作不再重试的终态。
  3. 已修复。`_settle_status_unknown` 的日志改为 `stage="message.ack"`，删去 `limit` 与 `DEFAULT_STATUS_QUERY_LIMIT` 残留。
  验证（Linux 本机，umask 0022）：新文件 `tests/daemon/harnesses/carrier/test_codex_turn_report_relay.py` 与 `test_codex_carrier_settlement.py` 的新断言，在修复前的源码上 7 failed, 11 passed（6 条在新文件，含常量尚不存在的 ImportError；1 条是 stage 断言），修复后通过。焦点集 `tests/daemon/harnesses/codex`、`tests/daemon/harnesses/carrier`、`tests/daemon/harnesses/interactive`：588 passed。真实 Codex 成员被接替后的端到端未实测（UNKNOWN）。

## KP-302 空闲 Codex 成员没有 doorbell，每 0.5 秒列一次待收消息

- 决定：只登记，发版后排（需要成员侧 doorbell 设计）；核实 2026-12-14
- 核实依据：登记为发版后排期。`src/mobe/core/edge/adapters/harness/codex/carrier.py:255,277,518-529` 仍未实现成员侧 doorbell，`_poll_main` 在空闲时仍以 `poll_seconds=0.5` 固定周期向成员通道轮询待收消息。

- 现象：交互 Codex 成员载体不持有 `message.pending.wait`。S9 删除了旧模式，成员侧又没有等价的 doorbell，所以载体的轮询线程（`carrier.py` 的 `_poll_main`，`poll_seconds` 默认 0.5）在空闲时每 0.5 秒向成员通道列一次待收消息，约每分钟 120 次。
- 影响：每个在线 Codex 成员给 daemon 带来固定的空闲 IPC 负载，与成员数成正比。没有观察到功能错误。
- 规避：无需操作。
- 原决定：只登记，发版后排（t1rd 2026-12-08 裁定）。需要先做成员侧 doorbell 设计，由 daemon 在有新消息时唤醒成员，然后才能去掉固定轮询。
- 依据：`carrier.py` 中 `poll_seconds=0.5` 与 `_poll_main`。S9 Codex 载体层删除了 `message.pending.wait` 的持有（`3ceea0c525`）。
- 负责人：hc-terminal-backend 线（发版后排期）。登记人：hc-next（2026-12-08，t1rd 裁定）。

## KP-303 `test_worker_workflow_notification_stays_from_the_worker_session` 依赖执行顺序：单文件运行失败

- 决定：只登记，不修、不阻塞；核实 2026-12-14
- 核实依据：本次单跑 `tests/daemon/delivery/message/test_authenticated_message_sender.py:366` 的工作流通知用例。默认原生后端因缺少 `mobe._core` 在准备阶段受阻，指定 `MOBE_ACTOR_BACKEND=reference-abi` 后复现 `CLI services are not installed`。

- 现象：`tests/daemon/delivery/message/test_authenticated_message_sender.py` 中的该用例，单独运行或只跑本文件时失败，报 `RuntimeError: mobe.cli.commands.common.services: CLI services are not installed`。随更大的焦点集运行时可能为绿。
- 影响：只影响测试结论的可复现性：同一用例的结果取决于同一 pytest 进程里先跑了什么。产品行为不受影响。
- 规避：判定时不单独以本文件的结果为准；需要单独复跑时，与会导入 `mobe.cli.runtime.entry` 的测试一起跑，或在同一进程先安装 CLI services 测试替身。
- 原决定：只登记，不修、不阻塞（t1rd 2026-12-08）。
- 依据：
  1. 用例经 `_WorkflowNotificationSender.send`（`src/mobe/cli/commands/workflow/control.py`）调用 `get_services()`；该进程级全局只由 `install_services` 设置，未设置时抛上述错误（`src/mobe/cli/commands/common/services.py`）。
  2. 用例只替换了 `_cli_support._daemon_request`，没有安装 CLI services。生产中 `src/mobe/cli/runtime/entry.py` 在模块导入时调用 `install_services(runtime)`，所以只有同一 worker 进程里此前有测试导入过该模块，用例才转绿。
  3. 复现（intg/hc-terminal-backend `9984d2201e`，umask 0022，剔除 CLAUDE*/ANTHROPIC* 环境变量）：`-k` 单跑 1 failed；整文件 `-n 4` 为 1 failed, 28 passed；整文件 `-n 0` 也是 1 failed, 28 passed。随 S9-A 第 1 层的 19 项焦点集运行时为绿（539 passed, 1 xfailed）。
- 负责人：hc-terminal-backend 线（只登记）。登记人：hc-next（2026-12-08，t1rd 裁定）。

## KP-304 `test_the_import_smoke_leaves_no_bytecode_under_src` 在 CI 分片里偶发红：数整个 `src` 下 `.pyc`，同分片其他 xdist worker 并发写入

- 决定：已修复（v0.5.5.6，#514）
- 核实依据：#514 改在独立源码副本上验证字节码写入，见 `tests/tooling/architecture/platform/test_windows_import_smoke.py:135-153`（`06b8377b01`）。

- 现象：`tests/tooling/architecture/platform/test_windows_import_smoke.py::test_the_import_smoke_leaves_no_bytecode_under_src` 在 CI pytest 分片里失败，`assert 1876 == 1874`（`where 1876 = _pyc_under_src()`）。同一提交的其余分片、static 与 actor-turn-audit 均绿。
- 影响：只影响 CI 读数。gate 汇总 `pytest=failure`，合并被挡到重跑为止。产品行为不受影响。
- 规避：只重跑失败的分片作业。
- 原决定：只登记，发版后随 hc-terminal-backend 乙组进 dev 并修（t1rd 2026-12-08）。倾向修法：在子进程 import 前后各取一次 `src` 下 `.pyc` 的文件集，比较两者的差，并排除外层 pytest worker 在同一窗口里写入的文件（例如只计子进程 import 所涉模块对应的 `.pyc`，或在子进程内记录自己写出的文件）。不改为放宽计数。修复按先红后绿：用一个在窗口内往 `src` 写 `.pyc` 的并发写者注入，旧测试应红、新测试应绿；把子进程的 `-B` 去掉，新旧测试都应红。
- 依据：
  1. 测试在调用前后各数一次整个 `src` 下的 `.pyc`（`_pyc_under_src()`），断言两数相等。子进程以 `sys.executable -I -B` 运行，不写字节码（KP-293 的修复）。
  2. CI 外层 pytest 不带 `PYTHONDONTWRITEBYTECODE`，本身会写字节码：失败时 before 已是 1874。分片以 `-n 4 --dist=loadfile --max-worker-restart=0` 运行，同分片其他 worker 首次 import 某模块时会在这个窗口内往 `src` 写 `.pyc`，计数因而多出。KP-293 的修复验证只在串行条件下检查过外层写入（见 KP-293「修复验证」）。
  3. 实测：#477 合并头 `017e89dc80`，run 48088483356 的 pytest (1) 作业 `1 failed, 8597 passed, 22 skipped, 3 xfailed, 1 xpassed`，唯一失败即本条。同一 PR 合并前的头 `c66e6e4a4b` 上分片 1 为绿；该分支只改 `src/mobe/core/runtime/harness/capabilities.py`，与本测试无关。t1rd 只重跑失败作业后，pytest (1)（job 147569657013）通过，gate 转绿（2026-12-08）。
- 负责人：hc-terminal-backend 线（发版后修）。登记人：hc-next（2026-12-08，t1rd 裁定）。

## KP-305 Codex carrier 合约测试 `test_a_delayed_turn_start_cannot_reorder_the_failed_ended_reports` 在 CI 分片负载下 2 秒 `wait_for` 超时

- 决定：只登记，随 hc-terminal-backend 乙组进 dev 并修（倾向：2 秒等待改用本文件的 `WATCHDOG`，断言含义不变）；遇到先重跑失败作业；核实 2026-12-14
- 核实依据：`tests/daemon/harnesses/codex/test_codex_carrier_contract.py:571,584,587-589`（及同组第 613 行）在放出被扣 `CarrierTurnStarted` 后仍使用 `timeout=2.0` 而非 `WATCHDOG`（12 s），CI `-n 4` 分片负载下 settlement 退避重试加载体轮询仍可超过 2 s 导致超时失败。

- 现象：`tests/daemon/harnesses/codex/test_codex_carrier_contract.py::test_a_delayed_turn_start_cannot_reorder_the_failed_ended_reports` 在 CI pytest 分片里失败：`assert wait_for(lambda: len(server.prompts) >= 2, timeout=2.0)` 为假（#480 头上该文件第 565 行）。turn-1 失败、被扣住的 turn-start 事实放出之后，2 秒内没有等到第二次 prompt。单独运行 10 次全部通过。
- 影响：只影响 CI 读数。gate 汇总 `pytest=failure`，合并被挡到重跑为止。这次失败只说明第二次 prompt 没在 2 秒内到达；没有证据表明 turn-2 丢失或 ended 报告顺序错乱。
- 规避：只重跑失败的分片作业。
- 原决定：只登记，随 hc-terminal-backend 乙组进 dev 并修（2026-12-08）。倾向修法：这条测试断言的是两条 ended 报告的顺序（`ended[:2] == ["turn-1", "turn-2"]`），不是延迟。把它和同组 `test_a_turn_that_loses_its_delivery_still_reports_ended` 里放出被扣事实之后的 `timeout=2.0` 改用本文件的 `WATCHDOG`（12 秒），只等真实条件，断言含义不变。这与本文件 2026-11-02 决策记录（X7 末条断言改用 `wait_for` 加 WATCHDOG）是同一做法。intg/hc-terminal-backend 上的成员模式版本仍是 2 秒（第 584、587、589、613 行），修在该版本上。不改产品重试节奏。修复按先红后绿：给假 `Server.start_turn` 的第二次调用注入 2.5 秒延迟，旧测试应在第二次 prompt 的等待处红，新测试应绿；注入超过 WATCHDOG 的延迟时新测试仍应红。
- 依据：
  1. 实测：#480（intg/magpie-c）头 `a145f2c9d3`，gate run 48178633059 的 pytest (4) 作业（job 147875302182）`1 failed, 8642 passed, 17 skipped, 4 xfailed, 10 warnings in 815.99s (0:13:35)`，唯一失败即本条，`tests/daemon/harnesses/codex/test_codex_carrier_contract.py:565: AssertionError`。同一 run 的 pytest (3) 另有一条失败（`tests/daemon/home/test_home_lease_renewal_diagnostics.py::test_stalled_file_renewal_reports_io_stage_at_original_fence`，`TimeoutError: home lease expired before claim settled`），与本条无关，不在本条范围。
  2. 测试结构：`hold_first_turn_started` 扣住第一个 `CarrierTurnStarted`，测试先以 WATCHDOG 等 turn-result 错误日志，再放出被扣的事实，之后才是 2 秒等待。turn-2 要经过 settlement 重试排期（夹具 `settlement_retry_seconds=0.01`，按 `capped_exponential` 增长，上限 5 秒）和 carrier 的待收消息轮询才会发出。分片以 `-n 4` 运行，调度饥饿时这段可以超过 2 秒。本条没有测量过这段在 CI 上的实际延迟。
  3. 单独运行 10/10 通过（2026-12-08）。
- 负责人：hc-terminal-backend 线（乙组随修）。登记：2026-12-08。

## KP-306 headless carrier 测试 `test_settled_batch_result_does_not_revive_a_late_offer_claim` 在 CI 分片负载下 `IndexError`：30 毫秒超时内假 harness 还没被调用

- 决定：只登记，随 hc-terminal-backend 乙组进 dev 并修（倾向：读 `dispatched[0]` 前有界等待假 harness 被调用，30 毫秒超时不变；未实测）；遇到先重跑失败作业；核实 2026-12-14
- 核实依据：`tests/daemon/harnesses/carrier/headless/test_headless_carrier.py:566,592,598` 仍将 `_dispatch_agent_timeout_ms` 设为 30 且在 `_dispatch_harness_deliveries() == 0` 后直接索引 `harnesses.dispatched[0]`，未等待假 harness `dispatch` 被调用，分片负载下线程未在 30 ms 内调度到位时仍报 `IndexError`。

- 现象：`tests/daemon/harnesses/carrier/headless/test_headless_carrier.py::test_settled_batch_result_does_not_revive_a_late_offer_claim` 在 CI pytest 分片里失败。`bridge._dispatch_harness_deliveries() == 0` 通过，紧接着 `assert harnesses.dispatched[0].message_ids == ("r1", "r2")` 报 `IndexError: list index out of range`：`dispatched` 还是空表。
- 影响：只影响 CI 读数。gate 汇总 `pytest=failure`，合并被挡到重跑为止。没有证据表明产品丢失或重复投递。
- 规避：只重跑失败的分片作业。
- 原决定：只登记，随 hc-terminal-backend 乙组进 dev 并修（协调者 2026-12-09）。倾向修法（读代码推断，未实测）：测试的假 `Harnesses.dispatch` 在追加 `dispatched` 后置一个 `threading.Event`，测试在读 `dispatched[0]` 前先有界等待这个事件（例如 5 秒；本文件没有 `WATCHDOG` 常量，需要新增）。30 毫秒的 `_dispatch_agent_timeout_ms` 保持不变，因为“offer 超时之后才完成”正是这条测试的被测前提。同文件第 548 行与第 710 行的两条同构测试有相同写法，一并修。不改产品代码。修复按先红后绿：让 dispatch actor 处理第一个 `DispatchOffer` 前先睡 100 毫秒，旧测试应在第 598 行报 `IndexError`，新测试应绿。
- 依据：
  1. 实测：#489（`fix/ci-scripts-sigpipe` → dev）头 `9688bc1a7f`，run 48194000449 第 3 次尝试的 pytest (2) 作业（job 147950348815）`1 failed, 9264 passed, 12 skipped, 1 xfailed, 11 warnings in 644.21s (0:10:44)`，唯一失败即本条，`tests/daemon/harnesses/carrier/headless/test_headless_carrier.py:598: IndexError`。该 PR 只改 CI 脚本，与本测试无关。
  2. 读代码（`src/mobe/core/domain/messaging/dispatch/runtime/offers.py` 的 `offer_sync` 与 `_submit`）：测试把 `_dispatch_agent_timeout_ms` 设为 30。`_submit` 把 offer 交给 dispatch actor 后最多等 30 毫秒的接收应答，等不到就返回 `None`，`offer_sync` 随即以 `DispatchAgentTimeout` 结束，`_dispatch_harness_deliveries()` 返回 0。按源码注释，被接收的命令之后仍会执行。所以在正常调度下，假 harness 在这 30 毫秒内已被调用并阻塞在 `release.wait(2)`，`dispatched` 有一项；分片以 `-n 4` 运行，若 actor 或 harness 调用线程 30 毫秒内没被调度到，返回 0 时 `dispatched` 仍为空，测试在第 598 行读空表。测试只断言返回值为 0，没有等待 harness 真被调用。
  3. 这一推断没有在本机复现，也没有测过 CI 上的调度延迟：UNKNOWN。intg/hc-terminal-backend `96738ced00` 上该测试与 `offers.py` 与 #489 头一致（`git diff` 为空），失败行同为第 598 行。
  4. 后续观测（2026-12-14）：#865 的 gate 运行 `49201459669`、pytest (2) 作业 `151359776536` 中，同一用例在第 616 行失败；首个 dispatch 断言与结果结算均已通过，但后续投递中没有 `r3`。该次是缺少 `r3` 的断言失败，不是此前的 `IndexError`，不能据此推断旧失败机制。
- 负责人：hc-terminal-backend 线（乙组随修）。登记：2026-12-09。

## KP-307 成员载体与 daemon 版本不一致只有载体自己知道：成员视图与 `mobe doctor` 没有信号

- 决定：发版后排期（方向：在成员视图 `agent.member` 状态里给出 channel 失配原因，不恢复 `interactiveSessions`）；规避：按迁移指南重启该成员；核实 2026-12-14
- 核实依据：登记为发版后排期。`src/mobe/core/runtime/harness/terminal/carrier.py:153` 虽在 `hello` 校验 `channelBuildVersion == __version__`，但 `src/mobe/core/app/composition/cell_observation/member_runtime.py` 仍未投影载体 `ready`/版本失配原因，`src/mobe/cli/commands/doctor/commands.py:608` 的 `mcp-channel-generation` 仍读恒为空表的 `interactiveSessions`，成员视图与 doctor 仍无信号。

- 现象：升级后仍在运行的成员载体（例如 Claude 成员）与 daemon 的构建版本或 channel 协议版本不一致时，`agent.member.carrier.hello` 应答 `ready: false`（`src/mobe/core/runtime/harness/terminal/carrier.py` 的 `hello` 比较 `channelBuildVersion` 与 `channelProtocolVersion`），Claude Channel 的工具调用随后得到 `MCP_CHANNEL_STALE`（`src/mobe/core/edge/api/mcp/channel/adapter.py` 第 245 行）。这些只在载体一侧可见：成员视图（`src/mobe/core/app/composition/cell_observation/member_runtime.py`）投影终端事实（如 `statusKind`），不投影载体的 `ready`；`mobe doctor` 的 `mcp-channel-generation` 检查读 `interactiveSessions`（`src/mobe/cli/commands/doctor/commands.py` 第 579 行），该字段按 S9 裁定恒为 `[]`，检查因而不出行。
- 影响：用户看到工具调用失败，但成员列表与 doctor 都看不出原因是载体版本过旧。
- 规避：按 `docs/guides/migration-interactive-sessions-retired.md` §3 重启该成员。
- 原决定：发版后排期（协调者 2026-12-09）。方向：在成员视图（`agent.member` 状态）给出 channel 失配原因；不恢复 `interactiveSessions`，该字段按 F 裁定保留恒为 `[]`。修复按先红后绿：让假载体以旧 `channelBuildVersion` 完成 hello，成员视图应给出失配原因。
- 依据：读代码（上列三处，intg/hc-terminal-backend `b310f04ebd`）；S9 H 层把 `contract/wire/mcp-channel-stale.md` 改写为 member hello 的 ready 标志后发现。未在真实成员上复现：UNKNOWN。
- 负责人：hc-terminal-backend 线（发版后）。登记：2026-12-09。

## KP-308 成员终端 attach、投递重试与设备审批的进程拓扑检查以 `CALLER_NOT_AUTHORIZED` 拒绝

- 现状（#1637）：进程拓扑不再决定准入。同一系统用户经本机 IPC 的调用一律视为本机操作者，Agent 会话也在内；其他来源返回 `LOCAL_OPERATOR_REQUIRED`，范围见[契约](../../contract/daemon-request/README.md#local-operator-topology)。打开 `daemon.subscribe` 被拒时仍返回 `SENDER_NOT_AUTHENTICATED`。成员终端 attach 仍拒绝从成员终端内部发起，只为避免终端接到自身形成回环。下面两条是 #1637 之前的记录。
- 决定：已修复（unreleased (dev)，#1593）。成员终端 attach、投递重试与设备审批（含配对与接收设备投票）的拓扑拒绝改为 `LOCAL_OPERATOR_REQUIRED`（契约同步）；来源不是 `ipc` 或带 `actor`/`sessionRef`/`onBehalfOf` 时仍返回 `CALLER_NOT_AUTHORIZED`。同一检查与新码也用于仅限 owner 的服务商、模型、`userKey.*` 方法和经预览确认的删除（见[决策 d-local-operator-topology](decisions.md#d-local-operator-topology)）。待后续：`daemon.proxy.*`、`autoupdate.configure`、`user.profile.*` 与打开 `daemon.subscribe` 的拓扑拒绝仍返回 `CALLER_NOT_AUTHORIZED`，本次不动（协调者 2026-12-21）。
- 原决定：发版后改为如实的错误码（契约同步）；本层只在 docstring 写明是拓扑保护；核实 2026-12-14
- 核实依据：登记为发版后修改。`src/mobe/core/app/terminals/members.py:168-172`、`src/mobe/core/edge/api/ipc/router.py:195`、`src/mobe/core/app/application/messaging/inbox_surface/recovery.py:33` 与 `src/mobe/core/app/application/wiring/services.py:33` 对成员终端 attach、投递重试与设备审批的进程拓扑拒绝仍返回授权类错误码 `CALLER_NOT_AUTHORIZED` 与“local operator”文案。

- 现象：R29 删除本机 IPC 的调用方分类后，保留了按进程拓扑的检查，拒绝时都返回 `CALLER_NOT_AUTHORIZED`，这个码与文案都表示授权失败，但判定的其实是进程拓扑：
  - `src/mobe/core/app/terminals/members.py` 的 `_check_operator_peer`：peer 是 daemon 受管的成员终端进程时拒绝 attach，防止受管终端 attach 自身形成自环（「Terminal viewer requires a local operator.」）。
  - `src/mobe/core/edge/api/ipc/router.py` 的 `_is_local_operator`：投递恢复（不投影 `memberDeliveries`、拒绝投递重试，「Delivery retry requires local operator IPC.」）与 owner 设备审批（`admit_owner_device`，「Device membership requires local operator IPC.」）共用这一处。合并 dev 时 dev 的这处按 identity binding 判定，`recovery.py` 另有自己的 `_operator`；按协调者 2026-12-09 裁定，保留 dev 的共用结构、内容换成拓扑判定，删去 `recovery.py` 的 `_operator`。
  - 拓扑判定的规则：origin 须为 `ipc` 且不带 `actor`/`sessionRef`/`onBehalfOf`；peer 父链经过 connector 持有的成员终端进程、或经过本 home 私有 hc core 报告的 server 或 holder 进程（`server.status` 的 `pid`、`holders[].pid`，带 birth identity 校验，`terminals.private_core_hosts_peer`），或经过 daemon 自身，即判为受管、拒绝。第二条不依赖收养，所以 connector 为空、没有 connector、私有 core 里有未被收养的终端这三种情形同样拒绝。私有 core 的 socket 存在但状态读不到、或认不出 core server 时按拒绝处理。只认本 home 的私有 core，运维者自己的 hc core 不参与判定。
- 影响：调用方看到授权失败，会以为是身份或权限问题；文案里的 local operator 与 R29 之后「本机 IPC 不区分 agent 与运维者」的决定不一致。设备审批的判定从 identity binding 改为本 home 受管进程拓扑，影响 user-cell 线的设备审批（dev `ad530e4ab`）：hc 托管的成员即使未被收养也不能批准设备；在 hc 托管成员之外运行的 agent（例如运维者自己在 hc 里起的 agent）与运维者不可区分，按 R29 的原则放行。私有 core socket 残留而 core 已不在时，设备审批与投递重试被拒，直到 daemon 重新起私有 core 或 socket 被清理。
- 规避：无需规避；从受管成员终端内部执行 attach、投递重试或设备审批本来就不受支持，请在成员终端之外的 shell 里执行。
- 原决定：发版后改为如实的错误码与文案，并同步契约（协调者 2026-12-09）。R29 层不改契约，只在 docstring 写明它们是进程拓扑保护、不是授权。修改按先红后绿：用受管 peer 调 attach、重试与设备审批，断言新码。私有 core 规则（协调者 2026-12-09 裁定，不接受「维持现状加登记」）随 #511 合入。
- 依据：
  - 协调者 2026-12-09 对 R29 回执的裁定（两处保留，条件是写明拓扑保护并核对错误码），以及对 #511 语义冲突 1 的两次裁定（选 A；加私有 core 规则并 fail closed）。
  - 只靠 connector 的拓扑判定在真实私有 core 下的实测（Linux 测试主机，hc 0.1.22，隔离 home）：成员终端程序的父链是 holder → systemd --user，不经过 daemon；终端已登记时拒绝，connector 为空、无 connector、未收养终端三种情形放行。加私有 core 规则后同一实测 A–E、E2（运维者自己的 hc core）与私有 core 停止后的运维者全部符合预期。
  - 用例 `tests/daemon/cells/user/devices/test_operator_topology.py`（真实进程树，core 状态由 fake hc server 回答）：去掉私有 core 规则时 4 failed、3 passed（connector 为空、无 connector、未收养、fail closed 四例红），加上后 7 passed。
- 负责人：hc-terminal-backend 线（发版后）。登记：2026-12-09；2026-12-09 合并 dev 时扩到设备审批并加私有 core 规则。

## KP-341 service-connect 并发首调用例红「仍有 `service-connect-scheduler` 存活线程」：前序启动失败用例漏线程

- 决定：已修复（v0.5.5.6，#500）
- 核实依据：#500（`db54e0ec97ca`、`c5f890524b85`）已调整 `src/mobe/core/app/application/netendpoints/services.py:271` 先调用 `self._grant_source()` 再启动 `_ServiceScheduler`，构造失败不再泄漏 `service-connect-scheduler` 后台线程，同时并发首调用例仅断言自身 manager 的线程（`1a1410cb2b`）。

- 现象：dev `8096ec97f7` 的 push gate（run 48210567334，作业 pytest (2)，gw1）中，`tests/integration/service_connect/test_service_connect_lifecycle.py::test_concurrent_first_service_calls_construct_and_close_exactly_one_manager` 第 170 行失败。`_close_service_connect(1.0)` 已返回 True，但进程内仍有名为 `service-connect-scheduler` 的存活线程（该断言按线程名扫描整个进程）。同一 run 的重跑（attempt 2）同样失败，所以在这个提交上它每次都红，不是偶发。同一用例在 `538eed529c` 的 gate 中通过。
- 原因（按 `8096ec97f7` 读代码并本地复现）：
  - 本用例自己的 scheduler 已收干净：`ServiceManager.close`（`src/mobe/core/edge/services/service_connect/manager.py:341`）只有在 scheduler 线程已退出时才返回 True。
  - 存活的线程来自同一 worker 先跑的 `tests/daemon/startup/test_startup_event_reconciliation.py::test_service_connect_construction_failure_is_a_named_startup_phase`。该用例让 `_require_orgfs_runtime` 抛错，检查启动失败事件。
  - `src/mobe/core/app/application/netendpoints/services.py` 的 `_build_service_manager` 在第 266 行先启动 `_ServiceScheduler`（线程立即开始），第 267 行在 try 之外调 `self._grant_source()`。`_grant_source` 内部调 `_require_orgfs_runtime()`（第 374 行）；它一抛错，第 282 行 `scheduler.shutdown(5.0)` 就不会执行，空闲的 daemon 线程一直留在进程里。
  - 这个顺序由 `40b2f14448`（2026-12-08）引入：此前 `_grant_source()` 作为 `ServiceManager(...)` 的参数，位于 try 之内。`538eed529c` 已含该提交；那次通过，是因为 `--dist=loadfile` 没有把两个文件按这个顺序分到同一 worker。#328 不涉及该区域。
  - CI 证据：shard-2 的 JUnit 中，漏线程的用例排在第 8155 条，失败用例排在第 9293–9298 条。JUnit 不记录 worker，所以「同在 gw1」由本地复现支持，没有从 CI 记录直接读出。
- 本地复现（`8096ec97f7`，单进程，`-p no:randomly`，umask 0022，各 3 次）：
  - 只跑 lifecycle 文件：3/3 通过。
  - 先跑漏线程的用例、再跑 lifecycle 文件：3/3 失败，失败点同 CI。
  - 顺序反过来：3/3 通过。
  - 用逐用例线程探针跑 68 个相关文件：唯一漏出 `service-connect-scheduler` 的用例就是上述启动失败用例。同轮中 `tests/integration/service_connect/test_grant_only_startup.py` 的两个用例也因数到这个线程而失败（CI 上它在另一个 shard）。
- 影响：
  - 测试：凡是按名字数进程内 `service-connect-scheduler` 线程的用例，只要同一 worker 先跑过上述启动失败用例，就会失败。结果取决于 xdist 的文件分配。
  - 产品：运行中的 daemon 每次 `service.*` 首次请求时，只要 `_grant_source()` 抛错，就漏一个空闲线程。修复前的红测试实测：同一 app 连续 3 次失败的 `service.list` 留下 3 个线程。如果是在启动阶段抛错，daemon 启动失败、进程退出，线程不会累积。
- 规避（修复前）：无。重跑不能消除，因为同一提交上分片分配不变。
- 原决定：0.5.5.5 发版前修（协调者 2026-12-09 改判：这是真实的产品泄漏，修法很小，而且它让 dev gate 一直红）。先红后绿：
  - 产品：`_build_service_manager` 先取 grant source，再启动 `_ServiceScheduler`。启动之后可能失败的调用都在负责关停的 try 之内，所以构造失败不留线程。
  - 红测试（在 `8096ec97f7` 上先红）：启动失败用例与新增的 `test_failed_first_service_call_leaves_no_scheduler_thread` 都断言，本用例新建的 `service-connect-scheduler` 线程数为 0。
  - 测试：并发首调用例不再扫描整个进程，只看本用例 manager 自己的 scheduler 线程（`created[0]._scheduler._thread`）。这一写法由 #485 的 `673c2e9f4b` 先合入 dev，本修复合并 dev 时采用它。
  - 验证：只套用修复后的 `services.py`、保留原测试，最小复现（先跑漏线程用例、再跑 lifecycle）从 3/3 红变为 3/3 绿。68 个相关文件的逐用例线程探针显示，没有任何用例再漏线程。
- 负责人：core-fixes 线（2026-12-09 登记并修复）。

## KP-342 成员确认用例偶发 `record.process` 仍为 `ProcessOwner`：等待退出的循环次数不够

- 决定：已修复（v0.5.5.6，#503）
- 核实依据：#503（`e8689258c8e7`）已修改 `tests/daemon/harnesses/actors/observation/test_preflight_member_confirmation.py:345-350`，将原 50 次无间隔空转改为 5 s 期限加 5 ms sleep 循环等待直至 `record.process is None` 且 `_running(runtime)` 为假，消除负载下的断言竞态（`1031afaff6`）。

- 现象：dev `321c554df5` 的 push gate（run 48218061520，作业 pytest (1)，gw1）中，`tests/daemon/harnesses/actors/observation/test_preflight_member_confirmation.py::test_confirming_a_member_whose_exit_was_handled_is_answered_at_once[managed]` 第 342 行 `assert record.process is None` 失败，值仍是 `ProcessOwner`。
- 原因（测试竞态，不是产品顺序问题）：
  - 用例把假进程置为已退出后，最多做 50 次 `runtime.reconcile()`，中间不 sleep，看到 `status()` 不再 running 就停。循环结束后不检查是否真的看到了退出，直接断言 `record.process is None`。
  - 退出要经 I/O worker 上的 facts poll 落定，再由 actor 的 reconcile 回合清掉 `record.process`。负载重时，50 次空转跑完了，poll 还没落定。
  - 探针实测（1000 次，加负载，23 次失败）：在循环结束、取 `record` 那一刻记录状态。有 24 次 `record.process` 尚未清空：23 次就是失败的那些；另有 1 次在探针读取之后、断言之前清掉，用例通过。这 24 次 `status()` 都仍为 running，owner 的 `running` 也都仍为 True，即退出还没被观察到。「status 已不 running、但 `record.process` 还没清」这个窗口一次也没出现。
  - 同文件 `40c6970322` 已把另一个用例（`test_preflight_does_not_confirm_a_member_that_is_not_running`）改成带期限的等待，这个用例没改。
  - 产品侧：preflight 只在看到成员仍在运行时才请求确认，所以退出处理与确认应答的先后不影响 `agent.start` 的判定。相关产品提交是 `ba687ece34`（KP-281），本次不改产品。
- 复现（`321c554df5` / `1a1410cb2b`，umask 0022，32 个 CPU 占满进程 + `-n 16`，每个参数重复 500 次）：
  - 原用例：每 1000 次分别失败 18、21、23、11 次，managed 与 port 两种组合都有；不加负载时 400 次全过。
- 影响：只影响该用例。
- 规避（修复前）：重跑失败的作业。
- 原决定：0.5.5.5 发版前修，只改测试（协调者 2026-12-09）：
  - 改为带 5 s 期限的循环：每轮 reconcile 后 sleep 5 ms，直到 `record.process is None` 且 `status()` 不再 running。之后两者都断言。
  - 验证：同样负载下修复后 3 轮共 3000 次全部通过；同一会话中套回 dev 原文件作对照，1000 次失败 11 次。
- 负责人：core-fixes 线（2026-12-09 登记并修复）。

## KP-360 Tailcat closecheck 子测试 `TestPublicServerCloseRelayRestart/restored-no-rogue` 偶发 `stopped relay still listening`

- 决定：不修，待观察（非 org 离开改动引入：两点测试二进制逐字节相同，复现率都是 1/10；原因未证明）；核实 2026-12-14
- 核实依据：登记为不修待观察。`sidecar/mobe-tailcat/internal/closecheck/server_test.go:90,193,223` 自 `1319595cdd` 起未作修改，子测试 `TestPublicServerCloseRelayRestart/restored-no-rogue` 偶发 `stopped relay still listening` 的根因仍未证实。

- 现象：`sidecar/mobe-tailcat/internal/closecheck` 的 `TestPublicServerCloseRelayRestart` 偶发失败，失败都在子测试 `restored-no-rogue`：`server_test.go:223: stopped relay still listening`，子进程 `exit status 1`，随后打印 `server_test.go:141: server UDP socket rebinds: 0 at reader startup, 0 at test end`。没有 panic，也没有协程栈。失败的那一轮耗时约 26.2 s，通过的轮约 32 s。
- 复现率（2026-12-08；离线 go1.27.4，`env -i`、`GOTOOLCHAIN=local`、`GOPROXY=off`、`GOFLAGS=-mod=readonly`；命令 `go test -count=10 -timeout 60m -run '^TestPublicServerCloseRelayRestart$' -v ./internal/closecheck/`）：
  - 提交 `feat: send an ephemeral org departure notice` 的树上：10 轮 1 失败（第 1 轮）。
  - 该改动栈的基线 `a6afe76925` 上：10 轮 1 失败（第 6 轮），同一子测试、同一行。
- 不是 org 离开改动引入：
  - 两点各用 `go test -c -trimpath -buildvcs=false` 编出 closecheck 测试二进制（同一离线工具链、同一参数），sha256 都是 `040ce39d341631db93556c54766570a794c2b891aaeb3b156e99ea0c1f3e18b3`；基线编了两次，结果相同。
  - 已知答案对照：用 `git archive` 导出基线的 sidecar 源码，不改时编出同一 sha256；把 `server_test.go:223` 的 `t.Fatal` 字符串改一个字符，得到 `8b20e774bc13a614161b0022af02e2b6c37e1b88e6a66aa4240a7eaaca8d73b6`。
  - 两点之间 closecheck 包、`go.mod`、`go.sum` 没有差异；closecheck 不依赖 sidecar 的其他内部包。
- 影响：该测试偶发红。对产品行为的影响未验证（UNKNOWN）。
- 原因：未证明。端口复用（停掉的中继端口被别的监听占用）或关闭延迟只是未验证的假设。
- 规避：单次失败时重跑该测试，并与基线的复现率对照，不直接判为回归。
- 原决定：不修，待观察（2026-12-08）。再出现时保留完整的 `-v` 输出与失败轮次。
- 负责人：org-cell 线。

## KP-380 Python 会话 host `--port 0` 可能分到 Fetch 规范的 bad port，浏览器拒连，GUI 打不开

- 决定：已修复（unreleased (dev)，#618）
- 核实依据：`7aa3cb5adc39` 随 #618（`358166ac2d50`）合入 dev。当前 `src/mobe/gui/host/__main__.py:131,184-194,474` 已通过 `FETCH_REFUSED_PORTS` 与 `_bind_listener` 在 `--port 0` 命中 Fetch bad port 时保留旧监听并重绑（上限 8 次，超限报 `GUI_BIND_FAILED`）。未进稳定版本标签。

- 现象：`mobe gui --port 0`（原生壳固定这样启动：`clients/native/launcher/src/child.rs` 的 `CLI_ARGS`）由 Python 会话 host 绑定端口 0。`src/mobe/gui/host/__main__.py` 的 `_listen` 直接接受内核分到的端口，不检查它是否在 Fetch 规范的 bad-port 表里。分到这类端口（≥1024 的共 19 个：1719、1720、1723、2049、3659、4045、4190、5060、5061、6000、6566、6665–6669、6679、6697、10080）时，host 正常启动并在启动记录里报这个端口，但浏览器与 Node fetch 按规范拒绝连接，GUI 打不开。
- 何时命中：只在临时端口范围包含上述端口的主机上。Linux 默认 32768–60999、macOS 默认 49152–65535，都不包含，不会命中。范围配成 1024–65535 时，若端口均匀分配，每次绑定命中约 19/64512 ≈ 0.03%。Contract Mock 同类问题（#492）报告的实测值约为每端口 0.13%：一台开发机、范围 1024–65535，`listen(0)` 3,000 次命中 4 次，95% 区间约 0.04%–0.34%。0.03% 是理论值，与该区间不矛盾。
- 依据：读代码（`_listen` 只做 bind + listen）。Contract Mock 已有同机制的实证：#492 用真实 socket 显式绑 6666，Node fetch 以 `bad port` 拒绝。Python host 的自然复现：UNKNOWN（本机范围 32768–60999 不含 bad port）。浏览器与原生壳 webview 对 host 端口的拒连：UNKNOWN（按规范推断，未实测）。
- 测试侧：`gui/tests/support/python-host.ts` 以 `serve --port 0` 启动同一个 Python host（`mobe.gui.host`），绑定走同一个 `serve` 路径，随本修复一并覆盖，没有另外的测试侧问题。
- 影响：命中时 GUI 与原生壳窗口打不开；daemon 不受影响。
- 规避：重启 GUI（换一个端口）；或显式传一个非 bad port 的 `--port`。
- 修法（决定）：host 绑定端口 0 后，若分到的端口在 bad-port 表里，保持该监听不关（避免内核再次分到同一端口）并重新绑定 0，有次数上限，超限报错；返回前关闭所有保留的监听；显式非 0 端口照用。与 #492 的 `bindAvoidingRefusedPorts`（`gui/contract-mock/serve.ts`，上限 8 次）同一做法。先红后绿：注入固定返回 bad port 的绑定。bad-port 表与 Contract Mock 的 `FETCH_REFUSED_PORTS` 保持同一来源，动手前与 GUI 重构线对齐。
- 表的来源（GUI 重构线 2026-12-09 确认）：Contract Mock 的 `FETCH_REFUSED_PORTS` 按 Fetch 规范 <https://fetch.spec.whatwg.org/#bad-port> 手抄，不是生成物。Python host 的 `FETCH_REFUSED_PORTS` 与 `REFUSED_PORT_ATTEMPTS` 是同一份表和上限的手抄副本，由测试读取 `serve.ts` 核对两处一致（`tests/shell/gui/host/relay/test_listen.py`）。
- 修复（2026-12-11，0.5.6 之后开 PR）：`src/mobe/gui/host/__main__.py` 的 `_bind_listener` 实现上述循环，`serve` 改用它。超限时抛 `RefusedPortError`（`OSError` 的子类），走原有绑定失败分支：stderr 报 `GUI_BIND_FAILED`、退出码 4，不出就绪行。错误码不变，契约不变。验证：
  - 新增 11 个测试在未修改的产品上全部失败，修复后全部通过。
  - 真实 socket 探针，第一次绑定强制落在 6666：修复前 host 退出码 0 并公布 6666（缺陷复现）；修复后公布 33483，第二次绑定时 6666 仍被占用。
  - 10 个变异（不保留监听、跳过查表、显式端口也重试、只试 1 次、多试 1 次、不释放、表缺 6697、表多一个端口、`serve` 绕过循环、吞掉错误）全部被测试杀死。
  - 读 `serve.ts` 的辅助函数先用已知答案核对：植入的增、删端口与改上限都能读出，两个一致性测试随之失败。
  - 调用方焦点集 48 个文件 1185 项通过。
- 仍未实测：Python host 在临时端口范围含 bad port 的主机上的自然复现（本机范围 32768–60999 不含）；真实浏览器与原生壳 webview 对 host 端口的拒连（按规范与 #492 的 Node fetch 实证推断）。两项都是 UNKNOWN。
- 原决定：已修复，#618 于 2026-12-11 合入 dev。
- 负责人：GUI 会话 host 边界线（boundary-gui-host）。

## KP-309 Codex 交互成员终端被杀后旧载体零间隔重复 register，成员随后卡在 TERMINAL_STILL_FINISHING

- 决定：已修复（v0.5.5.6，#518、#524）
- 核实依据：拆分三项均已合入：#518（`65a73b09df03`、`72c729436ea0`）修复 `inbox_watch` 遇 `STALE_SESSION` 走退避（上限 5 s）且代数被取代后回 `SESSION_SUPERSEDED` 使旧载体静默退出。#524 将 `src/mobe/core/app/terminals/connector/codex.py:300` 改为 `keep=False`，使新启动的 Codex 终端退出后可正常 stop 并重启，不再卡在 `TERMINAL_STILL_FINISHING`（`17ad7fddd7`、`d872504e6a`）。

- 现象：Codex 交互成员完成一轮后，第二轮在途时成员终端进程被杀。之后旧载体（`src/mobe/core/edge/adapters/harness/codex/carrier.py`）的 `inbox-watch` 以零间隔重复 register：在 dev ad04d3df4 的隔离 home E2E 中，36 s 内 37,593 行 `inbox-watch-register` 错误日志。随后 `mobe agent start` 报 `AGENT_ALREADY_RUNNING`，`mobe agent stop` 报 `HARNESS_IO_FAILED`「Cannot verify member terminal before stop」，再 start 报 `TERMINAL_STILL_FINISHING`「The previous member terminal is still live.」。
- 根因（重复 register，读码，dev 与 intg/hc-terminal-backend 两侧 `inbox_watch.py`、`core/app/terminals/connector/codex.py` 一致）：成员代数变化后 `_DaemonCarrier._verify` 回 `STALE_SESSION`；`inbox_watch.poll_done` 先进 `_terminal`，后者对 `STALE_SESSION` 置 `_registered=False`、`_register_at=0` 并返回，跳过 `_register_done` 中的退避；载体 `_poll_once` 返回 0.0，于是立即再注册。
- c 的根因已在未修改的 dev `01cbc4c00` 上复现。Codex 启动双终端时传 `keep=True`。在第二轮请求挂起时杀掉隔离成员的 TUI，hc 仍报告该终端为 `live`，先记录 `signaled`、信号 9 和空 PID，之后出现新的 PID 与进程出生标识。四次采样中 core、终端地址与 launch ID 均相同，app-server 身份也未变化。`_read_pair()` 无法用新进程证明原 TUI 存活，返回 `UNKNOWN`；stop 返回 `HARNESS_IO_FAILED`，再 start 返回 `TERMINAL_STILL_FINISHING`。
- 影响：日志与 CPU 被重复 register 占满；该成员在 daemon 内无法 stop 后重启。
- 规避：未验证。重启 daemon 能否解除卡死：UNKNOWN。
- 拆分与决定（协调者 2026-12-09）：
  - a. `inbox_watch` 中 register 被 `STALE_SESSION` 拒绝时按注册失败走退避（上限 5 s），不再清零 `_register_at`。这是跨实现契约：`contract/inbox-watch/README.md` 加规则与新 golden case，Python 与 TS 移植（`pi_inbox_watch.ts`）同改，PR 写 Contract-Impact。
  - b. 成员代数变化时 `_DaemonCarrier._verify` 回 `SESSION_SUPERSEDED`，旧载体双 lane 静默退出。
  - a、b 已在 #518 合入 dev（`17ad7fddd`）。空枚举或暂时无法读取证据时仍按 `STALE_SESSION` 重试；绑定已被取代时返回 `SESSION_SUPERSEDED`。
  - #518 合入后在 `17ad7fddd` 用真实 Codex 成员复跑：旧会话先收到 11 次 `STALE_SESSION` 注册拒绝，相邻间隔约为 0.5、1、2、4 秒，随后稳定在约 5 秒。旧 launch 改变后，同一会话的下一次注册收到 `SESSION_SUPERSEDED`；直到观测窗口结束的 14.9 秒内，没有后续 register 或 heartbeat 日志。daemon 停机清理另有一次 `turn-report-retry`，不属于 inbox-watch 注册或心跳。该基线未包含 c，仍不能 stop 后重启。
  - c. 新启动的 Codex app-server 和 TUI 均传 `keep=False`，使程序退出后可以按已有双终端清理流程结束该代成员。进程身份核对仍然生效。已用 `keep=True` 创建的终端沿用原设置。回归测试分别覆盖两种角色退出，修复前两例均失败。在 `17ad7fddd` 上应用修复后，Codex 连接器、交互恢复与终端焦点集 174 项全部通过。
  - c 的隔离实测（`88fb64e61` 加相同启动选项修复；真实 Codex 成员，本地模型应答）：第二轮请求挂起时终止 TUI，首个退出样本为 `finished` / `PROGRAM_ENDED`，app-server 此时仍为 `live`。随后私有 core 关闭，stop、重新 start 均返回 `ok:true`；重启后发送的新消息在 `member_turn_completions` 中有对应消息 ID 的 `completed` 记录。真实 app-server 退出未单独复跑。
- 依据：隔离 home E2E（dev ad04d3df4，Codex 成员脚本：一轮完成、第二轮挂起、杀终端、释放、重启）；intg/hc-terminal-backend 上同一场景 deactivate 547 ms 后 `HARNESS_IO_FAILED`。
- 负责人：hc 终端后端线（hc-terminal-backend）。

## KP-310 codex-cli 0.171 写入的 session_index.jsonl 不在 native 根允许清单，Codex 成员再次启动被拒

- 决定：已修复（v0.5.5.6，#516）
- 核实依据：#516（`18515a04820d`）已将 `session_index.jsonl` 与 `session_index.jsonl.lock` 加入 `src/mobe/core/edge/adapters/harness/codex/native_env.py:98-99` 的 `_CODEX_MUTABLE_FILES` 允许清单，codex-cli 0.171 跑完首轮后再次启动不再触发 `AGENT_HOME_ACCESS_FAILED`（`a974dbcb40`）。

- 现象：codex-cli 0.171 在成员完成第一轮后，于 Codex native 根写入 `session_index.jsonl`（每行 `id`、`thread_name`、`updated_at`）与 `session_index.jsonl.lock`。`src/mobe/core/edge/adapters/harness/codex/native_env.py` 的 `_CODEX_MUTABLE_FILES` 不含这两个名字，此后每次启动该成员都在 home 准备阶段被拒：`AGENT_HOME_ACCESS_FAILED: Codex native root contains unprojected personality item session_index.jsonl`。
- 影响：用 codex-cli 0.171 的 Codex 成员跑过一轮后无法再启动（stop 后 start、daemon 重启后恢复都走同一检查）。
- 规避：未验证。从 native 根移走这两个文件应能通过检查，只丢会话标题索引；未实测。
- 原决定：修（协调者 2026-12-09）。两个精确文件名作为运行时状态进入允许清单（与 `history.jsonl` 同类），测试用实测 0.171 一轮后的文件布局；`.bak`、`.json`、子目录同名仍拒绝。修复 PR #516，2026-12-09 合入 dev（a974dbcb4）。
- 依据：隔离 home E2E（dev ad04d3df4）中 relaunch 的实测报错与 native 根文件清单。
- 负责人：hc 终端后端线（hc-terminal-backend）。

## KP-311 成员 turn 回执按 id 形 agent URI 解析 hooks 配置路径失败，回执永不确认

- 决定：已修复（v0.5.5.6，#515）
- 核实依据：#515（`3f32ec7efe6d`）已在 `src/mobe/core/app/application/wiring/transport.py:283` 先经 `self.agents.local_actor(actor) or actor` 解析本地 agent 名再查 hooks 配置路径，id 形 agent URI 不再抛 `InvalidAgentNameError` 导致 turn 回执永不确认（`bfc0dd91b7`）。

- 现象：daemon 解析成员 turn 回执的 hooks 配置路径时，`src/mobe/core/app/application/wiring/transport.py` 把回执里的 actor 原样传给 `resolve_workspace_path`。id 形 URI（`agent:<owner>:<node>:a.<id>`，默认铸造形）被当作 agent 名校验，抛 `InvalidAgentNameError`，回执转入重试。dev ad04d3df4 的隔离 home E2E：6 分 23 秒内 63,197 行 `hooks.member_turn_retry`，348 条回执无一确认。
- 影响：成员 turn 完成事件到不了 hooks 配置的消费者；重试日志持续增长。
- 规避：无用户侧规避。
- 原决定：修（协调者 2026-12-09）。路径解析先经 `agents.local_actor` 取本地名，名字形与 URI 形落到同一 home。修复 PR #515，2026-12-09 合入 dev（bfc0dd91b）。
- 依据：读码 + 探针（URI 使 `resolve_workspace_path` 抛错，`prevalidate_home` 与 `local_actor` 可正常解析）+ 上述 E2E。
- 负责人：hc 终端后端线（hc-terminal-backend）。

## KP-410 routine 的 pac-journal 源全量快照 PAC 库，占满 routine effect 池，scheduled routine 不执行

- 决定：已修复（v0.5.5.6，#528）
- 核实依据：#528 在 `src/mobe/core/domain/pac/routine/execution/source.py:70` 改用 `active_graph_ids()`，只快照已激活且未关闭的图（`5562dba2a9`）。

- 现象：2026-12-09 线上一个新加的 scheduled routine admitted 后从未执行，后续槽位以 `cycle-busy` / `daemon-downtime` 跳过。`routine_effects` 积压 33–34 个、全部 attempts=0，队头约 90 分钟不动；两次线程栈（间隔 6 分钟）里 4 个 `*-routine-effect-*` worker 都停在 `FilePacJournal.snapshots()` → `subscription.snapshot()` → `_structure` / `_requests_and_counts`。现场记录见 #523（`records/routine-pac-journal-freeze-2026-12-09.md`）。
- 根因（读码，安装版 58a6ab9 与 dev c68372e8ec 相同）：`src/mobe/core/domain/pac/routine/execution/source.py` 的 `FilePacJournal.snapshots()` 遍历 `PacGraphStore.graph_ids()`（不过滤）并逐张 `snapshot()`；`snapshot()` 先算结构与请求折叠，再读 `closed_at`；`query_pac_journal` 随后丢弃未激活或已关闭的快照。线上 PAC 库 8085 张图中 8043 张已关闭，单图约 44 ms，单次全量约 355 s。每个 pac-journal 源 effect 都扫一遍，4 个 worker 被占满，FIFO 中排在后面的 scheduled effect 长期得不到执行。
- 影响：与 pac-journal 源共用 routine effect 池的所有 routine 可能被饿死；不是全死锁，廉价 effect 偶尔在 worker 空隙中执行。重启 daemon 只清掉在途扫描，积压按同一机制重建。
- 规避：无可靠规避；暂停 pac-journal 源的 routine 可让池恢复（未实测）。
- 原决定：修（owner 2026-12-09，进 0.5.5.5）。`PacGraphStore.active_graph_ids()` 在 SQL 中只取已激活且未关闭的图（与 tick 时钟任务同一谓词，`tick_clock_jobs` 改为复用它），`FilePacJournal.snapshots()` 只对这些图快照；`snapshot()` 公共契约不变，开放图的快照逐字节不变。不加缓存、不拆池：修后单次成本随开放图数增长（线上 42 张约 2 s），worker 占用回到秒级，FIFO 能正常推进，因此不另做池隔离。
- 依据：#523 的线上证据与独立进程计时；测试 `tests/biz/routines/actors/test_routine_pac_journal.py::test_file_pac_journal_snapshots_only_open_activated_graphs`（2 张开放图 + 1 张未激活 + 40 张已关闭：修前 `_structure` / `_requests_and_counts` 各 43 次，修后各 2 次，快照与直接 `snapshot()` 相等）。线上修后实测：UNKNOWN（发版部署后复核队列是否排空）。
- 负责人：PAC routine 源修复（#528，分支 `fix/pac-journal-snapshot-closed-graphs`）。

## KP-365 已有成员的第二台设备不能用一次性链接加入

- 2026-12-24 补充决定（#2533，#2736、#2818 已合入 dev）。已有成员的新设备登录后自动进入组织，不再需要邀请。用普通邀请链接加入、没有账号记录的席位，按已核验账号证明中的用户名认定。见[自动登记](decisions.md#d-member-device-auto-join)。组织授权设备的版本不含这两项时，下列限制仍然有效。用已发布的安装包升级后的结果尚未实测。
- 决定。核验邀请可登记新设备。已有席位须核验同一账号主体和同代席位。历史 v3 缺少账号证明或主体不符时仍拒绝，保留原席位、角色和加入时间。
- 2026-12-22 补充决定（#1773，待实现）。新编号不受同名墓碑影响。主动退出或被移除后，原账号凭所有者新发的核验邀请可以在原机重新加入，允许沿用原编号。旧号须证明原设备身份，旧邀请和旧回执不能恢复已撤销资格。原席位已删则新建，不沿用原角色。见[设备准入](decisions.md#d-org-device-admission)和[原机重新加入](decisions.md#d-org-rejoin)。下列测试记录仅对应各自版本。
- 2026-12-17 核验邀请。#1153 集成线在隔离环境验证。首次通过地址申请或核验邀请加入的成员，可在关闭公开申请时用新签发的 v4 邀请加入第二台设备。原成员、角色和加入时间保持不变，链接不可重复使用。网页默认核验账号，命令行使用 `mobe org invite <org> --verify-account`。#1136 跟踪[浏览器和命令行复验](../notes/org-invite-2026-12-17/verified.md)。线上签发方、跨物理机与发布包尚未复验。
- 2026-12-17 补测。#865 在 2026-12-14 通过的 E2E-034 staging S1 使用 `org.request`。在 dev `359498bca` 上，已有成员用另一台设备提交全新的普通邀请，仍被拒绝，刷新后组织为空。首次由地址申请加入的成员可在组织开放申请后用当前地址再次申请。首次用普通 v3 邀请加入，缺少已核验账号的成员无法据此认领原席位。保留原设备和成员资格，联系组织所有者核实。由组织与 GUI 维护线跟进[两种入组方式的对照](../design/gui-org-invite-2026-12-17.md)。
- 原核实依据（2026-12-14）。修复前，`sidecar/mobe-tailcat/internal/membership/store.go:349-352` 与 `src/mobe/core/domain/cells/kinds/org/network/request/issuer.py:309-313` 对已有成员的第二台设备兑换一次性链接返回 `MEMBER_CONFLICT`，E2E-034 N1a（#633）记录 `FAIL(KP-365)`。

- 现象与影响：v3 邀请在首次兑换时绑定 authority 握手认证的派生客户端公钥。新设备自报的用户名已在目标组织的目录、ACL 或角色表中时，准入返回 `MEMBER_CONFLICT`。根组织还检查 Tailcat 成员表。子组织允许父成员使用已绑定的原设备加入。
- 修复前的规避：已有设备可继续使用。离开或移除会改变成员资格，不能用来给现有成员增加设备。
- 残留风险：传输只认证设备密钥，用户名由设备自报。一个尚未加入的 uid 可能被抢先登记；旧版同样缺少 uid 持有证明。
- 原决定与依据：0.5.5.5 的准入优先保护已有成员及其角色；发版后增加由已入组设备担保新设备的流程。负责人：org-cell 维护线（2026-12-09）。
- 后续验收（2026-12-14）。#865 已合入同账号设备准入修复。#877 合入后的 E2E-034 staging 运行 `49259043456` 在设备审批及身份提交后于 S2 报 `ORG_REGISTRY_UNAVAILABLE`。#878 补齐脱敏诊断后，运行 `49273569135`（作业 `151597788726`，过滤产物 `16743043978`）确认 S2 为 `FAIL`，原因 `server-error`，HTTP 状态 `500`。两次运行的 S1 均为 `BLOCKED`，尚未验证同账号两台设备加入根组织和子组织时保留原角色及 `addedAt`。#878 的 PR 和合入后 gate（`49272680409`、`49273437826`）均通过，架构评估 `49277281436` 通过。
- 本地根因与对照。使用 BetterAuth `dev` 提交 `2ddbbfba5f918b969ed66d52e0e41f8df609dd6b`、Wrangler 4.106.0、应用 `0001`–`0008` 的本地 D1 和合成会话，真实 mobe 客户端的 `GET /api/auth/mobe/org-registry/orgs` 返回空列表（200），合法 UUID4 的 `POST` 返回 500。`src/org-registry-store.ts:76` 中 `claimOrg` 向 `org` 插入记录时，D1 对迁移 `0008_org_registry.sql` 中 251 字符的 UUID `GLOB` 报 `LIKE or GLOB pattern too complex`。本地 D1 绑定单独复现了该错误，直接用 SQLite 执行同一合法插入成功。待运维核对 staging Worker 日志以确认同一根因。
- 原验收前提。BetterAuth PR #36 的 `0009_org_registry_uuid_check.sql` 保留小写 UUID4 和 `mobe-org:v2:` 约束，以及现有组织、成员、索引和级联删除。真实客户端在应用 `0001`–`0009` 的本地 D1 上通过 6 项检查，包括合法申领 201、地址写入 200、并发申领一条 201 和一条 409，最终仅有一条默认组织记录。迁移上线后以真实 staging S1 `PASS` 为关闭条件。
- 关闭依据（2026-12-14）。#887 合入提交 `77c7fb2b62a2530f133d4cdc67566de799345550` 的受保护 staging 运行 `49335874012`（作业 `151817424649`，脱敏产物 `16783982805`）记录 E2E-034 S1 `PASS`。同账号的第二台设备加入根组织和继承网络的子组织后，两处均保留一个账号席位和两台活跃设备，原角色和 `addedAt` 均不变。该次运行的 S2 也通过；S3–S9 为 `FAIL`，S10 为 `BLOCKED`。整体 E2E-034 验收为 `FAIL`。

## KP-366 一次性组织邀请携带服务端长期传输 PSK

- 决定：发版后改用收件箱交付，并逐项验证控制操作的传输 peer 绑定；核实 2026-12-14
- 核实依据：登记为发版后改用收件箱交付并逐项核验控制面 peer 绑定。`src/mobe/core/domain/cells/kinds/org/org_directory/invite.py:72,245,286` 仍将含长期 WireGuard PSK 的完整 `inviterAddress` 编入 v2/v3 邀请链接，服务端控制分支主动验证亦未闭环。

v2 和 v3 的 `inviterAddress`、`tailnet.authority.address` 均使用完整 Tailcat 地址，其中包含 WireGuard 预共享密钥（PSK）。PSK 随服务端设备的密钥文件生成，使用同一份设备材料的组织共享它。链接到期、兑换、移除成员或普通重启后，该 PSK 仍然有效。目前没有经验证的运维轮换流程。v2 的接收人检查发生在兑换时，收件人此前已可读取地址；v3 不限接收人，转发还会扩大能抢先兑换的设备范围。

下表为源码核对结果。假设非成员持有完整可用的地址，并以自己的设备密钥建立连接。

| 入口 | 非成员的可达范围与准入边界 |
|---|---|
| Tailcat 隧道和 membership 控制监听 | 可以建立隧道并到达控制监听。远程管理操作受方法白名单限制。 |
| 邀请兑换 | 非成员可以提交兑换。加入仍需通过邀请有效期、一次性消费、设备绑定及组织准入检查。 |
| 名单读取、成员通告、成员撤销 | 常规路径核对名单和设备身份；关闭状态另有名单同步路径，撤销还涉及回执。各控制分支的传输 peer 绑定仍待逐项主动验证。 |
| 组织准入描述和离开通知 | 服务端核对活动成员与其已绑定的传输 peer。 |
| Zenoh / OrgFS 和普通服务暴露 | 数据通道和 `allow` 服务检查活动名单；`keys` 服务再检查显式公钥。显式 `any` 服务可由非成员到达，后续访问取决于目标服务自身的鉴权。 |
| 移动设备入口 | 启用时可到达 hello 与配对入口；受保护的 RPC 另查配对授权、绑定 bearer 和隧道身份。 |
| 本机管理 IPC | 持有远端邀请不会使本机管理监听对外开放。 |

- 规避：通过私密渠道把链接交给预期加入者，避免放入公开讨论、工单或日志。发生误发时，按长期设备传输凭据泄漏处理；等待邀请到期无法撤回已经分发的 PSK。
- 原决定：0.5.5.5 按计划交付 P1。发版后改用收件箱方案，使邀请链接不再携带 PSK；在隔离环境逐个主动验证 membership 控制分支的传输 peer 绑定，覆盖拒绝、回执及关闭状态。
- 依据：v2、v3 邀请编码、sidecar 密钥加载、Tailcat 地址序列化与各入口准入逻辑的源码审查。三设备 E2E 已验证一次性兑换；控制分支的主动验证仍待完成。
- 负责人：org-cell 维护线（2026-12-09）。

## KP-367 历史登录名无法表示为组织成员身份

- 决定：本版在签发前拒绝，保留原始身份；核实 2026-12-14
- 核实依据：按当前版本设计保留拒绝行为。`src/mobe/core/app/application/netendpoints/reconciliation/seats.py:108` 与 `src/mobe/core/edge/api/request_catalog/org/membership/request_specs.py:55` 仍对含冒号或首尾空白的历史登录名返回 `ORG_REQUEST_OWNER_UNSUPPORTED`，无客户端规避路径。

身份服务签发的 `preferred_username` 是不透明字符串。部分历史账号的登录名含冒号或首尾空白，现有 `user:<owner>` 成员 URI 无法表示这些名字。此类账号使用 `org.request` 时，authority 在签发邀请和写成员记录前拒绝，申请方收到 `ORG_REQUEST_OWNER_UNSUPPORTED`。常规用户名只含字母、数字和下划线，不受影响。

同一账号重复申请仍会收到相同错误。该账号目前没有客户端规避办法，截断、去空白或替换字符可能指向另一身份。本版保留原值并明确拒绝。依据为 `canonical_user_uri` 的语法及成员预检、申请方和公开契约的回归测试。负责人为 org-cell 维护线（2026-12-09）。

## KP-368 `org.request` 获批后同步加入，可超过调用方期限

- 决定：本版保留已加入记录，再次查询返回同一结果；后台加入在 0.5.6 之后；核实 2026-12-14
- 核实依据：虽已通过 #547（`2b36943de181`，已加入记录持久化）及 #575/#602（`ca8bef5860`、`c0a85c6bfa80`，`src/mobe/core/edge/api/request_catalog/org/__init__.py:834` 将 `org.request` 声明期限提至 60 s）缓解 15 s 超时，但 `src/mobe/core/domain/cells/kinds/org/network/request/requester/__init__.py:280` 仍在调用内同步执行 `self.join(payload)`，异步后台加入与阶段汇报尚未实施。

- 现象：申请获批后，同一次 `org.request` 调用在 daemon 内依次打开回复、兑换邀请、通告并加入组织空间，然后才返回。GUI 移植四场景时的实测：authority 不重启（S2），daemon 内共 13.9 秒，其中兑换 5.5 秒、通告 5.2 秒、首个空间加入 3.0 秒；authority 重启后（S4），仅兑换一步就用了约 15.0 秒（见 KP-369）。会话 host 的请求期限固定为 15 秒，所以 S4 的调用方收到 `IPC_TIMEOUT`，S2 余量不到 2 秒。在修复前的头上，S4 两个入口各跑 10 次：普通入口 6/10、开发入口 5/10 因兑换越过 15 秒而收到 504，合计 11/20；这 20 次 daemon 实际都加入成功。这个 15 秒不是从方法声明推导的：服务端是 request_http 全局默认的 `requestTimeoutSeconds`，浏览器 transport 另有一个默认 15 秒；CLI 的同一调用用 120 秒的加入预算，所以不越线。绕开浏览器与会话 host、直接经 IPC 调用的 S4 最小复现（S2 在线加入后跑 S4），以调用为 0：+10.7 ms 读到 replied，+14.4 ms 开始兑换，+15014.6 ms 调用方收到 `IpcTimeoutError`，+15028.4 ms 兑换完成，+25789.0 ms daemon 内加入才成功结束，+25835.6 ms `org.list` 显示已加入；同一复现以 45 秒期限对照，+25733.0 ms 收到四步成功。可见兑换之后的通告与首个空间加入还要约 10.7 秒，重启场景的 daemon 总耗时约 25.8 秒。
- 影响：调用方超时后，daemon 内的加入继续执行并成功，但调用方不知道结果。本版之前，申请端在加入成功后删除续传记录，用户再次查询会新建一条信箱请求；authority 预检发现对方已是成员，返回 `MEMBER_CONFLICT`，界面显示被拒，实际却已加入。
- 规避：本版（#547）在加入成功后把续传记录改写为已加入记录，只保留 nonce、requestId、公开的加入结果和回复有效期，丢弃密封回复与邀请载荷。回复有效期内，同一本地请求再次查询会原样返回该结果，不新建请求。GUI 对结果未知不自动重试，由用户再次查询。
- 原决定：负责人 2026-12-10 裁定，本版只做上述已加入记录；改为后台加入、由 `org.request` 返回 `REQUEST_PENDING` 并带加入阶段，放到 0.5.6 之后。这一改动涉及契约与 GUI。负责人同日另裁定：调用期限改由方法声明推导，`org.join` 与 `org.request` 声明 60 秒，request_http、会话 host 与生成的浏览器客户端都从声明取期限，在 #547 之后作为独立 PR 进入 dev；按上面的 25.8 秒，60 秒有余量。
- 依据：回归测试 `tests/daemon/org/network/request_mailbox/test_requester.py` 模拟加入在调用方离开后完成：authority 对再次查询的新请求返回 `member_conflict`。修复前，再次查询得到 `MEMBER_CONFLICT`；修复后返回同一加入结果，只有一次投递、一次加入。另一用例确认回复有效期过后记录会被移除，再次查询会新建请求。
- 负责人：org-cell 维护线（2026-12-10）。

## KP-369 authority 重启后兑换邀请约 15 秒

- 决定：0.5.6 之后先分段计时证实，再决定是否在对端重启后重建 client；核实 2026-12-14
- 核实依据：登记为 0.5.6 之后先分段计时证实。`sidecar/mobe-tailcat/internal/engine/clients.go:103,324-351` 的 `dialControl` 与 `dialTCPPort` 自仓内改名起未改动，authority 重启后仍复用池中旧 client 且无分段计时或重建机制。

- 现象：在 GUI 四场景的 S4 中，authority daemon 重启并批准申请后，申请端执行 `invite-redeem` 用了约 15.0 秒。不重启时（S2）同一步只要 5.5 秒。
- 推测（读代码所得，未实测证实）：兑换经 sidecar 的 `dialControl` 复用池中通往 authority 的 Tailcat client，先 `Ping`（上限 10 秒），再经用户态网络栈 `DialTCPPort`。sidecar 的注释承认，对端重启后池中 client 仍然存活。sidecar 与 Tailcat 里都没有 15 秒常量；15.0 秒与用户态 TCP 的 SYN 重传节奏（0/1/3/7/15 秒）吻合。另一种可能是邀请中的 authority 地址已经过时：本例中 authority 在 daemon 就绪前就批准了申请，旧地址文件也还在。
- 影响：authority 重启后的首次兑换必然超过会话 host 的 15 秒期限，结果见 KP-368。
- 规避：KP-368 的已加入记录让用户再次查询时得到「已加入」。
- 原决定：负责人 2026-12-10 裁定放到 0.5.6 之后。先在 `dialControl` 里分别计时 `Ping` 与 `DialTCPPort`，并记录邀请中的 authority 地址和当时的新地址，证实原因后，再决定是否在对端重启后重建池中 client。
- 负责人：org-cell 维护线（2026-12-10）。

## KP-370 加入的 redial 等待与同一 org actor 成环，超时被折成 `DAEMON_ERROR`

- 决定：已修复（unreleased (dev)，#615）
- 核实依据：#615（`28abe7398409`、`28afab18543f`）已合入 dev：将目录发布等 org 维护移出 forwarding reconcile 拆断与 org actor 的环，`src/mobe/core/domain/cells/kinds/org/network/ipc.py:101,184` 使用具名 `JOIN_REDIAL_WAIT_SECONDS` 并为 `org.join`/`org.request` 声明两个 reconcile 错误码，`src/mobe/core/edge/api/request_catalog/registry.py:97` 在折叠未声明错误前先记 `daemon.request.error_folded`（`057dce8f6a`）。

- 现象：staging 两 daemon 的 `org.request` E2E（v0.5.5.7，`95c5c1fd6f`）有效三轮中一轮失败：第 2 次调用答 `DAEMON_ERROR`，数据面的加入却已成功。申请端 `org.join.reconcile` 的 `durationMs` 三轮实测：run-01 为 3、10038 ms；run-03 为 2、1、2 ms；run-04 为 5、1、2 ms。10038 ms 那条 `ok=true`，CLI 晚 30 ms 收到 `DAEMON_ERROR`；同一窗口内没有 `zenoh.forwarding.*`、`forwarding.*` 记录。（2026-12-11）
- 根因：`org.join` 与 `org.request` 的加入在 org cell actor 的回合内执行，connect-inviter 与 connect-members 两步同步等待 forwarding-reconcile cadence 跑完一次 reconcile，上限 10 s（借自 `membership-status` 预算）。目录发布到期时（地址摘要变了，或距上次检查已满 10 s），这次 reconcile 要经同一个 org actor 发布目录，发布命令排在加入回合之后。环只能等加入一侧的 10 s 上限到期才解开：等待抛 `FORWARDING_RECONCILE_TIMEOUT`，回合结束，发布随即跑完，reconcile 以 ok 收尾，与 10038 = 10000 + 38 吻合。只有那次 tick 恰好轮到目录发布才成环，所以是偶发的。这是 KP-213 规则（actor 回合内不得同步等待依赖本 actor 的工作）的又一个实例。
- 第二个问题：这两个码没有在 `org.join`、`org.request` 上声明。注册表把未声明码折成 `DAEMON_ERROR`，且不记原始码，调用方和日志都无法区分。
- 修复（修复中，PR 进 dev，跟 0.5.6 之后的版本）：
  - 拆环：forwarding reconcile 只做槽位绑定、端点读取与 redial，这三步都不经过 org actor。degraded 兑换重试、目录发布、离开请求处理与 service admission offer 移到独立的 org-maintenance cadence，只由维护 tick 提交，没有调用方等它。
  - 等待上限仍是 10 s，改为 org network IPC 自己的具名常量 `JOIN_REDIAL_WAIT_SECONDS`，仍受加入预算约束。不放宽上限：环的另一端是 org actor 30 s 的调用上限，放宽只会让加入稳定地卡得更久。
  - `org.join`、`org.request` 声明 `FORWARDING_RECONCILE_TIMEOUT`（data `{reason, timeoutSeconds}`）与 `FORWARDING_RECONCILE_FAILED`（data `{reason}`，只用于没有类型码的失败）；契约生成物由生成器同步。
  - 注册表折叠任何未声明的码或数据前，先记一条 warn 事件 `daemon.request.error_folded`（方法、原始码、折叠类别、cause 类型）；线上回复仍是 `DAEMON_ERROR`。
- 其余未声明码：E2E 的复现脚本列出 6 个码，它们从注册表读出、在 org network IPC 中字面抛出、经 `_translate` 保留原码，而 `org.request` 没有声明：上面两个，加 `CLIENT_KEY_DERIVATION_UNAVAILABLE`、`DEVICE_ADDRESS_UNAVAILABLE`、`INVITE_CONSUMED`、`ORG_NETWORK_ERROR`。后 4 个本次不声明，回复仍折成 `DAEMON_ERROR`，但日志能看到原始码。同一份笔记里另有一份 24 个码的清单，出自没有保留输出的临时计算，不作依据。
- 依据：`tests/daemon/application/reconcile/test_forwarding_reconcile_join_cycle.py` 用真实 org cell actor、真实 cadence 与请求账本、真实目录发布路径复现成环。在 dev `dc7ea0e0cb` 上，加入的等待到上限（测试中为 2 s）时得到 `FORWARDING_RECONCILE_TIMEOUT`；修复后毫秒级完成；把 org 侧步骤接回 forwarding reconcile，即复红。`tests/daemon/ipc/contracts/org_join/test_org_join_reconcile_errors.py` 在 dev 上 7 例全红，修复后全绿。
- 未测：staging 复测 UNKNOWN（另行安排）；超时后再次 `org.request` 能否拿到已加入结果（KP-368 的已加入记录），本次未测，UNKNOWN。
- 负责人：org-cell 维护线（2026-12-11）。

## KP-371 新成员入链瞬间，owner 以它为 supplier 拉取，得到 `no-holder-online`

- 决定：只登记观察，不修（不影响结果）；核实 2026-12-14
- 核实依据：登记为只观察不修。`src/mobe/core/edge/adapters/storage/replicated_spaces/composition/directory.py:491-495` 在新成员上线时仍立即调用 `mesh.schedule_sync_from(effect.peer)`，新成员尚未导入文档或未就绪时 `src/mobe/core/edge/adapters/storage/replicated_spaces/sync/pull.py:259` 仍抛 `no-holder-online` 并产生 `orgfs.sync.failed` 日志噪声。

- 现象：同一 staging E2E 中，三轮成功入链的每一轮，owner 侧在入链瞬间都记 4 条 `orgfs.sync.failed`（`no-holder-online`）和 1 条 held，包括 reconcile 只要 1–2 ms 的 run-03、run-04。run-01 的时序：03:21:12.298 owner 与新成员之间的 zenoh 链路刚建立，12.306 owner 就以新成员为 supplier 拉取，得到 `no-holder-online`；此时新成员自己还没从 owner 导入，它的 `orgfs.sync.completed` 在 12.73–12.75。（2026-12-11）
- 影响：不影响结果，三轮的加入、两侧目录与 OrgFS 双向往返都成立。只是日志噪声，可能被误读为同步失败。
- 判断：与 KP-370 不同源。它在 owner 侧且每轮都有，与申请端 reconcile 的耗时分布对不上。推测 owner 在新成员还没持有任何文档时就把它选作 supplier。owner 侧没有对应的 `sync.completed`，文档却已到达，走的是哪条路径：未知。
- 规避：无需规避；看到这几条时，对照新成员随后的 `orgfs.sync.completed`。
- 原决定：只登记观察，不修（2026-12-11）。
- 依据：上述 E2E 的 owner 侧时间线（run-01、run-03、run-04）。证据在测试机临时目录，未入库；关键时刻已抄在上面。
## KP-372 退出最后一个组织后，本机仍接受原 Tailnet 的对端

- 决定：已修复（unreleased (dev)，#631）
- 核实依据：#631 已在 `src/mobe/core/domain/cells/kinds/org/network/lifecycle/leave.py:211-265` 实现 `orgfs -> zenoh -> tailnet` 顺序退组（含 `tailnet-forget` 的 `left: true`）与 authority 侧 `self-leave` sweep 撤销设备。staging E2E-034 N1b/N2 已通过验证（#645 `183089cb5700`）（`1631223b89`）。

- 现象：按 `contract/org-network/README.md`，`org.leave` 不改 Tailnet（预览带 `tailnetUnchanged: true`），只丢弃本机目录与 ACL 副本并记入 `leftOrgs`。本机退出最后一个引用某 Tailnet 的组织，再重启 daemon 后：Go sidecar 的 roster 仍在，`memberReady=true`，此前已登记的对端仍获准入。authority 侧该设备仍为 `active`，目录 `rw`、ACL `ro` 席位保留。
- 影响：设备已退出组织，传输层准入却没有收回；在远端撤销之前，它仍接受原组织对端的 Tailcat 连接。
- 规避：由该 Tailnet 的 authority 远端撤销此设备。撤销后准入被拒，设备记为 `tombstone`。
- 依据：隔离 home 中的实测，顺序为：加入根组织及其子组织，先退根组织，此时重启仍正确保留子组织的准入；再退出最后一个本机子组织并重启，出现上述现象。另有一版本机清退实现（持久清退意图、启动时消费、权威指纹与代次栅栏），在同一入口复跑时得到 `rosterPresent=false`、`memberReady=false`、`registeredPeerAdmitted=false`。它与 2026-12-06 退组裁定（本机立即完成、单次 best-effort 通知、无重试或队列）冲突，重加路径也早于 2026-12-09 的 `org.request` 裁定，因此不重做；提交原保留在分支 `backup/org-d3-kp260`（该分支已于 2026-12-12 删除）。dev 上没有依赖它的调用方。
- 原决定：不修，状态待 owner 定：是否收回这一安全面，由 owner 决定。`backup/org-d3-kp260` 已于 2026-12-12 删除；KP-372 由 #631 与 E2E-034 关闭。
- 更新（2026-12-11，修复中，#631）：owner 同日裁定退出顺序为 orgfs → zenoh → tailnet，网络准入以 OrgFS 文档为准，不新增持久队列、重试或防御代码。按 `docs/design/org-network-membership-2026-12-11.md` 实现，不移植 `backup/org-d3-kp260` 的代码：
  - 本机：`org.leave` 确认后写 OrgFS leave 记录并 publish 一次，丢弃本机副本，以去掉该 Tailnet 候选的连接集合重建 Zenoh 会话，再发 `tailnet-forget` 的 `left: true` 忘记本机 Tailnet。之后本机 roster 不存在，`memberReady=false`，原已登记的对端不再获准入。子组织、或该 Tailnet 仍被本机其他组织使用时网络不变（`tailnetUnchanged: true`）。
  - authority：sweep 读到根组织已准入的 leave 记录后，以 `reason='self-leave'` 直接完成移除并撤销该设备；authority 离线时记录留在当时在线的其他成员的 OrgFS 副本中，authority 上线并同步到它之后的 sweep 补做。
  - 依据：Go `sidecar/mobe-tailcat/internal/membership/runtime_test.go` 的 `TestTailnetForgetLeft*`；daemon `tests/daemon/org/network/lifecycle/departure/test_leave_orchestration.py`、`tests/daemon/forwarding/redial/test_detach_zenoh.py`、`tests/daemon/org/network/records/test_leave_request_sweep.py`，先失败后通过。
  - 未测：真实环境双设备验收 N1/N2（退组后对端不可达、authority 端 revoked、authority 离线且另有成员在线时的补做）在 staging 执行，UNKNOWN，结果出来前本条不改为已修。关闭条件见该设计第 5 节。
  - 不属于本条关闭范围的两种残余情形另登为 KP-373、KP-374。`backup/org-d3-kp260` 已于 2026-12-12 删除；KP-372 由 #631 与 E2E-034 关闭。
- 更新（2026-12-11，已修复）：staging 验收 E2E-034 在 dev `d7bfdfb4c5` 上执行，工作流 `Staging Org Network E2E` 的运行 `48870691560` 结论为 success。上一条更新里"未测"的部分由这次执行给出结果，设计第 5 节的关闭条件满足，本条改为已修复：
  - N1b `PASS`（`elapsed=113.02s bidirectional=ok`）：两个账号的设备加入前互不可达，加入后双向可达。
  - N2 `PASS`（`elapsed=136.96s offline-leg=ok online-leg=ok`）。authority 离线、另有成员在线时退组：退出者重启后 `rosterPresent=false`、`memberReady=false`、`registeredPeerAdmitted=false`，authority 上线后在 sweep 窗口内把该设备从 `active` 改为 `revoked` 并删除 leave 记录。authority 在线时退组：已建立的连接关闭，双向探测失败，退出者重启后同样三项为 false，authority 在 sweep 窗口内撤销该设备。
  - N1a `FAIL(KP-365)`（`code=MEMBER_CONFLICT`，`exit-code=unaffected revisit=P6`）：KP-365 的已知结果，不属于本条，随 P6 复查。
  - KP-373、KP-374 保持原状。分支 `backup/org-d3-kp260` 已于 2026-12-12 删除；KP-372 由 #631 与 E2E-034 关闭。
- 负责人：org-cell 维护线（2026-12-11）。

## KP-373 退组时没有在线对端，leave 记录发不出，远端设备仍为 active

- 决定：不修，按设计接受；规避：authority 执行 `org.remove`；核实 2026-12-14
- 核实依据：按设计接受不修。`src/mobe/core/domain/cells/kinds/org/network/lifecycle/leave.py:223-265` 的 `settle_leave` 仅执行一次尽力而为的 `_write_and_publish_leave_request` 后即丢弃本机副本并断开网络、不设持久重试队列，publish 时若无对端在线，远端设备仍保持 `active`，需 authority 执行 `org.remove`。

- 现象（设计接受的情形；退组流程已随 #631 实现）：按 `docs/design/org-network-membership-2026-12-11.md` 第 3.1 节，成员退组时先写 OrgFS leave 记录，向当前已连接的对端 publish 一次，接着丢弃本机副本、断开 Zenoh、忘记本机 Tailnet。如果 publish 时没有任何对端在线，这条记录不会再从本机发出，authority 读不到它，也就不会撤销该设备。
- 影响：本机已经断网，但 authority 端该设备仍为 `active`，成员行和席位保留，直到有人手工移除。
- 规避：authority 执行 `org.remove`（CLI `mobe org remove`）移除该成员。
- 依据：2026-12-06 退组裁定：本机立即完成，不加持久队列、重试或防御代码。
- 原决定：不修，按设计接受（2026-12-11 设计评审裁定）。
- 负责人：org-cell 维护线（2026-12-11）。

## KP-374 本人退组的撤销遇 revision 冲突后，新登记的设备仍为 active

- 决定：不修，按设计接受；规避：owner 对该成员执行 `org.remove`；核实 2026-12-14
- 核实依据：按设计接受不修。`src/mobe/core/edge/services/tailnet/lifecycle/departure/journal.py:243` 与 `src/mobe/core/domain/cells/kinds/org/network/tailnet/__init__.py:422` 在本人退组撤销遇 `REVISION_CONFLICT` 后下一轮 sweep 仅撤销原目标设备，期间新登记设备仍为 `active` 并记入 `unselectedDeviceIds`（由 `tests/daemon/org/network/records/test_leave_request_sweep.py::test_self_leave_revision_conflict_advances_on_next_sweep` 钉住）。

- 现象：按 `docs/design/org-network-membership-2026-12-11.md` 第 3.2 节，authority 的 sweep 按 leave 记录撤销离开者的设备。`member-revoke` 以 `REVISION_CONFLICT` 被拒时，移除日志停在 `revision-conflict`，下一轮 sweep 刷新 revision 后继续，只撤销日志里记下的原目标。离开者在冲突之后、下一轮 sweep 之前新登记的设备（新身份、新密钥）不在原目标内：sweep 完成后原设备为 `tombstone`，新设备仍为 `active`，日志的 `revisionAudit` 把它列在 `unselectedDeviceIds`。
- 影响：成员行和 leave 记录已删除，该成员在组织里已不存在，但这台新设备在 Tailnet 里仍获准入，直到有人移除。只在撤销恰好遇到 revision 冲突、离开者又在两轮 sweep 之间登记新设备时出现。目标身份变化或设备换代（同一身份或密钥的新实例）不属于这种情形，仍以 `MEMBER_CONFLICT` 拦住。
- 规避：owner 对该成员执行 `org.remove`（CLI `mobe org remove`），移除其余设备。
- 原决定：不修，按设计接受（2026-12-11 评审裁定）。扩大撤销范围需要新的证明或防御代码，与“不新增持久队列、重试或防御代码”的规则冲突。
- 依据：`tests/daemon/org/network/records/test_leave_request_sweep.py::test_self_leave_revision_conflict_advances_on_next_sweep` 钉住这一结果：第二轮 sweep 只撤销原设备，新登记的设备保持 `active` 并出现在 `unselectedDeviceIds`。契约 `contract/org-network/README.md` 的 `org.remove` 一段写明 self-leave 只撤销仍为 active 的原目标。
- 负责人：org-cell 维护线（2026-12-11）。

## KP-375 OrgFS 汇总日志测试过早恢复广播，显式拉取导入数偶发为零

- 决定：已修复（unreleased (dev)，#790）
- 核实依据：#717 的夹具变更经 #790 进入 dev。见 `tests/daemon/orgfs/presence/test_orgfs_rebuild_catchup.py:877-885` 对广播与显式拉取顺序的控制（`9d9900c38f`）。

- 现象：#657 的 gate `48964797212`，分片 3 作业 `150602018101` 在 `tests/daemon/orgfs/presence/test_orgfs_rebuild_catchup.py::test_successful_sync_logs_one_summary_line` 原第 881 行得到 `assert 0 > 0`。失败发生在检查第二次汇总日志之前。
- 影响：该测试可能误报，随后分片内的 actor turn guard 被跳过，架构评审也随之失败。未观察到产品丢日志。测试直接构造两个 `OrgFsRuntime`，使用内存总线及固定设备归属映射。两版的测试文件、复制存储和传输适配器完全相同。
- 原因：`replicated_spaces/document/coordinator/commit.py:345–393` 将写入后的广播排队，工作线程稍后才调用 `sync.publish`。原测试在 `write_text` 返回后立即关闭 `drop_updates`。若广播随后到达并先被读端处理，显式拉取就没有待导入的更新。`replicated_spaces/sync/pull.py:134–148` 用同一计数决定日志级别和返回值。
- 依据（2026-12-12）：对 #657 `5e34e50d82` 和其 dev 基线 `6108446fac` 交替串行运行上述 pytest 节点，每次使用独立进程、临时目录和 home，启用 `MOBE_TURN_GUARD=observe`。自然运行两版各 25 次均通过，合计失败 **0/50**，无跳过，逐份核对 JUnit。另做调度对照，未改两版源码。让工作线程在丢包开关关闭后再发送，并给读端时间处理，**两版各失败 1/1**，均丢弃 0 条，显式拉取记录 1 条 `debug`、`importedCount=0`。在开关关闭前完成发送，两版各通过 1/1，均丢弃 2 条，显式拉取记录 1 条 `info`、`importedCount=1`。受控结果不计入自然失败率，CI 当次线程顺序未采集。
- 规避与修复：先用 `flush_broadcasts` 等待此前的广播完成。开启丢包后执行写入，再用同一接口等待该空间已排队的广播完成，核对确实发生丢包后再恢复投递。保留显式拉取导入数、汇总条数、级别和字段的全部断言。
- 原决定（2026-12-12）：仅修复测试夹具。#717 已合入 `intg/org-cell-next`，待合入 dev。控制工作线程在写入返回后延迟发送，修复前在集成基线 `1e99f32ccc` 失败 1/1，修复后通过 3/3，每次均丢弃 2 条、导入 1 项并记录 1 条 `info` 汇总。整个测试文件 21 项通过，无跳过。
- 负责人：org-cell 维护线（2026-12-12）。

## KP-400 Codex 载体在途投递测试未在 2 秒内开始回合

- 决定：已过时（旧载体已删除，#511）
- 核实依据：#511 删除旧载体和对应的等待判定。#526 的延迟投影回归仍用于成员路径（`e7711f4d09`）。

- 现象与依据：dev `979f7a44bc` 的 gate run `48264205421`、pytest (1) job `148165363188` 中，`tests/daemon/harnesses/codex/test_codex_carrier_inbox_watch.py::test_inflight_delivery_never_holds_before_settlement` 第 360 行 `server.started.wait(2.0)` 返回 `False`。该提交早于 #518。日志未记录这两秒内的请求序列。
- 影响：该测试在开始检查 settlement 之前就失败；仅凭 CI 断言不能判定产品是否发出了 `message.pending.wait`。
- 规避：无已验证的用户侧规避；不以加长超时代替诊断。
- 确定性对照：原用例在未改产品上单跑通过。仅把 actor 处理已接收 `CarrierFetched` 的时刻延后至第三次 list 或第一次 wait：未改产品在第二次 list 后发出 `message.pending.wait(holdMs=2000)`，此时才放行 actor；同一行 `server.started.wait(2.0)` 失败。在此交错下，载体已将 prompt 写成 `FETCHED`，去重逻辑因此把消息当作已知；决定是否等待时却只看 actor 快照和 pump 是否空闲。该机制足以产生 CI 的症状，但 CI 当时的线程交错没有记录。
- 处理（2026-12-09）：#526 曾在旧载体上查询持久 `FETCHED` 记录以禁止误等待，同一探针通过。随后 #511 合入 dev（`e7711f4d0`），旧载体及其 hold 判定退役，现行 Codex 成员载体固定 `use_wait=False`。不恢复旧分支，也不保留无调用者的存储查询。
- 回归：在现行成员路径延后 actor 投影，确认 `FETCHED` 已落盘；观察轮询实际选择的动作，至少两次 list、没有 wait。放行投影后只启动一个回合。临时将 `use_wait=False` 改为 `True` 时，“没有 wait”断言失败。原在途结算用例的 2 秒启动时限保持不变。
- 负责人：hc 终端后端线。

## KP-420 E2E-004 A8 在 gateway 重启后遭遇 `backfill-unavailable`

- 决定：已修复（v0.5.5.6，#529）
- 核实依据：#529 使历史读取权限被拒时仍能处理实时入站。原凭据运行记录中 A8 通过，本次未重跑（`bfb656e3af`）。

- 现象：GitHub Actions 凭据运行 `48270896060` 在 `c68372e8ec` 上通过 A1–A7。第二个 gateway 报 ready 并收到 A8 的原生回复，548 ms 后 adapter 报 `status=error`、`ack_error=backfill-unavailable`。A8 等不到 `harness.request.accepted`，后续断言 BLOCKED。
- 影响：只收群聊 @mention 的 App 即使已收到实时回复，也可能在重启后被可选的 history 查询挡住。此次运行未验证重启后的路由与后续场景。
- 规避：无已验证的规避方式。
- 原决定：将已识别的 history 权限拒绝归入 blocked chat，继续处理实时入站并保留历史检查点。合入后由发布协调者在获批的凭据环境重跑 E2E-004。
- 依据：无凭据用例重开同一 SQLite 状态，history 可读时通过，注入消息列表 `230027` 时复现同一个错误。修复后两个用例均走原生回复索引。最初运行的产物缺少 history 响应码，不能回溯实际触发码。
- 复验：#529 合入后，GitHub Actions 凭据运行 `48282228649` 在 dev `5d90dea4f8` 上的 A8 PASS，A9、A11 也通过。此次运行的首个红项另见 KP-421。
- 关闭证据：凭据运行 `48320979491` 在 dev `3667ece2e0` 上再次通过 A8，gateway 重启后原生回复仍路由到原 actor；E2E-004 PASS 16/16。
- 负责人：0.5.5.5 发布协调线。

## KP-421 E2E-004 A12 用归一化正文误判含取件提示的 Harness 正文

- 决定：已修复（v0.5.5.6，#537）
- 核实依据：#537 修正文件和图片正文包含取件提示时的摘要比对。A12、A13 的历史结果见下文（`18de31690d`）。

- 现象：GitHub Actions 凭据运行 `48282228649` 在 dev `5d90dea4f8` 上，A12 的同一文件事件已转发且被 Harness 接收：SDK 正文 126 字符，Harness 正文 180 字符；A12 报 `file agent-visible text differs from the normalized body`。
- 影响：验证器在原生回复检查前停止，A13/A14/A15/A16 及 A10 都未得到验收结果。无证据表明此次文件未送达。
- 规避：无已验证的规避方式；不能去掉取件提示或放宽摘要相等断言。
- 原决定：分别对归一化正文和实际 Harness 正文取摘要，文件与图片的 Harness 预期包含契约规定的取件提示；报告使用实际接收正文的摘要。不改产品。合入后由发布协调者在获批环境复验。
- 依据：54 字符差值与本次测试 adapter 的取件提示长度一致。无凭据测试用真实归一化器和 adapter 构造 Harness 正文，修复前正确的文件和图片被误拒，去掉提示反而被接受；修复后只接受正确的正文和提示，富文本行为不变。
- 负责人：0.5.5.5 发布协调线。
- 复验：#537 合入后，凭据运行 `48300671911` 在 dev `e33e1c5b73` 上的 A12 和 A13 均为 PASS。首个失败是 A16（KP-422）；A14/A15/A10 为 BLOCKED。
- 关闭证据：凭据运行 `48320979491` 在 dev `3667ece2e0` 上的文件和图片入站往返（A12/A13）再次 PASS；E2E-004 PASS 16/16。

## KP-422 E2E-004 A16 缺少配对 UID，失败证据保全尝试复制 daemon 状态

- 决定：已修复（v0.5.5.6，#538、#540）
- 核实依据：#538 修正失败证据保全及身份绑定，#540 使用配对的 UID。原凭据运行记录见下文（`a5b7d4799a`）。

- 现象：凭据运行 `48300671911` 的 A16 在绑定发送方 cell 时收到 `DAEMON_ERROR: cell runtime is unavailable`，同次运行报告 `failure-state preserve failed: Error`。
- 影响：未到达原生附件发送，A14/A15/A10 随后 BLOCKED。整树保全可能只复制一部分文件，还可能带出测试凭据或 daemon 私有状态；此次上传产物通过证据扫描，未上传该状态目录。
- 根因：运行器只固定了 `MOBE_OWNER`，未配对 `MOBE_USER_ID`，也可能继承调用方 UID。缺 UID 时产品按设计不装配 cell runtime；`DAEMON_ERROR` 是 `agent.cell.get` 已声明并直接返回的错误。保全使用 `copytree`；无凭据复现中，仍存在的 IPC socket 和悬空凭据软链接各自可引发 `shutil.Error`。原运行没有保留失败的具体路径，无法断定是哪一条。
- 规避：修复前不要借用主机 UID 补齐测试身份，不要手工归档整个测试目录；仅收集经扫描的 gateway 日志和证据。
- 原决定：为 outbound daemon 固定合成 owner/UID，初始化前登记停止回调，在移除临时目录前清理；失败时只保全允许的 gateway 证据文件，不跟随软链接，不改产品。
- 依据：无凭据、真实 daemon 的 `agent cell show` 按原样报错，修复后 `show/apply` 绑定成功；注入 setup 失败仍保留原异常并移除 socket。证据保全测试确认所有允许的日志保留且状态和凭据不被复制。
- 复验：#538 合入后的凭据运行 `48310629291` 通过 A1–A9 和 A11–A13，并成功保全证据。A16 越过 cell 绑定，在 `message send --file` 被拒：`TARGET_UNRESOLVED` / `a user recipient requires a stable uid`。A14/A15/A10 仍 BLOCKED。
- 追记：运行器从 agent 地址提取 owner 名拼出 `user:e2e`。无凭据的真实 CLI 复现原拒绝；只换成 `user:u.<sub>` 仍因 `no trusted user binding` 被拒。运行器现用合成账号的持久 home 绑定（没有登录凭据，也不继承 owner/UID 覆盖）启动 daemon，以同一 UID 为收件人。不改产品准入规则。
- 关闭证据：含 #538/#540 的 dev `3667ece2e0d3fda65c96528c73f19bb8b97ea489` 上，凭据运行 `48320979491` 的 E2E-004 PASS 16/16。A16 原生文件上传和逐字节下载、A14 合并转发、A15 不支持类型、A10 证据脱敏均 PASS；工作流的证据扫描与脱敏产物上传均成功。失败路径的证据保全仍以 `48310629291` 为实测依据。
- 状态：已修复并通过真实环境验收。
- 负责人：0.5.5.5 发布协调线。

## KP-402 `HarnessRuntimeActor.close_runtime` 在 `terminalized=False` 时仍永久关闭 `_persistence`，导致未提交回执卡死且重试关闭失败

- 决定：已修复（v0.5.5.6，#533）
- 核实依据：`fec6524a238d` 随 #533（`cebd9156a1fa`）合入 dev。当前 `src/mobe/core/runtime/harness/actor/behaviors/lifecycle.py` 在 `_close_lifecycle_in_actor` 返回 `"pending"` 时提前返回 `False`、不再永久关闭 `_persistence`，并由 `tests/daemon/lifecycle/failed/test_close_keeps_persistence.py` 覆盖。首个稳定版本 `v0.5.5.6`。

- 现象：排查 KP-401 相关关闭路径时，确定性探针复现两类边界失效（基线 `c68372e8ec`）：
  - **B1（期限在 actor 回合 1 调用 `_persistence.submit()` 前到期）**：`close_runtime(0.2) -> False`（`entered_term=True`），返回后立即观测 `_persistence._effects.snapshot()` 为 `EffectLaneSnapshot(outstanding=0, rejected=0, completion_retries=0, closed=True)`。放行回合 1 后：`seen=[]`，`desired.receipts=1`，`read_harness` 仍为 `running=True`（`version=14`），`LifecycleMutationFailed=0`，`HarnessLifecycleTerminalized=0`，并产生 `PortCommandRejected(code='HARNESS_PERSISTENCE_OVERLOADED', detail='Harness persistence admission is closed')`。随后放行挂起 I/O 并重试 `close_runtime(0.5) -> False`（耗时 `0.5002s`），`desired.receipts` 仍为 `1`。
  - **B2（存在 ≥2 条未完成回执，期限在第 1 条持久化期间到期）**：`before close: receipts=2`；`close_runtime(0.2) -> False`（`first_committed=True`）。放行第 1 条后：第 1 条已入队得以结算（`seen=['direct-remove-1:forward:0']`，`read_harness(1)=None`），但第 2 条在 `_terminalize_next` 提交时同样报 `PortCommandRejected(code='HARNESS_PERSISTENCE_OVERLOADED', detail='Harness persistence admission is closed')`，`desired.receipts=1`，`read_harness(2)` 仍为 `running=True`（`version=30`）；放行 I/O 后重试 `close_runtime(0.5) -> False`（耗时 `0.5001s`），`desired.receipts` 仍为 `1`。
- 影响：只要单次 `close_runtime(timeout)` 在所有未完成 harness lifecycle 回执完成提交前超时，同一运行实例内该 `HarnessRuntimeActor` 的 `_persistence` 永久不可用——尚未提交的回执无法结算，投影与持久化状态滞留，且之后无论重调多少次 `close_runtime` 都会持续超时返回 `False`（`HarnessPortClient.stop` 与 `HarnessRuntimeFacade.stop` 的 `drain_complete` 持续为 `False`）。
- 根因：`src/mobe/core/runtime/harness/actor/behaviors/lifecycle.py` 的 `close_runtime` 在 `terminalized = self._close_lifecycle_in_actor(deadline)` 返回 `False` 后，未提前返回，继续无条件调用 `self._persistence.close(max(0.0, deadline - time.monotonic()))`，把 `_persistence` 的 `EffectLane._closed` 永久置 `True`。之后在途的 `_terminalize_incomplete_lifecycle` / `_terminalize_next` 或后续 `close_runtime` 重试向 `_persistence` 提交持久化操作时全部被拒。
- 修法：`_close_lifecycle_in_actor` 区分三种结果——`"settled"`（已完成或无 handle）、`"pending"`（命令已被接受但在期限内未结算，或持续 `OVERLOADED` 到期限）与 `"closed"`（actor 已停止/停止中/隔离等不再接收命令）。`close_runtime` 仅在 `"pending"` 时提前 `return False`、不关闭 `_persistence`（保留 `_persistence` / `_result_effects` / `_io` / `_cell` 供重试接续，与函数内既有的 `if not drained: return False`、`if not stopped: return False` 一致）；在 `"closed"` 时照旧向下拆除 `_persistence` 与后续 lane 再返回 `False`，维持原有语义。已核对全仓调用方（`HarnessPortClient.stop`、`HarnessRuntimeFacade.stop` 及其上游 `DaemonApplication._close_harnesses_before_agent_domains`、`ManagedHarnessRuntime.stop`）对返回 `False` 的处理保持兼容。回归测试位于 `tests/daemon/lifecycle/failed/test_close_keeps_persistence.py`（B1、B2 两条先红后绿，另有一条验证 actor 已不能接收时仍拆除 `_persistence` 的守卫用例）。
- 规避：修复前，`close_runtime` 使用足够长的期限，或重启 daemon。
- restore 核实结论（代码审计 + 未修基线探针实证）：
  - **`restore` 路径本身不接手结算未完成回执**：`DesiredStateStore.incomplete_harness_lifecycle_receipts()`（`src/mobe/core/runtime/agent/desired_state/store.py:600`）仅在 `src/mobe/core/app/state_persistence/ports.py:244-245` 作为 `DesiredQuery` 暴露，全仓 `src/mobe/` 无生产调用方。`HarnessRuntimeActor.__init__`（`src/mobe/core/runtime/harness/actor/actor.py:210-214`）仅读取 `incomplete_harness_lifecycle_resources()` 初始化 `_lifecycle_effect_resources`，`_on_restore`（`src/mobe/core/runtime/harness/actor/behaviors/lifecycle.py:506-516`）命中时只将该目标记为 `deferred` 跳过（`_settle_deferred_restore_target`），不启动也不结算回执。未修 B1 留下 `('direct-remove:forward:0', False)` 后，独立新建 `HarnessRuntimeActor` 执行 `restore((spec,))` 实测返回 `HarnessRestoreProjection(attempted=1, restored=0, failed=0, deferred=1)`，未启动进程且回执仍停留在 `completed=False`。
  - **完整 daemon 重启的清理发生在 restore 之前**：`DaemonApplication._start_runtime` 在构造 harness actor 与 lifecycle manager 之前执行 `_expire_previous_generation_lifecycle_state()`（`src/mobe/core/app/application/wiring/transport.py:294` → `src/mobe/core/app/application/startup.py:571-628`）。对于带 saga journal 的未完成删除回执（`LifecycleOperation.remove`），`backfill_domain_attested_effects` 将对应 `lifecycle_effects` 回填为 `completed`，`expire_interrupted_lifecycle_receipts()` 跳过 rollback 并删除回执（探针中前代退出时该 saga 已落盘为 `compensated`/`PORT_CLOSING`，重启清扫后保持 `harnesses=[]`、`receipts=()`；前代仍处于 `running` 未落终态时经 B1 退出再重启的完整 saga 补偿行为本轮未单独实测，记为 `UNKNOWN`）。重启时孤儿删除回执的处理另见 KP-403。
- 原决定：修（发版前，2026-12-09）。
- 依据：探针 B1/B2 加两条红→绿回归测试（及一条验证 actor 拒收时继续拆除 `_persistence` 的测试）。
- 负责人：发版线（release-0555）。
- 状态：已修复。

## KP-403 无 saga journal 的孤儿删除回执在 daemon 重启时被回滚，已删除的 harness 重新出现

- 决定：暂不修（2026-12-09，发版后与 U0c 设计对齐；设计意图 UNKNOWN）；核实 2026-12-14
- 核实依据：`src/mobe/core/app/application/startup.py:614-616` 启动时调用 `src/mobe/core/runtime/agent/desired_state/store.py:751-796` 的 `expire_interrupted_lifecycle_receipts`，对无 saga journal 记录的未完成 harness 删除回执（`completed=False` 且 `_journal_effect_completed` 为假）仍调 `rollback_harness_lifecycle`（`store.py:615-673`），在 `resource.active` 为假时将 `HarnessLaunchSpec` 写回 `state.harnesses` 并置 `active=True`。是否符合 U0c 设计仍未裁定。

- 现象：当 `desired_state` 中残留没有对应 saga journal 记录（`lifecycle_operations` / `lifecycle_effects` 中无对应项）的未完成 harness 删除回执（`domain="harness"`, `completed=False`）时，下次 daemon 启动执行 `_expire_previous_generation_lifecycle_state()`（`src/mobe/core/app/application/wiring/transport.py:294` → `src/mobe/core/app/application/startup.py:571-611`）：`backfill_domain_attested_effects` 跳过该回执，随后 `DesiredStateStore.expire_interrupted_lifecycle_receipts()`（`src/mobe/core/runtime/agent/desired_state/store.py:751-796`）因 `_journal_effect_completed` 返回 `False` 而调用 `rollback_harness_lifecycle()`（`store.py:615-673`）。对删除回执，该函数看到 `resource.active == False` 后，从 `resource.payload` 恢复 `HarnessLaunchSpec` 并重新写回 `state.harnesses`（同时置 `resource.active = True` 并删除回执）。未修基线 `c68372e8ec` 探针实测：盘上原为 `harnesses=[], receipts=[('direct-remove:forward:0', False)]`，执行 `_expire_previous_generation_lifecycle_state()` 后变为 `harnesses=['bi3-worker'], receipts=[]`。
- 触发条件：只在进程崩溃或被强杀、且 `close` 还没完成（未完成删除回执滞留盘上）时出现；正常关闭路径由 `close_runtime` 经 `FAIL_HARNESS_REMOVAL` 结算，不触发该分支。
- 设计意图：是否符合 U0c 对中断生命周期的设计：UNKNOWN。
- 影响：上述非正常退出后，若存在无 saga journal 对应项的孤儿删除回执，重启后此前已删除的 harness 行会重新出现在 `desired_state.harnesses` 中，并参与后续启动恢复。
- 规避：避免在删除回执未结算时强杀 daemon 进程；若重启后已删除的 harness 重新出现，重新执行移除操作。
- 原决定：本次不修，发版后与 U0c 设计对齐（2026-12-09）。
- 依据：`src/mobe/core/app/application/wiring/transport.py:294`、`src/mobe/core/app/application/startup.py:571-611`、`src/mobe/core/runtime/agent/desired_state/store.py:615-673,751-796` 代码路径及基线 `c68372e8ec` 探针实证。
- 负责人：发版线（release-0555）。

## KP-423 Windows 原生壳 `home_dir()` 忽略 `USERPROFILE`/`HOME`，默认共享 home 会写进真实用户目录

- 决定：暂不修 / 待定（显式 `MOBE_HOME` 隔离仍是硬性规避；共享默认 home 不改变该风险，Windows 共享首次安装不在 macOS 本片验收范围）；核实 2026-12-14
- 核实依据：`clients/native/src-tauri/src/main.rs:121-122,193` 在非 macOS（含 Windows）分支未设 `MOBE_HOME` 时仍调用 `app.path().home_dir()` 传给 `app_environment`，Tauri 2 在 Windows 上经 `SHGetKnownFolderPath(FOLDERID_Profile)` 忽略 `USERPROFILE`/`HOME`，仅靠环境变量重定向无法隔离默认 `.mobe` 共享目录。

- 现象：在 Windows 上启动原生壳 `mobe-desktop.exe` 且未设置 `MOBE_HOME` 时，`clients/native/src-tauri/src/main.rs` 通过 `app.path().home_dir()` 解析默认 home（`<user_home>/.mobe`）。Tauri 2（`tauri-2.12.3/src/path/desktop.rs:151-154`）在 Windows 上委托 `dirs::home_dir()` 调用 Win32 `SHGetKnownFolderPath(FOLDERID_Profile)`，完全忽略进程环境中的 `USERPROFILE` 与 `HOME`，始终返回真实操作系统用户目录。隔离测试若只重定向 `USERPROFILE`/`HOME` 并启用 `--app-home`，仍会使用真实 profile 下的 `.mobe`，而不是隔离目录下期望的 home。
- 共享安装后的含义（2026-12-11）：默认 `.mobe` 现在是 app 与 CLI 有意共享的 home，不再是可随 app 独立删除的 app-home；显式非空 `MOBE_HOME` 仍是隔离覆盖。因此该缺陷的影响不是“写到另一个无害的 app 目录”，而是可能读写真实 CLI/app 共有的身份、消息、daemon 与服务状态。共享的脚本安装回执和 uv tool 环境同样不能作为测试清理对象。macOS 的首次 `/bin/sh -s` 安装与本片验收不外推为 Windows 共享首次安装已完成；Windows 平台运行时/服务与真实标准用户验收仍按各自后续线处理。
- 影响：所有依赖 `USERPROFILE`/`HOME` 重定向的 Windows 原生壳隔离测试与 `--app-home` 冒烟均无法隔离，可能直接触碰真实 Windows 用户的共享 `.mobe`，违背测试隔离红线。日常真实用户双击启动使用系统真实 `FOLDERID_Profile` 下 `.mobe` 是共享模型的预期，但这不能作为隔离手段。
- 规避：Windows 自动化测试、CI 冒烟与隔离运行必须显式设置隔离的 `MOBE_HOME`（以及需要时的 `HARNESS_STATE_DIR`），不传 `--app-home`。`scripts/build/package-windows-shell.ps1` 的 `Stage-SmokeKill` 已移除 `--app-home`，`packaging/clients/smoke_windows_bundle.py` 在 `win32` 上收到 `--app-home` 时直接返回 `BLOCKED preflight` 防止污染真实用户目录。清理只针对精确核对过的测试 home/config/log/service；不得把真实共享 home 或 CLI tool 环境随 app 删除。
- 原决定：暂不修 / 待定（2026-12-09；2026-12-11 共享默认 home 后保留该决定）。后续评估 Windows 是否优先读取显式隔离输入；在那之前不能用共享 home 的设计变化替代显式 `MOBE_HOME` 规避，也不能把 GitHub 托管 runner 结果记成 Windows 真机标准用户通过。
- 依据：`tauri-2.12.3/src/path/desktop.rs:151-154` 源码（Windows `home_dir()` 固定解析 `{FOLDERID_Profile}`）、`clients/native/src-tauri/src/main.rs` 与 `clients/native/launcher/src/home.rs` 的共享默认 home 调用路径，以及 GitHub Actions 联合试跑 run `48323493922` 的 `desktop-windows` `smoke_kill` 失败证据（artifact `16299306481` `smoke-kill.json`：`appHome: true`、`launch.url never appeared (app exit None)`、`fallbackKilled: [9528]`）。
- 负责人：原生壳线。

## KP-424 默认启动下 `/docs` 返回 200 与应用外壳，AGENTS.md 写的是一律 404

- 决定：不改产品，待对齐说明；核实 2026-12-14
- 核实依据：`src/mobe/gui/host/web/devtools.py:1-5` 明确未开开发工具时由应用外壳接管文档路径，`AGENTS.md:47-48` 仍写一律 404。保留不改产品的决定。

- 现象：不带 `--with-dev-tools` 启动 `mobe gui`（含安装态 wheel）时，`GET /docs` 返回 200，正文是应用外壳（单页回退）。`/docs-assets/*`、`dev-tools/*`、`POST /daemon/session/attach` 与 `GET /daemon/openapi.json` 都返回 404。AGENTS.md「环境与命令」一节写这些路径「一律 404」，与实现不一致。2026-12-09 在 `intg/gui-rework` 的收口 wheel smoke 中观察到（内部 wheel `0.5.5.6+ga3ff3d5`，隔离 home）；`src/mobe/gui` 与 dev `072b701a64` 无差异，属于存量行为。
- 影响：只是文档表述错误。`/docs` 只返回应用外壳，不含 schema、会话值或凭据；API 文档脚本与 openapi 都不可达。按 AGENTS.md 写探针、断言 `/docs` 为 404 的测试或脚本会误报 FAIL。
- 规避：探针以 `/docs-assets/*` 与 `/daemon/openapi.json` 为 404 判断 API 文档未提供；`/docs` 本身按应用外壳断言，与 `gui/tests/acceptance/support/browser.mjs:272-274` 一致。
- 原决定：不改产品代码（2026-12-10，t1rd）。实现符合 `src/mobe/gui/host/web/devtools.py` 文件头决策记录（2026-11-16）：不带开关时 `/docs` 交给页面源的单页回退。AGENTS.md 的表述后续单独修正。
- 依据：`src/mobe/gui/host/web/devtools.py:1-5` 决策记录；`gui/tests/acceptance/support/browser.mjs:272-274` 断言；GUI 改版线收口 wheel smoke 记录。
- 负责人：GUI 改版线（AGENTS.md 表述修正）。

## KP-425 GUI mock 来源门禁的首次落地扫描器摘要未随 `.forgejo`→`.github` 改名更新

- 决定：已修复（v0.5.5.6，#572）
- 核实依据：#572 更新 `scripts/ci/check_gui_mock_source.mjs:75` 的首次落地摘要，使其与改名后的扫描配置一致（`80dfcc2220`）。

- 现象：`scripts/ci/check_gui_mock_source.selftest.mjs:452` 断言 `FIRST_SEED_SCANNER_SHA256 === scannerDigest(BASE_CONFIG)`，在 dev `072b701a64` 上失败：常量 `447e6db2…`，按当前 `scripts/ci/gui-mock-source-scanner.json` 计算为 `1b7810eb…`。对照：`40c82afe46` PASS，`f38a014ac0`（#78）起 FAIL。#78 把扫描器配置的 `launchScanRoots` 从 `.forgejo` 改为 `.github`，但没有同步更新这个常量。
- 影响：该自测只在 `gate-gui` 运行，所以 dev 的 gate 不受影响。门禁本身只在 base 没有 ledger 的首次落地时才用这个摘要；dev 和 main 已有 ledger，平时的只减不增比较不读它。常量过期期间，首次落地路径会以 `seed-scanner-mismatch` 拒绝。
- 规避：无需规避。
- 原决定：已修（2026-12-10，t1rd）。常量更新为 `1b7810ebcf31da422d3e7f9cf6e7e0daa030747f0baf5c68e945e997a0a745ae`。复核：在当前配置上只把 `.github` 改回 `.forgejo`，算出的摘要正好是旧常量 `447e6db2…`，说明自 #78 起配置只有这一处改名，扫描范围没有缩小。
- 依据：`scripts/ci/check_gui_mock_source.mjs` 文件头决策记录（首次落地双摘要钉）；GUI 改版线 P1 复核记录。
- 负责人：GUI 改版线。

## KP-426 脚本安装被当作本地安装源，`mobe daemon upgrade` 报 `UPGRADE_LOCAL_SOURCE`

- 决定：已修复（v0.5.5.7，#595）
- 核实依据：`79dde6a7d899` 随 #595（`7254ef294f`）合入 dev，改为按 `install.json` 回执识别脚本安装并从对应轨道 `SHA256SUMS` 清单校验升级，`src/` 中已无 `UPGRADE_LOCAL_SOURCE` 错误码。首个稳定版本 `v0.5.5.7`。

- 现象：install.sh/ps1 先把平台 wheel 下载到临时目录，再 `uv tool install` 该文件，PEP 610 `direct_url.json` 记录的是 `file:///…/mobe-<版本>-….whl`。dev `2b36943de1` 的 `mobe daemon upgrade` 把所有 `file://`、路径、`git+file` 与 editable 安装一律视为本地源，在任何远端探测前以 `UPGRADE_LOCAL_SOURCE` 拒绝（`src/mobe/cli/commands/upgrade/commands.py:225-243`，该基线）。定时升级走同一入口，也失败。
- 影响：经安装脚本安装的普通用户（唯一受支持的安装方式）无法手动或定时升级，只能重跑安装脚本。
- 规避：修复前重跑 `curl -fsSL https://dl.hyprial.com/install.sh | sh`（Windows 为 install.ps1）。0.5.5.6 及更早的脚本安装运行的是旧升级代码，修复版本也要先这样重跑一次，之后才会自动升级。
- 修复：本 PR（分支 `feat/script-install-autoupgrade`，2026-12-10）。`file://` wheel 的文件名与版本与安装回执 `${XDG_CONFIG_HOME:-~/.config}/mobe/install.json` 一致时判为脚本安装，从回执记录的轨道读 `dl.hyprial.com/wheel/<轨道>/SHA256SUMS`，按安装脚本的同一规则选 wheel、校验 SHA-256 后 `uv tool install --force`，成功后原子改写回执。其余本地安装（checkout、editable、`git+file`、与回执不符的 wheel）归为开发者安装，返回提示而不报错。`UPGRADE_LOCAL_SOURCE` 错误码随之删除。
- 依据：焦点测试 `tests/shell/updates/general/channel/`（安装类型、清单解析与 install.sh/ps1 规则一致性、下载决定、回执）与 `tests/shell/upgrades/test_upgrade_isolation_guards.py`。2026-12-10 隔离 HOME 实测：公网 nightly `0.5.5.6+g940c665` 重跑脚本后，从本地 nightly 清单检测、拒绝错误摘要、手动与定时安装高版本、回执与 CLI 读回均 PASS。产品重启因 KP-237 的 `service-account-home-mismatch` 为 BLOCKED：定时安装后 CLI 已读到新版，但 daemon 的 PID 和版本均未变；手工 stop/start 后才读到新版 daemon，不计自动重启通过。
- 负责人：自动升级线。

## KP-427 升级后的自动重启看不到交互式 Claude 成员的进行中回合

- 决定：已知差异（0.5.6 不修；等待只覆盖 worker 回合与排队消息）；核实 2026-12-14
- 核实依据：缺口仍在：`src/mobe/cli/commands/upgrade/auto_restart.py:32-52` 的 `busy_agents` 仅依据 `openTurnStartedAtMs` 与 `pendingCount` 判忙，而 `src/mobe/core/app/operations/top.py:440-442` 的 `openTurnStartedAtMs` 仍只取 worker 的 `stats.open_turn_started_at_ms`，交互式成员进行中回合未计入（`auto_restart.py:7-8` 显式注明该缺口仍登记为已知问题）。

- 现象：定时升级装好新版后，`apply_pending_restart_when_idle` 读 `top` 快照，只要有成员的 `openTurnStartedAtMs` 非空或 `pendingCount` 为正整数就不重启，留到之后某次成功的定时运行再试。`top` 的 `openTurnStartedAtMs` 只来自 worker 回合统计（`src/mobe/core/app/operations/top.py` 的 `build_actor_row`）；交互式 Claude（`claude_interactive`）只用交互统计覆盖 `turnCount` 与 `lastTurnEndedAtMs`，没有进行中回合。交互式 Codex 成员是否有同样缺口未核对（UNKNOWN）。
- 影响：交互式成员的模型回合正在进行时，daemon 仍可能被重启。读码结论（未实测）：交互终端不是 daemon 的子进程（hc 或人工启动），daemon 平稳重启不会杀掉它们，但终端与 mobe 的连接会断开，需由载体重连；headless worker 在停止时被结束（`src/mobe/core/runtime/harness/actor/behaviors/delivery/__init__.py` 的 headless 停止分支），由新 daemon 的 restore 按 desired state 重启（`src/mobe/core/app/application/restore.py`）。E2E-010 保证的是消息恢复，不保证续上半途的模型回合。
- 规避：在意的交互会话进行中时关闭自动升级（`mobe config set autoUpgrade false`），之后手动 `mobe daemon upgrade apply`。
- 原决定：0.5.6 不修（2026-12-10）。后续在 `top` 为交互成员补进行中回合，或改由载体上报。
- 依据：上述读码；`tests/shell/updates/restart/test_auto_restart_when_idle.py` 覆盖 worker 回合与排队消息的等待。
- 负责人：自动升级线。

## KP-428 E2E-005、E2E-010 的 runner 仍驱动已删除的 git tag 升级路径

- 当前状态（2026-12-16）。E2E-005 使用真实 `install.sh` 和回环 `MOBE_DL_BASE`，在 Linux 上完成双 wheel 安装、摘要与回执校验、升级、重复执行、拒绝和卸载。[本地实测记录](../notes/kp-428-local-wheel-2026-12-16/README.md) 含临时包标签及复现条件。
- E2E-010 仅在旧版本启动和旧 CLI 执行切换时保留 Git。候选版和进程内升级改用回环 wheel 轨道。真实部署重启和消息连续性仍待实测。KP-237 的监督拒绝仍标 BLOCKED。

### 原始问题与发布规避

- 原决定：runner 改用本地清单与 `MOBE_DL_BASE`（2026-12-14 核实）。
- 核实依据：`contract/e2e/run-uv-install-flow.py:110,280-282`、`contract/e2e/run-inprocess-autoupdate.py:123` 与 `contract/e2e/_upgrade_continuity/installation.py:356`、`scenario.py:696` 仍驱动已删除的 git tag、`--source`/`--ref` 升级路径，尚未迁移至本地清单与 `MOBE_DL_BASE`。

- 现象：本 PR 删除了按 git tag 解析版本的升级路径与 `--tag`、`--source`、`--ref`、`lsRemoteTimeoutSeconds`、`dependencyLock`。`contract/e2e/` 下 E2E-005（安装、升级、卸载与版本解析）与 E2E-010（升级连续性，`run-upgrade-continuity.py` 与 `_upgrade_continuity/`）的 runner，以及 `run-uv-install-flow.py`、`run-inprocess-autoupdate.py`，仍以 git 源与 tag 驱动升级。
- 影响：这两个场景在新版本上不能作为升级验收；E2E-010 的升级前旧版本仍走旧路径，只有它需要的 git 源重定向保留（`tests/integration/upgrades/continuity/test_upgrade_continuity_runner.py`）。
- 规避：0.5.5.7 使用真实 install.sh、本地清单与本地构建的更高版本 wheel 验证脚本通道；0.5.6 发版时从真实 0.5.5.7 安装单独验收自动升级与 daemon 重启。
- 原决定：待修。runner 改为本地清单与 `MOBE_DL_BASE`，排期由协调者定（2026-12-10）。
- 依据：`.agents/skills/mobe-e2e/SKILL.md` 的 E2E-005、E2E-010 行已注明。
- 负责人：自动升级线。

## KP-429 没有 systemd 用户管理器或 launchd 时，定时升级装好新版但自动重启失败

- 决定：不修（2026-12-10：不新增无监管重启路径；手动停止再启动 daemon；真实 systemd 用户管理器的隔离测试通过；2026-12-11 正式版本间的真机验收待执行）；核实 2026-12-14
- 核实依据：行为仍在（按 2026-12-10 裁定不增无监管重启路径）：`src/mobe/cli/commands/upgrade/auto_restart.py:55-90` 经 `mobe daemon upgrade apply` 委托系统服务管理器重启，在无 systemd 用户管理器或 launchd 的容器/未启 systemd 的 WSL 环境下定时升级装好新 wheel 后仍报 `UPGRADE_RESTART_FAILED`，需手工 stop/start。

- 现象：候选 `5256c7b213` 在非特权 Linux 容器中实测（测试账号的 HOME 与账号记录一致，无主机目录挂载，没有 systemd 用户管理器）：经安装脚本安装本地测试 wheel `0.5.5.6+g5256c7b`，定时升级安装只提高 VERSION 的本地目标 wheel `0.5.5.7+g629ced0`（非正式发布物），目标 SHA-256 `6f99022c62d17d15e27575d918a5c04fc0f31f7125a23eb2a4067eb22b97085d` 校验通过、回执写回，CLI 读回新版本；空闲判断后独立 apply 已启动并记录了重启尝试。但 `systemctl` 不存在，apply 返回 `UPGRADE_RESTART_FAILED`，约两分钟后 daemon 仍为 PID 130、旧版本。
- 影响：容器与未启用 systemd 的 WSL 等没有服务管理器的环境里，自动升级只完成安装，运行中的 daemon 不会切到新版本。修正后，安装完成但尚未切换的定时 run 记录 `wheelInstalled: true, upgraded: false`；status 的 `restartRequired: true` 表示仍需重启。是否切换以 daemon 的 PID 与版本为准。未启用 systemd 的 WSL 未实测，按同一前提（没有 `systemctl`）推断。
- 规避：手动停止再启动 daemon（`mobe daemon stop`，然后 `mobe daemon start`）。实测只验证过这一做法：执行后 daemon 为 PID 1179、新版本；该手工恢复不计作自动重启成功。`UPGRADE_RESTART_FAILED` 的错误信息与 `mobe daemon upgrade status` 提示的是 `mobe daemon restart`（`src/mobe/cli/commands/upgrade/commands.py`、`src/mobe/cli/commands/upgrade/autoupdate.py`），这是文档提示；无 `systemctl` 的早期候选上单独运行 `mobe daemon restart` 同样被拒；最终候选上证明可用的是分开执行 stop/start。
- 原决定：不修（2026-12-10，协调者裁定）。不新增无监管重启路径，不改 supervisor 的保护规则，与 KP-237 的决定一致。
- 依据：PR #595 正文“真实自动重启验收”一节（候选 `5256c7b213`）的实测记录。KP-237：隔离 `HOME` 下 supervisor 以 `service-account-home-mismatch` 拒绝重启，同一 PR 的隔离 HOME 运行也停在这一步（daemon PID 250408 仍为旧版，手工 stop/start 后 PID 256422 才运行新版）。非特权容器因 cgroup 只读而不能验证真实 systemd。另在一次性容器内用 systemd 作 PID 1，普通账号启用 linger，真实用户管理器接管 `mobe.service`。同样两份测试 wheel 在 09:12:06 UTC 触发定时升级；无手工重启，09:12:10 daemon 和 unit MainPID 均从 205 切到 691，新 epoch、同一服务 cgroup，daemon 自报目标版本，重启计数为 0。切换 PASS。此时 pending 文件仍在，不能算清理 PASS。修复后另用隔离 home 和源码 daemon 验证：预置对应升级的 pending 与 lastRun，新 daemon 启动版本匹配时 pending 消失、status 返回 `restartRequired:false`，lastRun 的 `after` 与实际 PID/epoch/版本一致；观察 30 秒未二次重启。目标版本不符时保留 pending 原字节，不确认无关摘要的 lastRun。该检查验证启动结算，不是第二次 systemd 端到端测试。2026-12-11 正式版本间的真机验收尚未执行。
- 负责人：自动升级线。

## KP-406 跨进程持锁用例偶发超出 5.0 秒时间预算（加密密钥恢复）

- 决定：已修复（测试，unreleased (dev)）
- 复发。#971 的 gate `49653007048`，pytest (2) 作业 `152930647625` 的断言区间为 5.360 秒，JUnit `16932144224` 记录用例耗时 5.368 秒。同一提交的第二次运行通过（作业 `152944716738`，JUnit `16936625486`，4.878 秒）。CI 未记录各阶段耗时。
- 隔离复现。在 `973ec3680e` 的 Linux 对照中，启动到确认持锁耗时 3.136 秒，恢复 0.202 秒，释放与回收 0.225 秒。仅在 `spawn` 子进程启动时注入 5.1 秒延迟，三段分别为 8.248、0.202、0.233 秒，原断言失败。计时范围确实包含启动和清理，历史 CI 的分段耗时仍为 UNKNOWN。
- 修复。等子进程确认持锁后开始计时，在 `ServingRecovery.run()` 返回后、通知子进程释放锁前停止计时。保留 `0.2 <= elapsed < 5.0`、恢复结果为 `initialized`、初始化记录为 `completed` 和未写密钥的断言，沿用原有子进程就绪与退出时限。

- 现象：`tests/daemon/onboarding/application/device_encryption/test_serving_encryption_key.py::test_a_lock_held_by_another_process_skips_the_encryption_key_after_a_bounded_wait` 断言 `0.2 <= time.monotonic() - started < 5.0` 失败，已出现三次：dev push gate run `48444922701` 第 1 次尝试的 pytest (2)（job `148807704213`，`af65fbff1c`，该次合入 #542 只改 `gui/` 与 `tests/support/gui_home`，不涉及 `src/mobe`）区间 5.163 秒；PR gate run `48313594318` 的 pytest (1)（job `148336941131`，PR 头 `a5b7d4799a`）区间 6.394 秒，JUnit 用例时长 6.408 秒（artifact `16292066088`）；该 run 第 2 次尝试同一用例 2.728 秒通过（artifact `16293902731`）；第 1 次尝试同一分片另有 `test_assertion_failure_still_closes_owned_daemon_application` 子进程 30 秒超时；nightly-full run `48578475898` 第 1 次尝试的 nightly-pytest (3)（job `149265346979`，0.5.5.7 发布候选 `95c5c1fd6f`，相对上一候选只改 `org_mailbox.py`，不涉及 `device_encryption`）区间 5.113 秒，该 run 第 2 次尝试通过（job `149283737793`）。
- 影响：时间预算类偶发失败让 gate 变红并阻塞 internal 前进；run `48444922701` 第 2 次尝试通过，`internal` 随之前进到 `af65fbff1c`。
- 原规避：同一 SHA 重跑失败作业。
- 原决定：不放宽 5.0 秒阈值；由测试维护者评估该用例的等待预算（2026-12-10）。已出现三次，列入 0.5.6 待办：0.5.6 发布后由测试维护者评估（2026-12-10）。
- 原依据：用例在进入 `_identity_lock_held_elsewhere` 之前取 `started`，该上下文用 spawn 方式拉起持锁子进程并等子进程报告已持锁，因此计时区间包含子进程启动与导入的时间，而被测的锁等待只有 `_KEY_LOCK_SECONDS = 0.2`。这是推断，未证实；三次失败日志中的区间数值见上。
- 负责人：测试维护者。

## KP-401 `test_close_settles_failed_removal_on_actor_not_calling_thread` 偶发投影未清除（0.2 s 期限到时回合 2 尚未更新投影）

- 决定：已修复（v0.5.5.6，#582）
- 核实依据：`1709445cd000` 随 #582（`940c665c1c6d`）合入 dev。当前 `tests/daemon/lifecycle/failed/test_lifecycle_failed_remove.py` 已改用有界 `wait_until` 等待投影清除，并新增 `test_close_settles_failed_removal_when_projection_lags_deadline` 回归。首个稳定版本 `v0.5.5.6`。

- 现象：dev `979f7a44bc` 的 push gate run `48264205421`（pytest(1)，job `148165363188`）中，`tests/daemon/lifecycle/failed/test_lifecycle_failed_remove.py::test_close_settles_failed_removal_on_actor_not_calling_thread` 在第 744 行 `assert rig.actor.read_harness(rig.key) is None` 失败，投影仍为 `HarnessStatusProjection`（`version=14`）；前序断言（`not close_runtime(0.2)`、`fail_harness_removal` 运行在非调用线程、`desired_state.load().harnesses` 为空）均通过。
- 影响：只影响测试，产品行为不变；偶发挡住 dev push gate。
- 根因：0.2 s 期限到时，存储已写入，但 actor 回合 2 还没更新投影。`close_runtime(0.2)` 经 `_close_lifecycle_in_actor` 投递 `TerminalizeHarnessLifecycleCommand` 后最多等 0.2 s；actor 回合 1 把 `FAIL_HARNESS_REMOVAL` 提交到 `DesiredStateIoPort` 的 `EffectLane`；`desired-state-io-0` 线程调 `fail_harness_removal` 经 `StatePersistence` 落盘后，还需 `load()` 并经 `EffectLane._deliver` 回投 `EffectCompleted` 到 actor 邮箱，由 actor 回合 2 执行 `_handle_desired_terminalize` → `_finish_failed_removal` → `_records.pop` 与 `_publish()` 才会清掉投影。期限在此区间到期时，`close_runtime(0.2)` 返回 `False`（`self._cell` 仍存活），已入队的完成事件随后仍会由回合 2 处理并将投影清为 `None`。
- 修复：只改测试。保留 `close_runtime(0.2)`（避免挂起的 `stop()` 使 `_io.close` 在每次正常执行时耗尽放大后的上限），在 `rig.launcher.release.set()` 及 `assert seen` 之前，复用共享常量 `WAIT_TIMEOUT_SECONDS` 做有界 `wait_until(lambda: rig.actor.read_harness(rig.key) is None, timeout=WAIT_TIMEOUT_SECONDS)`；新增确定性回归用例 `test_close_settles_failed_removal_when_projection_lags_deadline`（用 `threading.Event` 卡住持久写盘之后至首次读投影，改前确定性红在与 CI 相同的 `version=14` 断言，改后绿）。
- 残余窗口：期限在回合 1 提交前到期的情形（B1）由 KP-402 修复。
- 规避：修复前遇到时重跑失败作业。
- 依据：上述 gate run 日志；写盘后 `sleep(0.35)` 与 `Event` 门闩探针均复现 `version=14` 失败并在不放行挂起进程、不重调 `close_runtime` 的前提下自动清为 `None`；改前红与改后绿实测输出。
- 负责人：发布线（release-0555）。

## KP-404 `test_sync_pull_birth_is_one_created_version_with_content` 偶发 `assert 0 > 0`（owner 后台先拉走 member 记录）

- 决定：已修复（v0.5.5.6，#582）
- 核实依据：`1709445cd000` 随 #582（`940c665c1c6d`）合入 dev。当前 `tests/daemon/orgfs/mesh/replication/content/test_atomic_birth.py:149-157` 已移除易受后台拉取竞态影响的 `assert imported > 0`，改为 `_eventually` 确认内容收敛并新增 `test_sync_pull_birth_after_background_pull_is_one_created_version_with_content` 回归。首个稳定版本 `v0.5.5.6`。

- 现象：PR #535 的 CI（run `48287329971`，pytest(3)，job `148245413840`）中，`tests/daemon/orgfs/mesh/replication/content/test_atomic_birth.py::test_sync_pull_birth_is_one_created_version_with_content` 第 90 行 `assert imported > 0` 失败，实际为 `assert 0 > 0`。dev `41e677b1d5` 与 PR #535 头上本地单独串行 ×30 两份均全通过。
- 影响：只影响测试，产品行为不变；偶发挡住 CI gate。
- 根因：测试抑制了 member 的实时广播（`broadcast_records = lambda records: 0`），只走 sync pull 路径；但 owner 可能在显式 `owner._meshes[space.space_id].sync_from("node-member")` 之前通过后台路径把 member 的出生记录先拉走，导致随后的显式 `sync_from` 导入 0 条。探针已实测的触发路径：member 向 owner 发起同步请求时，owner 在 `src/mobe/core/edge/adapters/storage/replicated_spaces/sync/pull.py:411`（`orgfs.sync.requester-ahead`）发现请求方领先并调用 `schedule_sync_from(node)`（直接调度 owner `schedule_sync_from` 同样实测 `imported=0`）；读码识别的其余后台路径还包括 maintain 与 rerun（这两条未单独探针实测）。后台拉取走同一条 sync pull 路径，与终结器无关（用例在 `finally` 中显式关闭所有对象）。
- 规避：修复前遇到时重跑失败作业。
- 原决定：只改测试，发版前，2026-12-09。去掉 `assert imported > 0`，显式拉取与后台先拉走两条路径统一由一次 `_eventually(lambda: _assert_true(owner.facade.read_text(space.space_id, node_ref)[0] == BIRTH_TEXT))` 确认内容收敛（`_eventually` 仅在异常时重试），后续 `_change_sizes` 唯一 `created` 版本、`birth_version` 与后续 `modified` 断言保持不变；新增确定性回归用例 `test_sync_pull_birth_after_background_pull_is_one_created_version_with_content`（先经 `member-pull` 触发 `requester-ahead` 后台拉取并等 owner 读到内容，改前在原断言处确定性红出 `assert 0 > 0`，改后绿且保留 `imported == 0` 与全部版本断言）。
- 依据：CI run `48287329971`（job `148245413840`）；探针 `test_zz_atomic_probe.py`（无触发 `imported=1`，`member-pull` 与 `owner-background` 均稳定 `imported=0`，dev `41e677b1d5` 与 PR #535 结果相同）；本分支改前红、改后绿与重复验证实测。
- 负责人：发布线（release-0555）。

## KP-405 `test_pi_headless_worker_fetch_path_is_not_rejected[asyncio]` 偶发 `SUBMIT_OUTCOME_UNKNOWN` 及 3 个 SQLite fd

- 决定：待核实
- 核实依据：仅在 CI 出现过一次且本地双基线各 30/30 未复现，主症状 `message.send` 返回 `SUBMIT_OUTCOME_UNKNOWN` 的根因与触发条件尚未确认。测试节点仍在 `tests/daemon/harnesses/pi/headless/test_pi_headless_worker_fetch_e2e.py:104-212`，其第 139 行 `with sqlite3.connect(...)` 未显式关闭在异常回溯时会滞留 3 个 SQLite fd。缺少 `message.send` 提交与结算超时现场证据，需在复现时采集 daemon 提交/结算时间线与日志核实。

- 现象：dev `9234509d2d` 的 gate run `48303681886` attempt 1（pytest(2)，job `148302360358`）中，`test_pi_headless_worker_fetch_path_is_not_rejected[asyncio]` 在 `message.send` 收到 `SUBMIT_OUTCOME_UNKNOWN`（`commandAdmission=accepted`、`outcomeKnown=false`）；teardown 报 `agents.sqlite3`、WAL、SHM 3 个 fd。
- 影响：偶发挡住 push gate。
- 规避：遇到时重跑失败作业，并留存失败与重跑证据。
- 原决定：暂按偶发登记，暂不改产品代码；若再次出现，收集 `message.send` 提交与结算现场进一步定位。
- 依据：
  - 同一 run attempt 2 同 SHA 同用例通过，gate 绿。
  - `303c6d419e` 与 `9234509d2d` 使用同一份 native 扩展与测试代码，锁内 `-n 4`、每边 3 批×10 交错运行，各 30/30 通过，两种签名（`SUBMIT_OUTCOME_UNKNOWN` 与 3 个 SQLite fd）均未出现；#535 在两点都已包含。当前未证实回归，该样本量无法排除低概率回归。
  - 独立临时 WAL 对照证明 `sqlite3.Connection` 上下文退出不关闭连接，失败 traceback 保留连接引用时出现相同 3 个描述符（主库、WAL、SHM），显式关闭后消失；该证据不归因 `message.send` 超时本身。
- 2026-12-25 补记，同一回答在测试之外出现一次（提交 `b6a24d5069297c50a8174fce4c940b9244347e08` 的安装包；Ubuntu 24.04 虚拟机，全软件模拟，2 核）：
  - 现象：系统重启约 5 分钟后，`mobe message send` 给刚恢复的终端 Claude Agent，退出码 1，回答 `SUBMIT_OUTCOME_UNKNOWN`（`commandAdmission=accepted`、`outcomeKnown=false`）。同一次重启后，随后发给另外三个 Agent 的消息都正常确认。同一个包的另外两次重启没有出现。
  - 消息没有丢：daemon 日志有这条消息的 `send.received`；事后 `mobe message status` 为 `fetched`、`ACK_RECEIVED`。提示中的“不要重发，先查状态”是对的。
  - 日志：发送前后约 30 秒内，`daemon.reconcile_overrun` 连续出现，每轮用时 1.0 到 3.5 秒，预算 1 秒。
  - 原因（读代码加日志推断，没有单独复现）：`inbox/authority/facade.py` 提交后最多等 2 秒（`DELIVERY_CUSTODY_CALL_TIMEOUT_SECONDS`），到时再查一次持久回执，查不到就回答结果未知。机器太慢时，提交可能在 2 秒内没有完成。v0.5.6.2 是同样的 2 秒和同样的回答，不是新引入的。
  - 真机：UNKNOWN，没有量过。
  - 与上面 CI 那次的关系：回答相同；没有证据表明原因相同。这次没有检查文件描述符。
- 负责人：发版线（release-0555）。

## KP-407 转发 sidecar 控制器用例偶发启动超时（0.1 秒期限含子进程启动）

- 决定：已修复（v0.5.5.7，#547）
- 核实依据：`79efad08d0f3` 随 #547（`2b36943de181`）合入 dev。当前 `tests/daemon/forwarding/sidecar/test_forwarding_sidecar_controller.py:129-144` 已改为默认期限构造控制器待假 sidecar 就绪，再以 `patch.setattr(controller, "_timeout", 0.1)` 仅限制派生请求。首个稳定版本 `v0.5.5.7`。

- 现象：`tests/daemon/forwarding/sidecar/test_forwarding_sidecar_controller.py::test_derive_client_key_rejects_uncorrelated_v5_reply` 偶发失败，报 `ForwardingSidecarError: forwarding sidecar response timed out`，已出现两次：dev push gate run `48479222694` 第 1 次尝试的 pytest (4)（job `148922316358`，`d514801e55`），参数 `[wrong]`；#547 的 PR gate run `48478712013` 的 pytest (1)（job `148920622100`，PR 头 `54143c2eb8`），参数 `[missing]`。两次调用栈都停在构造控制器（`ForwardingSidecarController.__init__` → `_start` → `_next`），即用例第 132 行，而不是 `pytest.raises` 包住的 `derive_client_key`。
- 影响：只影响测试，产品行为不变；偶发让 gate 变红。
- 原因：用例以 `timeout=0.1` 构造控制器，这个期限同时用于启动时等待 Python 假 sidecar 子进程发出 hello（`controller.py` 的 `_start` 中 `deadline = time.monotonic() + self._timeout`）。CI 负载下子进程启动加导入超过 100 毫秒时，在构造阶段就超时，异常落在 `pytest.raises` 之外。依据为读码和两次失败的调用栈。
- 规避：同一 SHA 重跑失败作业。
- 原决定：已由 #547 修复并关闭（2026-12-10）。修复提交 `79efad08d0`（`test(forwarding): wait for sidecar readiness before timing reply matching`）改为以默认期限构造控制器，启动完成后再经 `patch.setattr(controller, "_timeout", 0.1)` 设定派生请求期限；#547 于 2026-12-10T06:16:52Z 合入 dev，合并提交 `2b36943de1`。
- 依据：上述两次作业日志的调用栈；dev `d514801e55` 上 `tests/daemon/forwarding/sidecar/test_forwarding_sidecar_controller.py:127-144` 与 `src/mobe/core/edge/services/forwarding/controller.py:400-402`；#547 头 `79efad08d0` 的测试改动。
- 负责人：P2 线（#547）。

## KP-408 OrgFS 移除成员用例在组队准备阶段偶发 no-holder-online

- 决定：已修复（unreleased (dev)，#1853，只改测试）；产品侧问题仍为 UNKNOWN；核实 2026-12-22
- 核实依据：`tests/daemon/orgfs/runtime_state/convergence/team.py:44-50` 在创建和邀请后直接加入，没有等 owner 的查询处理器就绪。KP-218 修正的是另一组夹具，原 CI 的线程时序未采集。（以上为 2026-12-14 的记录，修复见下。）

- 现象：dev push gate run `48479222694`（提交 `d514801e55`）attempt 2 的 pytest (4)（job `148934805130`，`2026-12-10T06:05:47Z`）中，`tests/daemon/orgfs/runtime_state/removal/test_removed_member_not_a_supplier.py::test_a_removed_member_observation_does_not_decide_synced` 失败，报 `OrgFsError: no-holder-online: no holder of the space is online`；该分片结果为 `1 failed, 9108 passed, 16 skipped, 1 xpassed`。同一 SHA 的 attempt 1 中该用例通过（attempt 1 同一分片仅失败 KP-407 用例）。调用栈停在用例第 72 行 `team(peers)` → `tests/daemon/orgfs/runtime_state/convergence/team.py:49` `bob.fs.join(space_id)` → `src/mobe/core/edge/adapters/storage/replicated_spaces/document/model.py:301` → `src/mobe/core/edge/adapters/storage/replicated_spaces/document/coordinator/spaces.py:258` `join` → `src/mobe/core/edge/adapters/storage/replicated_spaces/composition/lifecycle.py:467` `join` → `src/mobe/core/edge/adapters/storage/replicated_spaces/composition/lifecycle.py:364` 重新抛出等待者收到的错误，失败发生在三人组队准备阶段，尚未进入测试本体的移除成员逻辑。该失败不是等待超时：`ORGFS_LIFECYCLE_WAIT_SECONDS = 120.0`（`src/mobe/core/edge/adapters/storage/replicated_spaces/composition/lifecycle.py:44`）的超时分支未触发，日志中 `wait-timeout` 仅出现在栈打印的源码上下文中。
- 再次出现：2026-12-21，#1842（不改 OrgFS）的 run `50879235804` 第 1 次运行，pytest (3) job `157046190515`：`tests/daemon/orgfs/runtime_state/convergence/test_ahead_node.py::test_a_lost_broadcast_reaches_every_member_without_a_further_write` 失败，错误和 `team.py:49` 与上次相同；该分片 1 failed、9989 passed。
- 影响：目前只见于测试。UNKNOWN：产品中真实的 `join` 是否会遇到同一时刻。未调查；#1808 的 O2 会改这条路径。
- 原因：与 KP-218、KP-283 同类。`create_space` 和 `invite` 返回时，owner 回答加入请求所用的常驻空间同步（`_new_sync`）还在异步建立；`team` 紧接着让 bob 加入，此时没有持有者能回答。
- 机制验证（2026-12-22，macOS，dev `841f0aa314`，仓库外的 pytest 插件，只推迟空间创建者的 `_new_sync`）：推迟 1 s，`test_removed_member_not_a_supplier.py` 的 2 个用例全部失败，错误和 `team.py:49` 与 CI 相同；不推迟，2 个全部通过。对整个 `tests/daemon/orgfs` 推迟 0.5 s，有 72 个用例因此失败，涉及 21 个文件。
- 修复（#1853）：`team` 和其余先创建、邀请再立即加入的 OrgFS 测试，都在第一次 `join` 之前等 owner 的 `_mesh(space_id)` 不为 `None`（`Peer.sync`）。推迟 0.5 s 时，这 72 个用例全部通过。
- 未修：`tests/daemon/org_membership` 中有同类用例（同样推迟时 17 个失败，多数直接报 `no-holder-online`），不属于 OrgFS 测试，尚未修改。
- 规避：修复前重跑失败的作业。
- 原决定：交 OrgFS 维护者评估 `join` 的 holder 在线判定与测试组队时序；暂不改测试，也不改产品代码（2026-12-10）。
- 依据：上述 run `48479222694` attempt 2 / job `148934805130` 的 `FAILED` 汇总行与完整调用栈；上述仓库路径与行号；登记日期 2026-12-10。
- 负责人：OrgFS 维护者（release 线登记）。

## KP-409 routine 效果队列满载回放用例偶发多一条重复告警

- 决定：观察（待 routine 维护者评估）；核实 2026-12-14
- 核实依据：`src/mobe/core/domain/pac/routine/execution/service.py:677-691` 的 `_refill_effects` 分两次读取持久化状态——第 681 行先读 `pending_effects` 得 `rows`，第 682 行再读 `pending_effect_ids` 并于第 684 行从 `_effect_ids` 剔除已不在 `pending_ids` 中的项，若某告警在两次读取间完成提交会被移出 `_effect_ids` 并于第 688–691 行按旧 `rows` 再次入队。`tests/biz/routines/actors/test_routine_actor_registry.py:444-495` 仍断言恰好 21 条（原 CI 未记录并发时序）。

- 现象：#592 的 PR gate run `48488522907` attempt 1 的 pytest (1)（job `148953350637`，PR head `06035933a7`）中，只有 `tests/biz/routines/actors/test_routine_actor_registry.py::test_effect_queue_full_replays_every_durable_alarm` 失败：第 489 行 `assert len(alarm.calls) == 21` 得到 `assert 22 == 21`；该分片结果为 `1 failed, 9055 passed, 26 skipped`。断言输出中可见发往告警接收方的告警顺序为：熔断告警、`【】human-1`、`【】human-2`、`【】human-1`、……（pytest 截断了列表其余部分），日志能证明 `human-1` 出现了两次，不能排除还有其它重复。用例结构（#592 head 与 dev 上该测试文件相同）：20 个路由任务加 1 个熔断告警，期望 21 条；`mailbox_capacity=1`；第 482 行 `settled()` 以 `len(alarm.calls) >= 21` 为条件之一，第 488 行 `wait_for(settled)`，第 489 行再断言恰好 21 条。#592 只改登出撤销期限（onboarding 的 `ports.py`、`service.py` 与 `tests/daemon/onboarding/logout_revocation/` 下的测试，以及一份设计文档），不涉及 routine。
- 对照：在一台 macOS 开发机（Python 3.13）上，单用例每次用独立 pytest 进程运行（`-p no:cacheprovider`，工作树外的短 `--basetemp`），两棵树交替：`dev 4b66b90d70` 加 #592 改动（`06035933a7`）4 次全部通过；`dev 4b66b90d70`（#592 的父提交）4 次全部通过；按断言行分类，没有出现 `22 == 21`。小样本对照未复现，不构成结论，既不能判断是否偶发，也不能排除任何一侧。CI 是 Linux + Python 3.12，与对照环境不同。（2026-12-10）
- 影响：目前只见于测试；产品中满载回放是否会对同一告警投递两次，未验证。
- 原因：未查明。
- 规避：重跑失败作业（2026-12-10 已重跑）。复现时按断言行分类，不只看退出码；源码工作树若没有构建 native engine，该用例会以 `No module named 'mobe._core'` 失败并连带报 fd 泄漏，这不是 `22 == 21`，不算复现。
- 原决定：交 routine 维护者评估满载回放是否会重复投递告警；暂不改测试，也不改产品代码（2026-12-10）。
- 依据：上述 run `48488522907` attempt 1 / job `148953350637` 的 `FAILED` 行与断言输出；`tests/biz/routines/actors/test_routine_actor_registry.py` 第 482、488、489 行；登记日期 2026-12-10。
- 负责人：routine 维护者（release 线登记）。

## KP-411 OrgFS 重拨夹具的 TERM 宽限期限用例 teardown 偶发报 1 个管道 fd 泄漏

- 决定：待核实
- 核实依据：仅在 CI 出现过一次 teardown 报 1 个管道 fd 泄漏（`type=FIFO name=pipe`），测试仍在 `tests/integration/e2e/test_orgfs_redial_fixture.py:95-121`，被测 `contract/e2e/run-orgfs-forwarding-redial.py:549-571` 的 `_stop_pid` 仅调 `os.kill`/`_alive`/`sleep` 不自建管道。泄漏 fd 是否来自 `SIGALRM` 打断 `Popen.__exit__` 或前置用例未查明。缺少泄漏管道的创建栈与 `/proc/fd` 归属证据，需在复现时采集 fd 创建栈与目标端核实。

- 现象：dev push gate run `48494581621`（dev `11658150dd`）attempt 1 的 pytest (1)（job `148978841381`）中，`tests/integration/e2e/test_orgfs_redial_fixture.py::test_deadline_during_term_grace_still_kills_and_reaps_the_owned_child` 本体通过，在 teardown 由 `_fd_hygiene`（`tests/conftest.py:621`）报 `test leaked 1 file descriptor(s): fd=36 type=FIFO name=pipe`；该分片结果为 `8564 passed, 6 skipped, 4 xfailed, 1 error`。用例以 `with subprocess.Popen(..., stdout=subprocess.PIPE)` 启动忽略 SIGTERM 的子进程，用 0.15 秒的 `SIGALRM` 在 `_stop_pid` 的 TERM 宽限期内抛出 `ScenarioTimeout`，再断言子进程被 SIGKILL 回收。（2026-12-10）
- 影响：目前只见于测试；该 error 使 dev push gate 的 pytest (1) 作业失败，进而影响 internal 轨道按 dev push gate 推进。未验证产品代码是否有对应的 fd 泄漏。
- 原因：未查明。`Popen` 的 `with` 块退出时会关闭其自身的 stdout 管道；泄漏的管道是否来自 `SIGALRM` 打断 `_stop_pid` 内部的某次子进程或管道操作，尚未验证。
- 规避：重跑失败作业（2026-12-10 已重跑；第 2 次 attempt 被后续 dev push 取消，以后续 dev push gate 的结果为准）。复现时按 teardown 报告的 fd 类型分类，不只看退出码。
- 原决定：暂不改测试，也不改产品代码；交 OrgFS E2E 夹具维护者评估（2026-12-10）。
- 依据：上述 run `48494581621` attempt 1 / job `148978841381` 的 `ERROR at teardown` 段与 short test summary；`tests/integration/e2e/test_orgfs_redial_fixture.py` 第 95–121 行；登记日期 2026-12-10。
- 负责人：OrgFS E2E 夹具维护者（release 线登记）。

## KP-412 QQ 适配器请求体超时用例偶发判为 `failed-retryable`

- 决定：待核实
- 核实依据：仅在 CI 出现过一次失败且重跑通过，测试仍在 `tests/daemon/adapters/qq/test_submit.py:209-224`（`rest_timeout=0.3`、responder 挂起 3600s），`src/mobe/core/edge/adapters/platform/qq/media.py:71-78` 仍将 RETRYABLE 映射为 `failed-retryable`（`qq-pre-send-failure`）。CI 负载下是否在请求发出前即超时从而落入 RETRYABLE 尚未证实。缺少当次请求的发送阶段判定与 `reason_code` 证据，需在复现时记录写包时序与异常分类核实。

- 现象：PR #598 的 gate run `48524236922`（head `01f81b0ec1`）attempt 1 的 pytest (4)（job `149074630220`）中，`tests/daemon/adapters/qq/test_submit.py::test_post_body_timeout_is_unknown` 在第 221 行失败：`assert 'failed-retryable' == 'unknown'`；该分片结果为 `1 failed, 9771 passed, 22 skipped`。用例以 `rest_timeout=0.3` 构造环境，HTTP responder 挂起 3600 秒，期望提交结果为 `unknown` 且 `definitely_not_sent is False`。（2026-12-10）
- 影响：目前只见于测试；该失败使 PR gate 的 pytest (4) 作业失败。产品是否会把请求已发出后的超时判为可重试（进而重复发送），未验证。
- 原因：未查明。`src/mobe/core/edge/adapters/platform/qq/media.py` 的 `_failure` 把 RETRYABLE 映射为 `failed-retryable`（reason `qq-pre-send-failure`），把 UNKNOWN 映射为 `unknown`；0.3 秒期限在 CI 负载下是否在请求发出之前就已到期而被归为 RETRYABLE，尚未验证。
- 规避：重跑失败作业（2026-12-10 已重跑，attempt 2 通过）。
- 原决定：暂不改测试，也不改产品代码；若在后续任一次重跑中复现，再评估修测试（2026-12-10）。
- 依据：上述 job 的 `FAILED` 行与断言输出；`tests/daemon/adapters/qq/test_submit.py` 第 209–224 行。对照（按 JUnit 用例名核对）：同一用例在该 run 的 attempt 2（artifact `16398074234`，0.367 秒）、X `7254ef294f` 的 dev push gate run `48523575324` attempt 1（artifact `16395011124`，0.360 秒）与 Y `01f81b0ec1` 的 nightly-full run `48524258769`（artifact `nightly-pytest-shard-4`，0.353 秒）中均通过；登记日期 2026-12-10。
- 负责人：QQ adapter 维护者（release 线登记）。

## KP-413 重启保留意图用例复制状态目录时偶发 WAL 文件已不存在

- 决定：已修测试（#1834，2026-12-22）。`copytree` 继续复制其余状态文件，`lifecycle-operations.sqlite3` 改用 SQLite 备份，使副本保留已提交但尚未 checkpoint 的 WAL 数据。
- 本机验证（macOS，CPython 3.12）：让读取连接在 `copytree` 列出文件后、复制前关闭。原用例因两个旁路文件消失而抛出 `shutil.Error`，修复后在同样条件下通过。另验证备份包含尚未 checkpoint 的已提交数据，并保留其他同样以 `-wal` 结尾的文件。

- 现象：X `7254ef294f` 的 dev push gate run `48523575324` attempt 1 的 pytest (1)（job `149072339038`）中，`tests/daemon/application/actors/harness_args_lifecycle/test_restart_keeps_intent.py::test_a_daemon_killed_between_the_stop_and_the_start_restores_the_agent` 在第 143 行 `shutil.copytree(app.state_dir, home, ...)` 抛出 `shutil.Error`：复制 `lifecycle-operations.sqlite3-wal` 时 `[Errno 2] No such file or directory`；该分片结果为 `1 failed, 9427 passed, 5 skipped, 1 xpassed`。用例在 daemon 仍运行、启动被阻塞时复制状态目录，模拟 stop 与 start 之间 daemon 被杀。（2026-12-10）
- 影响：目前只见于测试；该失败使 dev push gate 的 pytest (1) 作业失败，进而影响 internal 轨道按 dev push gate 推进。未发现产品行为问题。
- 原因：与 KP-457 相同，SQLite 在最后一个连接关闭时清理 `-wal` 和 `-shm`。CI 当时是哪次后台访问持有该连接仍未知。
- 规避：重跑失败作业（2026-12-10 已重跑，attempt 2 通过）。
- 原决定：暂不改测试，也不改产品代码；若在后续任一次重跑中复现，再评估修测试（2026-12-10）。
- 依据：上述 job 的 `shutil.Error` 与 `FAILED` 行；`tests/daemon/application/actors/harness_args_lifecycle/test_restart_keeps_intent.py` 第 143 行。对照（按 JUnit 用例名核对）：同一用例在该 run 的 attempt 2（artifact `16398292587`，1.210 秒）与 Y `01f81b0ec1` 的 nightly-full run `48524258769`（artifact `nightly-pytest-shard-1`，1.719 秒）中通过，同文件另 3 个用例也通过；登记日期 2026-12-10。
- 负责人：harness 生命周期测试维护者（release 线登记）。

## KP-414 升级结果里残留退役 GUI 组件的占位文案

- 决定：已修复（#1454，2026-12-20）。原决定「暂不修」保留于下方。
- 修复：负责人在 2026-12-20 真机走查（#1454 F12）后要求修复。`_unpack_paired_gui` 与 `mobe.gui.apps` 删除，升级结果不再有 `gui` 键；`upgrade_bootstrap` 的预加载、post-install fence 的 surface（由 `scripts/verify/regenerate_post_install_surface.py` 重新生成）与相关测试同步更新。`gui` 键在 `contract/` 中没有登记，仓库内也无读取方。
- 原决定：暂不修（0.5.6 只登记；忽略该字段）；核实 2026-12-14
- 核实依据：`src/mobe/cli/commands/upgrade/commands.py:40-61` 的 `_unpack_paired_gui` 仍调用已退役的 `mobe.gui.apps.upgrade` 并将异常写入升级结果 `gui` 字段（`code: GUI_UNAVAILABLE`），`tests/shell/upgrades/test_upgrade_gui_unpack.py:40-52` 仍钉住 `"temporarily unavailable"` 占位文案。仅误导结果读取，不影响升级与内置 GUI 使用。

- 现象：脚本安装的 `mobe daemon upgrade` 装上新 wheel 后，结果里的 `gui` 字段仍是 `{"ok": false, "code": "GUI_UNAVAILABLE", "error": "mobe GUI is temporarily unavailable in this build; use the CLI for daemon, agent, and messaging."}`；0.5.5.7 发布期间的真实脚本安装升级中观察到。（2026-12-11）
- 影响：只是误导性文案。升级本身成功（`ok: true`、`upgraded: true`），GUI 随 wheel 一起安装，`mobe gui` 照常可用；读结果的人或脚本可能误以为 GUI 坏了。
- 原因：`src/mobe/cli/commands/upgrade/commands.py` 的 `_unpack_paired_gui`（第 41 行起，由 `_perform_upgrade` 在第 257 行调用）仍调用为旧配对 GUI 载荷保留的 `mobe.gui.apps.upgrade`，该函数总是抛出 `GUI_UNAVAILABLE`；旧载荷已随 `src/gui` 与 `app` 退场，wheel 内置 GUI 不需要这一步。
- 规避：忽略升级结果中的 `gui` 字段；以 `upgraded`、`restartRequired` 与 `mobe version --json` 判断升级结果。
- 原决定：0.5.6 只登记，不修（2026-12-11）。删除这一步要同时改 post-install fence 的 surface 清单与测试（`tests/shell/cli/installation/restart/post_install/`）、`tests/shell/upgrades/test_upgrade_gui_unpack.py` 与 `src/mobe/core/app/upgrade_bootstrap.py` 的预加载，并改变 `--json` 结果中已发布的 `gui` 键，不是小改动。
- 依据：上述源码；`tests/shell/upgrades/test_upgrade_gui_unpack.py` 第 40–52 行把 `GUI_UNAVAILABLE` 与 "temporarily unavailable" 固定为当前行为；登记日期 2026-12-11。
- 负责人：升级路径维护者（release 线登记）。

## KP-415 升级与重启不重写已安装的 systemd 用户 unit

- 决定：暂不修（0.5.6 只登记；规避：`mobe doctor --fix`）；核实 2026-12-14
- 核实依据：systemd unit 仅由 `src/mobe/core/app/operations/service/manager.py:467` 的 `ServiceManager.install` 写入。`src/mobe/cli/commands/common/daemon_start.py:465,492-493,534` 中 `pending_restart` 以 `autoinstall=False` 启动，已装 unit 直接由 supervisor 拉起、不重写模板，新版本对 unit 的修复对存量安装仍需手工 `mobe doctor --fix` 生效。

- 现象：脚本安装升级到新版本并重启后，已安装的 systemd 用户 unit 仍是旧版本写入的内容。新版本对 unit 模板的修复（例如 0.5.5.7 中 `StandardOutput=` / `StandardError=` 的 `append:` 路径不再加引号，#600）对已装 unit 不生效，daemon 的 stdout/stderr 日志文件仍不生成。（2026-12-11）
- 影响：unit 模板的修复只对新安装或手动重写 unit 的用户生效；已装旧 unit 的 Linux 用户需要手动处理（0.5.5.7 发布说明的 Upgrade notes 已写明）。
- 原因：unit 只由 `ServiceManager.install()`（`src/mobe/core/app/operations/service/manager.py` 第 467 行起，渲染结果与现有文件不同时才写）写入，调用方只有显式的 `mobe daemon service install`（`src/mobe/cli/commands/daemon/service.py` 第 222–224 行）和未装 unit 时的首次自动安装（`src/mobe/cli/commands/common/daemon_start.py` 第 386 行起）。已装 unit 时由 supervisor 启动，不经过安装；升级后的重启以 `autoinstall=False` 启动。
- 规避：升级后运行 `mobe doctor --fix`（或 `mobe init`）重写 unit；已在真实 systemd 用户环境实测 `mobe doctor --fix` 有效（2026-12-11）。
- 原决定：0.5.6 只登记，不修（2026-12-11）。在升级路径中重写 unit 要接入 service 安装，并处理已加载 unit 的换写与失败回退，不是小改动。
- 依据：上述源码；`src/mobe/cli/commands/common/daemon_start.py` 中 `_launch_daemon_process`（第 458 行起）的说明：已装 unit 时 supervisor 是唯一启动方、不涉及安装，`pending_restart` 传 `autoinstall=False`；0.5.5.7 发布说明的 Upgrade notes（#600）；登记日期 2026-12-11。
- 负责人：daemon service 维护者（release 线登记）。

## KP-430 残留门与 `rename.py` 的豁免规则不同步，allowlist 无法用工具重新生成

- 决定：已过时（旧产品名检查与改名执行工具已于 2026-12-24 退役，见 [d-drop-old-name-gate](decisions.md#d-drop-old-name-gate)；原记录为 2026-12-11 登记，以下现象与核实依据均为历史记录，不再描述当前树）
- 核实依据：`scripts/verify/check_mobe_merge_residuals.py:55-73` 对设备客户端标识有精确例外，生成清单的改名脚本未采用同一规则。

- 现象：`scripts/rename/rename.py allowlist` 在 dev（`e666059adf`）拒绝生成：`tests/integration/e2e/harness/diagnostics/test_e2e025_staging_login.py` 的两处 `hyprial-cli` 不在工具的保护规则内。同一 tree 上 `check_mobe_merge_residuals.py --base-ref refs/remotes/origin/dev` 是 residues=0、failures=0：门在 2026-12-05/07 之后认识精确 device client ID、GitHub 组织路径（KP-195）、公网下载 host 等豁免，`rename.py` 的保护规则没有同步。
- 影响：`mobe_rename_allowlist.json` 不能再用工具整体重新生成。删除或改名任何在 ledger 里的文件，只能手工删条目；若强行用工具重建，会丢掉门认识而工具不认识的豁免，把合法文件判红。另外，门的 only-shrinks 比较不跟随 rename：纯移动一个带旧名的文件会同时报新路径 GROWTH 和旧路径计数为 0，所以移动这类文件前必须先有裁定。
- 规避：只做纯缩减的手工删行（路径与计数必须与文件实际相符），然后用 `check_mobe_merge_residuals.py --base-ref <base>` 验证 residues=0、failures=0、无 GROWTH；不要为了通过门而新增豁免条目。
- 原决定：登记为已知不同步（2026-12-11，t1rd 裁定）。Gap 3 按裁定手工删除 7 个条目（5 个 verify 仪器、`scripts/ci/github_publish.py`、`scripts/verify/README.md`），不重生成、不改门。工具侧补齐与门一致的豁免规则另行处理；门是否跟随 100% 字节相同的 rename 也留待有需要时单独裁定，本次不为它新增机制。
- 依据：`rename.py allowlist` 的报错原文；门在 origin/dev tree 上的 residues=0 / failures=0 运行记录（2026-12-11）；KP-195；release-gaps Gap 3。
- 负责人：rename 线。

## KP-431 E2E-004 runner 文档与实测不符；E2E-011 registry 标记的边界不明

- 决定：已修复（unreleased (dev)，#640）
- 核实依据：`0d335b0839dc` 随 #640（`c81a111808`）合入 dev，已将 `docs/guides/e2e-lark-runner.md` 与 `.github/workflows/e2e-lark-credentialed.yml` 中的 E2E-004 runner 运维文档更正为自托管 Linux ARM64 与 systemd 模型，并按决定明确记录 E2E-011 整场景与 CI 自动化前缀边界。未进稳定版本标签。

- 现象：`docs/guides/e2e-lark-runner.md` 和 `.github/workflows/e2e-lark-credentialed.yml` 头注释把 E2E-004 的 runner 写成自托管 macOS，连默认标签与服务模型也按 macOS 描述；实际通过的是 Linux ARM64。另一方面，`contract/e2e/scenarios.json` 的 E2E-011 保留 `real_environment_required: true`，容易把可在 CI 中运行的自动化前缀误读成也需要真实 Lark App 与真人。
- 影响：运维者可能为 E2E-004 准备错误操作系统和服务配置；nightly 的 macOS 隔离证据也可能被错误解释为覆盖 E2E-011 的真实 App 创建与扫码验收。
- 原决定：2026-12-12 随 Gap 2 更正 E2E-004 文档为 Linux ARM64、默认 `Linux`/`ARM64` 标签和 systemd 服务模型，不改变已经跑通的工作流行为。E2E-011 的 registry 标记不改：它描述完整场景仍需要真人完成的真实环境部分；`e2e-macos-isolated.yml` 只执行 loopback accounts stub 与 pty 驱动的自动化前缀，明确停在扫码前，不把排除部分记成 PASS。
- 依据：E2E-004 的真实 runner 实测结论；`contract/e2e/11-lark-app-onboarding.md` 的真实环境与真人授权边界；Gap 2 工作流及 `docs/guides/e2e-macos-runner.md`。
- 负责人：release 线登记；E2E runner 运维者按更正后的 runbook 执行。

## KP-432 macOS 薄壳被 SIGKILL 时 bootstrap 进程组仍会残留

- 决定：已知限制（2026-12-12 真机实测；SIGKILL 不可捕获，macOS 无 pdeathsig 保证，不硬绕；只能按已核实的测试进程身份清理）；核实 2026-12-14
- 核实依据：已知平台限制仍在：`clients/native/launcher/src/platform/unix.rs:304` 仍以 `.process_group(0)` 为 bootstrap 子进程建立独立进程组，`clients/native/src-tauri/src/main.rs:32-36` 仅通过 `sigwait` 在 SIGTERM/SIGINT 时整组回收。macOS 无父进程死亡信号保证，薄壳被 SIGKILL 时独立 bootstrap 进程组仍会成为 orphan。

- 现象：安装或 init 的 bootstrap 子进程有独立进程组。SIGTERM/SIGINT 由原生壳同步接收，进入与正常退出相同的受管停止流程。#652 后续改动使壳停止 bootstrap 时立即向组发送 SIGTERM，保留其余终止与回收时限。SIGKILL 不可捕获，原生壳无法运行这条路径。2026-12-12 对同一 ad-hoc 候选的真机对照中，未冻结的安装进程在 SIGTERM 和 SIGINT 后均为整组零残留；SIGKILL 后 `/bin/sh -s` 被 reparent，它和 `uv tool install` 在 45 秒观察期后仍存活。
- 影响：强制杀死正在首装或 init 的壳不保证取消实际操作。读码推断（未实测）：原生壳持有 bootstrap 锁，子进程不继承锁描述符，壳被 SIGKILL 时锁即释放。如果此时安装器仍在运行且回执尚未写入，重新打开 app 可能启动第二个安装器，两者并行操作同一用户的共享安装。不能把 app 进程消失、窗口关闭或冻结子进程后的自动 SIGHUP 清理当作整组回收证据，也不能声称 SIGKILL 后可以安全 coexist/reopen。
- 规避：正常退出或使用 SIGTERM/SIGINT，让壳完成受管停止。测试若必须注入 SIGKILL，要事先记录 app/bootstrap 的 pid、lstart、pgid 与命令，只清理已核实属于本次测试的身份；不得 broad kill，不得把可能复用 pgid 的未知成员当作测试进程。真机 SIGKILL 结果保留为已知限制，不增加伪 pdeathsig 或其他不可靠机制。
- 原决定：登记为已知限制（2026-12-12）。SIGKILL 本身无法由进程处理，macOS 没有可与 Linux pdeathsig 等同的父子退出保证；本片不承诺该时机的零残留。
- 依据：旧基线最终候选的自然、未冻结外部信号验收及独立进程组记录；SIGTERM/SIGINT 的真实进程回归测试；同一候选 SIGKILL 的 survivor 记录与选择性清理结果。锁与重开行为的推断来自 `clients/native/launcher/src/bootstrap/` 的加锁与回执分支，以及 `clients/native/launcher/src/platform/unix.rs` 的子进程描述符继承设置。
- 负责人：原生壳线。

## KP-433 慢网络下 uv 读取依赖响应体超时，首次安装可能失败

- 决定：待修（2026-12-12；进程级 `UV_HTTP_TIMEOUT` 临时规避；DMG 改离线种子，CLI 在线安装另行处理超时和镜像）；核实 2026-12-14
- 核实依据：部分缓解但未完全关闭：macOS DMG 离线首装已随 #702（`d112452a1a`）/`36cc1883d4` 落地，daemon 升级子进程已随 #765（`5708d7bd75`）在 `src/mobe/core/app/updates/__init__.py:77,125` 设默认 `UV_HTTP_TIMEOUT=90` 并接入 `MOBE_PROXY`。但根 `install.sh` 与 `install.ps1` 仍未配置 `UV_HTTP_TIMEOUT` 或镜像策略，慢网在线 CLI 首装仍易触发 uv 响应体超时。

- 现象：2026-12-12 在 macOS ARM64 上用原版 `install.sh` 复现。stable wheel 的 SHA-256 校验和受管 Python 3.12 下载均通过，随后 uv 读取依赖包的 HTTP 响应体时超时，报告 `Request failed after 3 retries`，`install.sh` 退出 1，未写 `install.json`。同一候选 DMG 的首开也到达内嵌安装器，原生壳记录 `stage=install error=NONZERO status=1`。该日志不含子进程输出，不能确认两次失败对应同一个依赖请求。
- 影响：macOS DMG 首开与 CLI 命令行安装都执行该脚本。若 uv 下载依赖失败，安装会在写回执前停止；原生壳不会进入服务初始化或 GUI 就绪流程。
- 规避：仅在重试进程上放宽 uv 的 HTTP 读取时限，例如在命令前设置 `UV_HTTP_TIMEOUT=90`。对于 DMG，通过能传入该进程环境的启动方式设置；已有安装器总时限仍适用。该设置不会绕过依赖下载或校验，不保证在持续断网时成功。参见 [uv 环境变量说明](https://docs.astral.sh/uv/reference/environment/#uv_http_timeout)。
- 原决定：DMG 改离线种子，随包携带 uv、受管 Python 3.12、mobe 和依赖 wheel，不含 harness SDK。首次打开从本地安装，沿用 CLI 的安装回执、所选 home、服务初始化和后续联网升级路径。CLI 在线安装的超时与镜像另行处理；本次只登记问题，不实现改动。
- 依据：实际 macOS 安装器退出码和脱敏诊断；原生壳首开日志与候选产物内嵌脚本一致性验证。
- 负责人：原生壳与安装发布线。

- 状态变化（2026-12-12）：macOS arm64 离线首装已在 ad-hoc 候选包上通过非 GUI 验证。联网升级也会遇到同类 uv 响应体超时。在独立临时 HOME 中从 `0.5.6` 升级至 `0.5.6+ge829a14`，CLI 用时 260.51 秒，退出码为 1，顶层 `code` 为 `UPGRADE_FAILED`，安装回执保持不变。清单与目标 wheel 均已按预期取回，随后 uv 报错。以下为顶层 `error` 字符串（URL 已脱敏）。

  ```text
  error: Request failed after 3 retries in 83.1s
    Caused by: Failed to fetch: `[URL]`
    Caused by: error decoding response body
    Caused by: request or response body error
    Caused by: operation timed out; track=stable wheel=mobe-0.5.6+ge829a14-cp312-abi3-macosx_13_0_arm64.whl
  ```

- 复现：仅在新建的临时 HOME 中用候选包离线安装 0.5.6，准备私有的 `$HOME/.mobe`，从回执读取 `install.tool_dir` 赋给 `tool_dir`。恢复该进程的联网能力。将官方 nightly 清单和已验 SHA-256 的目标 wheel（`8f04eea89333bb091950af37dea062cade86edf2baba3bac35c6c982e8d8f6cf`）固定在仅监听回环的测试镜像下，按 `/wheel/stable/` 提供这两个文件。设 `mirror` 为该镜像的根 URL。保留 stable 回执，为 uv 使用空缓存和默认在线依赖源。执行以下命令并比较前后的回执。复现依赖网络条件。

  ```sh
  HOME="$HOME" TMPDIR="$HOME" MOBE_TRACK=stable MOBE_NETWORK_ISOLATED=1 MOBE_USAGE_DISABLE=1 \
  PATH="$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
    MOBE_DL_BASE="$mirror" NO_PROXY=127.0.0.1,localhost,::1 \
    UV_NO_CONFIG=1 UV_CACHE_DIR="$HOME/online-cache" \
    "$tool_dir/mobe/bin/python" -I -m mobe.cli daemon upgrade --no-restart --json
  ```

- 原对照与决定：同一目标 wheel 配合已核验的本地依赖目录及 uv 离线模式，升级用时 19 秒，工具根目录不变，回执更新成功。该对照未验证在线依赖源可用性。联网升级问题仍按 KP-433 跟踪。本次不改下载策略，daemon 侧下载路径接入 `MOBE_PROXY` 由 provider-proxy 的 N3 切片处理。
- 状态变化（2026-12-22）：[自动升级](../guides/upgrade-tracks.md#自动升级)采用 30 秒的缺省读取时限、900 秒的 uv 安装总时限，并对可恢复故障安排补试。离线回归覆盖下载超时与旧版保留，慢网在线首次安装仍待验证。

## KP-434 GUI 请求架构脚本在基线上已有差异，dev 门未执行

- 决定：已修复（2026-12-23，#1878）。`gate.yml` 的 `gui-unit` 已运行该检查、`check_gui_unavailable_copy.mjs` 和两者的自测。修正误判规则，删除 4 条过期账本；3 处合理用法登记为带理由的例外
- 核实依据：本次用锁文件指定的 TypeScript 5.9.3 在未改动的基线上运行 `scripts/ci/check_gui_request_architecture.mjs`，返回 1，报告 13 项违规。`.github/workflows/gate.yml:161-170` 未调用该脚本。

- 现象：2026-12-12 在干净 dev 提交 `b300a4f389dbd60326678a1f4f32addd8387d869` 运行 `node scripts/ci/check_gui_request_architecture.mjs --base-ref b300a4f389dbd60326678a1f4f32addd8387d869 --json`，退出码 1，报告 24 条 violations。完整标准输出 SHA256 为 `225fc8973381db742972e11bd3946cba0b1672769a88a403781bdc2b7835db06`。该数字包括脚本对差异的多种报告。
- 影响：该提交的 `.github/workflows/gate.yml` 和相关工作流没有运行此脚本。CI 通过不能证明浏览器存储、请求扇出等差异已清除。请求路径、单一 mock 来源和模块边界检查各自独立。
- 规避：为待审切片固定完整基线 SHA。用相同依赖分别在该 SHA 的干净工作树和候选树运行上述命令，两次传入同一 `--base-ref`。保留退出码和原始 JSON，比较 SHA256 并用 `cmp` 确认逐字节相同。不得删减输出、扩大账本、跳过其他门或把存量失败写成 PASS。差异变化须另行审查。
- 原决定（接入 CI 后不再适用）：在维护者将此脚本接入 CI 前，集成分支采用各自基线输出完全相同的临时规则。协调者确认 t2fj、t2ft、t2f3 分别在其树上沿用该规则，各线报告为 24、7、7+3 条。各树和比较参数不同，不能共用固定数量或哈希作为放行条件。
- 依据：上述 dev 基线与移动线 #664、#670、#682 的脚本实测输出一致。其他线的条数来自协调者报告。
- 负责人：GUI 与 CI 维护者，移动线登记。

## KP-436 OrgFS join 错误排序用例偶发返回 `supplier-not-online`

- 决定：已修（2026-12-22）。测试在加入前调用 `owner.sync(space_id)` 等待 owner mesh 就绪，保留 `supplier-not-member` 断言；真实触发时序仍按原记录标为推断。
- 核实依据：`tests/daemon/orgfs/runtime_state/join_crash/test_join_errors.py` 在创建和邀请后调用 `owner.sync(space_id)`，再断开 `node-z` 并加入。`_mesh` 对进行中的 `_create_mesh_sync` 等待完成后才返回，因此该调用建立了 owner mesh 的测试屏障。

- 用例：`tests/daemon/orgfs/runtime_state/join_crash/test_join_errors.py::test_a_node_gate_refusal_outranks_a_later_offline_holder`。用例要求较早的在线 `node-a` 成员资格拒绝优先于较晚的离线 `node-z`。错误码为 `not-a-member`，第 33 行预期 `reason=supplier-not-member`，CI 实际返回 `reason=supplier-not-online`。
- CI 记录：2026-12-12 #728，gate `48982614821`，提交 `6f27c45eaf37a403d5d8caf99ce164cc7b9b9ce7`。第 1 次的 shard 1 为 9,582 通过、13 跳过、1 失败。只重跑失败作业的第 2 次在同一提交上通过，shard 1 为 9,583 通过、13 跳过、0 失败。该原始 CI 运行没有延迟探针，具体触发时序仍未被原始运行直接证明。
- 原样对照：该用例与 `src/mobe/core/edge/adapters/storage/replicated_spaces/` 在 dev 基线 `cb8845ae9d625e04500624922214105cc24b6a40` 和 #728 候选提交上逐字节一致。隔离的 macOS 测试环境中，两边分别把该文件的两个用例跑了五遍，各 10 通过、0 失败。两边用四个 worker 跑 `tests/daemon/orgfs/runtime_state/`，各 121 通过、0 失败。
- 时序探针：在仓库外用 pytest 插件把 `node-a` 的 `_create_mesh_sync` 挂起至用例结束，最多等待 2 秒，并记录原有分类函数的返回值。基线和候选提交各 3/3 复现同一断言失败。六次中 `node-a` 都返回 `no-holder-online`，无 `reason`。随后 `node-z` 被分类为 `not-a-member`，带 `reason=supplier-not-online`。`_fill_joined_space` 选中排序更高的后者。
- 修复验证：在本地基线 `244ca20b25d46395ccabfd37daf7f443d0b53905` 的工作树中，同一延迟探针在加入 `owner.sync(space_id)` 前 3/3 为 RED，均得到 `supplier-not-online`；加入屏障后 3/3 为 GREEN，均得到 `supplier-not-member`。这证明测试等待了延迟的 owner mesh 创建完成，不能据此宣称已证明原始 CI 的具体调度时序。
- 结论：问题是该测试缺少 owner mesh 就绪屏障，与 KP-218 共享 owner mesh 就绪窗口，KP-216 记录的是另一个 join 重试用例。产品代码未修改。
- 原决定：随 B6d 登记，现已改为测试修复并保留原有断言。

## KP-437 首次登录测试可能先于驱动首次轮询检查记录

- 决定：待修（2026-12-13）。在 dev 和 #743 上将驱动延后 250 ms，均复现第 93 行失败；核实 2026-12-14
- 核实依据：`tests/daemon/onboarding/first_login/test_first_login_driver.py:82-98` 连续读三次状态后立即检查轮询列表，没有等待驱动首次轮询。原延迟实验见下文。

- 现象与影响。#743 的 CI 运行 `48999302765` 首次执行作业 `150711933642` 时，`tests/daemon/onboarding/first_login/test_first_login_driver.py::test_the_driver_is_the_only_poller_of_a_login_it_drives` 第 93 行 `assert identity.polls` 读到 `[]`，导致分片失败。该次自然运行的 9,213 个非跳过用例中有 1 个失败（1/9,213），另有 32 个跳过。这个比例只描述该分片，不能用来估算单个用例的失败概率。
- 对照与复现。dev `b27521e7f97ce5b67895695136d724aa7692b766` 和 #743 `831ffcbbdd44e4a93d2e908204bd81b52f0ee8a0` 的 onboarding 实现与测试相同。用隔离的 home 单跑上述用例，两边原样各通过一次。再用仓库外的 pytest 插件包裹 `FirstLogin._authorize`，在进入原方法前让驱动线程等待 250 ms，保持客户端时序不变。两边各跑一次，都在第 93 行得到同一空列表。
- 时序依据。驱动线程启动后，客户端连续三次调用 `auth.operation.get` 读取已有的待授权状态。三次读取和驱动首次调用 `PendingIdentity.poll_public` 之间没有 happens-before 保证。客户端可能先读完，此时驱动尚未写入轮询线程名。原始 CI 没有记录线程顺序，具体调度仍待确认。
- 原规避与决定。保留原断言，核对失败位置后仅重跑失败作业一次。由 `onboarding/first-login` 负责人跟进首次轮询的同步条件。本次仅登记，未改产品或测试。

## KP-438 Codex 强制清理测试第二次停止时运行时未排空

- 决定：待查（2026-12-13）。停止超时为 10 ms，本地焦点测试通过；核实 2026-12-14
- 核实依据：`tests/daemon/harnesses/codex/app_server/ownership/test_ownership.py:511-526` 仍以 `stop_timeout_seconds=0.01`（10 ms）构造 `StreamingTurnProcess`，第二次 `process.stop()`（第 526 行）进入 `src/mobe/core/runtime/harness/streaming/failure.py:88-96` 的 `_reclaim_owned_runtime` 后仅余 10 ms 排空预算，高负载下仍可抛 `turn runtime did not drain`（实际产品影响与 CI 触发细节仍待排查）。

- 现象与影响。#754 的提交 `80c1c5019c5cfd24bb09c89b0096412a250dd9e2` 在 CI 运行 `49004511236` 的作业 `150728800564` 中，`tests/daemon/harnesses/codex/app_server/ownership/test_ownership.py::test_repeated_process_stop_finishes_an_incomplete_forced_cleanup` 第 526 行第二次调用 `process.stop()` 时抛出 `RuntimeError: test app-server turn runtime did not drain`，导致分片失败。
- 依据。该用例设置 `stop_timeout_seconds=0.01`（10 ms）。`src/mobe/core/runtime/harness/streaming/failure.py:96` 在剩余时间内未能排空运行时时抛出异常。测试文件和流式运行时与 dev `55ac85e7b6cdfccb8a242f4817783d9e8f5db9db` 相同。原提交本地焦点测试通过，尚未确认 CI 的触发条件或实际产品影响。
- 后续观测（2026-12-14）。#865 的 gate 运行 `49209249222`、pytest (4) 作业 `151384811951` 中，同一用例在第 526 行第二次调用 `process.stop()` 时再次从 `src/mobe/core/runtime/harness/streaming/failure.py:96` 抛出 `RuntimeError: test app-server turn runtime did not drain`。该分片有 1 项失败、8,875 项通过、18 项跳过和 12 条告警（1,566.67 s）；#865 未改该测试或相关流式运行时。本次仍只登记复发，不作根因判断。
- 复发（2026-12-17）。#1180 合入 dev 的 `e4fd563b6c`，推送检查 `50014117689` 首轮 pytest (2) 作业 `154170834850` 中，同一测试第 526 行第二次调用 `process.stop()` 时再次报 `RuntimeError: test app-server turn runtime did not drain`。停止预算仍为 10 ms。本分片另有 KP-468，共 2 failed、10098 passed、27 skipped、2 xfailed。触发原因 UNKNOWN。
- 原规避与决定。保留停止超时和断言，出现同一错误时保留作业日志并单跑该用例核对。由 Codex turn runtime 线负责排查，本次只登记。

## KP-439 开发工具浮动球遮挡聊天页的「设备」按钮

- 决定：已修复（unreleased (dev)，#1105）。2026-12-16，GUI 开发工具维护者在 `749646384d` 修复。仅启用开发工具时，`DevToolsLayer` 在安全区内从右下角向上、向左寻找空位。没有足够空间时暂时收起，滚动或布局变化后重新定位。产品控件位置不变。
- 修复前。在 `360f8acb68` 上运行 `npm --prefix gui run test:browser`，原有 5 项中 2 项失败。新增浏览器检查复现了「设备」中心 (728, 868)、(768, 868) 和 764 × 744 私聊「发送」中心 (713, 703) 命中开发工具。
- 修复后。同一命令 8/8 通过。`gui/tests/dev-overlay-interaction.mjs` 在 375、390、760、800、900、1024、1440 px 宽的聊天首页、通讯录、设置和私聊检查可见控件的中心命中与矩形相交，另测 390 × 584 安全区。用原有 `j2=m04` 输入复核，760 × 900 和 800 × 900 的「设备」按钮各有 9/9 个采样点命中自身。
- 私聊 #919。在 764 × 744 的无头 Chrome 中，Contract Mock 下点击「发送」中心发出一次 `message.send`，输入框清空，仍可打开开发工具。另用隔离 daemon 新建私聊，`mobe gui dev` 和 `mobe gui --with-dev-tools` 两个入口各验证一次，均只发出一次请求，历史中各有一条匹配回执 ID 的消息。未在原报告的 Windows 环境复测。
- 测试限制。Contract Mock 的成功样例把已有消息和新发送回执的 ID 都设为 `message-1`，发送后出现两条 React 重复键诊断。关闭开发工具也可复现。此次保留契约样例，模拟场景只核对点击、请求次数和输入框，消息历史用隔离 daemon 核对。

原始记录（2026-12-13，2026-12-14 静态复核）

在 `gui/` 运行 `npm run test:browser`。干净 dev `3a004ee91edd14510ab0d4634b1eb7778f56220e` 和标题间距修复 `ef8956e2610d2c997813fe0cad93171ee02a99f8` 均为 3 通过、2 失败。`tests/dev-overlay-interaction.mjs` 在 760 × 900 和 800 × 900 的聊天页报告「设备」按钮被遮挡。按钮尺寸为 40 × 40，左上角分别为 (708, 848) 和 (748, 848)。

两棵树使用相同的 `j2=m04` 输入。按测试在按钮宽高的 20%、50%、80% 处交叉取九个点，两个宽度下开发入口的 `document.elementFromPoint` 均有 9/9 命中 `dev-tools-fab` 或其子元素。生产等价测试入口 `dist-parity` 未挂载浮动球，9/9 命中按钮。该遮挡只涉及开发工具，普通发布入口不显示浮动球。

当时的临时规避办法是将开发窗口调宽至 900 px，实测两棵树的九个点均可命中按钮。

## KP-440 Service Connect 启动测试的线程快照可能计入无关计时器

- 决定：待测（2026-12-13）。单跑核对并保留创建栈；核实 2026-12-14
- 核实依据：`tests/integration/service_connect/test_service_connect_lifecycle.py:82-90` 对整个进程的线程快照取差集，其他组件新建的计时器也会被计入。原 CI 的计时器来源未确定。

- 现象与范围。2026-12-13，#787 的 gate 49046520997、作业 150865137016（pytest 2，gw1）中，`tests/integration/service_connect/test_service_connect_lifecycle.py::test_present_access_record_activates_service_connect_at_startup` 的调度线程数断言通过，第 89 行检测到新增 `threading.Timer`，该分片仅此项失败。
- 依据。用例在启动前后对整个进程的线程取差集。基线 `ca1f8f7eb1` 与头 `a398dff616` 的测试和服务启动实现相同，原生后端分别单跑该文件均为 7/7。隔离实验在两次快照之间由另一线程启动无关计时器，复现了第 89 行的失败。原 CI 日志没有计时器的创建栈，来源尚未确认。与 KP-341 检查关闭后残留调度线程的情形不同。
- 原规避与决定。待测。保留断言，同一提交单跑该文件并重跑失败作业。若再次出现，采集新增计时器的创建栈和前序用例，核实归属。由 Service Connect 测试维护者跟进。

## KP-441 回复提交超时后的 SQLite 回执读取错误

- 决定：锁错误已修复（unreleased (dev)）；线程超时原因待查
- 核实依据：新增错误注入测试和真实 `message.reply` handler 测试均先在旧实现上失败，修复后通过。回执读取中的 `sqlite3.Error` 和 `OSError` 在原有约 0.5 秒 handoff grace 内按“尚未有答案”处理，最终仍抛出原始 `InboxAuthorityTimeout`，异常链不变。最后一次读取仍失败时，超时上会附注这个错误，`message.reply` 把它记入日志 `harness.reply.receipt_read_failed`。

- 现象与影响。#790 的运行 `49049197237`、作业 `150873886377` 中，回复超时路径把 `OperationalError` 直接交给调用方，未返回预期的 `InboxAuthorityTimeout`。#1956 的运行 `50985525514`、作业 `157417944868` 中，`test_reply_timeout_restart_retry_joins_receipt_without_duplicate_io` 在第 614/615 行的 `join(1.0)` 后线程仍在运行，断言失败后的清理报告 `inbox.sqlite3`、WAL 和 SHM 共 4 个文件描述符仍打开，其中 `inbox.sqlite3` 有两个。第一项症状已修复并有回归测试。第二项只改了测试：放宽与被测行为无关的等待，并保证失败时也完成清理，线程为何没有按时结束仍未查明。
- 原因边界。#790 的直接原因已知，是回执只读抛出的 `sqlite3.OperationalError` 未被回复 handoff 循环捕获。#1956 的测试线程为何在该次 CI 运行中超过 `join(1.0)` 仍 UNKNOWN，未找到具体持锁方或调度时序。重启重试测试现在用 finalizer 释放 reply、等待 caller 退出并关闭 coordinator，即使断言失败也完成清理。
- 已证明。一次读取失败后读到回执、持续读取失败直到 grace 结束，以及真实 `message.reply` handler 的锁错误路径均通过。handler 首次返回 `REPLY_SETTLEMENT_PENDING` 且 `retryable=true`，问题保持 pending，重试加入同一回执，native client 恰好发送一次。未修改：原消息已被后台确认后再次重试时，`message.reply` 会先读一次回执；这次读取遇到数据库错误，仍直接报错。它发生在提交之前，不会重复发送。
- SQLite 现场。手工实验中，真实第二连接持有 `BEGIN EXCLUSIVE` 时，当前数据库为 WAL 模式，只读连接继续读取，没有产生锁错误。因此这个实验无法复现锁阻塞读，原 CI 的持锁方和具体竞争时序仍 UNKNOWN。

## KP-443 Zenoh 收件箱重启测试中，接收方已确认的消息仍在发送队列

- 决定：待查（2026-12-13）。两个版本均可通过延迟状态回复复现，首次 CI 触发原因未明；核实 2026-12-14
- 核实依据：`tests/daemon/transport/inbox/test_zenoh_inbox_integration.py:137-148` 仍给重启后的传输 250 毫秒回执预算。原受控延迟可触发排队断言，未确定首次 CI 的延迟来源。

- 现象与影响。2026-12-13，#800 的 gate 运行 `49060813033`、pytest (4) 作业 `150911710561` 出现 1 次失败，同一分片通过 10,619 项，跳过 21 项。`tests/daemon/transport/inbox/test_zenoh_inbox_integration.py` 中的 `test_ack_received_status_settles_restarted_sender_idempotently` 已确认接收方持久记录为 `ACK_RECEIVED`。发送方重启后，首次 `retry_due` 返回 `accepted=True`、`queued=True`，第 148 行要求 `queued=False`。目前只确认测试失败，未确认发生消息丢失或重复投递。
- 对照。CI 合并版本 `a8061badf5` 与其 dev 父版本 `2a09dd9638` 的收件箱、传输实现和该测试没有差异。两边原样单跑均通过。另用进程内测试夹具包裹 `DeliveryStatusEndpoint._answer`，只在返回已提交的 ACK 帧之前等待，并记录 `query_delivery_status` 的耗时及记录数。延迟 20 ms 时，两边分别耗时 25 ms 和 24 ms，各收到一条记录，用例通过。延迟 450 ms 时，分别耗时 268 ms 和 270 ms，均未收到记录，复现第 148 行失败。
- 原因边界。测试为重启后的传输设置 250 ms 回执预算。`links/zenoh_link.py:147` 将它传给状态查询，`links/pull.py:731` 用它等待回复。超时可以产生相同现象。首次 CI 未记录该次查询的耗时和返回帧，实际触发原因仍为 UNKNOWN。
- 原规避与决定。待查。保留断言和原超时，先单跑该用例，再仅重跑失败作业一次。由消息投递与 Zenoh 收件箱维护者跟进，复现时记录查询就绪时间、回复帧和发送方重试时间线。

## KP-444 E2E-001 本地诊断在组织空间邀请阶段被拒绝

- 决定：待修夹具（2026-12-13）。保留组织成员管理边界；核实 2026-12-14
- 核实依据：`contract/e2e/_two_machine/local.py:96` 仍经 `contract/e2e/_runner_shared/org.py:73-77` 向组织目录发起文件空间邀请。#873、#874 更新登记夹具和容器入口，未改变这里的成员准入规则。

- 现象与影响。2026-12-13 在 Linux 隔离环境运行 `uv run python -B contract/e2e/run-two-machine-roundtrip.py --local`，dev `730889392f` 和 `58e59180ce` 均在准备组织成员时返回 `ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG`，退出码 1。两次运行分别核对了 CLI 导入的源码目录。诊断没有进入消息往返阶段，不能据此判断消息投递或 Docker 跨网络场景的结果。
- 依据。`contract/e2e/_two_machine/local.py` 建立组织后调用 `_runner_shared/org.py` 的 `invite_owner`，对组织目录执行 `org fs member invite`。[组织空间成员规则](../design/cell-permission-boundary-2026-12-09.md) 要求该调用被拒绝，并提示改用 `org.invite`。两版的夹具和拒绝逻辑相同。
- 原规避与决定。暂用 E2E-025 单独验证组织邀请、加入与 OrgFS 往返。E2E-001 本地诊断保留 FAIL，不能用 E2E-025 代替消息验收。由 E2E-001 夹具维护者另行调整组织准备流程，沿用组织层邀请和加入入口，保留产品拒绝规则与原消息断言。

## KP-446 转发监督器关闭时，重启定时器可能向已关闭的状态单元提交请求

- 决定：保留线程警告，待排查关闭竞态；核实 2026-12-14
- 核实依据：`src/mobe/core/edge/services/forwarding/supervisor.py:761-768` 在检查关闭标志后再提交调用。状态单元可在这两步之间关闭，定时回调未处理该失败。

- 现象与影响。2026-12-13 在 Linux 隔离环境合跑转发监督、成员和组织对账测试时，pytest 报 `PytestUnhandledThreadExceptionWarning`。定时器线程以 `TimeoutError: forwarding supervisor state closed` 退出。用例本身通过，尚未确认对正常运行的影响。
- 依据。未改动的 dev `943591e959`（47 个文件，741 通过）和 `2043b0a0e7`（增加协议准备测试，48 个文件，753 通过）均出现相同堆栈。`scheduler.py` 的 `_fire` 调用 `forwarding/supervisor.py` 的 `_scheduled_relaunch`，后者在 `_state_owner.call` 收到 `closed`。两版的监督器代码相同。警告归属的当前测试会变化。
- 原规避与决定。保留线程警告，排查时核对定时器和监督器关闭堆栈，避免只按当时运行的测试定位。由转发监督器维护者另行验证关闭与已触发回调的顺序，协议准备阶段暂不改动重启或关闭逻辑。

- 2026-12-16 夹具对照。在未修改的 dev `7591f82a6c` 和 `a8f4eed69e` 上，网络暴露及授权调用方测试各 316 passed、3 warnings。均在 `test_enforcement_faults.py` 的 `the-sidecar-answers-an-error` 用例期间记录上述定时器警告，另两条为依赖弃用警告。本次影响限于测试警告，生产影响仍待核实。
- 夹具与决定。`tests/daemon/service_grants/enforcement/wiring/_app.py:196` 先关转发监督器再停维护调度器，生产 `src/mobe/core/app/application/shutdown.py:514,786` 顺序相反。在 `a8f4eed69e` 上仅把夹具改为先等待调度器退出，再关监督器，同一组 17 个文件仍为 316 passed、3 warnings，定时器堆栈相同。未证明警告由该夹具引起，暂无已验证的规避办法。保留原顺序和警告，由转发监督器维护者继续核对回调来源及关闭时序。

## KP-447 GUI 会话转发测试偶发把后台 ping 当作最后一次业务调用

- 决定：待测（2026-12-13）。新旧版本各单跑 5 次均通过，保留断言并记录调用时序；核实 2026-12-14
- 核实依据：`tests/shell/gui/host/local/test_local_daemon_driver.py:48-66` 第 66 行仍直接断言 `daemon.calls[-1] == ("conversations.list", ...)`，而后台线程 `src/mobe/gui/request/request_http/bootstrap/gui.py:198-199` 的 `watch_principal` 每 0.1 秒调用 `daemon_changed()` 发起 `ping` 并共同记入 `tests/shell/request_http/rebind/support.py:85` 的 `daemon.calls`，随时可在业务调用后追加 `ping` 导致断言失败。

- 现象与影响。#833 的 `061eee185b` 在运行 `49114005461` 的 pytest (1) 作业 `151080028880` 中有 382 项通过、1 项失败。`tests/shell/gui/host/local/test_local_daemon_driver.py::test_a_serving_session_is_relayed_in_process` 已收到成功的列表响应，第 66 行检查 `daemon.calls[-1]` 时却读到 `ping`，预期为带当前主体的 `conversations.list`。
- 依据。测试替身在 `tests/shell/request_http/rebind/support.py:85` 记录所有调用。后台监测线程经 `src/mobe/gui/request/request_http/bootstrap/gui.py:198–199` 和 `src/mobe/kernel/impl/ipc/gui_host.py:311–330` 探测状态，可能在业务调用之后追加 ping。首次失败的线程顺序未捕获。
- 复验。#833 原头整文件 12/12 通过。#834 合入后交替用独立 pytest 进程运行该用例，#823 父提交 `6404d001dd` 为 5/5，dev `39aaa7a2d2` 为 5/5。未复现只影响新版本的失败。
- 原规避与决定。待测。再现时记录探测与业务调用的先后，分别核对转发方法和主体。保留现有断言，本次不改产品。由 GUI 本地宿主维护者跟进。

## KP-448 OrgFS 创建空间的通告丢失后，读者加入未能恢复

- 决定：已修复（2026-12-19）；等待 CI 与新组织双机实机复验后归档
- 核实依据：`tests/daemon/orgfs/mesh/replication/presence/test_presence.py::test_join_recovers_when_create_time_announce_is_lost` 已移除严格 XFAIL，并在 `MOBE_ACTOR_BACKEND=reference-abi` 下通过。修复让 join 从 transport liveliness 重新发现在线 host holder。

- 现象与影响。`tests/daemon/orgfs/mesh/replication/presence/test_presence.py::test_join_recovers_when_create_time_announce_is_lost` 模拟读者晚订阅、错过创建通告。读者在测试时限内仍收到 `no-holder-online`，无法完成加入。
- 依据。#823 运行 `49110301683`、#830 运行 `49112503677` 的 pytest (1) 报告均列为既有严格 XFAIL。#823 头本地也得到 XFAIL。该测试从本轮起点 `6404d001dd` 到 `39aaa7a2d2` 未变。
- 原规避与决定。已修复。保留现有 announce/holder 快照路径，并在 join 的 holder discovery 中追加一次受限 liveliness 查询。若 transport 查询失败，仍按原 fail-closed 行为返回无 holder，不伪造成功。待 CI 通过且同一新组织实机完成入组、重启持久化、成员目录和 Agent→真人私聊后归档。

## KP-449 PAC 旧投递扫描可能漏掉排在共享表积压之后的有效投递

- 决定：修复中（2026-12-22）。由卡片 `af23508b` 跟踪
- 核实依据：`src/mobe/core/domain/pac/graphs/authority/__init__.py` 中的 `_scan_deliveries` 已将 workflow 图排除、已关闭图仅保留 `actor_alert`、缺失图排除以及 `flag_events` / `plan_json($.graphId)` 解析下推到 SQL 并在 `LIMIT 128` 前过滤；`tests/daemon/scaling/test_pac_process_cost_contracts.py::test_legacy_delivery_scan_returns_row_after_dead_prefix` 已移除严格 XFAIL，并移除 `tests/tooling/architecture/performance/test_whole_store_work.py` 中的 `_scan_deliveries` R3 例外。

- 现象与影响。`src/mobe/core/domain/pac/graphs/authority/__init__.py:894–920` 中的 `_scan_deliveries` 先按顺序截取 128 行，再排除由工作流处理的记录。若前面排满无效记录，多次扫描仍可能取不到后面的有效投递。
- 依据。`tests/daemon/scaling/test_pac_process_cost_contracts.py::test_legacy_delivery_scan_returns_row_after_dead_prefix` 比较前置 40 行和 160 行的场景。#823 运行 `49110301683`、#830 运行 `49112503677` 的 pytest (4) 均记录原有严格 XFAIL。
- 原规避与决定。待修。排查积压时核对有效记录前面的共享行，保留原用例和扫描成本约束。由 PAC 投递维护者在卡片 `af23508b` 跟进。

## KP-450 Tailnet 快速合入后可能缺少架构评审结论

- 决定：按提交核对分片与评审，缺失结论保留 UNKNOWN；核实 2026-12-14
- 核实依据：`scripts/ci/architecture_review.py:356-364` 仅在开放 PR 中查找目标。若 gate 在合并后结束，工作流可能找不到对应 PR，缺失的评审结论仍为 UNKNOWN。

- 现象与影响。2026-12-13，#829 在 12:59:22 UTC 合入，`gate` 在 13:15:49 UTC 完成。`scripts/ci/architecture_review.py` 的 `resolve` 只匹配仍开放且头提交相同的 PR。合入后可能查不到该头的 `architecture-review` 和 `actor-turn-waits` 状态。单独的 `actor-turn-audit` 成功也不能证明架构评审通过。
- 原规避与决定。由 Tailnet 维护者按下表的完整头提交核对 CI。缺失的评审结论保留 UNKNOWN，待架构维护者复核。本轮不改评审流程。分片列记录各作业的终态和通过用例数，跳过、预期失败和意外通过另列。

| PR 与头提交 | gate 运行 | pytest (1) | pytest (2) | pytest (3) | pytest (4) | architecture-review |
| --- | --- | --- | --- | --- | --- | --- |
| #829 `5714c17fd96538a53dc71f092b0be113c6ef0d91` | `49112160981` | SUCCESS 10241 | SUCCESS 8755 | SUCCESS 9744 | SUCCESS 10159 | UNKNOWN，未上报 |
| #835 `ec66f607809e41346a22be867d98007bd39ac79b` | `49114571374` | SUCCESS 447 | SUCCESS 447 | SUCCESS 830 | SUCCESS 551 | UNKNOWN，未上报 |

- #829 按分片顺序分别有 23、26、37、13 项跳过，1、0、1、2 项 XFAIL。第 4 片另有 1 项 XPASS。
- #835 在 13:23:43 UTC 合入 `270f73564d`，`gate` 在 13:24:20 UTC 完成。按分片顺序分别有 0、1、0、1 项跳过，1、4、0、0 项 XFAIL。五项待实现的 v8 测试在 v7 本地均为 XFAIL，在 #826 的独立检出上用 `--runxfail` 均通过。该对照只验证这五项预期。
- 两个头均未上报 `actor-turn-waits`。两次门禁结束后对应时段的架构工作流 `49114208671`、`49115071384` 均输出 `No current open PR for this event`，工作流成功退出未产生评审结论。

## KP-451 归档的 v8 演练有 21 个 pytest 用例失败

- 决定：已修复（unreleased (dev)，#846、#851）
- 核实依据：#846 补齐 v8 夹具的代次字段并调整 ACL 写入失败预期，#851 完成旧路径退役。原记录确认 21 项均在后续焦点验证中通过（`829a9209d6`）。

- 现象与依据。2026-12-13，草稿 #826 `b37db72581` 的 `gate` 运行 `49111281581` 四个 pytest 分片分别失败 2、5、10、4 项。17 项报 `KeyError: 'generation'`，3 项报 `DaemonRequestError`，1 项在 ACL 写入失败时预期 `AUTHORITY_UNREACHABLE`，实际得到 `not-a-member`。后四项是否同因仍为 UNKNOWN。
- 评审。运行 `49113636051` 的 `actor-turn-waits` 为 FAILURE，报告找不到与头提交和合并提交均匹配的已完成门禁运行。`architecture-review` 为 FAILURE，指向 `actor-turn-waits`。
- 影响与对照。仅在未合入的演练中观察到上述失败。Linux 隔离环境按测试 ID 对照，v7 `aaed42de8a` 上前两片涉及的两个文件共 16 项通过，`15b83a68b2` 上后两片涉及的四个文件分别有 58 项和 32 项通过，覆盖全部 21 个失败用例。
- 原规避与决定。保留归档草稿，不合入。若重启 v8，由 Tailnet 维护者先核对 `tests/support/tailnet_membership.py` 读取的 `generation` 和夹具写入值，再复查其余错误并重跑上述六个文件及评审。
- 状态更新（2026-12-13，N10 `#846` / N12 验收）。重开后的 v8 激活 `#846`（头 `827c1c452a5677d7d8cb25da47a6d9d4940457ad`，合入 `c18cdff4cf9f5d28cb2a45108108d717a19da1c3`）在 `FakeMembershipSidecar` 补齐默认 `generation` 并在 OrgFS ACL 写入失败用例中对齐 v8 的 `not-a-member` 预期。21 个历史失败测试 ID 连同 5 项 `#835` 激活测试与父级门控用例共 27 项，在精确 N10 头与 N12 钉定合入 `829a9209d6e46929fb6a75af0a150da46cd78896` 的隔离 Linux 焦点运行中全部通过（27 passed）。`#846` 在托管分片观测到的运行时 `actor-turn-waits` 发现与修复另案跟踪，不并入本条。

## KP-452 Discord gateway 旧连接代次关闭用例中，当前 WebSocket 提前关闭

- 决定：待核实
- 核实依据：仅在 CI 出现过一次失败（`tests/daemon/adapters/discord/test_gateway_ws.py:596-638`，第 631 行 `await second.send(_message(9))` 报 `ConnectionClosedError: no close frame received or sent`），测试与 Discord gateway 代码未改且尚无 Linux 独立复跑或触发原因证实。缺少按连接代次记录的双次握手、旧关闭观测注入与当前连接关闭时序，需在隔离 Linux 环境单跑复现并采集上述时序核实。

- 现象与影响。2026-12-13，#578 的最终头 `ee5956eb5c6d7c039d77b0d54efb05d87120c175` 合入为 `ba21a90cf6968a3e9e9e3ed6ac020105c56c30ef` 后，pytest (2) 有 9,660 项通过、1 项失败。`tests/daemon/adapters/discord/test_gateway_ws.py::test_stale_generation_close_observation_cannot_reconnect` 在 `await second.send(_message(9))` 收到 `ConnectionClosedError: no close frame received or sent`，未能检查第二条连接继续收消息且没有第三次连接。实际产品影响 UNKNOWN。证据为 gate `49127448320` 的 pytest (2)，作业 `151122443497`。
- 依据与对照。合并提交相对 dev 父提交只改 IPC viewer 客户端和 TTY 用例，两边 Discord gateway 源码与该测试相同。Linux IPC/TTY 焦点 69 项通过。macOS 的焦点对照是 TTY 行为，Discord 用例尚无同平台独立复跑记录。该关闭的触发条件及与 #578 的因果均为 UNKNOWN。
- 原规避与决定。待查。由 Discord adapter 维护者在隔离 Linux 环境分别单跑该用例和整个 `test_gateway_ws.py`，再重跑失败作业。再现时按连接代次记录两次握手、旧关闭观测注入、当前连接关闭与发送失败的顺序，保留现有断言。

## KP-453 #842 的 Zenoh 发送方重启测试再次出现已确认消息仍排队

- 决定：重复（见 KP-443）
- 核实依据：#842 再次命中同一发送方重启用例和同一排队断言，合并跟踪。未将受控延迟实验视作两次 CI 触发原因的证明。

- 现象与影响。2026-12-13，#842 的最终头 `77e8ba41e2bec785a129b1b956cd2aa56aabe7cb` 合入为 `ccfd0e8e0cb4267a58cc89c977d0867e2cc878ef` 后，pytest (1) 有 9,967 项通过、1 项失败、50 项跳过、1 项 XFAIL。`tests/daemon/transport/inbox/test_zenoh_inbox_integration.py::ZenohInboxIntegrationTests::test_ack_received_status_settles_restarted_sender_idempotently` 已读到接收方持久 `ACK_RECEIVED`，但重启发送方首轮重试仍返回 `settled.queued=True`，`assertFalse(settled.queued)` 失败。实际消息丢失或重复投递均未确认。证据为 gate `49134067026` 的 pytest (1)，作业 `151143657936`。
- 依据与对照。这是 KP-443 中同一断言的后续 CI 观测。隔离 macOS 上，#842 精确头和清理前的 #841 合入提交 `bd062e3e2e0e6c514db0cb48572a0879b2230b5c` 各单跑同一用例 1 项通过。KP-443 的受控延迟能复现相同断言；本次 Linux 分片未记录查询耗时和响应帧，触发原因及与 #842 的因果均为 UNKNOWN。
- 原规避与决定。待查。由消息投递与 Zenoh 收件箱维护者在同 Linux runner 上用原 250 ms 预算对照上述两个提交，保留原断言并重跑失败作业。复发时记录状态查询何时就绪、ACK 响应帧与重试时序，确认发送方为何保留队列项。

## KP-454 PR 清理合入后未收到对应头提交的架构评审结论

- 决定：重复（见 KP-450）
- 核实依据：同样在合入后才触发评审，工作流查不到开放 PR。各提交的分片结果和缺失状态仍按原记录分别保留。

- 现象与影响。2026-12-13，下表九个 PR 的 `gate` 均在合入后才结束。九个最终头的架构工作流均记录 `No current open PR for this event`。KP-450 已记录机制，`resolve` 只匹配仍开放且头提交一致的 PR。下表所列最终头的 `architecture-review` 与 `actor-turn-waits` 均未上报，结论为 UNKNOWN。`actor-turn-audit` 是独立检查。

| PR 与最终头 | 合入提交 | 合入 / gate 完成（UTC） | pytest 作业结果 | 架构工作流证据 |
| --- | --- | --- | --- | --- |
| #578 `ee5956eb5c6d7c039d77b0d54efb05d87120c175` | `ba21a90cf6968a3e9e9e3ed6ac020105c56c30ef` | 15:29:37 / 15:47:14 | 1、3、4 通过，2 失败（KP-452） | `49129867021`，无开放 PR |
| #272 `c98537c19766a23af66092f951b6e0eb352e02d3` | `7dca391236686c02a6e1631812e79f41a7fd7d95` | 15:50:43 / 16:05:55 | 四片通过 | `49131849836`，无开放 PR |
| #455 `9f7d62bf2eec21708719ba89ad146e38870f51b5` | `9795dd41bcdcf8a5fe8a2f17faefafd9f1fc501c` | 16:01:50 / 16:17:55 | 四片通过 | `49133125548`，无开放 PR |
| #522 `bcbd4d3a3218e392522f58603527f756d12e1398` | `c381b0e182b2a8d00129a5b5358820157bb04b91` | 16:12:13 / 16:31:16 | 四片通过 | `49134567345`，无开放 PR |
| #841 `f434c71ff8761a63ebb4a5894b32df1bc05c94da` | `bd062e3e2e0e6c514db0cb48572a0879b2230b5c` | 16:19:50 / 16:33:23 | 四片通过 | `49134795894`，无开放 PR |
| #842 `77e8ba41e2bec785a129b1b956cd2aa56aabe7cb` | `ccfd0e8e0cb4267a58cc89c977d0867e2cc878ef` | 16:32:04 / 16:43:35 | 1 失败（KP-453），2、3、4 通过 | `49135877904`，无开放 PR |
| #843 `ed6f3353751bb13970fe61176634b5b7c8e1bac1` | `4ea63d19c2af20f89efa47d6e97b116febf087e5` | 16:47:40 / 17:02:16 | 四片通过 | `49137844222`，无开放 PR |
| #844 `423e8154b75ac59135a9115f3c64073c9d3fe891` | `cfcba836dd29f6f93aac8f092ca8bbcc72afe52c` | 16:55:48 / 17:08:57 | 四片通过 | `49138551524`，无开放 PR |
| #845 `4a900ce44f7886f36659b7aeb955544eae6e4e99` | `45f5767d51f5ef3b46ad58356dfe6ab9e53d668c` | 16:57:03 / 17:17:41 | 四片通过 | `49139493682`，无开放 PR |

- #843 被替换的头 `9234999da5c02bce157701c0af1e3841a8915a05` 的 pytest 作业随修订推送取消，该头未收到架构结论。表中四片通过对应的是实际合入的修订头。旧头 gate `49134840169`。
- 后续观察（2026-12-13）。#847 合入 `58fcf1e009f8f52cdb5a06d78316978bb0cb8f71`，gate `49138464781` 于 17:31:50 UTC 结束，pytest 1、3、4 通过，仅 2 失败（KP-455）。#848 合入 `818037bbc28ff34c2f4b89876a4e7d8161271b01`，gate `49138987458` 于 17:35:12 UTC 结束，pytest 1、2、4 通过，仅 3 失败（KP-456）。两头的架构工作流 `49141005334`、`49141360884` 均记录 `No current open PR for this event`。两个精确头的 `actor-turn-audit` 均通过，`architecture-review` 和 `actor-turn-waits` 均未上报，记 UNKNOWN。
- 原规避与决定。由架构维护者按完整的 PR 头和合入提交核对 `gate` 结束、架构工作流启动与状态上报的时序。缺失状态按 UNKNOWN 记录，保留每个 pytest 作业的独立结果。

## KP-455 GUI 启动 JSON 输出前收到 SIGINT，测试子进程未在 20 秒内退出

- 决定：已修复（只改测试，unreleased (dev)）；两次 CI 失败的归因为推断，产品影响 UNKNOWN
- 核实依据（2026-12-21 之前）：仅在 CI 出现过一次失败：`tests/shell/gui/lifecycle/test_gui_signals.py:639-716` 的 `[2-130]` 用例在发出 SIGINT 后 20 秒内未退出，测试与 launcher 未改且尚无同 CI runner 复现记录。缺少启动标记、SIGINT 投递与子进程卡滞调用栈证据，需在同 CI runner 上对照复跑并采集信号处理时序核实。

- 现象与影响。2026-12-13，#847 最终头 `121010c499ae62975b90d22739b89482da0e6674` 的 pytest (2) 有 1 项失败、9,663 项通过、14 项跳过、2 项 XFAIL、1 项 XPASS。`tests/shell/gui/lifecycle/test_gui_signals.py::test_cli_signal_before_startup_json_exits_143_or_130[2-130]` 在发出 SIGINT 后等待子进程退出，20 秒超时，未取得预期退出码 130。实际产品影响 UNKNOWN。证据为 gate `49138464781` 的 pytest (2)，作业 `151157606175`。
- 依据与对照。作业日志确认超时。#847 的合入差异仅删去一个 daemon 私有迁移回调，GUI launcher 和该用例均无改动。同 runner 尚无独立复现记录，触发条件及与 #847 的因果为 UNKNOWN。
- 原规避与决定。待查。由 GUI launcher 维护者在同一 CI runner 上对照复跑 #847 精确头与其 dev 父提交，先单跑该参数用例，再复跑失败分片。保留现有断言，记录启动标记、SIGINT 投递与子进程退出时序。
- 再次出现（2026-12-21）。#1610 头 `cfe4ec1fb1bee80c89b91c71b5f42684db49aee9` 的 gate `50811570280`，pytest (1) 作业 `156818731277`，同一 `[2-130]` 用例失败，1 项失败、9,962 项通过。超时快照显示子进程只有一个线程、没有待处理信号、已安装 SIGINT 处理函数，正停在 `hrtimer_nanosleep`。
- 机理。CPython 只在字节码之间运行 Python 信号处理函数。信号若在最后一次检查之后、`time.sleep` 进入阻塞之前到达，只会置标志，不会唤醒这次睡眠。测试子进程打印标记后只睡一次 60 秒，父进程见到标记就发信号，信号可能落入这段空隙，处理函数要等睡满才运行，超过 20 秒期限。Linux、CPython 3.12.16 上的独立计时脚本在 591,139 次尝试中有 12 次出现信号已到但仍睡满。
- 复现与修复。用例新增 `lands_before_sleep` 参数，由同一个 C 循环先后调用 `kill` 和 `time.sleep`，中间没有字节码，每次都落入空隙。macOS arm64 上，单次睡 60 秒时 SIGTERM 与 SIGINT 两例均在 20 秒超时；改为 0.05 秒一段、总长仍为 60 秒后通过。同文件的阻塞 opener 用例写法相同，一并修改。退出码断言与 20 秒期限不变。
- 仍为 UNKNOWN。两次 CI 失败当时未记录信号到达时刻，归因于该空隙是推断。`mobe gui` 自身的长阻塞调用是否受同一空隙影响未核实。

## KP-456 #848 退役错误码后，`message.send` HTTP 投影的两项测试摘要仍钉在旧值

- 决定：已修复（unreleased (dev)，#850）
- 核实依据：`01e815acf9d9` 随 #850（`e9683bc9e952`）合入 dev，已更新 `tests/daemon/conversations/group_surfaces/test_direct_http_pin.py` 中 `message.send` 的 OpenAPI operation 与方法条目两项 SHA-256 夹具摘要以匹配 #848 退役 `INVALID_SESSION_SOURCE` 后的输出。未进稳定版本标签。

- 现象与影响。2026-12-13，#848 最终头 `e56ad2ea1dd297863c0ef29d8322e01aca64c672` 的 gate `49138987458` 中，pytest (3) 作业 `151159259823` 有 1 项失败、10,266 项通过、12 项跳过、1 项 XFAIL。失败用例 `tests/daemon/conversations/group_surfaces/test_direct_http_pin.py::test_the_message_send_http_projection_is_unchanged` 的请求属性与必填字段断言通过，OpenAPI operation 和方法条目的 SHA-256 摘要与旧夹具不符。
- 依据与对照。两项生成对象的差异均来自获准退役的 `INVALID_SESSION_SOURCE`。合入前生成对象重新计算的摘要与原测试常量一致，合入后重新计算的摘要与 CI 报告值一致。已通过的断言覆盖所列请求结构，实际产品与鉴权行为未在本条复验。
- 原规避与决定。夹具修复由 #850 覆盖，只更新两项摘要，保留请求结构及 HTTP 行为断言。原 dev `818037bbc28ff34c2f4b89876a4e7d8161271b01` 单跑失败用例复现摘要不符；按现行生成器重算并更新后，#850 的 `01e815acf9d9099a756010e0e9461bfc883ff57d` 上该测试文件 3 项均通过。

## KP-457 mount 只读不变式用例两次列目录之间 SQLite WAL/SHM 文件消失

- 决定：已修测试（#1834，2026-12-22）。两次清单均只排除 `lifecycle-operations.sqlite3` 的 `-wal` 和 `-shm` 路径，保留其余断言。
- 更正（2026-12-22）：下方原记录写「第二次观测看到额外的」两个文件，方向相反。原作业 `151188949024` 的日志是 `Extra items in the right set`，右侧是第一次列出的 `before_files`：两个文件第一次在，第二次已消失。因此与 KP-413 是同一类现象。
- 再次出现（2026-12-22）：#1825 的 gate `50859803884` attempt 1，pytest (4) 作业 `156978316595`，1 项失败、10,735 项通过，断言输出与原作业相同。
- 原因（已在本机复现）：`StateDatabase` 每个事务或读取各开一个连接，最后一个连接关闭时 SQLite 删除 `-wal` 与 `-shm`。只在第一次列目录时保持一个 `state_db.read()` 打开，3 次运行均以相同输出失败；同时运行的未改动用例 3 次均通过。CI 中当时打开连接的是哪个后台访问：UNKNOWN。
- 影响：测试竞争；没有观察到只读 mount 写入或删除产品数据。
- 本机验证（macOS，CPython 3.12）：在第一次列目录时保持读取连接打开，并在第二次列目录前关闭。原用例因两个旁路文件消失而失败，修复后在同样条件下通过。第二次列目录前额外创建 `unexpected.sqlite3-wal`，目录断言仍会报出该文件。

- 现象与影响。2026-12-14，#852 合入 `dev` 提交 `6e808e37236bf0cfc89b639abfad3c70cd61ebb6` 后的 dev gate 运行 `49146504655` 中，pytest (1) 作业 `151188949024`（`Run the shard`）有 1 项失败、9,963 项通过、50 项跳过、1 项 XFAIL、10 条告警（646.75 s），composite gate 作业 `151194871940` 随之失败（static、actor audit 与 pytest 2–4 通过）。失败用例 `tests/daemon/cells/observability/mount/test_invariants.py::test_mount_reads_preserve_pending_message_sender_grants_and_home` 在第二次观测 home 文件集合时，看到额外的 `state/lifecycle-operations.sqlite3-shm` 与 `state/lifecycle-operations.sqlite3-wal` 两项。该现象与 KP-413（`test_restart_keeps_intent.py` 在 `shutil.copytree` 期间 WAL 文件消失）不同。实际产品影响与触发原因 UNKNOWN。
- 依据与对照。证据为 dev gate `49146504655` 的 pytest (1) 作业 `151188949024` 失败记录。对照：#852 仅含 N12 验收文档更新（PR 头 `3aa53d24152b2332b8c552c2923cd6ba2a5e52e2`），同一改动的 PR gate `49146184439` 全部四个 pytest 分片及 composite gate 均通过；该失败不在 #852 与 Tailnet 实现范围内。
- 规避与决定。暂不修改该测试与产品代码（2026-12-14，Tailnet 线按无关观察登记，保留原断言）。由 mount 与 lifecycle-operations 维护者在后续隔离复现中排查只读 mount 路径或后台并发是否会触发 `lifecycle-operations.sqlite3` 的 WAL/SHM 旁路文件，再决定修复范围。

## KP-458 relogin 集成用例收到公共身份快照不可用

- 决定：已登记为偶发 CI 失败；保留原断言

- 现象与影响。2026-12-14，#864 最终头 `94e799da48d6af8c2d7837a38770ec98405fb1b5` 的 PR gate 运行 `49197105214`、pytest (3) 作业 `151345607678` 中，`tests/integration/relogin_daemon/test_one_operation.py::test_relogin_until_serving_completes_without_client_poll` 抛出 `RequestPortError: the public identity snapshot is unavailable`。该分片有 1 项失败、9,063 项通过、20 项跳过和 11 条告警（1,338.60 s），导致该次 gate 失败。实际产品影响与触发原因 UNKNOWN。
- 依据与对照。#864 未改该用例或用户设备凭据实现。相同测试树 `f9b9e3baa8e78ea568bb5fadf72b0f91d7fb0b65` 的 dev push gate `49197461352` 中，该用例所在 pytest (3) 通过；两次原始 CI 的完整测试计划摘要一致。
- 隔离复跑。在干净全历史 dev 合并 `796b6781e64895628d7757f0639f9700d4b681e6` 上独立运行该目标 30 次，30/30 通过。每次 JUnit 恰有该用例一项，无失败、跳过或错误，进程均退出 0。
- 有序分片复跑与决定。同一树按原 CI pytest 参数与 689 个文件的分片 3 顺序运行 5 次。目标 JUnit 5/5 通过，完整分片 5/5 退出 0。复跑环境使用 Python 3.12.16、uv 0.13.8。按非确定性失败登记，根因仍 UNKNOWN。保留原断言，由 relogin/daemon 维护者跟进。

## KP-459 Tailnet 远程待处理设备丢弃用例的暂存材料集合不稳定

- 决定：已登记为偶发 CI 失败；保留原断言

- 现象与影响。2026-12-14，#864 合并 `796b6781e64895628d7757f0639f9700d4b681e6` 的 dev push gate 运行 `49197461352`、pytest (1) 作业 `151346765600` 中，`tests/identity/devices/tailnet/discard/test_eligibility.py::test_remote_pending_or_installed_is_never_discardable[unknown]` 报 `AssertionError: remote pending/installed operation lost material`；调用后的文件清单少了两个 staged 项。该分片有 1 项失败、9,780 项通过、45 项跳过、2 项 XFAIL、1 项 XPASS 和 10 条告警（878.04 s），导致该次 gate 失败。实际产品影响与触发原因 UNKNOWN。
- 依据与对照。#864 未改该用例或用户设备凭据实现。相同测试树 `f9b9e3baa8e78ea568bb5fadf72b0f91d7fb0b65` 的 PR gate `49197105214` 中，该用例所在 pytest (1) 通过；两次原始 CI 的完整测试计划摘要一致。
- 隔离复跑。在干净全历史 dev 合并 `796b6781e64895628d7757f0639f9700d4b681e6` 上独立运行该参数目标 30 次，30/30 通过。每次 JUnit 恰有该用例一项，无失败、跳过或错误，进程均退出 0。
- 有序分片复跑与决定。同一树按原 CI pytest 参数与 690 个文件的分片 1 顺序运行 5 次。目标 JUnit 5/5 通过，完整分片 4/5 退出 0。第 4 次有 8 个 `test_wizard_resume.py` 用例因本机签名向导把临时测试目录判为 Git 工作树而失败，目标用例仍通过。复跑环境使用 Python 3.12.16、uv 0.13.8。按非确定性失败登记，根因仍 UNKNOWN。保留原断言，由 Tailnet 凭据维护者跟进。

## KP-460 OrgFS 加入清理用例偶发以 `no-holder-online` 结束

- 决定：已修复（测试，unreleased (dev)）

- 现象与影响。2026-12-14，#871 的 PR gate `49243073254`、pytest (2) 作业 `151494100840` 中，`tests/daemon/orgfs/runtime_state/join_crash/test_join_tail.py::test_a_failed_join_waits_for_a_sync_creation_in_flight` 收到 `no-holder-online`，断言预期为 `not-a-member`。该分片的 9,947 项 JUnit 记录中有 1 项失败、39 项跳过、0 项错误。实际产品影响与触发原因 UNKNOWN。
- 依据与对照。相同测试树 `38b65bacf25f0b9367d66d4ddad2344e9b9b2357` 的 #871 合入后 gate `49243764183`、pytest (2) 作业 `151506005122` 中，目标用例通过。KP-230 和 KP-436 跟踪的是其他用例。
- 隔离复跑。在 #869 合并 `f60024b234c0f117faa596db44f407605cb3ab7b`、#871 合并 `c688083b40d611531bd5c7e113db06215ddff87e` 和两次钉定的 `dev`（#872 合并 `32f5d4b78e1dea6c1db6df907766ba3c04750c33` 与 #873 合并 `f9450cec21483cdc4e8286fcefa5fab58d493c10`）上，各启动 30 个独立 pytest 进程运行目标用例，各 30/30 通过。逐份核对 120 份 JUnit，每份仅含目标用例，进程均退出 0。
- 复发。#879 合入后 gate `49286727741` 的 pytest (2) 作业 `151643241056` 再次命中同一断言。
- 隔离复现。在 `7e9c5884` 上延迟 owner 的同步查询注册。成员能发现并访问 owner 节点，查询在处理器注册前发出时得到零回复，返回 `no-holder-online`。注册完成后发出的查询收到 `not-a-member`。用默认 10 秒查询预算与缩短的 250 毫秒预算均复现原断言失败。两种结果的回滚都等待成员侧同步创建结束，清理后无驻留同步、待完成创建或已加入空间。
- 修复。测试在发起加入前调用 `owner.sync(space_id)` 确认查询处理器就绪，并以事件协调回滚等待和成员侧创建完成。保留 `not-a-member`、同步关闭和空间未加入断言。维护者为 OrgFS 运行时维护者。

## KP-461 默认组织失去 authority 设备后无法接纳新设备，预留仍阻挡新建

- 决定：延后至多 authority 线（#866）

- 现象与影响。默认组织的唯一 authority 设备丢失后，组织 registry 仍保留该账号的默认组织 UUID。新设备沿现有 locator 提交 `org.request`，请求没有可处理它的 authority。预留仍阻止为同一账号创建新的默认组织。
- 依据。2026-12-14，E2E-034 staging 运行 `49295978491` 的 S2 已提交身份，但以 `REQUEST_PENDING` 结束。复查确认临时 runner 没有保留上一轮的 authority home，registry 预留可以跨轮次保留。独立隔离对照验证了 authority 在线时，同一已验证 uid 的新设备持有有效证明便可走现有审批路径。永久丢失真实用户设备的场景尚未实测。
- 规避与边界。临时离线时可恢复原 authority 设备后重试。永久丢失时暂无已验证的产品恢复流程。staging 夹具的 creator 清理仅用于获准的测试账号。该清理不承担用户组织数据恢复。
- 负责人。Tailnet 多 authority 线维护者，见 #866。

## KP-462 E2E-034 S3 耗尽 mailbox 创建配额，部分清理导致 S4–S9 级联失败

- 决定。S3 判定为 HARNESS。0.5.6.1 照常发布，夹具调度、失败清理与下述产品诊断修复均排在发布后。
- 现象与依据。E2E-034 staging 运行 `49335874012` 中，S1、S2 通过，S3 在准备继承父组织 Tailnet 的子组织时收到 `AUTHORITY_UNREACHABLE`。BetterAuth 对每个 UID 的 mailbox 创建限制为滚动一小时内五次，关闭 mailbox 仍占同一窗口的创建配额。该 UID 在一个窗口内先创建 S2 的默认组织、S1 的默认组织、S1 根组织、S1 子组织和 S3 根组织的 mailbox。为 S3 子组织启用接收策略需要第六次创建。两项 issuer 配额测试通过。过滤后的 staging 证据记录了错误码与调用位置，issuer 的 HTTP 状态仍为 UNKNOWN。
- 清理与级联。S3 在创建子组织、验证继承、设置接收策略并读取地址均成功后才登记子组织。子组织已创建而后续调用失败时，finalizer 只尝试清理根组织。S4–S9 复用该 home，均在启动检查报 `STAGING_FIXTURE_ORG_STATE_RETAINED`。隔离的双 daemon 配额复现让第六次创建在 `org.request_policy.set` 被拒，daemon 仍能响应。原 finalizer 留下根组织、子组织及根组织的一个活跃 Tailnet，重启触发同一检查。按子组织、根组织的顺序清理并让模拟 issuer 的一小时窗口过去后，同一 home 能完成子组织设置。
- 夹具规避与修复。使用获准的夹具账号分摊场景，或按每个 UID 的剩余滚动配额安排运行。创建成功后立即将组织纳入失败清理，保留子组织先于根组织的顺序，并验证复用前的清理结果。负责人为 E2E-034 夹具维护者。
- 产品修复（0.5.6.1 后）。mailbox 客户端已将 HTTP 429 `rate_limited` 归类并取得重试信息，组织接收策略目前将该拒绝报为 `AUTHORITY_UNREACHABLE`。为 mailbox 限流返回独立的可重试错误码并保留重试信息。负责人为组织请求维护者。
- 更新（2026-12-21，#1765）。限流的独立错误码由 #1703 交付。同时打开数满额时，daemon 先释放本机闲置的邀请信箱，删除组织会关闭它的两个信箱。创建配额按创建时间计算，关闭信箱不会退回，本条的夹具安排仍然需要。

## KP-463 同组织两人从名册进聊天，站内不能互发私信

- 决定（2026-12-17）。核验邀请双机互发和回执通过，旧组织与发布包待复验。#970 修复一直加载。两个人应能在同组织站内私聊。双方各记自己的 conversation，依据组织入组时已核验的 UID、席位及设备投递。外部推送不能代替站内收件。
- 现象。两个账号在同一个组织，能在名册找到对方。点发消息，原页面停在“正在读取消息”。#970 合入后，目标目录没有该用户时提示“当前无法给这位成员发私信。”，重试只重查目录，页面没有输入框。
- 复现与证据。#891 的 C01.1、#903 的 GUI18 和 #970。两台隔离设备各用一个测试账号，两边都未指定外部推送接收设备。分别从名册打开对方。在每端确认测试收件人后，用 `mobe message send --from "$OWN" --to "$OTHER" --summary "$MARK" --json "$MARK"` 单向各发一次不同标记。3.26 秒和 3.55 秒后各得 `USER_DELIVERY_TIMEOUT`。仅核对两个标记，两端的收件记录、发件副本和待发记录均为零。页面提示与只读重试另在 #970 的真实浏览器和本机名册夹具复验，合并提交为 `a2c1c4746`。
- 原版本的影响范围与原因。名册列人，聊天目标只按 Agent 查询。[UC11](../../contract/daemon-request/README.md) 和[用户收件设计](../design/user-cell/architecture-and-implementation.md)规定跨账号发给人的消息走外部推送。推送依赖选定的接收设备，即使成功也不提供双方站内聊天记录。这里的超时只对应上述设备条件。同账号本机收件、发给 Agent、#969 的原路回信是不同路径。
- 规避。双方可用已经约定的通信方式联系。收到超时时不要自动重发。
- 复验条件。两端不配置外部推送，在同组织名册分别对另一人发信。按实际作者、消息编号核对正文，重开后双方都能读回。撤销设备、替换回执或冒用第三方身份均须失败。隔离回归见 `tests/daemon/transport/inbox/test_direct_peer.py`。双机浏览器复测见下，发布包未测。
- 复验。#999、#1014、#1013、#1008 合入后，dev `c59869c9e` 两台机器各用一个测试账号，双方各保留 6 条历史。成员端名册缺少 `uidRef`，点击发消息提示“成员私聊暂不可用。”。对方已收到的回复在发送端仍为 `pending`，未手动重发。详见 [#903 双机复测](../notes/gui-repair-2026-12-15/post-merge.md#dm-dev)。
- 再验。#1041、#1059 合入后，dev `419091481` 的原组织名册在两端均取得可用编号，均能打开输入框并读到同一问答。另一个组织仍缺编号。回信在接收端可读，发送端仍为 `pending`。详见 [#903 双机再验](../notes/gui-repair-2026-12-15/post-merge.md#dm-dev2)。
- 补验。#1186 的 #1187 在未核验时提前说明限制。#1212 修复设备公告后名册未及时更新的问题。核验邀请入组的两台隔离主机从通讯录进入私聊，重开历史各有相同的四条消息，按编号回执一致。[双机名册与私聊](../notes/gui-feedback-2026-12-17/README.md#双机名册与私聊)记录了版本差及校验条件。旧邀请缺少核验依据时仍不能凭账号名发送。
- 2026-12-25 补充（#3008，unreleased (dev)）。用普通邀请加入的成员，升级后在后台自动补上账号记录，不用重新邀请或做任何操作，补好后进入私信名册。组织的授权设备也要升级并在线。组织有多台授权设备时，应答的那台没有接纳过这位成员就会拒绝，等下次启动或登录再试。做法见[老成员补账号记录](../design/member-device-auto-join-2026-12-24.md#老成员补账号记录)。自动测试通过；用已发布的安装包升级旧组织后互发私信，尚未实测。
- 负责人。GUI 维护线在 C01.1 记录复现，后续按同组织站内私信实现追踪名册与收件确认。UC11 的外部推送单独验收。

## KP-464 指定成员作入口后收到用户原问，直接回复被拒

- 决定。入口按 Agent 身份回信，两种入口已通过双 Pi 复验。#964 修复首跳（`db30e2e77`），#990 修复当前入口代表 Agent 在原会话回复（`21e8ffebf`）。换入口后由新入口接续。隔离回归见 `tests/daemon/conversations/user_target/test_user_reply.py`，未验证发布包。
- 现象。用户给自己的 Agent 发消息，第一位指定的成员已经执行，尝试用原消息编号回复时收到 `MESSAGE_REPLY_UNAVAILABLE`。用户重开对话仍然只有原问。对照组让 Agent 本体作入口，原会话可见一条对应的回复。
- 复现与证据。#961、#964、#903 的 GUI22。见 #903 的 `docs/notes/gui-repair-2026-12-15/first-batch.md` 中“本体与具名成员直接回信对照”。在 `d5057d910` 的两份独立本机环境各建一个 Agent，配置两个受管 Pi，一份以具名成员为入口，另一份以本体为入口。使用隔离身份和测试模型目录。页面启用第一位，用公开的 `agent.start` 指定第二位，确认两进程在线。各从通讯录打开聊天，只发送一次“请用本批原消息编号调用一次 `harness_reply` 回复指定短语”。核对调用结果，从通讯录重开，再读 `conversations.history`。只计发件人、回复意图和完整短语都相符的消息，原问和自动小结不计。
- 对照。两组 `message.send` 都是 HTTP 200，都观察到一次真实工具调用。具名成员被拒，回复 0 条。本体调用成功，回复 1 条。两组浏览器均无页面错误或失败请求。发送成功只能说明原问已提交。
- 影响范围与原因。原问收件人是 Agent，具名成员的会话只持有自己的收件身份。按 `inbox_surface/queries.py` 中的 `_message_consumer_keys` 及 `inbox_surface/reply/__init__.py` 的原有校验，具名成员找不到允许自己回复的原件。#964 修正了原问送达哪个进程，没有改变谁可以代表 Agent 回信。此处验证第一位直接回信，后续成员通过转交执行任务另计。
- 规避。使用未包含 #990 的版本时，可先让本体作入口。
- 复验结果。dev `7591f82a6` 两个隔离环境各启动两名 Pi。以本体和以具名成员为入口，各从通讯录向 Agent 发一次原问。均收到一条该 Agent 的明确回复，刷新再打开仍可读。入口切换、旧入口拒绝与不同对话隔离由受控测试覆盖，未在浏览器中途切换。见 [#903 双成员对照](../notes/gui-repair-2026-12-15/post-merge.md#reply990)。
- 复验条件。复跑上面的双成员对照，核对原问与回信的收发地址均为用户与 Agent。替换入口后，新入口在同一对话中能答旧问。旧入口、其他收件人或其他对话的编号均应被拒，原问仍待处理。
- 负责人。消息维护线负责回复授权，GUI 维护线跟踪复验。

## KP-465 macOS 双 daemon 迁移后未记录 Magpie 状态探测

- 决定：已修复（只改测试，unreleased (dev)，#1951）。原断言保留。
- 原因（2026-12-22 查明）。夹具绑定一个端口但不监听，用来表示网关离线。Linux 对这种端口立即拒绝连接，网关错误为 `gateway_offline`，随后查询 `magpie daemon status`。macOS 上连接超时，错误为 `gateway_response`，不再查询。夹具改为使用没有进程占用的端口后，两个系统都立即拒绝。没有证据说明产品有错；网关连接超时时不查询服务状态，仍是产品现有行为。
- 原决定（2026-12-16）。待核实。保留原断言，单独排查拒绝发生的阶段和探测条件。
- 复现。在 macOS 上以 Python 3.12、已构建的原生 actor 扩展和隔离的临时 home 执行 `uv run --no-sync pytest -q tests/integration/teleport/test_logical_model.py::test_logical_session_moves_before_offline_start`。用例通过真实的两个 daemon 和回环 Zenoh 迁移已提交的会话，网关保持离线，Magpie 命令由测试替身记录。
- 现象。目标端已保存停止态，迁移的会话内容逐字节一致，源端已移除该 Agent。显式启动返回预期的 `SERVICE_UNAVAILABLE`，但第 123 行期望观测到 `magpie daemon status`，实际记录为空。独立复查的报错阶段为 `harness.ensure`，消息含 `admission/gateway-unavailable`。目标端仍为 `stopped`，没有运行中的进程。
- 依据。#1000 的 `ac30a163c1` 与 #997 的 `d1abc30400` 均复现。对照使用 #993 的 `d5f2beb401`，其产品、测试与 E2E runner 和 #991 前的 `c45ef8ac2b` 相同，同一断言也失败。在 #1000 上单独运行整个 `tests/integration/teleport` 得到 12 passed、1 failed。缺少探测记录的原因尚未确认。
- 影响与规避。该用例为 FAIL。排查时分开核对迁移结果、启动拒绝和命令记录，不凭错误码推定执行过探测。没有已验证的规避办法。其他平台及真实 Magpie 服务的表现为 UNKNOWN。
- 负责人。teleport 与模型网关维护者共同核对离线启动路径。

## KP-466 排队批次的首次派发计数在 CI 中为 0

- 决定（2026-12-16）。登记观察，原因 UNKNOWN。保留原断言和超时设置。
- 现象。`tests/daemon/delivery/providers/test_batch_claim_lifecycle.py::test_running_turn_queued_batch_steer_then_successor[True-False]` 接收两条排队消息后，第 140 行的 `bridge.on_timer().harness_deliveries` 预期为 1，实际为 0。失败发生在调用 steer 之前。
- 依据。#1018 的 CI 作业 `153219594288`，运行 `49736911727`，测试合并提交 `26bf89b`（基线 `c59869c9e5`，PR 头提交 `f87df19e5a`）。本地使用 `reference-abi` 时，基线和 PR 头提交的该用例均通过。
- 第二个用例（2026-12-24 补记，#1814）。`tests/daemon/inbox/origin_custody/test_headless_lifecycle_and_restart.py::test_headless_keep_releases_origin_claim_after_turn_end` 的 `bridge._dispatch_harness_deliveries()` 预期为 1，实际为 0。#1780 的 CI 运行 `50815483362` 第 1 次尝试中，作业 `156824255720`（pytest 分片 2，提交 `4bb1ab0ec`）失败，同一提交重跑后通过。该 PR 只加了独立脚本、测试和一行说明，没有改动投递代码。
- 两者的关系。症状相同，都是首次派发计数为 0。没有证据表明原因相同。
- 诊断。#1911 起，第二个用例所在目录的测试在计数不符时会列出派发日志，领取消息失败也会写日志。它没有改变派发行为，也没有查明原因。第一个用例没有这项诊断。
- 影响。两个用例各在 CI 中记录到一次失败。尚无证据确认产品投递受影响。
- 规避。暂无。若再次出现，保留派发记录，排查本次计数为 0 的原因。第二个用例再次失败时，把诊断输出贴到 #1814。
- 负责人。第一个用例未分配；第二个用例由 #1814 跟踪，查明原因前不关闭。

## KP-467 脚本安装升级失败后 mobe 命令消失

- 现象。自动升级记录出现 `UPGRADE_FAILED`，随后 `selfCheck.ok=false` 并提示找不到可执行文件。现场记录包括 0.5.6 升到 0.5.6.1 时超时，以及 0.5.6.1 重装同一版本时 uv 退出 2。后者没有保留原始错误，具体诱因未知。
- 影响。旧版脚本安装直接替换正在使用的 uv 工具。若旧入口已移除，新安装又失败或中断，终端无法运行 `mobe`，重启也可能找不到程序。0.5.6.2 仍使用这条安装路径。开发者自行管理的安装不走此自动升级路径。
- 恢复。macOS 或 Linux 的 stable 脚本安装用户可在原用户、原安装环境中重跑 `curl -fsSL https://dl.hyprial.com/install.sh | sh`，完成后用 `mobe version --json` 核对 `ok=true`、`installKind=script` 和版本。无需删除配置目录或重新初始化。网络须能访问下载站和依赖源。恢复命令本身不保证运行中的 daemon 已换版。
- 决定。完整版本相同默认不重装。新工具在独立目录安装并自检，切换后再次核对，正式入口或回执验证失败则回滚。已损坏的安装通过上述命令恢复，不做迁移。
- 依据。2026-12-16 在 macOS 的独立 HOME、XDG、uv 工具与命令目录中，真实 uv 0.11.7 原地安装缺少入口的测试 wheel 后退出 2，旧工具消失。中断安装也能留下缺少入口的工具目录。上述两种状态均通过公开脚本恢复到 stable 0.5.6.2，两个入口均返回正确版本。回归测试见 `tests/shell/upgrades/test_atomic_install.py`。
- 负责人。安装与自动升级维护者。

## KP-468 Discord 网关收到关闭码 4002 后，测试等待第二次连接超时

- 决定（2026-12-17）。待查，原因 UNKNOWN。保留原断言和超时。
- 现象与依据。dev `e4fd563b6c` 的 gate `50014117689` 首轮 pytest (2) 作业 `154170834850` 中，`tests/daemon/adapters/discord/test_gateway_ws.py::test_remote_resume_close_codes_reconnect_with_durable_tuple[4002]` 在第 430 行等待第二次连接，3 秒后抛出 `TimeoutError`。回环服务同时记录握手失败，读取 HTTP 请求行时连接已关闭。尚未执行新连接上的会话恢复断言。
- 影响与规避。该用例与 KP-438 一同失败，首轮未能推进 internal 轨道。同一提交仅重跑失败作业一次，第二轮 pytest (2) 作业 `154184372029` 为 10100 passed、27 skipped、2 xfailed，gate 通过。两项失败的根因仍未确定。线上 Discord 重连影响 UNKNOWN。暂无已验证的规避办法。再次出现时对照关闭事件、拨号和握手的时间记录。
- 负责人。Discord adapter 维护者。

## KP-469 macOS 上 TTY 交接测试超时、主端查询报错与描述符清理失败

- 决定（2026-12-18）。待测。与手机入口无关，保留原断言和超时，另查终端与描述符生命周期。
- 现象与依据。macOS、Python 3.12，`uv run pytest -q tests/daemon/ipc/platform/test_tty_handoff.py` 在未改产品的 `1993908c88` 上为 19 通过、1 跳过、2 失败、1 清理错误。`test_cli_pty_handoff_waits_for_viewer_and_restores_terminal` 等待超时，`test_reject_invalid_descriptors[master]` 在 `os.ttyname` 报 `Errno 34`，`[two]` 结束时有一个描述符未释放。`22669f0404` 的调用方测试集复现相同三项。
- 影响与规避。此环境无法用该文件证明 TTY 交接通过；真实终端影响和根因 UNKNOWN。暂无已验证规避办法，单列该文件的基线与候选结果，不用其他 IPC 测试替代。
- 负责人。本机 IPC 与终端交接维护者。

## KP-470 Zenoh detach 测试第三个监听器绑定时报端口占用

- 现象与依据。2026-12-19，#1370 首轮 pytest (1)（运行 `50501257223`，作业 `155824901145`） 在 `ff16368e7b` 的 `tests/daemon/forwarding/redial/test_detach_zenoh.py:349` 创建第三个监听器 `peer_configured` 时，`zenoh.open` 报 `Address already in use (os error 98)`。日志和 JUnit 均指向同一用例，尚未执行 detach 断言。
- 影响与原因。该分片失败。测试先分别探测并释放三个端口，再依次绑定。端口可能被重复分配或被其他进程占用，当时的占用方未知。没有证据表明产品的 detach 行为异常。
- 决定与规避。待复核。截至运行 `50502773382`，最近 100 个 gate 共 109 次尝试，抓取时 50 个失败和 28 个取消的 pytest 分片日志中仅上述一例。保留首轮日志并单独重跑失败分片。再次出现同一错误时，优先验证让监听器直接绑定端口 0 并回读实际地址的测试方案。
- 负责人。转发与 Zenoh 集成测试维护者。

## KP-471 restore gate 用例在 adapter restore 开始前报 SQLITE_CANTOPEN

- 现象与依据：
  - 2026-12-20，#1399 的 pytest (3)（运行 `50571156650`，作业 `156043164431`）在 `a7e3a360de` 上，`tests/daemon/application/restore/test_daemon_restore_gate.py::test_heavy_methods_rejected_while_restoring` 失败，报 `AssertionError: restore never started`（`blocked.started.wait(2.0)`）。
  - 同一用例的清理阶段另报 `test leaked 9 file descriptor(s)`（另有 2 个在报告时已关闭）。
  - 失败前 daemon 线程输出 `daemon.storage.unavailable`：打开 `inbox.sqlite3` 与 `pac-graph.sqlite3` 均为 `OperationalError`，`sqliteErrorCode` 14（`SQLITE_CANTOPEN`）。
  - 与 KP-206（shutdown 响应读超时，已由 #1365 处理）症状不同。
- 影响与原因：
  - 该分片失败。daemon 在存储打开阶段失败，没有进入被测的 adapter restore，因此 2 秒等待超时；泄漏的描述符来自未完成启动的 daemon 线程。
  - 本地 macOS 上，该测试文件在 `acc7be9d83` 与未改动的 dev `ab13cda570` 上各连续运行 5 次，全部通过。
  - #1399 只把 domain 对 `_cell_runtime` 的读取改为 `current_cell_runtime()`，返回值不变；该用例使用真实 `DaemonApplication`，失败点在任何 cell runtime 读取之前。
  - 托管环境下 `SQLITE_CANTOPEN` 的直接原因 UNKNOWN（state 目录在打开时不可用，或并发清理/描述符压力，均未证实）。
- 决定与规避：
  - 待复核。保留首轮日志并单独重跑失败分片。
  - 再次出现时，先收集该 state 目录在失败时刻的存在性、权限与进程描述符数，再判断是夹具问题还是产品存储打开问题。不放宽 2 秒等待，也不跳过该用例。
- 负责人：core-boundary 线（t329）登记；restore 与存储打开的维护者复核。

## KP-472 OrgFS due tick 测试在 tick 前读到 synced 已为 true

- 现象与依据。2026-12-20，#1378 的 pytest (1)（运行 `50523654863`，作业 `155894487856`，提交 `ab20d5a5d5`）中，`tests/daemon/orgfs/runtime_state/synced/test_due_tick_pull.py::test_one_due_tick_after_a_local_write_makes_synced_true` 在第 50 行 `assert member.runtime.status(space_id).synced is False` 失败（`assert True is False`）：成员写入后、测试触发 due tick 之前，`synced` 已经是 true。同一提交之后的 `53eaa93972` 全量 gate（运行 `50528599364`）通过。#1378 不改 `src/mobe/`。
- 影响与原因。该分片失败。推断（未验证）：写入经广播到达所有者后，后台的观测或拉取先于测试读状态完成，使 `synced` 提前变为 true；测试假定 tick 前一定未同步。没有证据表明 synced 语义本身有误。
- 决定与规避。待复核。单独重跑失败分片。再次出现时，先确认 tick 前是否有后台调度的拉取或观测，再决定是在测试中暂停后台维护，还是把前置断言改为条件分支。不加容差，不删断言。
- 负责人。OrgFS 同步测试维护者。

## KP-473 旧候选 APK 换用持久签名密钥后不能覆盖升级

- 现象与依据。2026-12-20 之前 `package-clients.yml` 的 Android 候选包由每次运行临时生成的密钥签名，每个 APK 的证书都不同。改用持久密钥（[决策](decisions.md#d-android-persistent-key)）后，新 APK 的证书与设备上已装的旧候选包不同，Android 拒绝覆盖安装（`INSTALL_FAILED_UPDATE_INCOMPATIBLE`）。
- 影响与原因。装过旧候选包的测试设备第一次安装持久密钥签名的 APK 时失败。之后的候选包证书相同，versionCode 递增，可以直接覆盖升级。
- 决定与规避。不修：旧包本来就互不兼容，无法补救。先卸载旧候选包（`adb uninstall app.mobe.mobile` 或在系统设置中卸载）再安装一次；卸载会清掉该应用的本地数据，需要重新配对。密钥按 owner 裁定不做备份，丢失后同样需要所有设备卸载一次。
- 负责人。移动端打包维护者。

## KP-474 Windows 套件 harness 自测偶发缺少 `worker-cleanup`

- 现象。`tests/tooling/isolation/windows/test_windows_suite_harness.py::test_shutdown_records_pytest_cleanup_and_a_worker_waiting_for_execnet` 在 gate pytest (1) 偶发失败：worker 关停记录只有 `worker-sessionfinish`、`worker-unconfigure`，缺 `worker-cleanup`（#1431 的 run 50595111368 第 1 次尝试，重跑通过；#1445 head b93d006206 再次出现）。两个 PR 都没改该 harness。
- 原因（实测）。探针把泄漏计时设为 2 秒，从 worker 的 sessionfinish 开始计。`worker-unconfigure` 与 `worker-cleanup` 之间，pytest 8.4 的 unraisableexception 清理对 worker 整个堆（根 conftest 的导入）做 5 次 `gc.collect()`。本机实测这段间隔约 0.34 秒，对 worker 做 cProfile 只见这 5 次 GC；CI 负载下超过 2 秒，计时先到，worker 以 97 退出，`worker-cleanup` 没写出。harness 本身的行为正确，只是测试的时间预算没有覆盖 pytest 自己的清理。
- 修复。探针以 `-p no:unraisableexception` 运行，窗口里不再有全量 GC。探针还让 worker 在 unconfigure 之后开始的每次全量 GC 多花 0.5 秒，使竞态每次都朝同一方向判定：插件开着时 5 次 GC 至少 2.5 秒，测试每次失败（与 CI 相同的断言），关掉后每次通过。
- 负责人。测试基础设施维护者。

## KP-475 `import_module` 规则改写无空格相对导入 `from .import <name>` 时抛出未捕获的 `CSTValidationError`

- 现象。对父包执行 `import_module` 规则（如 `mobe.daemon` → `mobe.kernel`）且目标文件含无空格相对导入 `from .import contracts` 时，`_FilePlanner._rebase_from`（`scripts/refactor/transforms/imports.py`）在把 `module=None` 替换为非空模块节点时保留了原有的空 `whitespace_before_import`，触发 LibCST 抛出未捕获的 `CSTValidationError: Must have at least one space before import.`。
- 影响。如果仓库中存在无空格的 `from .import <name>`（或 `from ..import <name>`）且命中 `import_module` 改写规则，refactor 工具会直接崩溃而非返回可诊断的拒绝或完成改写。该问题早于 `ci/refactor-import-prefilter-2` 分支即已在 `origin/dev` 存在。
- 规避。在目标源码的相对导入的点与 `import` 之间补一个空格（`from . import contracts`），符合 PEP 8 / Ruff 格式化约定即可正常改写。
- 决定。本 PR 不修（not fixed in this PR）。`ci/refactor-import-prefilter-2` 只优化 prefilter 并以与 `origin/dev` 字节等价为约束；在 `tests/tooling/refactor/transforms/prefilter/test_statement_shape_prefilter.py` 增加 `pytest.raises(cst.CSTValidationError)` 行为钉（pin）固定当前行为，留待后续 refactor planner 专项修复。
- 依据。2026-12-20 独立对抗性复核在 `origin/dev`（`62737e6619`）与候选分支上对 `src/mobe/daemon/core/f0.py`（`from .import contracts`）运行 `import_module`（`mobe.daemon` → `mobe.kernel`），两端均抛出完全相同的 `libcst._nodes.base.CSTValidationError: Must have at least one space before import.`。
- 负责人。core-boundary line（core-boundary 线）。

## KP-476 自由线程 Python（3.14t）上 daemon 导入 eclipse-zenoh 后重新开启 GIL，actor handler 仍然串行

- 现象。在 CPython 3.14t（free-threading build）上，`eclipse-zenoh` 1.9.0 至最新 1.10.2 只发布 `cp39-abi3` wheel，没有 cp314t；从源码构建的模块也没有声明 `gil_used = false`。daemon 导入链 `mobe.core.app.daemon_wiring` → … → `domain.cells.actor.registry` → … → `edge.adapters.transport.transport.zenoh.config` 会 `import zenoh`，解释器打印 `RuntimeWarning: The global interpreter lock (GIL) has been enabled to load module 'zenoh.zenoh'`，此后 `sys._is_gil_enabled()` 为 True。daemon 实际要打开 zenoh 会话，所以改成延迟导入也解决不了。
- 影响。在 3.14t 上运行的 daemon 与 3.12 一样，actor 的 Python handler 仍排队等 GIL，得不到并行收益。另外 3.14t 没有产品构建路径：editable 构建（`MOBE_BUILD_NATIVE=1 uv sync`）与 wheel 只产出 `cp312-abi3`，并按设计拒绝自由线程解释器（`NativeEngineError`）；只有 `scripts/build/build_native_engine.sh --free-threaded` 能编出 `actors.cpython-314t-darwin.so`。依赖侧，`pycrdt` 0.14.9（最新 0.14.13 也一样）没有 cp314t wheel，其源码在仓库钉定的 Rust 1.93.1 上编译失败（`E0658`），在 1.95.0 上成功。
- 规避。不要在 3.14t 上运行 daemon，继续使用 GIL 构建的 CPython ≥ 3.12。`PYTHON_GIL=0` 会强行关掉 zenoh 要求的 GIL，zenoh 的 Python 绑定未在自由线程下验证过，不得在生产使用。
- 决定。暂不排期（t1rd，2026-12-20）。先做 daemon 并发线中的锁范围工作。
- 重启条件。eclipse-zenoh 发布 cp314t wheel，且模块声明不需要 GIL。
- 重启后的步骤。
  1. 修复下文三个只在无 GIL 下出现的时序失败。即使不迁移到 3.14t，它们在有 GIL 时也只是靠调度通过。
  2. 为 editable 构建与 wheel 增加 cp314t（按版本、非 abi3）产物路径；处理 pycrdt 的 wheel 或 Rust 版本问题。
  3. 加一个在 3.14t、`PYTHON_GIL=0` 下运行 actor 测试与 conformance 全套的可选 CI 任务，然后在 Linux、Windows 和 adapter extras 上重复探查（本次仅 macOS arm64 的 `--extra test`，其余为 UNKNOWN）。
- 依据。2026-12-20 在 `origin/dev` `c879ef4cd2` 上，于 macOS arm64（Apple M3 Ultra）用 CPython 3.14.4t 与 3.12.13 实测：
  - 原生引擎：用 `build_native_engine.sh --free-threaded --conformance` 构建，导入 `mobe._core.actors` 后 GIL 保持关闭（`gil_used=false` 声明成立）。conformance 套件直接在 3.14t 上运行 `--actor-backend=native`，会话结束时 GIL 仍关闭，连续 3 次 `CONFORMANCE VERDICT: PASS`，各 423/423（含 FREE-01、FREE-02）。
  - 并发基准：N 个原生引擎 actor，每条消息运行约 5 ms 纯 Python CPU 循环，每个 actor 200 条消息。N=16 时，3.12 为 19.53 s（0.76×，完全串行），3.14t 无 GIL 为 2.82 s（5.71×），3.14t 导入 zenoh 后为 22.61 s（0.70×）。普通 `threading.Thread` 对照在 3.14t 无 GIL 下为 6.32×，引擎没有额外串行。基准运行时机器负载均值 44–55，加速比可能偏低。
  - `tests/` actor 焦点集（1036 例）：3.14t 默认模式下 conftest 加载 zenoh，GIL 为开，结果与 3.12 一致（另有只在 `-n 8` 高负载下出现、单独重跑 5/5 通过的偶发失败）。强制 `PYTHON_GIL=0` 时，以下三个用例只在无 GIL 下失败（各单独重跑 5 次；3.12、3.14t+`PYTHON_GIL=1`、3.14t 默认下均 5/5 通过）：
    - `tests/daemon/harnesses/actors/authority/lifecycle/test_lifecycle.py::test_explicit_start_revives_failed`：0/5 通过。`ManagedHarnessRuntime.start()` 返回 True 后，`status()[0]["running"]` 立即读到 False；单独探针显示 `state` 已为 None，约 1.5 ms 后 `running` 才变为 True。推断：回复在两次 projection 发布之间送达调用方，具体发布位置未定位。
    - `tests/daemon/harnesses/actors/authority/settlement/test_settlement.py::test_dispatch_completion_lost_with_generation_is_replayed_without_reenqueue`：2/5 通过，`enqueue_entered.wait(1.0)` 超时。
    - `tests/daemon/harnesses/actors/authority/settlement/test_settlement.py::test_held_completion_beyond_old_deadline_keeps_single_claim_and_custody`：1/5 通过，`completion_admitted.wait(5.0)` 超时。
  - 隔离 home（`MOBE_NETWORK_ISOLATED=1`）中的 daemon 冒烟：在 3.14t 上启动、`daemon status`、发送与投递确认（`fetched/ACK_RECEIVED`）均正常，前台 `daemon run` 的 stderr 出现上述 GIL 警告。
  - 依赖导入探针：其余依赖（cffi、cryptography、httptools、pydantic-core、PyYAML、rpds-py、charset-normalizer 有 cp314t wheel；mcp、fastapi、uvicorn、httpx、lark-oapi 等为纯 Python）逐个单独导入后 GIL 保持关闭。
- 负责人。daemon 并发线（daemon-concurrency）；重启条件满足前不投入。

## KP-477 E2E-001 本地诊断重启时丢失启动端点

- 现象与影响。2026-12-21 在 macOS 的隔离目录执行 `uv run --frozen --no-sync python contract/e2e/run-two-machine-roundtrip.py --local`。在 `a512278fd` 和 `27339d3a1` 上，第一阶段请求、回复和确认完成，第二阶段检查监听端点时都得到动态端口，无法继续验证重启后的往返。与 KP-444 的组织成员准备失败分属不同阶段。
- 依据。[`run_local`](../../contract/e2e/_two_machine/local.py) 只在首次启动传入 `--listen` 与 `--connect`，重启时调用两次无参数的 `start()`。[启动器](../../src/mobe/cli/commands/common/daemon_start.py) 只在本次启动应用这两个参数。测试进程没有在下一次启动提供原端点，断言仍要求沿用首次端点。
- 规避与决定。仅限排查时在隔离测试进程中把首轮分配的两端地址分别放入每次启动的 `MOBE_ZENOH_LISTEN` 和 `MOBE_ZENOH_CONNECT`。两版按此方式保留原端点与消息断言，两个阶段都通过。原脚本仍记 FAIL，Docker 跨网络未验。由 E2E-001 夹具维护者跟进每次重新传入端点，保留产品单次启动语义。

## KP-478 API key 认证的 Claude 成员不加载 Channel，收件箱消息唤醒不了它

- 现象。Claude 成员以 API key 认证（native 配置的 `apiKeyHelper` 或 `ANTHROPIC_*`，不是 claude.ai OAuth 登录）启动时，Claude Code 2.1.353 在 TUI 打印 `--dangerously-load-development-channels ignored (server:mobe)` 与 `Channels are not currently available`。之后发给该 Agent 的消息被 daemon 接收（`mobe message send` 返回 `accepted:true`），但成员不开始回合；在 TUI 内直接输入的回合正常运行。
- 影响。以 API key 认证运行的 Claude 成员（含主 Agent）只能由附着在 TUI 的人驱动，mobe 消息、GUI 对话与 PAC 派单都唤醒不了它。OAuth 登录的成员不受影响（E2E-008 正因此使用专用 OAuth 登录 `~/.claude-ci`，模型凭据另走 DeepSeek 环境映射）。
- 规避。需要经消息驱动的 Claude 成员使用 claude.ai OAuth 登录；或改用 Pi / Codex 成员。
- 决定。待测。主 Agent 在真实 OAuth 登录下经消息唤醒并执行 mobe 命令的路径尚未实测（#1530 的 E2E 只覆盖受控假模型 + TUI 输入）。
- 依据。2026-12-21 在隔离 home（`MOBE_NETWORK_ISOLATED=1`）中，以本地假 Anthropic Messages 端点与假 key 启动主 Agent 的 Claude 成员：TUI 出现上述两行；`mobe message send --from user:u.… --to mobe` 投递成功后 40 s 内假端点未收到任何回合请求；在 TUI 输入后假端点立即收到回合请求，成员执行 `mobe version --json` 与 `mobe agent list --json` 并把结果送回会话。
- 负责人。main-agent 线（#1530）。

## KP-479 成员通道重放测试在 CI 偶发 Member report refused，macOS 本机 xdist 下稳定失败

- 现象。`tests/daemon/harnesses/interactive/member_channel/test_end_replay.py::test_replay_after_process_reconstruction_preserves_completed_receipts` 在 CI 偶发失败，报 `DaemonUnavailableError`，消息为 `Member report refused`；同一提交重跑通过。另有一个本机现象，是否同源未定：macOS（arm64，Python 3.12.13）上用 `pytest -n 1` 或更多 worker 跑该文件时，四个测试（本测试与 `test_one_handler_request_and_one_consumer_record_across_recovery` 的三个参数）都在 `_generation` 的 `parent.recv()` 处报 `EOFError`：`spawn` 子进程在送回 epoch 前退出，且其 stderr 未出现在 pytest 输出里；不加 `-n` 串行跑全部通过。
- 影响。只影响测试结果：CI 的 pytest 分片偶发变红，需要重跑；本机按 xdist 跑 `tests/daemon/harnesses/interactive` 时这四个测试必然失败，容易被误判为改动引入的回归。没有观察到产品行为变化。
- 规避。CI 失败时重跑该分片；本机核对该文件时不加 `-n` 单独运行（`uv run pytest tests/daemon/harnesses/interactive/member_channel/test_end_replay.py`）。
- 决定。暂不修，待查。先确定 CI 中 `Member report refused` 的拒绝来源（哪条准入判定拒了重建后的成员报告），以及 macOS xdist 下 spawn 子进程为何在启动阶段退出。
- 依据。
  - CI：#1536 的 run 50662295699 第 1 次尝试，pytest (3) 分片失败于本测试，报 `DaemonUnavailableError`（Member report refused）；第 2 次尝试四个 pytest 分片全部通过（main-agent 线 2026-12-20 记录）。
  - 本机，2026-12-20：#1530 的焦点集合（`tests/daemon/harnesses/codex`、`tests/daemon/harnesses/interactive` 等，`-n 4`）中本测试失败，未带该改动的基线上同样失败。当时未保存错误文本，也未清空 `CLAUDE_*` 环境变量。
  - 本机复跑，2026-12-21，`dev` `dc350f9c404d`，已清空 `CLAUDE_*`/`ANTHROPIC_*`/`MOBE_*`/`HARNESS_*` 与代理变量：
    - 不加 `-n` 单独跑该文件 5 次：每次 4 passed；`member_channel` 目录：45 passed。
    - `-n 4` 跑 `member_channel` 目录：4 failed，41 passed；`-n 1` 跑该文件：4 failed，`EOFError`。
    - 未复现 `Member report refused`。
- 负责人。待 HQ 指派；main-agent 线（#1522）登记。

## KP-481 同一设备的两份副本同时更新纯文本设备记录时，内容可能拼接

- 现象与影响。两份副本（例如复制的 home）以同一设备编号同时改写自己的设备记录时，按字符合并的结果可能不是任何一方写入的内容，时间戳可能无效，记录会被标为 `invalid-device-record`，或者能解析但字段混合。不同设备写各自的记录，不受影响。
- 依据。[两台设备上的复现](../notes/orgfs-device-race-2026-12-20/README.md#两台设备上的复现)在 `29d1a1116`（写纯文本）上两轮均为 FAIL。
- 决定。暂不修。#1323、#1500 改写整值 JSON 可以避免，但 v0.5.6.2 会拒绝这种文档，看不到写入方设备（#1675）。能读两种文档的版本成为最低支持稳定版后恢复写整值，见 [d-device-record-format](decisions.md#d-device-record-format)。已是整值的记录继续受保护。
- 负责人。组织与 OrgFS 线（恢复写整值见 #1735）。

## KP-480 Codex 升级后写出新的自有文件，native 根允许清单不认识，Codex 成员停止后无法再启动

- 现象。`src/mobe/core/edge/adapters/harness/codex/native_env.py` 按名字核对 Codex native 根，未知文件一律拒绝。Codex 升级后若写出新的运行时文件，成员跑过一轮再停止，下次启动就报 `AGENT_HOME_ACCESS_FAILED`。同类问题已出现两次：0.171 的 `session_index.jsonl`（KP-310、#516），0.178.0 的 `turn_metadata_<n>.sqlite` 与 macOS 的 `tmp/arg0-macos/`（#1663）。
- 影响。升级 Codex 后，已有 Codex 成员可能在停止后无法重新启动。目前只有用户遇到报错时才会发现。
- 规避。升级 Codex 后，在隔离的 `MOBE_HOME`、`HOME`、`CODEX_HOME` 中用真实 Codex 跑一轮，再执行 `mobe agent stop` 与 `mobe agent start`；若被拒，核对报错的文件，确认是 Codex 自有的运行时文件后再按精确名字加入清单。
- 决定。待定版本来源。仓库里没有随 Codex 升级而变的版本记录：打包的 `migration-support-matrix.json` 只有 `0.155.1`，它记录迁移证据，不代表用户或 CI 使用的版本；CI 与安装脚本也不固定 Codex 版本。用它钉测试不会在升级时失败，所以没有添加这种测试。等有了可依据的版本来源，再加测试：版本变动时失败，并提示重新核对这些文件。
- 依据。2026-12-21 在 macOS 隔离 home 中用真实 codex-cli 0.178.0 与本地假模型端点实测。修复前，跑一轮后停止再启动，报 `unprojected personality item turn_metadata_1.sqlite-wal`；修复后，同一 home 不作清理即可重启并再跑一轮，放入未知的 `turn_notes_1.sqlite` 仍被拒绝。Linux 与 Windows 上的 0.178.0 未测。
- 负责人。main-agent 线（#1663）。
- 补充（2026-12-24，#2577、#2584）。同类问题第三次出现：Codex 0.144.4 首次启动时写 `.personality_migration`（3 字节，`v1` 加换行），成员停止后无法再启动。0.5.6.2 也这样。#2584 按精确名字放行了这个文件。
  - 没有 #2584 时，把 Codex 升级到 0.180.0 救不回已经卡住的成员，因为文件还在。有 #2584 时，同样的成员用 0.144.4 和 0.180.0 都能再启动，不用清理目录（macOS 实测，本机模型替身，各 1 次）。
  - 用 0.178.0 或 0.180.0 新建的成员不写这个文件，不受影响（macOS 实测）。
- 涉及的版本。以下只查了 Linux 发布包里的帮助和字符串，没有逐个启动成员。
  - `app-server --stdio` 最早出现在 0.136.0，0.135.0 的帮助里没有。mobe 启动 Codex 固定带这个参数，更早的版本不能用。
  - `.personality_migration` 这个名字在查过的 0.136.0、0.137.0、0.138.0、0.141.0、0.144.6 里都有；在查过的 0.145.0、0.146.0、0.147.0、0.152.0、0.161.0 里都没有。
- 仍会卡住：Codex 降级（#2578）。成员由 0.180.0 建立并说过话，换成 0.144.4 后第一次启动成功，同时写出 `.personality_migration` 和 `config.toml`（26 字节，`personality = "pragmatic"` 加换行）；停止后再启动，因 `config.toml` 被拒，报 `AGENT_HOME_ACCESS_FAILED`，重启 daemon 也不会恢复。Linux 实测 1 次，带 #2584。推断由 0.145.0 或更新的版本降到 0.136.0–0.144.6 都会这样，其他组合没有测。
- 「更早的 Codex 建成员，再升级到会写这个文件的版本」在 mobe 能用的版本里预计走不到：能用的最旧版本 0.136.0 已含这个名字。依据是程序里的字符串，不是实跑。
- 仍会卡住：用过一次太旧的 Codex（#2578）。0.93.0 不认识 `--stdio`，启动失败，并留下 `tmp/path/codex-arg0<随机字符>/applypatch` 链接；换成 0.144.4 后仍被拒（`unauthorized symbolic link`）。Linux 实测 1 次。
- 补充（2026-12-25，#2903、#2908）。Codex 停止后，`tmp/arg0*` 里指向自己程序的链接还在。更新 Codex 使程序路径改变后，这些链接指着旧版本，mobe 拒绝启动；只重启 mobe 服务，一直开着的终端 Agent 也会起不来。用脚本包装的 `codex` 同理。#2908 不再核对这些固定名字的链接指向哪里。
  - 实测（Linux 虚拟机，真 Codex 0.171.0 更新到 0.177.3，本机模型替身）：修复前两个终端 Agent 被拒绝，换上带修复的包后都能手动启动。
  - 没有测：更新后真重启电脑；旧版本目录整个移走（只有用例）；Windows。
- 没有测：成员搬到新目录；macOS 和 Windows 上的 Codex 降级。

## KP-482 永久删除受保护目录中自己的文档时，本机成功而其他设备拒绝，此后本机的目录改动不再到达

- 现象。成员在组织目录空间里永久删除自己名下的受保护文档（例如 `directory/people/<成员>/` 下的文件），本机返回成功，文档消失；其他设备以 `protected-key-deleted` 拒绝这次目录更新，仍保留原文档。写入方没有收到错误。
- 影响。各设备的内容从此不同。该成员的设备随后对同一空间目录所做的改动，在其他设备上停在等待依赖，新建的无关文件也看不到。普通删除不受影响。
- 规避。对受保护目录中的文档只用普通删除，不要用永久删除。已经发生后的恢复办法尚未验证。
- 决定。暂不修。组织 Agent 清单的设计改用普通删除，不依赖永久删除（[设计](../design/org-agent-list-from-cells-2026-12-21.md) §2.3）。修复方向是本机先按同一规则拒绝，使两边判断一致。
- 依据。2026-12-21 在内存中的多个 `LocalOrgFs` 节点上直接传递更新实测：永久删除后，对端对目录更新返回 `protected-key-deleted`，下一次目录更新返回 `Pending dependency`；对照的普通删除及其后的写入都被接受。规则见 `src/mobe/core/edge/adapters/storage/replicated_spaces/membership/admission.py` 的 `_tree`；本地检查 `membership/policy.py` 的 `local_write_error` 没有对应条件。两个真实 daemon 之间的完整同步未测。
- 负责人。OrgFS 存储线；未指派具体执行人。

## KP-483 网页启动时网络变化，侧栏暂时没有组织入口

- 现象与影响。打开已登录测试账号的网页时，Chrome 报 `net::ERR_NETWORK_CHANGED`，首次 `onboarding.status` 失败。其他请求恢复后，侧栏仍没有当前组织入口，无法由该入口进入邀请页。另一次在申请端额外等待 40 秒仍未看到入口。已存在的组织、成员关系及原私聊可在恢复后读回。
- 规避。打开「我的账号 → 用户设置 → 刷新账号状态」，确认原账号和组织后再操作。也可重新打开网页。不必新建同名组织、重发邀请或重新入组。
- 决定。待测。账号状态未确认时继续隐藏组织操作。保留手动读取，不自动登录或重放请求。网络变化来源、其他浏览器和安装包尚未验证。
- 依据。2026-12-21 的 [#1281 双端复查](../notes/invite-mailbox-limit-1281-2026-12-21/integration.md) 使用 `e5457d09a` 与 Chrome 159。管理端一次手动重读恢复，双方重开后可核对原会话。账号观察见 `gui/src/features/account/impl/connected-account-actions.ts`，组织入口的账号条件见 `gui/src/app/shell/Shell.tsx`。
- 负责人。jjkysy。

## KP-484 Tailnet 设备丢弃测试的回环 TLS 等待太短，CI 偶发失败

- 现象。2026-12-21，#1727 的 PR gate `50790492179`、pytest (1) 作业 `156741336446` 中，`tests/identity/devices/tailnet/discard/test_eligibility.py::test_discard_refusal_keeps_original_operation_recoverable[success]` 在 `w.enroll(h)` 处报 `TransportClientError: AUTHORITY_UNAVAILABLE`，抛出点是客户端 TLS 握手（`user/device/client/http.py:350`）。该分片 1 项失败、10,640 项通过。#1727 不改 Python 文件。与 KP-459 同文件，但用例和错误都不同。
- 影响。偶发使 pytest 分片和 `gate` 失败，未发现产品影响。
- 规避。确认是同一用例、同一错误后，只重跑失败的分片。
- 决定。已修复（只改测试，#2071，unreleased (dev)）。服务端相关用例的首次连接和握手放宽到 2 秒，后续连接默认等 2 秒；客户端连接和握手放宽到 5 秒，读写仍为 1 秒。保留原断言。
- 依据。首次 TCP 连接后延迟 0.7 秒再握手，旧服务端握手超时；第二次 TCP 连接前延迟 0.7 秒，旧服务端等不到连接；服务端建 TLS 上下文前延迟 1.2 秒，旧客户端握手超时。放宽对应等待后均通过。原 CI 慢在哪一步、实际等了多久仍未知。
- 负责人。Tailnet 凭据维护者（#1759）。

## KP-485 旧组织升级脚本无法读回目录或完成 Agent 消息往返

- 现象。2026-12-22，macOS arm64。运行 `contract/e2e/run-tailcat-cycle-upgrade.py --nodes 2`，两个节点都完成迁移，随后查询目录超时。另在候选上记录原命令的错误，`org network group-cycle-upgrade` 返回 `INVALID_ARGUMENT` 并提示迁移旧组织键。三节点加 `--lease` 时，第三个节点上线前的测试消息进入队列，两端转发报告就绪，接收端未观察到该消息。发送结果为 `target-not-visible`，解析原因为 `actor-unknown`。另一个脚本 `run-tailcat-membership-hardening.py` 通过离线固定权威、迁移及无效行检查后也等不到消息，候选上追加观察为 `target-not-visible`。
- 影响。上述脚本无法证明升级后目录、Agent 通信与后续租约、撤销步骤通过。真实升级用户是否遇到同样问题待核实。
- 规避。可分别用 E2E-025 验证新邀请入组及双向文件读写，用 `TestRealAuthorityOutageLeaseExpiry` 验证断联时真实租约到期。旧组织仍需按[迁移指南](../guides/migration-org-identity.md)单独核对。
- 决定。待核实两套脚本生成的旧组织键和 Agent 目标是否符合当前选择及投递规则。保留原脚本和失败结果，暂不改动旧组织选择、投递或身份校验。
- 依据。#1831 的[复测记录](../notes/verified-roster-1281-2026-12-22/README.md)。基线 `b7af27856` 和候选 `d805ac664` 三项均失败，失败步骤分别相同。
- 负责人。jjkysy 记录及跟踪复现。

## KP-486 发给另一节点上已创建但未启动的 agent，消息一直留在发送端

- 现象。两个隔离 daemon 经 loopback 相连，各自执行 `agent create`，左侧向右侧的 agent 发送消息。`message send` 返回 `target-not-visible`，投递项为 `actor-unknown`，发送端记录 `outbox.offline_hold`，等待 100 秒仍未投递。`contract/e2e/run-dual-instance-roundtrip.py` 因此失败。
- 影响。发往其他节点上从未启动过的 agent 的消息。两个节点互相可见，链路正常。该脚本不在 `contract/run-all.sh` 中，CI 不会发现。
- 规避。先在目标节点启动该 agent。已启动的 agent 会公告自己。
- 决定。待修。脚本的意图正确：daemon 持有 inbox，已创建且有 cell 的 agent 应能收到消息。2026-12-24 起改由[对话文件设计](../design/conversation-files-2026-12-24.md)（#2635）解决：Agent 对话在 C4 改用对话文件，验收中有“发给已创建、从未启动的 Agent”一项。旧的逐条投递不再单独修补，原定的 agent 列表切片 S6 取消。C4 完成前现象仍在。
- 依据。2026-12-22 在 `dev` 的 `b7af27856d` 与 `intg/zenoh-rust` 上用默认 Python transport 复现，发送结果相同，因此与 Rust transport 无关。100 秒的等待只在后者上测过。发送端以目标的 actor liveliness 判断可达，而该公告只在启动 harness 时由 `lifecycle_ops.py` 的 `_lifecycle_spec` 声明。
- 负责人。对话文件线。

## KP-487 测试遍历 `tests/` 或未跟踪文件时读到其他用例刚删除的临时 probe 目录，报 `FileNotFoundError`

- 决定：已修复（只改测试与 CI 检查，unreleased (dev)）

- 现象与影响。2026-12-22，#1859 的 gate 中 pytest (4) 两次失败（已核对运行 `50902934544` 的日志）。失败用例 `tests/tooling/ci/windows/registries/test_markers.py::test_the_suite_uses_the_marker_widely_enough_to_make_the_gate_meaningful` 在读取 `tests/windows-suite-probe-*/conftest.py` 时报 `FileNotFoundError`。只影响测试，产品不受影响。
- 机理。三个自测在 `tests/` 下直接建临时 probe 目录，结束时删除：`test_windows_suite_harness.py`（`windows-suite-probe-`）、`test_fd_hygiene_collection.py`（`fd-guard-probe-`）、`test_daemon_application_test_cleanup.py`（`appclose-probe-`）。probe 必须加载真实的根 `conftest.py`，所以不能移到 `tmp_path`。另有七处扫描会读到这些目录：Windows 标记检查与标记计数（`rglob`），改名契约的 `_live_python_files` 与代码路径检查（`rglob`，原先只跳过 `windows-suite-probe-`），旧名检查 `scripts/verify/check_mobe_merge_residuals.py` 与两项签名策略扫描（`git ls-files --others` 列出未跟踪文件），以及异常处理绑定检查（`rglob`）。另一个 worker 同时删掉 probe 时，已列出的文件就读不到了。
- 修复。新增 `scripts/ci/probe_dirs.py`：`PROBE_DIR_PREFIXES` 列出三个前缀，`is_probe_path` 判断仓库路径是否在 `tests/` 下一层的 probe 目录里，`files_under` 用 `os.walk` 遍历并在进入 probe 目录之前把它去掉。七处扫描都改用它。更深层的同名目录与同名文件照常扫描。
- 复现与验证（macOS arm64）。新的标记检查用例修复前失败、修复后通过；旧名检查的新用例用 dev 上的脚本失败、修复后通过。压力复现：另一线程不停地建、删 probe 目录，20 秒内旧遍历 58 次中 52 次报 `FileNotFoundError`，新遍历 51 次中 0 次。三个建 probe 的自测与全部读取方并行跑：修复前改名契约三项因读不到 `fd-guard-probe-*`、`appclose-probe-*` 下的文件而失败，修复后通过。
- 今后。新增在 `tests/` 下建临时目录的自测，须把前缀加入 `PROBE_DIR_PREFIXES`。

## KP-488 主 Agent 的 Codex 无人值守时，危险命令的审批请求一律被拒绝

- 现象。主 Agent 的 Codex 会话没有沙箱（#1652），但仍以 `on-request` 审批策略运行。Codex 判为危险的命令（如 `rm -f`、`rm -rf`）和命中 `prompt` 执行规则的命令会先请求审批。headless 会话由 mobe 应答，一律回 `decline`：命令不执行，回合仍以 `is_error=false` 结束，mobe 不另作提示。普通 `rm` 与 `printf` 不请求审批，直接执行。
- 影响。用户在对话里已同意，主 Agent 在无人值守时仍可能做不成这类操作。反过来，这个拒绝也不是可靠的保护：不带 `-f` 的 `rm` 照常删除。交互会话由 Codex 自己的界面询问，不走这条路径。
- 规避。需要执行这类命令时，由用户在自己的终端运行，或在交互会话里批准。
- 决定。暂不修，也不加提示（负责人裁定，协调者 2026-12-22 转达）。授权相关的操作以后统一设计，不只适配 Codex，等产品用户流程，见 [ROADMAP G8](../../ROADMAP.md)。
- 依据。2026-12-22 在 dev `33f86940d81da0ed64ec7857588f8faf212a067a`、macOS 上，用真实 codex-cli 0.178.0、本地假模型和隔离 home 实测 headless app-server：三次运行共 4 个审批请求，全部是 `item/commandExecution/requestApproval`，全部被拒绝，`rm -f` 的目标文件都还在。应答代码在 `src/mobe/core/edge/adapters/harness/codex/native_env.py` 的 `_server_request_response`。真实模型、交互界面、额外权限与 MCP 的各分支、其他平台和其他 Codex 版本未测（UNKNOWN）。
- 负责人。main-agent 线；统一设计归 ROADMAP G8。

## KP-489 耗时长的入网操作可能被 daemon 自己中断

- 现象。`forwarding-sidecar-io` 一次只处理一条命令，边车也逐条处理（`dm-roster` 除外）。兑换邀请等远程操作进行时，`status` 在 12 秒后超时。连续 3 次后 supervisor 以 `status-unreachable` 关闭并重启边车，正在进行的操作随之失败。替身边车下，期限 65 秒的兑换在约 50 秒时失败。
- 影响。持续约 36 秒以上的兑换邀请、确认邀请等操作。通常几秒内完成的操作不受影响。真实入网是否发生过未知。
- 规避。重新执行加入命令。
- 决定。待测。先用真实边车和慢速授权设备复现，再单独设计长操作并行（#1887）。
- 依据。#1754 的[实测记录](../notes/sidecar-reply-dispatch-2026-12-22/README.md)与[设计](../design/sidecar-reply-dispatch-2026-12-22.md)第 2 节。
- 负责人。待定。

## KP-490 pycrdt 0.14.9 的订阅绑定创建线程，随共享类型对象在别的线程上释放时会泄漏并继续触发

- 现象。`Map.observe` 返回的 `Subscription` 只能由创建它的线程处理。持有它的是 `Map` 包装对象（`_subscriptions`），所以只丢掉返回值不会取消订阅，在同一线程上也一样。包装对象在创建线程上释放时，订阅正常结束；在另一个线程上释放时，订阅泄漏，回调继续触发，Python 报告一条无法抛出的 `RuntimeError: ... is unsendable, but is being dropped on another thread`。在另一个线程上调用 `unobserve` 会在 Rust 侧 panic。在另一个线程上写文档没有问题，回调照常执行。
- 影响。订阅若跟随 `Doc` 实例保存，就会泄漏：读线程装入文档，space 线程淘汰或更换实例。测试仍会通过，只多出 `PytestUnraisableExceptionWarning`。
- 规避。只在一次修改的前后订阅，并在同一线程、同一次调用内用 `unobserve` 取消。`BlockJournal.recording` 是产品代码中唯一的订阅处；它必须放在事务之外，因为事件在事务结束时才发出。
- 决定。不修，属于上游限制。升级 pycrdt 时用下面的脚本重新核对。
- 依据。2026-12-22 在 pycrdt 0.14.9、Python 3.12、macOS arm64 上实测，只对这个版本成立。最小复现：

  ```python
  import sys, threading
  from pycrdt import Doc, Map

  sys.unraisablehook = lambda args: print("unraisable:", args.exc_value)

  def elsewhere(work):
      thread = threading.Thread(target=work)
      thread.start()
      thread.join()

  doc, hits = Doc(), []
  held = [doc.get("blocks", type=Map)]
  held[0].observe(lambda event: hits.append(list(event.keys)))
  elsewhere(held.clear)
  doc.get("blocks", type=Map)["a"] = "1"
  print("fires after the release:", hits)

  blocks = doc.get("blocks", type=Map)
  subscription = blocks.observe(lambda event: None)
  elsewhere(lambda: blocks.unobserve(subscription))
  ```

  第一段打印 `unraisable: ...` 和 `[['a']]`；把 `elsewhere(held.clear)` 换成 `held.clear()`，两者都不出现。第二段在线程里抛出 `PanicException`。守卫测试是 `tests/daemon/orgfs/block_journal/test_threads.py`。
- 负责人。OrgFS 存储维护者（#1667）。

## KP-491 机器标识缺失时，复制的 home 发现不了，或误换一次身份

- 现象。机器标识指 Linux 的 machine-id、macOS 的 IOPlatformUUID、Windows 的 MachineGuid。没有标识时用主机名和网卡算出的备用值。
  1. 漏检：home 从有标识的机器复制到没有标识的机器（例如容器），只记一条警告，不更换设备和用户密钥。
  2. 误换：机器原来没有标识，后来有了，同时又改过主机名或网卡。存储的备用值与本机现在算出的不同，按另一台机器处理，更换一次设备密钥。用户签名密钥下次登录时换新，原私钥无法找回；加密密钥会停在隔离状态。
- 影响。第 1 项影响把 home 复制进容器或精简系统的用户。第 2 项需要两种变化同时发生，预计少见，没有统计。
- 附带影响。更换身份后设备编号改变，但 Agent 登记记录里的设备（`machine`）在创建时写入，读代码没有找到更新它的地方。cell 里的 `agent.device` 取自这条记录，因此会继续写旧编号，其他成员的组织清单可能把 Agent 对应到旧设备。依据是读代码，没有实测（2026-12-23，见 #1937 的评论）。
- 规避。不要复制正在使用的 home，另一台机器用新的 home 登录。第 2 项可在改主机名或网卡之前，先让 daemon 在有标识的状态下启动一次。
- 决定。已接受。第 1 项不能简单收紧：同一台 Linux 机器的标识文件也可能一时为空，误换会丢失签名私钥。等 #1938 让被隔离的密钥可以恢复后，再考虑收紧。
- 如何辨认。更换时日志有一行 `machine identity replaced` 或 `machine identity quarantined`，写明新旧来源类型，不含标识值。
- 依据。#1937 的协调者裁定，见[决策](decisions.md#d-machine-identity-unknown)。读代码与单元测试得出，没有在真实容器中复现。
- 负责人。#1937、#1938 的负责线。

## KP-492 隔离契约检查缺少状态刷新器所需的 actor_host

- 已修复（unreleased (dev)，#3418）。2026-12-30 在 `6caef5f7` 复现后，为状态刷新场景单独创建原生 actor host。正常完成或取快照时中断，均先关闭刷新器再关闭运行环境。两条回归先失败后通过，整套 `./contract/run-all.sh --isolated-only` 通过，HTTP、MCP 和 Python worker 三项均已执行。

修复前记录如下。

- 运行 `./contract/run-all.sh --isolated-only` 时，`exercise_status_projection` 在创建 `CoalescedRefreshAuthority` 时抛出 `TypeError`，缺少必填的 `actor_host`。生命周期场景提前退出，整套检查失败。
- 2026-12-23 在 macOS arm64 分别对照 `749cda882d` 与 `aa94d9b47d`、`e2f181eb66` 与 `9e97c88ed9`，四次均在 `contract/daemon-lifecycle/run.py` 第 145 行失败。此处未传入状态刷新器所需的参数。KP-057 另有早期同名参数缺失的记录，本次只跟踪这个构造调用。
- 可单独运行后续的 HTTP 请求、MCP 工具和 Python worker 契约检查，遗漏的状态刷新步骤仍无法验证。
- #2087 仅处理核验加入后的名册读取，保留本条失败。修复时需在状态刷新场景独立创建并收尾运行环境，再复跑整套隔离检查。
- 由 jjkysy 跟踪复测。

## KP-493 清理一个空间时，另一个空间仍在用的相同文件可能被删除

- 现象。同一台设备上的两个空间有内容完全相同的二进制文件。清理其中一个后，另一个仍列出这个文件，但显示内容未到，读取失败，重新启动后不恢复。
- 条件。留下的空间里，这个文件从别的设备同步而来，内容当时已因另一个空间存在于本机。之后运行 `mobe org fs purge run`，或退出组织时清理本机副本。大块更新的临时内容到期也走同样的删除，要求内容恰好相同，很少见。文本文档不受影响。
- 影响。别的在线设备还有这份内容时，下次读取会重新取回；本机是最后一份时，内容丢失。
- 规避。完整修复前不要清理空间，也不要让设备退出组织。
- 决定。部分修复，#2103 保持打开。#2138（unreleased (dev)）在删除内容之前，确认本机其他空间的文件没有用到它；各空间的目录都完好时不再误删。
- 仍会误删。另一个空间的目录缺失、成了空目录（例如磁盘没挂上），或停在未完成加入的状态时，清理空间或退出组织仍会删掉共用的内容；整个空间根目录丢失后又被重建时也可能误删。完整修复另开 PR。
- 实测。2026-12-23，同一脚本，五种目录状态各做清理和退出：#2138 之前的 dev 十种都误删；#2138 保住四种（目录完好、运行中整个根目录被移走），其余六种仍误删。Linux 上每种跑 3 次、macOS 上 1 次，结果一致。
- 依据。2026-12-23 在隔离环境用两个真实的 OrgFS 实例实测 28 例；最近一次发布的版本只核对了代码，没有运行。
- 负责人。由 agent t3b8@hq 跟踪。

## KP-494 状态目录经过用户自建的符号链接时，中途放弃的 OrgFS 加入留下删不掉的文件

- 现象。加入空间时，调用方在应答前离开，#1833 起本机会删除这次加入刚写下的空间文件。删除逻辑拒绝经过符号链接的上级目录（原因 `unsafe-ancestry`，"purge ancestor is not a real directory"），文件留下；此后加入同一空间都报 "an earlier join left files that could not be removed"。
- 可达情形。`MOBE_HOME` 不受影响：系统链接（macOS 的 `/tmp`、`/var`、`/etc`）在 OrgFS 拿到路径之前已被解析；经过用户自建链接的 `MOBE_HOME` 在初始化检查处即被拒（`unsafe-directory`）。仍可达的是 `HARNESS_STATE_DIR` 指向经过用户自建符号链接的路径：这个路径不解析，私有目录检查也接受它。
- 复现（macOS，测试脚本实测）。脚本把经过符号链接的状态目录直接交给 OrgFS（绕过上面两处检查），让临时拉取变慢，调用方先离开：删除每次都被拒，下一次加入失败。同一脚本换成真实路径后，删除成功，下一次加入成功。没有在真实 daemon 中运行。
- 影响。只在上述配置下：该空间在本机无法再加入。
- 规避。`HARNESS_STATE_DIR` 使用解析后的真实路径，不经过符号链接。
- 决定。只登记，不修。#1833 不改删除逻辑；是否放宽对链接的检查另行决定。
- 依据。#1833 的实测记录（2026-12-22）。

## KP-495 磁盘很忙时，收件箱命令会超过 2 秒时限

- 现象。`tests/daemon/outbox/ack/test_outbox_ack_or_ttl.py` 的 `test_explicit_twelve_hour_deadline_outlives_the_retry_counter_overflow[actor]` 和 `test_online_refusal_is_bounded_over_the_default_hold_window[actor]` 报 `InboxAuthorityTimeout: inbox command timed out`，等待刚过 2.000 秒，`in_flight=1`。
- 条件。macOS，负载约 8，同时运行 6 个 pytest 进程。单独运行都通过，两个用例各需 4 到 7 秒。
- 对照。2026-12-23，同样负载、交替运行：dev `5710e61055` 9 次中失败 3 次，#1807 的分支也是 9 次中失败 3 次，所以与 #1807 无关。
- 又见一次。2026-12-24，Linux，运行整个 `tests/daemon/transport` 时 1 个用例报同样的错误，`inbox:submit` 等了 2.000 秒。之后 85 次重跑没有再出现，原因 UNKNOWN。
- CI 上出现一次。nightly-full 运行 51442702832（dev `0ee44a7a8e`）的分片 4，只有 `test_explicit_twelve_hour_deadline_outlives_the_retry_counter_overflow[actor]` 失败：一次 `inbox:retry` 等满 2.000 秒，`queued=0 in_flight=1`。之前约 1648 轮都在时限内。
- 实测。2026-12-24，GitHub Linux，dev `26039d05b5`（运行 51592100672、51593938164）。普通负载 60 轮没有超时。另有程序不停写 4 GB 文件时，3 轮完整加 3 轮中断的运行里超时 66 次，主要停在数据库提交或关闭上，最慢一次提交 4.334 秒。同机同时用内存盘跑 33 轮，没有超时。
- 影响。产品用同一段提交代码和同一个时限，所以磁盘很忙时用户也会遇到。以下来自读代码：后台重试推迟一轮后自动再试；发消息会提示结果未确认，不查就重发，对方会收到两条；没有发现会丢消息的路径。
- 未知。真实用户遇到的频率。夜测那一次是否也因磁盘慢：普通负载下没有重现。
- 规避。发消息提示结果未确认时，先查对方是否收到，不要直接重发。测试失败时单独重跑。
- 决定。待排期（#2759）：先给慢提交记日志，再设计时限，不降低 `synchronous=FULL`。
- 负责人。由 agent t3b8@hq 跟踪。

## KP-496 飞书回复的确认丢失超过一小时后，重试可能再发一次

- 现象。agent 的回复已被飞书收下，但本机没有记到成功，回复仍留在 outbox。若下一次实际重试距首次成功超过一小时，飞书不再保证去重，对方可能看到两条相同的回复。
- 可达情形。飞书收下之后、本机结清之前 worker 或 daemon 退出，或电脑睡眠，一小时后才恢复；或写入追问关系持续失败超过一小时。
- 依据。以下来自读代码和文档，没有实测，也没有收到用户报告：
  - `src/mobe/core/edge/adapters/platform/lark/inbound/delivery.py` 的 `handle_delivery` 在提交前不查这条回复是否已发，发送后的任何异常都按拒绝返回，回复继续重试。
  - `src/mobe/core/edge/adapters/platform/lark/outbound/sdk.py` 的 `reply` 每次用同一个 `uuid`。飞书「回复消息」文档（2026-12-23 查阅）只保证同一 `uuid` 在一小时内至多成功一次。
  - outbox 默认保留十二小时（`src/mobe/core/domain/messaging/inbox/links/pull.py` 的 `DEFAULT_HOLD_TTL_MS`），长于一小时。
- 影响。只影响 agent 对飞书消息的回复，内容相同，不丢消息。一小时内的重试由飞书去重。主动发送不自动重试，不受影响。
- 未知。实际发生频率 UNKNOWN。
- 规避。没有可靠的规避办法；看到重复回复时忽略后一条。
- 决定。只登记，暂不改代码。更严格的防重复列为以后可选，要做时另写设计。
- 负责人。由 agent t3pd@hq 跟踪（平台接入公共接口，#2305）。

## KP-499 消息状态 fetched 容易被当成已处理

- 现象。`mobe message status` 显示 `fetched` / `ACK_RECEIVED` 时，发送方容易以为对方已经处理。它的含义是：已进入对方的收件箱，不表示已经处理。飞书回复例外：`fetched` 表示飞书已收下这条回复。
- 机理。收件方 daemon 在把消息写进收件箱的同一事务里写下这个状态，不等消息交给 Agent 进程（`src/mobe/core/domain/messaging/inbox/service/delivery/receive.py`）。
- 影响。普通消息也一样，不限于某类收件人。v0.5.6.2 与 dev 相同。消息停在收件箱里没有被处理的一种情形见 #2484。
- 规避。需要确认已处理时，看对方的回复或实际结果，不以 `fetched` 为准。
- 决定。0.5.7 不改状态含义；拆分状态归 #17。
- 依据。2026-12-24 读代码核对 v0.5.6.2 与 dev `62ba884902`。同日在隔离环境实测：v0.5.6.2 和 dev 上，普通消息都在创建后几毫秒内写成 `fetched`，约 0.5 秒后 Agent 才开始处理。Agent 停着时也立即显示 `fetched`，启动后消息才送到 Agent；停着这一种只在 dev 测过。
- 负责人。由 agent t39r@hq 登记；拆分状态由 #17 跟踪。

## KP-500 daemon 重启后，启动慢的 Agent 会挡住全部请求

- 现状。已修复：#2802，2026-12-25 合入 dev（`b5af557a91`），还没有版本标签。daemon 登记完要恢复的 Agent 就开始服务，Agent 和适配器在后台恢复。CI 检查从启动到开始服务的路径上不许碰 Agent、适配器和终端主机。下面的现象和规避只适用于没有这个修复的版本。
- 修复后仍存在：配置变更要等整轮恢复结束，最多约 65 秒，见 #2524。
- 现象。daemon 重启后，要等适配器和每个 Agent 都有恢复结果才回答请求。有一个 Agent 启动慢或卡住时，`mobe ps`、界面和发消息都会得到 `DAEMON_RESTORING`。
- 影响范围。每次 daemon 重启，包括升级。Agent 这一步最多约 65 秒，每个适配器另加最多 15 秒（读代码得出）。时间到了会自动恢复，已经收下的消息仍在收件箱。
- 依据。实测：在 dev `938a84b72a` 上，1 个或 4 个 Agent 的启动不返回，或者一个适配器卡住时，`ps`、`agent.list` 和 `message.send` 全部被拒绝。用的是真实的 daemon 应用和 harness actor，Agent 启动器和收件箱传输是测试替身。
- 规避。重启后等一两分钟再试，不要反复重启 daemon。
- 决定。原定 0.5.7 不修，因为这是每次重启都要走的路径；之后由 #2802 修复，设计见 #2516、#2518。
- 负责人。由 agent t3v6@hq 跟踪。

## KP-501 正在重试或自动重启的 Agent 停不住

- 现状。停止已修复：#2765，2026-12-24 合入 dev（`2e49a91b7c`），还没有版本标签。t39r 在 Linux 上实测修复版 20 次停止，漏停 0 次，10 秒后没有残留；旧 dev `bc667ba894` 同样的做法 7 次漏 2 次。没停完时，命令会回答「还没停下」，不再显示成功。
- 未修：删除 Agent 有同样的漏洞，归 #2455。下面的现象和规避只适用于没有这个修复的版本。
- 现象一：第一次启动失败后停不住。Claude Agent 第一次启动失败后（例如网络不好，SDK 没有下完），后台还会自动重试，从首次启动算起约 2 到 3 分钟后自己结束。这期间 `mobe agent stop` 显示成功，但停不住，仍会启动几个新进程。0.5.6.2 也是这样。Agent 崩溃后正在自动重启时，停止也会过早显示成功，正在启动的进程约 30 秒后才结束（t39r 实测，dev 3 次）。
- 现象二：崩溃后自动重启时，程序有时停不掉。Agent 崩溃，后台自动重启它；如果新程序正好在停止前后几百毫秒内就绪，就可能遇到，不是每次都会。`mobe agent list` 显示已停，但程序还在，可能继续做事。再点停止也没有用。
  - 怎么看出来。停止后仍收到它的消息，或看到它还在做事。
  - 规避。重启后台：`mobe daemon restart`。没装成系统服务时，dev 实测 2 次都有效：5.8 秒和 8.3 秒后程序结束，60 秒内 Agent 没有自己起来。装成系统服务的待测，0.5.6.2 上没有测。`mobe daemon stop` 在 dev 和 0.5.6.2 上都实测有效，之后要再启动后台。有别的 Agent 正在工作时，重启会先要求确认（读代码，未测）。
  - 依据。由 agent t39r@hq 在 Linux、dev `bc667ba894` 上实测，12 次碰到 3 次。这 12 次特意在崩溃后约 1 秒停止，不代表日常概率。三次中，新程序分别在停止开始前 0.06 秒、开始后 0.25 秒和 0.37 秒就绪。另外 3 次在程序一就绪就停止，3 次都漏停。公开版 0.5.6.2 也有：特意在程序就绪前后停止，4 次碰到 2 次，碰到后再停一次都没有用。
  - 原因（读代码）。新程序就绪后，要等下一次定时检查才写进记录。停止在这之前看不到它，记录删掉后就没有人再管它。
- 现象一的原因（读代码）。`agent.stop` 只按已保存的记录找目标，而第一次启动成功后才写记录，所以找不到正在启动的这一个。
- 现象一的依据。由 agent t39r@hq 实测，条件是 Linux、下载源一直不通：首次启动命令约 80 秒后报失败；不执行任何命令时，重试在 dev 上 122 秒结束，在 0.5.6.2 上一次为 182 秒。见 #2528。
- 现象一的规避。等 2 到 3 分钟，重试会自己结束。要立刻停掉，运行 `mobe daemon stop`（重试进行中执行 9 次都有效）；它会停掉同一个 daemon 里的所有 Agent。重试结束后，网络恢复也不会自动启动，要手动启动。
- 未测，UNKNOWN：重新启动 daemon 后会不会又重试；由系统服务管理时会不会被自动拉起；`mobe agent stop --all` 能否停住进行中的重试。
- 决定。停止由 #2765 修复（议题 #2528）；删除有同样的漏洞，未修，归 #2455。
- 负责人。由 agent t3v6@hq 跟踪。

## KP-502 还没说过话的 Claude Agent，在 daemon 重启后不会自动回来

- 现象。新建并启动、但还没说过话的 Claude Agent，在 daemon 重启或更新后恢复不了。因为 KP-500，daemon 也会约一分钟不应答。
- 影响范围。一句话都没说过的 Claude Agent 不会自动回来。说过话的 Agent 会自动回来，但这一分钟里它们的请求也得不到应答。
- 依据。由 agent t39r@hq 在 Linux 上实测，0.5.6.2、dev `bc667ba894` 和 #2531 各两轮，结果一致：重启后 62.6–63.4 秒才应答，其中恢复 Agent 这一步 60 秒；说过话的 Agent 会回来，历史还在。见 #2542。
- 规避。更新或重启前，先和每个 Claude Agent 说一句话；说过话的在实测的六轮里都自动回来。已经回不来的，手动启动也不行：0.5.6.2 和 dev 各测一次，都在 81 秒后失败，之后 90 秒仍没起来。多等一会儿再启动也没有用：重启后马上启动和等满 4 分钟再启动，两版各测一次，都失败。
- 补救。两个办法，都会得到一个新的 Agent：
  - 删除后用同一个名字重建：`mobe agent destroy <名字> --yes`，再新建。工作目录、模型、附加参数和首选 harness 会变回默认，要重新设置。只能用于确定从没说过话的 Agent：删除不能撤销。
  - 保留原来的不动，另建一个新名字的 Agent。
  - 没有测：删除重建后，组织归属和还没处理的消息会不会丢。
- 决定。已修复（unreleased (dev)，#2585，合入提交 `f0f383ad96`）。上面的现象、规避和补救只适用于没有这个修复的版本。
- 修复后的行为。Claude 回答没有这个会话、Agent 的会话目录读得到、里面又确实没有会话记录时，才新开一个会话，状态里会写明「没有找到之前的会话，已新开」。旧会话的编号会先记下来，不删文件。
- 更新前就已经卡住的 Agent，更新后要手动启动一次：`mobe agent start claude --name <名字> --headless`。
- 没有修到的。绑定了逻辑模型的 Agent 还和以前一样，见 #2581。
- 负责人。由 agent t39r@hq 跟踪。

## KP-503 更新已装好、后台还没重启时，旧后台第一次用到某些功能会报错

- 现象。更新先替换安装目录，再重启后台。两步之间，旧后台的内存里是旧代码，磁盘上是新文件。有些模块到第一次使用时才从磁盘读取；读到的新文件需要旧内存里没有的名字，这次操作就报错（`ImportError`）。后台启动以后已经用过的功能不受影响。
- 什么时候会遇到。
  - 定时更新装好后，要等没有 Agent 在工作才重启，等待期间都处在这个状态。
  - 重新运行安装脚本不会重启后台，在手动重启之前也是这个状态。
  - #2537 使手动更新后后台没有重启，同样停在这个状态。
- 影响（以下都来自读代码和静态比对，没有实测）。
  - 从 0.5.6.2 更新：第一次创建、查看或列出 Agent，启动交互式 Codex Agent，按指定会话恢复 Agent，给正在工作的 Codex 插话，收发群消息，加入组织，把 Agent 移到别的机器。创建 Agent 时可能已经建好，但命令报错。
  - 从 12-24 之前的内部版（`957deaa885`）更新：只找到第一次发送或回复群消息。
  - 没有找到问题的：已经在运行的 Agent，以及崩溃后由后台自动拉起的 Claude 和 Pi Agent。静态比对只能查出名字缺失，查不出含义变化，所以没找到不等于不会出错。
- 不会自己恢复的情况（来自读代码）。磁盘上已经是最新版、又没有待重启记录时，下一次定时更新只比较磁盘和下载站，不会重启旧后台；等到有更新的版本才会恢复。
- 规避。运行 `mobe daemon restart`。实测（2026-12-24，macOS，0.5.6.2 更新后停在旧后台）：4.6 秒后换到新版，新建的两个 Claude Agent 能启动并互发消息。
- 决定。0.5.7 不修，只登记。彻底解决要让更新和重启之间不再读取被替换的文件，改动较大。
- 依据。#2537。
- 负责人。由 agent t3bv@hq 跟踪。

## KP-504 连接或 failOpen 涉及附加 harness 成员时，要先手动改 cell 才能重置

- 现象。重置会移除附加的 harness 成员，但不改 `cell.connections` 和 `cell.failOpen`。其中有一项仍涉及附加 harness 成员时，重置后的 cell 不合法，重置在改动任何设置之前被拒绝，错误是 `INVALID_ARGUMENT`，写明 `connection-unknown-member` 或 `fail-open-unknown-member` 和位置。预览会列出要移除的成员，但不会提前说明重置会因此被拒。
- 触发条件。有附加 harness 成员，并且有连接指向它或从它连出，或者 `cell.failOpen` 指向它。平台接入不受影响：平台成员和 Agent 自己到平台的连接都保留。
- 规避。
  1. `mobe agent cell show <名字> --json`，记下 `cell.revision` 和 `cell.params`。
  2. 把整份 `params` 写进 JSON 文件，格式为 `{"params": {...}}`，只去掉有问题的连接，或改掉 `cell.failOpen`。`params` 是整体替换，漏写的其他参数会丢失。
  3. `mobe agent cell apply <名字> --expected-revision <revision> --file <文件>`。
  4. 重新执行 `mobe agent reset <名字>`。
- 决定。暂不改，维持拒绝。自动删除会丢掉连接（来源、触发标签、目标和平台群）与 `cell.failOpen` 设置，而且找不回来；如果改成自动删除，预览要先逐条列出。
- 依据。2026-12-24 读代码核对（`main_agent/reset.py`），没有重现。
- 负责人。由主 Agent 工作线跟踪。

## KP-505 组织更换申请信箱时，少数情况下申请没有答复，或信箱关不掉

- 现象。#2818 起，组织一直保留可用的申请信箱，信箱坏了会自动换新，旧信箱收空后再关。下面几种情况还处理不了：
  1. 最后一次查到旧信箱没有申请，到它真正关闭之间，新来的申请没有答复。平时很短，最长约两分钟加一次关闭请求。
  2. 多台管理设备几乎同时更换信箱时，目录和登记处可能暂时写着不同设备的信箱。两个都会继续收，最迟到目录所写那台设备的 daemon 下次启动时恢复一致（#2756）。
  3. 信箱刚建好、凭据还没保存就断电，本机再也关不掉它。账号没有空余信箱时，组织会一直建不成新信箱（#2755）。
  4. 被换下的信箱凭据损坏时，本机收不了也关不掉。新的管理设备在等待组织同步时凭据损坏，会一直等下去（#2767）。
  5. 信箱已关闭、但只有登记处还写着它时，申请人要等地址重新写入才有答复。
  6. 删除组织时读不出凭据列表，没有本机记录的信箱会漏关，一直占着账号的一个信箱。
  7. 申请签发后、发送前又被拒绝时，仍占一个批准名额，到期后自动恢复（#2738）。
- 影响。只影响新的加入申请。已在组织里的设备、群消息和文件不受影响，已有的邀请照旧可用。
- 规避。申请长时间没有答复时，在原设备上重新申请一次，或请所有者发邀请。第 3 种情况可删除不再使用的组织，腾出信箱后等后台自动重试。
- 决定。暂不修。第 1 种和第 3 种要登录服务配合才能彻底解决。
- 依据。2026-12-25 读代码核对，规则写在 [request-mailbox.md](../../contract/org-network/request-mailbox.md)。没有在真实登录服务或多台真机上重现。
- 负责人。由 agent t3v4@hq 跟踪。

## KP-506 复制的 home 同时改写同一个 Agent 的 cell 文档时，文档可能损坏，不会自动恢复

- 现象。组织里其他成员看不到这个 Agent 的最新信息。持有它的设备记录 `cell.document_rejected`（原因 `invalid-cell`）和 `cell.document_blocked`。重启或再改一次 Agent 都不能恢复。
- 原因。cell 文档是纯文本，按字符合并。两台设备在互相同步之前都改了同一份，合并后可能不是合法的 JSON。持有设备只自动修复混入了别人的文档；这份只有本人写过，也可能是更新的版本写的，所以不覆盖。
- 触发条件。两台设备登记着同一个 Agent 编号，目前只有复制 home 会这样。今天的 teleport 会生成新编号，不受影响；重做后编号不变，由 [#2840](https://github.com/Hyprial/mobe/issues/2840) 避免。
- 规避。不要复制正在使用的 home，另一台机器用新的 home 登录。
- 手动恢复。
  1. 停掉复制出来的那一份，否则可能再次损坏。
  2. 用 `mobe fs ls <spaceId> cells/agent/<本人用户名>` 找到日志点名的文档。只处理本人的文档。
  3. 先用 `mobe fs read` 备份，再执行 `mobe fs rm <spaceId> <路径>`。
  4. 持有设备约 5 秒后自动重建，并记录 `cell.document_unblocked`。
- 决定。不修。#2840 完成后，剩下的来源基本只有复制 home，本来就不支持；S5 把文档改存为整份替换的格式后，不会再拼坏。S5 推迟很久，或有人真的遇到时，重新打开 [#2841](https://github.com/Hyprial/mobe/issues/2841)，设计草稿在 #2842。由协调者 t1rd 于 2026-12-25 决定。
- 依据。2026-12-25 在 `0dee0b6848` 上，用同一进程里的两台设备复现，一次：模拟运行 20 分钟、重启两台设备、再改一次名称，都没有恢复。「删除后自动重建」由 `test_t_d1_4_moving_the_document_away_unblocks_the_next_write` 覆盖，用的是另一种不被采信的文档；这种拼坏的文档没有单独试过。
- 负责人。Agent 清单线（#1684）。

## KP-507 跨账号群聊里，成员能读到群主发的小结，动态列表里却没有这条小结

- 决定。2027-01-02 按[跨账号群动态的只读发布投影](../design/feed-cross-account-publication-2027-01-01.md)修复，跟进 #3462。群主设备按本次加入范围提供发布状态，成员端同时核对群历史与发布版本。跨账号评论跟进 #3319。
- 回归。已覆盖仅发布状态改变、下架后编辑并重发、同机不同读者、旧版群历史、换代重连、退群和配对机旧副本。原始 #3057 验收仅涵盖本人退出和访问限制。
- 复验。2027-01-02 在 #3592 的 `9706b1b6` 上用三个隔离账号核对。已加入的成员先读到未发布的小结，15 秒后在群历史和动态列表中看到同一帖，重启后能找回。未加入的账号看不到该帖，按编号和链接访问均被拒绝。两次另建群测试主动退出和被移除，成员端重启前后都无法再用原链接读取、查看详情或写入。另用原帖和两层引用核对移除后群主保留原文，成员失去访问权。
- 现象与影响。2026-12-26 在同一台 Mac 上用两个合成账号、独立后台与本地中继对照 dev `b5f0fa441f` 和 #3098 的 `ed6c2e361f`。群主发一条小结，两端均能从群历史读到同一条正文。群主再用 `feed.blocks.publish` 发布。在约 40 秒内各查三次，两个版本均是群主侧 `published=true`、动态列表命中一条，另一账号侧 `published=false`、列表零条，按同一群和块编号读取返回 `BLOCK_NOT_FOUND`。此时尚未申请退出。无法用该场景实测已有动态卡片消失，长期同步结果未测。
- 退群对照。候选版在退出等待期间，成员读该动态和群历史均返回 `CONVERSATION_NOT_FOUND`。取消并取回有效名册后，群历史恢复，动态读回与退出前一致。群主端仍能读动态，根文档内容未变。已打开卡片与分享框的隐藏另由组件测试覆盖。
- 依据。当前[群视图](../../src/mobe/core/app/application/messaging/inbox_surface/groups/remote/exchange.py)的 `_project` 按可见范围传送群条目并应用正文编辑，`_snapshot` 以这些条目重建群视图，[群日志](../../src/mobe/core/domain/messaging/conversations/groups/log.py)的发布信息默认空。需结合[小结与动态设计](../design/conversation-recap-blocks-2026-12-13.md)确认跨账号显示及撤回边界。
- 规避。仍在群内的成员可以从原群查看小结。无法访问群时，不通过动态链接绕过成员资格检查。
- 负责人。jjkysy 跟进这组复现与范围核对。
