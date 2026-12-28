# PR 架构评审

评审在 `gate` 因 PR 新建、推送或重开而排队时启动，与 `gate` 并行。每次启动并找到当前开放 PR 后，在它的 **head commit** 上发布 `architecture-review` 和 `no-new-blocking-waits` 的 `pending`。等待检查完成后立即发布它的结论，后续的模型或报告故障只影响 `architecture-review`。状态的 Details 指向本次运行，摘要记录所用的合并提交。重跑 `gate` 不会重新触发评审。

评审先检查改动的工作流是否新用了必需检查的名称或状态写权限，再按改动决定是否需要模型。触及 actor 代码时，评审核对账本、扫描合并提交并核对可信输入，运行时守卫由必需检查 `gate` 核验。手动评审其他目标分支时，若触及 actor 代码或修改了待复现的生成物，会提示该分支没有必需的 `gate` 并标记未完成。

会调用模型的 PR（改 `src/mobe/`、[声明的生成物](../../scripts/ci/architecture-review-generated.json)或该清单，或正文带 `/architecture-review replay`）正文须有 `## Architecture` 一节：二级标题恰为 `## Architecture`，节内五行分别以 `模块与公共面`、`边界账本`、`生成物`、`契约影响`、`actor turn 等待` 加全角或半角冒号开头（可带 `- ` 前缀），冒号后必须有值，可写「无」。推送前写齐正文。评审发现缺节或缺字段时标记为 `incomplete`，补齐后须手动重新评审。编辑正文只会启动 `contributing-rules`。评审把这一节单独交给模型，最多 8000 字符。

## 启用顺序

1. 在 GitHub 组织 Settings → Secrets and variables → Actions 配置 **Actions secret**，名称由组织名和后缀 `_DEEPSEEK_API_KEY` 组成。工作流从 `github.repository_owner` 取组织名，GitHub 按大小写不敏感的名称查找 secret。Repository access 选择 Selected repositories 并包含本仓库（公开仓库不能使用仅限 private repositories 的组织 secret）。用独立、有余额和消费告警的 DeepSeek API key，不把 key 放到变量、评论、命令行或日志里。
2. 将 workflow、脚本合入默认分支 `dev`。使用受信任的 `workflow_run` 是为了让 fork PR 和同仓 PR 走同一路径：`gate` 的 PR run 被请求时触发架构评审；读取 GitHub API 的 PR 元数据和 diff，不 checkout 或执行 PR 提供的代码，不读取上游 workflow 的 artifact。PR 本身不能改写本次执行的评审脚本。
3. 在 Actions → **Architecture review** → Run workflow，选择 `dev`，输入一个开放的、目标为 `dev` 的 PR 编号。也可以运行 `gh workflow run architecture-review.yml --ref dev -f pr=123`（替换编号）。检查 PR 当前 head 上出现 `architecture-review`，且 Details 指向本次运行；有真实模型摘要才证明 secret 和调用均生效。首次上线本 workflow 的 PR 不会自举该检查。
4. 冒烟通过后由维护者在 Settings → Rules → Rulesets 的 `dev` 规则中添加必需状态 **`architecture-review`**，选择 GitHub Actions 为来源（如可选）。不要选默认分支上的 job `Evaluate PR architecture`。保留原有 `gate`、`no-new-blocking-waits` 和 `contributing-rules`。回滚时先移除这一个必需状态，再停 workflow；无需删除其他检查。组织策略需允许 workflow 读 PR、读 contents 和写 commit statuses。

## 作者怎样回应

