# 反馈 26 · 同一账号在第二台设备上重新入组

2026-12-17。跟踪 #1136 与 [KP-365](../../reference/known-problems.md#kp-365-已有成员的第二台设备不能用一次性链接加入)。基线 `359498bca` 的[失败现场](conflict.md)与本次复验分开记录。#1154 修正提示，#1155 增加账号核验，本轮验证含两者的产品提交 `4174b3bae`。使用方法见[邀请指南](../../guides/migration-org-invite-v3.md)。

## 怎么复现

1. 准备相互隔离的管理端 A 和成员端 B、C。B 和 C 登录同一账号，设备密钥不同。A 是另一账号的组织所有者。每种首次入组路径使用独立组织和三个空目录。测试凭据、链接、用户标识、设备公钥和原始请求不入仓。
2. A 创建工作组织。B 分别从下表的三条路径加入，确认 A、B 两台设备可见，B 角色为成员。A 关闭公开申请，核对 `org.network` 的开关、登记服务中的公开地址已清空、读取 `org.address` 返回 `ORG_REQUESTS_CLOSED`。C 已登录，`org.list` 仍为空。
3. A 在「组织 → 邀请」点「生成邀请链接」，不勾选「兼容旧版客户端」。确认一次 `org.invite`，参数仅有 `org` 和 `verifyAccount: true`，拿到新的 v4 链接。关闭弹窗，页面移除链接。C 选择「用邀请链接加入」，粘贴后提交。期间未调用 `org.request` 或更改申请开关。
4. 用独立 IPC 读 A、B、C 的 `org.list`。刷新 C 的页面后再次读取，并在成功时检查组织切换器的当前项。比较 A 在 C 提交前后对目录和 ACL 两个空间的 `orgfs.members` 完整结果。两份列表均逐项相等，包括原席位、权限和加入时间。同时核对公开申请保持关闭。
5. 另跑命令行。A 用 `mobe org invite <org> --verify-account --json`，B、C 分别运行 `mobe org join - --json` 从标准输入读取邀请。先用 B 已消费的链接尝试让 C 加入，再发全新邀请。对成功的设备再提交一次同一链接。

## 浏览器和设备实测

同一台主机上使用三个真实 daemon、三套独立密钥、原生 actor、真实 Tailcat 与本地中继，A 与受邀端分别打开正式 GUI 会话。使用 Chrome 的 1440 和 390 像素视口。签发服务使用测试仓库的 BetterAuth v1 HTTPS 夹具，补充三个独立合成会话。使用临时证书、真实信箱客户端和 RS256 请求签名，组织端经 JWKS 验证。账号、会话建立和组织登记由测试夹具提供。浏览器没有拦截请求或替换应答。

| B 如何首次加入 | C 用全新 v4 邀请的结果 | C 刷新前后可见组织 | A 的设备数与原成员 |
| --- | --- | --- | --- |
| 新版核验邀请，1440 | PASS。两次生成和两次加入均为 HTTP 200。两条签名请求绑定不同设备密钥。 | 1 → 1，当前项为成员 | 2 → 3，B 仍为成员 |
| 组织开放时用地址申请，390 | PASS。先完成 B 的申请，再关申请。C 使用新邀请，HTTP 200。 | 1 → 1，当前项为成员 | 2 → 3，B 仍为成员 |
| 旧版普通 v3 邀请，390 | **无法换机**。原记录无已核验的账号，C 返回 HTTP 500 和 `MEMBER_CONFLICT`。保留输入，提示核对账号、联系所有者、保留原设备。无成功提示。 | 0 → 0 | 2 → 2，B 仍可使用 |

- 新邀请首次加入和地址首次加入两组，签发记录里的原账号与 B 一致。旧版组没有这项证明。三组均未改变原有目录及 ACL。不用同名匹配替代账号核验。
- 成功场景再交同一链接均返回 `INVITE_CONSUMED`。命令行中，C 拿 B 的旧链接也被拒绝，组织数仍为 0。改用全新邀请后加入成功。A 和 C 都看见 3 台设备。
- 原设备读取本地目录有延迟。一次网页场景中 B 先看到 2 台，19 秒后看到 3 台。一次命令行观察 24 秒时仍为 2 台。新建独立环境重跑，延长到 150 秒的观察窗口，B 在第 39 秒自行更新为 3 台。期间只读列表，未重启或再次加入。这些耗时是单次记录。
- 另用受控信箱延迟返回。两次入组各有一次 `REQUEST_PENDING`。此时受邀端组织数仍为 0，输入保留，倒计时内不能再次查询。手动查询后成功。B、C 合计只有两次向信箱提交，未重复申请。该组使用合成核验结果，不计入 HTTPS 签名组。
- 三组浏览器均检查弹窗横向宽度、页面抛错、对外网页请求，以及地址栏与两种 Web 存储不含邀请链接。未发现越界、页面异常或泄露。原生壳、发布包、跨物理机、线上签发方、系统直接唤起和长时断网为 UNKNOWN。完整的 `org-surfaces` 验收仍保留[基线私信断言失败](conflict.md)，本线未修改私信或群聊。

