# 受管任务超时后由图所有者显式恢复

范围为 #6。2026-12-21 在 macOS 隔离目录以真实 CLI、daemon、受管工作进程和本地存储运行。采用 E2E-015 的测试登记服务及确定性 Codex 协议夹具，未接外部模型。基线已含 [受管投递修复](delivery.md)。修后四组各自使用全新目录，产品树 `b475ecbd8dc1229f8a41d5858b0d8b28dcfc81b4` 与提交 `da8d956436eca9f633a4fd6674e2360481f9d7bc` 相同。

## 操作与判定

1. 在隔离 daemon 中用 `mobe workflow plan` 和 `mobe workflow run` 发布版本为 2 的工作流图。设置 `on_failure: hold`，默认超时为 13 秒，`accept` 依赖 `implement`。沿用 `contract/e2e/_pac_complete_codex.py` 的消息读取方式。仓库外测试夹具在第一轮给模型输入加 `fixture:no-flag`，保留当次请求编号。
2. 停服组等第一次请求发出后停止该 daemon，等待旧期限过去，再以原目录启动。另两组让第一轮在线超时，在 worker 会话执行 `workflow reset` 和按旧编号 `workflow complete`。分别得到 `PAC_FLAG_NOT_SET`、`WORKFLOW_REQUEST_STALE`，均未改变失败节点。停止进程组再执行 `agent stop`，等到 `actor_lost`。
3. 通过 `workflow inspect` 确认图为 `held`，节点为 `failed`，原因为 `pac:deadline-expired`。由图所有者调用 `mobe workflow worker restart <graph> <worker>`。重复组在新启动操作仍为 pending 时再调一次，核对两次看到的操作、效果与身份标记一致。
4. 新进程先按旧请求编号尝试完成，再用当前任务正文的编号完成。只读核对工作流表、时钟节点、启动和状态变化事件，并再次读回图。要求重设事件恰好一次，首个任务的请求共两次，新编号与旧编号不同，代次从 1 变为 2，旧编号仍被拒绝。时钟节点与任务的期限须一致，两个任务均为 done。
5. 绝对期限对照在同一份声明中为第一项显式指定固定截止时间。等它过去再调用所有者重启，核对拒绝码、前后任务、请求编号和时钟。

## 修复前与中间结果

- **FAIL**。投递层合入后的 `0179cc146` 在停服及在线两组均先返回 running，随即再次 held。请求代次仍为 1，沿用旧期限。
- **FAIL**。只清期限而保留旧进程就绪标记的中间实现在旧进程退出前发出第二个请求。该轮启动完成时只余约 0.49 秒，图再次过期。最终把撤下旧就绪标记和启动意图放在同一事务中。

## 修后结果

以下为每组一次实测。就绪耗时从 `pac:deadline-rearmed` 记到新进程的 `actor_up`，发出耗时从该事件记到第二次 requested。时限从第二次 requested 算起。

| 场景 | 就绪耗时 | 发出耗时 | 新时限 | 结果 |
| --- | ---: | ---: | ---: | --- |
| 跨过原期限再启动 daemon | 30,678 ms | 641 ms | 13,000 ms | PASS，图 completed |
| 在线挂起，重复提交重启 | 794 ms | 240 ms | 13,000 ms | PASS，图 completed |
| 挂起后停止旧进程 | 325 ms | 232 ms | 13,000 ms | PASS，图 completed |
| 绝对期限已过 | 无重启 | 无请求 | 保留原值 | PASS，返回 WORKFLOW_DEADLINE_EXPIRED，图仍 held |

三组成功的图都拒绝了旧编号，错误码为 `WORKFLOW_REQUEST_STALE`。所有服务均在本组结束后停止。重启只恢复请求资格，操作者仍须核对上次留下的产物，避免重复执行外部操作。

## 其他边界

- 调度器和收件过期、父图时限、混合期限、原声明变化、借用身份、迟到结果和工作进程主动报告同名失败见 `tests/daemon/pac/workflows/runtime/graph_service/deadline/test_worker_rearm.py`。在 `0179cc146` 上 24 项中 20 项失败。修后连同受管身份和接口声明共 112 项通过。
- 受管实体同名替换、读取失败及已经绑定的启动令牌缺失以受控登记和运行端口在直接入口与图权威入口验证。重启前失败保留原任务。启动中不匹配只记录一次本次操作失败并回到 held。没有在真实用户设备上撤换身份。
- 本记录没有复用原报告的图或现场设备。原安装包、跨版本恢复、真实模型及外部业务副作用 UNKNOWN。
