# 按方法查 CLI、GUI 和运行结果（275）

当前状态：未实现

状态行指自动对账方案。以下为 `711da4aa4` 的逐行审阅结果。[全字段](current/methods.csv) · [另一张简表](by-command.md) · [对账口径](01-methods.md) · [问题](02-findings.md) · [增量](08-delta.md) · [验证账](07-evidence.md)

**复采位置。** [第 31 篇](31-model.md)补入主对话点击和模型选择证据。当前表复采到 629874464。方法和命令数与 2c0c52b31 相同，三项 GUI 源码位置在 #1536 有行号变化。后续 #1613 的操作技能装载与 #1621 原窗口恢复反例见同篇。

**跨版本入口。** 请查[最新的 277 个方法](latest-methods.csv)、[232 个命令动作](latest-cli.csv)与[92 项调查记录](findings.csv)。[第 30 篇](30-main.md)新增 M276、M277 以及 13 个原方法的声明复核。正文保留各次取样时的数目与证据。

这是固定快照。[第 29 篇](29-controls.md)改正了 C129 的删除范围与 C140 对 M166 的主次关系。当前定位与新增实测请按首列编号查[逐方法清单](latest-methods.csv)。

后续版本另列[命令](latest-cli.csv)、[方法](latest-methods.csv)、[分层证据](10-proof.md)、[设备和安装](14-close.md)、[逐项复采](17-changes.md)和[任务验证](18-journeys.md)。[最新复核](23-observations.md)含真实页面请求观察。另有[规则试算](rules.csv)和[按方法查页面证据](page-evidence.csv)。这里的版本号与运行结论保留原样。

每行都有注册名和 MethodSpec。CLI 只列主命令编号，若没有则列辅助编号。HTTP 列为声明，不能推出可调用。最后两列取标准服务夹具的直接探针，故意错误输入与未授权请求包含在内。`RESULT` 仅表示取得结果包。页面真实点击需另查网页消费和读回。

## 01　daemon.adapters（22）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M001 | `adapter.authorization.begin`<br>启动平台授权 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M002 | `adapter.authorization.cancel`<br>取消平台授权 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M003 | `adapter.authorization.operation`<br>查看授权操作进度 | — | 已声明 | 源码调用 | 否 | ADAPTER_OPERATION_NOT_FOUND | 500 ADAPTER_OPERATION_NOT_FOUND |
| M004 | `adapter.authorization.status`<br>读取授权状态 | — | 已声明 | 源码调用 | 否 | ADAPTER_NOT_FOUND | 404 ADAPTER_NOT_FOUND |
| M005 | `adapter.identities.list`<br>列已有平台身份 | — | 已声明 | 源码调用 | 否 | ADAPTER_NOT_FOUND | 404 ADAPTER_NOT_FOUND |
| M006 | `adapter.identities.sync`<br>同步平台身份 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M007 | `adapter.list`<br>查看适配器列表 | C015 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M008 | `adapter.onboard.begin`<br>开始平台接入 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M009 | `adapter.onboard.cancel`<br>取消平台接入 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M010 | `adapter.onboard.operation`<br>查询平台接入进度 | — | 已声明 | 源码调用 | 否 | ADAPTER_OPERATION_NOT_FOUND | 500 ADAPTER_OPERATION_NOT_FOUND |
| M011 | `adapter.register`<br>登记平台适配器 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M012 | `adapter.reload`<br>重载适配器 | C014 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M013 | `adapter.routes.add`<br>增加投递路线 | C018 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M014 | `adapter.routes.candidates`<br>查找可用路线 | C017 | 已声明 | 源码调用 | 否 | ADAPTER_NOT_FOUND | 404 ADAPTER_NOT_FOUND |
| M015 | `adapter.routes.list`<br>查看外部投递路线 | C016 | 已声明 | 浏览器有请求 | 否 | ADAPTER_NOT_FOUND | 404 ADAPTER_NOT_FOUND |
| M016 | `adapter.routes.remove`<br>删除投递路线 | C019 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M017 | `adapter.routes.send`<br>沿指定路线发送 | 辅 C026 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M018 | `adapter.start`<br>启动适配器 | C011 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M019 | `adapter.status`<br>查看适配器状态 | C013 | 已声明 | 未找到消费 | 否 | ADAPTER_NOT_FOUND | 404 ADAPTER_NOT_FOUND |
| M020 | `adapter.stop`<br>停止适配器 | C012 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M121 | `management.adapter.remove`<br>移除适配器 | C010 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M122 | `management.adapter.remove.preview`<br>预览移除适配器 | 辅 C010 | 已声明 | 源码调用 | 否 | ADAPTER_NOT_FOUND | 404 ADAPTER_NOT_FOUND |

