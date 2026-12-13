# 登出时在 issuer 吊销 refresh token（2026-12-08）

本文只记录已定的规则：t1rd 2026-12-08 的裁定，以及 #413、#415 的架构评审结论。实现见第 1 层 #413（凭据层）与第 2 层 #415（登出编排）。

## 目标与原则

- 登出时尽力在 issuer 吊销本机登录的 refresh token。
- **尽力而为**：吊销的任何结果都不阻塞登出，本机凭据照删（owner 原则）。
- 吊销结果对外以 `issuerRevocation` 报告；进入持久 journal；daemon 换代后，用同一 `operationKey` 重放时返回既有结果。

## 关键事实：已吊销的 refresh 被再次使用会整族吊销

依据：BetterAuth 1.7.28 dist 源码，只读源码，未在真实 issuer 实测。

- 用已吊销的 refresh 做 refresh grant（`refreshTokenReuseInterval` 部署值为 0），会触发 `invalidateRefreshFamily`，返回 `invalid_grant`。
- 对已吊销的 token 再次吊销（client 相同），同样触发 `invalidateRefreshFamily`。

整族吊销会登出该账号在该 client 下的**所有设备**。所以吊销一旦发出，本机就再也不能用这个 refresh 去刷新、去做 mint，也不能再吊销一次。

## 凭据层（身份凭据服务）

- **入口**：`IdentityCredentialService.revoke_refresh_token(home, *, issuer, client_id, transport, timeout=30.0, lock_held=False) -> str`，实现在 `core/domain/cells/kinds/user/onboarding/credentials/refresh.py`。`credentials/` 目录已到 7 个直接文件上限，所以吊销与刷新共用意图函数，不另开文件。
- **期限**（owner 裁定 2026-12-10）：`timeout` 同时约束锁等待、discovery 和 RFC 7009 POST，默认值取登录侧给一次 issuer 往返的同一期限（`_MINT_TIMEOUT_SECONDS`，即 `with_access_token` / `mint_org_join_proof` 的预算），不再另有常数。原先的 3.0 秒覆盖两个请求的合计：staging 验收的机器经出网代理实测 discovery 1.66 秒、POST 2.26 秒和 3.52 秒（空 token 的请求，端点答 400）。合计超过 3 秒，所以这条路径上的预算会耗尽；验收当次真实 logout 的回执确实是 `unreachable`，但回执不记原因，当次原因属推断。回执为 `unreachable` 时 refresh token 在服务端留到 30 天过期，离 issuer 更远的用户会落到同样的结果。调用方可以传更短的 `timeout`；`revoked` / `refused` / `unreachable` / `skipped` 的含义不变，logout 仍在任何结果下完成。
- **端点**：discovery 的 `revocation_endpoint` 只在与 issuer 同源时采用；请求不跟随重定向（KP-273）。
- **意图标记**：discovery 之后、POST 之前，把当前 refresh 的 SHA-256 写进既有的 `refresh-intent.json`，与刷新单飞用的是同一份文件、同一个函数。
  - 这一个标记同时挡住 CLI 刷新（`REFRESH_INTERRUPTED`）、mint（`NotLoggedIn`）和第二次吊销（`skipped`）。
  - 吊销之后不清意图。登出接着删除登录；下一次登录后的首次刷新会清掉这个陈旧意图。
  - 吊销前意图已指向当前 token 时，返回 `skipped`，不发送。
- **锁**：
  - 服务默认自己取身份锁，取不到就返回 `skipped`。
  - 只有 bootstrap 路径传 `lock_held=True`（它在 admission 起就持锁），服务仍会校验；校验不过同样返回 `skipped`。
  - 不凭「本进程持锁」跳过取锁：持锁判断是按进程而非按线程的，本进程另一线程（例如 serving relogin 的提交）持锁时不能并发吊销。
- **无泄漏**：返回值、异常与日志都不含 token。

## `issuerRevocation` 五值（契约描述原文同义）

