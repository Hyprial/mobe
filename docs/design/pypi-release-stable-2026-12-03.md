# PyPI 正式发版：只发 stable（2026-12-03）

状态：负责人于 2026-12-03 同意第 6 节的 D1–D3，于 2026-12-04 确定 O4/Q3 为 `0.5.5.5`。实现交给后续 session，见第 8 节。
前置：PR #150 加入了 `pypi-publish.yml` 与占位包 `mobe 0.0.0`；
[改名设计](product-rename-mobe-2026-12-03.md) 合入并完成改名后，本文的实现才开始。

## 1. 目标

负责人希望 PyPI 沿用 `stable`、`nightly`、`internal` 三个轨道；如果做不到，PyPI 只发布 stable。
本文给出可行性结论、版本映射、工作流设计和实施清单。

## 2. 结论：PyPI 只发 stable，nightly 与 internal 留在 R2 和 GitHub Release

三个轨道在 PyPI 上无法保持现有语义：

| 现有轨道语义 | PyPI 的能力 | 结果 |
| --- | --- | --- |
| 轨道是可移动指针（`internal` 随 dev 前进，`nightly` 有 stable 保底） | 按版本分发，没有 npm dist-tag 那样的通道 | 指针语义无法表达 |
| 构建版本带来源戳 `<VERSION>+g<sha7>` | 拒绝 PEP 440 local version（`+` 段） | 必须换版本号方案 |
| 安装器按轨道选择（`MOBE_TRACK=nightly`） | `--pre` 允许预发布版参与解析 | 用户无法区分 nightly 与 internal |
| 每次发布 5 个平台 wheel，实测每个约 20 MB（R2 `nightly` 0.5.5.3.4，2026-12-03） | 个人拥有的项目默认 10 GB，组织拥有的项目默认 20 GB | 每天保留一版 nightly 分别约 100 天和 200 天用尽，internal 随 dev push 累积更快 |

nightly 可以映射为 `<VERSION>.devN`，与 stable 共用项目配额。`--pre` 启用后，解析器仍按版本约束与兼容性选择。项目可申请调额。

因此：

```text
                       ┌─ v<VERSION> tag ─→ GitHub Release (stable) ─→ R2 wheel/stable
dev ─→ 固定候选 SHA ───┤                  └─→ pypi-publish(target=release) ─→ PyPI mobe==<VERSION>
                       ├─ nightly 指针 ───→ GitHub Release (nightly) ─→ R2 wheel/nightly
                       └─ internal 指针 ──→ GitHub Release (internal) ─→ R2 wheel/internal
```

- `curl … install.sh | sh` 与 `MOBE_TRACK` 选轨仍是三轨的唯一入口，不改变。
- PyPI 只多出一个 stable 入口：`uv tool install mobe` / `pipx install mobe`。

## 3. 版本与构建

- 从标签 `v<VERSION>` 去掉开头的 `v`，得到完整的 PEP 440 发布版本 `<VERSION>`，例如 `0.5.5.5`。
  按 D1，PyPI、stable 的 GitHub Release 与 R2 使用同一批不带 `+g<sha7>` 的 wheel。来源 SHA 写进
  wheel 内置的 `_gui/release.json`（`sourceCommit`）和发布记录。nightly 与 internal 仍带 `+g<sha7>`。
- 正式版本只上传 wheel。完整构建需要 Rust、Go 和 Node，用户机器上从 sdist 构建会失败。
  锁定 `mobe==0.5.5.5` 时，缺少兼容 wheel 就会因没有匹配的分发而失败。
  无版本约束时，解析器可能回退到仍可选的占位包 `0.0.0`。此时安装可以成功，运行 `mobe` 会提示安装方式并以状态码 1 退出。
- 平台闭集与 R2 相同：`macosx_13_0_arm64`、`macosx_13_0_x86_64`、
  `manylinux_2_17_x86_64.manylinux2014_x86_64`、`manylinux_2_17_aarch64.manylinux2014_aarch64`、
  `win_amd64`。Linux 原生模块须在 manylinux2014 镜像中构建（`native_engine.py` 已有该门）。
  PyPI 不接受 `linux_*` 标签，所以这个门也是上传的前提。
