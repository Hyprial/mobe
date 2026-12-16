# Zenoh ACL 与 OrgFS 的职责边界

## 1. 分层与权威

| 层／机制 | 负责什么 |
| --- | --- |
| Tailnet / sidecar | 网络成员身份、固定 authority、lease 与设备连通；不从 OrgFS 邀请反推网络准入 |
| Zenoh 传输 ACL | 根据可信连接身份、操作、网络资源标识，允许或拒绝访问 |
| mobe 通用授权机制 | 可信主体模式、资源、动作的匹配，以及可复用的规则表示和判定接口 |
| OrgFS | space／文档／blob 的保存、复制和资源映射，包括授权声明的持久化 |

原生 Zenoh ACL 与 mobe 主体授权不能混作一个概念。原生规则用 `subjects`、`rules`、`policies` 等配置表达；连接身份不自动等于同一 daemon 中每个 agent 的完整地址。多个 agent 共用连接时，上层必须提供可信的主体归属，不能仅对请求自报的地址匹配成功就认为身份可信。

OrgFS 提供可信的 space／资源映射，通用机制据此执行访问控制。目前 `orgfs_blob` key 含 digest，并不天然携带完整 space 或 actor 业务上下文；不能仅凭 payload 自报的 `spaceId` 推定授权。文档／manifest 的内容校验及写入后的处理仍归上层。

建立顺序仍为 **tailnet → Zenoh → OrgFS**。OrgFS 中的邀请用于建立通信后的业务检查，不能成为恢复 tailnet 准入的前置。如果上层策略需要转成传输规则，应有明确的装载、生效和撤销机制；写入一份 JSON 不自动改变运行中的权限，也不应形成两份可独立修改的授权真值。

## 2. 主体匹配

- 主体模式无论多宽，都只对本条 `resource`／`action` 授权，不因此取得其他 host 或其他操作的权限。
- “正则／通配”描述匹配能力，不表示已选定任意正则引擎。地址规范化、分段、转义、通配符跨度和完整匹配须在通用契约中定义；不能把 Zenoh key-expression 语法直接当作 agent 地址语法。

## 3. 工作与验收归属

| 工作项 | 归属及处置 |
| --- | --- |
| 设备／连接可信身份、已有凭据存储和客户端、R2 有边界的 authority／adapter／本 home 恢复 | 保留原凭据／通用机制范围；本讨论不删掉已完成组件或未完成 A 验证 |
| 通用主体／资源／动作匹配、规则装载与访问控制执行、公共接口和机制测试 | zenoh-acl／通用授权机制；实际模块接线 owner 由 R&D 明确 |
| OrgFS space／资源映射、文档／blob 内容和持久化语义 | OrgFS 层，消费通用访问控制 |

原生 ACL 参考 [Zenoh Access Control](https://zenoh.io/docs/manual/access-control/)（2026-10-28 查阅）：官方配置变更需重启实例生效，OrgFS 新增邀请不等于原生 ACL 已自动热更新。本轮不决定新的下发或重启方案。
