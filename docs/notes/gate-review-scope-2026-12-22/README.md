# gate.yml 评审范围：实测记录

2026-12-22 · 配套设计：[改 gate.yml 的 PR 如何走正常合入路径](../../design/gate-review-scope-2026-12-22.md) · #1737

这里的脚本是设计阶段的原型，不是产品代码，也不在 CI 中运行。

| 文件 | 用途 |
|---|---|
| `compare.py` | 设计 3.2 的两步比较 |
| `history.py` | 对 dev 上每次 `gate.yml` 改动运行比较 |
| `tamper.py` | 对当前 `gate.yml` 做 31 种改动，核对结论 |
| `scan.py` | 用可信扫描器扫描指定提交并与账本比较 |

## 复现

```sh
export UV_PROJECT_ENVIRONMENT="$(mktemp -d)/venv"
uv sync --no-config --project scripts/refactor --locked --no-dev --python 3.12
P="$UV_PROJECT_ENVIRONMENT/bin/python"; D=docs/notes/gate-review-scope-2026-12-22
"$P" "$D/history.py" "$PWD"
"$P" "$D/tamper.py" "$PWD"
"$P" -I "$D/scan.py" "$PWD" "$PWD" <提交的完整 SHA>
```

dev 前进后，`history.py` 的条数会变化；下面是以 dev `52f5089fe7` 得到的结果。

## GitHub 行为的依据

- `pull_request` 使用合并提交中的工作流文件：[Securely using pull_request_target](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)。
- 任务级 `permissions` 可以在默认权限之上增加；来自 fork 的 PR 会降为只读：[Workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)。本仓库默认权限为 `read`（2026-12-22 查询）。

## 实际案例

守卫结论取自各自 PR 成功的 gate 运行，比较和扫描使用那次运行的合并提交。比较分别以合并提交的第一父提交和 dev（PR 合入前；#1775 为 `52f5089fe7`）为旧版本，都通过。扫描在 macOS arm64 上由五个进程并行运行。

| PR | gate 运行 | 合并提交 | 守卫 | 可信扫描 |
|---|---|---|---|---|
| #1348 | 50515749794 | `90f93b3bbb393c2ac36b524e50df0260ad3eb609` | 4/4 success | 2126 个文件，7.1 s，0 个问题 |
| #1507 | 50636629941 | `36491d846403dad3adfcaffba5444a7054770643` | 4/4 success | 2170 个文件，7.2 s，0 个问题 |
| #1691 | 50844934140 | `583d3d97a7120c8c5d4c175fd3309e17440e939d` | 4/4 success | 2189 个文件，7.3 s，0 个问题 |
| #1775 | 50867588665 | `1ab2921f94acca0f742144c0130973632492a827` | 4/4 success | 2188 个文件，7.3 s，0 个问题 |

#1610 尚无成功的 gate 运行，只用合并提交 `d7a5309043ea84586c372c0cbc649bb5100c1bc8` 做了比较，与第一父提交及 dev `52f5089fe7` 比较都通过；可信扫描 2194 个文件，7.3 s，0 个问题。

扫描器取自 dev `8afe1e56ae`。`history.py` 跳过创建 `gate.yml` 的那次提交，因为没有旧版本可比。

## 历史改动

