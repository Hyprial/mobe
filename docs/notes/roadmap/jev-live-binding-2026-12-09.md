# Jev 网关绑定真实验收（2026-12-09）

实测提交为 `8053c678dc84bdd253d0e7d4d20b9a65f87be9ff`。隔离 home 的 daemon 经现有 Magpie 网关，用普通网关凭据向真实 TypeSafe 模型发送绑定探测。每次绑定通过后，验收程序核对已保存的限定模型 ID，再启动该绑定的 Jev worker 并确认其进入运行态。

| 绑定模型 | mobe 绑定探测（`POST /v1/systemone`） | 已绑定 worker 启动 | 启动后发送的 turn 数 |
| --- | --- | --- | ---: |
| `typesafe/jev-latest` | PASS，1 次 | PASS | 0 |
| `typesafe/jev-preview` | PASS，1 次 | PASS | 0 |

探测在绑定时完成。两次测试均未建管理会话，也未改动网关配置。表中次数按 mobe 端计，网关内部的上游调用次数未独立计量。此前基于模型目录的实现及其 BLOCKED 结果见[原验收记录](jev-live-directory-2026-12-09.md)。
