# GUI22 · 两名 Pi 成员的入口与转交实测

2026-12-16，关联 #891 的 A08.2、A09.2 和修复统筹 #903。两次都在进入第一名成员前停住。GUI 已能保存两种流向。没有一次可据此签收为第二名已经接手。

## 测试边界

- 首轮 `b9b1030d9e7d790c263c2970a87469766220989e`（#955），第二轮 `a4e62ad32200a926fc1a1d43da8a0fa4012047f7`（#958）。两版使用同一操作脚本，独立临时目录。入口准入、执行记录查找和成员结构解析在两版之间没有差异。
- macOS，Chrome 159，1440 宽。使用开发构建的共享页面、真实本机 daemon、原生 actor 和两个独立 Pi 进程。一次性隔离身份，不使用任何现有私信。两名成员属于同一 Agent。
- 新建环境没有模型目录管理授权。隔离测试夹具将模型选择查询接到已授权的测试目录，使用其中的 hy4-flash。未替换启动、消息、队列或路由的执行结果。未检验首次配置模型服务。账号登录、跨机、安装包、真机窄屏均 UNKNOWN。
- 第一名由正常页面启动。第二名经公开请求接口启动，仅用于排除未就绪。此实验不证明“创建”会启动所有成员，也不把界面显示或两个进程就绪当作模型已经回答。

## 复跑步骤

1. 在上述任一提交的独立工作树运行 `uv sync --locked --extra test`、`npm --prefix gui ci`、`npm --prefix gui run build`。准备有两名 Pi 可用、只授权测试模型的临时环境。使用已隔离的 home 和 state，以 daemon 驱动打开 GUI。不能取到可用模型时停止并记下该步骤。
2. 新建 Agent，命名为 `handoff`。在“成员”手动添加两个 harness，各选 Pi、选择模型、完成。记录生成的两个成员名 `harness` 和 `harness-2`。入口选择前者。
3. 打开“消息流向”。依次添加从前者到后者的“完成后交给”和“需要帮助时问”。切到“运行”，点“创建”和“允许并启动”。核对两次 `agent.model.configure`、一次页面 `agent.start`，用 `agent.cell.get` 和 `agent.model.status` 独立读取。只使用该轮新建对象的标识。
4. 从 `agent.list` 取目标标识和测试工作目录，先确认目录在临时环境内。用 `targets` 过滤在线 Agent。只看到入口时，以公开方法 `agent.start` 启动第二位，参数为 `name=<本轮 agentId>`、`member=harness-2`、`harness=pi`、`mode=headless`、`cwd=<本轮测试目录>`、`approve=true`。验证两个不同成员均在线才继续。
5. 回到通讯录，点“给 handoff 发消息”。先发只需向提问者回复的对照，再发请按“完成后交给”转交的请求，再发请按“需要帮助时问”求助的请求。每次使用不同标记，每条只点一次“发送”。保存本轮消息 ID，在最后一次回执后等 11 秒，用当前发送人的 `conversations.history` 按同一会话逐条比对。短等待只用于取样，单凭没有回复不能定位失败。
6. 在这轮测试进程内对 `HeadlessCellDelivery.headless_envelope` 的真实返回和 `_DeliveryGateMixin._on_dispatch` 的真实入参做只读记录，保留成员、运行目标和就绪状态。记录前后均调用原实现。核对这两个进程的启动回执、目标名和首次选择结果。结束后仅退出本轮进程，清理本轮临时目录。

## 两次观察

| 操作 | 可重复的结果 | 判定 |
| --- | --- | --- |
| 保存连接 | 读到相同起点和终点，两条连接的触发标签分别为 `done` 和 `ask`。模型配置与预期匹配 | PASS |
| 入口启动 | GUI 授权启动 HTTP 200，只有第一名在线。显式启动第二名返回 `accepted=true`、`running=true`，两名均有就绪事件 | PASS，仅限上述分步启动 |
| 发信并读历史 | 三次 `message.send` 均为 HTTP 200。历史共三条，原三个 ID 全匹配，均为提问 | PASS，仅限问题进入历史 |
| 首次执行 | 准入结果是入口成员 `harness`。两个进程均可接收，均未被当前选择条件命中 | FAIL，GUI32 跟踪 |
| 完成后转交、需要帮助时问 | 第一个任务还没有执行。没有可归因于这两条规则的第二成员收件和结果 | BLOCKED，各自独立复验 |

## 故障点和对照

- `src/mobe/core/app/composition/cell_delivery/headless.py` 将入口成员记入本次分派。执行端 `src/mobe/core/runtime/harness/actor/behaviors/delivery/gate.py` 的选择条件却把它和运行记录的所属 Agent 名比较。两条运行记录都是 `handoff`，分别有自己的成员名 `harness`、`harness-2`。两条都不满足该条件。仅匹配成员短名也不够，别的 Agent 可以使用同名成员。
- `src/mobe/core/app/runtime/cell_results/__init__.py` 将普通结束与显式下一跳分开处理。正常结束不能因为存在一条名为 `done` 的连接就自行转交。输入的文字不能证明执行者已经发出带标签的下一跳。
- 对照命令 `uv run pytest -q tests/daemon/harnesses/python/test_route_terminal.py tests/daemon/cells/actor/test_routing.py tests/daemon/cells/actor/test_push_admission.py tests/daemon/harnesses/carrier/test_carrier_contract.py`。两个版本各 29 项通过，重复运行不累计。路由分支的单独测试没有覆盖这次两个 Pi 进程收到真实任务的过程。
- 后续依次核对同名成员不能串投、第一人确实执行、普通结束无误转，再分别取得显式转交与求助的实际执行者、原任务关联和第二位的收件回执。没有后两项证据时不关闭 GUI22。
