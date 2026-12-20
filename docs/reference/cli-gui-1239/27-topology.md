# 27　同一条命令，谁在什么进程里运行

当前状态：未实现

状态行指持续核查方案。2026-12-21 上海时间在 macOS 的独立工作树取 `dev@276af4724275cbeae39847311bdbe21cbf69ebf3`（#1593）。对照[上一轮](26-recheck.md)的 `bca7413da`。本页只记录行为和建议。[38 项逐行对照](operator-roles.csv) · [275 项总表](latest-methods.csv) · [分批摘要](../../notes/cli-gui-1239-2026-12-20/confirmation-276af472.csv)。

**对用户最重要的变化**　如果你让一个受管 Agent 替你删除另一个 Agent，命令可以存在，网页也能做，执行者仍可能被拒绝。此时应提示你用本机操作者入口重新预览影响，再由你确认。给这个 Agent 重复发同一条命令不会改变它的启动方式。对照 [#1239 的委派方案](04-architecture.md)，这类动作需要记录“由谁完成最后一步”。

| 编号 | 触及范围 | 本轮读到什么 | 建议 |
| --- | --- | --- | --- |
| T10 | 38 个方法，尤其 M061 和 5 项带身份参数的请求 | 契约统一概括了拒绝类型。实测终端查看的检查范围较窄，部分请求先报参数错误 | 分别注明触发条件和错误优先级。只得到拒绝或查无目标，未证明能够完成业务 |

## 先按用户路径验证删除

本轮专建空目录和临时测试身份，真实 daemon、GUI host、Chromium。通过 IPC 创建一个可丢弃的 Agent 并用 `agent.list` 核对数量为 1。无外部账号、终端内容、真实工作区或平台调用。

1. 在独立子进程分别给出仓库定义的三种受管运行标志之一。对同一个测试对象各执行 `agent destroy … --yes --json` 和 `agent model configure … --json`，包含配置所需测试参数。共六次，退出码都是 1，JSON 为 `CALLER_NOT_AUTHORIZED`。每次重查对象仍为 1。只断言模型请求被拒，未验证模型正向配置。
2. 从桌面网页打开通讯录，点该 Agent，再点「删除 Agent」。观察到 `agent.destroy.preview` 返回 200。点取消，`agent.list` 仍为 1，没发执行请求。
3. 重开预览，第二次预览 200。弹窗内点「删除 Agent」，`agent.destroy` 仅发一次，200。独立 IPC 查为 0，关闭网页并重启同一测试目录下的 daemon 后仍为 0。页面未报告脚本异常。两次预览共一次提交。
4. 首轮检查工具以「删除 Agent」匹配弹窗标题、以「确认删除」匹配按钮，预览 200 后等待超时。面板实际以对象名作标题，按钮为「删除 Agent」。另一处对话框才使用「确认删除」。按当前面板标题和控件作用域定位，在全新目录得到上述结果。这里没有改产品，也没有把首轮超时当成删除失败。

定位见 `gui/src/features/agents/impl/panel/DeleteAgentDialog.tsx` 第 122–134 行和 `impl/destroy/AgentDeleteDialog.tsx` 第 60–66 行，后者路径相对同一 feature。`impl/api/agent-writes.ts` 第 290 行有本机操作提示，本轮浏览器走的是正常操作，没有实点到拒绝提示。CLI 前置检查见 `src/mobe/cli/commands/common/support.py`、`agent/admin.py` 第 142 行、`agent/model/__init__.py` 第 37 行（后两处相对 `src/mobe/cli/commands`）。

## 再把 38 个方法按调用条件分开

本轮对比 `contract/daemon-request/openapi.json`。两个版本注册名一致，`x-mobe-methods` 只有 38 个条目的 `errors` 有变化，移除各自新加的 `LOCAL_OPERATOR_REQUIRED` 后与原声明相等。23 个 HTTP 路径的响应声明也变了，剩余 15 个只有 IPC。普通操作者路径按[第 23 篇](23-observations.md)实测，三种 home 条件下共 1,352 条 IPC 与同源 HTTP 记录、289 条 CLI 帮助记录，与 `bca7413da` 同口径分类均相同。HTTP 样本含占位和业务拒绝。静态调用、属性引用、字面量三组定位也相同。因而只比较方法名和常规返回会漏掉这次变化。

应用内检查另算。沿用 `tests/daemon/ipc/owner_topology/support.py` 的 `bare_application` 和 `place_peer`，每个方法每种条件重建夹具。使用真实应用的 `handle` 和测试 IPC 来源，替换进程关系查询，共 38 × 5 次。输入取 23 份契约成功样例、13 份空参数、一个仓内签发测试请求和一个合成终端对象名。只检查首先出现的响应，未运行实际签发、连接外部终端或配置提供者。

| 每项只改一类调用条件 | 结果 |
| --- | --- |
| 来自受管成员终端的进程 | 38 项都为 `LOCAL_OPERATOR_REQUIRED` |
| daemon 子进程、自家私有核心托管的进程、无法读取父链，分别运行 | 每组 37 项同上。每组的 `agent.tui.attach` 都报 `AGENT_NOT_FOUND` |
| 普通本机进程，带合成的 `actor` 参数 | 33 项 `CALLER_NOT_AUTHORIZED`，5 项 `INVALID_ARGUMENT` |

**怎样解释 T10。** [本机操作者规则](../../../contract/daemon-request/README.md#local-operator-topology)、[决定](../decisions.md#d-local-operator-topology)和 [KP-308](../known-problems.md)解释了区分身份与进程来源的原因。`src/mobe/core/edge/api/ipc/router.py` 第 190–241 行检查身份参数、IPC 来源和进程关系。`src/mobe/core/app/terminals/members.py` 第 162–189 行的查看入口单独防止受管终端连接自己。本轮 M061 使用空名册，只证实另三种输入查到了空名册，没有终端连接成功的证据。应明确终端查看是否按自己的较窄语义描述。

带 `actor` 的五项为 `agent.secret.provider-list`、`agent.tui.attach`、`doctor.model-catalog` 和 `management.adapter.remove` 及其预览。前置参数校验也能拒绝请求。只按授权码筛失败会漏这些样本，直接把它们改记为成功也会误导。此处为契约表述与测试覆盖的待核项，未推断权限放宽。

## 这会改变哪几项代办建议

把 [38 项](operator-roles.csv)与 [232 条动作](intent.csv)按主请求、辅助或条件请求分别求交，忽略仅近似的入口。命中 27 个方法、24 条命令。20 条仅主请求命中，3 条主辅都命中，1 条只在辅助步骤命中。另 11 个方法没有直接的 CLI 主辅映射。未命中不能推断允许委派。

24 条中 13 条原来就没找到同义 GUI，7 条有相关请求线索，2 条部分相关，1 条系统或角色专用，1 条为网页近似占位。C217 查单台设备与 M231 列所有设备是两件事。建议分工中有 11 条设置、6 条本机、2 条引导、5 条代办。**代办要再问一句，谁真正动手。**

| 仍可帮助用户的部分 | 需要本人或本机操作者的部分 |
| --- | --- |
| C010 核对适配器名字、解释移除影响 | M122 预览和 M121 移除。即使网页有入口，也不能把确认交给受管进程 |
| C058 解释一次未知投递可能重复 | M124 只由本人决定是否重试。没有找到同义网页按钮 |
| C084 核对要删的是哪个 Agent | M027、M026 在本机预览、确认。取消后不提交 |
| C109 帮助定位模型配置操作 | M044 需要本机操作者。没有找到同义网页按钮 |
| C086 正常启动及查看进度按启动规则处理 | 仅条件步骤 M061 连接终端有此次交集，不应把 M059 的启动一并判为受限 |

其中 C058 和 C109 落在[未定位入口的 43 条代办候选](24-rules.md)中。若把整个代办候选集当作“Agent 已经能替用户办好”，就会遗漏这两项。建议保留用户从主 Agent 提问的入口，展示明确的下一步，分别核对本人实际可用的本机操作和 GUI 引导。此表是方法交集与角色样本的推导，未在真实受管终端发起每条命令。

## 核验和后续门禁

`tests/daemon/ipc/owner_topology/test_owner_method_admission.py` 的 `CALLS` 选了 12 个方法。本机操作者和 GUI host 正向用例允许下游失败，证明了通过准入检查。要证明“能用”，还需类似本页删除的完整读回。建议 CI 为声明改变的方法附上用户、受管进程、实际 GUI host 和缺前提四种条件。常驻协调者遇到本机操作者限制只报告可交回用户的入口，不替用户确认，不替换执行身份。

本轮先在干净 checkout 准备本机原生模块并确认来源，临时目录、测试 home 与浏览器隔离。以下为目录内可复跑的仓库检查，另行采样步骤如上。前一批取 27 个文件，736 通过、两条警告。后一批 58 个文件、842 通过。构建通过。未在 Windows、真实外部账号和已安装桌面壳复验。

```sh
git diff --name-only --diff-filter=ACMR bca7413da 276af4724 -- tests/ \
  | grep -E '(/test_[^/]+\.py)$' | xargs uv run pytest -q --tb=short
npm --prefix gui run test:unit -- tests/features/agents tests/features/settings \
  tests/features/model tests/features/connections tests/features/avatar
npm --prefix gui run build
```
