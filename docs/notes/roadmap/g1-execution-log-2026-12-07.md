# ROADMAP G1 · 0.5.5.5 发版后 E2E 实测记录（第 2 轮，2026-12-07）

- 指令：协调者 2026-12-07，「ROADMAP G1 发版后 E2E 按 mobe-e2e skill 执行并报 PASS/FAIL/BLOCKED」；E2E-004 无凭据按 BLOCKED 报，不借用他人凭据。
- 被测源：`5a4a15dd5031d5c88d6c11c02142878058b7b09e`（`v0.5.5.5`，`stable`，`nightly` 同指），VERSION `0.5.5.5`。
- 执行环境：Linux x86_64，Python 3.12.16，Rust 1.93.1，uv 锁定依赖。隔离工作树，每场景独立的 HOME、XDG 目录、`MOBE_HOME`、`HARNESS_STATE_DIR`、临时目录与 uv 缓存；继承的 `DBUS_*`、代理与身份变量已清除。本机没有 `~/.mobe`，运行前后都没有。
- 取证时间：2026-12-07 02:57–03:10 UTC。原始 runner 输出留在执行机的取证目录，没有入库；本记录只摘录最终行与断言摘要。

## 结论

| 场景 | 命令 | 最终 RESULT | 分类 |
|---|---|---|---|
| E2E-007 四个 Lark adapter | `uv run --locked --python 3.12 python contract/e2e/run-four-lark-adapters.py` | `RESULT PASS E2E-007 four-lark-adapters pass=5 fail=0 blocked=0` | **PASS** |
| E2E-011 Lark App onboarding | `uv run --locked --python 3.12 python contract/e2e/run-lark-app-onboarding.py` | `RESULT PASS E2E-011 lark-app-onboarding pass=16 fail=0 blocked=0` | **PASS** |
| E2E-004 Feishu 用户/adapter 往返 | `uv run --locked --python 3.12 python contract/e2e/run-feishu-roundtrip.py` | `RESULT BLOCKED E2E-004 feishu-roundtrip verified=0/16 required executable is missing: /opt/homebrew/bin/lark-cli` | **BLOCKED** |

**G1 第 2 轮未完成。** 通过判据要求的三条里，E2E-004 没有执行任何断言。BLOCKED 不是 PASS。

## 预检

| 项 | 结果 |
|---|---|
| `uv sync --locked --extra test` | PASS，exit 0 |
| `MOBE_BIN` 固定为被测树的 `.venv/bin/mobe` | PASS |
| `mobe version --json` | `packageVersion 0.5.5.5`，`installOrigin` 为被测工作树 |
| `MOBE_HOME` 不等于 `~/.mobe`，等于 `HARNESS_E2E_HOME` | PASS |
| 原生 actor 引擎 | 首次 `uv sync` 未构建；补 `MOBE_BUILD_NATIVE=1 uv sync --locked --extra test --reinstall-package mobe` 后 PASS |
| `lark-cli auth status --json --verify` | 未执行：本机没有 `lark-cli` |
| 专用 E2E App、bot、测试群 | 未核对：需要专用 E2E App 凭据，本机没有，按指令不借用 |

## E2E-007（PASS，第 3 次运行）

五项断言全部通过：`adapter-add`、`four-online`、`ps-four-online`、`desired-state`、`restart-restore`。运行 03:05:41–03:06:47 UTC，66 秒。结束后残留测试进程 0 个，残留临时目录 0 个。

**前两次运行是 FAIL，原因在执行环境，不在被测产品。** 两次的最终行相同：

```
RESULT FAIL E2E-007 four-lark-adapters mobe init --no-service --json exited 1; … {"ok":false,"code":"DAEMON_START_FAILED","error":"daemon exited during startup with status 1","data":{"phase":"startup","errorType":"processExit","exitCode":1,…,"daemonEvents":[],"phasesSeen":0,…}}
RESULT FAIL E2E-007 four-lark-adapters pass=1 fail=1 blocked=0
```

daemon 启动日志（第二次运行保留的现场）：

```
{"ok":false,"error":"actor backend 'native' cannot use mobe._core.actors: the compiled extension is not importable (source checkout: run `MOBE_BUILD_NATIVE=1 uv sync --reinstall-package mobe`); fail closed without falling back",…}
```

发布源默认使用原生 actor 引擎，源码检出需要显式构建该扩展；执行人按 skill 预检只跑了 `uv sync --extra test`，没有构建原生引擎。daemon 按「fail closed、不回退」的设计拒绝启动。按报错给出的命令重建后，同一提交通过。两次 FAIL 的原始输出在执行机保留，不改写。

## E2E-011（PASS，第 1 次运行）

16 项断言全部通过，包括 `env-shortcircuit`（零次 accounts 端点请求）、`non-interactive-refusal`（结构化 `USER_ACTION_REQUIRED`）、`device-authorization-flow`（对 loopback 替身 4 次请求）、`evidence-sanitized`。运行 03:07:10–03:07:35 UTC，25 秒。结束后残留测试进程 0 个，残留临时目录 0 个。

## E2E-004（BLOCKED，第 1 次运行）

```
RESULT BLOCKED E2E-004 feishu-roundtrip verified=0/16 required executable is missing: /opt/homebrew/bin/lark-cli
```

runner 退出码 2，16 项断言全部 BLOCKED，没有执行。缺的东西：

1. `lark-cli`，且 runner 把路径固定为 `/opt/homebrew/bin/lark-cli`（macOS Homebrew 路径）。
2. 专用 E2E App 的凭据。runner 从 `~/.mobe/channels.json` 与 runner 读取的专用 E2E App 凭据文件取得，或由 `MOBE_E2E_LARK_APP_ID`、`MOBE_E2E_LARK_APP_SECRET`、`MOBE_E2E_LARK_CHAT_ID` 注入。
3. 一个已通过 `lark-cli auth status --json --verify` 的用户身份。

这是环境/前提缺失，不是产品缺陷。解除阻塞需要的动作：在一台装有 `lark-cli`、持有专用 E2E App 凭据的 macOS 机器上，由 owner 或其授权的人执行同一条命令，并在运行前提醒测试群成员。E2E-004 会在专用测试群里产生可见的消息、表情与回复。

## 可见副作用与清理

- E2E-007 与 E2E-011 不接触真实 Lark：前者用假 Lark worker 与假 secret，后者把 accounts 端点钉在 loopback 替身。**执行人没有独立验证运行期间的网络流量**，「没有向真实 accounts 主机发请求」依据的是 runner 的代码与它自己的断言（`env-shortcircuit`、`existing-app-registration-only`）。
- 没有触碰生产 Lark App、生产 daemon、`~/.mobe` 或 systemd/launchd 单元。
- 没有打印任何 secret。

## 未验证

- E2E-004 的全部 16 项断言。
- macOS 与 Windows 上同一提交的 E2E-007、E2E-011：本记录只有 Linux x86_64。
- credentialed 闸门 `e2e-macos-credentialed.yml` 与 isolated 闸门 `e2e-macos-isolated.yml` 没有派发。
