# scripts/verify — 验收/落地仪器(语义快照,原 tools/verify/)

**来源**:e2e-verifier 的验收仪器组,2026-09-19T02:29:23Z 冻结于
`instruments-snapshot-2026-09-19/`(逐文件 sha256 见该快照的 README),本目录 = 那份快照 +
快照 README「已知不一致」节点名允许的搬运修复(六处宿主/暂存假设 + 同文件 docker 两种写法)。
**本目录是这些仪器此刻语义的快照;改语义(尤其 `vlib.sh` 的三值判决)请另开单。**

**2026-12-11 退役(KP-191)**:`tagaccept.sh`、`intggate.sh`、`onbranch.sh`、`premerge.sh`、
`postmerge.sh` 五个仪器的读数全部来自已归档的 Forgejo 实例(`tea api`、`refs/tags/dev` 轨道 tag、
Forgejo 的 job-log 容器),已删除;原字节由 git 历史保留,不留归档副本。本目录现存的是
`devcheck.sh` 和它 source 的 `vlib.sh`。

| 文件 | 职责 | 退出码 |
|---|---|---|
| `vlib.sh` | 共用守卫:`need_readable` / `verdict_conj`(三值 0/2/1)/ `tea_json` / `classify_task` / `need_repo_root` / `need_exec` | (被 source) |
| `devcheck.sh <PR#> [owner/repo] [base]` | 落地预检 + payload 渲染(11 条带名条件合取) | 0 READY · 1 CANNOT CERTIFY · 2 WAIT · 3 声明的依赖缺失 |
| `README-digest.md` | 操作档(判据来源),快照原样 | — |

## 环境变量(显式依赖 —— 缺失时响亮报错,⛔ 静默降级)

| 变量 | 谁用 | 缺省 | 缺失时 |
|---|---|---|---|
| `VERIFY_REPO_DIR` | 全部 | `git rev-parse --show-toplevel`(cwd) | 点名报错(“set VERIFY_REPO_DIR…”) |
| `JOBLOG` | devcheck | **无(必填)** | `exit 3`,点名 `JOBLOG` |
| `DOCKER` | devcheck | `docker`(PATH) | `exit 3` |
| `FORGEJO_CONTAINER` | devcheck | `mobe-forgejo-forgejo-1` | `exit 3`(容器不在位) |
| `VERIFY_OUTDIR` | devcheck(写) | **无(必填)** | `exit 3`,点名 `VERIFY_OUTDIR` |

另需 `git` `jq` `python3` `tea`(已登录)在 PATH 上(devcheck 开局逐个查,缺 → `exit 3`)。

⛔ 不要把 `/tmp/...`、 `/Users/...`、`/usr/local/bin/docker`、`hq-forgejo-job-log` 的宿主编址写回这些文件;
`tests/tooling/verification/test_verification_instruments.py` 有一条静态守卫扫这个。
