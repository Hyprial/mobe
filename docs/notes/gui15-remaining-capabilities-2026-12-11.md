# GUI15 · ACC-6 账号、设备、Agent 与会话的 20 项不可用验收

2026-12-11，dev `4c10df02a86e35e8aa9f1a5c115bb9c7d2b7a518`，macOS arm64。用源码构建的 GUI、真实 daemon、隔离测试 home 和桌面 Chrome，通过普通界面打开设置、设备、Agent 和聊天。测试 helper 为这个 home 准备已登录的测试主体；两个本地 Agent、一个测试群和两条真实历史消息由同一 daemon 的 IPC 创建。

**20/20 PASS**。下表各行均核对了同一次运行的三处证据：`daemon.catalog` 返回 `unsupported`、`callable=false` 和 `DECLARED_ONLY`；浏览器建立的 GUI 会话没有该方法的可调用能力；从首次载入到查看群聊对象面板，浏览器发送该方法的请求数为 0。页面同时成功打开可用入口，实际发出了 `onboarding.status`、`agent.list`、`agent.cell.get` 和 `conversations.history` 请求。页面脚本异常为 0。

| 方法 | 共享页面与实际操作 | 浏览器观察 | 判定 |
|---|---|---|---|
| `avatar.list` | 通讯录选择 Agent，查看对象面板 | 页面渲染 Avatar 组件；无批量头像查询 | PASS |
| `avatar.image.read` | 查看上述面板头像 | 当前头像无远端图片元素；无分块读取请求 | PASS |
| `avatar.set` | 用户设置及 Agent 编辑页基础信息 | 两处均隐藏“更换头像”入口 | PASS |
| `avatar.image.upload.begin` | 打开 Agent 编辑页 | 无上传控件和文件选择器 | PASS |
| `avatar.image.upload.append` | 检查同一基础信息表单 | 上传入口隐藏；没有发送分块 | PASS |
| `avatar.image.upload.commit` | 检查同一基础信息表单 | 上传入口隐藏；没有提交图片 | PASS |
| `user.profile.get` | 从账号菜单进入用户设置、等到“账号”分组 | 无“显示名称”编辑入口 | PASS |
| `user.profile.set` | 检查用户设置的资料操作 | 无显示名称输入框，不能提交该写操作 | PASS |
| `user.device.list` | 打开侧栏设备弹层 | 仅有“这台设备”回退行，可进入本机设置 | PASS |
| `daemon.restart` | 打开本机设备页 | 管理入口可用；“重启 daemon”按钮隐藏 | PASS |
| `autoupdate.history` | 进入“服务更新与迁移记录” | “自动更新”和“迁移记录”可见；“版本记录”区域隐藏 | PASS |
| `agent.library.list` | 通讯录打开已有 Agent、等到“编辑”可用 | 面板没有“资料库”页签或资料列表 | PASS |
| `conversations.find` | 从通讯录点击给 Agent 发消息 | 正常进入该目标的直聊页，显示发送框；不调用目标查找方法 | PASS |
| `conversations.unread.list` | 最近对话中查看含两条入站消息的测试群 | 群行可见，无未读计数徽标 | PASS |
| `conversations.read.mark` | 进入测试群，滚动至末条消息 | 根据 IPC 返回的两个不同消息 ID 找到历史行；未发送已读标记 | PASS |
| `conversations.title.set` | 打开本测试主体创建的群的对象面板 | 成员列表和静态群聊名称可见，群编辑按钮、群名输入框隐藏 | PASS |
| `conversations.recaps.list` | 展开已写入消息的群聊历史 | 消息正常展示，无 Recap 卡片 | PASS |
| `conversations.recap.status` | 打开同一群的消息区 | 无“总结新消息”操作，无资格查询 | PASS |
| `conversations.recap.request` | 检查同一消息区可用操作 | 没有发起总结的按钮 | PASS |
| `conversations.recap.tags.add` | 检查同一消息区和 Recap 卡片入口 | 无卡片和“＋ 标签”操作 | PASS |

## 复跑

按仓库说明安装 Python 3.12、锁定的 GUI 依赖和 Chromium。独立运行本文件覆盖的 20 项：

```sh
uv sync --frozen --extra test
npm --prefix gui ci
npm --prefix gui run build
MOBE_ACCEPTANCE_DRIVERS=daemon node --test gui/tests/acceptance/shell/remaining-unavailable.acceptance.mjs
```

单测对照：声明与 HTTP 投影测试 70 项通过。头像、用户设置、设备页、Agent 面板、会话入口等五组 GUI 焦点测试共 19 个文件，237 项通过，含 Contract Mock 的可用功能对照。

```sh
uv run pytest -q tests/daemon/ipc/contracts/declared_only/test_declared_only.py
npm --prefix gui test -- tests/features/avatar tests/features/account/settings tests/features/settings/pages tests/features/agents/panel tests/features/chat-entry
```

GUI14 负责动态 10 项与通知 3 项。两份测试进入同一 checkout 后，运行以下命令可顺序复核 ACC-6 全部 33 项。当前 20 项测试会比较运行时声明集合，如果业务线实现或新增了方法，测试会提示重新对账。

```sh
MOBE_ACCEPTANCE_DRIVERS=daemon node --test --test-concurrency=1 gui/tests/acceptance/feed/feed-unavailable.acceptance.mjs gui/tests/acceptance/shell/remaining-unavailable.acceptance.mjs
```

本次实测覆盖桌面源码态的不可用入口；原生壳、窄屏，以及这些方法将来实现后的成功写入和读回均未在本轮执行。

## ACC-6 总入口复验

在 macOS arm64 上通过同一条矩阵命令启动源码构建的真实 daemon 和 Chrome。每组使用独立临时 home。两次都记录了进程退出码、浏览器用例的输出和分组结果。

```sh
TMPDIR=/tmp uv run --no-project --python 3.12 python scripts/verify/gui_wiring_acceptance.py --run ACC-6 --evidence /tmp/acc-6.json
```

| 代码组合 | ACC-6-feed（13 项） | ACC-6-remaining（20 项） | ACC-6 总结果 |
|---|---|---|---|
| dev `4c10df02a`、GUI15 的 `40384a5d9` 和本次矩阵入口 | BLOCKED，checkout 缺 GUI14 的验收文件，没有执行该命令 | PASS，1 个浏览器用例，0 skip，浏览器对这 20 个方法发出 0 次请求 | BLOCKED，退出 2；JSON 保留已运行的 20 项证据 |
| GUI14 `d2c4a5ce4bb4d18b3efb786e35fecd6d696d6f80`、同一份 GUI15 浏览器用例和矩阵入口，在独立 checkout 重新构建 | PASS，13 项 IPC 拒绝均为 `DECLARED_ONLY`，桌面及窄屏无动态或通知请求，对话中的引用保留原会话 | PASS，20 项运行目录、页面与请求观察均通过 | PASS，退出 0；共执行 2 条浏览器命令，含子测试共 3 项，0 skip |

单独执行 `--run ACC-6-remaining` 可复核本卡；`--run ACC-6-feed` 复核 GUI14。总入口按两份文件分别取证，任一命令失败均使总结果为 FAIL。GUI14 尚未注册、文件缺失，或命令退出 0 却没有输出该组的验收观察时，总结果为 BLOCKED。矩阵焦点测试覆盖这些情况和登记了入口但缺少脚本的 checkout，15 项通过。
