# 03　组织文件与权限

[总目录](../README.md)　[交互表](../index.html)　[双机操作](../evidence/RUN.md)　[补测方法](../evidence/REPLAY.md)

界面能看数量。文件正文、编辑和权限管理依赖命令行。

| 范围 | 操作数 | 对 | 错 | 没有 |
| --- | --- | --- | --- | --- |
| 界面合计 | 20 | 1 | 0 | 19 |
| 双机原环境 | 20 | 1 | 0 | 19 |
| 临时样本 | 0 | 0 | 0 | 0 |

下载 [交互表](../index.html) 并在浏览器中按操作编号搜索，点“查看证据”可看当次回执。AG、BG、XG、YG 为浏览器记录，AD、BD、XD、YD 为命令行、日志或独立后台查询。全大写的补测编号及来源见 [补测说明](../evidence/REPLAY.md)。同一组回执可能涉及多个动作。

## 能做

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-f01-1"></a>`F01.1` | 对 · 在组织文件页看文档数 | 切到文件页，能看各项文档数量。 | 浏览器读组织文件统计。 | 双机测试环境<br>OFILES、OSYN<br>AD00226、BD00216、BG03946、BG04101 | [#272](../evidence/REFERENCES.md#ref-272) [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |

## 该入口没有这项功能

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-f01-2"></a>`F01.2` | 没有 · 在文件页展开目录 | 点第一行没有展开，也看不到后建的目录名。 | CLI 能。A、B 用 mobe org fs ls 可列出目录与文件。 | 双机测试环境<br>AD00226、AD00225、BD00216、BG03946、BD00229、BG04101 | [#272](../evidence/REFERENCES.md#ref-272) [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f01-3"></a>`F01.3` | 没有 · 从文件页打开文件正文 | 点统计行没有发出 orgfs.read，没有正文区。 | CLI 能。B 用 org fs read 读到了 A 写的 A3301。 | 双机测试环境<br>AD00226、AD00229、AD00230、AD00232、AD00231、BD00216、BD00215、BD00218、BD00220、AD00235、BG03946、BG04101 | [#272](../evidence/REFERENCES.md#ref-272) [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f02-1"></a>`F02.1` | 没有 · 新建文件夹 | 文件页没有新建目录操作。 | CLI 能。A 检查无同名项后用 org fs mkdir 成功创建。 | 双机测试环境<br>AD00226、AD00225、AD00228、AD00227、BD00216、BG04101 | [#272](../evidence/REFERENCES.md#ref-272) [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f03-1"></a>`F03.1` | 没有 · 在界面新建文档并写入 | 文件页没有新建文档或编辑器。 | CLI 能。A 用 org fs write 写入 A3301，B 读到相同内容。 | 双机测试环境<br>AD00229、AD00230、AD00232、AD00231、BD00216、BD00215、BD00218、BD00220、AD00235、BG03946 | [#272](../evidence/REFERENCES.md#ref-272) [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f03-2"></a>`F03.2` | 没有 · 在另一台机器改同一份文件 | 页面没有可编辑的正文，不能提交修订。 | CLI 能。B 写入 B2081，A 读到相同版本和正文。 | 双机测试环境<br>AD00230、AD00232、BD00216、BD00218、BD00217、BD00220、BD00219、AD00235、AD00234、BG03946 | [#272](../evidence/REFERENCES.md#ref-272) [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f04-1"></a>`F04.1` | 没有 · 修改文件名 | 文件页没有移动或改名入口。 | CLI 能。B 用 org fs mv 改为 moved.txt，A 按新路径读回，节点 ID 不变。 | 双机测试环境<br>BD00239、BD00238、BD00241、BD00240、BD00242、BD00243、AD00271、AD00270、BG04101 | [#272](../evidence/REFERENCES.md#ref-272) [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f05-1"></a>`F05.1` | 没有 · 把文件移入回收站 | 页面没有移入回收站操作。 | CLI 能。A 对测试文件执行 org fs rm，双方 trash list 均读到该项。 | 双机测试环境<br>AD00271、AD00273、AD00272、AD00275、AD00274、BD00256、BD00255、BG04101 | [#272](../evidence/REFERENCES.md#ref-272) [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f06-1"></a>`F06.1` | 没有 · 从回收站恢复文件 | 页面没有还原按钮。 | CLI 能。B 执行 org fs trash restore，双方读到原节点、原版本和 B2081。 | 双机测试环境<br>BD00258、BD00257、BD00260、BD00259、AD00285、AD00286、AD00287、AD00288、BG04101 | [#272](../evidence/REFERENCES.md#ref-272) [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f07-1"></a>`F07.1` | 没有 · 查看工作目录和权限空间各自的访问级别 | 文件页只有数量，无法对比成员的读写级别。 | 后台能。orgfs.members 显示工作目录双方可写，ACL 空间 A 可写、B 只读。 | 双机测试环境<br>OFILES<br>AD00053、BD00030、AD00239、BD00224、BG03946、BD00230、BD00232 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-f07-2"></a>`F07.2` | 没有 · 直接在文件页写入 ACL 权限空间 | 没有文件编辑入口。 | 后台也拒绝 B 直接写入，返回 ORGFS_ACL_SPACE_EXTERNAL_MUTATION。这项保护有效。 | 双机测试环境<br>AD00053、BD00030、AD00239、BD00224、BG03946、BD00230、BD00232、BD00231 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f08-1"></a>`F08.1` | 没有 · 列出 Agent 的 ACL 授权 | 组织页没有授权列表。 | CLI 能。A 用 org acl ls 列出条目。普通成员 B 查询被 ORG_ACL_GRANT_FORBIDDEN 拒绝。 | 双机测试环境<br>BG03923、AD00242、AD00243、BD00235、BD00236、AD00249、AD00251、AD00253、AD00255 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f08-2"></a>`F08.2` | 没有 · 为指定 Agent 新增写入授权 | 没有授权操作。 | CLI 能。A 执行 org acl grant 后列表从 0 条到 1 条。未以 Agent 身份写权限数据。 | 双机测试环境<br>BG03923、AD00242、AD00243、BD00236、AD00249、AD00248、AD00251、AD00250、AD00253、AD00255 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f08-3"></a>`F08.3` | 没有 · 收回 Agent 的写入授权 | 没有撤回操作。 | CLI 能。A 执行 org acl revoke 后列表从 1 条变回 0 条。 | 双机测试环境<br>BG03923、AD00243、BD00236、AD00249、AD00251、AD00250、AD00252、AD00253、AD00255、AD00254 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f09-1"></a>`F09.1` | 没有 · 建立独立共享文件空间 | 文件页没有独立空间创建入口。 | CLI 能。A 用 org fs space create 新建了独立于组织工作目录的空间。 | 双机测试环境<br>AD00258、AD00260、AD00266、AD00268、BD00247、BD00249、BG04101 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#770](../evidence/REFERENCES.md#ref-770) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f09-2"></a>`F09.2` | 没有 · 以只读权限邀请另一位成员 | 没有选择只读并签发文件空间邀请的表单。 | CLI 能。A 执行 member invite --mode ro --no-notify。 | 双机测试环境<br>AD00260、AD00266、AD00265、AD00268、BD00247、BD00249、BG04101 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#770](../evidence/REFERENCES.md#ref-770) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f09-3"></a>`F09.3` | 没有 · 接受独立文件空间邀请 | 文件页没有加入该空间的入口。 | CLI 能。B 用 space join 加入，双方都看到只读关系。 | 双机测试环境<br>AD00260、AD00266、AD00268、BD00247、BD00246、BD00249、BG04101 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#770](../evidence/REFERENCES.md#ref-770) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f10-1"></a>`F10.1` | 没有 · 从页面查看只读成员能否读写 | 页面无法打开这份文件或查看其权限。 | CLI 验证了只读限制。B 能读 A3301，写入返回 not-a-member，A 读到的内容未变。 | 双机测试环境<br>BD00249、BD00251、BD00250、BD00253、BD00252、AD00278、AD00279、BG04101 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#770](../evidence/REFERENCES.md#ref-770) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f11-1"></a>`F11.1` | 没有 · 把同一成员从只读改为可写 | 文件页没有调整成员模式的操作。 | CLI 能。A 邀请为 rw，B 确认后写入 B2081，A 读到新内容。 | 双机测试环境<br>AD00280、AD00281、BD00264、BG04101、BD00265、BD00266、BD00268、BD00267、AD00292、AD00291 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#770](../evidence/REFERENCES.md#ref-770) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-f12-1"></a>`F12.1` | 没有 · 把在线成员改回只读 | 文件页没有降权控件。 | CLI 能。A 改回 ro，B 刷新后写入被拒，回读仍为 B2081。只测了在线降权。 | 双机测试环境<br>BG04101、AD00294、AD00293、AD00296、BD00272、BD00274、BD00273、BD00276、BD00277、BD00275 | [#617](../evidence/REFERENCES.md#ref-617) [#619](../evidence/REFERENCES.md#ref-619) [#770](../evidence/REFERENCES.md#ref-770) [#880](../evidence/REFERENCES.md#ref-880) |

## 设计来源和原编号

[该模块的原型对照](../../../../docs/design/gui-demo-audit-2026-12-11/org.md)　[原型](../../../../docs/design/gui-v4-handoff-2026-12-05/prototype/mobe-prototype-v4.html)　[交互裁定](../../../../docs/design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md)。下表保留原来组合在一起的操作目标，分解后的判断见上表。

| 原编号 | 原目标或验收问题 | 当前明细 |
| --- | --- | --- |
| F01 浏览工作目录 | 从组织文件页展开目录、查看文件内容。 | [F01.1](#op-f01-1) [F01.2](#op-f01-2) [F01.3](#op-f01-3) |
| F03 跨机写入和读取同一文件 | A 保存一份文档，B 打开并修改，A 能看到修订。 | [F01.3](#op-f01-3) [F03.1](#op-f03-1) [F03.2](#op-f03-2) |
| F02 新建文件夹 | 在工作目录里新建子目录。 | [F02.1](#op-f02-1) |
| F04 重命名与移动 | 文件改名后另一端能按新名字打开。 | [F04.1](#op-f04-1) |
| F05 移入回收站 | A 移除临时文件，B 可以在回收站看到它。 | [F05.1](#op-f05-1) |
| F06 从回收站恢复 | B 恢复文件，A 看到原文件和内容。 | [F06.1](#op-f06-1) |
| F07 区分工作目录和 ACL 空间 | 可辨认谁能改文档、谁能改权限。 | [F07.1](#op-f07-1) [F07.2](#op-f07-2) |
| F08 Agent 的 ACL 写入授权与收回 | 所有者能查看、授予并撤回指定 Agent 的权限项。 | [F08.1](#op-f08-1) [F08.2](#op-f08-2) [F08.3](#op-f08-3) |
| F09 创建并加入独立文件空间 | 建立独立共享区，只让另一位测试成员加入。 | [F09.1](#op-f09-1) [F09.2](#op-f09-2) [F09.3](#op-f09-3) |
| F10 验证只读成员 | 只读者能查看，但不能修改已经存在的文档。 | [F10.1](#op-f10-1) |
| F11 给同一位成员开放写入 | 不换账号和文档，改为可写后另一端可以修改。 | [F11.1](#op-f11-1) |
| F12 在线降回只读 | 撤回写权限后，旧内容保留且新写入被拒。 | [F12.1](#op-f12-1) |

## 命令行和后台核对方法

mobe 开头的是命令行，其余是本机后台方法和参数。模板中的变量仅代表隔离测试对象。实测结果、拒绝码和回执见上表。命令参数见交互表中对应操作的“如何核对后台”。

| 操作 | 先后顺序 | 命令或后台方法 |
| --- | --- | --- |
| [F01.2](#op-f01-2) | 两端核目录，后建目录单独查 | `mobe org fs ls "$SPACE" "$DIR" --json` |
| [F01.3](#op-f01-3) | B 读 A 的文档 | `mobe org fs read "$SPACE" "$DOC" --json` |
| [F02.1](#op-f02-1) | A 用未占用的新路径 | `mobe org fs ls "$SPACE" --json`<br>`mobe org fs mkdir "$SPACE" "$DIR" --json` |
| [F03.1](#op-f03-1) | A 写，B 用同一空间与路径读 | `mobe org fs write "$SPACE" "$DOC" A3301 --json`<br>`mobe org fs read "$SPACE" "$DOC" --json` |
| [F03.2](#op-f03-2) | B 写，A 查新版本 | `mobe org fs write "$SPACE" "$DOC" B2081 --json`<br>`mobe org fs read "$SPACE" "$DOC" --json` |
| [F04.1](#op-f04-1) | B 改名，A 读新路径，比对原节点 | `mobe org fs mv "$SPACE" "$DOC" "$MOVED" --json`<br>`mobe org fs read "$SPACE" "$MOVED" --json` |
| [F05.1](#op-f05-1) | A 只移除本轮新建文档，A 和 B 分别列回收站 | `mobe org fs rm "$SPACE" "$MOVED" --json`<br>`mobe org fs trash list "$SPACE" --json` |
| [F06.1](#op-f06-1) | B 用回收站中的原节点还原。A 和 B 都按路径读回 | `mobe org fs trash restore "$SPACE" "id:$NODE" --json`<br>`mobe org fs read "$SPACE" "$MOVED" --json` |
| [F07.1](#op-f07-1) | 逐个空间调用 orgfs.members 对照返回的 mode。下面是同一查询的命令行参数 | `mobe org fs member list "$SPACE" --json`<br>`mobe org fs member list "$ACL_SPACE" --json` |
| [F07.2](#op-f07-2) | 仅用本轮专用的权限空间和空测试路径。B 先读目录，用普通文档写入命令试写。操作返回 ORGFS_ACL_SPACE_EXTERNAL_MUTATION，未写入 | `mobe org fs ls "$ACL_SPACE" --json`<br>`mobe org fs write "$ACL_SPACE" "$TEST_PATH" "$SAMPLE" --json` |
| [F08.1](#op-f08-1) | 分别以组织所有者和普通账号调用 | `mobe org acl ls "$ORG" --json` |
| [F08.2](#op-f08-2) | A 仅使用自己的专用测试 Agent，记录前后列表 | `mobe org acl ls "$ORG" --json`<br>`mobe org acl grant "$ORG" "$AGENT" --json`<br>`mobe org acl ls "$ORG" --json` |
| [F08.3](#op-f08-3) | A 仅撤回本轮刚加的授权，核实列表回到原数 | `mobe org acl revoke "$ORG" "$AGENT" --json`<br>`mobe org acl ls "$ORG" --json` |
| [F09.1](#op-f09-1) | A 新建空白测试空间，把返回的空间编号记为 TEST_SPACE | `mobe org fs space create "$SPACE_NAME" --json` |
| [F09.2](#op-f09-2) | A 仅为 B 设只读，不发收件箱邀请 | `mobe org fs member invite "$TEST_SPACE" "$USER_B" --mode ro --no-notify --json` |
| [F09.3](#op-f09-3) | B 用同一空间编号加入，再核对成员权限 | `mobe org fs space join "$TEST_SPACE" --json`<br>`mobe org fs member list "$TEST_SPACE" --json` |
| [F10.1](#op-f10-1) | B 读、尝试写，A 核原文未变化 | `mobe org fs read "$TEST_SPACE" "$FILE" --json`<br>`mobe org fs write "$TEST_SPACE" "$FILE" "$NEW_TEXT" --json`<br>`mobe org fs read "$TEST_SPACE" "$FILE" --json` |
| [F11.1](#op-f11-1) | A 调为可写。B 确认权限后写。A 重新读取 | `mobe org fs member invite "$TEST_SPACE" "$USER_B" --mode rw --no-notify --json`<br>`mobe org fs member list "$TEST_SPACE" --json`<br>`mobe org fs write "$TEST_SPACE" "$FILE" B2081 --json`<br>`mobe org fs read "$TEST_SPACE" "$FILE" --json` |
| [F12.1](#op-f12-1) | A 降回只读，B 在线刷新后尝试另写，核对旧内容 | `mobe org fs member invite "$TEST_SPACE" "$USER_B" --mode ro --no-notify --json`<br>`mobe org fs member list "$TEST_SPACE" --json`<br>`mobe org fs write "$TEST_SPACE" "$FILE" "$NEW_TEXT" --json`<br>`mobe org fs read "$TEST_SPACE" "$FILE" --json` |
