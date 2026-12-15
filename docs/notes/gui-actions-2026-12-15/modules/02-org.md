# 02　组织与成员

[总目录](../README.md)　[交互表](../index.html)　[双机操作](../evidence/RUN.md)　[补测方法](../evidence/REPLAY.md)

不同账号可以用邀请加入。同账号换机用邀请会报冲突，用组织地址申请能加入。名册需要刷新。

| 范围 | 操作数 | 对 | 错 | 没有 |
| --- | --- | --- | --- | --- |
| 界面合计 | 49 | 35 | 11 | 3 |
| 双机原环境 | 47 | 33 | 11 | 3 |
| 临时样本 | 2 | 2 | 0 | 0 |

下载 [交互表](../index.html) 并在浏览器中按操作编号搜索，点“查看证据”可看当次回执。AG、BG、XG、YG 为浏览器记录，AD、BD、XD、YD 为命令行、日志或独立后台查询。全大写的补测编号及来源见 [补测说明](../evidence/REPLAY.md)。同一组回执可能涉及多个动作。

## 能做

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-o01-1"></a>`O01.1` | 对 · 拦住非法组织名 | 填入带空格的 Bad Name，界面给出校验提示。 | 没有发 org.create 请求，合法名称能提交。 | 双机测试环境<br>OSYN<br>AG01431、AG01442 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#867](../evidence/REFERENCES.md#ref-867) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o02-1"></a>`O02.1` | 对 · 创建可邀请他人的组织 | A 从组织选择器创建，9.84 秒后进入管理页。 | org.create 200。A 的角色为 owner，组织为 active。 | 双机测试环境<br>ORG1A<br>AG01391、AG01432、AG01442、AG01513、AD00049 | [#569](../evidence/REFERENCES.md#ref-569) [#604](../evidence/REFERENCES.md#ref-604) [#877](../evidence/REFERENCES.md#ref-877) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o03-1"></a>`O03.1` | 对 · 切换当前浏览的组织 | 在 X 选择另一组织，按钮与页标题随之改变。 | 这次改变的是页面选择，org.list 的 current 没有改变。 | 双机测试环境<br>SELECT2、ORG2X<br>AD00049、BD00026、AD00073、BD00050、AD00223、BD00213 | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#867](../evidence/REFERENCES.md#ref-867) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o04-1"></a>`O04.1` | 对 · 生成一次性邀请链接 | A 点邀请，确认前无签发，确认后得到链接，关掉回执后链接隐藏。 | org.invite 200。B 实际使用了此次生成的链接。 | 双机测试环境<br>AG01511、AG01513、AG01535、BG00431 | [#527](../evidence/REFERENCES.md#ref-527) [#604](../evidence/REFERENCES.md#ref-604) [#867](../evidence/REFERENCES.md#ref-867) [#877](../evidence/REFERENCES.md#ref-877) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-o05-1"></a>`O05.1` | 对 · 另一账号用邀请链接加入 | B 粘贴链接并提交，22.61 秒后加入。双方能查到彼此。 | org.join 200。orgfs.members 两端同一空间、2 位成员、2 台设备。 | 双机测试环境<br>ORG1A、ORG1B<br>BG00431、BG00456、BG00511、AD00053、BD00030 | [#527](../evidence/REFERENCES.md#ref-527) [#604](../evidence/REFERENCES.md#ref-604) [#615](../evidence/REFERENCES.md#ref-615) [#864](../evidence/REFERENCES.md#ref-864) [#867](../evidence/REFERENCES.md#ref-867) [#877](../evidence/REFERENCES.md#ref-877) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o06-1"></a>`O06.1` | 对 · 拦住旧版组织地址 | B 在申请加入页输入旧地址，显示错误。 | 前端拦截，未向后台提交申请。 | 双机测试环境<br>BG00384、BG00456 | [#867](../evidence/REFERENCES.md#ref-867) [#868](../evidence/REFERENCES.md#ref-868) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-o07-1"></a>`O07.1` | 对 · 关闭申请后阻止获取地址 | A 在关闭申请的组织点“显示组织地址”，没有返回可用地址。 | org.address 500，业务码 ORG_REQUESTS_CLOSED。打开申请后的对照见“组织地址”。 | 双机测试环境<br>AG01727、AG01744 | [#867](../evidence/REFERENCES.md#ref-867) [#868](../evidence/REFERENCES.md#ref-868) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-o08-2"></a>`O08.2` | 对 · 手动刷新后找回新增成员 | A 整页重载，名册出现两位成员。 | 与两端后台名册一致。 | 双机测试环境<br>BG00511、BG00514、AG01655、AG01679、AD00053、BD00030、AG01819 | [#569](../evidence/REFERENCES.md#ref-569) [#604](../evidence/REFERENCES.md#ref-604) [#700](../evidence/REFERENCES.md#ref-700) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-o09-1"></a>`O09.1` | 对 · 限制普通成员签发邀请 | B 能看名册，邀请页说明仅所有者可以邀请，没有生成按钮。 | B 的角色为 member，A 的角色为 owner。这里只验证界面权限。 | 双机测试环境<br>ORG1B<br>AG01513、AD00049、BD00026、BG00514、BG04011 | [#604](../evidence/REFERENCES.md#ref-604) [#867](../evidence/REFERENCES.md#ref-867) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o10-1"></a>`O10.1` | 对 · 查看组织内在线机器 | 进入组织 → 机器，能看到两台在线设备。 | org.list 两端均读到 2 台设备。 | 双机测试环境<br>OMA、ORG1A、ORG1B<br>AD00053、BD00030、BG03923、BG03969 | [#272](../evidence/REFERENCES.md#ref-272) [#864](../evidence/REFERENCES.md#ref-864) [#869](../evidence/REFERENCES.md#ref-869) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-1"></a>`O11.1` | 对 · 普通成员查看空的子组织列表 | 创建前，B 点“子组织”，看到了空列表。普通成员没有创建按钮。 | 两端先查同一父组织。A 是所有者，B 是普通成员。 | 双机测试环境<br>ORGSTARTA、ORGSTARTB、ORGNOWA、ORGNOWB、SUBZEROA、SUBZEROB<br>BD00026、BG04011 | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-2"></a>`O11.2` | 对 · 所有者打开新建子组织表单 | A 点管理 → 子组织 → 新建，出现名称输入框。 | 表单打开时没有新建。另一次实际提交结果见 O11.6。 | 双机测试环境<br>OSUBOPEN、SUBFORM<br>BD00026、BG04011 | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-3"></a>`O11.3` | 对 · 所有者创建子组织并在父级列表找到它 | 临时样本在管理页提交，父级出现对应行，能打开详情。 | 隔离 daemon 配测试组织注册服务，org.create 200。 | 独立临时样本<br>OSYN | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-4"></a>`O11.4` | 对 · 确认名称后删除临时子组织 | 预览阶段确认按钮禁用，填对名称后能删除，列表项消失。 | 隔离样本的 org.delete 分别返回 pending-confirmation 和 complete。 | 独立临时样本<br>OSYN | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-5"></a>`O11.5` | 对 · 普通成员从父组织进入已加入的子组织 | B 从父级点“子组织”，列表有一个可点的子组织，点进去标题与新建的名称一致，成员页显示 2 人。 | B 在同一个子空间的角色为 member，orgfs.members 也有 2 人。 | 双机测试环境<br>SUBFROMPARENT、SUBFROMORG、SUBENTER、SUBPANELB、SUBTOTALB | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-6"></a>`O11.6` | 对 · 在真实测试组织下创建子组织 | A 在父组织管理页提交名称，新行出现，点击能查看详情并进入新子组织。 | org.create 200，created 和 initialized 为真。org.list 中 parent 指向测试父级，新空间初始只有 A 这台设备。 | 双机测试环境<br>ACCOUNTNOWA、ACCOUNTNOWB、SUBFORM、SUBCREATE、SUBROW、SUBSELECT、SUBCHECKA | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-7"></a>`O11.7` | 对 · 新子组织只显示给已加入的人 | A 创建后，已是父级成员的 B 刷新，列表仍为空。B 单独加入后才看到这条记录。 | 接受邀请前 A 的 org.list 有子组织，B 的没有。加入后 B 的 parent 与 A 相同。 | 双机测试环境<br>SUBNOTYET、SUBCHECKA、SUBCHECKB、SUBMEMBERB、SUBFROMORG | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-8"></a>`O11.8` | 对 · 所有者给子组织单独生成邀请 | A 进入子组织签发了一条 v3 邀请并关闭回执，B 用该邀请加入。 | org.invite 200。回执只记类型、目标摘要和结果，不含链接。 | 双机测试环境<br>SUBSELECT、SUBINVITE、SUBJOIN | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-9"></a>`O11.9` | 对 · 另一账号接受子组织邀请 | B 通过加入表单提交，弹窗关闭，进入新子组织。两端各读到同一子空间，A 为所有者，B 为成员。 | org.join 200，两端 org.list 都显示 2 台设备，orgfs.members 都有 2 人。 | 双机测试环境<br>SUBFORMB、SUBJOIN、SUBMEMBERA、SUBMEMBERB、SUBTOTALA、SUBTOTALB | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-10"></a>`O11.10` | 对 · 区分普通成员与所有者的子组织管理入口 | A 能看见编辑组织和邀请成员，B 同页没有这两个操作。 | 两端角色与页面一致。未冒用所有者身份提交请求。 | 双机测试环境<br>SUBPANELA、SUBPANELB、SUBTOTALA、SUBTOTALB | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o11-12"></a>`O11.12` | 对 · 重新加载网页后显示新加入的子组织成员 | A 刷新整个网页，从父组织重新点进子组织，成员数从 1 变成 2。最后两端均回到父组织成员页。 | 刷新重新请求 orgfs.members，返回 200，页面人数与两台机器上查到的人数一致。 | 双机测试环境<br>SUBREOPENA、SUBREFRESHA、SUBTOTALA、SUBTOTALB、SUBBACKA、SUBBACKB | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#569](../evidence/REFERENCES.md#ref-569) [#604](../evidence/REFERENCES.md#ref-604) [#700](../evidence/REFERENCES.md#ref-700) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v07-1"></a>`V07.1` | 对 · 在较慢的链路上创建第二个组织 | B 只提交一次。整页重载后能找到第二个组织。 | org.list 已记录新空间，B 是 owner。 | 双机测试环境<br>ORG1B<br>BG08117、BG08128、BG08160、BD00418、BG08180、BG08230、BD00425 | [#867](../evidence/REFERENCES.md#ref-867) [#877](../evidence/REFERENCES.md#ref-877) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v08-1"></a>`V08.1` | 对 · 打开组织申请 | B 在管理页打开申请，能生成地址。 | org.network 的 acceptRequests 从 false 变为 true。 | 双机测试环境<br>BD00425、BG08256、BG08277、BD00433、BG09271、BG09301、BG09319、BD00460、BG09360、BG09390 | [#867](../evidence/REFERENCES.md#ref-867) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v08-2"></a>`V08.2` | 对 · 再次关闭组织申请 | B 办完入组后关闭申请，成员仍有两位。 | acceptRequests 从 true 恢复为 false。 | 双机测试环境<br>BD00425、BG08256、BG08277、BD00433、BG09271、BG09301、BG09319、BD00460、BG09360、BG09390 | [#867](../evidence/REFERENCES.md#ref-867) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v09-1"></a>`V09.1` | 对 · 取得有效组织地址 | B 开启申请后显示组织地址，A 填入的字符串摘要相同。 | org.address 200。 | 双机测试环境<br>BG09047、BG09048、BG09064、AG09686、AG09687、AG09713、AG09756 | [#867](../evidence/REFERENCES.md#ref-867) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v09-2"></a>`V09.2` | 对 · 通过组织地址提交申请 | A 等待约 23 秒后，页面显示已提交及再次查询入口。 | org.request 500，明确返回 REQUEST_PENDING。此时还没加入。 | 双机测试环境<br>BG09047、BG09048、BG09064、AG09686、AG09687、AG09713、AG09756 | [#867](../evidence/REFERENCES.md#ref-867) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v10-1"></a>`V10.1` | 对 · 再次查询同一申请并完成加入 | A 点一次“再次查询”，约 41 秒后四步完成，新旧组织都可见。 | 复用同一请求体，org.request 200。两端 orgfs.members 均有两人。 | 双机测试环境<br>ORG1A、ORG1B<br>AG09757、BD00452、AD00390、AG09803、AG09836、AG09954、AG09955 | [#867](../evidence/REFERENCES.md#ref-867) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v05-1"></a>`V05.1` | 对 · 同账号换设备后至少有一个已有组织自动出现 | 空环境登录后无需再点申请。Y 出现 1 个，X 出现 2 个。两边都少了组织，见 V13.1。 | Y 从可服务到首项加入约 57 秒，X 约 62 秒。 | 双机测试环境<br>ORG1X、ORG1Y<br>YG00001、YD00010、XG00420、XD00028、XD00032、YD00020、YD00023、XD00043、XD00044、XD00047、YD00027 | [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v13-4"></a>`V13.4` | 对 · 打开新组织的申请开关并查看组织地址 | A 在组织的成员页点“编辑组织”，在基本信息里打开申请，再点“显示组织地址”。页面展示了可供申请的地址。 | org.request_policy.set 200，独立查询从关闭变为开启。org.address 200，回执仅保留地址摘要。 | 双机测试环境<br>REACTION、REPANEL、REBEFORE、REON、REVERIFIED、READDR | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |
| <a name="op-v13-5"></a>`V13.5` | 对 · 用组织地址发出申请，看到等待和再次查询入口 | Y 从“加入或创建组织”进入“申请加入”，粘贴刚生成的地址。约 15 秒后显示等待，倒计时 5 秒后可再次查询。此时还没进组。 | 首次 org.request 返回 HTTP 500 和 REQUEST_PENDING。界面识别了等待状态。A 此时只有 1 台设备，Y 还没有目标组织。 | 双机测试环境<br>READDRFORM、READDR、REAPPLY、REAFTER、REHELD | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |
| <a name="op-v13-6"></a>`V13.6` | 对 · 点“再次查询”完成同账号第二台机器入组 | Y 等待倒计时结束，点一次“再次查询”，约 13 秒后可点“完成”，进入 A 新建的组织。没有换账号或再发邀请。 | 同一地址摘要，第二次 org.request 200，joined 为真。两端读回同一空间 f5db24fb18c9。 | 双机测试环境<br>REAPPLY、RECHECK、REPOLLCHECK、REJOINEDA、REJOINEDY、REDONE | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |
| <a name="op-v13-7"></a>`V13.7` | 对 · 同账号的两台机器共用一个成员身份 | Y 进入新组织，在“成员”看到 1 人，在“机器”看到 2 台。没有多出第二个成员。 | 两端查到的成员都是 owner。A 是授权设备，Y 不是。独立查询均为 1 人、2 台设备。 | 双机测试环境<br>REJOINEDA、REJOINEDY、REPOLLCHECK、REMACHINEY、REFINALA、REFINALY | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |
| <a name="op-v13-9"></a>`V13.9` | 对 · 重载网页后核对两台机器 | A 和 Y 整页重载，分别打开同一组织的成员页和机器页。两边都显示 1 人、2 台机器。 | 重载后页面与两端独立查询一致。 | 双机测试环境<br>REREADA、REREADY、REFINALA、REFINALY | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |
| <a name="op-v13-10"></a>`V13.10` | 对 · 关闭申请，阻止另一台机器再取地址 | A 关闭新组织的申请。Y 在原窗口点击“显示组织地址”，没有取到地址。 | A 的 org.request_policy.set 200，两端查到开关为关。Y 的 org.address 返回 500、ORG_REQUESTS_CLOSED。 | 双机测试环境<br>REOFF、REPOLICYCHECK、REPOLICYY、REYREAD、REFINISHA、REFINISHY | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |
| <a name="op-v13-13"></a>`V13.13` | 对 · 重载两端后显示“已关闭”并隐藏旧地址 | A 和 Y 重载后重新进入基本信息，开关都显示“已关闭”，都不再展示先前的地址。 | 两端都保留 1 人和 2 台设备。退出测试页面后没有残留弹窗。 | 双机测试环境<br>REPOSTA、REPOSTY、REREADA、REREADY、REFINISHA、REFINISHY、REFINALA、REFINALY | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |

## 操作失败或返回错误结果

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-o08-1"></a>`O08.1` | 错 · 邀请成功后名册自动增加成员 | B 已看到两人，A 等待并重选仍只看到一人。 | 两台机器的 orgfs.members 已经都是 2 人，A 的界面没及时更新。 | 双机测试环境<br>BG00511、BG00514、AG01655、AG01679、AD00053、BD00030、AG01819 | [#569](../evidence/REFERENCES.md#ref-569) [#604](../evidence/REFERENCES.md#ref-604) [#700](../evidence/REFERENCES.md#ref-700) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-o11-11"></a>`O11.11` | 错 · 新成员加入后，所有者原窗口显示最新子组织名册 | B 加入后约 4 分钟，B 看见 2 人，A 点击成员只见自己。A 切到概览再切回、从邀请成员入口重进，始终是 1 人。 | 两个后台都是 2 人。A 切页没有再发 orgfs.members 请求，问题出现在页面更新。 | 双机测试环境<br>SUBJOIN、SUBTOTALA、SUBTOTALB、SUBPANELA、SUBPANELB、SUBLATEA、SUBRETABA、SUBREOPENA | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#569](../evidence/REFERENCES.md#ref-569) [#604](../evidence/REFERENCES.md#ref-604) [#700](../evidence/REFERENCES.md#ref-700) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v07-2"></a>`V07.2` | 错 · 创建完成后即时显示成功 | 组织已经建成，创建页面没有显示成功。关掉弹窗再开，仍找不到刚建的组织。 | 组织已经创建，页面没有确认终态。没有重复点击。 | 双机测试环境<br>BG08117、BG08128、BG08160、BD00418、BG08180、BG08230、BD00425 | [#867](../evidence/REFERENCES.md#ref-867) [#877](../evidence/REFERENCES.md#ref-877) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v08-3"></a>`V08.3` | 错 · 申请开关即时显示真实状态 | 开启和关闭都已生效，页面两次都没确认。整页重载才显示实际值。 | 两次写入实际均生效。 | 双机测试环境<br>BD00425、BG08256、BG08277、BD00433、BG09271、BG09301、BG09319、BD00460、BG09360、BG09390 | [#867](../evidence/REFERENCES.md#ref-867) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v06-1"></a>`V06.1` | 错 · 自动加入后首设页自己显示组织 | 后台已加入，页面还在显示“加入或创建”，整页刷新后才出现组织。 | 首设页最后取得的 org.list 是 0 条，刷新后分别为 1 和 2 条。 | 双机测试环境<br>YD00019、YG00490、YG00525、XD00039、XG00712、XG00731、XD00043、XG00814 | [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v13-1"></a>`V13.1` | 错 · 在新设备找齐原设备上的全部组织 | 新增测试组织前，同一账号换机对照。A 有 3 个，Y 有 1 个。B 有 3 个，X 有 2 个。原来两人共用的第一个组织在两份新环境都没出现。 | 授权约 3 小时后按空间摘要逐个比对，两个新环境都没有 67a9ba40b1d6。原设备上仍存在。 | 双机测试环境<br>SESSIONA、SESSIONB、SESSIONX、SESSIONY、ORG1A、ORG1B、ORG1X、ORG1Y<br>BD00399、AD00349、YD00023、XD00043、XD00044、XG00814、XD00047、YD00027 | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-v13-2"></a>`V13.2` | 错 · 用一次性邀请把同一账号的第二台机器接入新组织 | A 新建一个独立组织并生成邀请。Y 登录同一账号，提交链接后被告知“当前账号已经是该组织的成员”。Y 仍进不去。另一账号接受邀请能加入，见 O11.9。 | 两台的账号摘要相同。org.create 和 org.invite 均为 200，org.join 返回 500、MEMBER_CONFLICT。这种邀请不能用来增加同一成员的设备。 | 双机测试环境<br>DEVSEATA、DEVSEATY、REINITA、REINITY、RESTARTA、RENEW、RESTATEA、RESTATEY、RETAB、RELINKFORM、RELINK、REUSE、REDENIED | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |
| <a name="op-v13-3"></a>`V13.3` | 错 · 按成员冲突提示刷新列表找到这个组织 | Y 按“请刷新组织列表核对成员状态”的提示重载。列表中仍找不到这个组织。 | org.list 成功返回。A 有这个组织、仅 1 台设备，Y 的列表里没有。 | 双机测试环境<br>REDENIED、REDENYA、REDENYY、REREFRESH | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |
| <a name="op-v13-8"></a>`V13.8` | 错 · 第二台机器入组后，原窗口显示两台机器 | Y 已看到 2 台。A 原窗口切到“机器”仍只见 1 台。 | 两端 org.list 已经都报 2 台，A 页面切到机器页时没有更新这份列表。 | 双机测试环境<br>REJOINEDA、REJOINEDY、REMACHINEA、REMACHINEY | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |
| <a name="op-v13-11"></a>`V13.11` | 错 · 关申请后另一台机器显示“已关闭” | A 已关闭，Y 打开编辑页仍显示“已开启”。Y 点“显示组织地址”被拒绝后，开关仍显示“已开启”。 | Y 独立查询的值已经为关，org.address 也明确返回 ORG_REQUESTS_CLOSED。错在界面显示。 | 双机测试环境<br>REOFF、REYEDIT、REPOLICYY、RELATEY、REYREAD | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |
| <a name="op-v13-12"></a>`V13.12` | 错 · 关闭申请后在当前页收起先前显示的地址 | A 的开关已变为“已关闭”，约 35 秒后原页还显示同一个旧地址。离开页面才消失。 | 地址摘要与开启时一致。另一台机器不能再取地址。这条只说明旧值留在界面，不能据此认定旧地址仍能用。 | 双机测试环境<br>READDR、REOFF、REHIDE、REYREAD | [#866](../evidence/REFERENCES.md#ref-866) [#881](../evidence/REFERENCES.md#ref-881) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#865](../evidence/REFERENCES.md#ref-865) [#888](../evidence/REFERENCES.md#ref-888) |

## 该入口没有这项功能

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-o03-2"></a>`O03.2` | 没有 · 用组织选择器设定后台默认组织 | 切换后再整页刷新，没有保留刚选的组织。 | CLI 可以。两端执行 mobe org use 后，org.list 的 current 变为 true。 | 双机测试环境<br>OXRELOAD、ORG2X、ORG1A、ORG1B<br>AD00049、BD00026、AD00073、BD00050、AD00223、BD00213 | [#272](../evidence/REFERENCES.md#ref-272) [#619](../evidence/REFERENCES.md#ref-619) [#867](../evidence/REFERENCES.md#ref-867) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o10-2"></a>`O10.2` | 没有 · 在机器页看实际直连或中继路径 | 六个页签没有拓扑页，机器页不显示直连、中继或 DERP。 | 两机查询 org.network，能读到映射、拨号和中继配置，返回的数据没有标出该次通信走直连还是中继。 | 双机测试环境<br>OMA、ORGTABS、NETPATHA、NETPATHB<br>AD00053、BD00030、BG03923、BG03969 | [#272](../evidence/REFERENCES.md#ref-272) [#864](../evidence/REFERENCES.md#ref-864) [#869](../evidence/REFERENCES.md#ref-869) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-o10-3"></a>`O10.3` | 没有 · 打开组织统计页 | 概览、成员、子组织、机器、文件、邀请之外没有统计页签。 | 当前真实数据模式不提供这个页签，未找到同等完整统计命令。 | 双机测试环境<br>OMA、ORGTABS<br>AD00053、BD00030、BG03923、BG03969 | [#272](../evidence/REFERENCES.md#ref-272) [#864](../evidence/REFERENCES.md#ref-864) [#869](../evidence/REFERENCES.md#ref-869) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |

## 设计来源和原编号

[该模块的原型对照](../../../../docs/design/gui-demo-audit-2026-12-11/org.md)　[原型](../../../../docs/design/gui-v4-handoff-2026-12-05/prototype/mobe-prototype-v4.html)　[交互裁定](../../../../docs/design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md)。下表保留原来组合在一起的操作目标，分解后的判断见上表。

| 原编号 | 原目标或验收问题 | 当前明细 |
| --- | --- | --- |
| O01 创建组织时校验名称 | 告知非法名称，避免创建脏数据。 | [O01.1](#op-o01-1) |
| O02 创建全新测试组织 | 从组织选择器建一个可邀请他人的独立组织。 | [O02.1](#op-o02-1) |
| O03 组织切换与默认组织 | 选择工作的组织，明确这个选择对其他入口的影响。 | [O03.1](#op-o03-1) [O03.2](#op-o03-2) |
| O04 签发邀请链接 | 组织所有者确认目标组织后生成一次邀请。 | [O04.1](#op-o04-1) |
| O05 使用邀请加入已有组织 | B 用另一个身份兑换，双方可以读到相同成员关系。 | [O05.1](#op-o05-1) |
| O06 旧组织地址的拒绝 | 首选受支持的邀请或地址，对旧地址给出清晰拒绝。 | [O06.1](#op-o06-1) |
| O07 关闭申请时查看地址 | 未开放申请时不给出可用申请地址。 | [O07.1](#op-o07-1) |
| O08 成员名单自动刷新 | B 加入后，A 的成员页能及时看到新增成员。 | [O08.1](#op-o08-1) [O08.2](#op-o08-2) [O11.11](#op-o11-11) [O11.12](#op-o11-12) |
| O09 普通成员邀请权限 | 可看成员名册，不能越权签发邀请。 | [O09.1](#op-o09-1) |
| O10 机器列表与拓扑 | 识别同一组织的设备、在线和连接状态。 | [O10.1](#op-o10-1) [O10.2](#op-o10-2) [O10.3](#op-o10-3) |
| O11 成员查看子组织 | 已加入的子组织可以从当前组织进入。 | [O11.1](#op-o11-1) [O11.2](#op-o11-2) [O11.3](#op-o11-3) [O11.4](#op-o11-4) [O11.5](#op-o11-5) [O11.6](#op-o11-6) [O11.7](#op-o11-7) [O11.8](#op-o11-8) [O11.9](#op-o11-9) [O11.10](#op-o11-10) [O11.11](#op-o11-11) [O11.12](#op-o11-12) |
| V07 慢网络下创建组织的最终结果 | 提交后能确认是否已建好，避免再次创建。 | [V07.1](#op-v07-1) [V07.2](#op-v07-2) |
| V08 组织是否接受申请的开关 | 组织管理员能知道当前真实准入策略。 | [V08.1](#op-v08-1) [V08.2](#op-v08-2) [V08.3](#op-v08-3) |
| V09 通过组织地址申请加入 | 另一账号用组织地址提交申请，等待时能辨别当前状态。 | [V09.1](#op-v09-1) [V09.2](#op-v09-2) |
| V10 继续原申请并独立核对成员 | 用同一地址续查，入组完成后两边都能确认。 | [V10.1](#op-v10-1) |
| V05 后台准入和登录分开完成 | 有组织申请在等时仍能登录，后台继续处理。 | [V05.1](#op-v05-1) |
| V06 自动入组后原页面发现组织 | 后台入组完成后，工作区应呈现新组织。 | [V06.1](#op-v06-1) |
| V13 原有各组织是否全部恢复 | 新设备应能找回当前账号应参与的组织，避免重复创建。 | [V13.1](#op-v13-1) [V13.2](#op-v13-2) [V13.3](#op-v13-3) [V13.4](#op-v13-4) [V13.5](#op-v13-5) [V13.6](#op-v13-6) [V13.7](#op-v13-7) [V13.8](#op-v13-8) [V13.9](#op-v13-9) [V13.10](#op-v13-10) [V13.11](#op-v13-11) [V13.12](#op-v13-12) [V13.13](#op-v13-13) |

## 命令行和后台核对方法

mobe 开头的是命令行，其余是本机后台方法和参数。模板中的变量仅代表隔离测试对象。实测结果、拒绝码和回执见上表。命令参数见交互表中对应操作的“如何核对后台”。

| 操作 | 先后顺序 | 命令或后台方法 |
| --- | --- | --- |
| [O03.2](#op-o03-2) | A、B 分别做，核对后台默认组织 | `mobe org use "$ORG" --json`<br>`mobe org list --json` |

## 关联的设计场景

| 来源 | 操作预期 | 验收点 |
| --- | --- | --- |
| [J01](../../../../docs/design/user-journey/member-agent-handoff.yaml#L32) 进入同一个组织后，能否加入同一评审群 | Alice 创建 Acme，创建“设计评审群”，把本机已能回答请求的 Research 加入群。小周接受组织邀请。Alice 在群内点击“添加成员”，搜索并勾选小周，再点击“确定”。 | 小周接受邀请后，Acme 已有成员的“最近会话”自动出现小周的私聊条目。Alice 可以在原群继续操作。勾选后，“已选”区显示小周，群成员表仍不变。点击“确定”后，小周能打开同一个群。 |
