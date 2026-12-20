# 按命令查 GUI 和 daemon 请求（232）

当前状态：未实现

状态行指自动对账方案。以下为 `711da4aa4` 的逐行审阅结果。[全字段](current/cli.csv) · [另一张简表](by-method.md) · [对账口径](01-methods.md) · [问题](02-findings.md) · [增量](08-delta.md) · [验证账](07-evidence.md)

**复采位置。** [第 31 篇](31-model.md)补入主对话点击和模型选择证据。当前表复采到 629874464。方法和命令数与 2c0c52b31 相同，三项 GUI 源码位置在 #1536 有行号变化。后续 #1613 的操作技能装载与 #1621 原窗口恢复反例见同篇。

**跨版本入口。** 请查[最新的 277 个方法](latest-methods.csv)、[232 个命令动作](latest-cli.csv)与[92 项调查记录](findings.csv)。[第 30 篇](30-main.md)新增 M276、M277 以及 13 个原方法的声明复核。正文保留各次取样时的数目与证据。

这是固定快照。[第 29 篇](29-controls.md)改正了 C129 的删除范围与 C140 对 M166 的主次关系。当前定位与新增实测请按首列编号查[逐命令清单](latest-cli.csv)。

**勘误**　C123、C142 实为不指定收件人的同一处理函数，默认均不要求核验。组织邀请弹窗会要求核验，两条现均记部分对应。详见 [A20](15-actions.md)。另据 [A21](17-changes.md)，C131 旧组织的列表提示仅部分对应。以下表格保留当时的检索结果。

后续版本另列[命令](latest-cli.csv)、[方法](latest-methods.csv)、[分层证据](10-proof.md)、[设备和安装](14-close.md)、[逐项复采](17-changes.md)和[任务验证](18-journeys.md)。[最新复核](23-observations.md)含真实页面请求观察。另有[规则试算](rules.csv)和[按方法查页面证据](page-evidence.csv)。这里的版本号与运行结论保留原样。

命令省略 `mobe`。主列列出方法名，编号在方法简表可查，辅列只列编号，含条件分支。没有主方法也可能是可用本机动作。GUI 为人工意图判断，线索包括静态调用。实测列前为独立进程，后为补测，专项见逐项 CSV。常规无独立记录时显示首轮 35ad2673f 通过测试中的命令入口。拒绝和预期失败须看对应场景。

## 01　login（2）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C001 | `login`<br>登录或重新登录 | 有对应请求线索 | M063 auth.login.begin<br>M067 auth.relogin | M066、M065、M164、M204 | 有 | 用例 error×34 / ok×22 | 区分首次绑定与同号重登，设备批准要外部身份端 |
| C002 | `logout`<br>退出账号 | 有对应请求线索 | M064 auth.logout | M204 | 有 | 用例 error×5 / ok×6 | 保留 home 绑定 |

## 02　meta（2）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C003 | `help`<br>查看命令帮助 | 系统或角色专用候选 | — | — | 未定位 | ok | 展示命令树，开发工具的接口文档不能代替命令帮助 |
| C004 | `version`<br>查看程序版本 | 系统或角色专用候选 | — | — | 未定位 | ok | 本地版本与运行中版本分开看 |

## 03　doctor（1）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C005 | `doctor`<br>诊断环境与修复 | 仅部分或相近 | M103 doctor.model-catalog<br>M229 upgrade.steps.status<br>M228 upgrade.steps.run | M206 | 有 | 用例 error / ok | 在线步骤与离线诊断分流，版本页只覆盖部分 |

## 04　log（1）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C006 | `log`<br>查看本地日志 | 仅部分或相近 | — | — | 未定位 | ok | 直接读文件，GUI 用分页视图 |

## 05　gui（1）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C007 | `gui`<br>打开或开发网页界面 | 系统或角色专用候选 | — | — | 未定位 | 用例 error×20 / ok×7 | 启动器负责先确保 daemon 就绪 |

## 06　adapter（20）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C008 | `adapter downgrade-state`<br>回退适配器本地状态 | 系统或角色专用候选 | — | — | 未定位 | 用例 error×2 / ok | 版本回退维护，需明确运行条件 |
| C009 | `adapter add`<br>添加适配器 | 仅部分或相近 | — | M012 | 仅辅助 | 用例 error / ok×2 | 本地建接入配置后可请求重载，GUI 有注册与引导操作 |
| C010 | `adapter remove`<br>移除适配器 | 有对应请求线索 | M121 management.adapter.remove | M122、M019、M020、M012 | 有 | ADAPTER_NOT_FOUND | 确认、停用、移除及离线分支分开核对 |
| C011 | `adapter start`<br>启动适配器 | 有对应请求线索 | M018 adapter.start | — | 有 | ADAPTER_NOT_FOUND | 单个接入 |
| C012 | `adapter stop`<br>停止适配器 | 有对应请求线索 | M020 adapter.stop | — | 有 | ADAPTER_NOT_FOUND | 单个接入 |
| C013 | `adapter status`<br>查看适配器状态 | 仅部分或相近 | M019 adapter.status | — | 有 | ADAPTER_NOT_FOUND×2 | 页面列表与详情并非同一入口 |
| C014 | `adapter reload`<br>重载适配器 | 有对应请求线索 | M012 adapter.reload | — | 有 | ok | 运行时重读 |
| C015 | `adapter list`<br>查看适配器列表 | 有对应请求线索 | M007 adapter.list | — | 有 | ok | 清单 |
| C016 | `adapter route list`<br>查看外部投递路线 | 有对应请求线索 | M015 adapter.routes.list | — | 有 | ADAPTER_NOT_FOUND×2 | 已有路线 |
| C017 | `adapter route candidates`<br>查找可用路线 | 有对应请求线索 | M014 adapter.routes.candidates | — | 有 | ADAPTER_NOT_FOUND×2 | 候选对象 |
| C018 | `adapter route add`<br>增加投递路线 | 有对应请求线索 | M013 adapter.routes.add | — | 有 | INVALID_ARGUMENT | 选定后写入 |
| C019 | `adapter route remove`<br>删除投递路线 | 有对应请求线索 | M016 adapter.routes.remove | — | 有 | ADAPTER_NOT_FOUND | 解除绑定 |
| C020 | `adapter identities sync`<br>同步平台身份 | 仅部分或相近 | — | — | 未定位 | ADAPTER_NOT_FOUND | 命令直接使用平台与本地存储，页面另有入口 |
| C021 | `adapter identities list`<br>列出平台身份 | 仅部分或相近 | — | — | 未定位 | ok×2 | 本地读取与页面查询 |
| C022 | `adapter identities find`<br>查找平台身份 | 仅部分或相近 | — | — | 未定位 | INVALID_ARGUMENT×2 | 列表中可查的范围待对齐 |
| C023 | `adapter media get`<br>下载平台媒体 | 未定位同义入口 | — | — | 未定位 | INVALID_ARGUMENT | 本地文件与平台访问 |
| C024 | `adapter scopes check`<br>检查平台授权范围 | 仅部分或相近 | — | — | 未定位 | ADAPTER_NOT_FOUND | 检查项需与 GUI 授权状态逐项比较 |
| C025 | `adapter scopes authorize`<br>请求补充平台授权 | 仅部分或相近 | — | — | 未定位 | ADAPTER_NOT_FOUND | 页面采用授权操作及状态跟踪 |
| C026 | `adapter user-auth check`<br>检查终端用户授权 | 仅部分或相近 | — | M017 | 仅辅助 | LARK_CLI_FAILED | 特定授权条件下会向路线提示 |
| C027 | `adapter user-auth complete`<br>完成终端用户授权 | 仅部分或相近 | — | — | 未定位 | ok | 平台交互与本地凭据，需核对完成语义 |

