# RTC 页面连接契约草案

## 连接与通道

`RtcSession` 由调用方注入 `identity`（`target`、`browserKey`、`hostKey`）、已导入的私钥和验证公钥、RTC 配置、信令 URL、可选信令注册函数，以及初始 epoch 与已应用游标。产品适配器从受信配对取得这些输入。`connect` 建立新连接，`recover` 执行探活、签名 ICE restart 或全量重建，`freeze` 退役敏感请求与授权，隐藏时调用方关闭传输。`rpc` 仅允许授权后调用。`onEvent` 在接收当前 epoch 的连续游标时通知页面。应用须为 owner、目标、配对与订阅范围持久化已应用游标。

WSS 只交换 `hello → challenge → offer → answer`。签名输入是 UTF-8 JSON 数组 `["pwa-rtc-v1", kind, mode, session, epoch, target, browserKey, hostKey, browserNonce, hostNonce, expires, prior, SHA256(sdp)]`。字段 `prior` 为前一签名的摘要，SDP 摘要使用原始字节。验证身份、当前代次与握手链后才应用 SDP。WebRTC 校验 SDP 中的证书指纹，通道确认最终签名 transcript 后再请求订阅。

`rpc` 和 `events` 均可靠有序。每帧由大端 `u32` 长度、1 字节类型和至多 8 MiB 净载荷组成。JSON 类型为 0，二进制为 1，单条分片至多 16 KiB。浏览器高低水位为 256/64 KiB，Rust 发送受 SDK 积压上限及超时控制，每块前检查当代授权。消费者过慢时试验 Host 退役事件通道，恢复按已应用游标补读。两条通道独立排序，订阅回执携带 watermark，页面等事件通道追平后才打开业务。RPC 断代丢失的写回执按业务键查询。

## daemon 接缝

| 职责 | 产品适配落点 |
| --- | --- |
| 配对与撤销 | `src/mobe/core/edge/api/request_catalog/mobile/{methods,state,admission}.py` 复用审批、绑定与撤权。独立 PWA 身份类型绑定 owner 和目标。撤权推进 PWA epoch 并关停相关流，daemon 每次执行复核绑定。 |
| 页面与订阅 | Host 的专用本地适配器以当前受信绑定打开 `src/mobe/core/edge/api/ipc/page/paired.py` 的 `open_paired_page`、`run_paired_page`、`open_paired_stream`，最后 `close_paired_page`。使用同一目录摘要与能力协商。`gui/src/app/backend/connection.ts` 的 `createBackendConnection` 接收适配后的 invoke、stream 与 lifecycle。 |
| 前台恢复与补读 | `contract/mobile-bridge/README.md` 的 `server-stream`、`gui/src/app/backend/mobile-shell.tsx` 的可见性处理和 `clients/native/mobile-bridge/src/controller/streams.rs` 的 suspend 是原生接缝。先完成目录与配对复核，再用授权历史恢复已应用的位置并接入实时流。共享 `notification-foreground.md` 的向量与判定。 |
| 写恢复 | 保留现有 `operationKey` 与声明式业务键/查询约定。未知结果保留到受权核对完成，后台通知与重连都不触发自动重写。 |

上述接缝需要真实 daemon 适配和产品评审。浏览器 RTC 模块可复用，合成 `health`/`subscribe` 请求形状只是原型绑定层。正式实现须映射既有目录、游标、恢复和幂等语义。桌面 local-ipc 与原生 Tailcat 保持各自的入口、信任链和线格式。
