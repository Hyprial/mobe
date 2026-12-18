# 迁移到一次性组织邀请链接

## 给新成员或已有成员的新设备发邀请

1. 组织所有者在管理设备登录，打开「组织 → 邀请 → 生成邀请链接」。网页只生成账号核验邀请，每台设备使用一条新邀请。命令行使用 `mobe org invite <org> --verify-account`。链接只私发给受邀人，最多有效一小时。等待核验时请保持管理设备在线。
2. 受邀人在新设备登录同一个身份服务。已有成员请使用原账号，打开「加入或创建组织 → 用邀请链接加入」，粘贴新链接，点「核对组织」。只有名称和完整编号都符合预期时才确认加入。当前网页无法核对 v4 链接时，取消操作并向组织所有者核实双方版本，不要退出原设备。命令行运行 `mobe org join -`，再从标准输入提供链接。不要把链接写进命令历史、工单或日志。
3. 看到「等待组织核验这台设备」时，等倒计时结束再点「再次查询」。命令行收到 `REQUEST_PENDING` 时，等待 `retryAfterMs` 指定的毫秒数，再在原设备用同一链接查询。无需开启公开申请。
4. 加入后在新设备重新打开组织列表。管理员核对设备数增加，已有成员的角色不变。老设备的列表可能稍后更新。已用过的链接不能再给另一台设备使用。

## 邀请使用旧版客户端的新成员

仅在命令行运行 `mobe org invite <org>`，把输出中的链接私下交给加入者。加入者运行 `mobe org join -`，从标准输入提供链接。签发时不会新增空间成员。首个成功兑换的设备取得目录空间的 `rw` 和 ACL 空间的 `ro` 成员资格，authority 将兑换记录绑定到该设备的派生公钥。链接最多有效一小时。

在现行 stdio v8 与对端控制协议 v2 下，兼容邀请的外层链接为 v3，但兑换阶段只在 authority 本机存储中校验并原子提交绑定与名册结果，不再通过实时回调直接写入 OrgFS。随后由 authority 的组织维护任务读取已提交的 `invite-decisions` 并对账补齐目录空间的 `rw` 与 ACL 空间的 `ro` 席位；Tailcat 兑换成功仅表示网络阶段已提交，不代表 OrgFS 席位已立即可见。配套升级与拒绝行为见 [stdio v8 升级指南](migration-sidecar-protocol-v8.md)。

## 使用组织地址申请加入

在组织的 authority 设备上，拥有邀请权限的管理员运行 `mobe org request-policy set <org> --accept`，然后用 `mobe org address <org>` 取得可公开分享的组织地址。申请方登录同一身份服务后运行 `mobe org request -`，从标准输入提供地址。成功时命令会返回加入步骤，设备取得成员资格。

如果 authority 暂时离线，`REQUEST_PENDING` 返回 `requestId` 和 `retryAfterMs`。等待指定时间后，在原设备上用同一地址再次运行申请命令。申请有效期为 24 小时。`MEMBER_CONFLICT` 表示这台设备未能通过本次核验。管理员可用 `mobe org request-policy set <org> --closed` 关闭后续申请。

## 更新客户端和脚本

先升级组织 authority 和加入方。守护进程方法 `org.invite` 接受 `{org, verifyAccount: true}`，生成 v4 核验链接。省略 `verifyAccount` 或设为 `false` 沿用 v3。两种链接均交给 `org.join`。删除 CLI 的 `--user`、请求的 `user` 字段，以及读取结果中 `user`、`member`、`aclMember` 的逻辑。`link`、`deepLink`、`command`、`invite` 和 `expiresAt` 仍可用于交付邀请。兑换后的成员资格可以通过 `orgfs.members` 查看。

## 升级前已签发的 v2 邀请

未兑换的 v2 链接在升级后作废。旧版签发时已经把指定用户写入目录和 ACL 两个空间。管理员处理前应确认原邀请尚未兑换，并确认该用户没有其他有效的成员资格；移除活跃成员会影响其访问权。未处理的旧成员行会使新的兑换返回 `MEMBER_CONFLICT`。

确认旧邀请从未兑换后，管理员运行 `mobe org remove <org> <user>`。核对组织、用户和待撤销设备列表；本场景的列表应为空。如出现设备，先核实该用户的现有成员资格。确认整名成员的移除后，检查 `orgfs.members` 中目录与 ACL 空间都已清除该用户，再运行 `mobe org invite <org>`，把新链接私下交给加入者。`--device` 用于保留成员资格，此流程省略该选项。

隔离升级实测使用 v2 authority 签发邀请，在同一份状态上重启为 v3 daemon 和 sidecar。移除前目录为 `rw`、ACL 为 `ro`、有效角色为 `member`。普通 `org.remove` 预览返回 `deviceIds: []`，确认后返回 `phase: complete`；再次读取，两空间均无该用户，有效角色为空。复现命令与参数见 [升级验收脚本](../../contract/e2e/run-org-invite-v2-removal.py)。

## 已有成员添加设备

通过组织地址申请或 v4 邀请加入时，组织保留了可核验的账号记录。原成员可用新签发的 v4 邀请登记设备，保留原席位和权限。历史 v3 首次入组的成员可能没有这份记录。此时新设备仍会收到 `MEMBER_CONFLICT`，刷新不会完成登记。请核对账号并联系组织所有者，保留原设备，勿退组或移除成员。子组织仍需满足上级组织的成员要求。详见 [KP-365](../reference/known-problems.md#kp-365-已有成员的第二台设备不能用一次性链接加入)。