## 07　daemon（15）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C028 | `daemon status`<br>查看 daemon 运行状态 | 仅部分或相近 | M206 ps | M204 | 有 | ok | CLI 取进程视图，GUI 另有状态方法 |
| C029 | `daemon start`<br>启动 daemon | 系统或角色专用候选 | — | M204、M206 | 仅辅助 | 用例 ok×3 | 本机拉起与就绪判断 |
| C030 | `daemon run`<br>前台运行 daemon | 系统或角色专用候选 | — | — | 未定位 | 用例 error×12 / ok×16 | 本机服务入口 |
| C031 | `daemon stop`<br>停止 daemon | 系统或角色专用候选 | M223 shutdown | M204、M206 | 有 | 用例 ok×3 | 含本地进程控制 |
| C032 | `daemon restart`<br>重启 daemon | 占位 | M223 shutdown | M204、M206 | 有 | 用例 error×2 / ok×12 | 命令编排停止与拉起，版本页重启占位 |
| C033 | `daemon service status`<br>查看系统服务与开机自启 | 未定位同义入口 | — | M204、M206 | 仅辅助 | 用例 error / ok×2 | 系统服务管理器，进程在线不能证明自启已启用。进程探测只作辅助，旧版可退到 ps |
| C034 | `daemon service install`<br>安装系统服务启用自启 | 未定位同义入口 | — | M204、M206 | 仅辅助 | 用例 error×8 / ok×2 | 系统服务管理器，需本机确认。进程探测只作辅助，旧版可退到 ps |
| C035 | `daemon service uninstall`<br>卸载系统服务停用自启 | 未定位同义入口 | — | M204、M206 | 仅辅助 | 用例 error / ok | 需解释立即影响及后续自动安装条件。进程探测只作辅助，旧版可退到 ps |
| C040 | `daemon proxy show`<br>读取代理设置 | 有对应请求线索 | M096 daemon.proxy.get | — | 有 | ok×9 | 版本化读回 |
| C041 | `daemon proxy reset`<br>重置代理 | 有对应请求线索 | M097 daemon.proxy.set | M096 | 有 | ok×2 | 重置默认设置，独立读回与重新打开已验 |
| C042 | `daemon proxy test`<br>测试代理 | 有对应请求线索 | M098 daemon.proxy.test | M096 | 有 | 用例 error×35 / ok×2 | 测试与持久化分开 |
| C043 | `daemon proxy set auto`<br>自动选择代理 | 有对应请求线索 | M097 daemon.proxy.set | M096 | 有 | ok×2 | 自动 |
| C044 | `daemon proxy set off`<br>关闭代理 | 有对应请求线索 | M097 daemon.proxy.set | M096 | 有 | ok×2 | 关闭 |
| C045 | `daemon proxy set custom`<br>自定义代理 | 有对应请求线索 | M097 daemon.proxy.set | M096 | 有 | INVALID_ARGUMENT / ok | 自定义地址 |
| C085 | `agent top`<br>查看运行监控 | 仅部分或相近 | M227 top.snapshot<br>M226 top.inspect | — | 有 | ok | 交互检查与页面状态视图分开 |

## 08　upgrade（4）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C036 | `daemon upgrade`<br>发起 daemon 升级 | 仅部分或相近 | — | M206、M204、M223、M228 | 仅辅助 | 用例 error×27 / ok×23 | 安装替换在机上执行，步骤与拉起依版本及结果而定。隐藏 run 另列 |
| C037 | `daemon upgrade status`<br>看版本与升级状态 | 仅部分或相近 | M070 autoupdate.status<br>M229 upgrade.steps.status | — | 有 | ok | 在线调度与步骤，另含本机安装事实。B05 不笼统覆盖 status |
| C038 | `daemon upgrade apply`<br>应用已准备的更新 | 系统或角色专用候选 | — | M204、M206、M228、M223 | 仅辅助 | 用例 ok | 本地安装切换 |
| C039 | `daemon upgrade run`<br>后台执行升级 | 隐藏命令 | M071 autoupdate.trigger | M228 | 有 | 用例 ok | 隐藏入口 |