## 02　daemon.agents（9）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M021 | `agent.attach`<br>挂接外部 Agent | C074 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M028 | `agent.detach`<br>解除外部挂接 | C075 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M034 | `agent.harness-args.clear`<br>清除运行器启动参数 | C114 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M035 | `agent.harness-args.get`<br>查运行器启动参数 | C111 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M036 | `agent.harness-args.set`<br>保存运行器启动参数 | C113 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M037 | `agent.harness-args.validate`<br>验证运行器启动参数 | C112 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M047 | `agent.provider.default`<br>选择 Agent 默认提供者 | C104 | 已声明 | 属性引用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M048 | `agent.provider.login`<br>为 Agent 引用本机提供者登录 | C103 | 已声明 | 属性引用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M061 | `agent.tui.attach`<br>挂接 Agent 终端流 | C110 | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |

## 03　daemon.agent（24）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M022 | `agent.cell.get`<br>查看 Agent Cell | C105 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M023 | `agent.cell.update`<br>应用 Agent Cell | C106 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M024 | `agent.config.rebind`<br>重新绑定 Agent 配置 | C100 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M025 | `agent.create`<br>新建 Agent | C073 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M026 | `agent.destroy`<br>删除 Agent | C084 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M027 | `agent.destroy.preview`<br>预览删除 Agent 的影响 | 辅 C084 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M029 | `agent.get`<br>按标识读单个 Agent | 辅 C050 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M030 | `agent.grant`<br>授予 Agent 通信权 | C082 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M031 | `agent.grant.check`<br>模拟检查权限 | C082 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M032 | `agent.grant.visibility`<br>检查可见范围 | C082 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M033 | `agent.grants`<br>列 Agent 通信授权 | C082、C083 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M038 | `agent.home-census`<br>盘点 Agent home | C096 | 已声明 | 属性引用 | 否 | RESULT | 200 RESULT |
| M039 | `agent.library.list`<br>查 Agent 库 | — | 已声明占位 | 声明占位 | 否 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M040 | `agent.list`<br>查看 Agent 列表 | C076 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M041 | `agent.migrate.execute`<br>执行 home 迁移 | C098 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M042 | `agent.migrate.preflight`<br>预检 home 迁移 | C097 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M043 | `agent.migrate.rollback`<br>回滚 home 迁移 | C099 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M049 | `agent.readiness`<br>检查 Agent 就绪性 | C077 | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M050 | `agent.rename`<br>改 Agent 名 | C080 | 已声明 | 属性引用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M051 | `agent.resolve`<br>解析 Agent 地址 | 辅 C050、C051 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M052 | `agent.restore-policy`<br>查或改恢复策略 | C081 | 无 | 无网页 HTTP | 是 | RESULT | 无路由 |
| M053 | `agent.restore-threshold`<br>设置恢复阈值 | C081 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M054 | `agent.revoke`<br>撤销 Agent 通信权 | C082 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M062 | `agent.unblock`<br>解除 Agent 阻塞 | C079 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |

## 04　daemon.agent.model（3）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M044 | `agent.model.cancel`<br>取消模型配置 | C109 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M045 | `agent.model.configure`<br>配置 Agent 模型 | C107 | 已声明 | 包装器 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M046 | `agent.model.status`<br>查模型配置状态 | C108 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |

## 05　daemon.agent.secret（4）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M055 | `agent.secret.grant`<br>授予密钥使用权 | C092 | 已声明 | 属性引用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M056 | `agent.secret.list`<br>列密钥授予 | C093 | 已声明 | 属性引用 | 否 | RESULT | 200 RESULT |
| M057 | `agent.secret.provider-list`<br>查看可选密钥提供者 | — | 已声明 | 未找到消费 | 否 | RESULT | 200 RESULT |
| M058 | `agent.secret.revoke`<br>撤销密钥使用权 | C095 | 已声明 | 属性引用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |

## 06　daemon.agent.lifecycle（3）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M059 | `agent.start`<br>启动 Agent | C086 | 已声明 | 属性引用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M060 | `agent.stop`<br>停止单个 Agent | — | 已声明 | 属性引用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M104 | `down`<br>停止目标运行实例 | C087 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |

## 07　daemon.onboarding（8）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M063 | `auth.login.begin`<br>开始设备登录 | C001 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M064 | `auth.logout`<br>退出账号 | C002 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M065 | `auth.operation.cancel`<br>取消登录操作 | 辅 C001 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M066 | `auth.operation.get`<br>读取登录操作 | 辅 C001 | 已声明 | 浏览器有请求 | 否 | AUTH_OPERATION_NOT_FOUND | 500 AUTH_OPERATION_NOT_FOUND |
| M067 | `auth.relogin`<br>同一账号重登 | C001 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M148 | `onboarding.device.ensure`<br>保证引导设备就绪 | — | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 409 METHOD_NOT_CALLABLE |
| M149 | `onboarding.initialize`<br>初始化引导环境 | — | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 409 METHOD_NOT_CALLABLE |
| M150 | `onboarding.status`<br>读取引导进度 | — | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |

## 08　daemon.autoupdate（5）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M068 | `autoupdate.configure`<br>配置自动更新与渠道 | C072 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M069 | `autoupdate.history`<br>查升级历史 | — | 已声明占位 | 声明占位 | 否 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M070 | `autoupdate.status`<br>查自动更新设置和执行状态 | C037 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M071 | `autoupdate.trigger`<br>触发后台自动升级检查 | C039 | 无 | 无网页 HTTP | 是 | 未请求 | 无路由 |
| M078 | `config.get`<br>读取配置 | C071 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |

## 09　daemon.avatar（6）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M072 | `avatar.image.read`<br>读头像图片 | — | 已声明占位 | 声明占位 | 否 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M073 | `avatar.image.upload.append`<br>上传头像分片 | — | 已声明占位 | 声明占位 | 是 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M074 | `avatar.image.upload.begin`<br>发起头像上传 | — | 已声明占位 | 声明占位 | 是 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M075 | `avatar.image.upload.commit`<br>提交头像 | — | 已声明占位 | 声明占位 | 是 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M076 | `avatar.list`<br>查可选头像 | — | 已声明占位 | 声明占位 | 否 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M077 | `avatar.set`<br>选择头像 | — | 已声明占位 | 声明占位 | 是 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |

## 10　daemon.conversations（16）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M079 | `conversations.admission`<br>会话准入申请、列举、批准及撤销 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M080 | `conversations.block.edit`<br>编辑会话块 | — | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M081 | `conversations.create`<br>创建群聊会话 | C066 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M082 | `conversations.find`<br>查找会话 | — | 已声明占位 | 声明占位 | 否 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M083 | `conversations.get`<br>读取会话详情 | C067 | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 500 CONVERSATION_NOT_FOUND |
| M084 | `conversations.group.create`<br>建会话分组 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M085 | `conversations.group.list`<br>列会话分组 | — | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 500 CONVERSATION_NOT_FOUND |
| M086 | `conversations.history`<br>查会话历史 | C055 | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 200 RESULT |
| M087 | `conversations.list`<br>列会话 | C065、C068 | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 200 RESULT |
| M088 | `conversations.members.add`<br>增加群成员 | C069 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M089 | `conversations.members.publish.set`<br>设置成员发布资格 | — | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M090 | `conversations.members.remove`<br>移除群成员 | C070 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M091 | `conversations.post`<br>向会话发帖 | — | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M092 | `conversations.read.mark`<br>标记已读 | — | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M093 | `conversations.title.set`<br>设会话标题 | — | 已声明占位 | 声明占位 | 是 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M094 | `conversations.unread.list`<br>查未读 | — | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 200 RESULT |