- 单个文件的默认上限为个人项目 100 MB、组织项目 200 MB。目前每个 wheel 约 20 MB，原生引擎进入 wheel 后需要重新测量。
  [PyPI 配额](https://github.com/pypi/warehouse/blob/4d99e054e39045420a6d35fb9b1da19bc706fa9b/docs/user/project-management/storage-limits.md)

## 4. 工作流设计

`pypi-publish.yml` 增加 `target: release`，保留 `target: placeholder` 和 `dry_run` 默认 true：

1. 输入 `tag=v<VERSION>`。tag 必须已经存在，并指向 dev 祖先链中的提交；
   GitHub 上 stable 轨道的 Release 必须已经指向该提交。PyPI 不会抢在 stable 之前发布。
2. 不重新构建：从 stable 的 GitHub Release 下载 5 个 wheel 和 `SHA256SUMS`，逐个校验摘要。
   按 D1，这批文件就是 R2 上的 stable 文件，PyPI 与 R2 字节一致。
3. 检查恰好有 5 个 wheel，上述五种平台标签各恰好出现一次。每个 wheel 的 `METADATA` 中的 `Version`
   必须等于 tag 去掉开头 `v` 后的完整 `<VERSION>`，`release.json` 的 `sourceCommit` 必须等于 tag 指向的提交。
   文件清单中不得有 sdist。
4. 每个平台在原生 runner 上新建 venv，安装 wheel 并运行 `mobe version --json`。命令须成功，返回的
   `packageVersion` 必须等于 tag 去掉开头 `v` 后的完整 `<VERSION>`。测试 home 指向临时目录。
   stable 发布链负责对同一批文件做完整验收。
5. 上传 job 使用 GitHub environment `pypi`，需要负责人审批，权限为 `id-token: write`，
   用 `uv publish --trusted-publishing always` 上传。

## 5. 与现有规则的关系

- `release-rules.md` 第 3 节要求 Forgejo、GitHub 与 R2 三方 wheel 一致。Forgejo 已归档。
  按 D1，stable 改为 GitHub Release、R2 与 PyPI 三方一致：5 个 wheel 的 SHA-256 完全相同。
- PyPI 上传失败可重试同一批文件中尚未上传的部分。yank 后，解析器通常跳过该版本，精确锁定时仍可能选中。
  分发文件名一经上传即不可覆盖或复用，删除后同样如此。内容有误时可 yank，并发布新的补丁版本。
  [PyPI yank 规则](https://github.com/pypi/warehouse/blob/4d99e054e39045420a6d35fb9b1da19bc706fa9b/docs/user/project-management/yanking.md)
- 发布记录增加 PyPI 一行：版本、来源 SHA、workflow run ID、5 个文件的 SHA-256。

## 6. 负责人决定（2026-12-03）

- **D1** stable 的 GitHub Release、R2 与 PyPI 使用同一批不带 `+g<sha7>` 的 wheel，三处字节一致。
  stable 的来源已由 `v*` tag 唯一确定，`+g` 只对 nightly 和 internal 有区分作用。
  安装器、`SHA256SUMS` 解析和升级逻辑须接受 stable 文件名中没有 `+g` 段。
- **D2** PyPI publisher 的 Environment 从 `(Any)` 改为 `pypi`。GitHub 上建立同名 environment，
  设置负责人为必需审批人；`pypi-publish.yml` 的上传 job 声明 `environment: pypi`。
  这样只有经过审批的 job 能换取上传凭证。PyPI 的 trusted publisher 不能编辑，只能新增绑定 `pypi`
  的 publisher，再删除 `(Any)` 那个。2026-12-03 已完成：负责人建好 environment 并替换了 publisher，
  工作流声明见 PR #153（合入前 `dev` 上的工作流无法上传）。
- **D3** 从 PyPI 安装的用户没有安装器写下的 `install.json` 回执。`mobe daemon upgrade` 与自动升级
  遇到这类安装时只提示 `uv tool upgrade mobe`，不自行切换到 R2 轨道。
- **O4**首个正式版本为 `0.5.5.5`，不可变标签为 `v0.5.5.5`（2026-12-04）。

## 7. 实施清单

- [x] 产品改名合入；安装器使用 `MOBE_TRACK`。
- [ ] GitHub 上重建分平台 wheel 构建工作流（5 个原生 runner + manylinux2014 镜像）；stable 构建不加 `+g`（D1）。
- [ ] GitHub 上重建 `release-tag` 与 stable Release 发布（原工作流在已归档的 Forgejo 上）。
- [ ] 安装器、`SHA256SUMS` 解析与升级逻辑接受不带 `+g` 的 stable 文件名，并有测试（D1）。
- [ ] `pypi-publish.yml` 增加 `target: release`，实现第 4 节的下载校验与冒烟。
- [ ] 升级逻辑识别 PyPI 安装并只提示 `uv tool upgrade mobe`，并有测试（D3）。
- [x] D2：GitHub environment `pypi`、PyPI publisher 替换（负责人，2026-12-03）；工作流声明见 #153。
- [ ] `release-rules.md` 与 `wheel-distribution.md` 写入 PyPI 入口与一致性规则。
- [ ] 第一个正式版本先 dry-run，再审批上传，并按第 5 节记录。首发不包含 yank 占位包 `0.0.0`。

## 8. 交接给后续 session

- 本文 D1–D3 已定，实现前不必再问。O4 已定为 `0.5.5.5`。
- 产品改名已合入，见 PR #152。
- D2 已完成。GitHub environment 的读取权限取决于当前会话，配置变更由负责人执行。
- 占位包 `mobe 0.0.0` 已于 2026-12-03 上传（run `47131650153`，记录见 `release-rules.md` 的 PyPI 小节），
  `target: placeholder` 保留以备复查，不再上传。