## 09　socialware（1）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C046 | `socialware install`<br>安装 Socialware | 占位 | — | — | 未定位 | COMING_SOON | 本机当前返回 COMING_SOON |

## 10　provider（3）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C047 | `provider list`<br>查看个人模型提供者 | 有对应请求线索 | M242 user.provider.list | — | 有 | SERVICE_UNAVAILABLE | 个人账户清单 |
| C048 | `provider login`<br>登录个人模型提供者 | 仅部分或相近 | M243 user.provider.login | M246、M245 | 有 | INVALID_ARGUMENT | 页面还跟踪登录过程 |
| C049 | `provider logout`<br>登出个人模型提供者 | 有对应请求线索 | M247 user.provider.logout | — | 有 | INVALID_ARGUMENT | 断开账户 |

## 11　message（21）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C050 | `message send`<br>发送消息 | 仅部分或相近 | M131 message.send | M051、M029、M083 | 有 | INVALID_ARGUMENT / ok | 收件人解析依目标分流，页面另有会话发帖 |
| C051 | `message probe-delivery-paths`<br>演练投递路径 | 系统或角色专用候选 | M131 message.send | M051 | 有 | 用例 error / ok | 诊断写文件并可能真实发信 |
| C052 | `message ack`<br>确认收到消息 | 系统或角色专用候选 | M123 message.ack | — | 有 | SENDER_NOT_AUTHENTICATED | 收件方协议，与页面已读分开 |
| C053 | `message reply`<br>回复原消息 | 仅部分或相近 | M130 message.reply | M040 | 有 | SUMMARY_REQUIRED | 收件人回信与页面会话发帖须分别验证 |
| C054 | `message read`<br>读取消息正文 | 仅部分或相近 | M129 message.read_body | — | 有 | SENDER_NOT_AUTHENTICATED | 长正文与会话历史分开 |
| C055 | `message history`<br>查会话历史 | 有对应请求线索 | M086 conversations.history | M083 | 有 | INVALID_ARGUMENT / ok | 历史 |
| C056 | `message batch`<br>批量取待办 | 系统或角色专用候选 | M125 message.pending.batch | — | 有 | SENDER_NOT_AUTHENTICATED×2 | 工作端收件协议 |
| C057 | `message inbox`<br>查看收件箱 | 仅部分或相近 | M128 message.query | — | 有 | ok×2 | 核对查询侧别、过滤条件和分页 |
| C058 | `message retry-member-delivery`<br>重试成员投递 | 未定位同义入口 | M124 message.member_delivery.retry | — | 有 | INVALID_ARGUMENT，补 INVALID_ARGUMENT×2 | 重试指定成员，需操作资格 |
| C059 | `message status`<br>查看消息状态 | 仅部分或相近 | M135 message.status | — | 有 | ok | 提交结果与投递进度分开 |
| C060 | `message targets`<br>查可联系目标 | 有对应请求线索 | M224 targets | — | 有 | ok×3 | 联系人/目标发现 |
| C061 | `message trajectory`<br>查消息轨迹 | 仅部分或相近 | — | M135 | 仅辅助 | ok | 本地轨迹与状态，页面只具部分查询 |
| C062 | `message outbox list`<br>列发件箱 | 仅部分或相近 | M128 message.query<br>M196 outbox.list | — | 有 | ok | 查询与旧发件记录分支 |
| C063 | `message outbox prune`<br>清理发件箱 | 未定位同义入口 | M197 outbox.prune | — | 有 | ok×2 | 预演与实际清理 |
| C064 | `message delivery status`<br>查投递状态 | 仅部分或相近 | M135 message.status | — | 有 | ok | 同一方法不同呈现 |
| C065 | `message conversation list`<br>列会话 | 有对应请求线索 | M087 conversations.list | — | 有 | ok×3 | 按身份与范围过滤 |
| C066 | `message group create`<br>创建群聊 | 有对应请求线索 | M081 conversations.create | — | 有 | ok×2 | 与创建会话分组不同 |
| C067 | `message group show`<br>查看群聊 | 有对应请求线索 | M083 conversations.get | — | 有 | ok×2 | 群详情 |
| C068 | `message group list`<br>列群聊 | 有对应请求线索 | M087 conversations.list | — | 有 | ok×3 | 会话列表按群筛选 |
| C069 | `message group members add`<br>增加群成员 | 有对应请求线索 | M088 conversations.members.add | — | 有 | ok | 成员管理 |
| C070 | `message group members remove`<br>移除群成员 | 有对应请求线索 | M090 conversations.members.remove | M083 | 有 | ok | 成员管理 |

## 12　config（2）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C071 | `config get`<br>读取配置 | 仅部分或相近 | M078 config.get | — | 有 | ok×13 | 部分键可在初始化前读，页面取不同视图 |
| C072 | `config set`<br>修改配置 | 仅部分或相近 | M068 autoupdate.configure | — | 有 | INVALID_CONFIGURATION×5 / ok×7 | 仅两种升级相关键走该方法，初始化前与四种本地写另列 |

