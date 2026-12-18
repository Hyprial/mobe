# 邀请核对的隔离验证

对应 [#1132 的设计](../design/invite-org-preview.md)、[共享界面契约](../../contract/org-network/invite-preview.md)
与 [v3 条件兑换契约](../../contract/sidecar-tailcat/invite-preview-v1.md)。

## 范围

普通根组织使用 `owner-grant` 且签发设备是唯一授权设备时，可以从当前目录和 ACL 发布核对所需的绑定。
缺少绑定的旧邀请、无法覆盖所有写者的目录、子组织和不支持扩展的边车不提供核对。
签发端重启后旧发布回执不能重新启用投影。改名或权威切换关闭原投影后，需要重新签发。
账号核验邀请依赖尚未核实的跨仓只读能力，状态为 BLOCKED，不向信箱发请求。
公开申请和 CLI 保持原路径。

## 两端联测

在隔离的测试环境、已安装项目测试依赖和匹配的 Go 工具链下，从仓库根运行
`uv run python -m scripts.verify.invite_preview.runner`。
使用参考 actor 引擎复跑时显式设置 `MOBE_ACTOR_BACKEND=reference-abi`，单独记录结果。
运行器通过 Go overlay 编译测试入口，使用临时目录和匿名管道。
两端使用实际的 Tailcat 管理器、设备密钥、控制挑战与持久决定。
控制连接由内存管道承载，OrgFS 使用隔离传输，daemon 使用方法注册表和测试应用装配。
此范围不覆盖物理网络、生产服务、浏览器或桌面壳。

首次联测使用参考引擎。只核对一次后退出，控制请求只有一次预览，
签发端存储摘要、目录及 ACL 的活动成员和加入端本地目录列表保持相同。
第二次核对后确认，执行四个加入步骤，观察到一次条件兑换、一次成员公告、零次旧兑换。
目录行是读写，ACL 行是只读。重放本机引用被拒绝，条件兑换次数仍为一。
参考引擎和原生引擎均完成了改名再改回后的旧确认拒绝。两次改名只需关闭一次投影。
原生引擎使用同一 Go 夹具预编译的可执行文件，夹具经 gofmt 后逐字相同。
在两端对目录写入入口计数，取消时写入调用为零。旧确认收到 INVITE_INVALID，公告为零。
重新签发并确认后，目录和 ACL 各执行一次条件写入，顺序为目录、ACL。
最后一次成功流程中有 1 次预览、1 次条件兑换、1 次成员公告、25 次成员状态读取、
5 次决定读取。状态和决定读取次数会随调度改变，不作为协议常量。

## 其他回归

- 首次表单提交的回归用例见 `gui/tests/features/org/org-dialog.test.tsx`。旧实现直接调用一次加入，预期为零。
- `tests/daemon/org_membership/invites/test_preview.py` 检查会话、设备和发布回执。轮换设备服务公钥、回放被更高修订取代的回执，两项均曾复现错误放行。
- `tests/daemon/org/cell_actor/member_admit/test_decisions.py` 检查已完成的两处成员行不会因改名而重写。
- 两端证明向量见 `contract/sidecar-tailcat/invite-preview-v1.json`。在 `sidecar/mobe-tailcat` 运行
  `go test ./internal/redeemproof ./internal/membership/decisiontest ./internal/membership/boundtest`。
- 只记录次数、状态和结果。不要把邀请、设备证明或会话内引用复制到日志和报告。

## 合入后的回归

[原始 CI](https://github.com/Hyprial/mobe/actions/runs/50242272004) 中 GUI 的四种场景均复现确认前缺少会话检查。
`gui/tests/contract-mock/conformance.test.ts` 逐项比较状态、应答和目录摘要，并检查成功预览后的单次确认与重放拒绝。
`tests/daemon/org/rename/test_replication.py` 区分签发时缺少边车能力和发布后失去能力。
前者不应产生发布意图，后者必须保留失效屏障，直到重新取得并核实回执。
`tests/shell/http_contract/test_projection.py` 检查共享错误结构仍拒绝非法外层字段、错误码和错误数据。
`tests/shell/gui/devtools/test_schema_size.py` 继续以实际提供的字节数检查 25% 余量。
本轮修复的结果以新 PR 的 GitHub CI 为准。上面的双端实测属于原实现。