## 11　daemon.catalog（2）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M095 | `daemon.catalog`<br>查运行中方法目录 | — | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M101 | `daemon.subscribe`<br>订阅视图变化流 | — | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 429 HTTP_BUSY |

## 12　daemon.proxy（3）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M096 | `daemon.proxy.get`<br>读取代理设置 | C040 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M097 | `daemon.proxy.set`<br>写代理模式或重置 | C041、C043、C044、C045 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M098 | `daemon.proxy.test`<br>测试代理 | C042 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |

## 13　daemon.lifecycle（3）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M099 | `daemon.restart`<br>重启 daemon | — | 已声明占位 | 声明占位 | 是 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M204 | `ping`<br>探测 daemon 存活和阶段 | 辅 C001、C002、C028、C029、C031、C032、C033、C034、C035、C036、C038、C213 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M223 | `shutdown`<br>请求当前 daemon 有序停机 | C031、C032 | 无 | 无网页 HTTP | 是 | DAEMON_EPOCH_MISMATCH | 无路由 |

## 14　daemon.status（7）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M100 | `daemon.status`<br>查询 daemon 状态 | — | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M103 | `doctor.model-catalog`<br>诊断模型目录 | C005 | 已声明 | 未找到消费 | 否 | RESULT | 200 RESULT |
| M116 | `hosts`<br>查主机列表 | C182 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M120 | `log.page`<br>翻页读日志 | — | 已声明 | 源码调用 | 否 | RESULT | 200 RESULT |
| M206 | `ps`<br>查进程、成员与运行状态 | C028 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M226 | `top.inspect`<br>检查单项运行数据 | C085 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M227 | `top.snapshot`<br>取运行情况快照 | C085 | 已声明 | 源码调用 | 否 | RESULT | 200 RESULT |

## 15　daemon.workflow（16）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M102 | `dispatch.matrix.resolve`<br>解析运行器与模型组合 | 辅 C086 | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M261 | `workflow.cancel`<br>取消工作流 | C189 | 无 | 无网页 HTTP | 是 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M262 | `workflow.complete`<br>完成节点 | C192 | 无 | 无网页 HTTP | 是 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M263 | `workflow.expansion.plan`<br>展开工作流计划 | C185 | 无 | 无网页 HTTP | 否 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M264 | `workflow.fail`<br>报告节点失败 | C193 | 无 | 无网页 HTTP | 是 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M265 | `workflow.history.list`<br>列旧工作流历史 | C195 | 无 | 无网页 HTTP | 否 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M266 | `workflow.history.status`<br>查旧工作流状态 | C196 | 无 | 无网页 HTTP | 否 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M267 | `workflow.list`<br>列工作流 | C187 | 已声明 | 属性引用 | 否 | PAC_PRINCIPAL_UNVERIFIED | 500 PAC_PRINCIPAL_UNVERIFIED |
| M268 | `workflow.node.context`<br>查节点执行上下文 | C188 | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M269 | `workflow.node.inspect`<br>查节点详情 | C188 | 无 | 无网页 HTTP | 否 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M270 | `workflow.plan`<br>校验工作流计划 | C185 | 无 | 无网页 HTTP | 否 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M271 | `workflow.remote.current`<br>查远端当前任务 | — | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M272 | `workflow.start`<br>启动任务图 | C186 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M273 | `workflow.status`<br>查工作流状态 | C188 | 无 | 无网页 HTTP | 否 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M274 | `workflow.worker.restart`<br>重启执行者 | C200 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M275 | `workflow.worker.stop`<br>停止执行者 | C199 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |

