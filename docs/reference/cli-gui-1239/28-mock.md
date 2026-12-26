# 28　页面显示成功，真实用户就能用吗

当前状态：未实现

状态行指持续核查方案。2026-12-21 上海时间，`dev@bca7413dac0cc13fffc8858ce09915ab7f3071bb`。另核对 `276af4724` 的占位声明和实际响应。两套网页都用 Chromium 操作仓库前端，后端显式区分。逐段记录见 [43 段操作](mock-vs-daemon.csv)，按 M 编号可与[方法总表](latest-methods.csv)互查。

**后续**　[第 29 篇](29-controls.md)补 57 个浏览器观察窗口，含 5 个定位超时和 3 个缺样例响应。另做真实组织和本机文件对照。

**最有用的反例是头像。** 选择一张临时图片后，页面请求了开始上传和写入分块。Contract Mock 都回了 200，页面仍提示上传结果未知，没有看到提交。在提供服务的真实 daemon 上另行直接调用这两个方法，均返回未找到方法。给一个按钮、一次 HTTP 请求或者一条 200 打勾，都会高估用户能完成的事情。

| 编号 | 触及范围 | 观察 | 建议 |
| --- | --- | --- | --- |
| T11 | 页面会发出请求的 8 个占位方法 | 模拟环境 7 个有 200，1 个缺样例。真实服务阶段直连全部 404 | 按后端和真实注册能力标注证据。样例只能支持界面验证 |
| U20 | 分享或撤销服务、切换提供者启用状态 | 模拟写请求 200，复查仍未确认。另一个连接动作提示已监听，未测真实端口 | 断言明确区分“已提交”“用户看到的结果”和“独立核对后的状态” |

## 哪些方法会把结果抬高

| 方法 | 模拟网页所见 | 核对真实 daemon |
| --- | --- | --- |
| M039 `agent.library.list`、M069 `autoupdate.history` | 打开对象面板、服务更新与迁移记录时有 200 | `METHOD_NOT_FOUND` |
| M072 `avatar.image.read`、M076 `avatar.list`、M231 `user.device.list` | 打开通讯录、切换设置或设备等过程中有 200，含自动读取 | 同上 |
| M074 `avatar.image.upload.begin`、M073 `avatar.image.upload.append` | K06 一次开始、两次写分块，均 200。没有观察到 M075 提交 | 同上 |
| M077 `avatar.set` | K05 选蓝色后点完成，409，`MOCK_EXAMPLE_MISSING` | 同上 |

真实列取 `serving` 和 `bound` 条件下的同源 HTTP 直连（404）与 IPC 结果。两版同分类。未登录条件另列，有先返回 `ACCOUNT_REQUIRED` 的情况。没有把直连写成完整的真实页面操作。其余 4 个占位 M075、M082、M093、M099 在本轮模拟取样窗口未见，不据此推断无入口。

**相反的情况也存在。** K21 `agent.cell.get` 在模拟环境缺例，R08 选择隔离测试 Agent 时实得 200。观察到 `MOCK_EXAMPLE_MISSING` 共 8 次，涉及 `avatar.set`、`adapter.identities.sync`、`management.adapter.remove.preview`、`agent.cell.get` 各一次，另有 `user.provider.tools.inspect` 四次。一次缺例只能说明该请求没有得到可用示例。

## 怎样看用户收到的反馈

- K01、K02。进入服务，选整个组织并确认共享，或在另一份初始状态撤销。`service.grant`、`service.revoke` 均为 200，页面重新加载，均显示「未能确认操作结果，请刷新核对」。未把两个独立样例串成一项真实授权的生命周期。
- K08。设备里的本机模型账号能发 `user.provider.setEnabled`，200 后再次请求列表和目录，页面提示刷新后仍为原状态。没有改真实账号。
- K03、K33。点击共享给我的服务的「连接」，`service.connect` 返回 200，页面显示本地端口已开始监听。此处只有模拟应答。在真实测试目录没有建立该授权，也没有用端口探测来证明连通。
- `gui/src/features/settings/impl/services/service-api.ts` 第 125–164 行对照授权标识、授权人、有效性、端口和刷新后的映射。因此接受一个响应、页面接受读回、真实网络已经可用，分别需要证据。

## 两批取样怎样复核

**K01–K33**　`gui/tests/support/contract-mock-gui.mjs` 的 `withContractMockView` 加 `gui/tests/acceptance/support/browser.mjs` 的浏览器，1440 × 940。每条另开上下文，拦下非同源请求，不伪造页面响应。用仓库契约样例，涉及 `org.list=multi-org-with-sub-org`、`adapter.list=one-online-adapter`、`user.provider.list=accepted`、`user.device.list=three-devices`、`agent.library.list=three-items` 等。按表中步序点击，K06 通过文件输入提供现场生成的 20 × 20 纯色 PNG。

每条丢弃首次页面加载取样，记录其后抵达的 `/daemon/request/` 请求与响应头，含后台刷新。K33 的两次观察合为一行。33 条共有 280 次、51 个不同方法。K17、K22、K26、K30 的控件等待超时，保留之前的请求，分别标注，不算通过。记录的观察窗有限，缺少后续请求不能证明永远不发。

**R01–R10**　另一工作树使用 `gui/tests/acceptance/support/` 中的 `startRealDaemon`、`startActualGui` 和 `ipcCall`。带合成测试身份、一个临时 Agent，1440 × 915，共 10 段连续观察，含主页首次加载，共 56 次、21 个不同方法。IPC 在前后各读一次，服务、发出与收到的授权、暴露端口、适配器数量均为零，Agent 均为一。本地提供者依赖刻意不可用，`user.provider.list` 的 IPC 错误为 `SERVICE_UNAVAILABLE`，网页中它和目录各两次 500，另有两次资料读取 403。不能从该环境推断正式账号故障。

**分母。** 两批重合 16 个名字。R 全部已在[第 23 篇](23-observations.md)历史 79 项中。K 有 24 项此前没见过网页请求，其中 8 个占位、16 个原来只有代码线索。加上它们可说明累计至少 103 个方法曾有网页流量，不能声称 103 个真实操作通过。历史 79 也有拒绝、自动请求和带替身场景。为使[规则试算](24-rules.md)可重算，历史列原样保留。最新表的 K、R 号单独补充前端证据。
