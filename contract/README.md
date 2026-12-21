# mobe cross-implementation contracts

Language-neutral contract corpus for the Python product: golden samples,
schemas and executable runners. It started as Phase 0, which froze the
observable behaviour of the retired TypeScript mobe; see
[History](#history-typescript-reference) for those instructions.

## 语料地图（按 `ls contract/` 重建，2026-12-21）

契约族按**外部可观察行为面**组织，不随 `src/mobe` 内部模块重构而变动——
内部搬家时这里是回归验证的支点。"钉住的产品面"列按现行布局（`core`、`cli`、`gui`、`kernel`）写。
标「已退役」「历史」的目录保留原文作记录，不再约束实现。

| 目录 | 语料 | 钉住的产品面 |
|---|---|---|
| `wire/` | golden/（v1 信封 fixture + 声明式期望）、trajectory、消息发送者认证、daemon bootstrap 认证、本机 IPC 端点约定 | kernel 的 wire 词汇表、core 的消息面、本机 IPC 端点（POSIX socket / Windows pipe） |
| `daemon-request/` | `openapi.json`（由 `MethodSpec` 生成的投影）、各方法族说明、Contract Mock 语料 | core `edge/api` 的 Daemon Request 面；GUI 与 CLI 的唯一请求契约 |
| `http-request/` | `http-contract.v1.json`、`validate.py` | 本机 HTTP 请求入口（`src/mobe/gui/request/`）的状态与错误表 |
| `gui-session/` | README（规范）、gui-session.v1.json（路由/头/cookie/限额/封闭错误表/会话体 schema/版本协商） | GUI 浏览器会话契约：JS 客户端与同源 Python 会话 host（`src/mobe/gui/host/`）之间的 `/daemon/*`；`gui/tests/daemon-request-host/` 经 `gui/tests/support/python-host.ts` 对到该语料，`tests/shell/gui/host/` 把 host 常量对到该语料，不进 `run-all.sh` |
| `gui-live/` | README | 已退役的本机 GUI host 传输，只作记录 |
| `cli/` | README、surface.json（命令面快照）、gui-startup-record.v1.json（`mobe gui --json` 启动记录） | cli 命令面快照与 GUI 启动记录；由 `tests/shell/cli/surface/` 与 `tests/tooling/contracts/cli_startup/` 校验，不进 `run-all.sh` |
| `cli-blackbox/` | 调用已安装的 `mobe`，断言 JSON/退出行为 | cli 对外契约（`mobe.cli:main`） |
| `mcp-tools/` | 经固定身份 server 调用全部公开 MCP 工具（官方 SDK + fake daemon） | core 的 MCP 工具面 |
| `daemon-lifecycle/` | 干净启动与崩溃启动走同一 desired-state 恢复路径；交互 turn 上报 | core 生命周期与恢复 |
| `parent-process-binding/` | README | kernel 的子进程生命周期绑定 |
| `workers/` | python-worker、pi-attach-probe 的进程协议 schema + 帧校验 | core runtime 的 worker 进程协议 |
| `agent-teleport/` | README（key、帧、chunk 语义与错误码） | core 的 agent teleport wire |
| `inbox-watch/` | cases/（双 lane 事件流黄金用例）、README | 各客户端 harness 共用的收件箱等待状态机 |
| `pac/` | context、events、remote | core 的 PAC 派单域 |
| `work-items/` | README、journal-history | OrgFS 中的工作文档 |
| `identity/` | Agent 寻址与命名、秘钥存储、设备工具、home 访问边界等单项契约 | core 的身份、Agent 与本机操作员方法 |
| `fixtures/` | generic-authorization、org-membership、provider-keys、user-key 样例 | 供其他语料与测试共用的固定数据 |
| `org-network/` | 组织网络状态、成员、邀请预览、迁移 | core 的组织网络面 |
| `org-create-recovery.md` | `org.create` 幂等恢复 | core 的组织创建 |
| `orgfs/` | local-space-purge | core 的 OrgFS 本地空间清理 |
| `service-connect/` | fixtures.json、设备 ID 样例 | 服务连接（baseline-C） |
| `service-grants/` | README | 同版本设备之间的服务授权文档 |
| `adapters/` | identity-authority-v1、migration-v1、platform-provenance-v1、shared-channel-v1（各含 schema 与 cases） | core `edge/adapters/platform` 的平台接入行为 |
| `adapter-pins/` | README | 已退役的条件绑定（I6-4），只作记录 |
| `lark-authorization/` | README | 已配置 Lark App 的授权服务 |
| `sidecar-tailcat/` | 协议 v8 golden 样例、DM 与邀请预览 | `mobe-tailcat` 边车的 stdio 协议 |
| `tailcat-admission/` | README、redeem-proof | 历史 v7 准入契约；redeem-proof 仍适用于 v8 |
| `tailnet-credentials/` | golden、README | tailnet 凭据引导与准备 |
| `mobile-bridge/` | README | 原生移动壳桥接错误 |
| `release/` | changelog.schema.json、stable.schema.json、track-release.schema.json、track-pointer.schema.json | 发布元数据 |
| `rename/` | contract-align-report.md | 产品改名时的名称对账报告（历史） |
| `e2e/` | 可执行端到端流程与证据闸门（E2E-001…，ROADMAP.md G1 的载体） | 全链路（跨模块验收） |

根部文件：`run-all.sh`（总 runner）、`python-resolver.sh`（解释器解析）、`org-create-recovery.md`。

## Running the corpus

`run-all.sh` resolves one Python interpreter for every Python-backed corpus:
an explicitly set `MOBE_PYTHON`, this checkout's `.venv/bin/python`, a non-empty
`VIRTUAL_ENV`, then `python3` on `PATH`. Each selected source is authoritative:
an empty explicit override, broken link, directory, non-executable, invalid
Python identity, Python older than 3.12, or missing project dependency fails
before any child corpus runs instead of falling through to a different Python.
The error includes the selected source and path plus actionable
`uv sync --extra test` guidance for dependency failures.

The aggregate runner resolves the CLI independently, in strict order:
`--mobe`, `MOBE_BIN`, this checkout's executable `.venv/bin/mobe`, then `mobe`
on `PATH`. An explicitly selected empty, missing, broken, directory, or
non-executable CLI fails with its source and path instead of silently falling
through. The standalone
`cli-blackbox/run.sh` deliberately omits the repository default so a copied
language-neutral corpus can continue to test a TS CLI from `MOBE_BIN` or PATH.

### Run against the Python implementation

After installing the Python CLI into an isolated uv environment:

```sh
uv sync --extra test
uv run --project . python -m mobe.cli version --json
./contract/run-all.sh --mobe "$(uv run --project . which mobe)" --doctor-schema sealed
```

To select a different interpreter explicitly, including a path containing
spaces:

```sh
MOBE_PYTHON=/path/to/python ./contract/run-all.sh --isolated-only
```

Alternatively, install it as a uv tool and select that executable explicitly:

```sh
uv tool install --force .
./contract/run-all.sh --mobe "$(uv tool dir --bin)/mobe" --doctor-schema sealed
```

The CLI runner now starts a test-owned daemon after completing its stopped-state
checks, so the full 11-case gate is hermetic and expected to be green.

## Hermetic run (local)

Without a live reference daemon or network, the hermetic runner still validates
the local CLI surface and both corpora. It is a local command: no CI workflow
runs `run-all.sh`. Run it when a change affects the corpora.

```sh
./contract/run-all.sh --isolated-only
```

The CLI black-box runner calls `init` only with disposable `MOBE_HOME` and
`HARNESS_STATE_DIR` roots, then gracefully stops that exact daemon. It never
calls `start`, `down`, `upgrade`, or the ambient daemon socket.

The daemon lifecycle runner uses only temporary state and fake provider,
transport, and inbox ports. Durable state is the inbox/SQLite responsibility;
there is no second storage-supervision port. It never starts the ambient daemon
or touches the user's service manager.

The MCP runner drives the fixed-identity server shared by the stdio Channel and
`agent-channel` entry points through the SDK's in-memory client transport. Its
stateless daemon proxy uses a fake connection; it binds no host port or ambient
Unix socket and retains no inbox data.

The executable daemon and uv scenarios are fully isolated and safe to run
locally:

```sh
uv run python contract/e2e/run-daemon-restart-survival.py
uv run python contract/e2e/run-pin-restart-survival.py
uv run python contract/e2e/run-dual-instance-roundtrip.py
uv run python contract/e2e/run-uv-install-flow.py
```

They use temporary state/tool/bin/cache/home directories, runner-owned daemon
PIDs and sockets, and a disposable local Git remote; they never push the real
`dev` branch or change ambient uv tools.

## History: TypeScript reference

Phase 0 froze observable TS mobe behavior before Python product code was
written. The TS CLI is no longer in this repository; the commands below are kept
as a record.

With the globally installed/source-built TS `mobe` and its daemon running:

```sh
./contract/run-all.sh
```

For the strict sealed-source baseline (`dev@71ea88c`):

```sh
./contract/run-all.sh --mobe /path/to/71ea88c/dist/cli.js --doctor-schema sealed
```

This also runs the read-only live `daemon status`, `doctor`, `message targets` and
`host list` checks against a daemon the runner starts in its temporary home. All
write-shaped CLI probes use temporary isolated state and stop before daemon
delivery. See `cli-blackbox/README.md` for the exact safety boundary.

To select a particular TS binary:

```sh
./contract/run-all.sh --mobe ../harness-bridge-ts/dist/cli.js
```

The selected path must itself be executable. If invoking TS through Node is
required, provide a small executable wrapper as `--mobe`.