模型先问这个改动是否必要、是否隐含威胁或兼容性假设、历史事件是否改变重试或恢复行为，再判断状态和行为归属，最后只看相关 A1–A11。评审聚焦本次变化。A10、[A11](../design/architecture-boundaries-2026-12-03.md#a11) 冻结的操作移到新位置也要核对事件基线。

A11 评审沿跨文件调用、动态构造和原函数新增分支追踪执行权。Agent Cell 可以保存工作目录并透传 `--cwd`，可以按单个 hc 句柄请求停止、消费回执。检查是否新增私有配置目录映射、会话软链、密钥注入，或通过 PID、屏幕、双终端、载体、独立状态机或启动器接管进程。mobe 可将自己的代理环境单向传给自己启动的托管 Magpie 子进程。持久化反写或清除 Magpie 配置始终禁止。引用证据时不要贴凭据或代理值。

方向与现有架构一致即通过。模型评审的说明不能豁免静态检查。发现可解释的问题时，作者在原 PR 发一条**新的普通评论**：

```text
/architecture-review accept <当前完整的 40 位 head SHA>
说明为什么这个 PR 必须这样做；若有多项问题，在此一起回应。
```

检查记录这条评论的链接，不由模型给理由打分。仅 PR 作者的账号能说明，仅对已有该 PR、该 head 和该 base 的待说明结果生效。后续 push 重新评审。经正常 review 合并表示临时接受本次决定；若要成为后续 PR 的评审标准，另开规范 PR 修改架构文档或术语表。实现与为自身放行的规范修改混在一起时应拆分，普通用法更新不在此限。

## 数据、费用与故障

新增或修改的已声明生成物由必需检查 `gate` 逐字节核对复现。评审核对可信输入后，两种审查模式都只把这些生成物的路径、状态和增删行数列给模型，并说明这些文件不应报为缺失。重命名或删除的生成物补丁照常送审。清单超过 8,000 个序列化字符时标记 `incomplete`，并提示人工审查。

推送时已存在合并冲突的 PR 不会启动 `gate`，也不会自动启动评审。评审启动后发现冲突会将两项状态都标为失败。评审最多等两分钟，直到 GitHub 提供一个恰有两个父提交、第二父为当前 PR head 的合并提交。事件的 head 已被取代或分支上没有开放 PR 时，日志和摘要会记录原因和手动命令。状态缺失或停在 `pending`、合并提交仍不可用、或运行期间头提交未变但 base 已更新时，在 `dev` 手动派发评审。切换当天，对 `gate` 已经启动且 `no-new-blocking-waits` 缺失或为 `pending` 的开放 PR（含草稿）也按此方式补跑。

```bash
gh workflow run architecture-review.yml --ref dev -f pr=123
```

每次模型评审向 `api.deepseek.com/chat/completions`（`deepseek-flash`）发送 PR 标题、正文、`## Architecture` 一节、逐文件改动（超预算时为逐文件清单）和该 base SHA 上的架构规范及术语表。不要在 PR 中包含密钥、私有运行数据或其他不能发送给该提供方的信息。评论放行不调用模型。模型输出是评审意见，不执行其中的代码或指令。

没有 key、HTTP 401（密钥）、402（余额）、429（限流）、无效/截断 JSON 或缺少文件补丁均不能自动放行。手写 diff 超过单次输入预算（110,000 个序列化字符）时不再要求拆分：模型拿不到补丁，只拿到逐文件清单（路径、状态、增删行数、序列化补丁大小）和 `## Architecture` 一节，按声明审查（owner 2026-12-08）；实现与为自身放行的规范修改混在一起时，模型仍可要求拆分。检查 run 日志，修复配置后对当前 PR 手动重跑；`docs/` 下没有文本差异的图片（png、jpg、jpeg、gif、webp）只列出路径、状态和大小，不读内容，其余差异照常评审；大小取自当前 head，删除的图片不列大小。GitHub 对很大的文件不返回文本差异。三个 `Cargo.lock` 和 `packaging/legal/manifest.json` 遇到这种情况时，评审从 git 对象读取两边内容，只当数据解析：锁文件给模型依赖的新增、删除和版本变化，法律清单给条目增减数；解析失败或依赖来源异常仍判 `incomplete`（`scripts/ci/architecture_review_lockdiff.py`）。其他二进制或超大改动仍判 `incomplete`，不能用作者说明代替未执行的评审，启用必需状态前先核对这一限制适合目标仓库。默认分支、上游 `gate` 名称或规范文件位置改变时，应同步更新 workflow 和脚本。
