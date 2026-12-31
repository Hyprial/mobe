# 跨账号群动态的只读发布投影

当前状态：设计补充草案，未实现。父议题 #3181，已知问题 KP-507，关联设计 #3323、#3139。本文只处理同组织跨账号根群中已发布小结的只读投影，不改变原群历史、成员提交、退出或私聊规则。

2027-01-01 · 设计补充 · 实施节点待建立

## 1. 问题和现行边界

KP-507 的复现是群主在根群写入并发布一条小结后，群主的 `feed.blocks.list/get` 能看到该块，仍在群内的另一账号列表为空且按同一块编号返回 `BLOCK_NOT_FOUND`。成员能读原群历史，但 GroupExchange 目前只投影群条目和正文编辑，接收端重建的 `GroupRead.overlays` 默认为空，发布状态没有进入远端视图。

现行设计已经限定两条边界。跨账号群沿用唯一根群日志，远端只拿受限只读视图。动态不会扩大原群读权，失去群资格后动态链接也不能继续读。本文提出把发布元数据作为受限只读投影的一部分，未获批准前不授权实现或改变现行决定。

## 2. 投影对象和权限

### 2.1 只投影发布元数据

GroupExchange 可在经过认证的 `snapshot` 帧中附带一个可选的 `publishedBlocks` 段。每项只包含动态查询必需的元数据：

- `conversationId`、`blockId`、`contentRevision`、`publicationRevision`
- 当前 `published` 状态、`publishedAtMs`、发布者稳定身份和原作者稳定身份
- 标签和正文的公开版本摘要。正文仍按群条目投影，不在发布段复制第二份正文
- 当前可见范围标识和 `remoteOnly` 标志。远端只读投影不得被当作本地发布者的权威存储

发布段不能携带 owner home 路径、组织目录原文、设备凭据、未公开草稿、点赞或回复的私有状态。成员的动态查询必须继续经 `feed` 服务和当前会话权限，不能直接读 GroupExchange 的内部缓存。

### 2.2 成员准入绑定

发送端只为满足以下条件的当前根群成员发送投影：

1. 群创建者、创建设备和当前组织空间与现有 GroupExchange authority 校验一致。
2. 目标 route 的 stable org、space、seat 和设备绑定与群日志中的有效加入记录一致。
3. 目标 viewer 对应本次加入代次，且加入时间不晚于被投影块的可见起点。
4. 发送、接收和查询都使用同一根群 `conversationId`。显示名、同名组织、设备当前默认组织和历史 route 不能代替 stable 标识。

接收端在 `snapshot` 和每次查询时重新核对本地 viewer、org、space、seat、route pin 及当前加入记录。失去成员资格、离开或成员代次变化时立即丢弃发布投影，动态请求不得绕过群历史权限。

### 2.3 `org=null` 归属

`org=null` 只表示没有组织来源的私聊动态。跨账号根群没有可信组织归属时，投影必须被拒绝，不能用 `org=null` 把群帖放进无组织动态列表。组织空间存在但当前成员席位不可核验时，也按无投影处理。组织显示名相同不构成归属证明。

## 3. 发布状态、版本和撤回

每个发布块携带单调的 `publicationRevision`，其比较范围绑定 `(conversationId, blockId, publisher, authorityEpoch)`。发送端在发布、下架或发布状态改变时都发送一条状态记录。下架不是删除，它产生 `published=false` 的 tombstone 并带新版本。

接收端只接受：

- authority、org、space、seat 和 publisher 与当前准入一致的记录
- `publicationRevision` 严格更新的记录，或同版本同内容的幂等重放
- `contentRevision` 与群条目中当前可见正文和标签相符的记录

旧版本、旧 route、旧成员代次或来源不匹配的帧零写入且不复活已下架块。重连先合并 tombstone，再接受更高版本。未收到明确 tombstone 时，过期的旧投影不能继续作为当前发布状态，超过现有短期视图 TTL 后应标为 `UNKNOWN` 或重新同步，不能猜测为已发布。

发布状态投影不授予点赞、收藏、回复、编辑、重新发布或下架权限。第一实现节点只允许 `list/get` 读路径。所有写操作仍须回到发布者本地权威空间并按原身份和群读权确认。

