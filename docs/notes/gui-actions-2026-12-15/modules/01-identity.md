# 01　登录、注册与用户

[总目录](../README.md)　[交互表](../index.html)　[双机操作](../evidence/RUN.md)　[补测方法](../evidence/REPLAY.md)

已有账号可以登录。改名、保存头像都没接通。

| 范围 | 操作数 | 对 | 错 | 没有 |
| --- | --- | --- | --- | --- |
| 界面合计 | 23 | 15 | 1 | 7 |
| 双机原环境 | 19 | 11 | 1 | 7 |
| 临时样本 | 4 | 4 | 0 | 0 |

下载 [交互表](../index.html) 并在浏览器中按操作编号搜索，点“查看证据”可看当次回执。AG、BG、XG、YG 为浏览器记录，AD、BD、XD、YD 为命令行、日志或独立后台查询。全大写的补测编号及来源见 [补测说明](../evidence/REPLAY.md)。同一组回执可能涉及多个动作。

## 能做

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-u01-1"></a>`U01.1` | 对 · 打开欢迎页 | 两台机器的空环境都能看到“立即加入”。 | 安装包连接真实 daemon。启动时两个环境均未绑定账号。 | 双机测试环境<br>AG01108、AG01111、AG01131、BG00047、BG00051 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#875](../evidence/REFERENCES.md#ref-875) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-u01-2"></a>`U01.2` | 对 · 点“立即加入”看引导 | A 点按钮后出现分步操作说明。 | 这是浏览器界面切换，不涉及写入账号。 | 双机测试环境<br>AG01108、AG01111、AG01131、BG00047、BG00051 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#875](../evidence/REFERENCES.md#ref-875) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-u02-3"></a>`U02.3` | 对 · 从通讯录新增本机用户 | 在独立样本填入测试联系人，提交后通讯录能看到，未加入组织成员名单。 | 真实 daemon 的 identity.users.list 找到这条本地记录。组织注册服务用测试替身。 | 独立临时样本<br>CONTACT | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#601](../evidence/REFERENCES.md#ref-601) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u03-1"></a>`U03.1` | 对 · 用两个不同账号授权两台设备 | 依次在两份浏览器确认授权。Mac 与 Linux 读回的用户及设备均不同。 | 两次授权 HTTP 200，后台均已登录且设备就绪。 | 双机测试环境<br>SESSIONA、SESSIONB<br>AG01159、AG01203、BG00121、BG00204、AG01341、AD00036、AD00038、BD00009、BG00291、BD00013、BG07786、AG08158、XG00001、YG00001、YG00083、AD00374、BD00435、YD00007、XG00306、XG00420、XG00531、YG00391、XG00540、XD00025、XG00616、XD00047、YD00027 | [#569](../evidence/REFERENCES.md#ref-569) [#601](../evidence/REFERENCES.md#ref-601) [#878](../evidence/REFERENCES.md#ref-878) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-u03-2"></a>`U03.2` | 对 · 授权后回原窗口进入设置 | 两端点刷新账号状态，都到了引擎设置。 | 两台 daemon 最终均进入 serving。 | 双机测试环境<br>AG01159、AG01203、BG00121、BG00204、AG01341、AD00036、AD00038、BD00009、BG00291、BD00013 | [#569](../evidence/REFERENCES.md#ref-569) [#601](../evidence/REFERENCES.md#ref-601) [#878](../evidence/REFERENCES.md#ref-878) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-u04-1"></a>`U04.1` | 对 · GitHub 登录自动回到设备批准页 | 回调后浏览器自己回到原授权页，能点批准。 | callback 302 → device 200 → approve 200。 | 双机测试环境<br>SESSIONX<br>BG00194、BG00199、BG00204、BD00009、YG00083、AD00374、BD00435、YD00007、XG00531、YG00391、XG00540、XD00025、XG00616、XD00047、YD00027 | [#601](../evidence/REFERENCES.md#ref-601) [#604](../evidence/REFERENCES.md#ref-604) [#878](../evidence/REFERENCES.md#ref-878) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-u06-1"></a>`U06.1` | 对 · 刷新或升级后保留登录 | 重新加载和升级后仍使用原账号，无需再批准。 | 两端 homeAccount 和服务状态匹配。 | 双机测试环境<br>SESSIONA、SESSIONB<br>AG01360、AD00036、AD00038、BD00009、BG00310、BD00013、AD00334、BD00384、BD00387、BG07809、AD00342、BD00394、BD00399、AG08182、AD00344、AD00349 | [#601](../evidence/REFERENCES.md#ref-601) [#612](../evidence/REFERENCES.md#ref-612) [#880](../evidence/REFERENCES.md#ref-880) [#882](../evidence/REFERENCES.md#ref-882) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u07-1"></a>`U07.1` | 对 · 手动刷新登录状态 | 我的账号 → 用户设置 → 账号与登录 → 刷新账号状态，能读到当前登录状态。 | onboarding.status 返回 200。 | 双机测试环境<br>LOGINSET、ACCTREFRESH、SETTINGS<br>AD00131、BD00107、BG03206、BG03245 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#609](../evidence/REFERENCES.md#ref-609) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u07-2"></a>`U07.2` | 对 · 找到本机退出按钮 | 账号页显示“退出本机登录”。这一步只查入口，保留了本轮会话。 | 这里只检查按钮，退出动作在另一份临时环境实测。 | 双机测试环境<br>XACCT<br>AD00131、BD00107、BG03206、BG03245 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#609](../evidence/REFERENCES.md#ref-609) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u09-1"></a>`U09.1` | 对 · 预览个人头像的图形和颜色 | 个人头像从粉色矮椭圆切到蓝色弯豆，两个选中项都改变。 | 预览发生在本地。 | 双机测试环境<br>UAVATAR<br>AD00120、AD00121、BD00107、BG02839、BG02859、BG02883 | [#272](../evidence/REFERENCES.md#ref-272) [#609](../evidence/REFERENCES.md#ref-609) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u11-1"></a>`U11.1` | 对 · 切换浅色、深色和跟随系统 | B 依次切换三种外观，测试后恢复为跟随系统。 | 本地外观偏好。 | 双机测试环境<br>BG03134、BG03154、BG03185、BG03187 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-u11-2"></a>`U11.2` | 对 · 刷新后保持外观 | 先选深色再重载，页面仍为深色。 | 浏览器 data-theme 读回 dark。 | 双机测试环境<br>BG03134、BG03154、BG03185、BG03187 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-u07-4"></a>`U07.4` | 对 · 点退出再取消，仍留在原账号 | 在独立临时环境点“退出本机登录”再取消，确认框关闭，退出按钮仍在。 | 取消未提交 auth.logout。前后 onboarding.status 都是 authenticated=true，deviceReady=true。 | 独立临时样本<br>TEMPAUTH | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#609](../evidence/REFERENCES.md#ref-609) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u07-5"></a>`U07.5` | 对 · 确认退出本机登录 | 在同一临时环境重新点退出，选“退出登录”，退出按钮消失，后台仍在运行。 | auth.logout 一次 200，onboarding.status 返回 authenticated=false，daemon 进入 bootstrap。 | 独立临时样本<br>TEMPAUTH | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#609](../evidence/REFERENCES.md#ref-609) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u07-6"></a>`U07.6` | 对 · 退出后刷新，保持未登录 | 刷新后能看到“立即加入”和“去登录”，不会自动回到已登录状态。 | 独立查询确认 authenticated=false，退出请求合计仍只有一次。 | 独立临时样本<br>TEMPAUTH | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#609](../evidence/REFERENCES.md#ref-609) [#883](../evidence/REFERENCES.md#ref-883) |

