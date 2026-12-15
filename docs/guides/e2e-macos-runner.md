# macOS 隔离 E2E：`macos-e2e` runner 运维手册

状态：2026-12-12 随 Gap 2 建立。工作流是 `.github/workflows/e2e-macos-isolated.yml`。2026-12-15 起，`nightly-auto.yml` 在 dev 上为 nightly 新候选自动派发。运维者负责 runner 注册、主机准备和首次验收。

本文用 `<org>`、`<repo>`、`<runner-host>`、`<runner-user>`、`<runner-name>`、`<dev SHA>`、`<run-id>` 作占位符。不要把真实主机名、IP、内网地址、用户名、人名或任何密钥写进仓库、工单或 PR。

## 它做什么

工作流在专用 macOS runner 上执行：

```bash
contract/e2e/run-isolated-gate.py E2E-007 E2E-011
```

- E2E-007 用假 Lark worker 验证 WebSocket 就绪边界，不需要真实 Lark App。
- E2E-011 把 domain 钉到 loopback accounts stub，用标准库 pty 驱动交互分支，停在真人扫码之前。registry 中整个场景的 `real_environment_required: true` 仍指后续真实 App 创建与扫码部分；CI 不把那部分记成 PASS，也不把 registry 标记改成 false（KP-431）。
- 两个场景都不需要凭据或 Lark 外网端点。安装依赖时仍需要访问 GitHub 与 uv/Python/Rust 的下载源。
- 本工作流不迁移其他 credentialed 场景，不安装 `lark-cli`，不读取宿主登录状态，也不使用签名账户或签名 keychain。

工作流只接受 dev 上的 `workflow_dispatch`，输入 `sha` 必须是完整 40 位小写十六进制提交且是 `origin/dev` 的祖先。被测提交进入独立 detached worktree；证据检查器来自工作流自己的 dev checkout。

`MOBE_E2E_EXPECT_SHA` 必须等于输入 SHA，不能用 dispatch 时的 `GITHUB_SHA` 代替。其余 run 级 home、state、root、tmp 和 Claude 配置目录都在 `RUNNER_TEMP/e2e-macos` 下，权限为 700。并发组不取消，一台 runner 同时只执行一个 run。

## a) 在 Mac 上注册 GitHub Actions runner

1. **用组织 runner group，限定所选工作流。** 在组织设置 → Actions → Runner groups 新建组（例如 `macos-e2e`）：
   - Repository access：Selected repositories，只选 `<org>/<repo>`；
   - Workflow access：Selected workflows，只填 `<org>/<repo>/.github/workflows/e2e-macos-isolated.yml@refs/heads/dev`；
   - 不授予其他仓库或工作流访问权。

   如果组织设置没有 Selected workflows，不要退回到无法按工作流限制的仓库级 runner 直接上线，先报负责人决定。
2. **使用独立的标准 macOS 用户。** 新建非管理员 `<runner-user>`，只运行这个 runner。它必须与签名账户不同，不能访问签名 keychain、开发者证书、发布凭据、个人浏览器会话或其他生产状态。runner 不需要图形登录。
3. **主机前置条件：**
   - Xcode Command Line Tools，提供 `git` 和本机编译链接工具；
   - `rustup`，工作流会安装 Rust 1.93.1 并构建原生引擎；
   - 可访问 GitHub 以及 uv 下载 Python 和依赖的地址；`uv` 由工作流中钉住版本的 action 安装。
4. **注册。** 在 runner group 页面选择 New runner，按页面命令下载并解压，然后以 `<runner-user>` 执行。注册令牌只使用一次，不保存：

   ```bash
   ./config.sh --url https://github.com/<org> --token <registration-token> \
     --runnergroup macos-e2e --labels macos-e2e --name <runner-name> --unattended
   ```

   GitHub 会自动添加 `self-hosted` 和 `macOS` 标签，但工作流故意只写 `runs-on: [macos-e2e]`。仓库策略禁止给它加 `self-hosted`，也禁止其他作业使用这个自定义标签。不要把 `macos-e2e` 加到签名 runner 或其他 runner 上。
5. **安装常驻服务。** 先安装好 `rustup`，再在 runner 目录执行：

   ```bash
   ./svc.sh install && ./svc.sh start
   ```

   服务记录安装时的 `PATH` 到 runner 目录的 `.path`。之后若调整 `PATH`，同步更新 `.path` 并重启该 runner 自己的服务。以 GitHub 官方 runner 文档核对 launchd 服务在无人图形登录和主机重启后的行为。

