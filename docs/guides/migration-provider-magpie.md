# 迁移说明：模型账号命令改为顶层 `mobe provider`

适用：升级到包含 C1、C2（provider-magpie 线，2026-12-08）的版本。没有迁移命令，也不自动改写任何文件；
需要人工（或 agent 照本文）处理的只有调用旧命令、旧设置的脚本。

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

## `workerProxy` 设置已删除

C2 按设计第 21 条删除：mobe 不再管理 worker 访问上游的代理。

- `workerProxy.url`、`workerProxy.vendors`、`workerProxy.noProxy` 三个键已删除。`mobe config set workerProxy.…`
  现在以 `INVALID_CONFIGURATION` 退出 1，不改 settings.json。
- settings.json 里残留的 `workerProxy` 段不再读取，有没有它启动结果相同；可以删掉，不删也没有影响。
- `mobe ps`、`mobe ping` 的输出不再有 `workerProxy` 块；`agent.start` 不再返回 `WORKER_PROXY_SETTINGS_INVALID`、
  `WORKER_PROXY_URL_INVALID`、`WORKER_PROXY_VENDORS_INVALID`；daemon 启动时不再提示 `daemon.proxy.absent`、
  `daemon.proxy.settings_invalid`。
- 绑定逻辑模型的 worker 只连本机 Magpie 网关，启动时 `NO_PROXY`、`no_proxy` 自动加上网关地址和回环名；
  访问模型上游的代理由 Magpie 自己的运行环境负责（设计第 21 条）。worker 仍沿用 daemon 自己环境里的代理变量。

需要做的：

1. 删掉脚本里的 `mobe config set workerProxy.…` 调用。
2. 读取 `ps`、`ping` 中 `workerProxy` 块，或按 `WORKER_PROXY_*` 错误码分支的脚本：删掉这部分。
3. 模型请求需要经代理出网时，把代理放进 Magpie 网关进程的运行环境；mobe 没有对应的设置。

## 创建和启动成员

原先在 `agent.start` 顶层发送 `provider` 或 `model` 的客户端需要更新。新建成员时，把实际的限定模型 ID、harness 和模式一起放入 `modelConfiguration`。CLI 可用 `mobe agent create --name worker --harness claude --mode headless --model group/work`，再用 `mobe agent start claude --name worker --headless` 启动。`group/work` 须替换成网关目录里已启用的条目。

已有成员启动时沿用当前绑定。原脚本若每次启动都传 `--provider`、`--tier` 或 `--model`，应从启动命令移除这些参数；需要切换模型时走下面的配置流程。

## 改模型

成员的模型只来自它的逻辑模型绑定，改模型用 `mobe agent model configure`（先 `mobe agent model status`
读出 `--binding-revision` 与 `--cell-revision`）；直接改 cell 文档里的 `model` 而绑定不跟着改，会被拒绝，
成员保持运行但不收新任务。

- 绑定定稿后，运行中的成员原地重启到新模型。定稿失败时成员同样保持运行、不收新任务；
  用 `mobe agent model cancel` 取消该操作后，成员回到旧绑定继续收任务。
- 新进程握手失败时不再回退到旧模型（KP-390）：旧绑定已被取代，agent 停下，`last_error` 同时写明握手失败原因与
  `MODEL_CONFIGURATION_CONFLICT: bind/revision-mismatch`。用 `mobe agent model configure` 改回旧模型，
  或排除故障后 `mobe agent start`。

## 已知限制

- 订阅登录不提供粘贴回调地址的入口：CLI 不调用 `user.provider.login.callback`。厂商的登录流程如果要求把浏览器
  跳转后的回调地址贴回来，用这条命令无法完成。
- Windows 上不能经 Magpie 使用模型：`mobe provider` 的命令返回 `SERVICE_UNAVAILABLE`，绑定逻辑模型的成员
  启动被拒。本线只交付 macOS 和 Linux，登记为 KP-225。

## Jev

先在 Magpie 启用 TypeSafe 实例与所需模型。创建或更改绑定时，daemon 用普通网关凭据向 `/v1/systemone` 发送一次最小推理。拒绝时，绑定失败信息里的 `gatewayStatus` 保留网关 HTTP 状态码。启动已有绑定仅检查网关身份。
首次启动可用 `mobe agent start jev --name decider --model typesafe/jev-latest`，实例 ID 不同时使用实际 ID。
后续用 `mobe agent start jev --name decider`。Jev 只支持 headless，且不恢复会话。
省略请求的 `model` 会使用绑定模型，同一实例内已启用的模型可按限定 ID 或该实例内的短名选择。
`script.ready` 报告绑定模型、绑定实例与 `credentialSource=gateway`。上游认证由 Magpie 持有。
