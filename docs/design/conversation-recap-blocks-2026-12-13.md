# 对话文件、小结块与动态视图

2026-12-13 · 设计草案，供 owner 审阅 · 仅文档。实测基线为 [dev b27521e7f9](https://github.com/Hyprial/mobe/tree/b27521e7f97ce5b67895695136d724aa7692b766)。

**一份对话文件里有一块小结。发布后，群里和动态页读的是同一块。** 例如 Research 写了小结，Alice 将它发布。Research 改正文后，Alice 在两个入口看到的都是修改后的正文。Alice 能否发布由发布规则决定，她不能替 Research 改一个字，也不能替它加标签。失去对话读权的读者同时失去动态入口的读取权。

## 1. 今天实际落盘的是什么

**实测结论**　OrgFS 的目录和文本文件已有 CRDT。上层的 conversation 目前由多份按写入节点分段的 JSONL 文件合成。应用层以消息和系统条目为单位写入，尚无一份带可独立寻址、授权和合并的块的对话文件。

以下路径以 `src/mobe/core/` 为根，行号固定在上述提交。`conv/` 指 `domain/messaging/conversations/`，`surface/` 指 `app/application/messaging/inbox_surface/`，`store/` 指 `edge/adapters/storage/replicated_spaces/`，`catalog/` 指 `edge/api/request_catalog/`。

| 当前路径 | 谁写、写到哪里 | 谁读、依据 |
|---|---|---|
| 群聊 `g.` | `catalog/conversations/groups.py:333-347` 将 `conversations.post` 接到消息发送。`surface/groups/messages.py:117-125,169-206,245-287` 校验作者、成员和引用，追加后投递。`surface/groups/requests.py:64-101,189-225,240-286` 也用同一 `GroupLog` 写建群、入群、离群。`conv/groups/log.py:63-66,110-118,155-196` 按 `entryId` 去重，写 `conversations/<g.id>/log-<writer>/<六位序号>.jsonl`。 | `conv/groups/log.py:206-236` 枚举各写入者分段，`conv/groups/model.py:180-221,339-375` 排序并折叠群状态。`surface/groups/history.py:135-160` 按当前成员身份读取，内容待同步会报告 `syncing`。 |
| 单聊 `c.` | `app/composition/conversations/wiring.py:146-211` 装配可关闭的 `ConversationRecorder`，从收件和发件副本取行。`conv/record/recorder.py:150,432-475` 分组后交给 `SegmentStore`。`conv/record/contracts.py:159-178,244-284` 以 authority、归属和会话标识派生记录 ID，以来源、位置和摘要标识记录行。`conv/record/segments.py:76-79,191-231` 写 `cells/conversation/<c.id>/rec-<writer>/<六位序号>.jsonl`。 | `conv/record/store.py:48-83,86-116,145-169` 的 SQLite 保存进度、状态、待办和段号。`conv/document.py:121-165` 读取分段。`surface/history/__init__.py:236-284` 对单聊合并记录和队列中仍能读到的消息。队列承担投递，不能据此再造一份小结。 |
| 两者共用 | `conv/record/segments.py:56-58,93-159` 按条数或字节滚段，拼接文本，使用 `create_only` 或 `expect_version`，写后回读。`store/document/model.py:381-397,548-568` 的树用 pycrdt Map/Array，文件内容用 `Doc` 的 `text` 根和 `Text`。 | `store/document/operations/content.py:173-186,240-284` 处理版本、文本合并和提交。`store/api.py:210-258` 有读写文本、目录、作者集合与 watch。未找到按块变更或按块验权的接口。 |

**隔离测量**　用 Python 3.12.13、pycrdt 0.14.9、`MOBE_ACTOR_BACKEND=reference-abi`，在临时 HOME 下用真实 `LocalOrgFs` 和合成身份做了以下读回。单进程中的两个 writer 名模拟分段，不能代表两台设备的网络同步。

| 写入和重放 | 实际读回 |
|---|---|
| 用 `tests/daemon/conversations/groups/test_group_log.py:28-46,80-96,126-143` 的构造器，node-a 写建群、加成员、人的 m1，node-b 写 Agent 的 m2 并重放 m2 | 两份 `000000.jsonl` 分别 3、1 行，均为 `mobe-group-record/v1`。群共 4 个不同条目。两文件 `document_authors` 均只返回 `user:alice`。 |
| 按 `tests/daemon/conversations/test_record_contracts.py:87-118` 构造同一 `RecordEntry`，用 node-a 的 `SegmentStore.append` 写两次 | `rec-node-a/000000.jsonl` 读回 1 行 `mobe-conversation-record/v1`。单独新建 `_ContentDocument` 只见 `text` 根，类型 `Text`。 |

针对 `tests/daemon/` 下 `conversations/{groups/test_group_log,document/test_record_history,group_messages/test_group_send,group_messages/test_group_history}.py`、`orgfs/membership/{test_authorship,test_staged}.py` 及 `ipc/contracts/declared_only/test_declared_only.py` 运行 pytest，**172 passed，2 条依赖弃用警告**。这些测试覆盖现状。下文的块接口、合并规则和动态索引尚未实现或验收。

**两个不能从现状推出的能力**

- `app/composition/conversations/placement.py:94-119,136-162` 能查精确参与者空间，当前群入口 `surface/groups/requests.py:64-71` 却只传本机 authority，`surface/groups/members.py:94-106` 仍拒绝其他 owner。不能把组织里可见的所有人当成源群读者。单聊 `c.` 的派生包含 authority，跨 owner 时还须先绑定双方认可的同一文件身份。
- `runtime/ports/storage.py:37-91` 的受保护文档、目录段和准入快照约束文件与写入者。`store/membership/staged.py:338-353` 物化文本、作者集合和时钟。`store/membership/admission.py:321-365` 对文本和作者变化应用策略。`store/document/coordinator/remote.py:109-152` 只在安装准入快照的分支请求已核验的 writer。即便识别了设备或空间 writer，也不能证明本次写入由 Alice 还是她的 Agent 发起。测量中的 m2 就说明了这个差别。

## 2. 已定边界与目标结构

**12 月 13 日裁定**　每个 conversation 是一份由文件和块构成的 CRDT 文档。小结是独立块。对话 owner 可以允许人或 Agent 创建小结。每块恰有一名作者，以后只有该作者能编辑。发布是独立动作。动态只查询读者可见的对话中已发布的块，**没有帖子文件、动态库、物化正文或第二份标签**。这些裁定取代旧的消息卡、冻结副本以及此前报告中的待决前提。

基线 `GLOSSARY.md:72-77` 仍描述旧声明。本文沿用 Recap、动态和动态引用三个术语，以下模式和方法名供评审，尚未成为公开接口。定稿时先同步词汇表，再改契约。原来的 B01 生成门槛不再是创建条件，F01 的去重对象改为同一块的同一次发布。

以下为建议。遵循 [org-cell / user-cell 权限边界](https://github.com/Hyprial/mobe/blob/b27521e7f97ce5b67895695136d724aa7692b766/docs/design/cell-permission-boundary-2026-12-09.md) 第 1–3 节和 [对话裁定](https://github.com/Hyprial/mobe/blob/b27521e7f97ce5b67895695136d724aa7692b766/docs/design/conversation-implementation-plan-2026-11-17.md) 第 1 节。conversation 仍是交互记录，成员投递继续由 inbox 负责。

### 一份文件如何承载所有块

| 层 | 改动和唯一职责 |
|---|---|
| 对话归属 | 每个 conversation 预先绑定唯一的 `(spaceId, nodeId, docId, conversationId)` 和稳定 `ownerUid`。单 owner 可落在其 owner-home，跨 owner 只用精确参与者 chat space。群 owner 取创建者的稳定 uid。单聊须先有确定的文件 owner，不能让两端分别自认 owner。名称或位置变化不能更换身份。 |
| OrgFS | 在现有树增加受保护的 conversation 文件类型。一个节点绑定一个内容 Doc，文档内有只写一次的文件头与按 `blockId` 定位的块。把读快照、提交块操作、按已提交变更订阅、按版本重读加入存储端口。提供带类型的本地提交、远端暂存与准入、持久化重放、快照、压缩和恢复。文本编辑、任意覆盖、删除重建、移动和恢复都须遵守同一绑定。 |
| messaging 域 | 以对话文档的统一写入口取代 `GroupLog.append` 和 `SegmentStore.append` 的分段写法。群发送、回复和成员事件写 `message` 或 `system` 块。单聊 recorder 继续消费投递事实，按稳定消息身份去重并保留脱敏、正文释放回执和断点处理。收发两端的同一消息必须归到同一块。小结通过独立块操作入文档，无消息副作用。 |
| app / GUI | daemon 绑定主体、调用权限和文档端口、组合查询。`conversations.history` 改为按类型区分的块序列。GUI 按 `blockId` 渲染、定位或引用，一个小结只出现一次。`catalog/conversations/__init__.py:249-290` 现有限定 `kind=message` 的闭合结构要替换。投递队列的临时消息可按 ID 与记录合并，不能用它推断小结存在。 |

文件头包含 `format, conversationId, ownerUid, spaceId, docId`。`conversationId` 在参与者间唯一且不随本机 authority 改变。`c.` 或 `g.` 只在能证明这一绑定时沿用。文件内按稳定 ID 定位块，逻辑顺序由不可改的创建顺序键和 `blockId` 共同决定。改正文或上下架不移动对话中的原块。存储层可按页读更新、建立检查点，页面和检查点均属于同一文件。长对话必须实测同步载荷、重建内存和分页，不可直接套用现有整篇文本大小上限。

**切换边界**　新格式只认一个写入口、一套读模型。没有双写、旧卡适配器、旧链接猜测或把 JSONL 当作块来回切换的路径。切换前列清旧消息保留要求、游标及未完成投递。必须保留的历史在受控停写窗口独立核对消息 ID、成员顺序、引用和正文释放凭据，校验一致后才切换文件绑定。未决定如何保留时不覆盖旧数据。本稿不交付转换工具或兼容代码。

## 3. 小结块、作者与准入

### 读出来的块

下面是对话文档的逻辑读模型示例。示例 ID 省略实际长度。`author` 是单个带类型的主体，`user` 使用稳定 uid，`agent` 使用注册实体的 `a.` ID。类型与身份一同参与比较。`revision` 由已接受的内容操作决定，供 UI 做条件更新。

```json
{
  "blockId": "b.7q",
  "kind": "recap",
  "author": {"kind": "agent", "id": "a.r4"},
  "createdAtMs": 1800000000000,
  "orderKey": "00000042",
  "revision": "v8",
  "body": "评审改到周五。实验结果由研究组补齐。",
  "tags": ["评审"],
  "sourceBlockIds": ["b.m1", "b.m2"],
  "publication": {
    "visible": true,
    "revision": "p9",
    "generation": "pub9",
    "publishedBy": {"kind": "user", "id": "u.alice"},
    "publishedAtMs": 1800000005000
  }
}
```

- 文档识别所属 conversation。`blockId` 在文档内只分配一次。`kind`、作者、创建时间和顺序键不可改。`body` 必填，`tags` 为去重列表，`sourceBlockIds` 可空，只能引用当前对话内可读的已有块。它既不是对话游标，也不授予其他文件的访问权。
- `body, tags, sourceBlockIds` 一起构成一版内容。只有作者可改，包括发布之后。其他人可以写建议或回复。修改建议不会直接改变原块，owner、管理员、运行 Agent 的人和发布者均无代改特权。人想给 Agent 的小结加标签时，应请求该 Agent 修改，或由人新建自己的块。
- `publication` 是同一文档中指向该块的可见性关系，示例将它展开便于读取。创建默认不发布。发布操作不接受正文、标签、作者或对话外的目标空间，编辑操作也不能夹带发布状态。取消发布保留最后一代关闭记录，以拒绝迟到的旧操作。

### 谁能创建、谁能改

**owner 决定名单，org-cell 管谁有权写，user-cell 在授权内执行写入，OrgFS 在本地和接收副本时执行相同的准入判断。** 没加入组织时沿用个人伪组织边界。对话 owner 是指定的授权人，不因此获得改写他人块的能力。

1. 由 org-cell 暴露按文件绑定的 `recapCreators` 集合与 `policyRevision`。只有已验证的对话 owner 才能用期望修订号替换名单。授权对象是确定的用户或 Agent 实体，不能填设备、显示名、整个 harness 或模糊角色。名单默认空，owner 要创建也须列入。个人伪组织同样适用。org-cell 将名单及授权版本随受保护策略交给存储准入，不交给 GUI 或 user-cell 另存一份。名单不会扩大对话读权或空间写权。
2. 人的请求取自 daemon 已认证的用户身份。Agent 的请求必须经活跃绑定会话映射到稳定实体 ID，同时核对当前代次。可复用 `app/application/messaging/visibility.py:354-399` 的身份核验入口和 `surface/groups/members.py:62-86` 的成员解析。小结写入拒绝自报作者、转述身份以及代填 `onBehalfOf`。同一人的多设备是同一作者，重名重建的 Agent 是新作者。
3. 所有内容写入均要求当前文件可读、具备相应写权且主体仍是对话参与者。创建还要求主体在 `recapCreators`。编辑还要求主体精确等于已存作者。建议移出创建名单只收回新建权。移出对话或失去基本写权立即停止后续编辑，不能把旧块转给别人。
4. 创建和编辑走同一个通用块端口。Agent 只是名单中的一名作者，无专属“生成小结”接口、固定 Research 选择、消息条数门槛或自动发布。成员可通过正常对话请求某个 Agent 整理，结果由它自己提交 `kind=recap`。本机 `state/recaps.jsonl`、turn hooks、原生会话摘要均不参与块存储、授权、索引或去重。

### CRDT 与权限在何处相遇

建议以文件内按操作 ID 唯一的不可变记录作为合并单位。文件根有 `header` 和 `blocks`，一次获准的创建只初始化一个 `blocks[blockId]`。其下 `edits[opId]`、`publicationEvents[opId]`、`reactions[opId]` 分别收录内容修订、可见性和反应。各 map 只接受全新键或完全相同的重放，合并取并集。每项绑定 `actor, parents, policyRevision, payload, receipt`。正文只存在创建和编辑记录中。读模型的 `revision` 取排序后的当前内容操作头集合的摘要。`publication.revision` 单独标识最后一次已接纳的发布状态变化，初值为 `none`。禁止用整个 JSON 字符串覆盖一块，或只在合并后检查最终作者字段。

- **写入证明。** 由绑定对话的 org-cell 策略指定唯一有效的准入方和任期。提交包绑定文件身份、`blockId`、操作种类、主体、操作 ID、因果前序、内容摘要、成员及策略修订。准入方核验主体后为这次具体操作出具可验证的接纳凭据。撤权、接受写入和变更任期在同一权限顺序中裁定。凭据与操作同存。单次远端更新若合并了多个写入，必须逐项证明，不能把中继设备、文件作者集合、`via` 或最后写入者当成整包的作者。
- **提交边界。** 当前 `SpaceProtectedDocument` 只到文件级。需扩展 org-cell 策略、存储端口和暂存验证以理解所保护的块及操作类型。先在隔离文档中枚举完整增量，验明每个操作、不可变字段和父引用，拒绝对原有操作的删除、覆盖或旁路文本写入。缺依赖、历史策略或证明时整批待定，不发布部分结果。核验通过才提交 Doc、更新可读版本并通知订阅者。压缩和恢复也要能验证创建作者、仍有效的修订、关闭记录和重复请求。此处是新增能力，现有文件作者 API 不能替代。
- **断网和撤权。** 允许离线草拟，无法获得当前接纳凭据时不报告已提交。已合法接纳的操作先于撤权，即使副本晚收到，也按接纳时的权限还原。撤权后才提交的旧草稿以当前权限判断。任期切换须阻止旧准入方继续发放有效凭据。这样牺牲断网时的最终写入能力，换取可检验的权限边界。CRDT 解决已接受内容的合并，不能单独裁定撤权先后。

| 并发情形 | 合并及读者观察 |
|---|---|
| 重试、乱序或跨副本重放 | 按文件、主体、操作 ID 去重。同一操作重试返回相同块及结果，键相同但内容不同则拒绝。新建时绑定唯一创建记录，已有 ID 不能由第二个作者占用。父项缺失先等待，按接纳依赖重放。 |
| 不同块并发写 | 保留两块，按创建顺序键和块 ID 排序。编辑时间不参与对话排序。 |
| 同一作者两台设备并发改同一块 | 编辑提交基于已读版本。单一准入方按版本比较后提交，后到的旧版本收到冲突，客户端保留未提交稿。若重放时遇到有合法证明的多头，保留各版，两个入口都显示最近无争议的共同版本和冲突标识。共同版本不唯一时暂停展示正文。仅作者可读取候选并提交以全部当前头为父的合并版本。合并后只剩一个当前值。禁止按客户端时钟决定胜负。 |
| 作者编辑与发布并发 | 发布要指定所见的无冲突版本。若先编辑，旧发布请求需重新确认。若先发布，后续合法编辑直接反映在同一个已发布块上。冲突期间禁止新发布，已发布块继续显示共同版本。 |
| 同时发布、取消或重试 | 对同一发布代只允许从未发布到已发布一次。并发发布返回同一代。取消关闭指定代，已关闭的代不可被重放打开。再次发布须明确基于关闭后的状态并生成新代，旧取消也不能关闭新代。 |

## 4. 动态只是可见对话的查询

### 发布和取消

建议保留“人手动发布”的交互。具备对话读写权的人类成员可单独执行发布，作者可以是 Agent。发布者与对话 owner 可取消，作者也可要求自己的块下架。此项权限待审，**无论如何选择，发布均不授予内容编辑权，也不扩大读者集合**。

动态项的永久身份是 `(conversationId, blockId)`，经文件绑定定位原块。没有 `postId`、独立 post、消息锚点或组织目录下的 `feed/posts/*`。发布代只用于区分上下架和已读，不产生新块。建议引用为 `mobe://conversation/<conversationId>/block/<blockId>`，只含标识。动态入口解析时须同时验证当前可读和当前已发布。取消后旧动态链接显示不可用，不退回另一条，也不泄露标题。对话成员仍可在原对话直接找到该块和回复。明确再发布后，稳定链接可再打开同一块。

动态的集合定义如下，排序依据本次发布时刻，按不可变标识打破平局。

```text
visibleFeed(reader, scope) =
  SELECT c.conversationId, b.blockId
  FROM readableConversations(reader, scope) AS c, c.blocks AS b
  WHERE b.kind = 'recap' AND b.publication.visible
  ORDER BY b.publication.publishedAtMs DESC, c.conversationId, b.blockId
```

上式是查询语义，执行时对所有候选统一排序。组织筛选只能缩小读者已能访问的对话集。**仅有组织成员身份的人看不到私群的小结、摘要、互动或计数。** 这条裁定取代原型 B12 的组织可见副本。若产品将来需要扩大受众，应先设计对话授权，不能靠复制帖子实现。一次读取得到的展示字段和版本只服务于本次渲染。作者改变正文、标签或引用后，两个入口都解析同一当前版本，原发布时间和定位不变。

### 索引、失效与恢复

**零独立存储。** 最小实现可以直接扫描。为降低反复列举的成本，daemon 只在已有对话查询对象内维护进程内、可丢弃的引用索引。无独立服务、数据库、OrgFS 清单、磁盘缓存、投影写入任务或复制协议。当前 `surface/history/records.py:42-103` 和 `conv/document.py:121-165` 是寻找可读记录的起点，不能直接用“最近会话”第一页或本机有投递的会话代替全部可读文件。

1. **建立。** 从授权层取得该主体可读的文件集合与权限代次。先订阅成员、策略、文件树和内容提交，再读取同一视图的文件快照，记录各自版本。对每份文档收集已发布小结的块 ID。有序集合只保留排序键与 `(conversationId, blockId)`，反向表按文件记录版本及其引用，便于整份替换。索引不含正文、标签、摘要、作者显示名、回复或权限副本。冷启动、身份切换或索引清空后按同一过程重建。
2. **追上变化。** 本地写或已准入的远端合并提交后才通知。按变更块重读，若事件只给文件级线索则重算这一份文件。发布插入，取消删除，编辑使当前渲染和筛选失效。新文件或新授权先读再加入。失权、离开、文件删除或绑定改变立即剔除引用，并使相关分页、角标和打开的详情失效。已发给读者的历史字节无法追回。
3. **不能只信 watch。** `store/document/operations/content.py:400-407` 注册 watch，`store/document/coordinator/remote.py:233-237,280-295` 处理远端内容变化。它们只作失效提示。扫描时合并缓冲的变化并复查权限代次与文件版本。发现版本跳变、乱序、掉事件、重连、挂起内容恢复时重读受影响文件。无法界定范围时重新枚举全体可读文件。查询前比对最新授权集合及内容版本，包括新增文档。没有足够版本证据就重新扫描，不从旧索引断言列表为空。
4. **查询。** 列表、详情、链接、筛选、计数和“与我有关”共用一个可见性谓词。逐项回源校验读权、同一文件绑定、当前发布代及版本，再从源块读内容和标签。过滤在分页之前。cursor 绑定主体、范围、过滤条件、授权版本、对话集合版本和末项完整排序键。版本不符时提示重读第一页。权限未知时不回显旧内容，内容待同步则标明结果不完整，不能给出假零值或执行已读。关闭 daemon 后没有任何动态列表需要恢复。
5. **刷新界面。** 对话或动态页订阅同一 daemon 查询的版本变化，接到失效提示按当前视图重读。若首版没有客户端推送，页面激活、重连、操作成功和前台定期刷新都走同一查询。单个副本以已准入版本为准，不承诺离线设备实时一致。加载、解码和重建在 actor 回合外执行，按读取代次提交结果。旧任务返回时若身份、权限或文件版本已变化，丢弃该结果。

## 5. 在同一块上互动

| 动作 | 事实归属与合并规则 | 在动态里看到什么 |
|---|---|---|
| 点赞 / 取消赞 | 对话文件内的独立反应关系，键为 `(blockId, principal)`，值为期望状态及操作因果版本。只能写自己的反应，写入时校验参与资格和发布代。并发相反操作建议取消优先，之后有因果依据的新赞可恢复。 | 按不同主体计数，每人最多一次。对作者按块聚合展示，赞不增加互动未读。取消发布隐藏该项。再发布同一块沿用点赞。 |
| 收藏 | 本人的通用私有书签关系指向 `(conversationId, blockId)`，只存标识，由 user-cell 在现有本人私有空间维护。 | 仅对已授权且当前发布的块过滤。失权或下架时不再展示，也不能从收藏恢复正文。 |
| 阅读新进展 | 本人的通用阅读记录存 `(conversationId, blockId, generation)`，按集合并集去重。发布者在该代视为已读。读回执必须指明实际看到的代。 | 首次发布或重发出现一个点。建议原位编辑保留已读，只显示“已编辑”。读旧代不清新代。无未读互动时才显示入口小点。 |
| 评论 / 定向回复 | 在对话中只追加一个 `message` 块。普通续写指向小结块，定向回复指向所选消息块。根引用沿同一对话追溯。来自动态的提交附期望发布代，写入点复查可见性和对话写权。若已下架，不自动转为群聊发送。 | 群聊与动态读同一个回复 ID。已有回复保留在对话中。取消发布隐藏动态入口，不能删除对话中的其他作者消息。 |
| 与我有关 | 根回复给小结作者，定向回复给被回复者，另加显式提及，排除自己。按 `(conversationId, replyBlockId, recipient)` 去重。读到该条原话时写同一份个人消息已读事实。 | 回复和提及同一人只计一次。计数优先于小点。看见摘要、进入页面或读到其他消息均不清除此条。现有仅声明的 `conversations.read.mark(throughMessageId)` 需要支持逐条并允许中间有未读。 |
| 系统铃铛 | 由 daemon 的系统事件源及个人已见序号负责。平台重新授权、设备离线、组织成员加入三类独立于对话。 | 创建、编辑、上下架、赞、收藏、回复、提及均不进入铃铛。`notifications.seen` 不改变对话阅读记录。 |

这些关系没有动态正文。个人状态复用对话阅读与书签能力，不建动态专用表。反应、回复和发布都不修改小结正文。只有具备该动作权限的主体能写相应关系，不能以“可点赞”取得整份文档的任意写权。筛选与侧栏计数以同一批已校验引用计算。来源或权限变化时连同计数一起失效。

## 6. 17 个旧声明逐项处理

现状见 `catalog/{conversations/recap,feed,notifications}/__init__.py` 末尾的 `declared_bindings`、`catalog/daemon/declared.py:191-219` 和 `tests/daemon/ipc/contracts/declared_only/test_declared_only.py:29-53,100-142`。表中行号指现行 `contract/daemon-request/openapi.json` 的 `operationId`。右栏是目标接口提案，本 PR 不改线路契约。

| 旧方法 | 行 | 决策 | 目标行为 |
|---|---:|---|---|
| `conversations.recap.status` | 39531 | 删除 | 不再有消息数量门槛、生成中状态或指定写手。用对话权限读模型展示创建入口。 |
| `conversations.recap.request` | 38957 | 替换 | `conversations.blocks.create`，允许的人或 Agent 直接写 `kind=recap`。返回已提交块。 |
| `conversations.recaps.list` | 41232 | 删除 | `conversations.history` 直接返回块，支持按类型过滤。无需另取卡片并按消息锚点拼接。 |
| `conversations.recap.tags.add` | 40147 | 替换 | `conversations.blocks.edit`，作者按期望版本修改正文、标签或来源引用。 |
| `feed.publish` | 46008 | 替换 | `conversations.blocks.setPublished` 显式设置可见或取消，只回原块引用和发布状态。 |
| `feed.list` | 44776 | 同名重定义 | 查询可见对话，返回引用与本次解析的当前块。支持来源、标签、赞过、收藏、分页和完整性。 |
| `feed.get` | 43823 | 替换 | `conversations.blocks.get` 按双 ID 读取。动态入口强制要求已发布，直接对话入口只按对话权限。 |
| `feed.like.set` | 44420 | 替换 | `conversations.blocks.like.set` 只更新调用者的反应。 |
| `feed.save.set` | 48520 | 替换 | `conversations.blocks.save.set` 只更新个人书签。 |
| `feed.read` | 46796 | 替换 | `conversations.read.mark` 接收精确块 ID，读发布项时带代次。与聊天共用个人状态。 |
| `feed.related.list` | 47547 | 同名重定义 | 从可见块的回复、提及和赞计算。以可区分的互动类型返回，赞无需伪造消息 ID。 |
| `feed.status` | 48866 | 同名重定义 | 同一视图聚合 `hasUnreadPosts` 和 `relatedUnread`。结果不完整时显式标识。 |
| `feed.replies.list` | 48011 | 替换 | `conversations.blocks.replies.list` 按根块查询原对话回复，可定位目标消息。 |
| `feed.ref.resolve` | 47149 | 删除 | GUI 解析内部引用的两个 ID，交给 `conversations.blocks.get` 执行授权与可见性检查。 |
| `notifications.list` | 54648 | 保留 | 系统事件分页。 |
| `notifications.seen` | 55174 | 保留 | 本人 `throughSeq` 单调推进。 |
| `notifications.status` | 55417 | 保留 | 只计未见系统事件。 |

合计 **删除 3、替换 8、同名重定义 3、保留 3**。旧 `recapId / anchorMessageId / recapMessageId / publishedPostId / postId / supersededBy` 模型随旧方法和旧结果一并退场。无旧参数分支、双注册、旧 ID 转译、兼容客户端或运行时迁移。系统铃铛保留契约不等于服务已经可用。

**新增或受影响的公共面**

- `conversations.recapWriters.get/set` 是 org-cell 管理对话写名单的提案。owner 读写全量集合，写入携带 `conversationId, expectedPolicyRevision, principals`。普通成员只取本人的 `canCreateRecap` 和每块可执行动作，最终以提交检查为准。用户身份、当前会话和文件绑定从可信上下文派生。
- 创建带 `conversationId, kind, body, tags, sourceBlockIds, idempotencyKey`。编辑带双 ID、`expectedRevision` 和内容变更，冲突解决指明全部父版本。发布带双 ID、`visible, expectedPublicationRevision, idempotencyKey`，发布为真时另带所见 `expectedRevision`。新建和取消时也要有确定的初始发布修订和关闭修订。发布代与内容修订独立。写入按相同请求标识恢复原结果，重复请求仍须先验权。被拒、结果待核查、版本冲突和内容待同步在 GUI 分开呈现。
- `conversations.post` 的引用对象改为块，补充动态续写的发布代约束。对话历史、详情、读取标记和定位统一使用块 ID。读取块与展示动态使用同一份内容模式，不再给 GUI 另一套可写帖子类型。`feed.list` 可按权限有效的引用批量退回解析结果，临时响应不持久化。
- 实现时同时替换 MethodSpec、`catalog/registry.py` 绑定、错误声明及示例，重新生成 OpenAPI、`gui/src/client/generated/{index,types}.ts` 和 Contract Mock 数据。同步更新 `gui/src/features/{chat,feed,notifications,chat-channels}/`、路由能力检查、引用、测试和对应术语。旧实验声明不留兼容代码。

## 7. 评审后的验收顺序

1. **存储和权限先行。** 在本地、复制、重放、快照恢复四条路径分别验证。一个文件含普通消息、系统事件和独立小结。重放无重复。列入名单的人和 Agent 各写一块，互相不能编辑。owner 也不能改他人的标签。两台设备上同一用户可改自己的块。失权后拒绝，旧 Agent 的同名替代者不能接管。
2. **合并和发布。** 以两份副本在不同顺序接收相同操作，验证版本、冲突头和最终正文相同。重放创建、并发发布、已发布后编辑、取消、旧请求迟到和重发。两处始终是同一个块，发布前后群消息数不变。历史正文与成员变更均可核对，收件确认与投递时序保持独立。
3. **视图无存储。** 重启后只凭对话文件、有效权限和个人状态重建。核对无动态文件、列表数据库或持久化的正文副本。对照逐文档扫描与增量索引的完整结果，覆盖新授权、失权、断网重连、漏事件、分页中编辑、跨组织切换和待同步。读者无权时正文、引用、计数和筛选结果均不暴露。
4. **互动与契约。** 同一 ID 在双入口各可定位一次。点赞重放、旧代阅读、回复兼提及、下架与续写竞争、系统铃铛互不串账。验证旧请求名已移除，同名方法拒绝旧结构。再做真实多账号和浏览器验收。本稿未运行这些目标用例。

## 8. 请 owner 裁定的五项

1. **单聊和多人对话由谁管理名单？** 建议群用创建者，单聊在创建共享文件时显式确定唯一 owner。身份有歧义的旧记录先只读，不能由同步先后决定。
2. **移出创建名单是否影响本人已有块？** 建议只收回创建权。仍有对话读写权的原作者继续可编辑。失去对话写权后暂停编辑，任何人不得接管。
3. **谁能发布和取消？** 建议有对话读写权的人类成员可发布，包括分享获准 Agent 写的块。发布者、作者或对话 owner 可下架。两者都不改变内容权限。
4. **发布后编辑和再次发布怎样提醒？** 建议原位编辑显示已编辑，保留已读、赞、收藏和原排序。下架后重发沿用块 ID 和引用，开启新发布代并重新提示。
5. **是否接受断网只能草拟，以及并发内容冲突需作者确认？** 建议首版接受。以当前权限下的接纳凭据确定提交，遇到并发版本保留共同版本等待作者合并，避免撤权后继续写入或静默丢稿。