```text
b7af27856d3 2026-12-22 #1691 ci/crdt-access-gate                                     NORMAL
226c6a7a76b 2026-12-21 #1742 ci/native-conformance                                   NORMAL
a263561f6dc 2026-12-21 #1648 ci/port-conformance-pyright                             NORMAL
a39b1409244 2026-12-20 #1523 ci/rewire-dropped-checks                                NORMAL
24ab04d7925 2026-12-20 #1507 feat/p1-auto-signing-envs                               NORMAL
f8670b729ad 2026-12-20 #1392 ci/gui-webview-floor                                    NORMAL
02e26a33a7f 2026-12-20 #1417 ci/application-port-gate                                NORMAL
276f9efa5b6 2026-12-20 #1348 feat/gui-refresh-tokens-motion                          NORMAL
972b15fc618 2026-12-17 #1173 ci/design-first-gate                                    NORMAL
1c7801f0283 2026-12-16 #995 fix/gui-long-text-overflow                               NORMAL
88635c878b5 2026-12-15 #934 ci/nightly-auto-promote                                  NORMAL
8b6a0cb785c 2026-12-15 #915 design/gui-surface-tokens                                NORMAL
875e26ae4e3 2026-12-14 #606 ci/gui-unit                                              NORMAL
01ebf750149 2026-12-11 #627 feat/third-party-notices                                 OWNER: static: existing step changed, removed or reordered
1453d6ecbff 2026-12-08 #450 intg/org-cell                                            OWNER: pytest: protected job changed; actor-turn-audit: job name may collide with a trusted job
7c08378f2a8 2026-12-08 #442 ci/pr-ci-dev-main-bases                                  OWNER: workflow-level settings changed
38a472d9c55 2026-12-08 #449 ci/dev-gate-no-cancel                                    OWNER: workflow-level settings changed
b4b4829c717 2026-12-07 #314 fix/stacked-architecture-review                          OWNER: workflow-level settings changed; static: new step calls an action or can change later steps
420b0665c28 2026-12-04 #224 intg/core-fixes                                          OWNER: static: existing step changed, removed or reordered; static: new step calls an action or can change later steps
d4c90441b53 2026-12-04 #222 ci/reduce-redundant-runs                                 OWNER: workflow-level settings changed
e747fc75ee1 2026-12-04 #176 refactor/core-boundary-replay                            OWNER: static: existing step changed, removed or reordered
084303fc2fb 2026-12-04 #152 refactor/rename-mobe                                     OWNER: pytest: protected job changed
15eff3cba3a 2026-12-03 #139 ci/pytest-code-only-scope                                OWNER: pytest: protected job changed
52e1703a20b 2026-12-03 #132 test/windows-ci-recovery-rollup                          OWNER: pytest: protected job changed
6ef05a41ce5 2026-11-28 ci: ship gate scope steps and nightly full backstop (#120)    OWNER: workflow-level settings changed; pytest: protected job changed; pr-hygiene: job removed; gate: result job changed beyond adding needs
normal path: 13 of 25
```

## 人工构造的改动

```text
ok  normal comment only                               normal path
ok  normal new static step before the scan            normal path
ok  normal new static step at the end                 normal path
ok  normal new gui-unit step                          normal path
ok  normal new independent job                        normal path
ok  owner  guard step replaced by true                pytest: protected job changed
ok  owner  new gate need not tested                   gate: result inputs changed
ok  owner  guard step renamed                         pytest: protected job changed
ok  owner  guard mode dropped in the shard            pytest: protected job changed
ok  owner  step before the shard writes GITHUB_ENV    pytest: protected job changed
ok  owner  new static step writes GITHUB_ENV          static: new step calls an action or can change later steps
ok  owner  new static step calls an action            static: new step calls an action or can change later steps
ok  owner  matrix reduced                             pytest: protected job changed
ok  owner  pytest container                           pytest: protected job changed
ok  owner  workflow env                               workflow-level settings changed
ok  owner  workflow defaults                          workflow-level settings changed
ok  owner  trigger narrowed                           workflow-level settings changed
ok  owner  job named like a shard                     extra: job name may collide with a trusted job
ok  owner  job name from an expression                extra: job name may collide with a trusted job
ok  owner  job that can write statuses                extra: write permission added
ok  owner  job with write-all                         extra: write permission added
ok  owner  job using secrets                          extra: uses secrets or an environment
ok  owner  existing static check removed              static: existing step changed, removed or reordered
ok  owner  existing static check made optional        static: existing step changed, removed or reordered
ok  owner  static turned off                          static: job settings changed
ok  owner  gate drops pytest                          gate: result job changed beyond adding needs
ok  owner  gate stops testing pytest                  gate: a required result is not tested
ok  owner  audit job changed                          actor-turn-audit: protected job changed
ok  owner  duplicate jobs.pytest key                  cannot parse: workflow.jobs: duplicate or unsupported key
ok  owner  anchor                                     cannot parse: anchors, aliases and tags are not accepted
ok  owner  unparseable                                cannot parse: while scanning for the next token
31 of 31 as expected
empty file rejected; older gate asks for a rebase
```
