# 手机配对：服务蓝图
当前状态：部分实现（#3277；未实现：安装指引和命令行拒绝）

> 2026-12-29 更新　下文保留 12 月 21 日的核对记录。MP-5、MP-6 和对应缺口 MP-G2、MP-G4、MP-Q3 的最新进展见[明确拒绝和重试](../../iphone-pairing-reconnect-2026-12-29.md)。电脑端已支持本机配对提醒和明确拒绝。查看或暂缓都不会允许配对。只在新版电脑界面与支持轮次的后台共同使用时，才能隔离同一手机的多轮决定。原 CLI 和旧客户端仍按当前申请的手机确认。

> **状态**　草稿，待负责人与瑞华核对（#1568），编号前缀 MP，与[产品旅程](journey.md)逐步对应。已定行为是临时参考（[d-mobile-pairing-journey](../../../reference/decisions.md#d-mobile-pairing-journey)），#1478 正按它实现，首批已由 #1499 合入；#1345、#1437 完成后修订。MP-Q1、MP-Q2、MP-Q4 由负责人 2026-12-21 定下（#1636），见已定事项 5 至 8。本文按 2026-12-21 的 `origin/dev`（`711da4aa47`）核对，不改变已上线行为，实现另开 `impl` 议题。

## 已定事项