## 回归检查

- #1155 首轮复审发现旧组织能签发却无人处理。旧目录缺文件和缺状态的两例先失败，损坏目录仍能签发的一例先失败。签发与收件复用目录状态分类后定向 17 项通过。22 文件合计 1,077 项通过。
- 接线前的请求契约、命令行、策略和真实信箱调用 4 项失败。接线后重新生成声明和客户端，修正传参断言。按 `git grep` 选取直接调用者及声明投影，共 65 个测试文件。用 `uv run --no-sync pytest --collect-only -q`、`-qq` 交叉核对 1,429 项，用 `uv run --no-sync pytest -q -rsx` 实跑 1,428 通过。既有 `tests/daemon/org/test_org_join_identity.py` 中的 OrgFS 作者身份用例为 XFAIL，未计通过。补充签名比对后，`uv run --no-sync pytest -q tests/daemon/org/network/request_mailbox/test_daemon_wiring.py tests/daemon/identity/org_request_mailbox` 通过 23 项。
- GUI 首批 5 项修前失败。追加限流、失败指引、错误步骤和链接回执检查后，三文件定向 67 项通过。运行 `gui/node_modules/.bin/vitest run --root gui tests/features/org/ tests/modules/dev04/org tests/daemon-request-host/app-composition.test.tsx tests/features/collaboration-guide/ tests/features/settings/contract-gap.test.ts --maxWorkers=2`，30 文件 396 项通过。两组数字有重叠。
- `node --test --test-concurrency=1 gui/tests/acceptance/org/org-invite.acceptance.mjs` 在 daemon 和 contract-mock 两个驱动下共 4 项通过。覆盖未登录核验没有降级、兼容模式网络未就绪、成员服务夹具、契约应答。真实三设备验收另列于上表。
- `npm --prefix gui run` 的 `typecheck`、`client:reference:check`、`verify:dev-product-parity`（400 个来源）、`build`、`verify:dev-browser-parity`（17 项）通过。共享组件为 `InviteDialog.tsx`、`OrgDialogView.tsx`，控制器为 `use-org-entry-controller.ts`，统一使用 `org-request-api.ts`。请求路径及模拟数据来源门通过。两份 daemon 声明检查与 `./contract/run-all.sh --isolated-only` 通过。完整仓库回归以 #1153 的运行记录为准。

## 集成回归和修正

- #1153 合入 #1155 后，运行 `49869409935` 的 pytest 第 2 片失败。用 `uv run --no-sync pytest tests/daemon/org/network/status/test_directory_quarantine_wiring.py::test_every_product_directory_store_construction_injects_quarantine -q` 复现 1 项失败。邀请轮询只读组织状态，却构建了未注入共享异常设备记录的目录。提交 `1c4891d7d` 抽出原有的组织状态读取函数，签发、轮询和目录共用，不创建新的设备目录，不改校验规则。
- 目录与邀请定向 73 项通过，组织生命周期和身份相关的 72 项通过。用 `git grep` 查找目录构建、组织状态分类、异常设备诊断与邀请轮询的调用文件，加上前两轮文件及请求信箱、身份核验套件，去重后仅传文件给 pytest。用 `--collect-only -q` 和 `--collect-only -qq` 核对逐文件之和，均为 144 文件 3,029 项。运行 `uv run --no-sync pytest -q -rsx`，3,028 通过，1 项仍是上文的既有 XFAIL。各轮有重叠。
- 再跑三套独立 daemon 和 HTTPS 测试签发服务。管理端和新设备均见 3 台，旧设备在 24 秒时仍见 2 台。新建独立环境，延长观察窗口后，旧设备在第 41 秒显示 3 台。两次目录与 ACL 均未变。
- 未测试操作系统唤起客户端。原提示只有「打开链接」，新增的具体入口断言先失败。提交 `5ee7cf423` 明确让受邀人登录后选择「用邀请链接加入」并粘贴链接，保留核验原账号和保持管理设备在线的提示。定向断言及上述 396 项前端测试、双入口 17 项、邀请验收 4 项均通过。用新版界面重新完成两次核验邀请，签名请求的设备密钥不同。新设备刷新后仍在组织中，旧设备在第 30 秒看到 3 台，复用链接仍被拒绝。

## 校时、命令清单和预览

