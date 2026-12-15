# 双机复跑与证据

[返回目录](../README.md)　[补测说明](REPLAY.md)　[版本及 PR](REFERENCES.md)

## 测试环境 · 2026-12-14 至 15 日

**A 与 B**　A 为 macOS arm64、Python 3.12.14、Claude Code。B 为另一台云主机上的 Ubuntu x86_64 KVM、Python 3.12.3、Pi。各运行自己的 wheel、GUI 会话 host、daemon、Tailcat、测试用户目录和节点。两个 Chrome 会话都显示在 Mac，B 的本机端口经 SSH 回环转发。一个操作者使用两个不同的 staging 账号，未模拟两位真人。未验两个物理桌面、原生客户端或手机。

**X 与 Y**　#883 在同两台机器各增一份空测试环境，X 在 Mac 绑定原 B 账号，Y 在 Linux 绑定原 A 账号，与 A、B 并存。用户亲自批准。没有复用旧浏览器登录来假装首次安装，也没有新注册账号。四份环境共两个身份。第二个账号登录前自动代理检测无效，关闭该测试环境的代理后 GitHub 回调成功。仅记录先后顺序，不推断全部网络原因。见 [V02](../modules/01-identity.md#op-u03-1)、[E08](../modules/08-device.md#op-e08-1)。

**网络和模型**　使用专用测试中继和 SSH 回环转发，未测公网直连或确认实际每条消息经过哪一路。保留网络能力以验证 OrgFS 和通信，关闭自动发现、Gossip 和用量上报。两机各有单独的测试 Magpie。模型为 ctyun-test/hy4-flash。B 使用仅限本轮模型的受限上游，通过回环隧道访问，独立于 A 的本机 Magpie 管理入口。B 另做 0.1.6003 与 0.1.6098 的开关对照。模型和接入后端有预先配置，未验零配置开箱。

## 复跑准备 · 安装与连接

只在空的测试目录与专用账号执行。以下命令是按实际步骤整理的模板。变量指向测试资源，执行前核对目录和绑定。没有内置密钥、设备码、组织邀请或本机启动链接。

```sh
umask 077
git worktree add --detach "$CHECKOUT" "$REV"
cd "$CHECKOUT"
npm --prefix gui ci --prefer-offline --no-audit --no-fund
npm --prefix gui run build
MOBE_NATIVE_PREBUILT_DIR="$ACTORS" MOBE_TAILCAT_TARGET="$TARGET" MOBE_TAILCAT_PREBUILT="$SIDE" MOBE_RELEASE_TRACK=internal bash scripts/build/build-wheel.sh "$WHEELS"
shasum -a 256 "$WHEEL"
uv venv --python 3.12 "$VENV"
uv pip install --python "$VENV/bin/python" "$WHEEL"
uv pip check --python "$VENV/bin/python"
```

