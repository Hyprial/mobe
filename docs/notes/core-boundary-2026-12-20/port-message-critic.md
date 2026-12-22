# MessagePort 独立评审（#1357 第 8 片，#1414）

> 状态：证据。评审对象是本地提交 `d5f74f3058`（相对 `1fa142a082`），评审者只读、与实现者分开。

结论：**SOUND**，无阻断项。

| 检查 | 结果 |
|---|---|
| 旧名是否仍在运行时使用 | 没有；只剩设计文档、notes 与新测试的对照表 |
| 新名是否重名 | 父提交中 0 处；每个名字在 `DaemonApplication` 上只有一个所有者 |
| 按前缀选成员的规则是否变空 | 没有 |
| 收件箱权威门 | 8 个键只换方法名，目标值、数量与豁免清单不变；加一个未列出的 `ack` 方法会失败 |
| 网络可达性 | 映射名字后比较两个提交的调用图：没有丢边；多出的 23 条都指向端口声明 |
| 签名 | 18 个中 17 个与实现一致；`submit_message` 省去只有 `core/app` 使用的两个可选参数 |
| 准入、来源、错误码 | 不变；`preauthorize` 仍在 schema 校验与处理函数之前执行 |

变异（在副本中进行）：丢掉 send、query、ack 的来源，`conversations.post` 用错方法名，对调 wait 与 list，解绑 `preauthorize`，新测试都会失败。
在注册表里跳过 `preauthorize`，或让重试准入变成空操作，由已有测试发现（139 项、15 项失败）。

## 非阻断项与处理

| 项 | 处理 |
|---|---|
| N1 新测试只用来源 `ipc`，写死 `ipc` 的处理函数能通过 | 已改用处理函数不认识的来源值 |
| N2 新测试文件头高估了覆盖范围 | 已改 |
| N3 端口的结果与部分参数是 `Any` | 保留：实现本身没有标注；类型检查只覆盖名字、参数个数与关键字 |
| N4 设计文档的示例名与替身目录过时；三个测试文件仍用 `SimpleNamespace` 替身 | 已改文档；13 处端口替身迁到 `stub_message_port`，承载真实发送实现的 3 处保留 |
| N5 三处多余的 `noqa` | 已删 |

## A1–A8

| 规则 | 结果 | 依据 |
|---|---|---|
| A1 Domain→Contract | PASS | 模块边界门通过；`core/app` 经 `edge.api.interface` 取端口 |
| A2 No Provider Leakage | PASS | 端口模块只导入 `typing` |
| A3 No Harness Leakage | PASS | 没有新增 harness 导入或名字 |
| A4 Port Implementation | PASS | 没有改 adapter；端口在 `edge/api/ports` |
| A5 PAC Isolation | PASS | 没有改 PAC 产品代码 |
| A6 Graph Ownership | PASS | 收件箱访问点不变，权威门通过 |
| A7 Composition Root | PASS | 接线只多一条 `TYPE_CHECKING` 断言 |
| A8 Stable Runtime Surface | PASS | 请求契约门通过；没有改 schema 或错误码 |

未运行：全量 pytest、`contract/run-all.sh`、GUI 测试、任何 staging 或真实环境 E2E。