## 13　agent（41）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C073 | `agent create`<br>新建 Agent | 有对应请求线索 | M025 agent.create | M048 | 有 | ok×7，补 ok×4 | 参数不等价待逐项比较 |
| C074 | `agent attach`<br>挂接外部 Agent | 系统或角色专用候选 | M021 agent.attach | — | 有 | ok | 注册外部运行时，区分 TUI |
| C075 | `agent detach`<br>解除外部挂接 | 系统或角色专用候选 | M028 agent.detach | — | 有 | INVALID_ARGUMENT×2 | 与停止进程不同 |
| C076 | `agent list`<br>查看 Agent 列表 | 有对应请求线索 | M040 agent.list | — | 有 | ok×3 | 目录 |
| C077 | `agent readiness`<br>检查 Agent 就绪性 | 仅部分或相近 | M049 agent.readiness | — | 有 | INVALID_ARGUMENT | 列表中的状态只解答部分问题 |
| C078 | `agent teleport`<br>迁移 Agent 及会话 | 未定位同义入口 | M225 teleport.run | — | 有 | CONFIRMATION_REQUIRED | 迁移 Agent、home 及会话 |
| C079 | `agent unblock`<br>解除 Agent 阻塞 | 未定位同义入口 | M062 agent.unblock | — | 有 | ok×2 | 运行控制 |
| C080 | `agent rename`<br>改 Agent 名 | 有对应请求线索 | M050 agent.rename | — | 有 | INVALID_AGENT_NAME / ok | 改名 |
| C081 | `agent restore`<br>管理恢复策略与阈值 | 未定位同义入口 | M052 agent.restore-policy<br>M053 agent.restore-threshold | — | 有 | ok×2 | 策略、列表与阈值共用一个命令 |
| C082 | `agent grant`<br>管理通信授权 | 未定位同义入口 | M030 agent.grant<br>M033 agent.grants<br>M054 agent.revoke<br>M031 agent.grant.check<br>M032 agent.grant.visibility | — | 有 | ok×2，补 INVALID_ARGUMENT / ok×7 | add、list、revoke 持久授权与 check、visibility 模拟分开。临时主体已做有效增删与独立读回 |
| C083 | `agent grants`<br>查看通信授权 | 未定位同义入口 | M033 agent.grants | — | 有 | ok | 授权列表 |
| C084 | `agent destroy`<br>删除 Agent | 有对应请求线索 | M026 agent.destroy | M027 | 有 | ok×2 | 预览、确认、读回 |
| C086 | `agent start`<br>启动 Agent | 有对应请求线索 | M059 agent.start | M102、M061 | 有 | INVALID_ARGUMENT | 可附加运行时选择 |
| C087 | `agent stop`<br>停止 Agent | 仅部分或相近 | M104 down | — | 有 | ok×2 | 页面取独立入口，比较停止范围与确认 |
| C088 | `agent secret set`<br>设置本地密钥 | 系统或角色专用候选 | — | — | 未定位 | INVALID_ARGUMENT | 写值，不在页面回显 |
| C089 | `agent secret rotate`<br>轮换本地密钥 | 系统或角色专用候选 | — | — | 未定位 | INVALID_ARGUMENT | 区分本人密钥与授予记录 |
| C090 | `agent secret remove`<br>删除本地密钥 | 系统或角色专用候选 | — | — | 未定位 | ok | 区分删除与撤销 |
| C091 | `agent secret history`<br>查密钥历史 | 未定位同义入口 | — | — | 未定位 | ok×2 | 元数据审计 |
| C092 | `agent secret grant`<br>授予密钥使用权 | 有对应请求线索 | M055 agent.secret.grant | — | 有 | INVALID_ARGUMENT | 密钥授权 |
| C093 | `agent secret ls`<br>列密钥授予 | 有对应请求线索 | M056 agent.secret.list | — | 有 | ok | 区分 list 的本地清单 |
| C094 | `agent secret list`<br>列本地密钥元数据 | 仅部分或相近 | — | — | 未定位 | ok×2 | 本地条目与授权条目区分 |
| C095 | `agent secret revoke`<br>撤销密钥使用权 | 有对应请求线索 | M058 agent.secret.revoke | — | 有 | ok | 密钥撤销 |
| C096 | `agent home census`<br>盘点 Agent home | 有对应请求线索 | M038 agent.home-census | — | 有 | ok | 本地分布 |
| C097 | `agent home migrate preflight`<br>预检 home 迁移 | 未定位同义入口 | M042 agent.migrate.preflight | M209、M040 | 有 | INVALID_ARGUMENT | 预检 |
| C098 | `agent home migrate execute`<br>执行 home 迁移 | 未定位同义入口 | M041 agent.migrate.execute | M209、M040 | 有 | INVALID_ARGUMENT | 迁移 |
| C099 | `agent home migrate rollback`<br>回滚 home 迁移 | 未定位同义入口 | M043 agent.migrate.rollback | M209、M040 | 有 | INVALID_ARGUMENT | 回滚 |
| C100 | `agent config rebind`<br>重新绑定 Agent 配置 | 未定位同义入口 | M024 agent.config.rebind | — | 有 | INVALID_ARGUMENT | 绑定来源 |
| C101 | `agent tiers`<br>查看模型档位 | 未定位同义入口 | — | — | 未定位 | ok | 直接读取档位与已有探测记录 |
| C102 | `agent tiers probe`<br>探测模型档位 | 系统或角色专用候选 | — | — | 未定位 | 用例 ok×2 | 可执行真实模型探测与写回 |
| C103 | `agent provider login`<br>配置 Agent 的提供者登录 | 有对应请求线索 | M048 agent.provider.login | M047 | 有 | INVALID_ARGUMENT | 向 Agent 提供本机已登录的提供者身份 |
| C104 | `agent provider default`<br>选择 Agent 默认提供者 | 有对应请求线索 | M047 agent.provider.default | — | 有 | ok | 默认提供者 |
| C105 | `agent cell show`<br>查看 Agent Cell | 有对应请求线索 | M022 agent.cell.get | — | 有 | ok×2 | 读取定义 |
| C106 | `agent cell apply`<br>应用 Agent Cell | 有对应请求线索 | M023 agent.cell.update | — | 有 | INVALID_ARGUMENT，补 INVALID_ARGUMENT | 更新定义 |
| C107 | `agent model configure`<br>配置 Agent 模型 | 有对应请求线索 | M045 agent.model.configure | — | 有 | INVALID_ARGUMENT，补 AGENT_NOT_FOUND | 绑定模型 |
| C108 | `agent model status`<br>查模型配置状态 | 有对应请求线索 | M046 agent.model.status | — | 有 | ok×2 | 异步状态 |
| C109 | `agent model cancel`<br>取消模型配置 | 未定位同义入口 | M044 agent.model.cancel | — | 有 | MODEL_CONFIGURATION_CONFLICT | 需核对关闭窗口是否等同取消任务 |
| C110 | `agent tui attach`<br>接管成员终端 | 系统或角色专用候选 | M061 agent.tui.attach | — | 有 | ok | 终端流 |
| C111 | `agent args show`<br>查运行器启动参数 | 未定位同义入口 | M035 agent.harness-args.get | — | 有 | ok×2 | 参数组 |
| C112 | `agent args validate`<br>验证运行器启动参数 | 未定位同义入口 | M037 agent.harness-args.validate | — | 有 | ok×2 | 风险分类 |
| C113 | `agent args set`<br>保存运行器启动参数 | 未定位同义入口 | M036 agent.harness-args.set | M035、M037 | 有 | non_json | 需危险参数确认 |
| C114 | `agent args clear`<br>清除运行器启动参数 | 未定位同义入口 | M034 agent.harness-args.clear | M035 | 有 | INVALID_ARGUMENT / ok | 参数重置 |