## 16　daemon.feed（11）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M105 | `feed.blocks.get`<br>取动态块 | — | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M106 | `feed.blocks.like.set`<br>点赞或取消 | — | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M107 | `feed.blocks.list`<br>列动态块 | — | 已声明 | 源码调用 | 否 | INVALID_ARGUMENT | 200 RESULT |
| M108 | `feed.blocks.publish`<br>发布动态块 | — | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M109 | `feed.blocks.read`<br>标记动态已读 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M110 | `feed.blocks.recover`<br>恢复动态发布记录 | — | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 403 CALLER_NOT_AUTHORIZED |
| M111 | `feed.blocks.ref.resolve`<br>解析动态引用 | — | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M112 | `feed.blocks.related.list`<br>列关联动态 | — | 已声明 | 源码调用 | 否 | INVALID_ARGUMENT | 200 RESULT |
| M113 | `feed.blocks.replies.list`<br>列动态回复 | — | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M114 | `feed.blocks.save.set`<br>收藏或取消 | — | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M115 | `feed.blocks.status`<br>查动态状态 | — | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 200 RESULT |

## 17　daemon.identity（14）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M117 | `identity.users.add`<br>添加本地用户 | C215 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M118 | `identity.users.list`<br>列本地成员与访客 | C214、C216 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M119 | `identity.whoami`<br>查询当前身份 | — | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M230 | `user.device.approve`<br>批准设备 | C218 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M231 | `user.device.list`<br>列个人设备 | — | 已声明占位 | 声明占位 | 否 | METHOD_NOT_FOUND | 404 METHOD_NOT_FOUND |
| M232 | `user.device.pairing.confirm`<br>确认设备配对 | C221 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M233 | `user.device.pairing.join`<br>加入设备配对 | C222 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M234 | `user.device.pairing.propose`<br>发起设备配对 | C220 | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M235 | `user.device.receiver.select`<br>选择接收设备 | C224 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M236 | `user.device.receiver.vote`<br>为接收设备投票 | C223 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M237 | `user.device.registerLocal`<br>登记本机设备 | C219 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M238 | `user.device.status`<br>查用户设备 | C217 | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M239 | `user.profile.get`<br>取个人资料 | — | 已声明 | 浏览器有请求 | 否 | CALLER_NOT_AUTHORIZED | 403 CALLER_NOT_AUTHORIZED |
| M240 | `user.profile.set`<br>写个人资料 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |

## 18　daemon.inbox（14）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M123 | `message.ack`<br>确认收到消息 | C052 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M124 | `message.member_delivery.retry`<br>重试成员投递 | C058 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M126 | `message.pending.list`<br>列待收消息 | — | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M127 | `message.pending.wait`<br>等待待收消息 | — | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M128 | `message.query`<br>按角色与条件查消息 | C057、C062 | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 200 RESULT |
| M129 | `message.read_body`<br>读取消息正文 | C054 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M130 | `message.reply`<br>回复原消息 | C053 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M131 | `message.send`<br>提交消息 | C050、C051 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M132 | `message.send.key_lookup`<br>按发送键查结果 | — | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 200 RESULT |
| M133 | `message.send.lookup`<br>查发送结果 | — | 已声明 | 源码调用 | 否 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M134 | `message.settle_hint`<br>读取消息结算提示 | — | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M196 | `outbox.list`<br>读发件记录 | C062 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |
| M197 | `outbox.prune`<br>清理发件箱 | C063 | 无 | 无网页 HTTP | 是 | RESULT | 无路由 |
| M205 | `progress.list`<br>查询进度清单 | — | 已声明 | 未找到消费 | 否 | INVALID_ARGUMENT | 200 RESULT |

## 19　daemon.messaging.inbox（1）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M125 | `message.pending.batch`<br>批量取待办 | C056 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |

