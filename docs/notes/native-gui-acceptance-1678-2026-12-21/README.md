# native 上的完整 GUI 验收（#1678）

2026-12-21，提交 `fec06dd4d93e56cf232416d7e37cd84718434e50`，macOS arm64，系统 Chrome，隔离 home。
按[设计](../../design/native-only-actor-backend-2026-12-21.md)第 6 节的命令，以 `MOBE_ACCEPTANCE_ACTOR_BACKEND=native` 逐个文件运行全部 29 个 `*.acceptance.mjs`，共约 25 分钟。

结论：没有发现只在 native 上稳定失败的文件。23 个文件首次即通过；5 个在两种后端和未修改的 dev 上以相同错误失败；1 个首次失败、重跑 4 次全部通过。

## 首次完整运行

load 为该文件启动时的 1 分钟值。

| 文件 | 通过 | 失败 | 用时 | load | 结论 |
|---|---|---|---|---|---|
| `agents/agent-create-loss.acceptance.mjs` | 1 | 0 | 37s | 18.42 | PASS |
| `agents/entry-change.acceptance.mjs` | 0 | 1 | 55s | 15.51 | 既有问题（#1806） |
| `agents/lark-unbind.acceptance.mjs` | 0 | 1 | 53s | 20.32 | PASS（重跑 4/4），首次失败原因 UNKNOWN |
| `agents/main-agent-reset.acceptance.mjs` | 1 | 0 | 30s | 14.95 | PASS |
| `agents/member-start.acceptance.mjs` | 1 | 0 | 31s | 13.69 | PASS |
| `chat/chat-daemon.acceptance.mjs` | 4 | 0 | 119s | 12.65 | PASS（#1695 的两项本次未出现，仅一次） |
| `chat/chat-mock.acceptance.mjs` | 1 | 0 | 37s | 10.95 | PASS |
| `chat/group-daemon-admin.acceptance.mjs` | 2 | 1 | 102s | 9.93 | 既有问题（#1806） |
| `chat/group-daemon-flow.acceptance.mjs` | 3 | 0 | 98s | 14.78 | PASS |
| `chat/recap-draft.acceptance.mjs` | 2 | 0 | 52s | 16.42 | PASS |
| `feed/feed-mock.acceptance.mjs` | 1 | 0 | 40s | 14.08 | PASS |
| `feed/feed-unavailable.acceptance.mjs` | 2 | 0 | 38s | 11.93 | PASS |
| `feed/withdrawal.acceptance.mjs` | 0 | 2 | 75s | 12.20 | 既有问题（#1806） |
| `org/contacts-local-user.acceptance.mjs` | 2 | 0 | 41s | 10.62 | PASS |
| `org/contacts-members.acceptance.mjs` | 1 | 0 | 32s | 10.39 | PASS |
| `org/org-create.acceptance.mjs` | 2 | 0 | 44s | 9.72 | PASS |
| `org/org-invite.acceptance.mjs` | 5 | 0 | 87s | 14.67 | PASS |
| `org/org-surfaces.acceptance.mjs` | 1 | 0 | 41s | 13.21 | PASS |
| `org/org-unknown.acceptance.mjs` | 4 | 0 | 98s | 14.29 | PASS |
| `shell/dev-tools.acceptance.mjs` | 4 | 0 | 98s | 15.94 | PASS |
| `shell/lifecycle.acceptance.mjs` | 4 | 0 | 64s | 13.90 | PASS（一项 NOT_RUN，见下） |
| `shell/live-source.acceptance.mjs` | 3 | 0 | 55s | 12.21 | PASS |
| `shell/login-transition.acceptance.mjs` | 2 | 0 | 44s | 12.25 | PASS |
| `shell/mobile-footer.acceptance.mjs` | 5 | 0 | 11s | 15.24 | PASS |
| `shell/mobile-input-zoom.acceptance.mjs` | 3 | 0 | 7s | 18.47 | PASS |
| `shell/mobile-pairing-scroll.acceptance.mjs` | 7 | 0 | 13s | 28.04 | PASS |
| `shell/native-status.acceptance.mjs` | 0 | 1 | 1s | 29.84 | 既有问题（#1806） |
| `shell/remaining-unavailable.acceptance.mjs` | 0 | 1 | 15s | 29.84 | 既有问题（#1806） |
| `shell/settings.acceptance.mjs` | 2 | 0 | 100s | 25.08 | PASS |

## 失败归因

同一提交上两种后端交替重跑。按线主裁定，两种后端各 2 次结果全部相同即停止，否则各跑 4 次。前五个文件随后在未修改的 dev `e9db6a82b9ba8f0437091969a3d58e46e3b49e48` 上各跑一次。

| 文件 | native | reference-abi | dev | 首个错误 |
|---|---|---|---|---|
| `agents/entry-change` | 失败 2/2 | 失败 2/2 | 失败 | 入口成员列表中没有选项 `alpha`，30 秒超时 |
| `chat/group-daemon-admin` | 失败 2/2 | 失败 2/2 | 失败 | 没有搜索框「搜索成员」，20 秒超时 |
| `feed/withdrawal` | 失败 2/2 | 失败 2/2 | 失败 | 「还没有动态。」没有出现，12 秒超时 |
| `shell/native-status` | 失败 2/2 | 失败 2/2 | 失败 | 第 25 行 `true !== false`；该测试不启动 daemon |
| `shell/remaining-unavailable` | 失败 2/2 | 失败 2/2 | 失败 | `SENDER_NOT_AUTHENTICATED` |
| `agents/lark-unbind` | 通过 4/4 | 通过 4/4 | 未跑 | 首次完整运行中失败一次（load 20）：没有按钮 `lark-e1-test`，20 秒超时 |

重跑时 load 约 8–50。前五个文件的原因没有查明，登记在 #1806。

## 容器镜像

提交 `1922403790`，Docker（linux/arm64），各构建并启动一次。构建经由本机代理，代理参数只由测试时的包装脚本传入。

| 命令 | 构建并就绪 | 健康检查 | 容器内引擎 | 停止后残留容器 |
|---|---|---|---|---|
| `make accept-gui MODE=normal` | 401 s | 200 | 可导入，ABI 1 | 0 |
| `make debug-gui MODE=normal` | 208 s（复用已缓存的层） | 200 | 可导入，ABI 1 | 0 |

第一次构建失败：构建上下文缺少 `pyproject.toml` 强制打包的 `skills/mobe`。补上后重建通过。

## 未覆盖

- 容器只检查了启动、健康检查与引擎导入，没有在其中运行浏览器验收；`MODE=dev` 没有运行。

- `lark-unbind` 首次失败的原因：UNKNOWN。
- 只在 macOS arm64 上运行，没有在 Linux 上运行。
- `desktop-visual`：合入前 BLOCKED，该作业只在 dev 上运行。替代检查：在没有编译引擎的干净副本中，`source-gui.sh` 不设后端变量即可启动 contract-mock GUI。它不覆盖打包后的应用与截图。
