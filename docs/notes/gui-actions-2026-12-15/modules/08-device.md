# 08　设备、代理与模型

[总目录](../README.md)　[交互表](../index.html)　[双机操作](../evidence/RUN.md)　[补测方法](../evidence/REPLAY.md)

本机诊断和测试 Key 增删可用。个人设备列表、页面重启服务和版本历史都没有开放。

| 范围 | 操作数 | 对 | 错 | 没有 |
| --- | --- | --- | --- | --- |
| 界面合计 | 24 | 18 | 2 | 4 |
| 双机原环境 | 18 | 12 | 2 | 4 |
| 临时样本 | 6 | 6 | 0 | 0 |

下载 [交互表](../index.html) 并在浏览器中按操作编号搜索，点“查看证据”可看当次回执。AG、BG、XG、YG 为浏览器记录，AD、BD、XD、YD 为命令行、日志或独立后台查询。全大写的补测编号及来源见 [补测说明](../evidence/REPLAY.md)。同一组回执可能涉及多个动作。

## 能做

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-e01-1"></a>`E01.1` | 对 · 查看本机版本与运行实例 | A 打开设备 → 本机设置，刷新后能看到版本和一个运行中的 Agent。 | daemon.status 两次 200。 | 双机测试环境<br>AG04239、AG04341、AG04466、AG04467 | [#272](../evidence/REFERENCES.md#ref-272) [#509](../evidence/REFERENCES.md#ref-509) [#609](../evidence/REFERENCES.md#ref-609) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e03-1"></a>`E03.1` | 对 · 打开并刷新运行诊断 | A 进入运行诊断，刷新显示新快照。 | top.snapshot 两次 200。 | 双机测试环境<br>AG04349、AG04350、AG04381、AG04383、AG04386、AG04389 | [#509](../evidence/REFERENCES.md#ref-509) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e03-2"></a>`E03.2` | 对 · 翻到日志第二页 | A 在诊断界面点击翻页，成功进入第 2 页。 | log.page 三次 200。原始日志不随报告导出。 | 双机测试环境<br>AG04349、AG04350、AG04381、AG04383、AG04386、AG04389 | [#509](../evidence/REFERENCES.md#ref-509) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e04-1"></a>`E04.1` | 对 · 查看服务更新计划 | A 打开服务更新并刷新，能读取计划。 | autoupdate.status 200。未在此入口触发升级。 | 双机测试环境<br>AG04393、AG04442、AG04444、AG04448 | [#509](../evidence/REFERENCES.md#ref-509) [#609](../evidence/REFERENCES.md#ref-609) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e04-2"></a>`E04.2` | 对 · 查看迁移状态 | A 打开迁移记录，刷新成功。 | upgrade.steps.status 200。 | 双机测试环境<br>AG04393、AG04442、AG04444、AG04448 | [#509](../evidence/REFERENCES.md#ref-509) [#609](../evidence/REFERENCES.md#ref-609) [#617](../evidence/REFERENCES.md#ref-617) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e08-1"></a>`E08.1` | 对 · 登录前检测代理问题 | X 在登录前打开网络代理，自动模式提示检测到无效代理。 | 测试时登录请求两次返回 IDENTITY_SOURCE_UNAVAILABLE。 | 双机测试环境<br>XG00009、XG00333、XG00380、XG00426、XG00428、XG00429、XG00446 | [#754](../evidence/REFERENCES.md#ref-754) [#798](../evidence/REFERENCES.md#ref-798) [#809](../evidence/REFERENCES.md#ref-809) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-e08-3"></a>`E08.3` | 对 · 只在测试环境关闭代理并重新打开授权页 | X 保存关闭代理后再次登录，约 7.4 秒打开批准页，随后登录成功。 | daemon.proxy.set 200，auth.login.begin 200。期间重启过测试进程，未将现象归结为单一原因。 | 双机测试环境<br>SESSIONX<br>XG00001、XG00009、XG00306、XG00333、XG00380、XG00420、XG00426、XG00428、XG00429、XG00446 | [#754](../evidence/REFERENCES.md#ref-754) [#798](../evidence/REFERENCES.md#ref-798) [#809](../evidence/REFERENCES.md#ref-809) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-e09-1"></a>`E09.1` | 对 · 查看服务商目录和已有 Key | B 打开模型服务商，点测试项，能看到一个已配置的 Key、没有订阅。 | user.provider.catalog、list 都为 200。实际配置只有一项。 | 双机测试环境<br>BG03247、BG03248、BG03266、BG03289、BD00188、BD00201 | [#558](../evidence/REFERENCES.md#ref-558) [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e10-1"></a>`E10.1` | 对 · 拦住空 Key | 在添加页留空提交，停留在原表单。 | 两次检查均未发起登录请求。 | 双机测试环境<br>KEYLAB<br>BG03450、BG03493、BD00201 | [#558](../evidence/REFERENCES.md#ref-558) [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-e10-2"></a>`E10.2` | 对 · 为本地测试服务商保存第一条 Key | Linux 独立临时网关，使用无真实权限的测试串。通过界面保存后能重新列出 1 条。 | user.provider.login 200，后台从 0 个服务商到 1 个、1 条 Key。这里测保存，不测上游鉴权。 | 独立临时样本<br>KEYLAB | [#558](../evidence/REFERENCES.md#ref-558) [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-e10-3"></a>`E10.3` | 对 · 给同一服务商追加一条 Key | 再次填写并保存，服务商仍为 1 个，Key 变成 2 条。 | 第二次 user.provider.login 200，独立 list 数量为 2。 | 独立临时样本<br>KEYLAB | [#558](../evidence/REFERENCES.md#ref-558) [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-e10-4"></a>`E10.4` | 对 · 隐藏已保存 Key 的完整值 | 保存后检查页面与独立查询返回值，两者均不含完整测试串。 | 对两次写入都核对了 domRedacted 和 redacted。 | 独立临时样本<br>KEYLAB | [#558](../evidence/REFERENCES.md#ref-558) [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-e10-5"></a>`E10.5` | 对 · 取消删除保留原 Key | 点删除再取消，仍为 2 条。 | 独立 list 读回 2，没有发注销。 | 独立临时样本<br>KEYLAB | [#558](../evidence/REFERENCES.md#ref-558) [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-e10-6"></a>`E10.6` | 对 · 确认删除一条 Key | 选中其中一条并确认删除，仍留另一条。 | user.provider.logout 200，独立 list 数量从 2 变 1。 | 独立临时样本<br>KEYLAB | [#558](../evidence/REFERENCES.md#ref-558) [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-e12-1"></a>`E12.1` | 对 · 在网关 0.1.6098 停用服务商 | 只更新 B 的测试网关。点击关闭，进入已停用列表。 | user.provider.setEnabled 200，独立读回 false。 | 双机测试环境<br>BG03682、BG03688、BD00199、BG03704、BG03711、BD00201 | [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e12-2"></a>`E12.2` | 对 · 重新启用已停用的服务商 | B 从已停用列表恢复同一项。 | setEnabled 200，读回 true，原 Key 也启用。 | 双机测试环境<br>BG03682、BG03688、BD00199、BG03704、BG03711、BD00201 | [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e13-1"></a>`E13.1` | 对 · 保护正在使用的唯一 Key | B 尝试单独停用正在用的唯一 Key，提示冲突，开关保持开启。 | 409 MODEL_CONFIGURATION_CONFLICT，读回服务商与该 Key 均启用。 | 双机测试环境<br>BG03726、BG03730、BD00203、BG03776 | [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e14-1"></a>`E14.1` | 对 · 进入订阅登录页后返回 | Linux 在订阅选项点入，看到“开始登录”，开始前返回，没发起授权。 | 本次退出前后未新增登录请求。只验证登录前返回。 | 独立临时样本<br>KEYLAB | [#272](../evidence/REFERENCES.md#ref-272) [#558](../evidence/REFERENCES.md#ref-558) [#617](../evidence/REFERENCES.md#ref-617) [#883](../evidence/REFERENCES.md#ref-883) |

## 操作失败或返回错误结果

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-e08-2"></a>`E08.2` | 错 · 授权页根本打不开时给出可继续的重试 | 屏幕一直提示等待授权，无页面可批。再点登录只出现 pending，隔离进程重启后仍复现。 | auth.login.begin 两次 500，第一次操作没有 verification 信息。 | 双机测试环境<br>XG00009、XG00154、XG00155、XD00005、XG00333、XG00380、XG00426、XG00428、XG00429、XG00446 | [#754](../evidence/REFERENCES.md#ref-754) [#798](../evidence/REFERENCES.md#ref-798) [#809](../evidence/REFERENCES.md#ref-809) [#883](../evidence/REFERENCES.md#ref-883) [#611](../evidence/REFERENCES.md#ref-611) [#882](../evidence/REFERENCES.md#ref-882) |
| <a name="op-e11-1"></a>`E11.1` | 错 · 在旧网关 0.1.6003 关闭服务商 | B 有可点击开关，但点击后仍为开，只提示不可用。 | 关、开直接请求都返回 UNSUPPORTED_CAPABILITY。新版网关的结果另列。 | 双机测试环境<br>BG03352、BD00188、BD00190、BD00193 | [#710](../evidence/REFERENCES.md#ref-710) [#729](../evidence/REFERENCES.md#ref-729) [#736](../evidence/REFERENCES.md#ref-736) [#880](../evidence/REFERENCES.md#ref-880) |

## 该入口没有这项功能

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-e02-1"></a>`E02.1` | 没有 · 按个人账号查看其他设备 | 点查看其他设备只出现提示，没有设备列表。 | user.device.list 实调 METHOD_NOT_FOUND。组织里的机器页可以看组织机器，不能代替个人设备列表。 | 双机测试环境<br>UNAVAILABLE<br>AD00042、BD00019、AD00130、AD00133、BD00104、BD00107、AG04243、AD00410、AD00413、BD00478、BD00481 | [#272](../evidence/REFERENCES.md#ref-272) [#509](../evidence/REFERENCES.md#ref-509) [#609](../evidence/REFERENCES.md#ref-609) [#608](../evidence/REFERENCES.md#ref-608) [#834](../evidence/REFERENCES.md#ref-834) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e05-1"></a>`E05.1` | 没有 · 浏览历史版本 | 点击查看版本记录只出现不可用提示，没有列表。 | autoupdate.history 实调 METHOD_NOT_FOUND。 | 双机测试环境<br>UNAVAILABLE<br>AD00042、BD00019、AD00115、AD00133、BD00089、BD00107、AG04445、AG04448、AD00395、AD00413、BD00463、BD00481 | [#509](../evidence/REFERENCES.md#ref-509) [#609](../evidence/REFERENCES.md#ref-609) [#608](../evidence/REFERENCES.md#ref-608) [#834](../evidence/REFERENCES.md#ref-834) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e06-1"></a>`E06.1` | 没有 · 从设备页重启服务 | 在 A 及升级后的 Linux 新环境点击，均未发起重启。 | daemon.restart 实调 METHOD_NOT_FOUND。另行通过命令行停止服务再开 GUI 成功，两步和按钮分开。 | 双机测试环境<br>UNAVAILABLE<br>AD00042、BD00019、AD00126、AD00133、BD00100、BD00107、AG04470、AD00333、AD00334、BD00383、BD00384、BD00386、BD00387、AD00341、AD00342、BD00393、BD00394、BD00399、AD00343、AD00344、AD00349、YG00696、YG00702、YG00703、AD00406、AD00413、BD00474、BD00481 | [#509](../evidence/REFERENCES.md#ref-509) [#609](../evidence/REFERENCES.md#ref-609) [#883](../evidence/REFERENCES.md#ref-883) [#608](../evidence/REFERENCES.md#ref-608) [#834](../evidence/REFERENCES.md#ref-834) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-e07-1"></a>`E07.1` | 没有 · 从设备设置移除设备 | 点移除只提示不可用，没有解除绑定。 | 未发现等价的本机移除命令。未撤销在用的设备授权。 | 双机测试环境<br>CLIHELP<br>AD00130、AG04507、AG04508 | [#272](../evidence/REFERENCES.md#ref-272) [#509](../evidence/REFERENCES.md#ref-509) [#609](../evidence/REFERENCES.md#ref-609) [#880](../evidence/REFERENCES.md#ref-880) |

## 没有实际执行，另列所需条件

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-e14-2"></a>`E14.2` | 未执行 · 用真实订阅账号完成授权 | 未将个人订阅接到测试环境。 | 需要专用测试订阅，测试模型 Key 和订阅授权不同。<br>对照　模拟网关能等到登录终态。 | 未执行的操作<br>PROV887 | [#272](../evidence/REFERENCES.md#ref-272) [#558](../evidence/REFERENCES.md#ref-558) [#617](../evidence/REFERENCES.md#ref-617) [#887](../evidence/REFERENCES.md#ref-887) |
| <a name="op-e14-3"></a>`E14.3` | 未执行 · 在外部订阅授权过程中取消 | 没有向真实订阅站发起授权，未点击中途取消。 | 需要可发起授权的专用订阅。<br>对照　模拟 daemon 上按 Ctrl-C 只取消一次。 | 未执行的操作<br>PROV887 | [#272](../evidence/REFERENCES.md#ref-272) [#558](../evidence/REFERENCES.md#ref-558) [#617](../evidence/REFERENCES.md#ref-617) [#887](../evidence/REFERENCES.md#ref-887) |
| <a name="op-e14-4"></a>`E14.4` | 未执行 · 解除一个已授权的订阅 | 测试环境没有可解除的订阅。 | 只验证了测试 Key 删除，未使用个人订阅。<br>对照　模拟网关可移除指定账号，保留其他项。 | 未执行的操作<br>PROV887 | [#272](../evidence/REFERENCES.md#ref-272) [#558](../evidence/REFERENCES.md#ref-558) [#617](../evidence/REFERENCES.md#ref-617) [#887](../evidence/REFERENCES.md#ref-887) |

## 设计来源和原编号

[该模块的原型对照](../../../../docs/design/gui-demo-audit-2026-12-11/device.md)　[原型](../../../../docs/design/gui-v4-handoff-2026-12-05/prototype/mobe-prototype-v4.html)　[交互裁定](../../../../docs/design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md)。下表保留原来组合在一起的操作目标，分解后的判断见上表。

| 原编号 | 原目标或验收问题 | 当前明细 |
| --- | --- | --- |
| E01 这台设备和运行状态 | 从设备入口查看当前版本与运行的 Agent。 | [E01.1](#op-e01-1) |
| E02 查看其他设备 | 枚举同一账号关联的机器，查看在线情况。 | [E02.1](#op-e02-1) |
| V17 仅声明的接口是否已开放 | 验证升级是否改变各功能可以请求的范围。 | [E02.1](#op-e02-1) [E05.1](#op-e05-1) [E06.1](#op-e06-1) |
| E03 运行诊断与日志翻页 | 查看运行快照、刷新日志并继续翻页。 | [E03.1](#op-e03-1) [E03.2](#op-e03-2) |
| E04 查看更新计划与迁移状态 | 在设备内检查自动更新和迁移进度。 | [E04.1](#op-e04-1) [E04.2](#op-e04-2) |
| E05 查看历史版本 | 能回看安装和更新记录。 | [E05.1](#op-e05-1) |
| E06 从设备页面重启服务 | 用户可在界面发起重启并确认恢复。 | [E06.1](#op-e06-1) |
| E07 移除设备 | 能确认移除目标设备，状态随之更新。 | [E07.1](#op-e07-1) |
| E08 登录前诊断和修改代理 | 在还不能登录时调整连接设置并保存。 | [E08.1](#op-e08-1) [E08.2](#op-e08-2) [E08.3](#op-e08-3) |
| V03 未拿到授权页时的重试 | 拿不到设备登录页时说明错误，能从登录入口恢复。 | [E08.2](#op-e08-2) |
| E09 服务商目录、Key 与订阅 | 在当前设备查看可用服务商及已登记的连接。 | [E09.1](#op-e09-1) |
| E10 添加模型 Key | 添加后能在模型选择器使用并可撤销。 | [E10.1](#op-e10-1) [E10.2](#op-e10-2) [E10.3](#op-e10-3) [E10.4](#op-e10-4) [E10.5](#op-e10-5) [E10.6](#op-e10-6) |
| E11 旧网关下切换服务商 | 无法切换时保留原状态并给出原因。 | [E11.1](#op-e11-1) |
| E12 停用和重新启用服务商 | 关闭服务商后可从停用列表恢复。 | [E12.1](#op-e12-1) [E12.2](#op-e12-2) |
| E13 停用唯一正在用的模型 Key | 冲突时拒绝切换，不能显示为已停用。 | [E13.1](#op-e13-1) |
| E14 订阅登录、取消与解绑 | 从服务商详情发起订阅授权，能查看进度、取消及移除。 | [E14.1](#op-e14-1) [E14.2](#op-e14-2) [E14.3](#op-e14-3) [E14.4](#op-e14-4) |

## 命令行和后台核对方法

mobe 开头的是命令行，其余是本机后台方法和参数。模板中的变量仅代表隔离测试对象。实测结果、拒绝码和回执见上表。命令参数见交互表中对应操作的“如何核对后台”。

| 操作 | 先后顺序 | 命令或后台方法 |
| --- | --- | --- |
| [E02.1](#op-e02-1) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `user.device.list ()` |
| [E05.1](#op-e05-1) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `autoupdate.history (limit)` |
| [E06.1](#op-e06-1) | 换包时先关闭本轮测试页面及其 GUI 进程，停止测试 daemon，再从同一环境启动 GUI。两次查看状态需用另一终端。没有调用成功的一步重启命令 | `mobe daemon status --json`<br>`mobe daemon stop --json`<br>`mobe gui --port 0 --no-open --stdin-stop --json`<br>`mobe daemon status --json` |