## 14　org（28）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C115 | `org repin`<br>离线重钉组织成员表 | 系统或角色专用候选 | — | — | 未定位 | NETWORK_NOT_QUIESCENT | 停机维护 |
| C116 | `org pin-authority`<br>钉住组织导入权威 | 系统或角色专用候选 | — | — | 未定位 | SPACE_UNKNOWN | 旧组织修复，区别日常配置 |
| C117 | `org migration-status`<br>查组织迁移状态 | 系统或角色专用候选 | — | — | 未定位 | ok | 本机迁移 |
| C118 | `org create`<br>创建组织 | 有对应请求线索 | M156 org.create | M172 | 有 | 用例 error×3 / ok×11 | 组织建立 |
| C119 | `org resolve`<br>解析组织对象 | 未定位同义入口 | M172 org.resolve | — | 有 | INVALID_ARGUMENT×2 | 解析来源与页面目标清单有别 |
| C120 | `org authority`<br>配置组织权威端 | 有对应请求线索 | M155 org.authority.configure | M172 | 有 | INVALID_ARGUMENT | 指定来源 |
| C121 | `org rename`<br>改组织名 | 有对应请求线索 | M168 org.rename | M172 | 有 | INVALID_ARGUMENT | 名称更新 |
| C122 | `org repair`<br>修复组织 | 有对应请求线索 | M169 org.repair | — | 有 | 用例 error / ok×2 | 修复操作 |
| C123 | `org invite`<br>邀请加入组织 | 有对应请求线索 | M159 org.invite | M172 | 有 | INVALID_ARGUMENT | 受邀人 |
| C124 | `org join`<br>加入组织 | 仅部分或相近 | M160 org.join | — | 有 | INVITE_MALFORMED | 核对直接加入与预览确认分支 |
| C125 | `org address`<br>查看组织地址 | 有对应请求线索 | M154 org.address | M172 | 有 | INVALID_ARGUMENT×2 | 组织定位 |
| C126 | `org request`<br>提交加入申请 | 有对应请求线索 | M170 org.request | — | 有 | INVALID_ARGUMENT | 加入申请 |
| C127 | `org leave`<br>退出组织 | 有对应请求线索 | M163 org.leave | M172 | 有 | INVALID_ARGUMENT | 退出 |
| C128 | `org remove`<br>移除组织成员 | 有对应请求线索 | M167 org.remove | M172 | 有 | INVALID_ARGUMENT | 移出成员 |
| C129 | `org delete`<br>删除组织 | 有对应请求线索 | M157 org.delete | M172 | 有 | INVALID_ARGUMENT | 删除 |
| C130 | `org use`<br>选择当前组织 | 仅部分或相近 | M173 org.use | — | 有 | INVALID_ARGUMENT | CLI 默认组织与页面切换范围待核 |
| C131 | `org list`<br>查看组织列表 | 有对应请求线索 | M164 org.list | — | 有 | ok | 列表 |
| C132 | `org network`<br>查看组织网络 | 有对应请求线索 | M165 org.network | M172 | 有 | ok | 网络信息 |
| C133 | `org acl grant`<br>增加组织 ACL | 未定位同义入口 | M151 org.acl.grant | M172 | 有 | INVALID_ARGUMENT | 权限授予 |
| C134 | `org acl revoke`<br>撤销组织 ACL | 未定位同义入口 | M153 org.acl.revoke | M172 | 有 | INVALID_ARGUMENT | 权限撤销 |
| C135 | `org acl ls`<br>列组织 ACL | 未定位同义入口 | M152 org.acl.ls | M172 | 有 | INVALID_ARGUMENT×2 | 权限盘点 |
| C136 | `org context validate`<br>校验组织上下文文件 | 系统或角色专用候选 | — | — | 未定位 | ORG_CONTEXT_ABSENT | 解析手编辑文件 |
| C137 | `org context show`<br>展示组织上下文文件 | 仅部分或相近 | — | — | 未定位 | ok | 读取本地组织上下文 |
| C138 | `org context status`<br>读取组织上下文状态 | 仅部分或相近 | — | — | 未定位 | ok | 本机同步状态 |
| C139 | `org context fetch`<br>获取组织上下文 | 有对应请求线索 | M158 org.fetch | — | 有 | 用例 ok×2 | 拉取 |
| C140 | `org context import`<br>发布组织上下文 | 有对应请求线索 | M166 org.publish | — | 有 | INVALID_ARGUMENT，补 ok=false 无顶层码 | 文件导入前置失败，负例 ok=false 无顶层 code，未证明发布成功 |
| C141 | `org request-policy set`<br>设置组织申请策略 | 有对应请求线索 | M171 org.request_policy.set | M172 | 有 | INVALID_ARGUMENT | 申请策略 |
| C142 | `org group invite`<br>生成通用组织邀请链接 | 仅部分或相近 | M159 org.invite | M172 | 有 | INVALID_ARGUMENT | 无指定接收者的分支，区别有对象的邀请 |

