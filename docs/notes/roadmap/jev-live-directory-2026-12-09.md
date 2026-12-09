# Jev 真实上游验收记录（2026-12-09）

| 配置模型 | 状态 | 真实推理调用 |
| --- | --- | ---: |
| `jev-latest` | BLOCKED，绑定前缺少获授权的实例目录 | 0 |
| `jev-preview` | BLOCKED，绑定前缺少获授权的实例目录 | 0 |

本次验收要求从隔离 mobe home 建立逻辑模型绑定，由 daemon 启动 Jev，经现有 Magpie 服务向 TypeSafe 各发送一次请求。通过普通网关凭据检查 `/v1/models` 与 `/v1/models?kind=all`，两种响应都没有列出这两个模型。该隔离 home 没有现有服务的有效管理会话，无法取得 TypeSafe 实例 ID 和启用模型集合。两例都停在推理之前，上游健康状态未知。

实现和隔离验收入口见提交 `4dd6f2589ea8b146179e4aac508cff1d486e984c` 的 `contract/e2e/run-bound-jev.py`。真实验收的恢复条件是隔离 daemon 能通过获授权的只读途径查询正在服务的实例目录。调用预算仍为每个模型一次。
