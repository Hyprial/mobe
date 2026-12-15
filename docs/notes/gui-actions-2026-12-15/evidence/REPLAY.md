# 复跑步骤与证据查阅

[返回目录](../README.md)　[安装步骤](RUN.md)　[PR 与问题索引](REFERENCES.md)　[交互表](../index.html)

## 在交互表内核对一次操作

1. 按[目录说明](../README.md)打开单文件版或带有三份附页的 `index.html`。输入操作编号，例如 `C08.2`，点“查看证据”。每一项列出测试范围、所用版本、实际回执、设计依据和相关 PR。
2. 对照明细中的回执编号。898 条现场记录和 143 条补测记录保存在页面内。另有源码、命令和回归测试说明。所有大写编号均可在对应操作下展开。原编号的历史背景与当次结论分开。
3. 进入“原型与接口”，可按方法名查浏览器请求和独立调用。实查两台机器各有 257 个后台方法，151 个列在网页契约中。其中 132 个标为可用，19 个在两版两台机器上共 76 次调用均报 `METHOD_NOT_FOUND`。其余 106 个没有向网页开放，CLI 实际能否使用逐项列在模块表中。
4. 点“查看版本与测试条件”核对提交号、包摘要和 #890 的命令、测试计数及首次运行遇到的问题。源文件位置默认按 #883 查阅，可用 `git show 0bc1e6767:路径` 查看当时版本。

## 单项核对原则

每个判断限定目标、账号类型、环境和操作。一个成员不等于一台设备。可调用不等于在页面上可完成。系统挡住非法输入是通过，但若从用户角度想做一个后台明确禁用的事情，报告就写“没有”，并指出拒绝原因。服务端记录了请求也不能代替接收方看到回复。

## 真实双机补测

**先看两个测试账号。** 找到 SESSIONA、SESSIONB、SESSIONX、SESSIONY，核对 A 和 Y、B 和 X 的 user 摘要分别相同，A 和 B 不同。两端都在专用测试环境。没有另外注册账号。A、B 两机各自有后端，浏览器画面都在 Mac。Y 运行于 B 所在的 Linux 主机。

**跨账号收信。** 从“新对话”选择对方的 Agent，再打开原会话，分别发有识别标记的问题。在接收端查对应的提问和回复。返回原会话，核对 conversations.history 中的会话、作者与消息标识。另按答复摘要查发件方 outbox.list。查 QUEUEDA / QUEUEDB 和 RETURNA / RETURNB 对照两个时间点，查 FROMHISTA / FROMHISTB 对照接收方。同一个问题不重复投递。两个方向的答复都未到达，不能凭这个结果推断最终过期或具体组件的故障原因。

**子组织。** A 点父组织的管理与子组织页，确认目标尚不存在，B 在同一父级检查可见性。A 创建新子组织并签发一次邀请。B 通过加入入口提交，返回父组织再进子组织。双方分别查 org.list 和 orgfs.members，记录父级、空间摘要、角色和人数。A 在原页切换、重进，最后重载整个网页。先后查看 SUBZEROA、SUBCREATE、SUBNOTYET、SUBJOIN、SUBTOTALA、SUBTOTALB、SUBREOPENA、SUBREFRESHA。真实测试保留了这个子组织。删除只在另一份一次性样本里操作。

**同一账号再加一台机器。** A 另建一个空组织，Y 先核未加入。用一次性邀请提交，记下 MEMBER_CONFLICT，再按页面提示刷新。A 从“编辑组织”打开接受申请并显示地址。Y 用地址选择“申请加入”。REAPPLY 返回 REQUEST_PENDING，界面给出 5 秒倒计时。倒计时结束后手动点一次“再次查询”，见 RECHECK。结合 REJOINEDA、REJOINEDY 与 REPOLLCHECK 对比空间、成员和设备数。两次请求耗时约 15.1 和 13.2 秒，中间还有人为读回时间。随后只对这个新组织关申请，比较 REOFF、REHIDE、REYREAD、REPOSTA 和 REPOSTY。当前申请关闭，两端保留这份测试组织。旧组织的申请策略没有因这项补测而改变。

**动态筛选。** B 侧栏进入动态。先点单聊卡片的“在对话中查看”，点标题打开对象面板，再点“这个对话推送到动态的 recap”。FILTERIN 只剩单聊卡，FILTEREXIT 恢复了两张。再点群卡片的同一入口，打开群面板，见 FILTERGROUP 和 GROUPCHECK。直接调 feed.blocks.list，分别传群与单聊的 conversationId，再去掉参数。FILTERPER 的来源摘要、小结摘要和屏幕逐一相同。

