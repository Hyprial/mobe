# #1099 合并树联合验收

2026-12-16，在 macOS 源码工作树 `c142fa8592a5af2583bc03a5bc32fa5e986f3899` 上复验。该提交包含 dev `a25257ec1e92a4237f684c6f88f3344e8eb074ef` 和三个子 PR。三项原始故障及产品侧验收标准见[处理决定](../../design/gui-feedback-2026-12-16/README.md)。

## 实际操作

每轮重新建立临时 home、独立 socket 和浏览器上下文。共七轮 Chrome 159、实际 daemon 与源码生产构建，浏览器没有替换业务响应。具名 Codex 启动及首页提问使用实际 app-server 和测试模型工具回信。试聊的历史对照由隔离测试端显式发回，不评估模型。以下请求数含页面只读操作，发送次数在各行单列。

| 操作 | 合并后实际结果 | 浏览器请求数 |
| --- | --- | --- |
| [16](codex.md) 新建具名 Codex，在 1440 和 390 像素下各运行一次 | 两轮均未改入口，首发各 1 条。独立读回原问和同一会话的回复，正文在页面可见，横向溢出 0。 | 40、42 |
| [12](trial.md) 离线时点试聊，启用后原页重试 | 首次拒绝。启用后进入原会话，保留新草稿，旧提示消失。仅人工测试提问 1 次，刷新后原问和答复可见。 | 112 |
| 12 在线后停用，再点试聊并重开 | 在线能进，停用后两次均拒绝进入，发送 0 条。 | 101 |
| 12 已发布的具名 Pi 入口在线 | 编辑页显示入口在线。回到原 Agent 会话，原草稿在，发送 0 条。 | 48 |
| [11](question.md) 首页写问题，选接收人后确认发送 | 1440 和 390 像素各复验一次。选定时发送 0 条，确认后各 1 条，返回 200。独立 IPC 读回问题和回复，重进可读。 | 51、57 |

七轮均无页面错误、失败请求或非预期浏览器外联。安装包、跨物理设备、真实付费模型、手机真机和原生壳为 UNKNOWN。

反馈 25 另见[设备准入对照](device-admission.md)。`git diff --exit-code a25257ec1 HEAD -- gui/src/features/org src/mobe/core/domain/cells/kinds/org src/mobe/core/app/daemon_wiring/onboarding contract` 为零差异。已撤出的方案没有计入三项修复或验收。

## 本地命令和结果

- `uv run pytest -q -rs` 后接 [Codex 清单](codex.md) 的 45 个文件。679 通过，3 个可选外部 Claude SDK 探针未启用，跳过，不计通过。
- `npm --prefix gui run test:unit -- tests/features/agents tests/theme-contract.test.ts tests/features/chat tests/features/profile-gap/agent-library-gap.test.tsx tests/ui/notifications.test.tsx tests/chat-channels tests/features/group-journey tests/features/avatar/avatar-page-route.test.tsx tests/features/profile-gap/avatar-unavailable-editor.test.tsx tests/tooling/refactoring-ui-check.test.mjs tests/architecture/unavailable-copy.test.ts tests/features/chat-entry` 共 61 个文件，945 通过。各子 PR 与本轮有重叠，不累加。
- `npm --prefix gui run typecheck`、`npm --prefix gui run build`、`npm --prefix gui run client:reference:check` 和 `npm --prefix gui run verify:dev-product-parity` 通过，`npm --prefix gui run verify:dev-browser-parity` 17 通过。
- `./contract/run-all.sh --isolated-only` 通过。场景登记校验只检查文档，不代表运行了全部端到端场景。
- `uv run ruff check .`、结构限制、模块边界、Cell 权限边界、GUI 模块边界、请求路径和模拟数据来源检查通过。`node --test scripts/ci/ci-plan.test.mjs scripts/ci/ci-scope.test.mjs` 172 通过。公开全量测试交给 #1099。
- 首版文档触发旧名称检查，原因是七处仓库绝对链接。提交 `bbf52285c` 改用反馈编号和仓库内相对链接。检查脚本和例外清单不变。
