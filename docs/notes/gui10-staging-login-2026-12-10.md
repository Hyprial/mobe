# GUI10 安装态首次登录记录（2026-12-10）

执行环境为 macOS ARM、独立 CPython 3.12 环境、Chrome 和真实 daemon。操作按[安装态登录指南](../guides/gui-installed-staging-login.md)执行，GUI 启动参数为 `--json --no-open --port 0 --stdin-stop`。时间为北京时间。

| 安装来源 | 内置 sourceCommit | macOS ARM wheel SHA-256 |
|---|---|---|
| 本机从当时的 dev 构建，版本 `0.5.5.7+gf39d93d` | `f39d93df94f34ffb8961384db177a9573a8c3206` | `cfe9e6bb7d2dfdd609c4f5d4501f52e8bfc5af1732154acfd002dcb367fa8a10` |
| 发布线 nightly，版本 `0.5.5.7+g01f81b0` | `01f81b0ec12c3183e1c22963bdc8f9b3f1a87dee` | `7c76c978c4239fb8644fd7760edb6b966103b934f3e17fa7b88b1cd6278b2205` |

| 安装包及操作 | 结果 | 观察 |
|---|---|---|
| dev 首轮，从空隔离 home 进入设备流 | BLOCKED | 21:28 打开 staging 授权页，设备码到期前测试进程未收到批准。结束时没有账号绑定。 |
| dev 第二轮，从新的空隔离 home 启动并批准 | PASS | 21:51 从“去登录”进入账号页并点击“登录 mobe”。授权页 origin 与 staging issuer 相同。批准后同一 home 的 `settings.homeAccount` 有该 issuer、非空 userId 和 owner。该轮 GUI host PID 为 9571。 |
| dev 第二轮，首次 GUI 窗口进入聊天页 | UNKNOWN | 浏览器探针在写入绑定后结束了这次窗口检查。记录缺少原窗口的已认证页面，界面是否在该窗口完成切换仍待核验。 |
| dev 第二轮，重开同一 home 的 GUI 并刷新 | PASS | 新 GUI host PID 为 10601。聊天页可见；账号设置页显示的主体与真实 daemon 的账号信息一致。刷新页面后账号显示及绑定的 issuer、userId、owner 均一致。daemon 回执为 authenticated、initialized、deviceReady，phase 为 serving。 |
| nightly，从另一个全新环境启动 | PASS 到登录入口 | 真实 daemon 启动，Chrome 显示“登录 mobe”按钮。该次未发起设备授权。 |

GUI10 整体为 **BLOCKED**。发布候选与本地 dev 相差七个提交。待取得可用的 staging 身份窗口，在候选包上完成首次批准、原窗口进入已认证页面和刷新读回；在当时最新 dev 上核实原窗口切换。测试凭据和具体账号标识留在隔离测试环境中。

## 23:21 从最新 dev 串行重测第一台

本轮先单独启动邀请者。macOS ARM 的本地 wheel 版本为 `0.5.5.7+gc0a85c6`，文件 SHA-256 为 `0fa97e4ec61bb5af8ecd7bcafabf5a8b897b0b73422ff49ac22b44b53fd6e1c1`。包内及安装态启动记录的 sourceCommit 均与开测时的 dev `c0a85c6bfa8028027a1201e64152d2bc9e952bdc` 相同。Chrome 配置、home 与 daemon 均重新创建，driver 为 daemon，GUI host PID 为 53131。

| 实际操作 | 结果 |
|---|---|
| 23:21:05 从原 GUI 发起一份设备请求；23:21:50 操作者在 staging 页批准 | PASS，同一浏览器观测到本次用户码对应的批准 HTTP 200，随后隔离 home 写入 staging 账号绑定 |
| 回到原 GUI，在账号页点击一次“刷新账号状态”，读取账号并返回聊天页 | PASS，账号显示与真实账号信息匹配，同一 GUI origin 的聊天页可见 |
| 刷新同一 GUI 页面，再次打开账号页 | PASS，账号显示、绑定 issuer 和 userId 与刷新前一致 |

这次本地 dev 安装包完成了首次登录验收。上述原窗口验证经过一次显式刷新账号状态。发布线 nightly 的验收仍按该候选包自身的证据记录。

当前判定以 23:21 的记录为准：本地 dev 安装包首次登录及原窗口刷新 **PASS**。21:51 那轮的 PASS 仅覆盖绑定及重开读回，原窗口 UNKNOWN 仅描述该次运行。GUI10 整体仍为 **BLOCKED**，剩余验收项为发布候选包自身的首次授权、原窗口账号和刷新读回。

## 12-10 23:55–23:58 正式候选包首次登录

重新核对发布线 macOS arm64 nightly wheel 的 SHA-256 为 `7c76c978c4239fb8644fd7760edb6b966103b934f3e17fa7b88b1cd6278b2205`，在新的 uv venv 安装。GUI 启动记录的 sourceCommit 为 `01f81b0ec12c3183e1c22963bdc8f9b3f1a87dee`，installed 为 true，backend_driver 为 daemon。两个空 home 各用独立 Chrome 配置和 daemon，依次启动 `mobe gui --json --port 0 --no-open --stdin-stop`。

| 角色 | 批准 | 在原 GUI 中操作与读回 |
|---|---|---|
| 邀请者 | 23:55:39，设备批准 HTTP 200，匹配该席发出的请求 | staging 绑定写入；本机账号显示匹配，进入原窗口聊天页；页面重载后账号、issuer、userId 一致。PASS。 |
| 加入者 | 23:57:53，设备批准 HTTP 200，匹配独立请求 | 本机账号显示匹配，原窗口进入聊天并刷新读回同一主体；两个 home 的 userId 确认不同。GitHub 批准前，测试脚本在社交登录回到登录页后重新打开原设备页。此操作单列在 GUI11 测试 PR #604。 |

GUI10 的正式候选包首次登录通过。先前 nightly 的 BLOCKED 描述较早运行。GitHub 自动回到设备页和微信登录的修复验证，分别按 #604 所链接的认证工单独立跟踪。两个测试 home 保留给同一安装的后续 GUI11–13。