## 操作失败或返回错误结果

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-u05-1"></a>`U05.1` | 错 · 批准后等待期间持续显示正确状态 | 授权已完成，但两台机器都曾短暂显示加载失败，稍后原窗口恢复。 | auth.operation.get 或 onboarding.status 收到过 503 DAEMON_UNAVAILABLE。重试读取能恢复。 | 双机测试环境<br>AG01175、BG00127、AG01249、AD00038、BG00252、BD00013、YG00116、YG00122、YD00004、YD00005、YD00010、XG00559、XG00565、XG00581、XD00022、XD00023、XD00028 | [#601](../evidence/REFERENCES.md#ref-601) [#612](../evidence/REFERENCES.md#ref-612) [#611](../evidence/REFERENCES.md#ref-611) [#878](../evidence/REFERENCES.md#ref-878) [#882](../evidence/REFERENCES.md#ref-882) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |

## 该入口没有这项功能

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-u02-1"></a>`U02.1` | 没有 · 在 Mobe 窗内填表注册平台账号 | 欢迎页转入浏览器设备授权流程，Mobe 窗内没有独立的注册表单。 | auth.login.begin 可用。新账号由外部认证站处理。 | 双机测试环境<br>AUTHUI<br>AG01131、AG01159、BG00121 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#601](../evidence/REFERENCES.md#ref-601) [#880](../evidence/REFERENCES.md#ref-880) |
| <a name="op-u07-3"></a>`U07.3` | 没有 · 在账号设置中管理 GitHub 和微信绑定 | 账号页有退出和刷新，没有绑定、换绑或解绑入口。 | 本次未找到同等的本机接口。外部认证站另算。 | 双机测试环境<br>LOGINSET、ACCTREFRESH<br>AD00131、BD00107、BG03206、BG03245 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#609](../evidence/REFERENCES.md#ref-609) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u08-1"></a>`U08.1` | 没有 · 保存新的显示名称 | 能输入名称，点击保存后提示“保存显示名称暂不可用”。 | user.profile.get 和 set 均返回 METHOD_NOT_FOUND。 | 双机测试环境<br>UNAVAILABLE、METHODSETA、METHODSETB<br>AD00041、BD00018、AD00131、AD00132、BD00105、BD00107、BD00106、BG03082、AD00411、AD00412、BD00479、BD00480 | [#272](../evidence/REFERENCES.md#ref-272) [#609](../evidence/REFERENCES.md#ref-609) [#608](../evidence/REFERENCES.md#ref-608) [#834](../evidence/REFERENCES.md#ref-834) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u09-2"></a>`U09.2` | 没有 · 把头像样式保存到账号 | 预览后点完成，明确提示保存头像暂不可用。 | 页面没有发出保存请求。avatar.set 直接调用也不存在。 | 双机测试环境<br>UAVATAR、UNAVAILABLE<br>AD00120、AD00121、BD00094、BD00095、BD00107、BG02839、BG02859、BG02883、AD00400、AD00401、BD00468、BD00469 | [#272](../evidence/REFERENCES.md#ref-272) [#609](../evidence/REFERENCES.md#ref-609) [#608](../evidence/REFERENCES.md#ref-608) [#834](../evidence/REFERENCES.md#ref-834) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u10-1"></a>`U10.1` | 没有 · 上传个人头像图片 | 点上传图片只出现暂不可用，文件选择器打开 0 次。 | 图片读取 1 个接口、上传 3 个接口，实调全部返回 METHOD_NOT_FOUND。 | 双机测试环境<br>UAVATAR、UNAVAILABLE<br>AD00116、AD00117、AD00118、AD00119、BD00090、BD00091、BD00092、BD00093、BD00107、BG02910、AD00396、AD00397、AD00398、AD00399、BD00464、BD00465、BD00466、BD00467 | [#272](../evidence/REFERENCES.md#ref-272) [#609](../evidence/REFERENCES.md#ref-609) [#608](../evidence/REFERENCES.md#ref-608) [#834](../evidence/REFERENCES.md#ref-834) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u12-1"></a>`U12.1` | 没有 · 在用户设置切换语言 | 没有语言选择项。 | 本机公开接口中未找到对应的语言设置。 | 双机测试环境<br>XACCT、CLIHELP<br>AD00131、AD00132、BG03245 | [#272](../evidence/REFERENCES.md#ref-272) [#609](../evidence/REFERENCES.md#ref-609) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |
| <a name="op-u12-2"></a>`U12.2` | 没有 · 在用户设置切换时区 | 没有时区选择项。 | 本机公开接口中未找到对应的时区设置。 | 双机测试环境<br>XACCT、CLIHELP<br>AD00131、AD00132、BG03245 | [#272](../evidence/REFERENCES.md#ref-272) [#609](../evidence/REFERENCES.md#ref-609) [#880](../evidence/REFERENCES.md#ref-880) [#883](../evidence/REFERENCES.md#ref-883) |

## 没有实际执行，另列所需条件

| 操作证据 | 判断和目标 | 操作后看见什么 | 后台能否办到 | 环境和证据索引 | 相关 PR 或问题 |
| --- | --- | --- | --- | --- | --- |
| <a name="op-u02-2"></a>`U02.2` | 未执行 · 在认证站注册全新账号并验证邮箱 | 按本轮约定使用两个已有账号，没有提交新注册。 | 需要可接收验证邮件的新测试身份。已有账号授权无法验证注册。<br>对照　只实测了已有账号登录。没有新注册用户，不能把本机联系人当成新增平台账号。 | 未执行的操作<br>AUTH887 | [#272](../evidence/REFERENCES.md#ref-272) [#569](../evidence/REFERENCES.md#ref-569) [#601](../evidence/REFERENCES.md#ref-601) [#887](../evidence/REFERENCES.md#ref-887) |

## 设计来源和原编号

[该模块的原型对照](../../../../docs/design/gui-demo-audit-2026-12-11/account.md)　[原型](../../../../docs/design/gui-v4-handoff-2026-12-05/prototype/mobe-prototype-v4.html)　[交互裁定](../../../../docs/design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md)。下表保留原来组合在一起的操作目标，分解后的判断见上表。

| 原编号 | 原目标或验收问题 | 当前明细 |
| --- | --- | --- |
| U01 首次使用与新手引导 | 打开空环境看到开始入口，能进入引导。 | [U01.1](#op-u01-1) [U01.2](#op-u01-2) |
| U02 注册新账号 | 让首次使用者完成注册与验证并继续进入产品。 | [U02.1](#op-u02-1) [U02.2](#op-u02-2) [U02.3](#op-u02-3) |
| U03 设备授权与首次登录 | 发起登录，在设备授权页确认后原 GUI 识别同一主体。 | [U03.1](#op-u03-1) [U03.2](#op-u03-2) |
| V02 从空环境首次登录 | 同一用户在另一台新设备上批准后能进入产品。 | [U03.1](#op-u03-1) [U04.1](#op-u04-1) |
| U04 GitHub 登录后回到授权页 | 通过第三方登录后直接回到原设备请求。 | [U04.1](#op-u04-1) |
| U05 授权等待时的状态反馈 | 等待时能持续确认当前步骤，并区分失败与尚未完成。 | [U05.1](#op-u05-1) |
| V04 授权后过渡期间的提示 | 授权成功后应让用户知道还在准备，不诱导重复授权。 | [U05.1](#op-u05-1) |
| U06 刷新保留登录 | 重载页面仍能进入当前账号。 | [U06.1](#op-u06-1) |
| V01 保留数据升级两端 | 新安装包接管原测试环境后，原用户、设备和组织都保留。 | [U06.1](#op-u06-1) |
| U07 账号菜单与登录方式 | 查看当前账号、关联登录方式和会话操作。 | [U07.1](#op-u07-1) [U07.2](#op-u07-2) [U07.3](#op-u07-3) [U07.4](#op-u07-4) [U07.5](#op-u07-5) [U07.6](#op-u07-6) |
| U08 修改显示名称 | 编辑名称并保存，其他页面读回新名字。 | [U08.1](#op-u08-1) |
| U09 更换头像形状与颜色 | 选形状和配色，保存后各入口一致。 | [U09.1](#op-u09-1) [U09.2](#op-u09-2) |
| U10 上传头像图片 | 选择图片并完成上传与展示。 | [U10.1](#op-u10-1) |
| U11 外观与本地记忆 | 切换深浅色，重载后保留设置，也可以恢复跟随系统。 | [U11.1](#op-u11-1) [U11.2](#op-u11-2) |
| U12 语言与时区 | 在用户设置里选择语言和时区。 | [U12.1](#op-u12-1) [U12.2](#op-u12-2) |

## 命令行和后台核对方法

mobe 开头的是命令行，其余是本机后台方法和参数。模板中的变量仅代表隔离测试对象。实测结果、拒绝码和回执见上表。命令参数见交互表中对应操作的“如何核对后台”。

| 操作 | 先后顺序 | 命令或后台方法 |
| --- | --- | --- |
| [U08.1](#op-u08-1) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `user.profile.get ()`<br>`user.profile.set (displayName, expectedRevision)` |
| [U09.2](#op-u09-2) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `avatar.list (subjects)`<br>`avatar.set (expectedRevision, imageId, subject)` |
| [U10.1](#op-u10-1) | 先检查页面实际入口和浏览器是否发出了请求。再单独调用本机后台。以下列出方法与提交的参数名，空括号表示没有参数。每个方法在 A、B 的 #880、#883 各实调一次，全部返回 METHOD_NOT_FOUND。 | `avatar.image.read (imageId)`<br>`avatar.image.upload.append (dataBase64, offset, uploadId)`<br>`avatar.image.upload.begin (bytes, contentType, idempotencyKey, sha256)`<br>`avatar.image.upload.commit (uploadId)` |
