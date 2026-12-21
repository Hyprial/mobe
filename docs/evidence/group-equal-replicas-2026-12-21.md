# 群对等副本：探针结果（2026-12-21）

[设计](../design/group-equal-replicas-2026-12-21.md) · #1681

**适用范围：**小型探针，全部在内存或单个本地 SQLite 文件中运行，没有启动 daemon，没有网络。它们说明规则是否成立，不代表真实 daemon 的耗时。环境：macOS，Python 3.12，pycrdt 0.14.9，`cryptography` 的 Ed25519。机器当时负载很高（1 分钟负载 100 以上），耗时只宜比较量级。探针脚本未入库，由实现切片改写成测试。

下文 A、C 是诚实成员，B 是修改过客户端的成员。

## 1. 今天的 OrgFS 准入

直接调用真实的 `LocalOrgFs` 准入，代码为 `296a5f9522` 的 `src`。探针绕过了同步层对提供方成员身份的检查；B 本来就是成员，所以那项检查不会拦住他。

```text
1 B forges a block from=A, authors[A]                      Accepted
1 C now reads                                              {"from": "user:ann", "body": "never written by A"}
1b B writes a block, authors map untouched                 Accepted
2 A->B                                                     [('meta', 'Accepted'), ('tree', 'Accepted'), ('doc-', 'Accepted')]
2 same single change, A's bytes == B's bytes to C          True 64 64
2 owner->B                                                 [('meta', 'Accepted'), ('tree', 'Accepted'), ('doc-', 'Accepted')]
2 B now sends C one update with two writers; A's bytes in it False 98
2 value string of A's block inside merged                  True
2 joiner baseline is one update                            155 bytes, authors ['user:ann', 'user:owner']
3 B overwrites A's block                                   Accepted rewritten by B
3 delete-only: vector moved?                               False
3 B deletes A's block, delete only                         Rejected:invalid-argument vector-not-advanced True
3 B deletes A's block, clock advanced                      Accepted False
3 B deletes the authors row of A                           Rejected:protected-path authors-removed
3 delete by client 11 == delete by client 22 (no deleter)  True 000105010001
4 B can emit as another client id                          True
4 C gets one, two                                          Accepted Accepted
4 owner gets two, one                                      Accepted Accepted
4 sync both ways                                           [('doc-', 'Accepted')] [('doc-', 'Accepted')]
4 vectors equal / C reads / owner reads                    True variant one / variant two
5a diff with one bad entry                                 Rejected:invalid-argument blocks-format ['root']
5a next diff, still from C's vector                        Rejected:invalid-argument blocks-format ['root']
5a A's change straight from A                              Accepted ['fromA', 'root']
5a B deletes its bad entry, then diff                      Accepted ['fromA', 'good1', 'good2', 'root']
9 B adds eve to the space members, addedBy=user:bob        Rejected:not-owner  False
9 B adds eve to the space members, addedBy=user:owner      Accepted True
9 control: C lists before                                  ['g.0123456789abcdef0123456789abcdef.blocks']
9 B marks the group file deleted, author=A                 Accepted C still lists []
9 invite into the owner home                               OrgFsError invalid-argument invalid-argument: owner home admits only its owner
12 client ids A used for 3 writes, a remote update between each 1 ids [1, 1, 1]
12 the id is A's; B writes on under it                     True Accepted Accepted
12 after 3 full syncs both ways                            variant one / variant two pending () ()
12 A's next honest write reaches C?                        ('doc-', 'Accepted') None
```

## 2. 签名应当覆盖什么（pycrdt 文件方案）

内容相同、状态向量相同、甚至完整导出相同，都不足以保证作者的下一次写入能到达：