## 20　daemon.messaging.delivery（1）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M135 | `message.status`<br>查询消息投递状态 | C059、C064 | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |

## 21　daemon.mobile（4）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M136 | `mobile.pair.confirm`<br>确认指定手机的配对请求 | C231 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M137 | `mobile.pair.create`<br>发起移动端配对 | C229 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M138 | `mobile.pair.revoke`<br>撤销移动端配对 | C232 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M139 | `mobile.pair.status`<br>查移动端配对 | C230 | 已声明 | 浏览器有请求 | 否 | TARGET_UNRESOLVED | 500 TARGET_UNRESOLVED |

## 22　daemon.forwarding（5）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M140 | `network.expose`<br>暴露本机服务 | C150 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M141 | `network.exposures`<br>查暴露的端口 | C152 | 已声明 | 源码调用 | 否 | RESULT | 200 RESULT |
| M142 | `network.modelGateway`<br>查询模型网关 | — | 已声明 | 源码调用 | 否 | RESULT | 200 RESULT |
| M143 | `network.peerKey`<br>查询连接对端 | C153 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M144 | `network.unexpose`<br>停止暴露服务 | C151 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |

## 23　daemon.notifications（3）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M145 | `notifications.list`<br>列通知 | — | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M146 | `notifications.seen`<br>标记通知已看 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M147 | `notifications.status`<br>读取通知状态 | — | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |

## 24　daemon.org（21）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M151 | `org.acl.grant`<br>增加组织 ACL | C133 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M152 | `org.acl.ls`<br>列组织 ACL | C135 | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M153 | `org.acl.revoke`<br>撤销组织 ACL | C134 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M154 | `org.address`<br>查看组织地址 | C125 | 已声明 | 源码调用 | 否 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M155 | `org.authority.configure`<br>配置组织权威端 | C120 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M156 | `org.create`<br>创建组织 | C118 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M157 | `org.delete`<br>删除组织 | C129 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M158 | `org.fetch`<br>获取组织上下文 | C139 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M159 | `org.invite`<br>生成组织邀请 | C123、C142 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M160 | `org.join`<br>加入组织 | C124 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M161 | `org.join.confirm`<br>确认加入组织 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 409 INVITE_INVALID |
| M162 | `org.join.preview`<br>预览加入组织 | — | 已声明 | 浏览器有请求 | 否 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M163 | `org.leave`<br>退出组织 | C127 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M164 | `org.list`<br>查看组织列表 | C131 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M165 | `org.network`<br>查看组织网络 | C132 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M166 | `org.publish`<br>发布组织上下文 | C140 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M167 | `org.remove`<br>移除组织成员 | C128 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M168 | `org.rename`<br>改组织名 | C121 | 已声明 | 浏览器有请求 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M169 | `org.repair`<br>修复组织 | C122 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M170 | `org.request`<br>提交加入申请 | C126 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M171 | `org.request_policy.set`<br>设置组织申请策略 | C141 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |

## 25　daemon.org.membership（2）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M172 | `org.resolve`<br>解析组织对象 | C119 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M173 | `org.use`<br>选择当前组织 | C130 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |

