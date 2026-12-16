# 反馈 26 · 设备没有入组时的提示

2026-12-17。对照版本 `359498bca`。本步只改共享加入对话框 `features/org/impl/entry/OrgDialogView.tsx`、错误文案 `features/org/impl/domain/copy.ts` 及对应测试。保留响应码和已提交的输入，不改权限。

## 复现与预期

按[三台设备的步骤](../../design/gui-org-invite-2026-12-17.md#可复现的差异)分别执行。登录与信箱采用合成账号、测试签发方和组织登记夹具。三套隔离的本机 daemon 使用独立设备密钥、真实 Tailcat 和回环中继。Chrome 经过会话 host 发请求，每次再独立读 IPC `org.list`，随后重载页面并读回一次。原页面两处提示都让人刷新。新版要说明这次没有加入，提醒核对账号及联系组织所有者，不提示退出原组织。邀请输入框去掉已退役的 v2 邀请示例，申请入口仍使用当前 v2 组织地址。

| 环境与操作 | 页面 | 读回 |
| --- | --- | --- |
| 1440 像素，第一台通过组织地址加入，第二台使用新的普通 v3 邀请 | 一次 `org.join`，`MEMBER_CONFLICT`。提示这台设备未能加入，核对账号、联系所有者和开放申请后的办法。 | 0 → 0。管理员开放申请后，手工申请并再次查询成功，1 → 1。管理员和新设备各见 3 台设备。 |
| 390 像素，第一台通过普通邀请加入，第二台使用新的普通邀请 | 同一拒绝。手工改走地址申请也返回 `MEMBER_CONFLICT`，提示核实原成员身份、保留原设备资格。 | 两次均为 0 → 0。管理员仍见 2 台设备。 |

两组目录与 ACL 成员均未改变。拒绝时对话框未出现横向溢出，页面错误和外联均为 0。上述 `MEMBER_CONFLICT` 是后台准入失败，只证明提示和失败读回，不计为新增设备成功。跨物理机、生产签发方、原生壳和安装包 UNKNOWN。

## 本地检查

- 邀请及申请提示的两个断言在旧代码上失败，改文案后 32 项通过。另加的邀请输入提示断言也先在旧示例上失败。
- 在 `gui` 中执行 `node_modules/.bin/vitest run tests/features/org/ tests/modules/dev04/org tests/daemon-request-host/app-composition.test.tsx tests/features/collaboration-guide/ --maxWorkers=2`，29 个文件 373 项通过。构建、`npm run verify:dev-product-parity` 和 `npm run verify:dev-browser-parity` 通过，双入口 17 项。
- `node --test --test-concurrency=1 tests/acceptance/org/{org-invite,org-surfaces,org-unknown}.acceptance.mjs` 分开指定 daemon 和 contract-mock。daemon 两项邀请与四项未知回执通过。初次被过滤的 contract-mock 邀请回执单独运行通过。
- `org-surfaces.acceptance.mjs` 整体 FAIL。基线和本次修改都通过第 138–143 行的无效邀请、零重试及未加入断言，随后在第 156 行等待成员私信提示时超时。基线为另一个未改动的工作树。保留原测试和失败结果，本次没有改私信代码。

## 复审后的最终提示

上表第一行记录初版。两种首次加入方式会导致不同的地址申请结果，页面仅凭这次拒绝无法辨认原记录。最终版本删除了「组织开放申请后，可用组织地址申请加入」这一建议。两种冲突都提示「请核对登录账号，并联系组织所有者核实原成员身份。请勿在原设备上退出组织」。地址申请用例另核对输入原样保留。修改前定向测试 1 项失败、32 项通过，修改后上述 373 项通过，重新构建成功。两种宽度分别再次核对邀请拒绝时的文字、页面无溢出、刷新前后组织均为 0。