## 15　service（11）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C143 | `org service connect`<br>使用组织服务 | 有对应请求线索 | M216 service.connect | — | 有 | SERVICE_NOT_REGISTERED | 建立连接 |
| C144 | `org service disconnect`<br>断开组织服务 | 有对应请求线索 | M217 service.disconnect | — | 有 | ok | 断开连接 |
| C145 | `org service list`<br>查看组织服务 | 有对应请求线索 | M221 service.list | — | 有 | ok | 服务清单 |
| C146 | `org service guide`<br>获取服务使用说明 | 有对应请求线索 | M220 service.guide | — | 有 | SERVICE_NOT_REGISTERED | 使用指南 |
| C147 | `org service grant`<br>授予服务使用权 | 有对应请求线索 | M218 service.grant | — | 有 | INVALID_ARGUMENT，补 INVALID_ARGUMENT | 服务授权 |
| C148 | `org service revoke`<br>撤销服务使用权 | 有对应请求线索 | M222 service.revoke | — | 有 | INVALID_ARGUMENT×2 | 撤销 |
| C149 | `org service grants`<br>查服务授权 | 有对应请求线索 | M219 service.grants | — | 有 | ok | 授权清单 |
| C150 | `org service expose`<br>暴露本机服务 | 仅部分或相近 | M140 network.expose | — | 有 | INVALID_ARGUMENT，补 INVALID_ARGUMENT | 模型网关另有方法 |
| C151 | `org service unexpose`<br>停止暴露服务 | 未定位同义入口 | M144 network.unexpose | — | 有 | INVALID_ARGUMENT×2，补 FORWARDING_UNAVAILABLE | 撤销授权与停暴露分开 |
| C152 | `org service exposures`<br>查暴露的端口 | 有对应请求线索 | M141 network.exposures | — | 有 | ok | 暴露清单 |
| C153 | `org service whois`<br>查询连接对端 | 未定位同义入口 | M143 network.peerKey | — | 有 | INVALID_ARGUMENT×2 | 按连接地址解析节点 |

## 16　work（2）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C154 | `org work ls`<br>列组织工作项 | 仅部分或相近 | M180 orgfs.ls | M172 | 有 | ORG_REQUIRED | 组织页按当前空间刷新。未证明独立文件浏览器或任意空间操作 |
| C155 | `org work show`<br>看组织工作项 | 未定位同义入口 | M184 orgfs.read | M172 | 有 | ORG_REQUIRED | 读取工作文件 |

## 17　fs（22）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C156 | `org fs ls`<br>列空间内容 | 仅部分或相近 | M180 orgfs.ls | — | 有 | ok | 组织页按当前空间刷新。未证明独立文件浏览器或任意空间操作 |
| C157 | `org fs resolve`<br>解析文件标识 | 未定位同义入口 | M187 orgfs.resolve | — | 有 | ok | 对象解析 |
| C158 | `org fs read`<br>读文件 | 未定位同义入口 | M184 orgfs.read | — | 有 | ok | 内容 |
| C159 | `org fs write`<br>写文件 | 未定位同义入口 | M195 orgfs.write | — | 有 | ok | 内容与版本 |
| C160 | `org fs mkdir`<br>建目录 | 未定位同义入口 | M182 orgfs.mkdir | — | 有 | ok | 目录 |
| C161 | `org fs mv`<br>移动或改名 | 未定位同义入口 | M183 orgfs.move | — | 有 | ok | 移动 |
| C162 | `org fs rm`<br>删除文件 | 未定位同义入口 | M185 orgfs.remove | — | 有 | ok，补 ok×2 | 可恢复删除 |
| C163 | `org fs watch`<br>查看空间变化 | 系统或角色专用候选 | M194 orgfs.watch | — | 有 | ok | 按版本查询变化 |
| C164 | `org fs import`<br>导入本机文件 | 未定位同义入口 | M177 orgfs.import | — | 有 | INVALID_ARGUMENT，补 ok×2 | 实测隔离导入、导出、删除恢复后再导出字节一致 |
| C165 | `org fs export`<br>导出到本机 | 未定位同义入口 | M176 orgfs.export | — | 有 | unknown-space，补 ok×3 | 实测隔离文件读回，未证明浏览器可选本机路径 |
| C166 | `org fs space list`<br>列空间 | 仅部分或相近 | M190 orgfs.spaces | — | 有 | ok×3，补 ok×2 | 组织页按当前空间刷新。未证明独立文件浏览器或任意空间操作 |
| C167 | `org fs space create`<br>建空间 | 未定位同义入口 | M175 orgfs.create | — | 有 | ok×2，补 ok×2 | 区分会话和独立空间 |
| C168 | `org fs space join`<br>加入空间 | 未定位同义入口 | M179 orgfs.join | — | 有 | unknown-space | 空间邀请 |
| C169 | `org fs space web`<br>启动只读空间网站 | 系统或角色专用候选 | — | M181、M191、M180、M184 | 仅辅助 | ok=false 无顶层码 | 本地只读站点。启用 IPC 后由其服务端读空间，--check 仅预检 |
| C170 | `org fs space status`<br>查空间状态 | 仅部分或相近 | M192 orgfs.status | — | 有 | ok | 组织页按当前空间刷新。未证明独立文件浏览器或任意空间操作 |
| C171 | `org fs space checkout`<br>检出空间内容 | 未定位同义入口 | M174 orgfs.checkout | — | 有 | ok | 本机目录边界 |
| C172 | `org fs member invite`<br>邀请空间成员 | 未定位同义入口 | M178 orgfs.invite | M190、M131 | 有 | unknown-space | 可选择投递邀请 |
| C173 | `org fs member remove`<br>移除空间成员 | 未定位同义入口 | M186 orgfs.remove_member | — | 有 | unknown-space | 区分组织成员管理 |
| C174 | `org fs member list`<br>列空间成员 | 仅部分或相近 | M181 orgfs.members | — | 有 | ok | 组织页按当前空间刷新。未证明独立文件浏览器或任意空间操作 |
| C175 | `org fs trash list`<br>查回收站 | 未定位同义入口 | M193 orgfs.trash | — | 有 | ok×2 | 回收站 |
| C176 | `org fs trash restore`<br>恢复回收站条目 | 未定位同义入口 | M188 orgfs.restore | — | 有 | unknown-space，补 ok | 实测回收站按 node id 恢复及导出 |
| C177 | `org fs purge run`<br>执行空间清理 | 未定位同义入口 | M189 orgfs.space_purge | — | 有 | USER_ACTION_REQUIRED | 高影响，需预览与确认 |