- 集成分支的早期架构评审 `49873912047` 指出，系统时钟往回调后，已有邀请还没到期就会停止收件，再签发可能覆盖原记录。把测试时钟调回 1 毫秒和 30 秒，分别复现轮询停止与重新签发后原游标消失。另一个失败用例中，已签名请求的签发时间到了邀请截止点，本地时钟却慢了 1 毫秒。
- `6e52ec579` 保留签发时的最长一小时检查，轮询和登记保留原有绝对截止时间，原请求占用和游标不变。管理设备的当前时间或已核验的请求签发时间任一到截止点都拒绝。用例只传入时间参数，未改系统时钟。未验证管理端和签发服务同时严重失准。运行 `uv run --no-sync pytest -q tests/daemon/org/network/request_mailbox/invitations/test_voucher.py`，3 项失败转为全部 8 项通过。相关的信箱、席位、签发套件 20 个文件共 152 项通过。
- 复审发现 `check_cli_help_inventory.py` 未登记新增参数。原检查先失败。用 `uv run --no-sync python scripts/verify/check_cli_help_inventory.py --write` 生成，只改动 `org invite` 和别名 `org group invite` 的选项及 `org join` 帮助。去掉 `--write` 复查 286 个节点一致。清单与命令行相关的 7 个文件、118 项通过。
- 默认发核验邀请时，预览只有 v3 示例，页面正确拒绝了版本不符的结果。OpenAPI 用例失败，邀请验收等不到结果弹窗，长文本测试的四个视口都等待链接超时。提交 `69ec848fd` 在原契约中补充 v4 成功示例，保留旧例，重新生成客户端与声明。页面仍严格核对组织和链接。双驱动邀请验收 5 项通过，其中 daemon 3 项、契约预览 2 项。运行 `npm --prefix gui run test:long-text`，375、390、760、1440 四种宽度各检查 27 个视图，未发现越界或页面错误。预览链接为不可使用的示例。
- 在前述组织界面测试上加 `tests/contract-mock/`、`tests/daemon-request-host/contract-mock-loopback.test.ts`，使用 `--maxWorkers=1`，39 个文件、820 项通过。预览和正式页面静态比对、17 项浏览器对照、请求路径与模拟来源检查均通过。

## 集成提交 e9ddcd9d1 的复测和命令快照补正

- 两项 390 像素宽的 Chrome 复验。通过组织地址首次加入的成员，在关闭公开申请后可凭新邀请登记第二台设备。管理端和新设备看到 3 台，原设备 10 秒后也看到 3 台。旧 v3 未核验账号的对照组返回 `MEMBER_CONFLICT`，设备数仍为 2，第二台成员设备的组织数仍为 0。两组原成员与 ACL 均未变化。
- 使用前述 HTTPS 签名夹具，将每条请求在组织端的可见时间推迟 7 秒，分别通过新邀请加入原设备和第二台设备。两次都先显示等待，倒计时期间保留输入、无法查询且仍未入组。每台设备手动再次查询一次后成功。签发服务只记录到两个请求、两把不同设备公钥，两次重用均返回 `INVITE_CONSUMED`。原设备 4 秒后看到 3 台。此组验证了签名路径，先前合成核验结果的记录保留。上文邀请验收首批 4 项，补上预览示例后为 5 项。
- 集成 CI 运行 `49879938943` 的第 3 分片中，`tests/shell/cli/surface/test_cli_surface_snapshot.py::test_cli_surface_matches_committed_snapshot` 失败。帮助清单已收录新选项，独立的命令契约仍缺失该选项。用 `uv run --no-sync pytest -q tests/shell/cli/surface/test_cli_surface_snapshot.py::test_cli_surface_matches_committed_snapshot` 复现 1 项失败。
- 执行 `uv run --no-sync --python 3.12 python scripts/verify/update_cli_surface_snapshot.py`，并用 `--output` 再生成到独立文件。两份文件逐字节相同。逐项比较 287 条路径，只有 `mobe org invite` 和别名 `mobe org group invite` 增加可选的 `--verify-account`，默认关闭。原失败项转为通过，`check_cli_help_inventory.py` 核对 286 个帮助节点通过。命令快照、帮助、组织 CLI 和引用清单的 17 个文件按两次收集结果核对，共 206 项通过。
- 架构检查运行 `49884499352` 要求补充契约与原生模块证据。上述集成运行的静态任务 `153712502949` 已通过生成物复核和模块边界检查。原生清单 `tests/integration/native_harnesses/resident_metadata/native_origins_b_h.py` 第 494–498 行将邀请接口、登记、轮询、编解码和签发操作分别登记为 `resident`。用 `uv run --no-sync pytest -q` 复核同目录上一级的 `test_native_resident_inventory.py`、`test_native_resident_tripwires.py` 与 `test_native_binding_tripwires.py`，888 项通过。

## 2026-12-19 V13.2 反馈复核

反馈人使用 internal `0.5.6.3+gbf5f3e4`、macOS arm64、同机隔离环境和两种设备身份。第一台设备用默认 CLI v3 加入新组织后，第二台执行 `mobe org join - --json`，全新 v4 邀请先返回 `REQUEST_PENDING`，约 12 秒后再次使用全新 v4 返回 `MEMBER_CONFLICT`，组织列表仍为空。另一已有组织的 v4 对照成功。此轮没有通过网页和 CLI 的同账号第二台设备验收，继续跟踪 #1136。该记录不推翻前面隔离环境的成功样本，二者使用的组织状态和邀请路径不同。