```text
1 junk+delete under A's id                   content same=True vector same=False full-update same=False reloaded-update same=False
2 ids of m0 and m1 swapped                   content same=True vector same=True full-update same=False reloaded-update same=False
2 A deletes m0 -> A has ['m1'] | C has ['m0']
2 recovery: fresh Doc from A ['m1'] content same True
3 honest replicas with a different full update: 0/300; after reload into a fresh Doc: 0/300
4 junk+delete under B's own id               content same=True vector same=False full-update same=False reloaded-update same=False
5 delete-only for A's future clock           content same=True vector same=True full-update same=True reloaded-update same=True
5 A's next write on C: None | pending kept in update: True
```

用已验证的字节在草稿文档上重建，再比对哈希，六种攻击全部无效：

```text
junk under A's id            naive: full-hash check passes=False later equal to A=False | rebuild: adopted=False later equal to A=True
junk under B's id            naive: full-hash check passes=False later equal to A=True  | rebuild: adopted=False later equal to A=True
future delete                naive: full-hash check passes=True  later equal to A=False | rebuild: adopted=True  later equal to A=True
swapped ids (first contact)  naive: full-hash check passes=False later equal to A=False | rebuild: adopted=False later equal to A=True
rewrite                      naive: full-hash check passes=False later equal to A=False | rebuild: adopted=False later equal to A=True
delete                       naive: full-hash check passes=False later equal to A=True  | rebuild: adopted=False later equal to A=True
poisoned after full resync: {'m0': 'hello'} | refetched into a fresh Doc: {'m1': 'next', 'm0': 'hello'}
honest deltas refused: 0 in 200 runs
rebuild cost, 100 blocks of 700 B (71 kB): 0.1 ms
rebuild cost, 1000 blocks of 700 B (717 kB): 0.7 ms
rebuild cost, 5000 blocks of 700 B (3593 kB): 4.3 ms
```

## 3. 签名日志

```text
-- the six attacks; B has A's bytes but not A's key. Last column: A's next honest entry on C
1 junk+delete in A's log               ['refused']                  A's text intact=True  next=accepted
2 same under B's own id, claiming A    ['accepted']                 A's text intact=True  next=accepted
3 future delete                        ['accepted']                 A's text intact=True  next=accepted
4 swapped numbers                      ['refused', 'refused']       A's text intact=True  next=accepted
5 rewrite A's text                     ['refused', 'accepted']      A's text intact=True  next=accepted
6 delete A's text                      ['accepted']                 A's text intact=True  next=accepted
-- gaps, withholding, forks
gap: B relays a4 without a3: waiting | waiting 1 | then a3 from anyone: accepted | waiting 0
withheld tail: C has 1 of 4, knows it only from A or another holder; tips differ: True
same number twice: both orders equal: True | fork seen at [3] [3] | both kept: True
writer restored from backup at 2, writes 3 again: nothing lost: ['after restore', 'bye', 'four', 'hello', 'three'] | fork at [3]
replay of a1 into another group: refused
-- the same entries inside a shared pycrdt map (what today's space sync would carry)
A's next entry reaches C through the container: False
-- convergence: 3 writers, random partial relays, duplicates, any order, restores
runs not converged: 0/60; honest entries refused: 0
-- cost of one new 700 B message, by history
history   100: write+sign 0.030 ms, verify+accept 0.080 ms, sent 905 B; first load of everything 38 ms
history  1000: write+sign 0.029 ms, verify+accept 0.078 ms, sent 906 B; first load of everything 129 ms
history  5000: write+sign 0.029 ms, verify+accept 0.079 ms, sent 906 B; first load of everything 763 ms
```

以上探针每台设备只有一份日志，哈希包含签名，并且最后把每个条目都交给每个副本。设计后来改为每次授权一份日志、哈希只含头。签名、防篡改和耗时的结论不受影响；收敛以第 5 节为准。

## 4. 移除的截止方式与本地写入

设计采用按编号截止。它挡不住下面第二行里从旧编号另开的分支，这是明确不防的情形（设计 §1.4）。

