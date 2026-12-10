# GUI14 · 动态与通知的不可用能力

2026-12-11，macOS arm64，Node 26.8.1、Python 3.12.14、Chrome 159。源码基线为 dev `4c10df02a86e35e8aa9f1a5c115bb9c7d2b7a518`。从该源码构建共享 GUI，以隔离 home、本机回环 daemon 和测试用本地身份运行。验收范围是 ACC-6 中的 13 项，余下 20 项由 GUI15 验收。

## 方法和观察

每行均在真实 `daemon.catalog` 中得到 `state=unsupported`、`callable=false`、`reason=DECLARED_ONLY`。对每个方法分别取 OpenAPI 的成功场景参数，通过测试 daemon 的 IPC 调用，13 次均得到 `METHOD_NOT_FOUND`，错误明细中的方法名与请求一致，原因为 `DECLARED_ONLY`。GUI 的会话目录包含可用的 `message.send`，不含下列 13 项。测试从打开 GUI 前开始观察浏览器网络，在手机宽度 390、桌面宽度 1440 和后续聊天操作期间，两族请求合计 0。

| 方法 | 共享页面或动作 | 在真实 GUI 的观察 | 结果 |
|---|---|---|---|
| `feed.list` | 侧栏「动态」、动态列表 | 两种宽度下侧栏可操作，动态入口和动态页均未出现 | PASS |
| `feed.status` | 侧栏动态未读角标 | 动态入口隐藏，未发起角标读取 | PASS |
| `feed.get` | 读取指定动态 | 通过聊天里的动态引用尝试打开，未进入详情，未发起读取 | PASS |
| `feed.like.set` | 卡片点赞与取消 | 动态页不可进入，卡片操作不可达，未发起写入 | PASS |
| `feed.save.set` | 卡片收藏与取消 | 动态页不可进入，卡片操作不可达，未发起写入 | PASS |
| `feed.read` | 卡片停留后标记已读 | 无卡片挂载，未发起已读请求 | PASS |
| `feed.related.list` | 筛选「与我有关」 | 动态页不可进入，筛选不可达 | PASS |
| `feed.replies.list` | 卡片展开回复 | 动态页不可进入，展开操作不可达 | PASS |
| `feed.ref.resolve` | 点击聊天消息里的动态引用 | 修复前静默回到聊天。修复后提示「动态暂不可用。」，并保留原对话 | PASS（含本次修复） |
| `feed.publish` | 从 recap 分享到动态 | 真实聊天没有「分享到动态」入口，未发起写入。IPC 单独验证发布拒绝；未生成 recap | PASS（不可用路径） |
| `notifications.list` | 点击通知铃铛，进入通知列表 | 两种宽度均无铃铛和通知页 | PASS |
| `notifications.status` | 铃铛未读角标 | 两种宽度均无角标读取 | PASS |
| `notifications.seen` | 打开通知后标记已见 | 铃铛不可操作，未发起已见请求 | PASS |

## 可复跑步骤

从仓库根目录准备锁定依赖。Chrome 使用本机安装，其他环境可通过 `MOBE_BROWSER_EXECUTABLE` 指定 Chromium。

```sh
MOBE_BUILD_SKIP_NATIVE=1 uv sync --locked --extra test
npm --prefix gui ci
npm --prefix gui run build
TMPDIR=/tmp uv run --no-project --python 3.12 python scripts/verify/gui_wiring_acceptance.py --run ACC-6-feed
TMPDIR=/tmp MOBE_ACCEPTANCE_DRIVERS=contract-mock node --test gui/tests/acceptance/feed/feed-mock.acceptance.mjs
```

- 在原 dev 的真实 GUI 打开与测试 Agent 的 1:1 对话，发送一条符合契约的动态引用，点击已送达消息中的引用按钮。原 dev 在 5 秒内没有显示不可用提示，浏览器回归断言失败。此现场只在源码构建复现。
- 本次修复在共享壳的 `gui/src/app/shell/Shell.tsx` 查询目标页的实际可用性。访问被拒时显示既有通知，保留当前路由。修后浏览器验收确认原 Agent 对话标题仍可见。
- 在同一次构建的 Contract Mock 成功场景，从共享搜索框粘贴完整引用，两种宽度均发起 `feed.ref.resolve`，返回 HTTP 200 并定位到对应动态。动态筛选、点赞和通知跳转沿用既有浏览器检查。两种宽度的分享操作均得到剪贴板写入成功，拒绝复制的系统行为未复现。
- 源码浏览器验收使用 reference-abi 和独立 home。正式候选 wheel、原生壳及真实可用的动态发布服务不在本轮实测范围内。
