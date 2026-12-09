# OrgFS 已安装准入描述的归属

状态：记录已定条款与已提交代码的事实，不新增决定。2026-12-07。
关联：引入 `SpaceAdmissionSnapshot` 的同一组提交（分支 `feat/orgfs-admission-snapshots`）。

下文的“描述”指一个空间的已安装准入描述 `SpaceAdmissionSnapshot`。代码位置只写模块路径和函数名；
`replicated_spaces/` 是 `src/mobe/core/edge/adapters/storage/replicated_spaces/` 的简写。

## 谁能安装

- 唯一的安装入口是本机 OrgFS 门面上的 `StateSpaces.install_admission_snapshot`
  （`replicated_spaces/document/coordinator/spaces.py`）。它是状态命令，在门面的状态线程上执行，
  参数类型由 `StateDispatch` 核对（`replicated_spaces/document/coordinator/host.py`）。
  提交是 CAS：`expected_version` 必须等于当前已安装的版本（未安装时为 `None`），新版本必须更大，
  描述的 `member_revision` 必须等于当前已提交名册的修订；否则返回 `stale-write`。
- 只有本机门面绑定的主体、且它是该空间已提交的 owner 时才能安装（`require_space_owner`）。
  已有描述时，还要求原描述的 owner 就是这个主体。普通成员不能给自己安装。
- 描述里的 `owner` 字段只与已提交空间的 owner 比对，不能证明调用者身份；调用者身份只取门面绑定的主体。
  比对不符返回 `not-owner`。
- 描述只从本机状态读取（`DocRegistry` 打开空间时调用 `load_snapshot`，
  `replicated_spaces/document/coordinator/registry.py`），不读复制文档。因此不能通过复制正文或元数据来设置策略。
- 这不是新的 Daemon Request 入口：`install_admission_snapshot` 目前没有应用层调用方，
  钉住测试 `tests/daemon/orgfs/policy_install/test_dormant.py` 记录了这一状态。

## 描述的形状与约束

- 形状定义在 `src/mobe/core/runtime/ports/storage.py`：
  - `SpaceAdmissionSnapshot`：`space_id`、`owner`、`version`、`member_revision`、成员访问模式 `members`（`ro` / `rw`），
    以及下面两张表。`digest` 覆盖全部字段。
  - `SpaceProtectedDocument`：对一份现存受保护正文的 `(path, node_id, doc_id, authors)` 声明。
  - `SpaceProtectedSection`：对一个受保护段根目录的声明（`root_path`、`root_node_id`、`root_author`、`authors`），
    限制其下各文档的写入者。
- 可声明的段根只有 `DECLARABLE_SECTION_ROOTS` 中列出的目录，目前只有 `SERVICE_GRANTS_ROOT`
  （`directory/service-grants`，对应 service grant 段）。两者在 `src/mobe/kernel/impl/contracts/section_roots.py`
  定义一次，由 `mobe.kernel` 再导出；段根声明由 `ProtectionPolicy.valid_section` 核对
  （`replicated_spaces/membership/policy.py`），要求根作者是 owner，且原有规则允许它。
- 提交时在同一空间命令里核对（`StateSpaces._validate_admission_bindings`）：
  - 正文声明：节点存在且未删除、是文档、`doc_id` 与路径一致，原有受保护规则有效，稳定 ID 规则通过
    （`ProtectionPolicy.identity_error`），且每个声明作者都已被原有规则允许。
  - 段根声明：根目录已存在时，节点 ID 必须一致且必须是目录。
  - 任何一项不符都返回 `protected-path`，原因 `invalid-admission-binding`。
  - 描述里的成员必须是已提交名册中的在册成员；声明为 `rw` 的成员在名册中也必须是 `rw`，否则返回 `not-a-member`。
    描述只能收窄、不能扩大已提交的成员权限。
- 声明只求交：`ProtectionPolicy.allows` 在原有规则允许之外，再要求作者在声明的作者集合中。旧作者权限不会被扩大。
- 作者集合为空时没有任何作者能通过，等于冻结该文档或该段的写入；读取不受影响。
- 已声明的段根位置上，非目录节点的写入以 `section-root-kind` 拒绝（`ProtectionPolicy.section_root_error`）。