1. 配对由电脑端「左下角设备图标 → 连接手机 → 配对手机」发起，显示配对二维码和倒计时，今天同时显示 8 位短码（去留见 MP-G18）；二维码里同时装着引介码和配对码（#1476，[d-mobile-pairing-journey](../../../reference/decisions.md#d-mobile-pairing-journey)）。
2. 手机扫码后由电脑端按手机名称允许，用户不接触 `clientPublic`。
3. 不改变配对码、短码、5 分钟有效期（`PAIRING_TTL_MS = 300_000`）与最多 5 次尝试（`MAX_PAIR_ATTEMPTS = 5`），两者都在 `src/mobe/core/edge/api/request_catalog/mobile/codec.py`。粘贴 JSON 保留为手机上的「手动配对」。
4. 手机离不开电脑，所有读写都经已配对电脑上的 daemon（[d-phone-needs-computer](../../../reference/decisions.md#d-phone-needs-computer)）。
5. **允许只在电脑上做，不在手机上做**（[d-pairing-allow-on-computer](../../../reference/decisions.md#d-pairing-allow-on-computer)，负责人 2026-12-21 裁定，#1636）：用户本人或电脑上的 Agent 都可以允许。本机 Agent 以用户身份行事，不需要委托（[d-agent-acts-as-user](../../../reference/decisions.md#d-agent-acts-as-user)，#1581）。mobe 先在对话里说明是哪台手机并问用户，用户同意后才执行 `mobe mobile confirm <id>`。用户用已配对的手机回答 mobe 也算同意，执行允许的仍是电脑上的 mobe（MP-Q5，已定 2026-12-21）。手机通道等远程来源直接请求允许时，由 daemon 按来源拒绝，返回 `LOCAL_OPERATOR_REQUIRED`，待 #1637 实现。
6. 主路径是「告诉 mobe」（[d-mobe-first](../../../reference/decisions.md#d-mobe-first)）；扫码、允许、拒绝、手机连新电脑以 GUI 为先，允许也可以告诉 mobe，理由写在产品旅程各步。
7. **二维码与备用路径**（MP-Q1、MP-Q2，已定 2026-12-21，[d-pairing-qr-link](../../../reference/decisions.md#d-pairing-qr-link)）：二维码现在装 `mobe://pair?…`；目标是 `https://` 页面，配对数据放在 `#` 片段，已装 App 时由通用链接打开，未装时显示安装说明。扫码失败时，电脑端「复制配对链接」，经隔空投送或聊天发到手机、在手机上打开。手输短码不再是面向用户的备用路径。
8. **Android 下载地址**（MP-Q4，已定 2026-12-21，[d-android-download-url](../../../reference/decisions.md#d-android-download-url)）：Android APK 有一个固定下载地址，具体地址随实现确定。

## 用词

产品旅程不出现系统用语。GUI、手机 App 和 CLI 帮助文本按下表写（沿用旧稿「用词」一节）；`clientPublic`、`nodekey`、`targetHost`、`bindingId` 不出现在界面上，排错时放在「详细信息」里。

| 产品旅程 | GUI、手机与 CLI 帮助 | 代码与契约 |
| --- | --- | --- |
| 连接手机 | 左下角设备图标 → 连接手机 | `DevicePageView.tsx`、`MobilePairingDialog.tsx` |
| 配对二维码 | 配对二维码 | `pairingLink`（`mobe://pair?v=1&…`） |
| 8 位短码（不再是备用路径，MP-G18） | 配对短码 | `shortCode`（`^[1-9][0-9]{7}$`） |
| 配对链接 | 复制配对链接（未实现，MP-G17） | `pairingLink`，与二维码相同 |
| 电脑的连接信息 | 引介码（只在「手动配对」和 `--json` 中出现） | `introCode` |
| 一次性配对码 | 配对码（同上） | `pairingCode` |
| 手机的名称 | 本机设备名称 | `installationName` |
| 正在等待的手机 | 等待允许的手机，短编号 | `pending`、`requestId`（8 位十六进制） |
| 允许 / 拒绝 | 允许 / 拒绝 | `mobile.pair.confirm` / 无（MP-G2） |
| 已配对的手机 | 已配对的手机 | `bindings[]`，`status` 为 `ACTIVE` |
| 撤销 | 撤销 | `mobile.pair.revoke`，`status` 为 `REVOKED` |

### 配对里的三样东西

| 名称 | 内容 | 作用 | 有效期 |
| --- | --- | --- | --- |
| 引介码 | 电脑的 Tailcat 地址、转发公钥、端口和 `targetHost` | 让手机找到并认出这台电脑。不是秘密，但必须完整 | 端口和转发密钥不变就一直有效 |
| 配对码 | 一次性高熵秘密和过期时间 | 证明手机拿到的是电脑刚刚发出的邀请 | 5 分钟，最多尝试 5 次 |
| 配对短码 | 8 位数字，替代配对码中的秘密，便于手输 | 同上 | 与配对码相同 |

只有短码不够：手机还需要引介码才知道去哪台电脑。配对链接同时带着引介码和配对码的秘密，所以备用路径用它，不用短码（MP-Q1，已定）。二维码（`pairingLink`）装的是引介码和配对码的秘密，不装短码（#1499）。

## 初态

| 编号 | 初态 |
| --- | --- |
| S0（旧 P0） | 电脑已登录、daemon 运行，手机还没装 App |
| S1（旧 P1） | 手机已装 App，从未配对过 |
| S2（旧 P2） | 手机已与这台电脑配对 |
| S3（旧 P3） | 手机已与另一台电脑配对，要再加这台 |

## mobe 的执行方式

「告诉 mobe」的步骤里，mobe 按公开 skill [`skills/mobe/references/setup.md`](../../../../skills/mobe/references/setup.md)「Pair a phone」调用 `mobe mobile` 命令，命令再调用 `mobile.pair.*`。这四个方法在 #1499 后对本机 GUI 开放（`audience` 为 `local-operator`、`internal`，`httpExposed: true`，身份绑定 `none`），仍不在手机白名单上（`tests/daemon/mobile/test_methods.py::test_mobile_pair_methods_stay_off_the_phone_whitelists`）。四个方法的 `confirmation` 都是 `none`：daemon 不区分本机的用户和 mobe（[d-agent-acts-as-user](../../../reference/decisions.md#d-agent-acts-as-user)，#1581），「先在对话里问」是 skill 的行为约定；远程来源按来源拒绝，待 #1637 实现（MP-G12）。

手机一侧的配对请求和状态轮询不是 daemon request 方法：手机经手机入口发送配对帧，由 `src/mobe/core/edge/api/request_catalog/mobile/admission.py` 交给 `MobileAccessStore.handle_pair_request` / `handle_pair_status`（`state.py`），`openapi.json` 里没有对应的 `operationId`。尝试次数用完时这条路径返回 `RATE_LIMITED`。

## 逐步对照

旧编号写在每节标题后，便于对照。

### MP-1 得知并安装手机 App（旧 H1）
- mobe：skill `setup.md`「Pair a phone」第一段（iPhone 用 TestFlight，Android 用发布的 APK）；没有命令，mobe 用文字说明
- 确认：无
- daemon：无，本机说明
- 错误：TestFlight 需要邀请时说明找管理员，不给无效链接
- GUI：「左下角设备图标 → 连接手机」窗口里**没有**安装说明（`gui/src` 中没有 TestFlight 或 APK 字样，MP-G4）
- CLI：`mobe mobile status` 在没有已配对手机时**不**提示安装方式（`commands.py::_render_status`，MP-G15）
- 手机：安装后首页是「扫码配对」（`mobile-shell.tsx`「配对并连接目标电脑」一节）
- 缺口：MP-G4、MP-G9、MP-G15、MP-G16（扫码打开安装说明页）、MP-G19（Android 固定下载地址）

### MP-2 开始配对（旧 H2）
- mobe：skill `setup.md`「Pair a phone」，命令 `mobe mobile pair`；但人类可读输出把二维码画在 mobe 自己的终端里，用户在对话中看不到，`--json` 又会把一次性配对码带进对话。mobe 应让 GUI 打开「连接手机」并生成二维码，这一能力缺失（MP-G10，同 AC-G14）
- 确认：无。在电脑上允许之前没有手机能读写；但会启用手机入口端口（`mobile.pair.create` 的 `port`，默认 7449）
- daemon：`mobile.pair.create`（返回 `targetHost`、`expiresAtMs`、`generation`、`pairingCode`、`shortCode`、`introCode`、`pairingLink`）
- 错误：`FORWARDING_UNAVAILABLE`（转发边车未就绪）、`SIDECAR_EXPOSE_UNSUPPORTED`（边车版本过旧）、`TARGET_UNRESOLVED`（未登录或没有可信 owner）、`DAEMON_RESTORING`、`INVALID_ARGUMENT`、`DAEMON_ERROR`；GUI 已把前两个与 `DAEMON_RESTORING`、`TARGET_UNRESOLVED` 写成中文（`use-mobile-pairing-controller.ts`）
- GUI：「左下角设备图标 → 连接手机」→「配对手机」，显示二维码、两组四位的短码和倒计时，过期后二维码变灰并给「重新生成」（`MobilePairingDialog.tsx`）
- CLI：`mobe mobile pair [--port <端口>] [--json]`：先打印短码与过期时间，再用半块字符画二维码；引介码与配对码 JSON 只在 `--json` 中
- 手机：不适用
- 缺口：MP-G10、MP-G11（二维码只在发起的那一端可见；再次 `create` 会作废上一个码）

### MP-3 用手机扫码（旧 H3）
- mobe：不适用（GUI 为先）
- 确认：手机系统的相机权限
- daemon：无 request 方法；手机经配对帧发起请求（`admission.py`、`state.py::handle_pair_request`）
- 错误：二维码不是 mobe 配对码、码已过期由手机本地判断（`gui/src/app/backend/mobile-pairing.tsx`）；码过期或无效时配对帧返回的错误码 UNKNOWN（未逐一核对 `state.py` 的分支与手机文案的对应）
- GUI：电脑窗口保持显示，每 2 秒读一次 `mobile.pair.status`
- CLI：不适用
- 手机：「扫码配对」全屏打开 WebView 相机，用 jsQR 解码整幅画面（#1499 不用 Tauri 扫码插件，理由见该 PR）；「从相册选择」用系统图片选择，在本机用同一个解码器识别（#2136），不需要新权限；iOS `NSCameraUsageDescription`、Android `CAMERA` 权限；设备名称默认按 user agent 取「iPhone」「iPad」「Android 手机」，不是具体型号
- 缺口：MP-G5（默认名称不含型号）、MP-G16

### MP-4 不能扫码时用配对链接（旧 H3b）
- mobe：不适用（GUI 为先）
- 确认：无
- daemon：同 MP-3
- 错误：链接过期时由手机本地判断，与扫码相同；每次配对帧计一次尝试，秘密不符返回 `CALLER_NOT_AUTHORIZED`（`pairing-secret`），已满 5 次后再试返回 `RATE_LIMITED` 并作废等待项（`state.py::handle_pair_request`）；手机是否显示剩余次数 UNKNOWN
- GUI：目标是「手机无法扫码？」里的「复制配对链接」；今天展开的是引介码文本框（`MobilePairingDialog.tsx`），没有这个按钮（MP-G17）
- CLI：`mobe mobile pair --json` 输出 `pairingLink`；人类可读输出只画二维码、不打印链接（MP-G17）
- 手机：目标是点开链接即打开 App 并发起配对。今天两个手机 App 都没有登记 `mobe://` 链接，点开没有反应；只有「手动配对（粘贴引介码，输入配对短码）」（MP-G17）。粘贴 JSON 的「手动配对」保留为高级选项
- 缺口：MP-G16、MP-G17、MP-G18

### MP-5 在电脑上允许（旧 H4）
- mobe：skill `setup.md`「Pair a phone」：先用 `mobe mobile confirm --json`（只读）列出等待的手机名称、过期时间和短编号，在对话里告诉用户并询问，用户核对同意后执行 `mobe mobile confirm <id> --json`。skill 今天已写「用户核对后才运行」，与已定事项 5 一致
- 确认：GUI 中是电脑「连接手机」窗口里的「允许手机连接？」提示（名称、剩余时间、「允许」「稍后决定」），只出现在电脑上；经 mobe 时在对话里先问。用户在电脑上回答，或用已配对的手机回答，都算同意（MP-Q5，已定 2026-12-21）
- daemon：`mobile.pair.status`（`pending` 带 `installationName`、`clientPublic`、`requestId`），`mobile.pair.confirm`（`clientPublic` 或 `requestId` 二选一）
- 错误：`PREVIEW_EXPIRED`（没有等待或已过期）、`TARGET_NOT_FOUND`（还没有手机或编号不匹配）、`AMBIGUOUS_TARGET`（短编号匹配多台，`request-id-ambiguous`）、`INVALID_ARGUMENT`、`TARGET_UNRESOLVED`、`DAEMON_RESTORING`、`DAEMON_ERROR`；结果不明时 GUI 报告为不明并重新读取，不重发
- GUI：`MobilePairingDialog.tsx` 的「允许手机连接？」，用 `pending.clientPublic` 调 `confirm`；提示只在窗口打开时出现，没有通知中心提醒（MP-G4、MP-Q3）
- CLI：`mobe mobile confirm` 列出等待项；`mobe mobile confirm <id>` 允许，没有 y/N 提问也没有 `--yes`，由用户或电脑上的 Agent 运行
- 手机：显示「等待目标电脑确认」和设备名称；不能在手机上允许（方法不在手机白名单；按来源拒绝并返回 `LOCAL_OPERATOR_REQUIRED` 待 #1637 实现）
- 缺口：MP-G4、MP-G12、MP-Q3

### MP-6 拒绝不认识的手机（旧 H4b）
- mobe：没有拒绝命令（MP-G2、MP-G6）；用户说不是自己的手机时，mobe 不执行 `confirm`，请用户在电脑上处理
- 确认：无（拒绝只会减少访问）
- daemon：无，拒绝或作废等待请求的方法缺失（MP-G2）
- 错误：不适用
- GUI：只有「稍后决定」，只隐藏这台手机的提示，请求等到过期（`use-mobile-pairing-controller.ts` 文件头）
- CLI：无 `mobe mobile reject`（`mobe mobile --help` 只列 `pair`、`status`、`confirm`、`revoke`）
- 手机：「电脑拒绝了配对」提示 UNKNOWN（daemon 没有拒绝状态可报）
- 缺口：MP-G2、MP-G4、MP-G6

### MP-7 两端都连上（旧 H5）
- mobe：不适用（GUI 为先）
- 确认：无
- daemon：`mobile.pair.status`（`pending.status` 变为 `CONFIRMED`，`bindings[]` 出现新的 `ACTIVE` 项）；手机经 `handle_pair_status` 取回结果
- 错误：手机连不上时手机端重试，不要求重新配对；版本不兼容由手机端提示「请升级手机应用」或「请升级目标电脑上的 mobe 服务端」（`mobile-shell.tsx`）
- GUI：「已允许『…』，等待手机完成连接…」，随后出现在「已配对的手机」
- CLI：`mobe mobile status`
- 手机：进入对话列表；「已配对，但暂时连不上这台电脑」的确切文案 UNKNOWN
- 缺口：无

### MP-8 查看已配对的手机（旧 H6 前半）
- mobe：skill `setup.md`「Pair a phone」，命令 `mobe mobile status --json`
- 确认：无
- daemon：`mobile.pair.status`
- 错误：`DAEMON_RESTORING`、`TARGET_UNRESOLVED`、`DAEMON_ERROR`；恢复中不显示成没有手机
- GUI：「连接手机」窗口的「已配对的手机」（名称、配对时间、撤销）
- CLI：`mobe mobile status`；人类可读输出逐行打印 `targetHost`、`generation`、`clientPublic`、`bindingId`（`commands.py::_render_status`），与「用词」相反（MP-G14）
- 手机：手机上的「已配对的目标电脑」列出电脑，不列其他手机
- 缺口：MP-G14

### MP-9 撤销一台手机（旧 H6 后半）
- mobe：skill `setup.md`「Pair a phone」，命令 `mobe mobile revoke --binding-id <编号> --json`；mobe 先用 `status` 按名称找到编号，名称对应多台时先问用户（CLI 不能按名称选，MP-G7）
- 确认：是。说明撤销哪台、立即失去访问、要重新配对、其他手机不受影响。mobe 在对话里先问，用户同意后执行
- daemon：`mobile.pair.revoke`（`bindingId` 或 `clientPublic`）
- 错误：`TARGET_NOT_FOUND`、`INVALID_ARGUMENT`、`TARGET_UNRESOLVED`、`DAEMON_RESTORING`、`DAEMON_ERROR`；结果不明时先读 `status`，不重发
- GUI：「已配对的手机」→「撤销」→「撤销手机」确认框（「取消」「撤销」）
- CLI：`mobe mobile revoke --binding-id <编号> | --client-public <公钥> [--json]`，执行前不提问、没有 `--yes`（MP-G13）；经 mobe 时由 mobe 在对话里先问
- 手机：被撤销后退回未配对页并可重新配对（`mobile-shell.tsx` 按 `revoked` 退役连接）；「这台电脑已撤销本机的访问」的确切文案 UNKNOWN。最后一台撤销后关闭手机入口端口（`state.py::_sync_exposed_port`，是否已实测 UNKNOWN）
- 缺口：MP-G7、MP-G13、MP-G14

### MP-10 手机再连一台电脑（旧 H7）
- mobe：不适用（GUI 为先，在新电脑上开始配对时同 MP-2）
- 确认：同 MP-5，在新电脑上允许
- daemon：新电脑上的 `mobile.pair.*`；两台电脑的准入名单互不相干
- 错误：引介码与电脑不匹配（电脑重装或转发密钥已换）时手机提示重新扫码；`status` 的 `targetHost` 与手机记录不同
- GUI：同 MP-2 至 MP-7
- CLI：同 MP-2
- 手机：手机壳保存多台电脑并可切换（`mobile-shell.tsx` 的 `hosts`、「已配对的目标电脑」）；「添加电脑」入口的确切文案 UNKNOWN
- 缺口：无

## 缺口

旧稿的缺口全部保留，旧编号写在括号里；状态按 `711da4aa47` 核对。

| 编号 | 层 | 缺口 | 状态 |
| --- | --- | --- | --- |
| MP-G1（旧 D1） | daemon、契约 | `mobile.pair.*` 只对 CLI 开放 | 已关闭：#1499 开放给本机 GUI，仍不在手机白名单 |
| MP-G2（旧 D2） | daemon、契约 | 没有拒绝或作废等待请求的方法 | 未实现 |
| MP-G3（旧 D3） | 契约 | 定义配对二维码内容 | 已关闭：现在用 `mobe://pair?v=1&…`（#1499）；目标形式已定（MP-Q2），实现见 MP-G16 |
| MP-G4（旧 G1） | 电脑端 GUI | 「连接手机」：安装指引、配对面板、确认框、设备列表与撤销 | 部分实现（#1499）：配对面板、允许提示、列表与撤销已有；安装指引、「拒绝」、窗口外的提醒（通知中心）未实现 |
| MP-G5（旧 M1） | 手机壳 | 扫码、相机权限、默认名称取型号；首页以扫码为主，粘贴 JSON 降为高级选项 | 大部分实现（#1499）；默认名称只分 iPhone、iPad、Android，不含型号 |
| MP-G6（旧 C1） | CLI | `confirm` 参数可选、按等待项确认；新增 `mobe mobile reject` | `confirm` 已实现（#1499）；`reject` 未实现，依赖 MP-G2 |
| MP-G7（旧 C2） | CLI | `revoke` 可按名称或序号选择 | 未实现 |
| MP-G8（旧 C3） | CLI | `pair` 短码与过期时间在前，终端画二维码，JSON 只在 `--json` | 已实现（#1499） |
| MP-G9（旧 U1） | 用户文档 | 安装页：TestFlight 邀请、APK 下载与「允许安装未知来源」 | 未实现（`docs/guides/ios-testflight.md` 面向发布者，不是用户安装页）；Android 部分用固定下载地址（MP-G19） |
| MP-G10 | mobe、GUI | mobe 不能让 GUI 打开「连接手机」并生成二维码；在终端运行 `pair` 时用户看不到二维码，`--json` 会把一次性配对码带进对话 | 新增，与 AC-G14 同一能力 |
| MP-G11 | daemon、GUI | 二维码只在发起的那一端可见：`mobile.pair.status` 不返回 `pairingLink` 或 `shortCode`，GUI 的会话只存在于窗口自身；`create` 会作废上一个等待项（`state.py::create` 先 `_tombstone`），两端先后发起会互相作废 | 新增 |
| MP-G12 | daemon | 手机通道等远程来源请求「允许」时，应按来源拒绝并返回 `LOCAL_OPERATOR_REQUIRED`；今天靠手机方法白名单挡住 | 待 #1637 实现。原缺口「skill 允许 mobe 执行 `confirm`」已不成立：先问再允许符合[d-pairing-allow-on-computer](../../../reference/decisions.md#d-pairing-allow-on-computer) |
| MP-G13 | CLI | `mobe mobile revoke` 执行前不提问、没有 `--yes`，与 `mobe logout`、`mobe agent destroy` 等命令的做法不一致。这只是 CLI 一致性问题：经 mobe 撤销时，mobe 已在对话里先问（MP-9） | 新增 |
| MP-G14 | CLI | `status`、`confirm <id>`、`revoke` 的人类可读输出打印 `targetHost`、`clientPublic`、`bindingId`，与「用词」不符 | 新增 |
| MP-G15 | CLI | 没有已配对手机时 `mobe mobile status` 不提示安装方式（旧 H1 的 CLI 一行） | 新增（旧稿写在步骤里，未进缺口表） |
| MP-G16 | daemon、契约、手机壳、网页 | 二维码仍是 `mobe://pair?…`；没有 `https://` 配对页面，手机没有登记通用链接，未装 App 时系统相机扫码没有反应 | 新增，按 MP-Q2（已定 2026-12-21）实现；配对数据只放在 `#` 片段 |
| MP-G17 | 电脑端 GUI、CLI、手机壳 | 没有「复制配对链接」；两个手机 App 没有登记 `mobe://` 链接（iOS 打包脚本没有 URL 类型，Android 清单只有启动入口），点开链接不会打开 App | 新增，按 MP-Q1（已定 2026-12-21）实现 |
| MP-G18 | 电脑端 GUI、CLI、手机壳、契约 | 8 位短码不再是备用路径，但仍显示在二维码旁和终端里，手机「手动配对」仍可输入 | 新增。移除或降级短码显示，待设计 |
| MP-G19 | 发布、用户文档 | 没有固定的 Android 下载地址；候选 APK 在 GitHub Releases 的预发布中 | 新增，按 MP-Q4（已定 2026-12-21）实现，与 MP-G9 一起做 |

## 待决定

| 编号 | 问题 | 候选 | 现状 |
| --- | --- | --- | --- |
| MP-Q3（旧 P3） | 允许提示的位置 | 只在「连接手机」窗口里，还是在任何页面都提醒（窗口关掉后才收到请求时） | 今天只在窗口里 |

已定（负责人 2026-12-21，#1636）：

| 编号 | 问题 | 裁定 |
| --- | --- | --- |
| MP-Q1（旧 P1，即 MP-P1） | 不能扫码时怎样配对 | 电脑端「复制配对链接」，经隔空投送或聊天发到手机、在手机上打开；不再手输短码（MP-4，[d-pairing-qr-link](../../../reference/decisions.md#d-pairing-qr-link)） |
| MP-Q2（旧 P2） | 二维码内容 | 现在用 (a) `mobe://pair?…`；目标是 (b) `https://` 页面，配对数据放在 `#` 片段，已装 App 时由通用链接打开，未装时显示安装说明（[d-pairing-qr-link](../../../reference/decisions.md#d-pairing-qr-link)） |
| MP-Q4（旧 P4） | Android 分发 | 给用户一个固定下载地址，具体地址随实现确定（[d-android-download-url](../../../reference/decisions.md#d-android-download-url)；签名见 [d-android-persistent-key](../../../reference/decisions.md#d-android-persistent-key)） |
| MP-Q5 | 用已配对的手机回答 mobe「允许」算不算同意 | 算；随后由电脑上的 mobe 执行允许，手机自己不能直接允许（[d-pairing-allow-on-computer](../../../reference/decisions.md#d-pairing-allow-on-computer)） |

## 验收记录

沿用 #1265：记录 internal 版本、电脑和手机的系统、初态（S0–S3）。每一步分别记录 mobe、电脑端 GUI、手机端和 CLI 的实际操作与结果（通过 / 有条件通过 / 不通过 / 受阻 / 未测 / 不适用），并核对 GUI 与 CLI 落到同一个 `mobile.pair.*` 方法、得到同样的结果和错误码。iOS 与 Android 各测一次。产品旅程各步「恢复」里的情况逐条实测（码过期、尝试次数用完、拒绝、网络不通、引介码与电脑不匹配、已撤销、电脑未登录或恢复中、版本不兼容），不能用单元测试代替。MP-5 另记一条：让 mobe 处理等待的手机，核对它先在对话里说出名称并询问，用户同意后才执行允许；用户说不是时不执行；在电脑上回答和用已配对的手机回答各测一次。再从手机通道直接请求允许，核对被拒绝。
