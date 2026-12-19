# GUI 第一批实测 · 共享变量与提示动效

2026-12-19，设计 #1318，实施 #1342。对照基线 `ae08ee67eae78a7d1b7e1712edb9535e50db5588`。对应[视觉对照与分批方案](../design/gui-refresh-1316.md)的 T01–T10。

## 可见变化

左列为基线，右列为本批。上排浅色，下排深色。两列各取 1440 × 900 的同一通知按钮和组织菜单，按钮局部放大三倍，菜单下缘保持原尺寸。按钮用 Shift+Tab 再 Tab 回到键盘焦点，菜单由组织切换按钮打开。

![浅深主题下的数字徽标、焦点外圈和菜单阴影前后对照](gui-refresh-batch1.png)

- 数字徽标白字对比度从 **3.91∶1 提高到 5.21∶1**。键盘外圈从 2px 增至 3px，偏移仍为 2px。保留危险按钮、无字红点和提及的配色。
- 悬浮菜单的主阴影变宽、减淡。小浮层和对话框继续用各自的阴影。15px 阅读字号、1.6 行高、18px 小节标题、留白、圆角、贴面控件阴影与 44px 表单高度供后续控件使用，全局字号仍为 16px。
- 共享 [App](../../gui/src/App.tsx) 挂载 [MotionProvider](../../gui/src/components/motion/index.ts)。首个接入点 [ToastHost](../../gui/src/components/ToastHost.tsx) 在新提示插入时做 120ms 淡入。播报区域、按钮、关闭时机和自动消失计时均由原组件管理。

## 测量和复核

使用 Python 会话 host 和 Contract Mock 的 `onboarding.status=first-run-recorded`、`notifications.list=three-kinds`、`org.list=multi-org-with-sub-org`、`org.join.preview=target`、`org.join=all-steps-executed`。从契约的 `target` 样例读取邀请链接，核对组织并确认加入以触发提示。此操作只验证展示。

| 观察项 | 结果 |
| --- | --- |
| Chromium，宽 1440、821、820、760，高 900 | 浅色普通模式和深色减弱模式共 8 组，按钮中心未移动，页面无水平溢出 |
| 提示节点逐帧采样 | 基线均无中间帧。本批普通模式每次采到 7 帧透明度介于 0 和 1 之间，减弱模式均为 0 帧。最终透明度均为 1。帧数受刷新率影响，不作为固定阈值 |
| [浏览器回归](../../gui/tests/shell-popover-browser.mjs) | 两主题检查数字对比度 ≥4.5、焦点环与父背景合成后的对比度 ≥3、按钮 ≥24 × 24 及中心和两侧命中。普通模式暂停到动画中点，再切换到减弱模式，检查最终状态 |
| [组件测试](../../gui/tests/components/motion.test.tsx) | 六种预设接受源文件的毫秒值和生产压缩后的秒值。覆盖首帧、历史、重开、超时、退出不可交互、无动画能力与偏好变更。退出逻辑用模拟播放控制器验证 |
| 双入口 | `npm --prefix gui run test:popover` 通过 6 项，含开发与普通入口、隔离 daemon 本地成员样例。`verify:dev-browser-parity` 通过 17 项，`test:long-text` 通过 5 项 |

## 体积和边界

两次均用 `npm --prefix gui run build`，对 `gui/dist/assets` 内每个 JS 和 CSS 文件单独执行 `gzipSync(bytes, { level: 9 })` 后求和，开发工具目录不计入。

| 构建 | JS 字节 | CSS 字节 | 合计字节 |
| --- | ---: | ---: | ---: |
| 基线 | 435,043 | 76,231 | 511,274 |
| 第一批 | 439,360 | 76,441 | 515,801 |
| 增量 | 4,317 | 210 | **4,527** |

首批在 40 KiB 预算内。`motion@15.0.3` 的 `motion/react-mini` 播放有限的透明度和位移预设，`motion/react` 提供 `AnimatePresence` 与 `usePresence`。共享层监听系统偏好，只有明确允许且浏览器支持动画时才播放。首批生产入口仅使用 `feedback`，未使用的退出层可被构建移除。第 2 批实际接入列表与浮层时须复测总增量和交互。

[扫描器](../../scripts/ci/check_gui_motion.mjs)在旧代码中找到 12 个时序声明。头像循环、聊天定位、动态高亮、加载和开关保留原节奏，数值和曲线迁入 [tokens.css](../../gui/src/styles/tokens.css)。`gui-unit` 在安装锁定依赖后运行自测和扫描，无存量豁免。业务定时器不受此规则影响。

原生壳、跨平台 WebView、读屏器和真实账号加入组织为 UNKNOWN。群聊轴线和首行间距属于第 3 批。导览和首次使用旅程由 #1265 跟踪。
