# 飞书反馈同步

`Feishu feedback sync` 使用公开仓库的 Issue、PR 和现有 GitHub Project 对账，更新飞书的反馈表与开发进度表。成员映射从飞书成员表读取。`PHASE3_PUBLIC_CREATES=true` 独立控制按优先级自动建单，沿用原有风险筛查、预约防重、作者校验和读回。人工审核用 `review` 模式刷新反馈表的 `待审核反馈` 文本字段。这个字段由同步独占，已无待审候选的旧内容会被清除。

## 分支与触发

Issue 变更、新增 Issue 评论和每 15 分钟的定时任务使用同一个全量对账入口，均受 `SYNC_ENABLED` 控制。每次对账都会读取当前 PR 状态。单独发生的 PR 变更由下一次 Issue 事件或定时对账反映。也可手动触发完整对账。

新工作流只接受 `dev` 上的运行，并检出事件对应的 `dev` 提交 SHA，PR 的提交和工作流都不会被执行。开发状态使用可信 PR 正文中独立的 `Issue:` 声明。作者关联为 `OWNER`、`MEMBER` 或 `COLLABORATOR`，或者 PR 来自本仓库且作者类型为 GitHub `User`，即可作为可信引用。所有触发共用一个并发组，最多一个运行和一个排队。新触发替换排队的旧触发，正在写入的运行会完成。每次对账重新读取完整状态，因此不依赖单个事件的负载或顺序。GitHub 可能延迟 schedule，排队取消也会留下运行记录。`reconcile-feedback` 不列入必需检查。

## 开发状态

- Issue 已关闭时为 `Done`。Issue 开放时，有可信的开放或已合并关联 PR 为 `In progress`，其余为 `Todo`。开放的草稿与设计 PR 同样计入，关闭未合并的 PR 不计入。Issue 重开后按开放状态计算。
- Project 最新一次实际 Status 变更为人工设 `Done` 时保留该状态，无时间限制。若 Issue 在这次变更后重开，则按上述规则计算。历史或操作者无法确认时保留 `Done`，并记录 Issue 编号和固定原因码。
- 对尚未设为 `Done` 的条目，仍沿用已有的人工保持名单和 24 小时内人工 Status 编辑保护。`mode=check` 单独列出开放 Issue 的机器人 `Done → In progress` 更正及人工或历史不明的 `Done` 保留。同步不会关闭 Issue。

2026-12-23 负责人裁定「同意“只有 issue 关闭才算已完成，有 PR 但 issue 还开着就算进行中”，本来就应该是这个规则」。原话也记录在 #1252，取代原完成判据。

## 切换步骤

1. 配置仓库 Actions secrets `FEISHU_SYNC_APP_ID`、`FEISHU_SYNC_APP_SECRET`、`FEEDBACK_CONFIG` 和 `SYNC_APP_PRIVATE_KEY`，以及变量 `SYNC_APP_ID`。`FEEDBACK_CONFIG` 的 JSON 键为 `wiki_node_token`、`feedback_table_id` 和 `members_table_id`。保持 `SYNC_ENABLED` 与 `PHASE3_PUBLIC_CREATES` 未设置或为 `false`。
2. 确认同步应用只能访问反馈 Wiki 和目标 Base，可读反馈、成员和进度，可更新反馈和进度。若需要 `review` 模式，在反馈表建立文本字段 `待审核反馈` 并确认其访问范围。GitHub App 安装到本仓库，授权组织 Projects 读写、Issue 读写和 PR 读取。
3. 新工作流进入 `dev` 后，手动运行 `mode=check`。在飞书与 GitHub Project 中对照新增记录、字段差异、待发布计数和大批量修改提示。通过后再安排切换。`check` 只读，缺配置会给出 notice。步骤摘要的 `Comment fields` 显示评论字段是否齐全，区分已确认缺字段与读取失败。核对日志中的 `FEEDBACK_COMMENT_FIELDS_UNAVAILABLE`，出现时评论数和最新评论已跳过。
4. 禁用旧仓库的同步工作流，确认排队和运行中的任务均已结束，并暂停旧本地人工审批。然后在私下核对旧 `.approved` 的未决记录与飞书里的自动发布预约。已发单或结果不明时，先核实既有 Issue 及其回链，不能重发或仅凭超时释放预约。撤下飞书侧指向旧仓库的 HTTP 动作，撤销旧 Feishu dispatch 令牌与 `ISSUE_DISPATCH_TOKEN`。核对完成再将新仓库的 `SYNC_ENABLED` 设为 `true`，确保两套写入端不同时活动。
5. 手动运行 `mode=sync` 并在目标表完成读回核对，随后观察一次定时运行。PM 修改超过 30 次写入或 10 次清空时，需要在 `dev` 手动运行并明确勾选 `confirm_large_pm`。切换时保持 `PHASE3_PUBLIC_CREATES` 关闭：现有风险筛查不是脱敏，自动建单仍使用反馈描述原文。只有负责人确认该字段可公开后，才考虑单独启用。
6. 确认切换后由维护者永久停用旧 workflow 并归档旧仓库。回滚时先关闭新仓库的 `SYNC_ENABLED`，等待新写入任务结束并确认排空，再恢复旧写入端。

人工发布经过审核的摘要时，可从受信本地环境使用 `scripts.feedback.approve`，并将 `GITHUB_REPOSITORY` 设为本仓库的 `组织/mobe`，保留组织名大小写。GitHub Actions 自动提供此变量，并用固定仓库 ID 校验运行目标。使用 `--approve` 前先暂停自动写入并等待其排空。人工审核数据保存在飞书内，公开运行日志和摘要输出计数或 Issue 编号。

## 请求失败

对账的 HTTP 错误只报告服务、请求阶段和数字状态码；网络断连没有 HTTP 状态码。飞书令牌请求标为 `phase=token`，GitHub App 令牌签发仍由独立的 Actions 步骤处理。

只读请求遇 429、5xx 或断连时最多尝试三次。重试间隔为 1 秒、2 秒；若 `Retry-After` 要求更久则按其等待，超过 30 秒则结束本次请求，不提前重试。令牌签发和写请求不在此重试策略内，写入结果交给下次全量对账核验。

## 离线测试

```sh
uv run --no-project --python 3.12 --with pytest --with pyyaml python -B -m pytest --confcutdir=tests/tooling/feedback -q tests/tooling/feedback
```

`history.json` 是一次性迁移映射，当前链接由飞书的 Issue URL 和 ID 识别。审计 `baseline.json` 仅保留现有计数阈值。成员播种程序和静态身份表留在旧仓库。
