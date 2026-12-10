# GUI10 · 在安装的 wheel 上验收首次登录

从一台已分配的 macOS 测试机、一个尚未绑定用户的 home 和一个获准的 staging 身份开始。操作分两份记录：发布线指定的候选包，以及当前 dev 对应的确切安装包。每份都记录 wheel 文件名、SHA-256、包内 sourceCommit、观察到的 dev SHA 和最终结论。两者 sourceCommit 相同且文件摘要一致时可共用同一次记录。

## 核对并安装

以下命令在 Bash 中使用。先将 `wheel` 设为 wheel 绝对路径，将 `expected_sha256`、`expected_commit` 分别设为发布清单的摘要与完整 sourceCommit。验证本机构建的 dev wheel 时，提交取干净 checkout 的 HEAD，摘要记录为本地构建值。使用当前 dev 的源码构建可运行 `MOBE_RELEASE_TRACK=internal bash scripts/build/build-wheel.sh <输出目录>`。本地构建结果单独记录。

```bash
umask 077
: "${wheel:?}" "${expected_sha256:?}" "${expected_commit:?}"
test "$(shasum -a 256 "$wheel" | cut -d ' ' -f1)" = "$expected_sha256" || exit 1
unzip -p "$wheel" mobe/_gui/release.json |
  jq -e --arg sha "$expected_commit" '.sourceCommit == $sha' >/dev/null || exit 1
gui_root=$(mktemp -d /tmp/gui10.XXXXXX) || exit 1
gui_root=$(cd -P "$gui_root" && pwd) || exit 1
test "$(stat -f %Lp "$gui_root")" = 700 || exit 1
uv venv --python 3.12 "$gui_root/venv"
uv pip install --python "$gui_root/venv/bin/python" "$wheel" || exit 1
```

## 启动未登录的隔离会话

将 `staging_issuer` 设为身份线批准的测试 issuer，通过其 discovery 确认设备授权端点。设备登录由操作者在授权网站使用专用测试身份批准。测试账号使用规则见[共享 staging 身份说明](e2e-staging-accounts.md)。

```bash
: "${staging_issuer:?}"
mkdir -p "$gui_root"/{user,state,config,xdg-state,cache,data,run,tmp}
gui_home="$gui_root/bootstrap"
mkdir -m 700 "$gui_home"
gui_cli() {
  (cd "$gui_root" && env -i HOME="$gui_root/user" MOBE_HOME="$gui_home" \
    HARNESS_STATE_DIR="$gui_root/state" XDG_CONFIG_HOME="$gui_root/config" \
    XDG_STATE_HOME="$gui_root/xdg-state" XDG_DATA_HOME="$gui_root/data" \
    XDG_CACHE_HOME="$gui_root/cache" XDG_RUNTIME_DIR="$gui_root/run" \
    TMPDIR="$gui_root/tmp" PATH="$gui_root/venv/bin:/usr/bin:/bin" \
    MOBE_NETWORK_ISOLATED=1 MOBE_PEER_DISCOVERY=0 MOBE_GUI_BACKEND_DRIVER=daemon \
    NO_PROXY=localhost,127.0.0.1,::1 "$gui_root/venv/bin/mobe" "$@")
}
profile=$(gui_cli profile create gui10 --issuer "$staging_issuer" --client-id mobe --json) || exit 1
profile_home=$(jq -er '.home' <<<"$profile") || exit 1
profile_home=$(cd -P "$profile_home" && pwd) || exit 1
case "$profile_home" in "$gui_root"/*) ;; *) exit 1 ;; esac
test "$(stat -f %Lp "$profile_home")" = 700 || exit 1
gui_home="$profile_home"
node_suffix=$(openssl rand -hex 16) || exit 1
printf 'd.%s\n' "$node_suffix" > "$gui_home/node-id" || exit 1
test ! -e "$gui_home/settings.json" || exit 1
gui_cli gui --port 0 --json
```

以上准备及后续操作在专用测试终端中执行；保留该终端与 GUI 进程。在分配的测试机上使用独立浏览器会话；headless 驱动可加 `--no-open`，在该会话中消费启动 JSON 给出的私有 `handoff_path`。仅向运行记录摘录 driver 和 PID。记录已安装 CLI 的版本、wheel 来源、driver、GUI/daemon PID 及启动参数（含是否使用 --no-open）。

## 判定

1. 启动记录为 daemon driver。首次进入 GUI 时尚未登录，能从“去登录”进入账号页，点击“登录 mobe”。记录启动/登录失败时的错误码。
2. 授权网站的 origin 与获准的 staging issuer 一致。操作者确认所用测试身份，再批准此次设备请求。短时用户码、launch URL、token、密码、完整邮箱均留在测试会话内。
3. 在原窗口进入已认证的会话页，检查 `section.chat-view[data-page="chat"]` 可见；账号页呈现预期测试身份。核对该 home 的 `settings.json` 中 `homeAccount.issuer`、`userId` 与获准的测试主体一致，报告只记布尔结果或测试别称。刷新后再核对一次。
4. 打开授权页仅完成设备流的前半段。等待人或测试身份记 BLOCKED；合法批准后仍无法进入会话或身份不符记 FAIL。安装和绑定均有证据、刷新后仍能读回正确身份才记 PASS。

## 结束或中断

先关闭本次浏览器会话、停止前台 GUI，再在同一终端执行 `gui_cli daemon stop --json`。测试操作者确认本轮进程已退出。继续 GUI11 时，由同一操作者保管权限为 0700 的本次临时目录；最终依照 staging 身份使用规则恢复账号状态。其余完成、失败和中断场景都由操作者删除本次临时目录及其中的账号状态。只清理本次 mktemp 创建的根。

```bash
case "$gui_root" in /private/tmp/gui10.??????|/tmp/gui10.??????)
  test -d "$gui_root" && test -O "$gui_root" && rm -rf -- "$gui_root"
  ;;
esac
```

上面列出的已认证视图、主体读回和刷新是批准后的验收断言；每次执行分别记录实测结果。GUI10 的局部成功只覆盖已经实际观察到的阶段。