**飞书。** 真实群聊与私聊只计用户发起、平台回复以及实际接收确认的四轮。没有主动外发、断开正在使用的真实接入、撤销授权或同步租户通讯录。详情见[飞书模块](../modules/09-feishu.md)和[复跑步骤](RUN.md)。ADAPTERLAB 使用受控的本地平台替身，不能据此判定外部租户的权限。

## #883 安装包的临时样本

在独立 Linux 测试目录安装同一版 wheel，使用隔离的 HOME、短路径临时目录、Chromium 与真实 daemon。以下操作用预置的本机测试身份，各自新建测试数据。外部平台和模型服务商的替身只验证本地行为。使用表内编号查交互报告中的实际读回结果。

| 编号 | 操作与判据 |
| --- | --- |
| BCLIP | 标记已读、展开相关动态、分享、粘贴、比对引用摘要，再返回原群。 |
| EXTRAFEED、FEEDMORE | 先写草稿，在后台下架，再在旧页面提交。两轮均观察到评论发到了原群。另外核对两群三张卡、收藏、标签编辑和取消。 |
| TEMPAUTH | 退出登录先取消，再确认，重载后独立读回。保留双机测试的已登录环境。 |
| KEYLAB | 临时模型网关中使用合成数据，确认凭据计数从 0 到 1 到 2 再回到 1。未授权外部订阅。 |
| TEMPAPP | 在本机登记离线应用，重载、提交重名、取消删除和确认删除。未操作在线飞书机器人。 |

## 源码回归与实际安装的区别

**#883**　首轮真实浏览器测试出现组织注册服务不可达、设置页入口变化。以仓库本地测试注册服务作为外部依赖，定位到现有的“账号与登录”按钮后复跑。见 CONTACT、OSYN 和 SETTINGS。另有小结与动态后端 37 项、平台接入后端 114 项通过。

**#887**　首次因临时目录路径过长有 12 项失败。用短路径重跑接入 227 项通过，加上账号 138、社交 114 和模型 127，共 606 项。没有累加重跑。

**#890**　[#890](REFERENCES.md#ref-890)，提交 3f16a551b4d60e360bfeae2197d542f6c91355c3，版本 0.5.6.1。[#888](REFERENCES.md#ref-888) 与 [#889](REFERENCES.md#ref-889) 更新验收与诊断记录。与双机的 [#883](REFERENCES.md#ref-883) 对比，两份 gui 目录的 Git 树都是 bfe9922b772f3607d47137162ff447a7f29629f0。产品 src 变更文件为 src/mobe/core/domain/cells/kinds/user/onboarding/credentials/oidc.py，涉及设备授权轮询的限流处理。源码相同不能代替最新安装包的双机复测。

在 macOS arm64 的独立检出目录完成构建和下列测试。先准备锁定依赖、与提交匹配的原生 actors、真实 sidecar 和本机测试中继。LAB 为本轮独立目录，SIDE、LABRELAY 指向对应编译件。用空 HOME、MOBE_HOME、HARNESS_STATE_DIR、XDG 路径与短 TMPDIR。GUI 的 MOBE_ACCEPTANCE_DRIVERS 为 daemon，MOBE_BROWSER_EXECUTABLE 指向本机 Chrome。每行命令从仓库根目录独立启动。issuer 的命令记录了采样时加载的本地辅助文件，依赖下文所述的测试注册服务和页面定位调整。仓库文档没有附带该辅助脚本。

| 记录 | 最后运行的计数 | 范围与说明 |
| --- | --- | --- |
| proof | 131 / 131 | 在不改变超时阈值和断言的情况下重跑。为环回夹具指定独立的本机代理环境。含 2 个普通邀请冲突保护用例，不再累加 envfix。 |
| seat | 34 / 34 | 相同账号经身份核验的所有者和普通成员、根组织和子组织、新设备与旧席位的对照，含回环侧车和合成身份。 |
| sub | 23 / 23 | 子组织与普通邀请，隔离测试。 |
| web | 19 / 19 | 从 gui 目录按仓库调用方式运行。14 个顶层场景中有 13 个使用真实 daemon，另 1 个是模拟移动桥布局。布局四个子项单列，不能重复累加。 |
| issuer | 9 / 9 | 用采样时的本地辅助文件代替组织注册服务并修正设置页定位。TAP 9 项里去掉 2 个纯 Mock 标题，计 7 个含 daemon 的场景。4 条过滤提醒全部留存。 |

