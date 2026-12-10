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

## 可重复的操作与读回

1. 向测试设备负责人取得仅限这次测试的网关授权，使用其返回的模型别名。本轮别名为 `deepseek/deepseek/deepseek-flash`。在 GUI10 的 staging 测试 profile 和独立 HOME、XDG、HARNESS_STATE_DIR 下执行以下命令。令 WHEEL 指向 GUI10 已确认的文件，VENV 指向测试虚拟环境的绝对路径。已经完成 GUI10–11 的同一次安装直接复用。先以 `shasum -a 256 "$WHEEL"` 核对上面的摘要。
2. 用 `uv venv --python 3.12 "$VENV"` 和 `uv pip install --python "$VENV/bin/python" "$WHEEL"` 安装，`"$VENV/bin/mobe" provider list --json` 核对受限 provider，`"$VENV/bin/mobe" gui --json --port 0` 打开正式共享 GUI。测试工作目录须由操作者在测试 home 下单独创建并执行 `git init -q`。
3. 按上表创建后，在通讯录点测试 Agent 名字，进入对象面板，打开「启用」。这是本次实测入口。候选 GUI 及对照 dev 的 `gui/src/app/routes/agents.tsx` 将对象路由到共享面板；旧 AgentDetail 启动对话框已不在当前路由。另有新建表单「创建后立即启动」，源码同样仅传 name，本次将该开关关闭，未按这条路径另计实测。
4. 在浏览器记录 `agent.start` 正常请求体 `{"name":"<本次 Agent ID>"}` 及 HTTP 400。编辑器的空草稿里只手动添加了一个成员；创建后读取的 cell 实际含注册时的默认成员和新增的 `harness` 两条。此差异不能推断多成员时应自动选择其一。缺陷单 #607 跟踪该启动路径。
5. 独立核对时令 TEST_SOCKET 指向当前测试 daemon 的绝对 socket，TEST_AGENT 为此次创建回执的 agent URI。运行以下只读检查。技术人员可在同一专用测试工作目录用公开 `agent.start` 发送 `{"name":"<本次 Agent ID>","harness":"pi","mode":"headless","cwd":"<专用 Git 目录的绝对路径>","approve":true}` 单独诊断。该目录的确认需符合运行程序的信任要求。

```sh
uv run --no-project --python "$VENV/bin/python" python - <<'PY'
import os
from pathlib import Path
from mobe.kernel import daemon_request
socket = Path(os.environ["TEST_SOCKET"])
agent = os.environ["TEST_AGENT"]
def read(method, args):
    return daemon_request(method, args, socket_path=socket, timeout=10, restore_wait=0)
status = read("agent.model.status", {"name": agent, "member": "harness"})
row = next(item for item in read("agent.list", {})["agents"] if item["uri"] == agent)
config = status["binding"]["configuration"]
print(config["harness"], config["mode"], config["model"], status["cell"]["intentMatches"])
print(row["status"], row.get("preferredHarness"))
PY
```

GUI13 沿用此安装与聊天历史。该测试结束后用同一 profile 的 `mobe agent stop <测试名>` 停止工作进程；待所有复测结束后由设备负责人回收测试网关授权，关闭测试 GUI，按 GUI10 指南清理专用测试目录。

## 同一候选包的另一条 GUI 路径

随后在同一组织、同一安装和同一受限模型上新建另一个 Agent。先提交只有名字与测试 Git 工作目录的草稿，打开此 Agent 的成员页，选中创建时登记的自身成员，将它配置为 Claude Code、headless 及相同模型。运行时的 CLI 已安装，位于测试 daemon 可执行搜索路径。检查并发布后，通过与创建回执匹配的主体读取配置，harness 为 claude、模型名匹配、intentMatches=true，cell 的入口就是该成员。

- 通讯录「启用」首次冷启动返回 HTTP 504 IPC_TIMEOUT。未重复点击；稍后从 GUI 刷新并独立读取该 Agent，状态为 online，正常 GUI 发消息得到该 Agent 的模型回复。超时阶段只能标结果未知，后续状态由读回确认。
- 等上一回合结束，再从同一 GUI 正常关闭该 Agent，等待开关和状态回到停止，再显式打开。实际 `agent.stop` HTTP 200，`agent.start` HTTP 200、accepted=true、running=true。刷新页面重新进入，开关为开、显示「运行中 · 本机」，独立 `agent.list` 显示 online，模型与入口保持一致。此轮从创建、保存到启动均经共享 GUI。
- **GUI12 配置与显式启动达到验收条件**，适用以上已测单一自身成员和模型。冷启动 504、另加 Pi 成员时缺 harness 属于仍可复现的路径。对 Pi 自身成员单独配置模型后，通讯录启用还会返回 HARNESS_LAUNCH_UNTRUSTED，因其需要对指定 Git 工作目录显式确认；见 #607。另试将同一模型交给 Jev，配置被 MODEL_CONFIGURATION_INVALID 拒绝。以上结果分别保留。