## b) 公开仓库的安全规则（MUST）

- runner group 只服务 `.github/workflows/e2e-macos-isolated.yml@refs/heads/dev`，不得用于 `pull_request`、`pull_request_target`、schedule 或其他工作流。
- 仓库策略 `e2e_runner_offenders` 要求唯一作业 `isolated-macos` 保留 dev 守卫和精确的 `[macos-e2e]` 标签；`unhosted_runner_offenders` 另外拒绝 PR 工作流使用任何非托管 runner。
- fork PR 工作流设置为所有外部贡献者均需审批。这个设置是纵深防御，不能替代 runner group 的工作流限制。
- `<runner-user>` 不保存任何 Lark、签名、云、SSH 或个人凭据。工作流本身不引用 `secrets.*` 或 `vars.*`，不使用 GitHub environment，token 只有 `contents: read`，checkout 不保留凭据。
- 不在该主机上运行签名、公证或发布作业。不要把签名 keychain 解锁后交给这个账户。
- 操作系统和 runner 程序保持更新。runner 退役时停止并卸载它自己的服务，用移除令牌注销 runner，再删除 `<runner-user>` 和其目录。

## c) 验收

首次手动验收前，运维者完成注册和前置条件，确认工作流已合入 dev 并取得负责人批准。不要把本地场景通过写成真实 runner PASS。

1. **前置检查。** runner 在受限 group 中显示 Idle；账户不是签名账户；`git`、编译工具和 `rustup` 可用；没有为此作业配置任何 secret 或 environment。
2. **在 dev 上派发。** Actions 页选择 “E2E macOS isolated” → Run workflow，分支 `dev`，填写当前完整 dev SHA；或：

   ```bash
   gh workflow run e2e-macos-isolated.yml --ref dev -f sha=<dev SHA>
   ```

3. **期望 PASS。** 作业摘要包含 `## macOS isolated E2E PASS` 和 `evidence artifact: e2e-macos-isolated-evidence-<run-id>-<attempt>`。artifact 保留 5 天，只含 `diag`：`E2E-007.log`、`E2E-011.log`、`steps.tsv` 和 `mobe-under-test.tsv`。后两者用于核对场景步骤和被测树 HEAD。
4. **判决不是 PASS 时：**
   - `FAIL`：场景断言失败或 gate 以其他非零码退出。单个场景退出 2 会在 gate 层成为 FAIL，没有单独的 BLOCKED 作业判决。先看摘要中每个红场景的第一条 `RESULT FAIL` / `RESULT BLOCKED` 行。
   - `INCOMPLETE`（gate 退出 4）：至少一个场景拒绝在该机器运行。读 `RESULT REFUSED` 行并补齐环境；不得设置 `MOBE_E2E_ALLOW_UNISOLATED_DAEMON` 绕过拒绝。
   - `ABORTED`（退出 130）：进程在场景外被中断；它不是产品 PASS 或 FAIL。
   - `NOT-RUN`：输入校验、依赖安装或原生引擎构建在 gate 前失败。
   - 证据检查失败：没有 artifact。检查器只报告文件名和命中类别，不打印配置值。不要为消除命中而放宽扫描规则。
5. **记录结果。** 在 PR 或发版证据中写明真实判决、运行链接、被测 SHA 和 attempt；本地预跑与真实 runner 验收分开记录。

## d) 运行后清理检查

工作流最后的 `if: always()` 步骤移除 detached worktree、`RUNNER_TEMP/e2e-macos`、当前用户遗留的 `/private/tmp/mobe-four-lark-*` 与 `/private/tmp/mobe-e2e011-*`，以及 `/tmp/mobe-e2e-trace-<run-id>.tsv`。

验收后由运维者确认：

- `RUNNER_TEMP` 下没有 `e2e-macos`；
- `/private/tmp` 下没有本 run 遗留的两个场景目录；
- `/tmp/mobe-e2e-trace-<run-id>.tsv` 不存在；
- 没有本 run 启动的 daemon 或测试进程残留。

安装步骤会临时提高文件描述符软限并打印读数；运行 gate 的步骤不提高它。如果日志出现 precompile partial 或启动超时，先保留证据并归因，不要修改运行步骤的资源限制来制造绿色。
