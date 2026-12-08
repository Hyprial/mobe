# 迁移说明：模型账号命令改为顶层 `mobe provider`

适用：升级到包含 C1（provider-magpie 线，2026-12-08）的版本。没有迁移命令，也不自动改写任何文件；
需要人工（或 agent 照本文）处理的只有调用旧命令的脚本。

## 变化

- `mobe user provider list|login|logout` 已删除，不留别名；同样的操作改用顶层 `mobe provider list|login|logout`。
  三条命令仍只向 daemon 发 `user.provider.*` 请求，Key 与订阅账号由 daemon 写进模型网关。
- 网关里已有的 Key 与订阅账号不受影响，不需要重新录入；`mobe provider list` 列出的引用（`keyId`、`accountId`）
  与旧命令列出的相同。
- `--api-key-stdin` 改名为 `--stdin`。在终端里不带 `--stdin` 时，命令用不回显的提示读入 Key；
  stdin 不是终端又没有 `--stdin` 时以 `INVALID_ARGUMENT` 退出 1，不读 stdin。Key 不能写在命令行参数里。
- 新增 `mobe provider login <provider> --subscription`：订阅登录由 daemon 驱动。CLI 把 daemon 返回的链接和用户码
  在 stderr 上显示一次，不打开浏览器，然后等待 daemon 报告结束。
  - `done`：退出 0，`--json` 结果为 `{ok, provider, operationId, state}`。
  - `failed` 或 `canceled`：`MODEL_AUTH_UNAVAILABLE`，退出 1。
  - 等待结束时登录仍未完成：`SUBMIT_OUTCOME_UNKNOWN`，退出 1，`data` 带 `operationId` 和
    `nextSteps: ["mobe provider list"]`。这次登录不会被取消，daemon 仍可能完成它；先用 `mobe provider list`
    确认，再决定是否重新登录。
  - Ctrl-C：CLI 向 daemon 发一次取消，然后退出。
  - `--subscription` 与 `--stdin` 一起使用时以 `INVALID_ARGUMENT` 退出 1。
- `mobe agent provider` 在这个版本不变。
- daemon 方法 `user.provider.login.status` 新增可选参数 `waitSeconds`（0 到 900，只在本机 IPC 上可用，HTTP 投影拒绝它），
  规则见 `contract/identity/provider-key-methods.md`。不传时行为与以前相同。

## 需要做的

1. 调用 `mobe user provider …` 的脚本：去掉 `user`，例如

   ```sh
   mobe provider list --json
   mobe provider logout openai --key-id <keyId> --yes --json
   ```

2. 用 `--api-key-stdin` 从管道导入 Key 的脚本：改用 `--stdin`，管道里只放一行 Key：

   ```sh
   printf '%s\n' "$KEY" | mobe provider login openai --stdin --json
   ```

3. 需要订阅登录时在终端里运行，按 stderr 上的链接和用户码在浏览器里完成登录：

   ```sh
   mobe provider login codex --subscription
   ```

4. 解析结果的脚本：`list`、`login`（Key）和 `logout` 的 `--json` 键与旧命令相同，不需要改。

## 已知限制

- 订阅登录不提供粘贴回调地址的入口：CLI 不调用 `user.provider.login.callback`。厂商的登录流程如果要求把浏览器
  跳转后的回调地址贴回来，用这条命令无法完成。
