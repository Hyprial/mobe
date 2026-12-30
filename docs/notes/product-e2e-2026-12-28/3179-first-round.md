# #3179 本机 Agent首轮验收记录

2026-12-28，上海时间。固定产品基线 [2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c](https://github.com/Hyprial/mobe/commit/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c)。WSL Linux x86_64 隔离工作副本，本地构建的 GUI、真实 Chromium、daemon、Pi、本地模型替身和隔离账号。仅记录开发诊断。没有 GitHub Actions 批次、正式候选包或独立签收。

## 12 月 28 日晚浏览器诊断

四项共 56 个结果字段，含汇总字段。四项整体验收均失败。F17.07 按[保留表](https://github.com/Hyprial/mobe/issues/3179#issuecomment-8151314804)检查，单独验证模拟平台绑定不改变整项结论。

| 编号 | 结论 | 实测与限制 |
|---|---|---|
| F15.05 | FAIL | 取消无写入。确认后恢复默认目录、原模型账号可用，重新设置后未复用旧上下文。原私聊的旧问答仍在。 |
| F17.01 | FAIL | 取消接入保留草稿，创建提示、两位界面创建的 Agent 使用同一 Pi、交替回复、独立停用与恢复通过。默认接入、添加后自动选择、组织选择、自动进聊天和目录纠错未通过。无权目录仍创建了对象，无法在原表单修正。另一个对象先创建成功，再移走其隔离目录，得到 HARNESS_CWD_MISSING 和可读原因。详情修复入口、诊断信息未通过，修改后保存和原 ID 重试受阻。模型替身无法生成助手建 Agent 方案，该入口受阻。 |
| F17.06 | FAIL | 常规启停、对照 Agent、重启和历史通过。浏览器拦住请求尚未发给后台时，待确认状态检查失败。随后放行实际请求并丢弃回执，核对目标状态、单次写入和恢复通过。 |
| F17.07 | FAIL | 清除预览与产品决定相反。原问答仍在，模型与接入清空、工作目录改变，追问未等到新答，不能推断模型复用了旧上下文。取消、身份和界面头像、职责、目录内标记文件、授权元数据、测试中的成员与连接参数、结果未知回读通过。两账号对照中，组织列名、群消息和另一账号与 Review 的私聊通过。平台绑定在整项运行时缺样本，记 BLOCKED。随后增加独立模拟 Lark 绑定，单独复跑 platform 为 PASS，未覆盖真实平台收发，未改写原整项结果。 |

原会话用 run_file 复跑 F17.01、F17.06、F17.07，F15.05 由浏览器脚本执行并经 execute.decode 核对结果。 各次运行独立。单组 3179 用于诊断，正式结论仍需同批全量和独立复验。原会话的脚本与 Python 汇总混合了多个分组，不能作为拆分后的通过数。拆分后的复跑结果见对应 PR。

## 录像与范围依据

[产品旅程](https://github.com/Hyprial/mobe/issues/3114) · [范围确认](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8151393280)。录像只用于核对操作预期。下表为 12 月 28 日较早的录像核对摘录，后续诊断以上表为准。

| 编号与入口 | 详片与时间 | 画面观察 | 固定提交依据与核对结果 | 当时估算的本轮与后续 PR | 合计人日 |
|---|---|---|---|---|---|
| **F15.05** 重置主助手 | 09 · 00:03、00:05 | 重置清本机配置及本人对话，模型账号保留 | [源码 L58-66](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/src/mobe/core/app/application/actors/agents_admin/main_agent/reset.py#L58-L66) 实测确认后旧问答仍可见，见实验 C | 2＋0 | 0.07–0.10 |
| **F17.01** 创建 Agent | 04 · 05:03、05:04、05:07 | 创建表单提交后自动入聊、提示已启动并试问 | [源码 L26-64](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/edit/sections/RunSection.tsx#L26-L64) 运行页实测为共享网关和添加 harness，见实验 D | 2＋0 | 0.07–0.10 |
| **F17.06** 停用与恢复 | 08 · 05:42、05:44 | 停用后有恢复操作，恢复后有提示 | [源码 L141-150](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/launch/prepare.ts#L141-L150) Pi 启动需确认工作目录。正常重启验证与丢回执分开，见实验 E | 2＋0 | 0.07–0.10 |
| **F17.07** 重置自建 Agent | 08 · 05:50、05:54 | 清本人私聊和上下文，配置和工作目录保留 | [源码 L58-66](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/src/mobe/core/app/application/actors/agents_admin/main_agent/reset.py#L58-L66) 实现把模型和目录列为清除、对话列为保留，见实验 C | 1＋2 | 0.10–0.15 |

## 交互步骤

下列步骤摘自 12 月 28 日的交互矩阵，列出待核对的预期，不能由表中步骤推断已经执行。以最新范围决定为准。

## F15.05　重置主助手

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 主助手 · 首轮 · 旅程 54、54.2、54.3

- **开始前**　已确认目标是主助手，已知当前运行配置
- **准备**　专用可重置账号、保留的 AI 接入
- **结果**　清除本账号的助手对话、上下文和本机助手配置，保留 AI 接入。重新打开设置可选用已有接入
- **已有参考**　[main-agent-reset.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs)、[agent-panel-reset.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/panel/agent-panel-reset.test.tsx)　主助手重置入口、预览及取消

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F15.05-01 | action | 本人 | 主助手标题 | 打开已配置的助手 | 可识别主助手和当前配置
F15.05-02 | action | 本人 | 重置主助手 | 点击 | 显示重置确认，目标正确
F15.05-03 | recovery | 本人 | 取消 | 点击 | 保留原配置、历史和上下文，未提交重置
F15.05-04 | action | 本人 | 重置主助手 | 再次打开确认框 | 仍是本账号主助手
F15.05-05 | action | 本人 | 确认重置 | 点击 | 只执行一次
F15.05-06 | outcome | 本人 | 主助手对话 | 重开查看 | 本账号旧对话和本机助手配置清除
F15.05-07 | outcome | 本人 | 重新设置页 | 查看可用接入 | 已有 AI 接入仍可用
F15.05-08 | recovery | 本人 | 取消设置 | 回到未配置对话 | 仍能从原对话进入设置
F15.05-09 | recovery | 本人 | 开始设置 | 再次进入 | 可选原有接入，不要求重新添加
F15.05-10 | outcome | 本人 | 启动 mobe | 重新配置并启动 | 能够重新提问
F15.05-11 | outcome | 本人 | 发送 | 仅追问重置前的特有上下文 | 不复用旧对话内容

## F17.01　创建 Agent

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 创建、启停与重置 · 首轮 · 旅程 24、24.3、24.10、27、27.1、28、28.4、31、31.5

- **开始前**　已登录电脑端
- **准备**　同机双 Agent、同程序默认成员
- **结果**　保存后自动启动，进入对话。在电脑右侧内容区居中提示结果
- **已有参考**　[agent-create-loss.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/agent-create-loss.acceptance.mjs)、[agent-edit-controller.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)　丢创建响应与新增成员命名

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.01-01 | action | 本人 | 新建 Agent | 打开创建表单 | 显示当前电脑与默认接入
F17.01-02 | action | 本人 | 名称框 | 输入唯一名称 Code | 保留正确名称
F17.01-03 | action | 本人 | AI 接入 | 核对默认接入 | 指向可用账号
F17.01-04 | action | 本人 | 模型 | 核对预选项 | 属于指定接入
F17.01-05 | action | 本人 | 职责 | 分别留空和填写 | 可选字段不会阻止合法创建
F17.01-06 | action | 本人 | 所属组织 | 分别不选和指定组织 | 归属与所选范围一致
F17.01-07 | action | 本人 | 保存 | 提交一次合法表单 | 无需另点启用
F17.01-08 | outcome | 本人 | 电脑右侧内容区 | 观察结果 | 结果提示居中，自动进入所建 Agent 对话
F17.01-09 | outcome | 本人 | 对话输入框 | 发送本轮探针 | Agent 自动启动并可回复
F17.01-10 | recovery | 本人 | 接入新的 AI | 无可用接入时打开 | 创建草稿仍在
F17.01-11 | recovery | 本人 | 取消接入 | 回到原表单 | 原名称、职责和目录均保留
F17.01-12 | recovery | 本人 | 接入新的 AI | 重新进入并完成接入 | 新接入自动选中，可继续创建
F17.01-13 | action | 本人 | 主助手输入框 | 另次输入名称、职责和资料路径 | 展示待核对方案
F17.01-14 | action | 本人 | 确认创建 | 核对后点击 | 只创建对应对象
F17.01-15 | action | 两份创建表单 | 添加 harness | 在两个独立 Agent 分别添加默认成员 | 两者使用同一程序，无须手改成员名
F17.01-16 | action | 本人 | 第二个 Agent 的保存 | 保持第一个运行后提交 | 第二个也能启动
F17.01-17 | outcome | 本人 | 两个 Agent 对话 | 交替发送不同标记并核对作者 | 两者同时可用，无成员占用冲突或串答

## F17.06　停用与恢复

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 创建、启停与重置 · 首轮 · 旅程 52、52.1、52.4

- **开始前**　测试 Agent 正在运行且已有会话
- **准备**　同机双 Agent、隔离 daemon 重启
- **结果**　停用保留对话，恢复后能在原会话继续使用
- **已有参考**　[agent-directory.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/agent-directory.acceptance.mjs)、[run-daemon-restart-survival.py](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/contract/e2e/run-daemon-restart-survival.py)　状态更新与 daemon 重启

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.06-01 | action | 本人 | 我的 Agent | 查看两个同时运行且有不同历史的 Agent | Code 和对照 Agent 均可用
F17.06-02 | action | 本人 | Code 条目 | 核对目标 | 进入 Code 详情
F17.06-03 | action | 本人 | 更多操作 | 点击 | 出现停用
F17.06-04 | action | 本人 | 停用 | 提交一次 | 等待真实结果再更新状态
F17.06-05 | outcome | 本人 | 对话详情 | 读回状态 | Code 已停用，原消息保留
F17.06-06 | outcome | 本人 | 另一 Agent 对话 | 发送独立问题 | 另一 Agent 继续回复
F17.06-07 | outcome | 测试端 | daemon | 重启隔离后台后等待恢复完成 | Code 仍停用，另一 Agent 自动恢复可用
F17.06-08 | outcome | 本人 | 另一 Agent 对话 | 重启后重新提问 | 得到对应本轮的新答
F17.06-09 | action | 本人 | Code 编辑 | 打开原对象 | 能核对当前状态
F17.06-10 | action | 本人 | 更多操作 | 点击 | 显示恢复
F17.06-11 | action | 本人 | 恢复 | 等待启动完成 | 原对象恢复运行
F17.06-12 | action | 本人 | 原对话输入框 | 输入全新问题 | 仍是原私聊
F17.06-13 | action | 本人 | 发送 | 点击 | 提交问题
F17.06-14 | outcome | 本人 | 原会话 | 核对前后消息 | 原记录保留，收到 Code 对新问题的回答
F17.06-15 | recovery | 本人 | 停用 | 另次中断操作响应 | 未获结果前不宣称已停
F17.06-16 | recovery | 本人 | 对话详情 | 重读状态后再决定操作 | 按实际结果显示，避免重复启停

## F17.07　重置自建 Agent

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 创建、启停与重置 · 首轮 · 旅程 52、52.2、52.4

- **开始前**　已有自建测试 Agent，已记录原配置与工作目录
- **准备**　可重置的测试 Agent，保留表待定
- **结果**　取消后保留原消息。确认后清空本账号的私聊和上下文，保留配置与工作目录。最终保留规则待确认
- **已有参考**　[main-agent-reset.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs)、[agent-panel-reset.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/panel/agent-panel-reset.test.tsx)　旧用例清除工作目录，与暂定要求有差异

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.07-01 | action | 本人 | Code 私聊输入框 | 要求给红茶、咖啡编号 | 问题可见
F17.07-02 | action | 本人 | 发送 | 提交问题 | 记录原回答和顺序
F17.07-03 | action | 本人 | 标题 | 打开自建 Agent 资料 | 身份与原会话一致
F17.07-04 | action | 本人 | 编辑 | 记录配置和工作目录 | 可供重置前后比对
F17.07-05 | action | 本人 | 更多操作 | 展开菜单 | 出现重置 Agent
F17.07-06 | action | 本人 | 重置 Agent | 点击 | 预览目标和清除范围
F17.07-07 | recovery | 本人 | 取消 | 点击 | 无清除写入，原配置不变
F17.07-08 | recovery | 本人 | 原私聊 | 重开检查 | 原问题和回答仍在
F17.07-09 | action | 本人 | 编辑 | 回到同一个 Code | 原配置可核对
F17.07-10 | action | 本人 | 更多操作 | 点击 | 重新打开菜单
F17.07-11 | action | 本人 | 重置 Agent | 点击 | 出现同一对象的确认框
F17.07-12 | action | 本人 | 确认重置 | 点击 | 只提交一次
F17.07-13 | outcome | 本人 | 原私聊 | 重开 | 本账号旧私聊消息清空
F17.07-14 | outcome | 本人 | 输入框 | 仅输入“反过来” | 未重述旧物品
F17.07-15 | outcome | 本人 | 发送 | 核对后续回答 | 不复用重置前的红茶、咖啡上下文
F17.07-16 | 待裁定 | 本人 | 编辑页配置 | 逐项对照原接入、模型与设置 | 暂定保留配置，待 #3139 明确保留表
F17.07-17 | 待裁定 | 本人 | 工作目录 | 重开核对原路径 | 暂定保留工作目录，待 #3139 裁定
F17.07-18 | recovery | 本人 | 原对象详情 | 重置结果不明时先回读 | 未核实前不重复发起清除
F17.07-19 | 建议补测 | 本人 | 确认重置 | 同一次确认快速重复点击 | 建议核对实际只执行一次重置
F17.07-20 | 建议补测 | 本人 | 确认弹窗关闭 | 若有关闭入口，另轮关闭 | 建议核对未清除原消息或设置
