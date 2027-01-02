# GUI 页面数据由谁定义，CI 怎样检查

当前状态：未实现

2027-01-01 · [决策索引](../reference/decisions.md#d-gui-data-shapes-dto)。P0 定义 GUI 的 DTO、组件边界和 CI 工程治理。生成底座消费后端导出的静态契约快照，在构建时生成传输数据类型（DTO）。前端维护展示模型和交互状态。先统一 DTO 定义与生成底座，再启用 D1–D4 只告警扫描，最后逐组件迁移。告警扫描发现问题或工具失败均退出 0。本文不接工作流、不启用阻断、不切换产品入口。

## 一份页面，三层数据所有权

沿用[桌面直连](desktop-direct-2026-12-24.md)、[A10](architecture-boundaries-2026-12-03.md#a10-gui-与-daemon-的依赖方向)和[原生配对决定](../reference/decisions.md#d-paired-app-is-user)。按统一桌面与浏览器方案 U0 预留三种接入，共用一份 `gui/dist`、一个生成客户端和一套页面会话接口。桌面走同一系统用户的 IPC，原生 iOS、Android 沿用 Tailcat，受邀 HTTPS 浏览器由 Worker 内的 Tailcat Wasm 经 WSS 连接 DERP。网站只发静态资源。地址、连接、身份与密钥归宿主。后两种接入的授权范围不同。

| 层与所有者 | 输入、输出及职责 | 禁止跨越的边界 |
| --- | --- | --- |
| 1. daemon 页面契约与生成客户端 | daemon 声明页面可见的 Params、Result、命名子对象、受控错误详情、流帧及方法元数据。生成客户端经注入端口收发。daemon 逐次核对权限与业务规则 | 静态类型不包含真实身份、凭据、当次可用性或可写清单。桥只管会话与传输，不能成为业务模型来源 |
| 2. feature adapter、controller 和共享展示模型 | adapter 只接收 `BackendConnection.client` 的窄子集与 `methodAccess`，将已校验结果映射为模型、动作、不可用原因和受控错误。controller 管进度、迟到响应、合并与去重 | 可用 alias、`Readonly`、`Pick`、索引访问。禁止另建连接、另存一份权威消息或把原客户端和传输控制权交给组件 |
| 3. ViewModel 与组件 | 前端纯投影出列表行、`ChatItem`、`ChatViewModel`、props 与动作。组件管理输入、选择、加载与可见状态 | 不解析线路结果，不推测宿主或写权限。后端不生成界面文案、布局或交互状态 |

feature 适配器在使用前验证生成结果，将所需字段映射为 ViewModel 和动作。组件的加载、交互、失败和待核状态由前端维护。形状相同的值对象须核对语义和所有权，才能判断是否复用。

## 静态契约快照是生成输入

后端拥有契约语义、静态导出和运行时准入，GUI 按稳定的快照输入边界实现生成、消费与核验。现阶段的快照源为 `MethodSpec` 与页面纯投影。未来若采用独立中间层导出契约，可由输入读取器适配；同等投影应生成等价的客户端、DTO 和校验。导出的字段与方法按公开契约演进，具体功能、后端生产流程和中间层结构由各自设计负责。

## 现阶段的页面投影与生成

[注册表](../../src/mobe/core/edge/api/request_catalog/registry.py)的 `daemon_openapi()` 汇集声明和样例，[export_openapi](../../src/mobe/kernel/impl/contracts/daemon/method_spec.py)离线导出 [OpenAPI 快照](../../contract/daemon-request/openapi.json)。当前 `x-mobe-methods` 收全量声明，`paths` 只收 HTTP 暴露项，`components.schemas` 为空。[PageMethod.from_catalog](../../src/mobe/kernel/impl/contracts/daemon/page_access/methods.py)目前仍借用 `httpExposed`、`httpBinding` 和 `project_http_*`，还会排除不支持的声明与缺少预览配对的方法。[本机入口](../../src/mobe/core/edge/api/ipc/page/serving.py)和[配对入口](../../src/mobe/core/edge/api/ipc/page/paired.py)共用 `_page_catalog`。[page.methods](../../src/mobe/core/edge/api/ipc/page/call.py)只提供运行时目录信息，当前页面流仍有 `PAGE_STREAM_UNAVAILABLE` 限制。

### 唯一生成链

1. `core/edge` 组合注册表，经 kernel 公共面调用纯页面投影。把页面资格、参数裁剪、结果过滤描述、受支持模式和预览配对从现有实现抽出，静态导出与运行时 `PageMethod` 共用。旧 HTTP 标记只在迁移入口归一为页面声明，退役前解除依赖。按方法核对纳入、排除原因和展开后的形状，差异逐项审定。运行时仍由 `bind_params` 拒绝宿主专用字段并注入已核身份，`publish` 校验、过滤再校验，`error_data` 只放行已声明且匹配的详情。动态 `state`、`callable` 和资源过滤留在 daemon。
2. 在同一 OpenAPI 3.1 快照中增加独立的 `x-mobe-page-methods`，以版本和按 `name` 排序的唯一方法记录表示静态上限。每条含 `name`、`mode`、`paramsSchema`、`resultSchema`（流为帧）、`mutates`、`retry`、受控 `errors`、`confirmation`，按声明带 `timeoutSeconds`、`preview`、`previewOf` 和获准的兼容信息。只引用页面可达的 `components.schemas`，沿用 JSON Schema 2020-12。业务生成和输入摘要只读这份投影及其本地引用闭包。全量 IPC 表、运行中服务、握手采样、FastAPI 路由、HTTP 头、路径与成功包络均不得作为业务输入。
3. 在后端声明旁登记「方法、结果路径、语义名」，先裁剪再提名。只接受文档内 `#/components/schemas/…`，验证可达性、展开等价和导出名唯一。同名同结构才可复用。同名异形、规范化撞名、悬空或循环引用、未支持的 `$ref` 兄弟约束一律报错。禁止下载外部引用、按结构猜同义、按遍历顺序加数字或经引用露出内部字段。首批只在新投影抽取，旧 `paths` 和 `x-mobe-methods` 保持内联。
4. [现有脚本](../../gui/scripts/generate-reference-client.mjs)会丢掉 components，并给 unary 补 `properties.result`。[生成器](../../gui/scripts/generate-client.mjs)要分开 HTTP 读取与通用发射，页面读取器直接传业务参数、结果或流帧。保留 `*Params`、`*Result`、方法树与元数据，增加命名导出及符号到方法、路径的索引。工厂和 [connection.ts](../../gui/src/app/backend/connection.ts)依赖 `invoke`、按需 `stream` 与 `observeCatalog` 的结构端口。旧 `HttpTransport` 只实现端口。旧 mock 单独消费旧表、HTTP 信封或显式解引用的副本，保留[声明导出](../../scripts/verify/dump_daemon_request_declarations.py)的原输入和例子。
5. Rust 先共享方法标识、样例与兼容向量，按需生成窄类型。[描述符](../../crates/mobe-client-core/src/wire/descriptor.rs)继续核对握手并向桥投影，Swift/Kotlin 壳不另建业务模型。命名仅发生在构建投影。[原生发布](../../src/mobe/core/edge/api/request_catalog/mobile/paired/__init__.py)仍按 `published_schema` 的数值边界与确认元数据计算摘要。不向旧 hello 发送新字段或裸 `$ref`。

首批验证使用已公开的重复嵌套形状。按声明位置登记语义名，逐项比较抽取前后的展开结构、生成符号和旧入口结果。

**退役验收**。去掉 `paths`、HTTP 头、信封、旧 mock 和网页宿主依赖，独立生成的业务类型、元数据、校验器须逐字节相同，adapter 与视图零改动。只做命名时，已登记的展开结构、旧声明及例子、原生 revision、目录摘要、[移动目录向量](../../contract/fixtures/mobile-catalog/)和旧客户端答案都须不变。沿用现有声明能同时保留身份注入、重试和确认语义，避免第二份 IDL 或手写等价 schema。仅给旧生成器增加 `$ref` 无法满足以上条件。

## 边界校验与混版

[旧传输](../../gui/src/client/transport.ts)检查信封后仍有 `parsed.result as TResult`。静态类型在运行时已擦除。先从同一页面投影构建按方法加载的静态结果校验函数，在共享客户端或 feature 读口验证一次。试点比较已登记结果的手写窄校验与 Ajv standalone ESM，锁定版本，核对运行时 helper、WebView、CSP、gzip 增量、冷启动、典型及大历史页耗时和峰值内存。禁止浏览器动态编译、放宽 CSP 或全量打包。未达预算保留原窄校验。未覆盖关键字、正则方言、超安全整数及组合歧义要报告覆盖缺口。

| 边界 | 处理与失败语义 |
| --- | --- |
| 生产方和消费方 | 生产方保持严格原 schema。仅对明确标注可扩展的普通业务结果派生消费副本，逐节点递归容忍新增未知键，含嵌套对象、数组元素和引用目标。封闭子节点优先，同一组件在开放和封闭位置分别处理。保留字典值约束、必填、可选项出现时的类型、缺失与 null 的区别、枚举、长度、数值、判别及 `oneOf` 唯一性。放宽会造成多分支匹配时保留专用解析 |
| 消费结果 | 不强转、不填默认、不原地删键。只投影已知字段，未知键不进状态、日志和后续请求。完整验证才返回完整 DTO，窄验证只返回窄模型。adapter 另核返回目标、操作关联和去重等不变量。失败只报受控路径和类别，禁止伪装空成功 |
| 封闭边界 | 请求参数、信封、握手、凭据、权限类别和范围、`bindingScope`、`verifiedWrites`、预览确认组及流控制帧严格按协商版本验证。未知安全判别值、缺少必需信息、重复或非法集合均拒绝。不得用业务结果的宽容规则放行 |
| 版本演进 | 旧读者忽略新增可选业务字段，新读者把旧端缺失的可选值显示为未知。新增可选请求参数有能力依据才发。删除字段、增加必填参数、收窄类型、改变判别须逐方法评估并治理兼容号。`PAGE_COMPAT` 决定能否通信，revision 标识方法声明，`catalogDigest` 描述同协议同授权范围目录，构建摘要只检查生成输入。禁止跨范围比较或以快照字节变化停整页 |

### 每次调用的权限与生命周期

- [当前描述符](../../gui/src/app/backend/types.ts)允许省略目录或写集合，兼容 fixture 的分支不作新生产默认。新入口显式选择宿主，缺桥或来源不可信即停，不回落到旧网页。要求成功握手、v1、`driver=daemon`、合法 phase、非空 `generation` 与 `catalogDigest`、显式 `methods` 和 `verifiedWrites`。源码 mock 单独装配。禁止把编译期方法表填入写集合。
- 可用性取当前目录可调用项、登录与阶段、绑定、逐资源授权和版本的交集。所有写还须在目录中标为写且列入 `verifiedWrites`。仅 `confirmation != none` 的方法核对确认组完整性。执行 `confirmation=execute` 时，须持有与 `previewOf` 对应、在当前窗口或当前绑定内有效的预览，宿主使用的窗口和绑定边界均须匹配。`confirmation=none` 的普通写禁止强求预览。用 `methodAccess`，不以 `methodStatus` 代替。区分未就绪、未验证写和不兼容。daemon 对每次调用、开流与持续发送复核，撤权停流。
- 三组准入对照。获准的普通写无需预览；空写集合拒绝写；获准的确认写还须持有本窗或本绑定的有效预览，来自其他窗口或绑定的预览一律拒绝。
- [移动桥契约](../../contract/mobile-bridge/README.md)的 `bindingScope` 只在宿主连接快照内存中比较相等性，不进业务 DTO、daemon 线路或日志，不能替代服务端 `binding_id`、类别与授权。进度按账号、目标、绑定和资源隔离，旧桥缺 scope 不恢复私有草稿，重配不复用快照。连接单一所有者切代时 `retire()`，旧引用的新调用为 `not-dispatched`，迟到结果不得覆盖新界面。已受理写保留真实回执，坏形或结局不明记 `unknown`，只按原键授权对账，绝不自动重发。
- 桌面握手不通整页停止。协议相通时按[逐方法兼容](../reference/decisions.md#d-phone-incompatible-only)停用不兼容方法及关联预览和全部执行。原生只在协商 `method-metadata-v1` 后用新元数据，旧手机保留原方法与权限。RPC 和订阅分别 hello，核对同范围能力、代次和摘要。描述符 revision 自检异常对无配对的读仅诊断，真实 `VERSION_MISMATCH` 停相应读取。手机落后且协议不通时[只读横幅](../reference/decisions.md#d-phone-behind-readonly)仍待实现，读也须成功准入。电脑落后提示更新电脑。
- U0 的受邀 HTTPS 浏览器及同机 PWA 必须显式协商受限版本和本轮获批绑定，`verifiedWrites=[]`。仅使用 U0 已批准的受限读和订阅目录，结果按授权范围过滤。不调完整 `daemon.status`，不自动标读，不开放写、审批、管理、终端、文件或 IPC 专用方法。版本缺失、不符、降版、错绑、撤权或协商失败即拒绝读写和订阅，绝不走旧手机分支。恢复只走同目标受限重握手和授权读。通知只提示，应用授权补读结果后才推进游标，按稳定标识去重。

## D1–D4 独立检查器

拟建 `scripts/ci/check_gui_data_shapes.mjs`。从锁定的 GUI 依赖及 [tsconfig](../../gui/tsconfig.json)为每个被扫描的树建立单个无输出 TypeScript Program，解析相对路径、`@/`、barrel、namespace、别名和解构。按符号原始声明和解析后的调用签名追踪来源，不执行产品模块。展示域先取 `gui/src/{features,components}/**/*.tsx`，宿主与权限扩至两目录的 `.ts`。装配按角色和符号单列，受限恢复纳入 `gui/src/app/backend/` 中参与会话装配和恢复的符号，不能豁免整个 `app/`。测试、dev、mock、生成物不作违规主体，生成物仍供来源索引和漂移核对。无法解析的本地来源单报覆盖缺口。

### D1 · 展示组件直接持有生成结果

追到生成 Result 或命名结果子对象的导入、重导出、注解、泛型、索引访问和断言，覆盖 props、state、ref、参数和返回值。按文件与原始符号去重，留首处和用例。改名 `Inspection` 仍能追溯。后续推断持有点与直接来源去重。仅转导、间接 `Pick` 或窄交叉投影先列候选。合法 Params、同名本地 `OrgResult`、仅后缀相同不报。修复时将读取和解码移至 `.ts` 端口，组件只接模型与动作，禁止改名或抄字段规避。

### D2 · 展示解析、调用、宿主和授权

| 子规则 | 命中证据与反例 |
| --- | --- |
| 结果解析 | 同一生成来源参数或其数组元素至少两个不同属性有 `typeof` 校验，并有结构守卫、拒绝分支或校验布尔返回。每函数一次。错误详情或派发状态按 catch 块另列候选。单独 `Array.isArray`、props 判空、判别渲染、过滤和本地 JSON 不报 |
| 直接调用 | TSX 先解析签名，再追接收者到 `connection.client`、生成工厂结果或确定未包装的原方法。每调用点一次。直接引用原方法仍按实际来源判定。经过适配器包装、仅保留签名的调用不足以证明绕过。未知来源只提醒，装配调用另计 |
| 宿主越界 | 追别名、解构、常量路径、动态导入和桥全局对象。查直连网络、旧端点、私选地址或 driver、HTTP 回落、创建客户端或连接及 `retire`。区分全局 `fetch` 与 `client.org.fetch`。读口的 `createGeneratedClient` 兼容工厂先查生产可达性，构造本身不证明联网 |
| 写权限假设 | 同时证明表达式来源和写动作或能力目标，查平台、UA、localhost、桥存在即授权，缺权限 `?? true`、伪造目录或写集合、把 scope 当权限。动态 `writable` 单列复核。普通按钮、表单只读、相机能力、样式、已审定的动作或缺少 UI 侧 if 均不足以定性 |
| 受限恢复读 | 沿装配符号同时证明受限会话来源、恢复入口可达该调用、解析出的原方法为完整 `daemon.status`，即使只消费结果也按调用点报告。合成受限恢复直读应命中。[原生获准探活](../../gui/src/app/backend/mobile-shell.tsx#L908-L914)、普通设置页读取及受限恢复的授权读不报。来源不明只列候选 |

### D3 · 手写镜像和同层重复

- 镜像取 feature 顶层、无泛型无继承、至少三个标识符属性的 interface 或对象字面量 type。首轮只收字符串、数字、布尔、字面量及其联合，跳过函数、索引签名和复杂或未解析类型。对生成 Result 根和嵌套对象用同一签名。排序字段与联合成员，统一引号，保留可选、null 和常量，仅跨线路比较忽略 readonly。要求全等，按本地声明去重，同一声明匹配多个方法仍只计一条。
- 重复取 feature 加 `state`，保留 readonly，具名字段须解析至同一声明。按签名聚组，区分同层、跨层与跨域。同形异义可保留，需核对来源和用途。仅在同方法、无投影差异的适配层建议 alias 或窄取，不向展示层倒灌 DTO，不跨 feature 深导入。
- 同形、相似率和子集永不直接阻断。只有另行明确稳定语义、公共符号、替代方式和适用范围后，才可对该范围再次逐字段定义单独立规。

### D4 · 命名和可复现性

- 过渡期仅盘点旧 `paths` 的 unary 200 JSON 结果。遍历属性、数组、字典值、条件和组合，跳过例子、错误、流和声明副本。仅计 `items` 直接为 object、至少三个属性且无 `$ref` 的位置，完整子树稳定序列化归组。新投影落地后按「方法、业务路径、语义名」检查已登记的位置，旧副本不重复计。核对引用闭包、导出可导入且唯一、展开等价，覆盖缺失、null、联合和流帧。未登记同形项只作发现清单。
- 在隔离环境按后端快照、声明、页面类型与元数据、校验器、mock、Rust 向量分段只读复现。沿用 `dump_daemon_openapi.py --check`、`dump_daemon_request_declarations.py --check` 和 `generate-reference-client.mjs --check`。覆盖仅改输入或生成器、漏提、删除与手改输出。已证实字节差异归发现，运行失败归不完整。未交付的新投影及产物标明待接入，不能记零漂移。新产物随实现登记[复现清单](../../scripts/ci/architecture-review-generated.json)，不调用会改写工作副本的流程。
- #3561 的回归须分别保留确定、候选、缺证及各自证据，不用总量相互抵消；`INCOMPLETE` 表示选中但证据或完成证明不全，`NOT_SELECTED` 表示未选中且未扫描，两者都不得记为 `CLEAN` 或零存量。另固定旧产物，分别做声明源单改、生成器单改、只漏一个客户端输出和手改输出：能复现并证明字节差的归确定漂移，输入缺失、生成失败或无法比较的归覆盖缺口，必要段报 `INCOMPLETE`，完整重生成作无漂移反例。此项只补自测与证据要求，不接工作流。

### 初始盘点与既有检查的分工

`cef7d09ea3` 的快照有 287 个声明，192 个 HTTP 项含 191 个 unary 和一个流，命名组件为零。按 D4 有 99 处、74 个方法、82 种结构、9 个重复组。页面准入数不能由这些计数推导。

前期只读调研覆盖 `gui/src` 481 个 TS/TSX 文件，展示域 155 个 TSX，扩展域 384 个文件。D1 为 13 个文件与原符号组合（agents 4、model 9，共 6 种 Result），另有 4 个间接候选。D2 有 1 个结果校验、2 个错误候选、1 个兼容工厂。11 处签名调用中 model 8 处、chat 3 处，不能据此断言越权。D3 有 112 个合格声明、13 个镜像候选（适配文件 6 个）、9 组重复共 19 个声明。各项会重叠。前期只比过 GUI 三个生成文件，后端到快照仍为 UNKNOWN。以上不作豁免账本，P1/P2 以锁定依赖复测。

| 现有责任方 | 保持原判断和退出码 |
| --- | --- |
| [check-module-boundaries](../../gui/scripts/check-module-boundaries.mjs) | 文件布局、导入方向、feature 公共面和分层 |
| [check_gui_request_paths](../../scripts/ci/check_gui_request_paths.mjs) | 网络原语、URL、HTTP 客户端导入与构造 |
| [check_gui_request_architecture](../../scripts/ci/check_gui_request_architecture.mjs) | 全量方法名、循环请求、动态调用、直接网络和 transport 越界。能识别方法名不等于页面获准 |
| [A10](../../scripts/ci/check_module_boundaries.py) | 按事件 base 逐路径比较 Python 框架导入、路由构造登记与 core 到 GUI 依赖，只减不增。禁止新增监听、转发、业务路由或复用启动授权 |

新工具只补类型来源、接收者与权限证据、命名及漂移。同一位置重复提醒合并展示并注明原责任方，不改旧例外、账本、阻断结果或 required 汇总。

## 三步渐进落地

1. **先完成统一 GUI DTO 定义与生成底座。** P0 定清静态快照输入、命名与所有权；相关接口稳定后，基于现阶段的页面纯投影与静态导出完成 TS 生成。验收包括干净检出可复现、命名 DTO 可导入、去掉 HTTP 包络仍生成同一业务类型、旧调用签名和 mock 继续可用。其他开发者的在途 PR 可照常推进，无需先整改手写 DTO。
2. **再以 warn-only CI 自动发现组件内手写 DTO 和越界直连。** 底座就绪后，由获批的 W 接入 P1/P2 的 D1–D4。按组件列出路径、行列、规则、生成声明及证据，分清确定发现、候选、覆盖缺口和合法 ViewModel。新增与存量均只告警，缺基线、故障或超时仍退出 0，原有必检照常执行。
3. **最后按清单逐组件渐进替换。** 维护者核实证据后，在适配器消费生成 DTO，组件继续接收 ViewModel 及动作。每片验证告警收缩、用户行为、权限、混版与回退，其他组件保留原路径。通用 GUI CI 守卫持续覆盖生成可复现性、导入方向、宿主调用边界和迁移回归，兼容证据按[同批兼容回放与签收](#同批兼容回放与签收)执行。替换收敛后，由负责人另批棘轮或正式硬门，工作流负责人再分别审定并接入对应范围。

### 0.5.7 命名试点与分模块复验

[DTO 迁移风险与分模块复验 #3568](https://github.com/Hyprial/mobe/issues/3568)提供 0.5.7 迁移风险与分模块复验输入。[#3560](https://github.com/Hyprial/mobe/issues/3560)仍是 DTO/CI 总体设计议题，[#3559](https://github.com/Hyprial/mobe/issues/3559)安排本 P0，[#3561](https://github.com/Hyprial/mobe/issues/3561)继续独立实施 D1–D4；页面接线、工作流及阻断分别提审。具体业务及生产流程由各自设计。通用流程只区分展示草稿、用户采用、执行和对账。

0.5.7 对照基线登记为 `5ee7064741900ebf36da0f593bc426b73bee02ed`。以下源码位置是实施时的复核指针，行号须随实际 head 重核；兼容案例是待执行的迁移对照，不代表产品已经验收。

#### 两个试点从声明到消费

| 拟登记语义名 | MethodSpec 与结果位置 | 实际声明和消费边界 |
| --- | --- | --- |
| `ConversationHistoryEntry` | [`conversations.history`](../../src/mobe/core/edge/api/request_catalog/conversations/__init__.py#L493-L507) 的 `result.entries[]`，声明见同文件 `_ENTRY` | 当前 [OpenAPI 快照](../../contract/daemon-request/openapi.json)的 `components.schemas` 为空，[`ConversationsHistoryResult`](../../gui/src/client/generated/types.ts#L960-L972)仍内联匿名项，不能声称已有命名 DTO。[`readHistory`](../../gui/src/features/chat-channels/impl/message-read-api.ts#L155-L203)校验后给私聊、群聊和[`重新核实`](../../gui/src/features/chat/impl/message/recheck-message.ts#L35-L66)消费 |
| `ConversationGroupMember` | [`conversations.get`、`conversations.create`、`conversations.members.add`、`conversations.members.remove`](../../src/mobe/core/edge/api/request_catalog/conversations/groups.py#L284-L325)及[`conversations.group.create`](../../src/mobe/core/edge/api/request_catalog/conversations/groups.py#L389-L396)的 `result.members[]` | 后端声明源实际称 [`MEMBER`](../../src/mobe/core/edge/api/request_catalog/conversations/group_schema.py#L79-L107)，经 `MEMBERS` 复用；Python 域对象和 [GUI 手写接口](../../gui/src/features/chat-channels/impl/group/group-admin.ts#L31-L40)才称 `GroupMember`。历史 D4 试点的唯一拟导出名保持 `ConversationGroupMember`；`GroupMember` 仅是现有后端域对象和 GUI 本地手写名，不另登记或导出；`MEMBER` 是声明常量而非既有导出名，各 Result 的内联成员也未登记 |

- 历史读保留 `documentId` 与发送 ID 的区别：[`conversations.list`](../../gui/src/features/chat-channels/impl/message-read-api.ts#L279-L284)把目录项 `conversationId` 映射为历史读 `documentId`，把 `legacyConversationId` 映射为发送侧 `conversationId`。历史项自身的 `conversationId` 仍是原发送 ID。保留 `intent`、`replyTo.messageId/from/excerpt` 原题、发件人 `from`、`to`、`origin`、页完整性和当前调用者可读范围，不因同名或同形合并。
- 在原消息和正文核实通过的设备送达核实中，`editedAtMs` 存在时仍为送达未确认；未编辑时仅 `states` 缺省才回退旧回执，`deliveryReceipt=delivered` 表示送达对方设备；显式 `states=[]` 仍为送达未确认。同输入回放保留 `editedAtMs` 存在与缺省的成对样例。`nextOlderCursor === undefined` 才落回 `nextCursor`，显式 `null` 停止向旧页翻查，必填 `nextCursor` 只接受非空字符串或 `null`；当前 `readHistory` 对缺键（`undefined`）、空字符串或其他类型均抛「历史消息格式不正确」，没有将缺键兼容为 `null` 的回退。找不到原消息只报告只读核实结果，绝不重发。
- 历史 `bodyOmitted` 是可选非空原因字符串；[`ConversationsUnreadListResult`](../../gui/src/client/generated/types.ts#L1108-L1110)的 `items[].preview.bodyOmitted` 是布尔，两者不得共用字段映射。可选键出现时仍按各自 schema 校验类型；缺失、`null`、`false`、空字符串和 `[]` 不互相改写，`null` 是否合法也由各位置 schema 决定。
- 群成员须分别核对调用者级 `canManageMembers`、成员级 `manager` 和发布白名单 `canPublish`，再与当前目录中的具体写方法取交集。旧端省略 `canPublish` 才走兼容回退：显式 `false` 拒绝、显式 `true` 允许对应 UI 动作，均不得被 `??` 覆盖。后端当前投影由 [`effective_can_publish`](../../src/mobe/core/domain/messaging/conversations/record/kinds.py#L345-L347)优先采用同 `joinedAtMs` 的覆盖权，缺省回退 `manager`。
- 两个现有显示回退按原位置保留，不发明统一权限规则：[Recap 控制器](../../gui/src/features/chat/impl/controller/use-chat-controller.ts#L503-L508)对当前成员用 `canPublish ?? (manager || isGroupOwner)`，其中 `isGroupOwner` 来自调用者 `canManageMembers === true` 或 `createdBy === participant`；[成员面板](../../gui/src/features/chat/impl/panel/use-group-panel.ts#L272-L290)逐行用 `canPublish ?? (manager || detail.createdBy === memberId)`。发布开关另核 `conversations.members.publish.set`，管理成员另核根群、当前调用者和增删方法。UI 允许不替代 daemon 授权、目标校验、实际写限制和 adapter 的群所属核对。

#### 共同运行时与写入不变量

- 结果校验器与命名 DTO 来自同一声明，逐项验证所需嵌套结构和可选键出现时的类型。完整验证通过才返回完整 DTO；只验所需字段时只返回窄模型，不能伪装完整 DTO。缺失不填默认，`false` 不转缺省，空数组不转未提供；原有 A10、U0、宿主准入和受控错误不变。
- `MethodSpec.confirmation=none` 只表示不要求 daemon 预览确认组，不能推导跳过用户弹窗；`retry=never` 禁止客户端据此自动重试，不因存在幂等键改成可重发。未知结果只在原目标按原键只读查证，查到或查不到都不得据此自动重发。
- 取消必须零写入；确认后对每个仍有效的确认目标至多提交一次，多选按原顺序逐项重核，失败或失效即停。群成员流程保留当前组织、群、按顺序选中的成员和 `joinedAtMs`，真正提交前重读最新成员资格并核当前目标与授权。退群重入、目标或权限变化使旧确认失效，不能作用于同 `memberId` 的新加入代次。
- 试点复验覆盖 G20/G21、F24.03/F24.04 和 F28.03 中原有的取消、目标、内容版本、权限、只读核实和零重发断言；这里只引用复验锚点，不改这些产品的既定行为。

#### 同批兼容回放与签收

1. 第三阶段先公布首批受影响页面、宿主端和业务 PR 清单，再逐组件替换。先合流 #3518/#3519/#3556 各自归属的关联契约和重生成改动，确认输入、声明、生成物同版；本 P0 不修改这些实施片，也不接 CI。
2. 对同一份脱敏回包、受控错误和乱序事件分别回放旧、新映射。比较交互、权限、目标、写入次数与重试、序列化字段有无，至少含缺失、`null`、`false`、`[]`、旧端缺新可选键和新增未知键。回放只俘获写入意图并比对参数、原键和逐目标次数，回放本身不产生业务写；实际业务对每个仍有效目标至多执行一次。
3. 模块负责人按页、端和业务 PR 复验。产品有意差异按 #3139 §4/§8 与 #3114 另行确认，不能藏在“类型等价”中；验证不全、找不到对照或无法俘获写入均记受阻，不记通过。
4. #3189 汇总控制与产品 SHA、同批包和摘要、端、设备、步骤、失败或受阻及重验。换提交或换包重新验收；缺逐项新旧对照的全局替换推迟到 0.5.7 签收之后。静态检查、样例回放和模块复验分别记录，均不冒充产品实装验收。

### 告警模式与后续审批

拟用 `node scripts/ci/check_gui_data_shapes.mjs --mode warn --base-ref <事件完整 SHA>`，默认 `warn`。PR 取事件 `base.sha`，push 取 `before`。核对完整 40 位且对象可读，浅检出缺对象显式报错。不得以 HEAD、空账本或候选自报基线代替。

- `CLEAN` 为选中且完整无发现，`FINDINGS` 为完整有发现，`INCOMPLETE` 为缺 base、缺输入、解析或子检查失败、启动异常、超时等，保留已知发现。`NOT_SELECTED` 为未选中。后两者都不能记成功或零存量。`--mode warn` 入口自身使用有界外层，捕获本检查器子进程的启动失败、崩溃、超时或缺少完成标记，输出 `INCOMPLETE` 和可见 `::warning` 后 **exit 0**。无命中也输出完成标记。
- 按规则、路径、符号排序。转义 `::warning` 注解，最多展示前 20 条，给出行列、来源、原因、改法与原检查归属。汇总规则版本、扫描文件、无法解析数、总量、增减与耗时，无法比较时标未知。完整 JSON 只进 CI 临时目录，不含业务值、响应或凭据。检查器无仓库写权限，不依赖生产服务。
- **W 单独提审**。仅工作流负责人显式批准后才可接入。先确认 [gate.yml](../../.github/workflows/gate.yml) 中 `gui-unit` 的 30 分钟余量。若足以容纳检查及超时后的诊断收尾，在锁定依赖安装后按 `steps.scope.outputs.selected == 'true'` 单列 step，直接复用上述 `--mode warn` 有界外层。遵守 [gate 策略断言](../../tests/tooling/ci/gate/test_github_gate_policy.py#L535-L540)和 [工作流 scope 检查](../../scripts/ci/gate_workflow_scope.py)，job 与 step 均禁用 `continue-on-error`。W 同步核对 [步骤清单](../../tests/tooling/ci/gate/test_github_gate_policy.py#L74-L116)与 [scope 正反自测](../../tests/tooling/ci/gate/gui_unit/test_scope.py)。接入 `gui-unit` 时同步更新相应自测，核对 [scope](../../scripts/ci/gui_unit_scope.py) 对仅改 `scripts/verify/` 生成器的选择，保留禁用断言与原有完成证明。余量不足时用独立非必需 workflow，保持 `gate` 的 job 集合和汇总依赖不变。不得串入 build 或旧门。

每个子规则独立观察至少 14 天且至少 30 个选中有效 PR，完整扫描率至少 99%，末 10 次无工具失败。抽审全部新增及每规则至少 30 条存量（不足全审），确定性判定误报率不超过 2%，有效反例零漏检，记录耗时余量。达标只取得提审资格，不自动升级。

| 阶段 | 人工决定与执行条件 |
| --- | --- |
| 基线棘轮 | 逐组件迁移收敛后，人工核对清单，由负责人批准收紧，工作流负责人单独批准阻断范围。用同版规则分别扫事件 base 和 head，以 base 实际发现作上限。键由规则及版本、规范相对路径、稳定所属符号、原 DTO 或方法及契约位置构成，按键计次，行号只定位。新增键或同键次数增加退出 1，删除自动收缩。禁止总量抵消、用账本替代 base 实扫或自动接受。移动须核等价。获批阻断的规则遇到缺基线或任一侧扫描失败，报 `INCOMPLETE` 和阻断性工具失败，退出 2 |
| 硬门前清零证据 | 从逐组件迁移起按 feature 分批只减，先 D1、确证 D2、D4 漂移及登记项，再处理另立规则的 D3。核对可用性、错误和交互回归。拟阻断项实扫全零，连续 10 次选中全扫并至少 7 天无回归、无未解释跳过。须以实际发现验证清零 |
| 正式硬门 | 正反控制与回滚演练通过，负责人及工作流负责人分别显式批准具体范围才启用 strict。全树无存量额度，合规退出 0，违规退出 1，工具或覆盖失败退出 2。持续监测误报、漏检和耗时。扩大范围重新观察，异常只回退新增子规则至 warn，旧门照常 |

棘轮验收连续两次变更 `1 → 0 → 1`。第一次同键从 1 降到 0，允许合入。第二次以第一次合入结果为事件 base，同键从 0 回到 1，必须拒绝。首版清单或上一轮报告即使仍记 1，也不得恢复额度。

## 施工边界与交付

P0 只落设计与决策。P1/P2 是获准的独立提醒工具范围，本地开发与验收可和生成底座并行，CI 按三步策略启用。各片保留独立提交，不占 U1 演示预算，不触碰 U2 A/B 的文件与验收。U0 的 T0 条件不变，统一设计及索引须独立评审并合入 `dev`，PAC 时钟修复另行复审获准且有主干恢复证据，协调者明确恢复准入并重核签名基线。保留 #3537 独立修复与 #3475 现状。任何一线的授权均不自动扩展到另一线、合入、产品切换或发布。

| 分片 | 独占文件与接口 | 验收 |
| --- | --- | --- |
| P1 | 单写 `scripts/ci/check_gui_data_shapes.mjs`、同名 `.selftest.mjs`、`scripts/ci/gui_data_shapes/core/` 和 `rules/d1*`、`rules/d2*`（后两者在 `gui_data_shapes/` 下）。负责 CLI、调度、Program、来源追踪、D1/D2、退出码和集成 | 别名、barrel、namespace、泛型 state、本地同名、Params、包装与原方法、两种 fetch、空授权与缺授权默认真、受限恢复读的命中与反例、缺 base、启动失败、崩溃及超时 |
| P2 | 只写 `scripts/ci/gui_data_shapes/` 下 `rules/d3*`、`rules/d4*`、`drift/`、`report/` 与相邻自测样本。消费 P1 接口，不改入口、现有生成器或产物 | 同形异义、可选与 null、丢组件、仅改源、陈旧输出、注解转义与截断、只有行号变化、删一增一和同键增长 |

各规则导出 `async scan(context)`，共用只读上下文 `root, baseRef, program, checker, files, symbols, contract`。返回 `findings, gaps, stats`，每条发现含 `rule, version, path, line, column, owner, subject, evidence, fix`。`path` 为仓库相对路径，行列从 1 起，`subject` 标识原符号或方法与业务路径，证据只含来源标识和类别。P1 归并状态和计次，P2 的 `render(report)` 返回注解、摘要与 JSON 文本，由入口输出。先用固定样本对接，未装入的必需规则报 `INCOMPLETE`。反例断言规则、位置和数量，正例断言零命中，另验扫描范围、完成标记、提醒退出码和将来的严格退出码。P1/P2 均不改 workflow、scope、产品和旧门。

后续另行授权。U2 接口稳定后 P3 单写后端投影、命名与兼容向量，P4 接生成器、端口、mock 和复现清单，P5 试点校验与性能。P3/P4 交付可用的生成底座后，经 W 审批启用 P1/P2 告警。P6 依告警清单按 feature 迁移，P7 在迁移收敛后依证据另行提审。共享向量要双向验证增字段、缺可选项、坏类型、确认组停用、旧手机未协商、受限空写、失权停流、切代迟到和未知写零重发。权限扩大、摘要意外变化、混版误伤或错误回落即停迁移，保留原入口与校验。

**U8 另单退役**。保留 A10 的选点、升级、三平台安装版 IPC、多窗、原生远程和混版验收。受邀 HTTPS 配对远程入口也须验收且实际可用。清点路由、监听、进程和依赖归零，提醒保存草稿，旧草稿与偏好不迁移。保留静态 API 文档、系统浏览器账号授权和独立 OrgFS 文件网页。演练停用与整包回滚，旧包拒绝受限凭据，原生绑定有效，未知写不重放。独立评审、适用 CI 和切换授权齐备后再同批切换三桌面。静态扫描不能代替这些证据。

### 附录 · 脱敏 PR 建议稿

建议标题 `docs(gui): 明确页面 DTO 所有权与数据结构检查的启用条件`。按 [PR 模板](../../.github/PULL_REQUEST_TEMPLATE.md) 保留全部节与清单，提交时补真实身份、同一 design 子议题编号及实测结果。若本次完成该子议题，将 `Part-of` 换为 `Closes`。P1/P2 引用同一 impl 子议题，分别报告样本与覆盖缺口，不宣称工作流已接入。

```text
Submitted-by: agent:<URI>

## Summary
定义静态页面契约快照的生成输入边界、三步推进顺序和 D1–D4 提醒规则。仅更新设计与决策索引。

## Evidence
填写实际基线与文档静态检查、锚点保序和链接核对结果。产品测试、跨端兼容与工作流运行均未验证。

## Architecture
- 模块与公共面：记录 daemon、适配器和展示层分工，无代码变化。
- 边界账本：不变，A10 继续只减不增。
- 生成物：无。
- 契约影响：未改发布字段、握手或运行时权限。
- actor turn 等待：无。

## Checklist
保留原模板清单，按实际证据逐项填写。

Skill-Impact: not-needed: 仅设计文档，无命令或技能变化。
Changelog: not-needed: 无用户可见行为变化。
Issue: #<design 子议题编号>
Part-of: #<同一编号>
```

后续 PR 可沿用模板，分别替换标题、摘要与证据。公开稿只列仓库路径、合成样例和汇总数字。

- P1 `ci(gui): 为组件数据来源和请求边界增加独立提醒`。说明 D1/D2 哪些能确定来源，哪些仅需复核。附锁定依赖扫描范围、正反样例和故障仍退出 0 的结果。
- P2 `ci(gui): 提醒重复数据类型、契约命名和生成物漂移`。分报 D3 同形候选、D4 已登记位置及逐段复现状态。附仅改输入、删除输出和不完整扫描样例，说明哪些产物尚未交付。
