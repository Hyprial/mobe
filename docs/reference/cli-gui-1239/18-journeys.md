# 18　同一条任务能否建、查、停、改和删

当前状态：未实现

状态指拟议的长期核查。以下为上海时间 2026-12-21 凌晨的隔离运行，macOS arm64、Python 3.12.14、实际 CLI 与 daemon。涉及宿主的步骤在各自工作树构建 GUI。测试身份、执行者、时长和网络范围见各节。为便于同 [A09、A16](02-findings.md) 对照，保留了 CLI 命令与 IPC、网页请求的不同返回。

后续又跑了一次完整网页验收，见[订阅和连接](20-stream.md)。不同身份条件和汇总器的差异见[第 19 篇](19-controls.md)。

## 先问“我在看谁的任务”

`dev@befc4d4714d0c95c9e74ecf16e5b44e2c0392d28`。按 `gui/tests/acceptance/support/` 的 `withRoot`、`startRealDaemon`、`startActualGui` 和 `launchBrowser`，创建 2 个本机测试 Agent。用第一个的 URI，经 `mobe routine plan`、`add` 登记 1 小时周期的 `qa-run`，`mobe routine list --json` 见 1 条。未等到期，不触发真实模型。

真实 Chromium 正常模式载入，等到已连接。当时没观察到下列三条请求。接下来从同源当前会话主动 POST 到 `/daemon/request/<方法>`，使用会话下发的 view、generation 和 catalog digest，不自填主体。分别传空选择、`agent=qa-cycle`、`agent=qa-neighbor`、`agent=qa-missing`，查状态时额外带 `name=qa-run`。每个单元是独立的实际响应。

| 选择 | M209 routine.list | M215 routine.status | M267 workflow.list |
|---|---|---|---|
| 省略 agent | 500 PAC_PRINCIPAL_UNVERIFIED | 500 PAC_PRINCIPAL_UNVERIFIED | 500 PAC_PRINCIPAL_UNVERIFIED |
| 有任务的 Agent | 200，1 条，名称匹配 | 200，名称匹配、已启用 | 200，0 条 |
| 同一用户的另一个 Agent | 200，0 条 | 500 ROUTINE_NOT_FOUND | 200，0 条 |
| 未注册的名称 | 404 AGENT_NOT_FOUND | 404 AGENT_NOT_FOUND | 404 AGENT_NOT_FOUND |

随后用 CLI 暂停与恢复，每次重读网页状态分别为 200、enabled=false 和 200、enabled=true。CLI 删除后网页列表 200、0 条，状态 500、ROUTINE_NOT_FOUND。第二次 CLI 删除退出 1、INVALID_RESPONSE，再列仍为 0。共 16 次额外同源调用。选择能改变结果，不能把省略参数的 500 当作“这三个方法都不能用”。空工作流集合也不证明已有运行可以展示。两个 Agent 同属一个合成账号，不能用这个结果证明跨 owner 的隔离。

`gui/src/features/agents/impl/api/index.ts:762–784` 已有带选择的读取，`use-agent-directory.ts:12–14` 说明旧页签退场。`src/mobe/core/edge/api/request_catalog/agent/relations.py:696,776,806,847` 可查服务侧的选择逻辑。A16 保持部分对应。这里证明指定参数的请求可达，尚无通过常规页面按钮完成 C187、C205、C206 的证据。应再核对呈现位置、无选择时的引导以及错误码给用户的解释。

## A09　从确实存在的记录删到第二次

`dev@b281d414f334e35b76f69283f0c2f5b4f53b117d`。以 `contract/e2e/_daemon_runner.py` 的 `IsolatedDaemon` 和 `run-selfdrive-routine.py` 的 `install_member_harness`、`personality` 准备合成主人与受控执行端。在隔离目录注册 `cycle-coordinator`，拿返回的 Agent URI。构造 version 2 的 scheduled 任务 `audit-cycle`，schedule.interval 设为 `15m`，task 为隔离测试文本，on_task_timeout 的 action 为 escalate、escalate_to 为测试主人 `user:e2e`。命令均带 `--json`。IPC 指定该测试主人。通过只读连接查 `state/routines.sqlite3` 的 `SELECT yaml_text,enabled FROM routines WHERE name=?`，只取时间、状态与行数。