| 值 | 含义 |
|---|---|
| `revoked` | issuer 确认吊销（HTTP 200） |
| `refused` | issuer 返回 4xx |
| `unreachable` | 试图联系 issuer 但未得到确认（discovery 失败、超时、3xx，或 POST 已发出而应答为 5xx 或未知），服务器上的登录可能仍有效 |
| `skipped` | 有意不发：无凭据、无吊销端点，或为安全不发（有未决 refresh 意图、锁被占、`lock_held` 校验失败） |
| `not-attempted` | 未进入吊销（没有可删的登录物） |

内部值 `attempted` 只存在于 journal，对外投影为 `unreachable`，不新增对外值。

## 登出编排

- **顺序**：
  1. 接受登出，在 journal 里持久化 `issuerRevocation = attempted`；
  2. 调吊销服务；
  3. 删除凭据之前，持久化吊销结果；
  4. 删除登录物；
  5. 写终态。
- **两个崩溃点**：
  - 在删除凭据处崩溃（吊销已返回）：同一 key 重放得 `revoked`。
  - 吊销请求进行中崩溃（记录停在 `attempted`）：重放得 `unreachable`。
  - 两种情况下，换一个新 key 登出都记 `skipped`（意图已指向当前 token），本地删除完成，不发生整族吊销。
- **issuer 与 client_id 的来源**：issuer 取 `settings.identityIssuer`，为空则记 `skipped`，不调用服务；client_id 取登录 profile，确保以签发时的 client 身份吊销。
- **A7**（#415 架构评审）：身份服务工厂、HTTP transport 与 profile 解析器由装配点注入，登出编排不自选。装配点有三个：daemon 应用的 `_assemble_onboarding`、promotion 的 `lifecycle/promoted.py`、bootstrap 的 `bootstrap/dispatcher.py`。未注入任一依赖的 gateway 不发送，记 `skipped`。

## 登出 `operationKey` 跨 daemon 世代返回既有结果（KP-274）

- **规则**：登出 key 已有终态记录或已有 `attempted` 记录时，不论 transport generation，都返回该记录，不报 `STALE_DAEMON_GENERATION`，不新开登出，不再吊销。这也覆盖 serving 登出后接手的 bootstrap daemon：两者共用同一个 `state_dir`，所以读的是同一份 journal。
- **为何登出不适用「换代即拒绝」**：
  - 登出会删掉登录，所以完成后的下一个 daemon 必然是新世代。
  - 客户端在换代后重试同一个 key，若被拒绝或新开一次登出，就会丢掉原回执里的吊销结果。
  - 更糟的是，新开的登出会再次触发吊销；对已吊销的 refresh 再次吊销会整族吊销。
  - 回执是持久事实，换代不改变它。
- **先例**：initialize 回执本就有意跨 generation 读取（`account_lifecycle.observe_account`）：新 generation 不得把已完成的账户报成未初始化。
- **范围**：只放宽登出。非登出操作换代后仍报 `STALE_DAEMON_GENERATION`，有对照测试；错误码本身不变。
- **规范落点**：`contract/` 中没有「换代即拒绝」的规范。按 generation 做幂等原是 `request_catalog/onboarding/state.py` 的实现规则，设计出处是 `docs/design/packaging-host-split-20261113/BACKEND-CONTRACT.md` 的「initialize/device/logout 的 generation 幂等」。本条的契约侧描述写在登出结果 schema 的 `description` 里。

## mint 映射（同批裁定，KP-271/KP-273）

refresh 意图一旦落盘，重试已无用（下次必是 `REFRESH_INTERRUPTED`）。所以：

- 意图已落盘后的 mint 失败（token 请求 3xx、5xx、超时、应答丢失或畸形），首次即报 `NotLoggedIn("relogin-required")`。
- 意图未落盘的失败（discovery 失败含 3xx、连不上、锁忙），以及 issuer 应答 200 但未轮换、核心已清意图的情形，仍报 `IssuerUnavailable`。
- 判据是盘上意图本身，不按错误码猜测；refresh 核心与 CLI 刷新路径不变。

## 结构备注

`request_catalog/onboarding/state.py` 为 999 行，贴着 1000 行门；该目录已有 7 个直接文件。下一次改动它之前须先拆分。

## 未测

真实 BetterAuth 上的吊销只用按 1.7.28 源码语义写的本机假 issuer 验证过：**UNKNOWN**。
