# GUI12 安装态 Agent 配置与启动

#436 的 ACC-3 要求操作者从已登录的安装态界面配置并启动 Agent。2026-12-11 北京时间，在 GUI10、GUI11 已验证的同一 macOS ARM 安装与邀请者 home 上复跑。候选 nightly 的 SHA-256 为 `7c76c978c4239fb8644fd7760edb6b966103b934f3e17fa7b88b1cd6278b2205`，wheel 内 sourceCommit 为 `01f81b0ec12c3183e1c22963bdc8f9b3f1a87dee`，启动记录为 installed、daemon driver。对照 dev 为 `4c10df02a86e35e8aa9f1a5c115bb9c7d2b7a518`。

| 操作 | 观察 | 结论 |
|---|---|---|
| 在已登录的邀请者 home 中启用测试网关。让测试 daemon 使用该 home 对应的 XDG 配置目录，读取 provider 列表 | 实际 daemon 的 `user.provider.list` 返回目标 provider。首次指向别处的配置返回 SERVICE_UNAVAILABLE | 授权和模型前置 PASS |
| 在「新建 → 创建 Agent」填写新名字，给唯一的 Pi、headless 成员设置已授权的 DeepSeek 模型。在运行页选择专用工作目录，关闭「创建后立即启动」，提交 | 浏览器观察到 `agent.create`、`agent.cell.update`、`agent.model.configure` 依次 HTTP 200。用创建回执的主体在同一个 daemon 独立读取 `agent.model.status`，harness、mode、model 与输入一致，`cell.intentMatches=true` | 持久化配置 PASS |
| 从通讯录点刚建的 Agent，打开「启用」，核对弹回后的状态 | 页面发出的 `agent.start` 仅含 name，HTTP 400、INVALID_ARGUMENT。开关仍为关，独立 `agent.list` 显示 offline，同时 preferredHarness 为空。同参数 IPC 给出具体原因：需要指定 harness 或在创建时登记首选 harness | 候选包 GUI 启动 FAIL |
| 为首聊分项诊断，通过公开启动接口对同一 Agent 显式指定 Pi、headless、一次性 Git 工作目录及该目录的启动确认 | 未确认的启动被项目保护拒绝。确认测试工作目录后回执 accepted=true、running=true | 诊断启动成功；GUI 启动仍 FAIL |

复跑时使用独立的测试 Git 工作目录、已绑定的测试 home 和仅限该模型的测试网关授权。先确认模型的精确名字，再按表中动作操作。「启用」请求失败后，保留原主体核对，避免重新创建掩盖存量 Agent 的行为。

dev 的共享编辑器创建时传 name、cwd，保存成员和模型后发起的启动只传 name；对象面板也按 name 启动。模型绑定线的相关工作在 #347 和 #350。修订后须用新候选 wheel 复验新建与已有单成员 Agent，并核对多成员时的入口选择和工作目录确认。GUI13 单独记录获得诊断启动后的首聊与历史读回。
