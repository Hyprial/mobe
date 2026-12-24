# 签名名单的保存和传递

边车在 stdio v8 的 `hello.capabilities` 中声明可选能力 `signed-roster-v1`。没有这项声明时 daemon 不调用下面两个操作。行的格式、合并规则和连接证明见 [signed-roster.md](../org-network/signed-roster.md)，本文只写本机操作、文件和两台设备之间的控制帧。

daemon 没有为某个组织调用过 `signed-roster-put` 时，边车不为它保存名单，不主动连接别的设备交换，也不认得任何证明过的连接公钥。

## 本机操作

两个操作都只接受本机 stdio 命令，成功事件是 `membership-result`。

| op | params 的全部字段 | 成功 data |
| --- | --- | --- |
| `signed-roster-put` | `tailnetId`、`rows`、可选的 `signer`、可选的 `changes` | `tailnetId`、`digest`、`refused` |
| `signed-roster-get` | `tailnetId`、可选的 `after` | `tailnetId`、`signer`、`offered`、`digest`、`rows`、`next` |

- 一行写成 `{"raw":"<base64>","signature":"<base64>"}`，`raw` 是签名时的原始字节。base64 是带填充的标准写法。`changes` 里的声明写法相同，格式见 [signed-roster.md](../org-network/signed-roster.md#changing-the-signing-key)。
- **不带 `signer`：**本机是成员，从此参加交换。`rows` 必须为空，不能带 `changes`，否则 `BAD_REQUEST`。可以重复调用，不改变已有的内容。
- **带 `signer`：**本机负责签名，值是自己当前的签名公钥。本机不是这个组织固定的管理设备时返回 `AUTHORITY_REQUIRED`。`rows` 只收由 `signer` 签名的行，与已有的合并。
- 本机已有另一把公钥时，`changes` 必须能从它走到 `signer`，否则返回 `ROSTER_SIGNER_CONFLICT`。声明无效返回 `BAD_REQUEST`。两种情况都什么也不改。更换时，新公钥、声明和用新公钥重签的全部行放在同一次调用里。之后每次调用可以带同样的 `changes`，也可以省略。
- `signer` 是本机当前相信的公钥，还没有时为 `null`。
- `offered` 是固定的管理设备报来、但没有声明能证明的另一把公钥，没有时为 `null`。它不影响名单，原来的公钥照用。旧私钥已丢时，用 `authority-repin` 重新固定管理设备（可以是同一台），才会重新取公钥；负责签名的那台设备自己换公钥也是这样。
- 每行单独核对。`refused` 按输入的 `index` 列出没有收下的行，`reason` 是 `invalid`、`org`、`signer`、`signature` 之一。其他行照收。签名有效但不如已有的行，不算拒绝。
- `digest` 是整份名单的摘要：按设备编号的 UTF-8 字节序取每一行，依次写入 `raw` 和 `signature`，每项前面是 4 字节大端长度，对全部内容取 SHA-256，写成小写十六进制。
- 名单按设备编号分页。`next` 不为空时，把它作为下一次的 `after`。读第一页时省略 `after`。没有调用过 `signed-roster-put` 时，`signer` 和 `offered` 为 `null`，`rows` 为空。
- 名单变化时没有事件。daemon 比较 `digest` 就知道有没有变。
- 本机没有这个组织、组织已关闭，或本机的成员行已不是活动状态，返回 `MEMBERSHIP_NOT_INITIALIZED`。文件损坏或写入失败，返回 `MEMBERSHIP_STORE_INVALID`。

## 文件

`<membershipStore>.signed-roster`，权限 0600，原子替换，内容不变时不写：

```json
{"schemaVersion":1,"tailnets":{"root":{"signer":"…","older":["…"],"changes":[{"raw":"…","signature":"…"}],"offered":null,"rows":[{"raw":"…","signature":"…"}],"proven":[{"deviceId":"…","join":1,"masterPublic":"nodekey:…","serverPublic":"nodekey:…","connectionPublic":"nodekey:…"}]}}}
```

- `older` 是旧公钥，只用来核对文件里已有的行，不再用来收新的行。没有行需要某一把时就去掉它。
- `changes` 是走到 `signer` 的声明，最多 16 条，用来转交给还没换的设备。
- `proven` 是证明过的连接公钥，每台设备最多一条，重启后仍然有效。
- 读取时每一行都重新验签，每条 `proven` 都要和一行「在用」的行相符。任何一处不对，整个文件算损坏：两个操作都返回错误，边车不交换名单，也不认得里面的公钥，在 stderr 记一行，文件保持原样。边车的其他功能照常。
- 遗忘组织时删除它的全部内容。
- `authority-repin` 成功后，`signer`、`changes`、`offered` 清空，已有的行暂时保留、仍可读取。从新固定的设备取到公钥后，不是由它签名的行全部删除。

## 控制帧

走现有的控制连接，每帧一行 JSON，最大 1 MiB。帧版本 `v` 是 3，其他控制操作仍是 2。没有这项功能的边车对版本 3 的请求回答 `v:2` 和 `PEER_UPGRADE_REQUIRED`；连接方只凭这个回答认定对方太旧。

连接方发请求 `{v, op, requestId, params}`，接受方回答 `{v, event, requestId, op, data}`，回答里的 `op` 总是 `roster-exchange`。一条连接只用一个 `requestId`。多出、缺少或重复的字段都使整帧无效。

| 顺序 | 帧 | 内容 |
| --- | --- | --- |
| 1 | 请求 `roster-exchange` | `tailnetId`、连接方的 `deviceId`；`row` 是连接方自己「在用」的那一行，本机有就带上 |
| 2 | 回答 `roster-challenge` | 只有 `nonce`，32 字节 |
| 3 | 请求 `roster-proof` | `answer`，32 字节 |
| 4 | 回答 `roster-digest` | `digest`、`signer`、`changes`；也可能是下面两种结果 |
| 5 | 请求 `roster-pull` | `after`，第一页为空串 |
| 6 | 回答 `roster-page` | `rows`、`addresses`、`next` |
| 7 | 请求 `roster-push` | 同 `roster-page` 的三个字段，另加 `changes` |
| 8 | 回答 `roster-accepted` | 空对象 |

第 4 步的另外两种结果：

- `roster-removed`：`row` 是连接方被移除的那一行。只有本机保留的行是移除、并且第 3 步通过时才给，随后连接关闭。
- `{"v":3,"event":"error","requestId":"…","op":"roster-exchange","code":"ROSTER_REFUSED"}`：其他任何不符。内容不随原因变化。

规则：

- 接受方总是先出题，收到答案后才拒绝。因此拒绝的时机也不说明这台设备在不在名单里。
- `nonce` 每条连接新出一个，只收一次答案，10 秒内有效。
- 接受方不认识连接方，或者递交的行按合并规则胜过本机的行时，用递交的那一行核对。递交的行无效、不是连接方自己的、或不是「在用」时，不使用它。证明通过之后才保存。
- 这条连接的公钥已经属于本机成员表或 `proven` 里的另一台设备时，拒绝。
- 连接方只在 `roster-challenge` 恰好只有 `nonce` 时作答。对方的编号和公钥取自本机成员表里那台活动设备；名单里也有它的行时，两处必须一致，否则不连接。名单里还没有它时只凭成员表，新设备靠这个取到第一份名单。
- `roster-digest` 的 `signer` 只由固定的管理设备填写自己当前的公钥，别的设备填 `null`。连接方只在自己拨通固定的管理设备时读它，编号和两把公钥都要和固定的一致；别的设备填了也不用。
- 还没有公钥时，采用它；公钥不同、`changes` 又不能从本机相信的那一把走到它时，不采用，记为 `offered`。
- `changes` 是本机保存的声明，没有时为空数组。它自带签名，任何已证明的对方都可以转交，也不需要管理设备在线。整串核对，无效就忽略，不影响这次交换的其他内容。先处理 `changes`，再处理名单。
- 摘要相同就不再发请求。不同时，连接方先取完全部页，再把对方没有的行交过去。对方在连接方的名单里是「在用」、公钥也一致时才交。
- `addresses` 是「在用」设备的已知地址，键是设备编号。地址含有连接密钥，不写入日志。目前收到的地址不使用。
- 接受方在每次 `roster-pull` 和 `roster-push` 之前重新核对连接方仍然「在用」、这条连接仍然是证明过的，否则拒绝。
- 收到的行单独验签后合并，无效的行不收，其他行照收。

## 什么时候做

- 对象是本机成员表里每台有地址的活动设备。本机还没有公钥时，只连接固定的管理设备。名单里是移除，或公钥与成员表不同的，不连接。
- 每台设备单独进行，每次最多 15 秒。失败后隔 1、2、4、8 秒再试，之后每 8 秒一次；拒绝也算失败。
- 成功后每 60 秒再比较一次摘要；本机名单或公钥变化时立即进行。对方说本机已被移除时，每 60 秒一次，本机名单变化时也立即再试。对方太旧时，每 60 秒一次，不因名单变化提前。
- 对方刚向本机证明成功，而本机连它还没有成功时，立即再试。

## 对放行的影响

- 成员行没有登记这台设备连接本机所用的公钥时，`proven` 里的那一把也算。成员行有效、两把长期公钥一致、本机有效和租约这几项核对不变。成员行已经登记了公钥时，仍只认登记的那一把。
- 只影响数据连接。`roster-fetch`、`member-announce`、`dm-roster` 等控制操作的核对不变，连接公钥的补报也不变。
- 名单里出现成员表没有的「在用」设备时，普通成员立即取一次名册。
- `proven` 的记录因行变化被删除时，边车立即关闭用这把公钥的全部数据连接。
