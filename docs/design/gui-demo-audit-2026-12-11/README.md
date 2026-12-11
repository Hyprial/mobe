# 从 12 月 8 日 GUI 原型到 dev 的逐操作对照

首轮审计基线为 2026-12-11 取得的 dev `8a7129c838ec9393146e1ccdb633581a8f970b66`。实际操作使用该提交构建的 Web GUI、隔离 home 和 daemon。补测固定在 dev `e666059ad`（含 #618、#619），使用两个 staging 主体和两个独立 daemon，逐项回执见 [run.md](run.md)。安装包或 staging 的较早记录均在对应行标为历史证据。

| 产品模块 | 先看什么 |
|---|---|
| [工作台、搜索与导航](shell.md) | 侧栏、新建菜单、会话名称与正文搜索、动态入口 |
| [登录、注册与用户](account.md) | 首次使用、设备授权、退出重登、账号资料与通讯录 |
| [Agent 创建、编辑与启动](agents.md) | Cell 发布、成员归属、模型及 user/done/ask 的目标 |
| [对话、群聊、动态与通知](interaction.md) | 从发送、回复、小结到另一位成员看到帖子、续写回群 |
| [组织与权限](org.md) | 所有者与成员、子组织、OrgFS 文件、组织与群权限的区别 |
| [设备、模型服务商与平台接入](device.md) | 本机与远端设备、provider、外部 App 的授权与投递 |
| [本轮浏览器记录](run.md) | 原型与 dev 的版本、复跑入口、测试输出及未覆盖范围 |

## 设计依据

#272 的 `docs/design/gui-v4-handoff-2026-12-05/rework-plan.md` 第 0、2 节指定 `docs/design/user-journey/prototype/current.html` 为画面来源，并按“原型界面 → 当时代码 → 契约”列出逐屏设计。12 月 7 日本地交接包、旧 v4 首次使用页和安装版回退提示均不能替代这份基线。

40 条施工裁定（#272，`docs/design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md`） 记录原型与批准范围之间的变化；用户旅程（#272，`docs/design/user-journey/README.md`） 定义角色和操作后的可观察结果。当前实现按 #569 集成记录、各切片 PR、真实浏览器与 daemon 核对。

“仅声明”须有 catalog/IPC 或实际入口证据；“批准调整”有 owner 裁定；“待验证”表示缺指定角色、版本或接收端证据。页面出现按钮只能证明入口，配置保存只能证明写入，消息投递须接收端读回。各表记录观察范围，不能用一条 PASS 覆盖整页。
