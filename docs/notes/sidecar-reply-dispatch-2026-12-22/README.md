# 边车回包分发：实测记录

2026-12-22，dev `33f86940d81`，macOS arm64。[设计](../../design/sidecar-reply-dispatch-2026-12-22.md)

三个脚本都是 pytest 用例，真实的是 daemon 一侧的 actor 和 supervisor，边车是测试替身。没有运行真实边车，也没有真实入网。运行时复制到注明的目录，文件名改为 `test_` 开头。

| 脚本 | 目录 | 结果 |
|---|---|---|
| `reader_wait.py` | `tests/daemon/forwarding/controller/` | `status` 的回包推迟 0.1 秒。`MOBE_TURN_GUARD=observe` 记录到 `forwarding-sidecar-io` 在 `ForwardingSidecarController._await_response` 的 `Condition.wait` 等待 0.108 秒，账本比对失败 |
| `status_blocked.py` | 同上 | `dm-roster` 进行中，`status` 在 0.00 秒返回。`invite-redeem` 进行中，`status` 在 12.01 秒超时 |
| `redeem_cut.py` | `tests/daemon/forwarding/supervisor/` | 见下 |

原用例 `test_busy_remote_roster_keeps_single_writer_and_distinct_reads` 不加延迟时，一次走到该等待（1.6 ms，比对失败），另一次没有走到（比对通过）。CI 上的失败是 gate run 50789393915 的 `pytest (4)`，其提交包含 #1210。

`redeem_cut.py` 的兑换在 60 秒后才会应答，期限 65 秒，轮询间隔 1 秒：

```text
  0.0s sidecar start 1
 12.2s zenoh.forwarding.failed status-unreachable 1
 50.3s redeem failed: sidecar closed during invite-redeem
 50.3s zenoh.forwarding.restarting status-unreachable 1
 50.8s sidecar start 2
 50.8s zenoh.forwarding.started None 1
```

产品的轮询间隔来自 `application/messaging/maintenance.py` 的 `delay=1.0`；一轮未结束时不会并行开始下一轮。
