---
id: FirstConversation
journey: ../journey.yaml
prototype: recorded-preview.html
approved_prototype_sha256: 274855366268d16439c7174c507902703304fd6f753595642b10439b8014a861
resolution: [1920, 1080]
fps: 25
audio: false
focus_mode: none
---

# 首次对话与助手协作

主片按 journey.yaml 的 F01–F14 实际操作。片头显示“原型演示 · 本机模拟”。所有画面来自真实浏览器，字幕独立渲染。

## 复现

1. 在本目录运行 `npm ci`。
2. 运行 `npx playwright install chromium` 准备浏览器。
3. 运行 `npm run rehearse` 检查全部主线操作。
4. 运行 `npm run record` 生成无字幕 WebM、事件和时间线。
5. 运行 `npm run typecheck` 检查渲染组件。
6. 运行 `npm run render` 导出全屏无声 MP4。
7. 运行 `npm run verify` 核对帧数、字幕和音轨。

系统需有 Node.js 22、FFmpeg 和 FFprobe。依赖版本由 package-lock.json 锁定。字体来自随包的 Noto Sans SC，不读取或提交系统字体。

## 镜头顺序

| 步骤 | 画面 | 阅读依据 |
|---|---|---|
| F01 | mobe 首屏→立即加入 | 保留首屏和真实登录入口。 |
| F02 | 示例账号→设备准备→引擎配置 | 显示设备准备中的反馈。 |
| F03 | 准备 Pi→使用 Pi | 读完 3 个步骤后返回。 |
| F04 | 示例密钥→连接→空白聊天 | 明示本机模拟，不输入真实凭据。 |
| F05 | 选择周末任务→手动发送→结果 | 示范按钮只填草稿，发送由 Alice 决定。 |
| F06 | 半小时追问→结合前文回复 | 留出无字幕阅读时间。 |
| F07 | 回复下创建→编辑名称职责→创建 | 保留默认不带私聊的资料说明。 |
| F08 | 输入今天和周五的任务→两项清单 | 不复制原 mobe 私聊作为试聊材料。 |
| F09 | 组织提示→创建 Acme | 先读组织提示，再操作。 |
| F10 | 邀请成员→打开小周邀请 | 使用真实邀请入口打开另一个页面。 |
| F11 | 小周设置→加入 Acme→Alice 见加入结果 | 切换身份时用字幕说明。 |
| F12 | 群名→跨搜索选人和助手→创建 | 创建字幕持续到确认按钮点击结束。 |
| F13 | 小周点名助手→群内任务结果→Alice 同群 | 两页使用同一个助手和同一回复。 |
| F14 | 刷新→mobe 私聊→助手私聊→原群 | 结尾回到原群，保留群内结果。 |

## 素材与时间

当前素材为 119.28 秒，共 2982 帧。WebM 与 MP4 均为 1920 × 1080、每秒 25 帧、无音轨。

实录脚本副本保存在 raw/take-*。字幕在实录后缩短过宽句子，并延长过短区间。当前 record.cjs 已包含同样的字幕规则。

- `raw/trial-*` 保存预演日志；不会写正式素材。
- `raw/take-*` 保存实录原帧、实际事件和末态。
- `public/first-conversation.webm` 只含真实应用画面。
- `timeline.json` 保存实际帧号、字幕、角色和对象标识。
- `out/first-conversation.mp4` 为字幕成片。
- `out/render-verification.json` 保存成片规格和摘要。

帧号以 0 开始，区间左闭右开。录制脚本按实际事件生成字幕区间，不套用旧片时标。静止帧先补齐为每秒 25 帧，再叠字幕。

原型快照与 plan.json 的批准摘要不符时，正式录制会停止。更换拍摄版本前需更新对应批准记录。
