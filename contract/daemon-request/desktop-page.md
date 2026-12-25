# 桌面页面的本机连接

桌面 app 的每个窗口在本机入口（与命令行同一个 socket 或 named pipe）上声明自己是页面。页面只能调用页面目录里的方法，不能自报身份。

## 握手

窗口打开一条连接，发一行，并一直保持它；连接断开，会话就结束。

```json
{"version": 1, "id": "1", "method": "page.open", "params": {"compat": 1, "appVersion": "0.5.7", "window": "w-1"}}
```

答复的 `result`：`session`（之后每次调用都带上）、`compat`、`daemonVersion`、`phase`（`bootstrap` 为尚未登录，`serving` 为已登录）、`owner`（没有登录时为 null）。

- `compat` 只管握手和调用的格式，两边必须相同；不同就无法通信，整页提示更新哪一边。某个方法变了不加这个号，只停用那个方法。
- 同一个 `window` 重连后仍能使用自己的预览和登录操作，别的窗口不能。
- 最多同时 32 个窗口，不占命令行的连接名额。
- 登录、登出或 daemon 停止时会话作废。已经接受的调用先答复，再关闭握手连接。

## 调用

每次调用用一条新连接，`version` 为 2，并带 `page`：

```json
{"version": 2, "id": "2", "method": "agent.list", "params": {}, "page": "<session>"}
```

### 方法清单

`page.methods`（无参数）返回这个窗口现在能调用什么：`phase`、`daemonEpoch`、`catalogDigest`（由本次清单算出，清单变了就变）、`settling`、`problem`，以及 `methods`，每项有 `name`、`callable`、`state`、`mutates`、`reason`、`timeoutSeconds`，订阅类另有 `"mode": "server-stream"`。版本不提供的方法不在清单里。订阅类在清单里，但 `callable` 是 false、`reason` 是 `PAGE_STREAM_UNAVAILABLE`：这个入口还不支持订阅。

握手后取一次。`settling` 为 true 表示还有方法会自己就绪（daemon 正在恢复），每 2 秒再取，变为 false 就停。`problem` 不为 null 时 `settling` 一定是 false：`RESTORE_STALLED`（恢复超过 120 秒没有结束）、`RESTORE_FAILED`（恢复失败，daemon 正在退出）。页面显示原因和「重新检查」，用户点了再取一次；`RESTORE_STALLED` 时恢复可能还在走，窗口重新获得焦点也取一次；恢复后来完成时，`problem` 变回 null。不要按 `state` 判断要不要再取：需要登录、或在这个阶段永远不可用的方法也写 `not-ready`，会一直轮询。

不认识页面的 daemon 只接受 `version` 1，因此会答 `VERSION_MISMATCH`，不会执行。

## 错误码

前三个只答复给页面，其他调用方不会收到。

| 错误码 | 含义 | 这次执行了没有 | 页面怎么做 |
|---|---|---|---|
| `PAGE_INCOMPATIBLE` | 握手的格式不同，无法通信；`data.update` 是要更新的一边（`app` 或 `daemon`） | 没有 | 整页提示更新哪一边 |
| `PAGE_SESSION_ENDED` | 会话已作废 | 没有 | 重新握手 |
| `PAGE_SESSION_LIMIT` | 已有 32 个窗口 | 没有，也没有打开会话 | 提示「请先关掉一个窗口」 |
| `SUBMIT_OUTCOME_UNKNOWN`（查询或取消登录时） | daemon 重启后不再记得这次登录 | 不知道：登录可能已经成功 | 先重新握手并看 `owner`，确认现在是谁登录；不要显示为登录失败，也不要自动重新登录 |

答复丢失或 `IPC_TIMEOUT` 表示结果未知；写操作不自动重发。
