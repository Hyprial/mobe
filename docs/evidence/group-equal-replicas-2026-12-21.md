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

## 5. 经过请求和分页的同步

每次授权一份日志，没有等待区。每一轮随机组合：丢页、截断、分支、恢复备份、移除后写入 30 条、重新入群、关闭设备公钥、创建公钥换两次，并有一名成员在大部分时间离线。每台设备按自己的成员表决定向谁提供、从谁接收；被移除的设备只得到管理日志。最后所有设备只与创建设备同步，比较当前成员。探针用条目哈希代表签名，没有加密、正文和数量上限。

「harsh」另外加上：创建设备恢复旧备份后换公钥，每名在线成员只有三成会答复；移除时截止点名的条目只有创建设备收到，随后有一半的机会丢失；被移除的设备不再连接。

`replaced` 是取代截止的次数，`reissued` 是补写关闭的次数。

```text
-- normal: cut-off judged at once
seeds 0..999; events {'forks': 592, 'removed': 2575, 'rotated': 1903, 'keyend': 795, 'flood': 77250, 'creator_restored': 117, 'replaced': 0, 'reissued': 0}
entry sets differ: 124; member lists or counted entries differ: 124; entries written after removal that count, in runs where the creator was not restored: 0; first bad seed 6
runs where a current member still waits for a named entry at the end: 114; entries inside a cut-off when it was written 3426, of these not counted at the end (creator not restored): 0
closures a current member had seen that are not in force at the end: 0; shown entries that vanished although they count at the end: 418
entries received twice: 772, entries held in total: 97919
-- normal: held until every named entry is here, but display follows the count
seeds 0..999; events {'forks': 596, 'removed': 2576, 'rotated': 1904, 'keyend': 805, 'flood': 77280, 'creator_restored': 114, 'replaced': 0, 'reissued': 0}
entry sets differ: 0; member lists or counted entries differ: 0; entries written after removal that count, in runs where the creator was not restored: 0; first bad seed None
runs where a current member still waits for a named entry at the end: 0; entries inside a cut-off when it was written 3474, of these not counted at the end (creator not restored): 0
closures a current member had seen that are not in force at the end: 0; shown entries that vanished although they count at the end: 327
entries received twice: 998, entries held in total: 103232
-- normal: held, shown entries stay shown
seeds 0..999; events {'forks': 596, 'removed': 2576, 'rotated': 1904, 'keyend': 805, 'flood': 77280, 'creator_restored': 114, 'replaced': 0, 'reissued': 0}
entry sets differ: 0; member lists or counted entries differ: 0; entries written after removal that count, in runs where the creator was not restored: 0; first bad seed None
runs where a current member still waits for a named entry at the end: 0; entries inside a cut-off when it was written 3474, of these not counted at the end (creator not restored): 0
closures a current member had seen that are not in force at the end: 0; shown entries that vanished although they count at the end: 0
entries received twice: 998, entries held in total: 103232
seeds 1000..1999; events {'forks': 574, 'removed': 2615, 'rotated': 1909, 'keyend': 793, 'flood': 78450, 'creator_restored': 100, 'replaced': 0, 'reissued': 0}
entry sets differ: 0; member lists or counted entries differ: 0; entries written after removal that count, in runs where the creator was not restored: 0; first bad seed None
runs where a current member still waits for a named entry at the end: 0; entries inside a cut-off when it was written 3490, of these not counted at the end (creator not restored): 0
closures a current member had seen that are not in force at the end: 0; shown entries that vanished although they count at the end: 0
entries received twice: 1279, entries held in total: 102865
-- harsh, a lost closure is not re-issued
seeds 3000..3999; events {'forks': 581, 'removed': 2653, 'rotated': 1905, 'keyend': 774, 'flood': 79590, 'creator_restored': 1653, 'replaced': 48, 'reissued': 0}
entry sets differ: 0; member lists or counted entries differ: 0; entries written after removal that count, in runs where the creator was not restored: 0; first bad seed None
runs where a current member still waits for a named entry at the end: 0; entries inside a cut-off when it was written 5904, of these not counted at the end (creator not restored): 0
closures a current member had seen that are not in force at the end: 107; shown entries that vanished although they count at the end: 44
entries received twice: 19644, entries held in total: 126132
-- harsh, all rules
seeds 2000..2999; events {'forks': 624, 'removed': 2550, 'rotated': 1900, 'keyend': 781, 'flood': 76500, 'creator_restored': 1597, 'replaced': 40, 'reissued': 50}
entry sets differ: 0; member lists or counted entries differ: 0; entries written after removal that count, in runs where the creator was not restored: 0; first bad seed None
runs where a current member still waits for a named entry at the end: 0; entries inside a cut-off when it was written 5856, of these not counted at the end (creator not restored): 0
closures a current member had seen that are not in force at the end: 0; shown entries that vanished although they count at the end: 61
entries received twice: 17631, entries held in total: 124149
seeds 3000..3999; events {'forks': 584, 'removed': 2653, 'rotated': 1905, 'keyend': 774, 'flood': 79590, 'creator_restored': 1654, 'replaced': 48, 'reissued': 46}
entry sets differ: 0; member lists or counted entries differ: 0; entries written after removal that count, in runs where the creator was not restored: 0; first bad seed None
runs where a current member still waits for a named entry at the end: 0; entries inside a cut-off when it was written 5905, of these not counted at the end (creator not restored): 0
closures a current member had seen that are not in force at the end: 0; shown entries that vanished although they count at the end: 44
entries received twice: 19548, entries held in total: 125081
```

单独构造的情形一：创建设备移除 B 之后恢复了更早的备份，截止点名的条目只剩已被移除的 B 持有。这个探针早于「取代截止」和「继续显示」两条规则，末行的结果已由情形二改变。

```text
-- named entry held only by the removed device B
without fetch by hash:            A (still waiting, B's 3 messages counted, later entries stored) = (1, 0, 0), C = (1, 0, 0), member lists equal: True ['A', 'C']
fetch by hash from any device:    A (still waiting, B's 3 messages counted, later entries stored) = (0, 3, 0), C = (0, 3, 0), member lists equal: True ['A', 'C']
B is gone for good:               A (still waiting, B's 3 messages counted, later entries stored) = (1, 0, 0), C = (1, 0, 0), member lists equal: True ['A', 'C']
```

单独构造的情形二：取代截止、丢失的关闭、伪造的关闭。

```text
1 C shows 90 of B's messages; the removal arrives, the 3 named last entries do not: shown 90 | new entries withheld: True
  the creator then loses the 3 entries, B has no channel: counted on A, C: 0 0 | still shown on C: 90
  after a replacing cut-off: counted on A, C: 90 90 | still waiting: 0 0 | members: ['A', 'C'] ['A', 'C']
2 closure of a stolen key lost at a creator key change, not re-issued: earlier messages 5 of 5, entries by the closed key that count 4 of 4
2 closure of a stolen key lost at a creator key change, re-issued:     earlier messages 5 of 5, entries by the closed key that count 0 of 4
3 closure forged with the stolen creator key, naming no entries, copied as written:               B's 5 messages that still count 0 0 | members ['A', 'C']
3 closure forged with the stolen creator key, naming no entries, cut-off never deletes counted:   B's 5 messages that still count 5 5 | members ['A', 'C']
```