## 4. `feed.blocks.list/get` 一致性

列表和单项读取必须调用同一个授权投影函数，输入均包括当前 viewer、org、space、seat、route、group membership、published tombstone 和版本水位。

- `feed.blocks.list` 返回的每个块都必须能用相同快照成功 `feed.blocks.get`。列表不能返回远端无法读取的 ID。
- `feed.blocks.get` 对列表未返回的块只能返回 `BLOCK_NOT_FOUND` 或当前明确的拒绝，不得通过块编号探测其他组织或成员的发布状态。
- 失去群资格、org/space/seat 变化、route 失效和 tombstone 生效后，列表与 get 同时失效。页面缓存和分享链接不能保持旧正文。
- 列表分页、标签筛选和计数使用同一投影版本。新快照到达时旧分页结果丢弃，避免旧发布状态覆盖新下架状态。
- `remoteOnly=true` 的项只用于只读显示和定位原群。未实现写操作必须显式拒绝，不能把远端项当作本地可编辑块。

## 5. 帧格式和兼容

不能直接把现有 `snapshot` 的 `list[str]` 改成对象数组。旧 daemon 会因形状变化拒绝整帧。建议使用以下兼容路径之一，具体由实现 PR 与 owner 选择：

1. 在已认证的 `snapshot-v2` capability 下增加可选 `publishedBlocks` 段，旧端继续接收当前 `snapshot`。
2. 保持 `snapshot` 不变，增加同一 route、同一 CID、同一 authority epoch 的独立只读 `publication-meta` 帧。该帧不能创建群，也不能写成员日志。

两种路径都要求 capability/versioned frame 协商。未协商到新能力时，发送端按当前行为发送群条目，接收端不宣称动态可见。未知段、未知版本、字段缺失、重复或超过大小上限的帧必须拒绝且不清除已有有效状态。旧版本不会因为不认识发布段而扩大可见范围。

## 6. 实施节点与文件边界

设计合入后另开独立实现节点，不能并入 #3518 的 F24.02 入口修复。最小实现分两层并入同一 `intg` 容器：

1. **协议和存储层**。在 `src/mobe/core/app/application/messaging/inbox_surface/groups/remote/exchange.py`、`remote/channel.py` 以及同目录现有模块内加入 capability/versioned publication metadata 的收发、版本/tombstone 合并和 TTL 失效。保持 GroupExchange 只读，禁止新增 owner-home 旁路。
2. **feed 查询层**。在 `src/mobe/core/app/application/messaging/inbox_surface/groups/requests.py`、`src/mobe/core/app/application/messaging/feed/service.py` 复用同一授权投影给 `list/get`，加 `remoteOnly` 只读边界和列表/get 一致性测试。不要新增 `groups/remote` 直接文件，遵守七文件门。

配套焦点测试放在现有 `tests/daemon/conversations/group_sharing/`、`tests/daemon/feed/` 文件中，必要时只新增一个目录文件以满足结构上限。契约变更、生成物、兼容旧端测试和 changelog 片段必须在实现 PR 同步提交。真实两账号、断线、撤回、失权和安装包证据另按 #3462/F24.01 记录，不把单机模拟器结果折算为跨账号 PASS。

## 7. 非目标和验收边界

本补充不做以下工作：

- 不把未发布草稿、正文副本、点赞、收藏、回复或编辑状态同步到成员端。
- 不改变组织动态的来源规则，不把个人或 `org=null` 群帖收录进组织列表。
- 不开放远端发布、下架、重新发布或任何成员管理权。
- 不借 #3057 退群流程扩大动态分发范围，不改 #3423 私聊提醒语义。
- 不用当前默认组织、显示名、历史 route 或 stale snapshot 代替本次成员准入。

最低红绿回归应覆盖：群主发布后成员能在同一组织看到列表和 get、发布者下架后成员列表/get 同时消失、旧发布帧迟到不能复活、成员失权后块 ID 不可探测、org=null 根群被拒绝、同一块不同内容版本被拒绝、旧 daemon 无新 capability 时保持当前行为，以及列表返回项逐一可 get。
