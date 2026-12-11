# org-cell 与 user-cell 的 OrgFS 权限边界

状态：已定方向，实施中（2026-12-09）。供各线自查：user-cell 线在提交前对照本页，CI 用第 4 节的检查强制执行。
`org.request` 与设备密钥绑定另见 `docs/design/org-request-and-cell-permission-boundary-2026-12-09.md`（PR #512）。

与 [Org Cell 目标设计](org-cell-2026-12-03.md)的分工：本页只管 org-cell／user-cell 的 OrgFS 权限边界与 CI 门，冲突时以本页为准；组织共享空间、Storage Port 与迁移顺序以目标设计为准。

## 1. owner 裁定（2026-12-09）

- org-cell 与 user-cell 的边界全部收归到“对 OrgFS 的操作”上：**org-cell 管谁有权写，user-cell 管怎么写**。
- 没有加入任何组织的用户，逻辑上有一个以自己为 owner 的“个人伪组织”，对自己创建的 OrgFS 空间拥有全部权限。它不一定在实现里出现。
- 为这条边界建立 CI 检查，避免两条线在权限上打架。

## 2. 分工

| | org-cell：谁有权写 | user-cell：怎么写 |
|---|---|---|
| 负责 | 成员表（加入、移除、模式 `ro`/`rw`）；角色（owner/admin/member）；受保护段的归属与允许的作者；准入快照；Tailcat 成员 | 在已被授权的范围内读写内容，例如自己名下的 service grant 文档；使用本人的登录凭据与设备密钥 |
| 方法 | `org.request`、`org.invite`、`org.remove`、`org.leave`，以及准入快照的安装 | `orgfs.read`、`orgfs.write`、`orgfs.mkdir`、`orgfs.move`、`orgfs.remove`（删除节点）等内容操作 |
| 执行点 | 规则写进 OrgFS 的 meta 文档与 ACL 空间，由 OrgFS 存储层在本地写入和远端准入时强制执行 | 只调用 OrgFS 的读写接口，不写成员表、角色或策略 |

**两层方法的关系：**

`orgfs.invite` / `orgfs.remove_member` 是 OrgFS 层的原语，只改一个空间 meta 文档里的成员表（CRDT 文档），调用方必须是该空间的 owner。

`org.invite` / `org.remove` 是组织层的流程。以 `org.invite` 为例：
1. 按组织角色校验调用方（owner 或 admin）；
2. 向 Tailcat 申请入网邀请；
3. 通过 OrgFS 原语，给组织的目录空间和 ACL 空间各写一行成员；
4. 记录邀请；
5. 生成加入链接。

两层不重复：组织层建立在原语之上。

## 3. 规则

1. **组织空间只由组织层管成员。** 对已经绑定到某个组织的空间（该组织的目录空间或 ACL 空间），`orgfs.invite` / `orgfs.remove_member` 必须拒绝，并给出如实的错误码，提示改用 `org.invite` / `org.remove`。否则会产生绕过 org-cell 的成员：它有 OrgFS 成员行，却没有 Tailcat 成员身份和邀请记录。
   实现（2026-12-09 裁定）：守卫在 daemon 的 `orgfs.*` 入口（`orgfs_bridge`）。目录空间（含子组织的目录空间）返回新码 `ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG`，data 为 `{method, org, use}`，`use` 是 `org.invite` 或 `org.remove`；ACL 空间保留原有的 `ORGFS_ACL_SPACE_EXTERNAL_MUTATION`。组织层自己经 OrgFS facade 改成员，不经过这个入口，不受影响。
2. **个人空间由原语管。** 用户自己创建、没有绑定到任何组织的空间，就是“个人伪组织”的空间，`orgfs.invite` / `orgfs.remove_member` 照常可用。
3. **user-cell 代码不写权限。** user cell 的源码（第 4 节列出的范围）不调用、也不导入任何写成员、写角色、写准入策略的接口。需要权限时，由 org-cell 授予；user-cell 只使用。
4. **受保护段的作者规则由 org 声明，由 OrgFS 执行。** user-cell 只写自己名下的段，不另造作者校验。

## 4. CI：`scripts/ci/check_cell_permission_boundary.py`

- **扫描范围：** `src/mobe/core/domain/cells/kinds/user/**`，加上只服务于 user cell 的 app/edge 模块。清单写在脚本里，只能扩大。
- **禁止调用的接口：** OrgFS facade 的 `invite`、`remove_member`、`install_admission_snapshot`；org policy 的 `update_roles`；org network service 的 `invite` / `remove`。
- **禁止导入的模块：** 实现上述接口的 org 模块。
- **判定方式：** 基于 AST，区分注释和字符串。
- **负对照：** 至少覆盖“新加一处调用”和“新加一处导入”，都必须报错。
- **基线为 0。** 若 dev 上已有违规，先列出，交 owner 决定，不得自行建立基线。实测：dev `d8e919b31d` 上 0 处违规，脚本没有基线文件。
- **扫描范围现值：** `kinds/user/**`、`core/app/user_key`、`core/edge/adapters/storage/user_delivery`、`core/edge/adapters/transport/user_delivery`。
- **规则细节：** `remove` 这个名字太常见（列表、集合、路径），只在接收者的点分名含 `network` 时算违规。字符串只在作为调用参数、且是被禁的 daemon 方法名（`org.invite`、`org.remove`、`orgfs.invite`、`orgfs.remove_member`）或被禁模块名时才算。
- **负对照在脚本内：** 每次运行先跑内置负对照（新加调用、新加导入、按方法名派发、别名引用、动态导入等），有一条没报出就失败，规则失效时门不会静默变绿。
- **接入：** PR static 与 nightly-static 的模块边界检查入口均执行本检查。

## 5. 自查方法（各线提交前）

```
uv run --no-project --python 3.12 python scripts/ci/check_cell_permission_boundary.py
```

另外再问自己一句：这次改动是在决定“谁能写”，还是在执行“怎么写”？如果是前者，而改动不在 org-cell 里，就越界了，应该找 org-cell 线提供入口。