| 操作 | 独立核对结果 |
|---|---|
| C205 list、C203 plan 文件 | 起初空；校验成功后 IPC 列表仍为空 |
| C204 add 文件 | 清单仅此一条。IPC status 和存储一致，15m、已启用 |
| C209 pause 名称；停止并重启该 daemon | 暂停后 IPC、重启前后存储与重启后 C206 status 均为停用 |
| C208 set 名称 文件 | 仅把间隔改为 30m，存储读到 30m、仍然停用 |
| C210 resume 名称 | 存储 30m、已启用，IPC 状态一致。M208 routine.audit 另读到 addressMigrations、quarantined 两项 |
| C207 remove 名称 | 首次返回 removed=true，IPC 列表空，存储 0 行 |
| M212 routine.remove 再请求；再以 C207 删除同名 | IPC 明确返回 removed=false；CLI 退出 1、INVALID_RESPONSE，CLI 列表和存储都仍为 0 行 |

A09 可稳定落到删除结果的解释。需要决定“已不存在”对重复执行是成功还是领域拒绝；二者都应能与响应损坏分开。检查应验证第二次的用户提示和状态，不应为了追求成功率把错误改写成成功。早先 `a699792a1` 的隔离环境有旧 editable 来源记录，以上读回以重新安装并确认来源的 `b281d414f` 为准。

## 独立场景和一条已登记的问题

同上 `b281d414f`。限定专用 MOBE_BIN、MOBE_E2E_ROOT、MOBE_TEST_TMP_ROOT、临时 HOME 和私有状态目录。各脚本从仓库根按 `uv run --offline --no-sync python contract/e2e/<脚本>` 执行，命令来源和脚本报告的源码提交均核过。模型和 Agent 交互用测试端，跨节点仅同机两个进程。

| 入口 | 结论 | 范围 |
|---|---|---|
| `run-pac-workflow.py` E2E-015 | FAIL | `run-pac-workflow-unified.py:198` 的首条 isolated-chain 未完成。串行入口没有走到跨节点步骤 |
| `run-pac-cross-node.py` 单独运行 | PASS | 两个 daemon 通过回环通信。借用执行者的成功、失败、发起方取消、标志设定与清除、明确返工、离线完成后双方重启、删除例行任务后借用者仍在。不能抵消上一行 |
| `run-selfdrive-routine.py` E2E-016 | PASS | 真实 task 命令与隔离 TASKDATA、TASKRC，来源标志、普通回复不算完成、同一时段去重、重启与清理 |
| `run-routine-template-pac-journal.py` | PASS | 受管派单、精确地址、显式标志与清理 |

| 编号 | 涉及范围 | 观察 | 建议核查动作 |
|---|---|---|---|
| U17 | C186、C188，M272、M273，[KP-182](../known-problems.md#kp-182-e2e-015-本机工作流的首个受管节点在接收任务前到期) | 本机首节点 build 30 秒到期，pac:deadline-expired，review 被取消。`a699792a1` 的单独场景也曾遇到。`b281d414f` 的协议记录止于 thread/start，未见 turn/start；执行者日志有启动、就绪和停止 | 按既有 KP 跟踪。分开记录工作者启动、真正接单、超时和失败通知，不能从进程就绪判断任务已开始 |

失败后的 `state/pac-graph.sqlite3` 中，`workflow:build` 没有 failure_code，后续 `workflow-failure:build` 通知为 TARGET_UNRESOLVED，提示报告接收者需要稳定 UID。两个时间点分开。不能把失败通知的收件人问题推定为先前没有接单的原因。未验证跨物理设备或真实提供者。

## 完整 GUI 验收又跑了一次

`dev@a699792a107839a56789cc1131709b07c42dd097` 单独构建目录，执行 `npm --prefix gui run test:acceptance`。daemon 与 Contract Mock 组合共 69 项，**66 通过、3 失败、0 跳过**，约 1,304 秒。按该脚本自身统计，不能将 66 项都算成真实业务后端。后续版本的专项结果见[第 17 篇](17-changes.md)，未把整套结果平移到其他提交。

- U01，`gui/tests/acceptance/feed/withdrawal.acceptance.mjs:63,114`，桌面与 390 窄屏各一次，撤回后等“还没有动态。”12 秒超时。这里记录的是页面断言失败，历史读回与旧版本文案证据看[原条目](02-findings.md)。
- U02，`gui/tests/acceptance/shell/remaining-unavailable.acceptance.mjs:112`，ACC-6 在准备消息时出现 SENDER_NOT_AUTHENTICATED，未进入 12 项页面断言。本次对那 12 项的页面结论为 BLOCKED。
- 对照 `711da4aa4` 的 64 通过、5 失败，U11 解绑按钮等待、U12 构建文件缺失这次均未复现。保留历史记录，未据单次成功宣布修复。
