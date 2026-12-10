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