```text
orders tried 120, distinct results: 1
cut-off by number: ('b1', 'b2', 'b3', 'back-dated on a new branch')
cut-off by hash:   ('b1', 'b2', 'b3')
C holds only b1 when the removal arrives: [] | cut-off entry missing -> C knows it must still fetch b2,b3
after fetching: ['b1', 'b2', 'b3']
creator restored before the removal, both branches kept; members in all 24 orders: {('D',)}
synchronous=FULL   history    100: append median 0.15 ms, slowest 2.34 ms; read tip 0.03 ms
synchronous=FULL   history  10000: append median 0.11 ms, slowest 1.77 ms; read tip 0.01 ms
synchronous=FULL   history 100000: append median 0.08 ms, slowest 0.45 ms; read tip 0.01 ms
synchronous=NORMAL history    100: append median 0.05 ms, slowest 1.79 ms; read tip 0.02 ms
synchronous=NORMAL history  10000: append median 0.03 ms, slowest 0.64 ms; read tip 0.01 ms
synchronous=NORMAL history 100000: append median 0.05 ms, slowest 1.42 ms; read tip 0.01 ms
```

以上写入没有开 `fullfsync`。在 macOS 上另测了它，以及 S 值加上群阶的变形签名：

```text
signature with S+L refused
load [9, 13, 22]
fullfsync=0: append median 0.06 ms, slowest 1.76 ms
fullfsync=1: append median 4.79 ms, slowest 9.78 ms
```

## 5. 只有普通故障时的收敛

规则是设计的 §4.4 和 §4.5：每份日志写最后编号，逐条判断；旧创建公钥的条目一直有效。4 台设备，每轮 60 步，随机组合：丢页、截断、成员和创建设备从备份恢复、换创建公钥、没有数据的新机器、一名成员在大部分时间离线、移除、重新入群。最后各设备只与创建设备同步。没有攻击者。探针直接比较条目集合，没有真实的分页请求、签名、加密和正文。

`union`：旧创建公钥一直有效。`cut`：换公钥时给旧公钥设截止。最后一项是「当前成员仍持有、却已不起作用的移除」。

```text
-- the creator device takes its own management entries only from devices it lists as members
seed 5001 [('C', 3, False, 'C', ['B'])] creator sees {'A': 2, 'B': 3, 'D': 5}
[union] 1000 runs from seed 5000: replicas differ in 0 runs; removals a current member still held that are no longer in force: 1; events {'removed': 2235, 're-joined': 1219, 'member restored': 200, 'creator: new machine, no data': 116, 'creator: old backup + new key': 206}
-- it takes them from any device of the organisation (the design)
[union] 1000 runs from seed 5000: replicas differ in 0 runs; removals a current member still held that are no longer in force: 0; events {'removed': 2245, 're-joined': 1250, 'member restored': 205, 'creator: old backup + new key': 198, 'creator: new machine, no data': 113}
[union] 1000 runs from seed 0: replicas differ in 0 runs; removals a current member still held that are no longer in force: 0; events {'removed': 2273, 'member restored': 194, 're-joined': 1271, 'creator: old backup + new key': 175, 'creator: new machine, no data': 109}
-- the same, but a key change cuts off the old creator key
[cut] 1000 runs from seed 0: replicas differ in 0 runs; removals a current member still held that are no longer in force: 8; events {'removed': 2273, 'member restored': 196, 're-joined': 1270, 'creator: old backup + new key': 175, 'creator: new machine, no data': 108}
```

第一组丢失的那一次移除，唯一知道它的设备是在备份之后才重新入群的，所以恢复后的创建设备不认得它。

**较早的规则。**上一版设计按末端哈希截止，带有暂存、取代截止和补写关闭，并经过带「已有位置」的分页请求。4000 轮的结果一致，脚本输出在提交 `be2ef6e80e` 的本节。其中 2000 轮苛刻情形有 105 次「已显示的条目消失后又恢复」。当时写的依据是另外抽查的 1000 轮，这个依据不对；后来对这 105 次本身逐一归类（种子 2000 至 3999，61 + 37 + 7），全部出现在被移除、后来又重新入群的设备上。这些规则已从设计中删除。
