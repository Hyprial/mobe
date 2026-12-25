# E2E-004 飞书受控运行：自托管 Linux ARM64 runner 运维手册

状态：2026-12-08 起草；2026-12-12 按实测更正 runner 为 Linux ARM64，原文写成 macOS 是文档错误（KP-431）。工作流 `.github/workflows/e2e-lark-credentialed.yml` 与本文
同一 PR 提交，合入 dev 后才能触发（顺序见 d)）；runner 注册、`lark-e2e` 环境配置与首轮验收由运维者按本文完成，完成前该工作流一律
BLOCKED（红）或 NOT-RUN（红），不会出现绿色。

本文用占位符代替真实值：`<org>`、`<repo>`、`<runner-host>`、`<runner-user>`、
`<operator>`、`<runner-name>`、`<lark-cli-path>`、`<dev SHA>`、`<run-id>`。不要把
真实主机名、IP、内网地址、用户名、人名、群聊 id 或任何密钥写进仓库、工单或 PR。

## 它做什么

E2E-004（`contract/e2e/run-feishu-roundtrip.py`，契约见
`contract/e2e/04-feishu-roundtrip.md`）用一个真实的飞书测试用户经 `lark-cli` 发消息，
由隔离的 Python adapter 持有批准测试 App 的连接，验证用户 → adapter → harness →
adapter 往返。测试用户的登录是交互式设备授权，托管 runner 上做不了，所以这条场景跑在
一台由运维者维护登录状态的自托管 Linux ARM64 主机上。

工作流只接受 `dev` 上的派发。`nightly-auto.yml` 每晚为新候选派发，维护者也可单独派发。无需环境审批，按 runner 可用性和并发组排队执行。
2026-12-09 起，`lark-e2e` 环境只保留 Deployment branches 策略（仅 `dev`），不再配置
Required reviewers；变更前为 `required_reviewers=allenwoods`。测试凭据仍不暴露给 PR 或
fork 工作流。

- 输入 `sha` 必须是 40 位十六进制、且是 `origin/dev` 祖先的提交，否则拒绝；
- 被测提交检出到 `RUNNER_TEMP` 下单独的 worktree，证据检查脚本始终来自工作流所在的
  dev 版本；
- App id 与 App secret 来自环境 secret，群聊 id 来自环境变量，只进入运行步骤与证据
  检查步骤；
- 运行器退出码 0/1/2 记为 PASS/FAIL/BLOCKED，未启动记为 NOT-RUN，只有 PASS 时作业
  为绿；
- 证据上传前逐文件检查 App secret、群聊 id 与 token 形状，命中即失败且不上传；
- 同一时间只允许一次运行（并发组不取消），因为测试 App 的事件流只能被一个连接持有；
- 每次运行的目录都在 `RUNNER_TEMP` 下，最后一步 `if: always()` 清理。唯一例外是场景
  自己的工作根：运行器有意使用短临时目录，避免嵌套 daemon 的 socket 路径超过平台上限；
  它由运行器自己删除，被杀掉的运行留下的由清理步骤删除。

## a) 在 Linux ARM64 主机上注册 GitHub Actions runner

1. **用组织 runner group，不用仓库级 runner。** 只有 runner group 能限定“只服务所选
   工作流”。在组织设置 → Actions → Runner groups 新建一个组（例如 `lark-e2e`）：
   - Repository access：Selected repositories，只选 `<org>/<repo>`；
   - Workflow access：Selected workflows，只填
     `<org>/<repo>/.github/workflows/e2e-lark-credentialed.yml@refs/heads/dev`；
   - 不勾选允许公开仓库以外的额外访问。

   如果组织设置里没有 runner group 的 Selected workflows 选项，**不要退回到仓库级
   runner 直接上线**：仓库级 runner 无法按工作流限定，先报负责人决定。
2. **专用的非管理员 Linux 用户。** 在 `<runner-host>` 上新建标准（非管理员）用户
   `<runner-user>`，只用于这个 runner；runner 目录、`lark-cli` 与其登录都放在这个
   用户下。
3. **主机前置条件（以 `<runner-user>` 安装）：**
   - `git`、C 编译器与链接器（由运维者按 Linux 发行版安装）；
   - `rustup`：工作流会执行 `rustup toolchain install 1.93.1 --profile minimal` 并
     构建原生引擎（`scripts/build/build_native_engine.sh`），缺 `rustup` 时作业在安装
     步骤失败（NOT-RUN）；
   - 可以访问 GitHub、飞书开放平台以及 uv 下载 Python 与依赖的地址；`uv` 由工作流里
     钉住版本的 `astral-sh/setup-uv` 安装，不需要预装。
