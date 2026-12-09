# 模型绑定与凭据退役交接（2026-12-09）

## 0.5.6 结论

本线的 daemon、契约、生成客户端和 Mock 交付已在 `dev`。截至 12-09 16:23 UTC，GUI 线提出的模型输入校验、会话准入和成功示例问题均已答复；本线没有已知的 0.5.6 待修项。P2 页面操作及浏览器验收仍由 GUI 线负责。若页面发现可复现的 daemon 问题，再按具体请求支援。整线凭据退役、2A 和 program 实体拆分排在发版后。

| 已合入 | 可直接使用的行为与证据 |
|---|---|
| [#530](https://github.com/Hyprial/mobe/pull/530)，`8e62d77810` | Jev/headless 使用绑定中的网关端点和普通凭据。两个真实模型各 1 次 mobe 绑定尝试，绑定回读与 worker 启动均通过，各 0 个 worker turn。隔离 Magpie 与合成上游覆盖默认模型、同实例覆盖和两种拒绝。 |
| [#546](https://github.com/Hyprial/mobe/pull/546)，`30ba218537` | Pi/Claude/Codex 支持 headless、interactive 的逻辑配置，保留旧 Pi connection。生成契约含 `logical-selection`、`logical-bound` 和旧 connection 示例；最终候选 `795877959b` 焦点 345 项通过，独立 gate 通过。真实 serving GUI 会话经本机 IPC 执行 status → configure → status，三次 HTTP 200，绑定修订为 1，Cell 修订从 1 到 2。该实测使用合成目录，覆盖范围到 GUI 会话 host。 |

P2 可直接使用手输模型 ID。公开 daemon 契约没有按 harness/mode 返回可选模型的列表方法。GUI 使用会话 catalog 的 `callable/state`，获得有效 Cell 修订后才能保存；`status.cell.revision=null` 表示当前未观测到修订。目录缺失返回 `TARGET_NOT_FOUND / validate / model-not-found`，原绑定保留。Jev 使用独立的网关探测语义，见 [模型绑定存储契约](../../contract/daemon-request/model-binding-storage.md)。

## 相对新 dev 的盘点

比较固定在 `dev@08a54011962ff1beeb45823ae2e45c47376b7b4b`、`intg/agent-provider-retirement@62dd82c3d86246beb1804f1fae62ff9dcdac4c97`，共同祖先 `1b4fd4a174e0e7312e1dfe701ec4dc0a47d9da58`。下列命令分别查看集成线自分叉以来的改动，以及与新 dev 试合时的冲突。两者均不改工作树。

```sh
git diff --stat 08a5401196...62dd82c3d8
git merge-tree --write-tree --name-only --no-messages 08a5401196 62dd82c3d8
```

分叉以来集成线改过 153 个文件，含已独立交付的 Jev；只读试合返回 36 个冲突路径。冲突集中在 create/start、lifecycle、routine、模型配置、生成物和对应测试。按公开方法逐项比较祖先、dev、intg 后，仍有以下差异：

| 范围 | 当前差异 | 发版后处置 |
|---|---|---|
| Jev 与公开配置 | `python_worker/` 和运行时 `model_binding/logical.py` 在两端相同。旧 intg 的 configure/status/cancel 声明是逻辑配置单一路径；dev 已有兼容联合类型、connection 回读和新增 Mock 示例。 | 从新 dev 起步。保留 #530/#546 的实现、拒绝码、示例和回归测试。Jev 重新配置覆盖可单独移植；旧 OpenAPI、生成表和整份 handler 不可覆盖 dev。 |
| 创建、启动与绑定 | dev 的 `agent.create/start` 仍有顶层 `provider/model`。intg 的 create 增加 `member/modelConfiguration`，仍声明顶层 `provider/model`；intg 的 start 改为 `modelConfiguration`。涉及 create-on-start、部分成功后的同操作重试、绑定修订及恢复时的会话校验。 | 对照 [退役设计 §3.2、§4](agent-provider-retirement-2026-12-08.md) 与仍开放的 [#347](https://github.com/Hyprial/mobe/pull/347) 去重。区分已写实现和待删除字段，验证已有客户端迁移。 |
| 成员状态、Cell 与调度 | `agent.list/rename` 和 `agent.harness-args.get/set/clear` 的结果投影有差异。intg 加入绑定编辑冲突、reconcile 暂停与重读、PAC/routine 协调者显式模型及其 CLI/模板；`routine.plan` 的示例随之变化。 | 与 create/start 同步验证 member 归属、空 Cell、旧数据、托管拒绝顺序和 routine 现有 actor 模式。 |
| 诊断 | intg 的 `doctor.model-catalog` 增加 `outside-catalog`、`not-queried`，区分 Jev 与普通目录模型。 | 单独验证诊断操作不触发推理，结果和 CLI 同步。该接口不承担 GUI 模型列表职责。 |
| 旧凭据公开面 | 两端仍声明 7 个 `agent.provider.*` 和 4 个 `agent.secret.provider-*` 方法。退役设计还覆盖 CLI `grant-key`、旧登录/授权注入和 GUI 调用方。 | 最后与消费者原子切换。先盘点旧方法、CLI 及非模型 secret 的实际使用，再处理路由、生成物、文档、迁移指南。 |

## 发版后的拆分与验收顺序

1. **建立新基线。** 从届时的 `dev` 建独立工作树，逐项移植上述剩余行为；原集成工作树保留 2A 现场。审查 #347 的 create 实现与已合入切片的重叠；依照当时 MethodSpec 重生成声明、OpenAPI 和客户端。先跑 #530/#546 的公开入口回归，包括旧连接与逻辑配置并存、错误脱敏、重放和 GUI 会话回读。
2. **按成员绑定的 create/start、Cell 与 PAC。** 以 lifecycle/create-on-start 为一个可验收单元，再接 reconcile、routine 和诊断。覆盖无 harness 创建、带 harness 的模型要求、指定 member、绑定失败后恢复、拒绝未绑定启动、Cell CAS 冲突和已绑定会话恢复。分别核对 IPC、CLI、HTTP 的字段及错误，保留已批准的破坏性变更到消费者切换时再发布。
3. **2A 作为独立恢复验收。** 最近一次跑到 `23 passed, 3 failed, 10 warnings`。多块传输的 daemon request 和 CLI 成功路径已通过。Pi 锁用例因 cwd 是配置目录的祖先而在 `agent.create` 提前失败；把 create/start 指向同一个独立 workspace，再验证确实持有 SQLite 写锁、释放后 worker 恢复。另两项分别在目标 SIGTERM、SIGKILL 后得到 `TELEPORT_INCOMPLETE`，源 worker 均未恢复。先记录源端 restart 错误及停机前后的 desired-state 行，再判断是否丢失绑定/会话依据。最终断言须同时覆盖源端原身份、会话、工作目录和绑定；保留修订校验。较大 IPC 对照在旧候选与固定父提交上都有同样的 68 个失败和 1 个错误；重建后需在新基线重新对照。
4. **退役旧接口并收口。** 与 GUI 线核实新页面已覆盖旧调用方后，同片删除 11 个方法、对应 CLI、凭据注入和兼容分支，复验非模型密钥及用户级 Magpie 账号操作。按原设计将各单元在集成线上验证，最终以协调者批准的里程碑 PR 合入 dev。重新跑焦点、结构/边界、生成物、托管 gate 及隔离 E2E。[#525](https://github.com/Hyprial/mobe/pull/525) 单独处理 Jev program 实体。

## 2A 工作树现场

以下文件只存在本地修改，尚无对应产品修复提交。接手时先运行 `git status --short` 和 `git diff`；未跟踪的共享夹具须单独保留。最近失败的用例在 `tests/integration/teleport/test_teleport_interrupted.py` 与下表中的 Pi 测试。

| 路径 | 用途 |
|---|---|
| `tests/fixtures/network/magpie.py`（未跟踪） | 隔离的回环模型目录夹具 |
| `tests/core/edge/adapters/provider/magpie/test_gateway.py` | 复用目录夹具 |
| `tests/integration/teleport/conftest.py` | 创建已绑定源成员，按实际会话写测试轨迹 |
| `tests/integration/teleport/test_logical_model.py` | 显式离线场景 |
| `tests/integration/teleport/test_teleport_success.py` | 验证绑定对应的落地目录 |
| `tests/daemon/harnesses/pi/headless/test_pi_headless_database_locked_e2e.py` | 已绑定 Pi 的 SQLite 争用场景，当前受 cwd 选择阻断 |

恢复后的首轮焦点命令为 `uv run --no-sync pytest tests/integration/teleport tests/daemon/harnesses/pi/headless/test_pi_headless_database_locked_e2e.py`，使用隔离 home、固定 Pi SDK 及共享重测锁。集成线原有 Jev 实测见 [网关绑定记录](../notes/roadmap/jev-live-binding-2026-12-09.md)。