## 26　daemon.orgfs（22）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M174 | `orgfs.checkout`<br>检出空间内容 | C171、C198 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M175 | `orgfs.create`<br>建空间 | C167 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M176 | `orgfs.export`<br>导出到本机 | C165 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M177 | `orgfs.import`<br>导入本机文件 | C164 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M178 | `orgfs.invite`<br>邀请空间成员 | C172 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M179 | `orgfs.join`<br>加入空间 | C168 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M180 | `orgfs.ls`<br>列空间目录项 | C154、C156 | 已声明 | 浏览器有请求 | 否 | unknown-space | 500 unknown-space |
| M181 | `orgfs.members`<br>列空间成员 | C174 | 已声明 | 浏览器有请求 | 否 | unknown-space | 500 unknown-space |
| M182 | `orgfs.mkdir`<br>建目录 | C160、C198 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M183 | `orgfs.move`<br>移动或改名 | C161 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M184 | `orgfs.read`<br>读空间文件内容 | C155、C158 | 已声明 | 未找到消费 | 否 | unknown-space | 500 unknown-space |
| M185 | `orgfs.remove`<br>删除文件 | C162 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M186 | `orgfs.remove_member`<br>移除空间成员 | C173 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M187 | `orgfs.resolve`<br>解析文件标识 | C157 | 已声明 | 未找到消费 | 否 | unknown-space | 500 unknown-space |
| M188 | `orgfs.restore`<br>恢复回收站条目 | C176 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M189 | `orgfs.space_purge`<br>执行空间清理 | C177 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M190 | `orgfs.spaces`<br>列空间 | C166 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |
| M191 | `orgfs.stat`<br>查文件元信息 | 辅 C169 | 已声明 | 未找到消费 | 否 | unknown-space | 500 unknown-space |
| M192 | `orgfs.status`<br>查空间状态 | C170 | 已声明 | 浏览器有请求 | 否 | unknown-space | 500 unknown-space |
| M193 | `orgfs.trash`<br>查回收站 | C175 | 已声明 | 未找到消费 | 否 | unknown-space | 500 unknown-space |
| M194 | `orgfs.watch`<br>按版本查空间变化 | C163 | 已声明 | 未找到消费 | 否 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M195 | `orgfs.write`<br>写文件 | C159、C198 | 已声明 | 未找到消费 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |

## 27　daemon.pac（6）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M198 | `pac.actor.stop`<br>停止受管执行者 | — | 无 | 无网页 HTTP | 是 | CALLER_NOT_AUTHORIZED | 无路由 |
| M199 | `pac.flag.reset`<br>让当前请求重新执行 | C191 | 无 | 无网页 HTTP | 是 | CALLER_NOT_AUTHORIZED | 无路由 |
| M200 | `pac.flag.set`<br>设置工作标记 | — | 无 | 无网页 HTTP | 是 | CALLER_NOT_AUTHORIZED | 无路由 |
| M201 | `pac.gc.preview`<br>预览工作流清理 | C194 | 无 | 无网页 HTTP | 是 | RESULT | 无路由 |
| M202 | `pac.graph.activate`<br>激活任务图 | — | 无 | 无网页 HTTP | 是 | CALLER_NOT_AUTHORIZED | 无路由 |
| M203 | `pac.graph.close`<br>关闭任务图 | — | 无 | 无网页 HTTP | 是 | CALLER_NOT_AUTHORIZED | 无路由 |

## 28　daemon.routine（9）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M207 | `routine.add`<br>登记例行任务 | C204 | 无 | 无网页 HTTP | 是 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M208 | `routine.audit`<br>查询例行任务审计 | — | 无 | 无网页 HTTP | 否 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M209 | `routine.list`<br>列例行任务 | C205 | 已声明 | 属性引用 | 否 | PAC_PRINCIPAL_UNVERIFIED | 500 PAC_PRINCIPAL_UNVERIFIED |
| M210 | `routine.pause`<br>暂停例行任务 | C209 | 无 | 无网页 HTTP | 是 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M211 | `routine.plan`<br>校验例行任务计划 | C203 | 无 | 无网页 HTTP | 否 | INVALID_ARGUMENT | 无路由 |
| M212 | `routine.remove`<br>移除例行任务 | C207 | 无 | 无网页 HTTP | 是 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M213 | `routine.resume`<br>恢复例行任务 | C210 | 无 | 无网页 HTTP | 是 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M214 | `routine.set`<br>替换例行任务 | C208 | 无 | 无网页 HTTP | 是 | PAC_PRINCIPAL_UNVERIFIED | 无路由 |
| M215 | `routine.status`<br>查看例行任务状态 | C206 | 已声明 | 属性引用 | 否 | PAC_PRINCIPAL_UNVERIFIED | 500 PAC_PRINCIPAL_UNVERIFIED |