4. **注册。** 在 runner group 页面点 New runner，按页面给出的命令下载并解压 runner，
   然后以 `<runner-user>` 执行（令牌来自该页面，只用一次，不要保存）：

   ```bash
   ./config.sh --url https://github.com/<org> --token <registration-token> \
     --runnergroup lark-e2e --labels lark-e2e --name <runner-name> --unattended
   ```

   runner 以自定义标签 `lark-e2e` 注册，GitHub 另外自动加上默认的 `self-hosted`、`Linux`
   与 `ARM64` 标签。工作流只按一个标签选择 runner：`runs-on: lark-e2e`（与仓库其他
   自托管 runner 如 `release-macos-arm64` 相同，标签登记在
   `tests/support/ci_download/runners.py` 的 `HOST_RUNNER_LABELS`）。只有带
   `lark-e2e` 标签的 runner 能接这个作业，GitHub 托管 runner 永远不带这个标签。
   不要把 `lark-e2e` 标签加到别的 runner 上。
5. **常驻服务。** 由运维者按 GitHub 官方 runner 文档安装并启动 systemd 服务；安装服务
   所需的管理员操作不等于让作业用户成为管理员：

   ```bash
   sudo ./svc.sh install <runner-user>
   sudo ./svc.sh start
   ```

   服务会记下安装时的 `PATH`（runner 目录下的 `.path`）。先装好 `rustup` 与
   `lark-cli` 再装服务；之后改了 `PATH`，就更新 `.path` 并
   `sudo ./svc.sh stop && sudo ./svc.sh start`。以 GitHub 官方 runner 文档为准确认服务
   在主机重启后自动启动，无需图形登录。

## b) 安装 lark-cli 并登录测试用户

1. **安装。** 以 `<runner-user>` 从官方发布渠道安装 `lark-cli` 到 `<lark-cli-path>`，
   记录版本与安装来源。工作流**从不**安装 `lark-cli`：仓库里没有钉住的可信来源，而这个
   作业持有 App secret。
2. **告诉工作流路径。** 在仓库的 `lark-e2e` 环境里设环境变量（Variables，不是 Secret）
   `MOBE_E2E_LARK_CLI=<lark-cli-path>`。不设或为空时，运行器用默认路径
   `/opt/homebrew/bin/lark-cli`。
3. **profile 绑定批准的测试 App。** `lark-cli` 没有 `--app-id` 参数，App 身份放在
   profile 里；运行器每次运行用 `lark-cli profile list` 按 `appId` 查找 profile，
   找不到就 BLOCKED。批准测试 App 的 id 见 `contract/e2e/feishu/settings.py`
   （`APP_ID`），App 名 `mobe-e2e`。
4. **设备授权登录测试用户（一次）：**

   ```bash
   lark-cli auth login --domain im --domain contact --no-wait --json
   lark-cli auth qrcode '<verification_url>' --output lark-e2e-auth.png
   # 测试用户在飞书里扫码或打开 URL 授权之后：
   lark-cli auth login --device-code '<device_code>'
   ```

   设备码与链接 600 秒后失效，过期就重新生成，不要复用。二维码图片用完即删。
5. **测试用户的前置条件：**
   - 是 E2E 测试群的成员（群聊 id 填在 `lark-e2e` 环境变量 `MOBE_E2E_LARK_CHAT_ID`，
     不进仓库、日志或证据）；
   - 在飞书里与测试 App 的机器人开过一次单聊（非文本断言在单聊里跑；运行器按机器人的
     open_id 查找单聊，不按显示名）。
6. **验证：**

   ```bash
   LARKSUITE_CLI_NO_UPDATE_NOTIFIER=1 LARKSUITE_CLI_NO_SKILLS_NOTIFIER=1 \
     <lark-cli-path> auth status --json --verify
   ```

   期望 `identities.user.verified == true`。
7. **过期重登。** 用户 token 过期后，下一次运行在预检报 BLOCKED 并给出原因（包括
   `user.status`、`user.tokenStatus`）；按第 4 步重新登录即可。
8. **独占事件流。** 测试 App 的事件只能被一个连接持有：运行期间，任何地方都不得有
   第二个 daemon 或 adapter 连接这个 App（包括开发者本机配置了 `mobe-e2e` 网关的
   daemon）。

## c) 公开仓库的安全规则（MUST）

- runner 只服务这一个工作流：runner group 限定为 Selected workflows，只含
  `.github/workflows/e2e-lark-credentialed.yml@refs/heads/dev`。
- 该工作流只接受从 `dev` 发起的 `workflow_dispatch`。`lark-e2e` 环境的
  Deployment branches 只允许 `dev`，不设 Required reviewers。环境凭据不提供给
  PR 或 fork 工作流。
- 绝不把这台 runner 用于 `pull_request`、`pull_request_target` 或任何其他工作流；
  `gate.yml` 等由 `pull_request` 触发的工作流只能用 GitHub 托管 runner（仓库测试
  `tests/support/ci_download/github_gate_policy.py` 已有此规则）。
- 在仓库或组织设置里，把 fork PR 工作流的审批要求设为“所有外部贡献者都需审批”
  （Require approval for all outside collaborators）。
