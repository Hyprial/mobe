# hc 终端统一运行方式：试验原始材料（2026-12-24）

报告见 [docs/design/hc-only-agents/report.md](../../design/hc-only-agents/report.md)。

| 文件 | 内容 |
|---|---|
| `results/matrix1.jsonl`、`matrix2.jsonl` | 脚本模型的送达、草稿、被杀、恢复场景 |
| `results/real*.json` | 真实模型 |
| `results/ctl*` | 与现有连接方式对照 |
| `results/errs.jsonl`、`oe-*.json`、`trust.jsonl` | 出错与确认框 |
| `results/windows-*.jsonl` | GitHub 托管 Windows runner |
| `results/if_after_done.jsonl` | hc 的发送条件 |
| `templates/` | 各程序的出错模板 |
| `live-samples.json` | 6 个真实终端的状态与屏幕片段 |
| `inventory.md` | 可删代码的逐文件清单 |

路径里的用户名已替换，真实样本里的账号已去掉，其余未改。试验脚本是一次性的，没有入库；场景会在 #2462 改成仓库测试。文中提到的 `exp/`、`table.py`、`score.py` 都是这些脚本。