## 存放与生命周期

- 描述存放在每个空间的本机状态里，不在复制文档里：
  - 文件状态：`FileStateStore.load_admission` / `replace_admission` 读写空间状态目录下的 `admission.json`
    （`replicated_spaces/state/files.py`），写入先写临时文件并 fsync，再改名并 fsync 目录。
  - 内存状态：`MemoryStateStore.load_admission` / `replace_admission`（`replicated_spaces/state/memory.py`）。
  - 两者都实现 `AdmissionState`（`replicated_spaces/membership/snapshot/__init__.py`），都经同一个 CAS 安装入口写入。
- 编码由 `encode_snapshot` 产生，内容为 schema、描述和摘要；`load_snapshot` 读回时核对空间和摘要，不符即报错。
- 一次安装是整份替换，要么全成，要么全不成：存储写入失败时，从存储重读当前描述；重读也失败时把该空间的 `DocRegistry` 标记为 `broken`；
  安装返回 `unavailable`（原因 `admission-commit-unknown`）。只有写入成功后，内存中的描述才更新。
- 本地版本和摘要只是安装回执，用来在回复丢失后确认本机装的是哪一份（`SpaceAdmissionSnapshot.digest`）。
  它们不是线路字段，不证明本轮同步成功，也不表示远端的当前状态。
- 描述过期时停写、可读：描述的 owner 或 `member_revision` 与当前已提交名册不符时，`write_refusal` 返回
  `unavailable`（`replicated_spaces/membership/snapshot/__init__.py`）。本地写因此被拒，远端更新进入等待；读取路径不检查描述。

## 执行

- 本地写：`StateSpaces._ensure_writable` 经 `_admission_write_refusal` 检查当前作者；
  `StateSpaces._write_view` 把描述的正文和段声明交给 `ProtectionPolicy.from_view`，在原有 `ProtectionPolicy` 上叠加同一限制；
  `StateSpaces._check_row_write` 另查段根类型。
- 远端 staged 写：`StateRemote.apply_remote`（`replicated_spaces/document/coordinator/remote.py`）在已安装描述时，
  先由独立的写入者检查确定整份候选的写入者，再用同一限制判定：
  - 写入者检查是注入的 `RemoteWriterVerifier`（`LocalOrgFs` 的构造参数 `remote_writer_verifier`），
    输入为 `RemoteCandidate`；它必须是本机有界查询，不能把帧里自报的作者当作写入者。
  - 判定由 `ResultStateAdmission.admit` 带上 `verified_writer` 和描述的两张表执行（`replicated_spaces/membership/admission.py`）；
    meta 文档只接受 owner 写入。
  - 失败关闭：没有注入 verifier、描述的 owner 与空间 owner 不符、verifier 给不出写入者、或描述已过期时，
    返回 `Pending("authority")`，不接受也不缓存为拒绝。
  - 同步拉取把 `authority` 等待的文档留在优先队列里，并计入指标 `authorityPending`
    （`SyncPullMixin._apply_reply`，`replicated_spaces/sync/pull.py`）。
  - 旧的拒绝缓存只在未安装描述时使用。
- 未安装描述时（`DocRegistry.admission_snapshot` 为 `None`），本地写和远端更新都走原有准入路径，行为与描述出现之前相同。
  这就是当前的休眠状态，由 `tests/daemon/orgfs/policy_install/test_dormant.py` 钉住。

## 范围截止（未交付）

- 安装者 `_install_replica_admission_snapshot` 和应用层接线在后续 PR；在此之前没有生产路径会安装描述。
- 未交付：跨机策略投递与验证、向普通成员副本安全安装、混合增量的独立作者证据、原生与真实跨机验收。
  当前产品没有可装配的 `RemoteWriterVerifier`，所以一旦安装描述，远端更新会一直停在 `Pending("authority")`。
- 不能可靠提供上述证据时，部署结论为 BLOCKED。