- runner 主机上除了测试用户的 `lark-cli` 登录（及其绑定测试 App 的 profile）之外，不放
  任何其他凭据：没有 SSH 密钥、云凭据、浏览器会话或个人账号。
- `<runner-user>` 不做其他用途；操作系统与 runner 程序保持更新（runner 落后过多会被
  GitHub 拒绝连接）。
- runner 退役时把它删掉：`./svc.sh stop && ./svc.sh uninstall`，再用 runner group
  页面给出的移除令牌执行 `./config.sh remove --token <removal-token>`，确认组里已无此
  runner；注销 `lark-cli` 登录并删除其配置，删除 `<runner-user>`。

## d) 验收

**顺序。** GitHub 只能触发已在 dev 上的工作流文件，所以只有在引入本工作流的 PR 合入
dev 之后才能触发；runner 与登录可以在合入之前准备好。顺序是：

1. 运维者注册 runner（标签 `lark-e2e`），安装 `lark-cli`，登录测试用户，并通过
   b) 第 6 步的 `lark-cli auth status --json --verify`；或者负责人决定提前合入；
2. 把 PR 标为 ready 并合入 dev；
3. 按下面的步骤触发验收运行。

合入之前 PR 保持草稿。

1. **前置检查。** `lark-e2e` 环境里有 secret `MOBE_E2E_LARK_APP_ID`、
   `MOBE_E2E_LARK_APP_SECRET`，有变量 `MOBE_E2E_LARK_CHAT_ID`，需要时有
   `MOBE_E2E_LARK_CLI`；runner 在 group 里显示 Idle；b) 第 6 步验证通过。
2. **触发一次。** 在 Actions 页选 “E2E Lark credentialed” → Run workflow，分支 `dev`，
   填 `sha`；或者：

   ```bash
   gh workflow run e2e-lark-credentialed.yml --ref dev -f sha=<dev SHA>
   ```

   派发后无需环境审批；runner 忙碌或已有运行占用并发组时排队。
3. **期望结果：**
   - “E2E-004 Feishu roundtrip” 步骤以
     `RESULT PASS E2E-004 feishu-roundtrip verified=17/17 …` 结束。A17 在独立后台关闭按名发送开关后，
     验证同一操作员带文件发送被拒、真实续期命令在 `py-test` 群只发一条续期通知。测试替身生成不可用的授权链接，
     运行器用已登录的 lark-cli 读回消息，并用测试 App 撤回；
   - 作业摘要（job summary）有 `## E2E-004 PASS`、被测提交，以及
     `evidence artifact: e2e-004-evidence-<run-id>-<attempt>`；
   - 证据在该运行的 Artifacts 里（保留 5 天），可用
     `gh run download <run-id> -n e2e-004-evidence-<run-id>-<attempt>` 取回：
     `E2E-004.log`，失败运行另有 `preserved/evidence.ndjson` 与 gateway 日志。
4. **把结果记进发版证据或 PR**（PASS / FAIL / BLOCKED，附运行链接与被测 SHA）。

### BLOCKED（退出码 2）

前置条件缺失，场景没有测到东西；BLOCKED 不是 PASS。日志里有
`RESULT BLOCKED E2E-004 feishu-roundtrip verified=<n>/17 <原因>`、一行
`cause: <原因>`，以及每个未执行断言的 `ASSERT BLOCKED E2E-004.<断言>` 行。先查：

- `required executable is missing: <path>`：`lark-cli` 不在该路径或不可执行；核对
  `MOBE_E2E_LARK_CLI` 与服务的 `.path`。
- `lark-cli user identity did not verify`：重做 b) 第 4、6 步。
- `lark-cli has no profile for E2E app`：b) 第 3 步的 profile 不存在或 `appId` 不对。
- `must be set together` / `does not match the approved E2E test App` /
  `require MOBE_E2E_LARK_CHAT_ID`：环境 secret 或变量缺失、填错。
- `needs exactly one p2p DM`：测试用户没与机器人开过单聊，或有多个匹配。
- `not accessible to the approved E2E App`：机器人不在测试群，或群聊 id 填错。

### FAIL（退出码 1 或其他非 0/2）

至少一个断言失败，默认按产品缺陷处理，除非能证明是环境问题。先看第一条
`ASSERT FAIL E2E-004.<断言>`，再看上传的 `preserved/evidence.ndjson` 与 gateway 日志。
常见环境原因：另一个连接同时持有测试 App 的事件流（见 b) 第 8 步）、网络中断。

### NOT-RUN 与证据检查失败

- NOT-RUN：场景没有启动。看第一个失败的步骤：`sha` 被拒（不是完整 SHA 或不在 dev
  上）、依赖安装或原生引擎构建失败（常见是缺 `rustup`）。
- 证据检查失败（“Check evidence for credentials and tokens” 红、没有 artifact）：
  输出只给文件名与命中的类别，不打印值。这是泄漏缺陷，先修运行器的脱敏，不要
  反复重跑；若怀疑 secret 已外泄，按 App 管理流程轮换 App secret。
