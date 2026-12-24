# 组织名册本机取证和密封

边车在 stdio v8 的 `hello.capabilities` 中声明可选能力 `org-read-local-v1`。下列三个操作只接受本机命令，远端控制协议不分派。默认读取仍用原 `dm-roster`。旧 daemon 忽略新能力。新 daemon 遇到缺少该能力的边车时，在写入前以 `PEER_UPGRADE_REQUIRED` 拒绝显式的新操作，原有请求保持原格式。旧边车直接收到未知命令或多余字段时返回 `BAD_REQUEST`，同一进程仍可处理下一条合法命令。

## 本机格式

每条命令都是一行 JSON，外层只有 `v=8`、`op`、非空 `requestId` 和 `params`。外层 `requestId` 关联本机应答，遵循现有 128 字节上限。成功事件沿用 `membership-result`，带相同 `op`、`requestId` 和 `data`。失败沿用 `error`，不给出原始输入。各操作默认预算 10 秒，调用方可缩短。无网络拨号、业务名册回调、重试或缓存回退。

| op | params 的全部字段 | 成功 data |
| --- | --- | --- |
| `org-roster-evidence` | `tailnetId`、`spaceId` | 下述公开快照 |
| `org-roster-seal` | `purpose`、`header`、`plaintext` | 仅 `box` |
| `org-roster-open` | `purpose`、`header`、`box` | 仅 `plaintext` |

根网、空间、发方和收方设备标识均为非空 UTF-8 字符串，各至多 1024 字节。`header` 恰有 `v=1`、`tailnetId`、`spaceId`、`fromDeviceId`、`toDeviceId`、`requestId`、`issuedAtMs`、`expiresAtMs`。内层 `requestId` 为请求方随机生成的 128 位值，写为 32 个小写十六进制字符。请求和回复用同一编号。时间为正整数 Unix 毫秒，不超过 `2^53−1`，有效期为 1 至 30000 毫秒，允许签发时间最多超前 5000 毫秒，到期即拒绝。

`purpose=request` 从成员到本机记录中的固定授权设备，`purpose=reply` 反向。两台设备必须不同且活动。密封方必须是发方，解封方必须是收方。边车只从本机名册选择设备密钥，拒绝传入公钥或成员身份。授权端按原发布查询要求绑定根网与目标空间的同一有效主体。成员端核对固定授权记录、活动身份和租约。密封和解封后重新取证，租约每次独立判有效，比较时忽略剩余秒数。设备、修订、绑定或签名公钥变化即拒绝交付。

## 证据

`data` 包含 `tailnetId`、`spaceId`、`role`、`revision`（网络修订）、`leaseRemainingSeconds`、`authority` 和按设备编号排序的 `members`。`authority` 仅含 `deviceId`、`owner`、`masterPublic`、`serverPublic`。每条成员记录含这四个字段及 `revision`、`state`（`active` 或 `tombstone`）。不返回地址、令牌、私钥或存储文件。`role=member` 时剩余租秒沿用 `membership-status` 向下取整，不能据此延长租期。

`role=authority` 时租秒为 `null`，另含 `query` 与 `signingKeys`。`query` 复用 [dm-roster 发布输入](dm-roster.md)，包含 `authority`、`tailnetRevision`、按邀请编号排序的 `grants`，只列已兑换且仍精确匹配活动设备及对端绑定的决定。`signingKeys` 按设备编号列出当前活动设备已交接的公开签名键，沿用 `deviceId`、`deviceUid` 和 `publicKey`。此表只是发布输入，组装名册时仍须按已核准的席位筛选。取证不更新交接进度。证据不取代成员端 `membership-status` 全表核验、组织目录和 ACL 检查。

## 字节和边界

`plaintext`、`box` 都用无填充的规范 base64url。明文是非空字节串，请求最多 16384 字节，回复最多 524288 字节。密文解码后是 32 字节随机盐、12 字节随机 nonce、密文和 16 字节认证标签。沿用私信的两对 X25519，按 master、server 顺序拼接共享值，HKDF-SHA256 使用上述盐及 ASCII `mobe-tailcat/org-roster/v1/request` 或 `mobe-tailcat/org-roster/v1/reply`，导出 32 字节 AES-256-GCM 密钥。私信原用途与编码不变。

附加认证数据依次编码 `v, purpose, tailnetId, spaceId, fromDeviceId, toDeviceId, requestId, issuedAtMs, expiresAtMs, fromMasterPublic, fromServerPublic, toMasterPublic, toServerPublic`。每项先写 4 字节大端无符号字节数，再写 UTF-8 内容，整数为无前导零十进制，公钥为规范 `nodekey:` 文本。见[双向固定向量](golden/org-roster-v1.json)。

最终编码后的 stdio 行含换行最多 1048576 字节。daemon 把 `op` 写在 `params` 之前。超长输入在上限内已能识别上述本机 `op` 时，丢弃至行尾并返回无关联编号的 `MEMBERSHIP_LIMIT_EXCEEDED`，后续命令可继续。其他超长行保持旧行为，返回 `BAD_REQUEST` 后退出。证据按完整成功事件编码计量，超限返回相同错误并保留本机编号。无效格式、方向、时效或认证失败返回 `BAD_REQUEST`。失租或撤销分别保留 `MEMBERSHIP_LEASE_EXPIRED`、`MEMBER_REVOKED`。本机操作不维护跨帧等待项，回复与原请求的期限匹配、去重和传输帧检查属于 #2146。
