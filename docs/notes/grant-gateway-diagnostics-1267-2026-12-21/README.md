# 共享模型网关的接收端诊断

2026-12-21，#1267。三轮在相同隔离环境下对照。每轮两台机器使用相同的 mobe 产品提交。接收端管理接口受控超时时，服务映射仍能返回正确答案。最终版本能区分管理访问超时、恢复和撤下等待。

## 方法

1. 复用 #1266 的两台专用测试设备和同一测试账号。macOS 分享端使用隔离 Magpie 0.1.6003，Linux 接收端使用另一份隔离 Magpie 0.1.5692。两端均关闭统计，限制测试命令范围，使用受控模型上游。开始前核对测试组织只有这两台设备，两端无活动授权、连接或暴露。
2. 分享端用 `mobe org service expose <port> --target <test-gateway> --proxy-protocol none --kind model-gateway` 暴露网关，执行 `mobe org service grant <port> --org <test-org> --device '@members' --name <service>`。每轮只创建一份新的永久授权，不附凭据。用 `mobe org service grants` 和 `mobe org service guide <service> --full` 复核名称、来源设备与端口，再发起连接。第一版有一次授权行先于派生名称出现，下一次读取已匹配，期间没有发出连接请求。
3. 在接收端核对测试进程的父子关系和二进制归属，只暂停该隔离 Magpie 进程。执行一次 `mobe org service connect <service>`。等待该授权的 `service.grant.gateway.state` 出现 `unavailable`，再用 `mobe org service list` 核对映射仍在监听并指向分享端。从映射发起一次模型请求，核对本次随机标记的回答。探针有总时限，退出时恢复进程。
4. 恢复接收端 Magpie 后，等同一授权出现 `ready`。通过本机 Magpie 中对应的 provider 再发起一次模型请求，独立核对回答。首两轮正常撤销，最后一轮再次暂停接收端测试进程，在分享端撤销，等 `withdrawing` 后恢复，观察清理。
5. 撤销后再查授权、连接和模型列表，分别尝试旧映射和本机 provider。分享端取消暴露。两端再次核对无活动授权、映射或暴露。

## 三轮结果

| 样本 | 产品提交 | 首次不可用的诊断 | 恢复 | 撤销 |
| --- | --- | --- | --- | --- |
| before | `33cd558949ffbecf6b8d233c098b6f0ab433b7f7` | 未记录阶段和原因 | ready | removed |
| first | `efa6e5642edc54e4406c2621d335221e34a1d04a` | management / gateway_response | ready | removed |
| final | `57c0f08aaba40c4d5e838a69aabe50024fec9b0d` | management / gateway_timeout | ready | 再次暂停后先有 unavailable，再有 withdrawing，恢复后才有 removed |

[按授权筛选的记录](samples.jsonl) 仅保留状态、级别、诊断、字段计数及调用结果。每行是一轮。每次连接均先出现 `pending`。最终版本第二次暂停期间的两条告警均为 `management` 和 `gateway_timeout`。恢复后的两个正常状态均未携带旧诊断。以进程暂停为起点，最后一轮首次观察到不可用约 7 秒，约 13 秒观察到就绪。第二次暂停后约 11 秒观察到撤下等待，约 15 秒观察到已移除。这些是单次观测，包含调度和探针等待时间。

三轮均满足以下条件。

- 暂停接收端测试进程期间，映射请求 HTTP 200，回答和目标均匹配。恢复后通过本机 provider 请求也为 HTTP 200，回答匹配。
- 撤销后原映射无答案，原模型不再列出，本地 provider 调用 HTTP 404，无模型回答。有效接收行和映射均为零。
- `extraFields` 是各事件相对原有元数据、状态和新增的两个诊断字段多出的字段数，均为零。未保存接口请求、响应、设备与授权标识或凭据。

## 测试与边界

初始诊断测试 9 项修前均失败。另有 3 项异常目录测试，原实现遇到列表型编号会抛类型错误，遇到重复或缺失编号仍会请求保存。补充超时精确匹配测试后，旧版只给出笼统的响应错误。运行 `uv run --frozen --no-sync pytest -q tests/daemon/service_grants/gateway_kind/test_gateway_diagnostics.py --tb=short`，修后 14 项通过。单元测试还覆盖台账读取、预登记和撤下清理写入失败，保存和删除结果未知，同一状态下原因变化的去重，未知原因折叠和不同授权隔离。

本次只确认受控故障和上述两台设备的实际行为。原反馈所用两版 Magpie、原设备故障原因、安装包和长期离线 UNKNOWN。台账故障、错误目录及未知保存结果使用受控测试，未在真实设备破坏台账或注入响应。隔离模型烟测通过。完整 E2E-033 缺独立三方 staging 会话与获批配置，BLOCKED。
