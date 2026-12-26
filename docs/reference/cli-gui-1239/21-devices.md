# 21　谁点了允许，连接何时才算完成

当前状态：未实现

状态行指持续核查方案。**测试结果**　电脑端能走完确认、暂缓、取消与撤销。允许之后还要等手机取走确认结果。退出本机登录同样能区分取消和确认。两组都有真实浏览器与 daemon，但手机端和登录服务用的是测试替身。没有用真人账号、真手机或外部转发。范围延续 [D09](13-devices.md) 和[首次复采](08-delta.md)。

## 一、手机请求，电脑暂缓、同意和撤销

`dev@ff835eb0de6a67d9601da5164e9340be4821ceaa`，macOS，Chromium 159 的 1440 像素宽窗口。构建 `npm --prefix gui run build`。用 `gui/tests/acceptance/support` 的私有 home、正式 GUI 启动器和 daemon，采用设置中的合成 owner，清掉测试启动器额外注入的 `MOBE_USER_ID`。全程关闭外网能力，网页只访问本次会话。用真实 IPC 调 `mobile.pair.status`，另外运行同一 home 的 `mobe mobile status --json`。日志不保留二维码、地址、公钥、会话值或人名。

| 人的操作 | 浏览器发出的请求与反馈 | 独立结果 |
| --- | --- | --- |
| 设备 → 这台设备的设置 → 连接手机 → 配对手机 | M137 `mobile.pair.create` 返回 200，M139 `mobile.pair.status` 更新 | 初始没有绑定。模拟客户端发起请求 |
| 点“稍后决定” | 仍看到正在请求连接，没发确认请求 | IPC 和 CLI 都是 `PENDING_CONFIRM`，绑定数 0 |
| 重新查看，点“允许” | M136 `mobile.pair.confirm` 带 `clientPublic`，200，看到“等待手机完成连接” | 立即查 IPC 为 `CONFIRMED`，仍有 0 个绑定 |
| 模拟手机再查一次结果 | M139 刷新，出现“撤销” | IPC 和 CLI 见一个 `ACTIVE`，模拟手机的临时会话能通过实际存储层鉴权 |
| 点撤销，在确认框里取消 | 没有 M138 | 仍为 `ACTIVE` |
| 再点撤销并确认 | M138 `mobile.pair.revoke` 带 `bindingId`，200。页面显示“另有 1 台已撤销” | 两个入口均为 `REVOKED`，同一测试会话在存储层得到 `binding-revoked` |
| 关掉 GUI 和测试进程，同一目录起未插入替身的 daemon | 未再使用原页面的缓存 | IPC 和 CLI 仍读到 `REVOKED` |

**怎么复核替身范围**　只在临时启动器中复用 `tests/daemon/mobile/support.py` 的测试向量，替换转发入口、目标和开关。保留 `MobileAccessStore` 的实际 `create`、`confirm`、`revoke`。在创建完成约 1.3 秒后从同一进程调用 `handle_pair_request`，在同意约 1.4 秒后调用 `handle_pair_status`。在内存中读取后者交付的测试会话，用 `authenticate_bearer` 在撤销前后各查一次，只保存状态和拒绝原因。时间间隔只为分开观察状态。没有模拟浏览器应答或写入一条伪造的“已绑定”记录。真实扫码、手机应用、网络转发、远端断流和其他设备的行为未测。无转发时原先的失败仍保留。

定位从 `gui/src/features/settings/impl/mobile-pairing/` 的 `MobilePairingDialog.tsx` 第 128–157 行及 `use-mobile-pairing-controller.ts` 第 121–132、178–202 行开始。daemon 端看 `src/mobe/core/edge/api/request_catalog/mobile/` 的 `methods.py` 第 188–243 行及 `state.py` 第 598–628 行。回查 C229–232。C231 的名字不能替代对确认者身份的检查。

## 二、同一窗口里登录、取消登录、退出本机

另建两个空目录。沿用 `gui/tests/acceptance/shell/login-transition.acceptance.mjs` 启动方式，在独立测试脚本中增加点击及读回。身份发行和设备注册沿用 `tests/integration/daemon_lifecycle/child_entry.py` 的受控环境。单独用 IPC 查运行阶段和 `onboarding.status`；页面只计鉴权请求、HTTP 状态、操作阶段及字段名。对应 C001、C002 和 M063–066。

1. **挂起再取消。** 第一个目录设置测试开关 `Z5_BOOTSTRAP_HOLD=1`。从“去登录”点“登录 mobe”，M063 `auth.login.begin` 回 200、`pending`。页面用 M066 `auth.operation.get` 查询。点“取消授权”后，M065 `auth.operation.cancel` 按 `operationId` 回 200，M066 再查一次。IPC 中该登录从 `pending` 变为 `cancelled`，登录和设备状态都为假。没有把关掉弹窗当成取消。
2. **完成登录。** 第二个目录用默认测试流程。M063 同样返回等待中。页面切换会话期间，四次 M066 分别出现三次 503 `DAEMON_UNAVAILABLE`、一次 401 `SESSION_REQUIRED`。新会话建立 200，原窗口出现“本机模型账号”，IPC 已是 `reconciled`，登录和设备状态都为真。中间错误照录。不能用请求里出现过 401 或最后出现 200 单独判定登录结果。
3. **取消退出。** “我的账号” → “退出本机登录” → “取消”。没有新的 `auth.*` 写入，登录状态保留。
4. **确认退出。** 再进同一菜单确认“退出登录”。只发一次 M064 `auth.logout`，字段 `confirm`、`operationKey`，200、`completed`。约 4.8 秒后以及再过约 3.3 秒的独立读回均为 `bootstrap`，登录和设备状态都为假。进程仍运行，原窗口地址的源未变，仍能看到登录入口。

页面动作见 `gui/src/features/account/impl/connected-account-actions.ts` 第 628 行起。没有验证发行方注销、其他浏览器会话失效、带运行中 Agent 时退出、真实网络恢复。第 2 步中的过渡性失败还需在真实登录链路核对用户是否能恢复，本次没有据此建议对写请求自动重试。

## 如何用于 #1239

自动检查要分清三个问题。谁能点这个按钮，谁确认了操作，谁能观察到最终状态。只点“允许”会漏掉零绑定的中间态。只看开关变灰会漏掉另一客户端还能不能继续使用旧会话。只要求所有 HTTP 记录都为 200，又会误判这次已经进入登录态的流程。建议分开存储操作记录、前后状态、复查者和是否经过真实网络。