## 18　profile（4）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C178 | `profile list`<br>列本机网络配置档 | 系统或角色专用候选 | — | — | 未定位 | ok | 本机 profile 不等同个人资料 |
| C179 | `profile show`<br>查本机网络配置档 | 系统或角色专用候选 | — | — | 未定位 | ok | 读取当前 home |
| C180 | `profile use`<br>打印配置档切换指令 | 系统或角色专用候选 | — | — | 未定位 | PROFILE_NOT_FOUND | 输出 shell 选择方式 |
| C181 | `profile create`<br>创建网络配置档 | 系统或角色专用候选 | — | — | 未定位 | ok=false 无顶层码 | 本地写 profile |

## 19　host（3）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C182 | `host list`<br>查主机列表 | 有对应请求线索 | M116 hosts | — | 有 | ok | 主机清单 |
| C183 | `host status`<br>查主机综合状态 | 占位 | — | — | 未定位 | COMING_SOON | 命令返回 COMING_SOON |
| C184 | `host create`<br>添加主机 | 占位 | — | — | 未定位 | COMING_SOON | 命令返回 COMING_SOON |

## 20　workflow（18）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C185 | `workflow plan`<br>校验并展开工作流 | 未定位同义入口 | M270 workflow.plan<br>M263 workflow.expansion.plan | — | 有 | WORKFLOW_SCHEMA_ERROR | 计划与展开 |
| C186 | `workflow run`<br>启动工作流 | 未定位同义入口 | M272 workflow.start | M270 | 有 | WORKFLOW_SCHEMA_ERROR | 先校验再派发 |
| C187 | `workflow list`<br>列工作流 | 仅部分或相近 | M267 workflow.list | — | 有 | ok | 只读清单。页面消费候选与独立管理入口分开 |
| C188 | `workflow inspect`<br>检查工作流和节点 | 仅部分或相近 | M273 workflow.status<br>M269 workflow.node.inspect<br>M268 workflow.node.context | — | 有 | WORKFLOW_NOT_FOUND×2 | 节点上下文与总览分开 |
| C189 | `workflow cancel`<br>取消工作流 | 未定位同义入口 | M261 workflow.cancel | — | 有 | WORKFLOW_NOT_OWNER | 关闭与回收受管执行者 |
| C190 | `workflow events`<br>读取工作流事件 | 未定位同义入口 | — | — | 未定位 | non_json | 读取本机投影 |
| C191 | `workflow reset`<br>让当前请求重新执行 | 未定位同义入口 | M199 pac.flag.reset | M131 | 有 | PAC_GRAPH_NOT_FOUND | 执行者会话走方法，其他分支读写本地 PAC 状态 |
| C192 | `workflow complete`<br>完成节点 | 系统或角色专用候选 | M262 workflow.complete | — | 有 | PAC_GRAPH_NOT_FOUND | 执行者协议 |
| C193 | `workflow fail`<br>报告节点失败 | 系统或角色专用候选 | M264 workflow.fail | — | 有 | WORKFLOW_NOT_OWNER | 执行者协议 |
| C194 | `workflow gc`<br>预览工作流清理 | 未定位同义入口 | M201 pac.gc.preview | — | 有 | INVALID_ARGUMENT | 只预览 |
| C195 | `workflow history list`<br>列旧工作流历史 | 隐藏命令 | M265 workflow.history.list | — | 有 | ok | 隐藏只读 |
| C196 | `workflow history status`<br>查旧工作流状态 | 隐藏命令 | M266 workflow.history.status | — | 有 | WORKFLOW_NOT_FOUND×2 | 隐藏只读 |
| C197 | `workflow overview show`<br>查看本机工作流概览 | 仅部分或相近 | — | M206、M172、M267、M273、M269、M209、M180、M184 | 仅辅助 | ok | 本地汇总，列表只覆盖部分 |
| C198 | `workflow overview publish`<br>发布工作流概览 | 未定位同义入口 | M182 orgfs.mkdir<br>M195 orgfs.write<br>M174 orgfs.checkout | M206、M172、M267、M273、M269、M209、M180、M184 | 有 | unknown-space | 多请求组合，发布记录在本地，变更时写空间并开检出 |
| C199 | `workflow worker stop`<br>停止执行者 | 未定位同义入口 | M275 workflow.worker.stop | — | 有 | WORKFLOW_NOT_FOUND | 影响未完成工作 |
| C200 | `workflow worker restart`<br>重启执行者 | 未定位同义入口 | M274 workflow.worker.restart | — | 有 | WORKFLOW_NOT_FOUND | 保留工作 |
| C201 | `workflow notify resend`<br>重发失败的工作流通知 | 未定位同义入口 | — | M131 | 仅辅助 | PAC_GRAPH_NOT_FOUND | 读取本地记录后重发 |
| C202 | `workflow migration status`<br>查询工作流迁移报告 | 隐藏命令 | — | — | 未定位 | ok | 隐藏维护 |