TARGET 分别为 darwin/arm64 与 linux/amd64。原生 actors 复用与源码戳匹配的编译件，按平台打入 sidecar。REV 对应 [目录中的两个安装版本](../README.md#版本和使用) 的完整提交号，独立构建的 wheel 以 release.json 的 sourceCommit 和 GUI 资源校验为准。两边都从 wheel 启动，未用预览数据或模拟响应。

```sh
env -i HOME="$RUN/user" MOBE_HOME="$RUN/blank" HARNESS_STATE_DIR="$RUN/state" TMPDIR="$RUN/temp" PATH="$BINPATH" "$VENV/bin/mobe" profile create "$PROFILE" --issuer "$STAGING_ISSUER" --client-id mobe --json
env -i HOME="$RUN/user" MOBE_HOME="$PROFILE_HOME" HARNESS_STATE_DIR="$RUN/state" TMPDIR="$RUN/temp" XDG_RUNTIME_DIR="$RUN/run" XDG_CONFIG_HOME="$RUN/config" XDG_CACHE_HOME="$RUN/cache" XDG_DATA_HOME="$RUN/data" XDG_STATE_HOME="$RUN/local-state" PATH="$BINPATH" MOBE_GUI_BACKEND_DRIVER=daemon MOBE_NETWORK_ISOLATED=0 MOBE_PEER_DISCOVERY=0 MOBE_ZENOH_GOSSIP=0 MOBE_USAGE_DISABLE=1 MOBE_TAILCAT_DERP="$LAB_RELAY" MOBE_NODE_ID="$TEST_NODE" MOBE_TAILCAT_BINARY="$SIDE_INSTALLED" "$VENV/bin/mobe" gui --port 0 --json --no-open --stdin-stop
```

每台独立创建权限 0700 的 RUN 和子目录，初始化后校验 PROFILE_HOME 在 RUN 内，使用唯一节点号。保留进程标准输入。用完整启动记录在独立 Chrome 配置中打开，后续先用原窗口，裸端口不能替代授权链接。登录后核对绑定摘要、issuer、serving 和 deviceReady。启动记录和邀请数据只留在受保护的测试环境。升级时在相同隔离环境停止旧测试 daemon，切换已验证的 wheel 后重开，未清除凭据。

## 复跑路径 · 对照与判定

- **组织**　A 新建并签发单次邀请，B 通过链接加入，双方用 org.list、orgfs.members 核对同一空间和角色。升级后 B 开启申请，A 从地址申请并点击再次查询。申请的 500 REQUEST_PENDING 只记等待，后续同一申请 200 且成员名册一致才通过。B 恢复关闭。见 [O05](../modules/02-org.md#op-o05-1)、[V09](../modules/02-org.md#op-v09-1)、[V10](../modules/02-org.md#op-v10-1)。
- **文件与权限**　界面只给统计信息。两端用 mobe org fs 的 ls、mkdir、write、read、mv、rm、trash list 和 trash restore 交叉验证节点与版本。仅处理自己新建的样本。另建独立空间，依次执行 member invite --mode ro、rw、ro。每次由 B 先读取权限、尝试写入，再由 A 核原内容。第三步只覆盖在线降权。见 [F03](../modules/03-files.md#op-f03-1)、[F06](../modules/03-files.md#op-f06-1)、[F12](../modules/03-files.md#op-f12-1)。
- **单聊**　通讯录创建或编辑 Agent，模型、成员和运行状态分别读回。本人正向提问用小算式和唯一短标记。在新对话中指定对端 Agent，双向发送不同问题。对比 message.send、对端收件、同线程回复出箱和提问端 conversations.history。accepted、queued 仅代表处理阶段。见 [C07](../modules/05-direct.md#op-c07-1)、[V12](../modules/05-direct.md#op-c08-1)、[V14](../modules/05-direct.md#op-c05-1)。
- **群聊**　先尝试跨账号，再建立两个各自仅包含本人和本机 Agent 的群。另用 conversations.create 的 members 分别提交对端用户和 Agent 地址，核实拒绝码。群内点名后比对不同作者的消息。见 [V16](../modules/06-groups.md#op-g03-1)、[G07](../modules/06-groups.md#op-g07-1)。
- **动态**　原会话写小结、加标签、编辑并发布。对照 feed.blocks.list 与原消息。定向回复后比较 feed.blocks.replies.list 与 conversations.history 的两个消息 ID 和父消息。单聊来源另验。见 [D24](../modules/07-feed.md#op-d24-1)、[D26](../modules/07-feed.md#op-d26-1)。
- **飞书**　操作者在授权页新建应用，拉入专用群，GUI 检权限、加到 Agent 成员并启动。群内真正点名和私聊各发一次，两版本共四次。对齐 adapter.inbound、send.received、worker.turn.started/completed、按入站 ID 的回复参数与 lark.send 目标。耗时从接入入站到平台响应，未计客户端显示延迟。人确认实际收件。见 [L08](../modules/09-feishu.md#op-l08-1)、[L09](../modules/09-feishu.md#op-l09-1)、[L14](../modules/09-feishu.md#op-l14-1)、[L15](../modules/09-feishu.md#op-l15-1)、[L16](../modules/09-feishu.md#op-l16-1)。

## 回执编号与数据边界

AG、BG、XG、YG 来自各自的真实 Chrome 点击、DOM 状态与 HTTP 记录。AD、BD、XD、YD 来自各自的 CLI、独立 IPC 或测试日志读回。字母后为采集顺序，跨层请用时间排序。ID 用 SHA-256 前 12 位进行对照。回执头部采用北京时间，内层 Z 时间是 UTC。点击耗时只代表动作，不等于等待业务完成。

使用 mobe.kernel.connect_local_ipc 连接各自测试状态目录内的 socket，请求包含随机 id、version 1、method 和 params，读回匹配 id 后仅保留方法、参数名、结果码和摘要。接口核对依据 daemon.catalog 和该版契约成功示例，排除参数不合规造成的拒绝。19 个方法每端每版逐次复跑。其他 IPC 方法没有映射为 HTTP 并不意味着产品缺失。

每行列出的实测结果只适用于该行所写版本、账号、角色和入口。独立报告内不含原始会话、密钥、运行目录、用户标识、授权 URL 或邀请链接。在交互表中搜索操作编号并点击“查看证据”，可核对当次回执。“原型与接口”另列浏览器请求汇总，包含轮询和重试。
