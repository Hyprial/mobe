# `scripts/rename/`：保留的目录迁移与历史规则映射

2026-12-24 起，产品改名工具（`rename.py`、`rename_manifest.json` 及 `impl/` 中仅服务于改名执行的模块）
与旧产品名检查门（`scripts/verify/check_mobe_merge_residuals.py`、`scripts/verify/mobe_rename_allowlist.json`）
按负责人裁定退役并删除，历史原字节见 git 历史，改名记录见
[改名设计记录](../../docs/design/product-rename-mobe-2026-12-03.md)。

本目录当前保留仍被门禁或测试使用的文件：

| 文件 | 使用方 |
| --- | --- |
| `shared_root_sources.py`、`shared_root_sources.json` | `.github/workflows/gate.yml`（「Native resident source verification」）、`tests/integration/native_harnesses/resident_scan.py`、`test_native_resident_inventory.py` |
| `core_layout.py`、`core_layout.json` | `shared_root_sources.py`、`resident_scan.py`、`test_core_layout.py`、`test_import_ratchet.py`、`test_request_contract_gate.py`、`test_network_reachability.py` |
| `impl/__init__.py`、`impl/engine.py`、`impl/paths.py` | `scripts/rename/core_layout.py`（`from impl import engine, paths`） |
| `impl/rules.py` | `scripts/ci/check_import_ratchet.py`、`scripts/rename/impl/engine.py`、`tests/tooling/architecture/ipc/test_import_ratchet.py`、`tests/tooling/architecture/network/test_network_reachability.py` |

## 重放 `core` 目录迁移

目录迁移与产品改名是两次独立操作。`core_layout.json` 是旧 Python 模块前缀到新前缀的映射，最长前缀优先；
`core_layout.py` 用 Git 跟踪的路径计算移动，用 LibCST 重定位相对 import，然后改写模块名和源码路径引用。
已有目标文件时直接拒绝；不会移动未跟踪文件，不改证据、发布历史或锁文件。四个旧深模块的公共面仍是转发层，
不能用作新代码的归属依据。

在途分支先在自己的干净工作树重放，再合并含迁移的 `origin/dev`：

```sh
git fetch origin dev
git restore --source=origin/dev -- scripts/rename/core_layout.py scripts/rename/core_layout.json
uv run --no-project --python 3.12 --with libcst==1.9.0 python scripts/rename/core_layout.py plan > /tmp/core-layout-plan.json
uv run --no-project --python 3.12 --with libcst==1.9.0 python scripts/rename/core_layout.py apply
uv run --no-project --python 3.12 --with libcst==1.9.0 python scripts/rename/core_layout.py plan
```

## 原生驻留来源核验

```sh
uv run --no-project --python 3.12 python scripts/rename/shared_root_sources.py check
```