后端三组共 188 项。web 中有 13 个使用 daemon 的顶层场景，移动布局由模拟桥提供，4 个视口不重复加到产品场景。issuer 中计 7 个涉及 daemon 的场景。带 NOT_RUN 的 Mock 路径未执行。交互表的“查看版本与测试条件”中保留每一轮命令、用例与时间，以上计数不加入 GUI 操作数。

```bash
npm --prefix gui run build
(export HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 NO_PROXY=localhost,127.0.0.1; export MOBE_TAILCAT_BINARY="$SIDE" MOBE_TAILCAT_LABRELAY="$LABRELAY" MOBE_REQUIRE_REAL_SIDECAR=1; uv run --no-sync --offline python -m pytest -q --tb=short --junitxml="$LAB/proof.xml" tests/identity/onboarding/test_worker_public.py tests/daemon/org/network/personal_tailnet_p0/test_kp365_member_conflict.py tests/integration/e2e/harness/diagnostics/e2e034 tests/integration/e2e/harness/diagnostics/test_e2e034_login_reason.py)
(export MOBE_TAILCAT_BINARY="$SIDE" MOBE_TAILCAT_LABRELAY="$LABRELAY" MOBE_REQUIRE_REAL_SIDECAR=1; export HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 NO_PROXY=localhost,127.0.0.1; uv run --no-sync --offline python -m pytest -q --tb=short --junitxml="$LAB/seat.xml" tests/daemon/org/request_binding/test_worker_same_account.py tests/daemon/org/cell_actor/member_admit/test_same_account_second_device.py tests/daemon/org/network/personal_tailnet_p0/test_same_uid_baseline.py)
(uv run --no-sync --offline python -m pytest -q --tb=short --junitxml="$LAB/sub.xml" tests/daemon/org/cell_actor/test_sub_org.py tests/daemon/org/cell_actor/test_sub_org_v2_security.py tests/daemon/org/request_binding/test_ordinary_invite_issuance.py)
(cd gui; node --test --test-reporter=tap --test-concurrency=1 tests/acceptance/agents/{agent-create-loss,lark-unbind}.acceptance.mjs tests/acceptance/chat/{chat-daemon,group-daemon-admin,group-daemon-flow}.acceptance.mjs tests/acceptance/feed/feed-unavailable.acceptance.mjs tests/acceptance/shell/{mobile-footer,remaining-unavailable}.acceptance.mjs)
(node --import "$LAB/fixture.mjs" --test --test-reporter=tap --test-concurrency=1 gui/tests/acceptance/org/{org-create,org-invite,org-surfaces,contacts-local-user}.acceptance.mjs gui/tests/acceptance/shell/settings.acceptance.mjs)
```

## 离线核对 HTML 数据

主表的 `embedded` 数据段包含全部操作与结果。三份附页的 `archive` 数据段分别保留现场记录、补测和设计依据。页面只在本地解压 JSON。主表核对随附文件的 SHA-256 和操作编号后才展示详细回执。跨文件检查不读取用户的首版选择。各页均可在 Chrome 中离线使用。

在这份报告的目录执行下列命令可核对操作编号、数据摘要及回执引用，无需安装依赖或运行网页脚本。

```sh
node --input-type=module <<'NODE'
import {readFileSync} from 'node:fs'
import {gunzipSync} from 'node:zlib'
import {createHash} from 'node:crypto'
import assert from 'node:assert/strict'
const segment = (f,id) => readFileSync(f,'utf8').split('<script id="' + id + '"')[1].split('</script>')[0].split('>').slice(1).join('>')
const read = bytes => JSON.parse(gunzipSync(bytes))
const data = read(Buffer.from(segment('index.html','embedded'),'base64'))
const manifest = JSON.parse(segment('index.html','manifest'))
assert.equal(manifest.length,3)
for (const [part,digest] of manifest) {
  const bytes = Buffer.from(segment('evidence/' + part + '.html','archive'),'base64')
  assert.equal(createHash('sha256').update(bytes).digest('hex'),digest)
  Object.assign(data,read(bytes))
}
assert.deepEqual(data.rows.map(r=>r.id),data.details.map(r=>r.id))
assert.equal(new Set(data.rows.map(r=>r.id)).size,304)
for (const r of data.details) {
  for (const id of [...r.events,...r.background]) assert.ok(data.traces[id])
  for (const id of r.extras) assert.ok(data.proof[id])
  for (const id of r.tickets) assert.ok(data.refs[id])
}
console.log(data.rows.length,Object.keys(data.traces).length)
NODE
```

输出应为 `304 898`，分别对应操作数与现场记录数。
