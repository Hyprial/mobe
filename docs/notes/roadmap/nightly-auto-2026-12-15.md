# Nightly 首轮演练 · 2026-12-15

PR #934 合并提交 `88635c878b5d234f3f5353919b6d42e38fcd3b73`。在 dev 上派发 `nightly-auto.yml`，`dry_run=true`。以下时间均为 UTC。

| 检查 | 运行 ID | 实测 |
| --- | --- | --- |
| 编排 | 49542051936 | FAIL，作业 152533567474 在 13:00:23 报告 gate RED |
| nightly-full | 49542102606 | PASS，静态检查和四个分片全部成功 |
| E2E-004 | 49542106524 | PASS |
| macOS isolated | 49542110574 | PASS |
| 当时最近完成的 dev push gate | 49539933390 | CANCELLED，旧准入规则按红灯处理 |
| 覆盖候选的 dev push gate | 49541997509 | 准入时仍在执行，随后 PASS |

三项派发的被测 SHA 与合并提交一致。此次未派发晋升器，未写标签或发布 wheel。候选的 push gate 最终成功，无法追溯改变本次演练的 FAIL。后续按覆盖候选的最新成败裁决准入，取消的 push 无裁决，缺少覆盖时限时等待。
