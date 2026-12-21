# native 唯一后端：盘点与实测

Status: partial

供[设计](../../design/native-only-actor-backend-2026-12-21.md)（#1676）引用。除另注外：macOS arm64，Python 3.12，引擎源码与 `0da9af5b780eb9721ed1f0faf30a1e363622019c` 相同（到 `a263561f6d` 为止 `crates/` 无变化），隔离 home 与端口。主机同时承载其他工作，1 分钟 load 在 70–249 之间，用时只表示量级。

## Conformance 套件（423 项）

| 后端 | 结果 | 套件用时 |
|---|---|---|
| native，conformance 构建，带 3.14t 模块，三次 | 423 passed，裁决 PASS | 66.9 / 64.1 / 65.3 s |
| native，未提供 3.14t | 422 passed，FREE-03 BLOCKED，退出码 7 | 93.5 s |
| reference-abi | 423 passed，裁决 PASS | 84.1 s |

托管 Linux 的依据：已退役工作流的一次运行（Actions run `47307744455`，2026-12-04，ubuntu-latest）中，native 作业共 115 s，其中构建两份扩展 39 s，运行并核对裁决 60 s，结论 success。它早于当前 dev，不能证明当前 dev。

## 引擎端口测试 `tests/kernel/actors/port`

| 构建 | 结果 |
|---|---|
| conformance 构建 | 83 passed，0 skipped，16.0 s |
| 普通构建（pytest 分片所用） | 72 passed，11 skipped（3 项 keyed pump-start，8 项 timer/panic） |

## 仍指定 reference-abi 的测试

| 对象 | 改为 native | 保持 reference-abi |
|---|---|---|
| 6 个服务测试文件 | 44 passed | 44 passed |
| turn 守卫 10 个场景 | 站点、turn 数、丢弃数与右列逐项相同 | — |
| GUI 真实 daemon loopback（3 项） | 3/3；24.4、16.5 s | 3/3；23.5、17.3 s |

281 项测试按 native、reference、reference、native 交替运行：全部通过，native 84.1 / 102.0 s，reference 84.2 / 89.2 s。没有稳定的快慢结论。

## 构建用时

- 本机 4 个编译任务：冷构建 19.5 s，无改动 0.4 s，修改一个 crate 源文件 3.9 s，3.14t 模块冷构建 17.8 s。
- CI 的 native 构建步骤：`gate` 分片 23–33 s（24 次），nightly 28–35 s。`gui-unit` 整个作业 641–784 s，目前没有该步骤。
- 离线：空的 cargo 缓存先执行 `cargo fetch --locked`，然后关闭代理，设 `CARGO_NET_OFFLINE=true`，执行 `MOBE_BUILD_NATIVE=1 uv sync --offline --python 3.12 --extra test`。30.0 s 完成，`mobe._core.actors` 可导入，ABI 版本 1。Python 包来自本机已有的 uv 缓存。

## 缺少引擎或取值错误时的 daemon

源码从 `git archive` 导出，不含 `_core`；环境变量取自 GUI 容器入口脚本；命令为 `daemon run`。

| 条件 | 结果 |
|---|---|
| 未设置变量，无扩展 | 退出码 1，`actor backend 'native' cannot use mobe._core.actors: the compiled extension is not importable (…); fail closed without falling back` |
| `reference-abi`，无扩展（对照） | 启动并保持运行 |
| `pykka` | 退出码 1，`MOBE_ACTOR_BACKEND='pykka' is not one of reference-abi, native` |

`make accept-gui`：BLOCKED。第一次在 Go 模块下载时超时；换用模块镜像后，镜像内 `uv sync` 下载 Python 解释器失败。没有得到可运行的镜像，因此没有直接观察到容器内的失败。`make debug-gui` 未运行。

## GUI 验收试跑：`chat/chat-daemon.acceptance.mjs`

macOS，Chrome，整文件各一次，load1 约 90–140。

| 测试 | native | reference-abi |
|---|---|---|
| 新对话发现刚创建的 Agent | PASS | PASS |
| 1:1 主流程 | FAIL，第 334 行：静默期间多读了一次 `agent.list` | FAIL，第 270 行：计数应为 0，实为 1 |
| 丢失回执后的恢复 | PASS | PASS |
| daemon SIGTERM 后重启恢复 | FAIL，第 602 行：重启后 `targets` 两次 503 | FAIL，第 584 行：等待恢复超时 |

重启一项单独重跑，顺序为 N R R N N R R N，load1 在 132–233 之间：

| 后端 | 结果 |
|---|---|
| native | 4/4 PASS |
| reference-abi | 2/4 PASS；一次为点击「重试」超时（第 583 行），一次为第 602 行的同一 503 断言 |

结论：重启一项在高负载下两种后端都会失败，不是 native 特有。1:1 主流程两边断言不同，未归因。两项都登记在 #1695。其余 28 个验收文件未运行，为 UNKNOWN。
