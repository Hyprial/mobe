# 合入开发分支后的邀请与名册复核

2026-12-22，关联 #1281、#1831。首次实测和受控复现见[原记录](README.md)。

## 版本和读回

- 在合入 `ac4d85e03` 前，先核对 `fe30fa6b5` 的合并预览。以同一组已核验的申请人和管理员在 Chrome 159 重开成员名册与私聊。两端各有一份相同编号、相同原文的测试消息，网页没有发送或申请写入。该次读取使用 `main-BbF1Nqm6.js`，后台保留原候选版本。
- 开发分支随后更新了信箱错误处理和名册刷新期间的操作。将 `ac4d85e03` 合入 `dd9d22c73` 得到 `7ff0d7603`，仅在变更记录手工保留双方条目。成员管理器和新增的回归测试逐字节不变。后续受控检查针对这个合并版本。

## 核验邀请与开放申请

对照反馈中的 `a699792`（#1281 留言 7900596518） 和 `0da9af5`（留言 7912044281） 对应源码。在隔离目录用临时探针组合仓库内的 `test_policy_and_address.py` 组织夹具和 `BetterAuthV1StubServer` 回环服务。将夹具的信箱创建交给同版本的凭据服务和 HTTP 传输。分别调用 `org.invite`（`verifyAccount=true`）及 `org.request_policy.set`（`accept=true`），每次只给创建信箱的接口注入一次错误，核对客户端请求次数、返回码与开关。

在 `a699792a1`、`0da9af5b7` 和 `dd9d22c73` 上，满额、限流、请求格式错误和服务故障四种响应都表现为邀请的 `SERVICE_UNAVAILABLE` 或开关的 `AUTHORITY_UNREACHABLE`。三个版本各测两个入口、四种响应。旧提示不足以判断原现场是否满额。

`7ff0d7603` 包含开发分支已引入的错误分类。增加一项同为 409 的无关冲突对照，两个入口共十次检查均符合预期。

| 信箱服务响应 | 核验邀请 | 开放申请 |
| --- | --- | --- |
| 409 `mailbox_limit_reached` | `ORG_MAILBOX_LIMIT_REACHED` | `ORG_MAILBOX_LIMIT_REACHED` |
| 409 `state_conflict` | `SERVICE_UNAVAILABLE` | `AUTHORITY_UNREACHABLE` |
| 429 `rate_limited`，要求等待 45 秒 | `RATE_LIMITED`，`retryAfterMs=45000` | `RATE_LIMITED`，`retryAfterMs=45000` |
| 400 `invalid_request` | `SERVICE_UNAVAILABLE` | `AUTHORITY_UNREACHABLE` |
| 503 `unavailable` | `SERVICE_UNAVAILABLE` | `AUTHORITY_UNREACHABLE` |

每例只发出一次信箱创建请求，正文为空对象。没有新增信箱或申请，原关闭的申请开关保持关闭。未连接外部账号服务、制造真实满额或清理信箱。每一版都核对了源码和测试的实际加载目录，未运行原报告中的安装包。

## 合并版本回归

- 在成员管理器的 `decisiontest` 包带竞态检查重复运行名册与公告相关测试十次，均通过。Python 转发、组织和邀请等 847 项、成员时限 103 项分别通过，两组有重叠。
- 网页构建 `main-DixwOr1g.js`，组织与私聊等单测 296 项、邀请和联系人验收 8 项通过。结构、模块、契约、生成物和相关静态检查共 22 项通过。
- E2E-025 通过，加入 4/4、目录 2+2、文件往返和清理均成功。E2E-030 的 v8 传输场景通过，未覆盖 CLI、外部登录与组织文件系统。

本轮没有在合并版本重复真实签发、加入或发送。对外部服务的真实错误原因仍无结论。网页粘贴 v4 后只读核对组织仍沿用原记录中的失败结果，等待 #1132、#1715。满额释放见 #1765。原记录的 KP-057、KP-485 和未验证范围保留，#1281 继续开放。