## 21　routine（10）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C203 | `routine plan`<br>校验例行任务计划 | 未定位同义入口 | M211 routine.plan | — | 有 | ROUTINE_SCHEMA_ERROR | 校验和展开 |
| C204 | `routine add`<br>登记例行任务 | 未定位同义入口 | M207 routine.add | — | 有 | INVALID_ARGUMENT | 文件或模板 |
| C205 | `routine list`<br>列例行任务 | 仅部分或相近 | M209 routine.list | — | 有 | ok | 清单。页面消费候选与独立管理入口分开 |
| C206 | `routine status`<br>查看例行任务状态 | 仅部分或相近 | M215 routine.status | — | 有 | ROUTINE_NOT_FOUND×2 | 状态与结果。页面消费候选与独立管理入口分开 |
| C207 | `routine remove`<br>移除例行任务 | 未定位同义入口 | M212 routine.remove | — | 有 | INVALID_RESPONSE | 不存在时，daemon removed=false，CLI INVALID_RESPONSE |
| C208 | `routine set`<br>替换例行任务 | 未定位同义入口 | M214 routine.set | — | 有 | INVALID_ARGUMENT | 保留名称和执行者 |
| C209 | `routine pause`<br>暂停例行任务 | 未定位同义入口 | M210 routine.pause | — | 有 | ROUTINE_NOT_FOUND | 停止新周期 |
| C210 | `routine resume`<br>恢复例行任务 | 未定位同义入口 | M213 routine.resume | — | 有 | ROUTINE_NOT_FOUND | 重置熔断记录 |
| C211 | `routine templates`<br>列内置例行任务模板 | 系统或角色专用候选 | — | — | 未定位 | ok，补 ok×2 | 静态资源 |
| C212 | `routine templates show`<br>展示模板原文 | 系统或角色专用候选 | — | — | 未定位 | TEMPLATE_NOT_FOUND×2，补 ok | 实测列出后读取首个内置模板 |

## 22　init（1）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C213 | `init`<br>初始化本机 home | 仅部分或相近 | — | M158、M204、M206 | 仅辅助 | 用例 error×23 / ok×18 | 冷启动与显式服务安装两步。引导入口各有前置条件 |

## 23　user（15）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C214 | `user list`<br>列本地成员与访客 | 有对应请求线索 | M118 identity.users.list | — | 有 | ok | 本地身份 |
| C215 | `user add`<br>添加本地用户 | 有对应请求线索 | M117 identity.users.add | — | 有 | INVALID_ARGUMENT | 成员或访客 |
| C216 | `user show`<br>查看本地用户 | 仅部分或相近 | M118 identity.users.list | — | 有 | USER_NOT_FOUND×2 | 从清单选单人 |
| C217 | `user device status`<br>查用户设备 | 占位 | M238 user.device.status | — | 有 | INVALID_ARGUMENT×2 | 区分已登记设备和页面占位列表 |
| C218 | `user device approve`<br>批准设备 | 未定位同义入口 | M230 user.device.approve | — | 有 | INVALID_ARGUMENT，补 INVALID_ARGUMENT | 所有者操作 |
| C219 | `user device register-local`<br>登记本机设备 | 未定位同义入口 | M237 user.device.registerLocal | — | 有 | INVALID_ARGUMENT，补 INVALID_ARGUMENT | 与网页登录初始化分开 |
| C220 | `user device pairing propose`<br>发起设备配对 | 未定位同义入口 | M234 user.device.pairing.propose | — | 有 | INVALID_ARGUMENT | 发起 |
| C221 | `user device pairing confirm`<br>确认设备配对 | 未定位同义入口 | M232 user.device.pairing.confirm | — | 有 | INVALID_ARGUMENT，补 INVALID_ARGUMENT | 核对指纹 |
| C222 | `user device pairing join`<br>加入设备配对 | 未定位同义入口 | M233 user.device.pairing.join | — | 有 | INVALID_ARGUMENT，补 INVALID_ARGUMENT | 加入 |
| C223 | `user device receiver vote`<br>为接收设备投票 | 未定位同义入口 | M236 user.device.receiver.vote | — | 有 | INVALID_ARGUMENT，补 INVALID_ARGUMENT | 指定接收者 |
| C224 | `user device receiver select`<br>选择接收设备 | 未定位同义入口 | M235 user.device.receiver.select | — | 有 | INVALID_ARGUMENT，补 INVALID_ARGUMENT | 提交选择 |
| C225 | `user key status`<br>查用户密钥 | 未定位同义入口 | M259 userKey.status | — | 有 | ok | 状态 |
| C226 | `user key renew`<br>续期用户密钥 | 未定位同义入口 | M255 userKey.renew | — | 有 | USER_KEY_UNBOUND | 续期 |
| C227 | `user key rotate`<br>轮换用户密钥 | 未定位同义入口 | M257 userKey.rotate | — | 有 | USER_KEY_UNBOUND | 轮换 |
| C228 | `user key revoke`<br>撤销用户密钥 | 未定位同义入口 | M256 userKey.revoke | — | 有 | USER_KEY_UNBOUND | 撤销 |

## 24　mobile（4）

| 编号 | 命令和功能 | 界面判断 | 主 IPC | 辅助 | MethodSpec | 实测 | 核对重点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C229 | `mobile pair`<br>发起移动端配对 | 有对应请求线索 | M137 mobile.pair.create | — | 有 | 用例 ok | 桌面发起，独立临时环境转发未就绪。桌面和手机入口分开验 |
| C230 | `mobile status`<br>查移动端配对 | 有对应请求线索 | M139 mobile.pair.status | — | 有 | TARGET_UNRESOLVED | 桌面读取状态。测试身份覆盖与绑定设置的结果不同 |
| C231 | `mobile confirm`<br>列等待或确认手机配对 | 有对应请求线索 | M136 mobile.pair.confirm | M139 | 有 | INVALID_ARGUMENT | 无参查等待，有设备才是确认。前者已验证，配对成功未验 |
| C232 | `mobile revoke`<br>撤销移动端配对 | 有对应请求线索 | M138 mobile.pair.revoke | — | 有 | INVALID_ARGUMENT | 桌面有撤销请求。须先有绑定，撤销后手机失去权限未验 |