## 29　daemon.service_connect（4）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M216 | `service.connect`<br>使用组织服务 | C143 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M217 | `service.disconnect`<br>断开组织服务 | C144 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M220 | `service.guide`<br>获取服务使用说明 | C146 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M221 | `service.list`<br>查看组织服务 | C145 | 已声明 | 源码调用 | 是 | RESULT | 200 RESULT |

## 30　daemon.service_grants（3）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M218 | `service.grant`<br>授予服务使用权 | C147 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M219 | `service.grants`<br>查服务授权 | C149 | 已声明 | 源码调用 | 否 | RESULT | 200 RESULT |
| M222 | `service.revoke`<br>撤销服务使用权 | C148 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |

## 31　daemon.messaging.directory（1）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M224 | `targets`<br>查可联系目标 | C060 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |

## 32　daemon.teleport（1）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M225 | `teleport.run`<br>迁移 Agent 及会话 | C078 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |

## 33　daemon.upgrade（2）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M228 | `upgrade.steps.run`<br>执行升级后的迁移步骤 | C005 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M229 | `upgrade.steps.status`<br>查迁移步骤 | C005、C037 | 已声明 | 浏览器有请求 | 否 | RESULT | 200 RESULT |

## 34　daemon.provider-accounts（14）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M241 | `user.provider.catalog`<br>查提供者目录 | — | 已声明 | 源码调用 | 否 | SERVICE_UNAVAILABLE | 500 SERVICE_UNAVAILABLE |
| M242 | `user.provider.list`<br>查看个人模型提供者 | C047 | 已声明 | 源码调用 | 否 | SERVICE_UNAVAILABLE | 500 SERVICE_UNAVAILABLE |
| M243 | `user.provider.login`<br>登录个人模型提供者 | C048 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M244 | `user.provider.login.callback`<br>提交提供者登录回调 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M245 | `user.provider.login.cancel`<br>取消提供者登录 | 辅 C048 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M246 | `user.provider.login.status`<br>查提供者登录进度 | 辅 C048 | 已声明 | 源码调用 | 否 | SERVICE_UNAVAILABLE | 500 SERVICE_UNAVAILABLE |
| M247 | `user.provider.logout`<br>登出个人模型提供者 | C049 | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M248 | `user.provider.models`<br>查提供者模型 | — | 已声明 | 源码调用 | 否 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M249 | `user.provider.setEnabled`<br>启用或禁用提供者 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M250 | `user.provider.tools.cancel`<br>取消工具安装 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M251 | `user.provider.tools.inspect`<br>检查提供者工具 | — | 已声明 | 源码调用 | 否 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M252 | `user.provider.tools.install`<br>安装提供者工具 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |
| M253 | `user.provider.tools.operation`<br>查工具操作进度 | — | 已声明 | 源码调用 | 否 | SERVICE_UNAVAILABLE | 500 SERVICE_UNAVAILABLE |
| M254 | `user.provider.update`<br>更新提供者配置 | — | 已声明 | 源码调用 | 是 | INVALID_ARGUMENT | 400 INVALID_ARGUMENT |

## 35　daemon.user-key（5）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M255 | `userKey.renew`<br>续期用户密钥 | C226 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M256 | `userKey.revoke`<br>撤销用户密钥 | C228 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M257 | `userKey.rotate`<br>轮换用户密钥 | C227 | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M258 | `userKey.sign`<br>按允许用途签名 | — | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
| M259 | `userKey.status`<br>查用户密钥 | C225 | 无 | 无网页 HTTP | 否 | RESULT | 无路由 |

## 36　daemon.sessions（1）

| 编号 | 方法和功能 | CLI | HTTP | GUI 证据 | 写 | IPC 返回 | HTTP 返回 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M260 | `worker.channel.request`<br>请求执行者通道 | — | 无 | 无网页 HTTP | 是 | INVALID_ARGUMENT | 无路由 |
