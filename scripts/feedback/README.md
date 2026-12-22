# 飞书反馈同步

`Feishu feedback sync` 使用公开仓库的 Issue、PR 和现有 GitHub Project 对账，更新飞书的反馈表与开发进度表。成员映射从飞书成员表读取。`PHASE3_PUBLIC_CREATES=true` 独立控制按优先级自动建单，沿用原有风险筛查、预约防重、作者校验和读回。人工审核用 `review` 模式刷新反馈表的 `待审核反馈` 文本字段。这个字段由同步独占，已无待审候选的旧内容会被清除。

## 分支与触发

合入 `dev` 后可运行离线测试，`gate` 和 `contributing-rules` 继续覆盖 PR。新工作流随代码进入默认分支 `main` 后，Issue、Issue 评论、`pull_request_target`、每 15 分钟的 schedule 和手动入口才可用。在 `main` 仍保留旧版工作流期间，其默认分支事件仍可能触发旧转发。旧 `pull_request` 转发随 PR 合并引用中的工作流内容变化。

新 workflow 只接收 `main` 上的运行，检出事件对应的可信 SHA，PR 的提交和工作流都不会被执行。所有触发共用一个并发组，最多一个运行和一个排队。新触发替换排队的旧触发，正在写入的运行会完成。每次对账重新读取完整状态，因此不依赖单个事件的负载或顺序。GitHub 可能延迟 schedule，排队取消也会留下运行记录。`reconcile-feedback` 不列入必需检查。

## 切换步骤

1. 配置仓库 Actions secrets `FEISHU_SYNC_APP_ID`、`FEISHU_SYNC_APP_SECRET`、`FEEDBACK_CONFIG` 和 `SYNC_APP_PRIVATE_KEY`，以及变量 `SYNC_APP_ID`。`FEEDBACK_CONFIG` 的 JSON 键为 `wiki_node_token`、`feedback_table_id` 和 `members_table_id`。保持 `SYNC_ENABLED` 与 `PHASE3_PUBLIC_CREATES` 未设置或为 `false`。
2. 确认同步应用只能访问反馈 Wiki 和目标 Base，可读反馈、成员和进度，可更新反馈和进度。若需要 `review` 模式，在反馈表建立文本字段 `待审核反馈` 并确认其访问范围。GitHub App 安装到本仓库，授权组织 Projects 读写、Issue 读写和 PR 读取。
3. 新工作流进入 `main` 后，手动运行 `mode=check`。在飞书与 GitHub Project 中对照新增记录、字段差异、待发布计数和大批量修改提示。通过后再安排切换。`check` 只读，缺配置会给出 notice。
4. 飞书侧撤下指向旧仓库的 HTTP 自动化动作。新定时任务会读取飞书改动，无须替换 webhook 地址。撤销旧的 Feishu dispatch 令牌与公开仓库的 `ISSUE_DISPATCH_TOKEN`。暂停旧写入工作流并确认其运行和排队已排空，再将新仓库的 `SYNC_ENABLED` 设为 `true`。任何时候只允许一套写入端活动。
5. 手动运行 `mode=sync` 并在目标表完成读回核对，随后观察一次定时运行。PM 修改超过 30 次写入或 10 次清空时，需要在 `main` 手动运行并明确勾选 `confirm_large_pm`。自动建单需要负责人单独启用 `PHASE3_PUBLIC_CREATES`。
6. 确认切换后由维护者永久停用旧 workflow 并归档旧仓库。回滚时先关闭新仓库的 `SYNC_ENABLED`，等待新写入任务结束并确认排空，再恢复旧写入端。

人工发布经过审核的摘要时，可从受信本地环境使用 `scripts.feedback.approve`。使用 `--approve` 前先暂停自动写入并等待其排空。人工审核数据保存在飞书内，公开运行日志和摘要输出计数或 Issue 编号。

## 离线测试

```sh
uv run --no-project --python 3.12 --with pytest python -B -m pytest --confcutdir=tests/tooling/feedback -q tests/tooling/feedback
```

`history.json` 是一次性迁移映射，当前链接由飞书的 Issue URL 和 ID 识别。审计 `baseline.json` 仅保留现有计数阈值。成员播种程序和静态身份表留在旧仓库。
