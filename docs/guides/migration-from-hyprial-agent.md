# 从旧 hyprial 迁移单个 Agent 到 mobe

本文适用于已登录、daemon 已运行的 **mobe 0.5.6.3（macOS）**：在新 home 注册一个 Agent，迁移工作区、归档旧状态、按需导入凭据，再以 Claude Code 交互式启动。示例使用本机 Magpie 的 `group/<configured-group>`；请替换为已在本网关配置的组。Lark（飞书）是可选项。其他版本先用各子命令的 `--help` 核对参数和启动行为；不要把这次实测当作跨版本兼容承诺。

这是**重新注册**，不是延续原 Agent URI 或恢复旧会话。不要把整个旧 home 覆盖到新版，也不要在迁移期间删除原件。本文的 `<…>` 都是占位符；执行前在本机替换。路径和运行证据只留在受控的本机环境。

## 1. 核对源、目的地与进程

```sh
mobe --version
mobe profile show --json
mobe daemon status --json
mobe org list --json
mobe agent list --json
mobe adapter list --json
```

- 确认当前 `MOBE_HOME`（默认 `~/.mobe`）、登录账号和目标组织正确。记录 daemon PID、现有 adapter 的名称、PID、在线状态和绑定；后续逐一对照。检查目标 Agent 名、目标 adapter 名及 Lark App ID 均未在新版重复使用。发现同名或同 App 时停下，不用 `--force` 覆盖。
- 只读盘点 `~/.hyprial/agents/<agent-name>/` 的 `workspace/`、`state/`、`secrets/`、`secrets.sqlite`，以及旧 `~/.hyprial/channels.json` 中目标 adapter 的 App ID、`credentialRef` 和路由。只记密钥字段名和文件名，不打印配置原文、密钥值或指纹；检查迁移所需磁盘空间。
- 先让旧 Agent 停止接收工作，等待进行中的工作结束；确认旧 Agent 和旧 adapter 已停止。用 `ps` 核对候选进程，必要时用 `lsof` 查这些 PID 是否仍打开旧 home 或 adapter 文件。完整进程参数可能含凭据，只做本机私下核对，不回显或保存到报告。不能确认没有旧进程占用同一个 App 时，先停下，请原环境操作者处理；不要同时启动两个消费者。
- 不重启、新装或升级现有 daemon，不停止其他 Agent 或 adapter。不用 `agent destroy` 处理重名，不改旧 home 中的任何文件。若目的地不是预期的新 Agent，停止并核对上下文。

## 2. 注册新 Agent，核对组织可见性

```sh
mobe agent create --name '<agent-name>' --json
mobe agent org ls '<agent-name>' --json
```

从创建回执记录新 Agent 的 `uri` 和 `cwd`。确认新 Agent 未启动，默认 `cwd` 为新 Agent 的 `workspace/`。目标组织已加入、但该 Agent 未列出时，可对该 Agent 执行 `mobe agent org add '<agent-name>' '<org-id>'` 后复查。`spaceId` 是列表中的组织 ID；不要从组织显示名猜 ID，也不要为了此迁移切换整个 daemon 的默认组织。若个人组织也显示 `listed: true`，保留默认，除非 owner 明确要求更改。

## 3. 复制工作区，归档旧状态

以下假定创建回执确认了默认布局；自定义 `MOBE_HOME` 时按回执核对目的地。保持新 Agent 离线。先复制到新 Agent 私有目录下的临时区，不跟随软链接、不使用硬链接作为复制手段：

```sh
umask 077
old="$HOME/.hyprial/agents/<agent-name>"
new="${MOBE_HOME:-$HOME/.mobe}/agents/<agent-name>"
stage=$(mktemp -d "$new/.migration-stage.XXXXXX")
cp -R -P -p "$old/workspace" "$stage/workspace" &&
  cp -R -P -p "$old/state" "$stage/state"
```

任一复制失败就停止，不发布部分副本。发布临时区前按**最终位置**复核和重定位路径：

| 旧位置 | 新位置 | 注意事项 |
| --- | --- | --- |
| `workspace/` | `workspace/` | 迁移业务文件（包括隐藏文件、`AGENT.md`、`CLAUDE.md`、`HANDOFF.md`、notes、artifacts）；保留新 `.git`。若旧工作区根也含 `.git`，不要覆盖；先决定如何独立保留或迁出旧仓库元数据。 |
| `state/` | `state/legacy-hyprial/` | 只归档以供参考。保留新 `state/home-receipt.json`，不要用旧 receipt、会话或运行时配置替换新版的活跃状态。 |

1. 在源目录逐个解析绝对和相对软链接。指向旧 `workspace/` 或 `state/` 的，改写**临时副本**中的链接，使其在最终落位后指向对应的新位置。不要跟随或复制目标。外部依赖只有在确认位置、用途和授权后才保留；对断链、指向旧私有目录或指向另一 Agent 数据的链接，停止并处理，不要默默保留。
2. 检查嵌套 Git 仓库及 linked worktree 的路径元数据。`.git` 指针文件的 `gitdir:` 与公共库 `worktrees/<worktree>/gitdir` 是双向指针；两边都要在副本中重定位。检查 `commondir`、`objects/info/alternates`、Git 配置中的 `core.worktree` 和外部 include。相对路径按各自文件的基准解释，不要全局替换历史文档或二进制内容。若公共 Git 元数据在迁移范围外，不要对旧树执行 `git worktree repair`；先确认安全的独立复制方案。
3. 检查无冲突后，将临时工作区的顶层业务条目逐个移入新 `workspace/`，将临时 `state/` 移至尚不存在的 `state/legacy-hyprial/`。不跟随目的地链接、不覆盖任何已存在的条目。再次检查没有链接或 Git 指针仍解析至旧 home；对嵌套 Git 仓库，先私下核对 `git rev-parse --path-format=absolute --git-dir --git-common-dir --show-toplevel` 输出，再运行可能写 Git 元数据的命令。
4. 核对文件数、大小和关键文档内容（例如用 `cmp -s` 比较），确认无漏件、两项新版元数据未变。历史交接文档可能仍提及旧路径；归档不等于允许新 Agent 执行其中的历史操作。确认临时区已清空后，用 `rmdir` 清理空目录。

## 4. 导入凭据，但不启用交互式环境注入

按 [Agent 凭据](agent-secrets.md) 逐条迁移已确认归属的服务和字段。不要复制旧数据库、旧 HMAC key、旧审计表或整棵 native／工具认证目录来替换新版配置。mobe 的受管库在本机私有文件中保存值，并非加密保险库。

先由 owner 核对源 Agent、目标 Agent 与凭据都属于同一获准账号和服务范围，并明确授权迁移这些字段。示例不能替你判断账号归属。只在源已离线、格式确认为 `secrets(service, field, value, …)`、没有待合并的 SQLite WAL 或待恢复日志时执行。迁移期间不要并发轮换或写入目标凭据：示例在只读查询确认目标字段尚未迁入后才写入，并非原子 compare-and-swap。若已存在任何一个目标字段，停止并核对，不覆盖。

下面的 Python 示例只读打开旧库，把值直接写入 mobe 子进程的非 TTY stdin。`PYTHON` 是可信 Python 3 可执行文件的绝对路径；复用第 3 节的 `old`。请使用不经过任何软链接的源路径。示例是 Forgejo，字段顺序与 stdin 行顺序一致。有声明式校验器时不要加 `--no-validate`。

```sh
"$PYTHON" -I - "$old/secrets.sqlite" '<agent-name>' <<'PY'
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

source, agent = sys.argv[1:]
db = Path(source).absolute()
if '..' in db.parts or any(p.is_symlink() for p in (db, *db.parents)):
    raise SystemExit('Source path must not traverse symlinks or parent references')
if not db.is_file():
    raise SystemExit('Expected a regular source database file')
for suffix in ('-wal', '-journal'):
    sidecar = db.with_name(db.name + suffix)
    if sidecar.is_symlink() or (sidecar.exists() and (
        not sidecar.is_file() or sidecar.stat().st_size > 0
    )):
        raise SystemExit('Need a verified, quiescent read-only source database')
service = 'forgejo'
fields = ('FORGEJO_BASE_URL', 'FORGEJO_TOKEN')
result = subprocess.run(
    ['mobe', 'agent', 'secret', 'list', '--agent', agent, '--service', service, '--json'],
    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
)
if result.returncode:
    raise SystemExit('Cannot verify target credential metadata; nothing imported')
try:
    metadata = json.loads(result.stdout)
except (ValueError, UnicodeError):
    raise SystemExit('Unreadable target credential metadata; nothing imported') from None
if not isinstance(metadata, dict) or metadata.get('ok') is not True:
    raise SystemExit('Unexpected target credential metadata; nothing imported')
rows = metadata.get('secrets')
if not isinstance(rows, list) or any(
    not isinstance(row, dict) or row.get('service') != service
    or not isinstance(row.get('field'), str) for row in rows
):
    raise SystemExit('Unexpected target field metadata; nothing imported')
if any(row['field'] in fields for row in rows):
    raise SystemExit('A target field already exists; nothing overwritten')
command = ['mobe', 'agent', 'secret', 'set', '--agent', agent,
           '--service', service, '--json']
values = []
with sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True) as conn:
    for field in fields:
        row = conn.execute('SELECT value FROM secrets WHERE service = ? AND field = ?',
                           (service, field)).fetchone()
        if not row or not isinstance(row[0], str) or not row[0] or any(
            char in row[0] for char in '\r\n\0'
        ):
            raise SystemExit('Source field missing or incompatible with line-based stdin')
        values.append(row[0])
        command.extend(['--field', field])
result = subprocess.run(command, input=('\n'.join(values) + '\n').encode(),
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if result.returncode:
    raise SystemExit('Import failed; check service schema and validator locally without exposing values')
PY
```

- 其他服务只导入已核对的字段。例如，旧 `claude/CLAUDE_CODE_OAUTH_TOKEN` 若需要留档，可写入对应的单字段条目；对于确实没有声明式校验器的服务才使用 `--no-validate`。使用 Magpie 组不需要把这个旧 Claude token 注入交互终端。不要把旧值传给未经核对的目标服务。
- 私有文件格式（例如 SSH 私钥）和多行值不要塞入逐行输入。需要保留的原始文件用 Agent 私有 `0700` 目录、同目录 `0600` 临时文件和原子发布（不覆盖），在内存核对等同性。即使文件名与库字段相似，两份值也不一定相同；不要替换或合并。保留文件不代表 mobe 或第三方工具会自动使用。
- `mobe agent secret list --agent '<agent-name>' --json` 用于在本机核对 `service`、`field`、`present`；不要分享原始 JSON。导入只证明值已存入库，不证明服务或授权可用。不要把值写到 argv、shell history、日志、终端回显或临时明文文件；不要启用 shell tracing。

**0.5.6.3 的交互式 `hc` 启动不允许 active secret grant 注入环境**，因为终端环境可被 `hc` 持久化。遇到 `interactive launches require native authentication without injected credentials`，先用 `mobe agent secret ls '<agent-name>' --json` 核对目标 Agent 的 grant。如果是本次创建且 owner 确认可撤销的授权，逐条运行：

```sh
mobe agent secret revoke '<agent-name>' '<grant-id>' --json
```

再次核对只撤销了目标 grant，三方服务侧凭据、本机 `secret list` 中的条目及私有文件均未删除。不要先建 grant 再撤销作为常规步骤，也不要撤销别的 Agent 的 grant。必须依赖这些值的工作应等待获批的非环境注入方案，不要改用 `--headless` 绕过本流程。

## 5. 可选：迁移 Lark App、出站路由与入站绑定

在启动新版 adapter 前，按第 1 节再次检查旧 App 使用者和同 App ID 冲突。只采用**原有 App**，不创建新 App，不更改其他运行中的 adapter。`--app-id` 是标识，不是凭据；`appSecret` 由本机 Python 解析旧私有凭据文件后经非 TTY stdin 送给 CLI。若旧 `credentialRef` 无法定位 `~/.hyprial/secrets/` 中已核对归属的文件，或文件不是以下 JSON 形状，不要猜字段。源文件和各级父目录都必须是实际路径，路径中不得含 `..`。读取期间保持源文件和目录不变。

```sh
"$PYTHON" -I - '<legacy-lark-credential-file>' '<adapter-name>' '<app-id>' \
  '<route-name>' '<native-chat-or-user-id>' <<'PY'
import json
import stat
import subprocess
import sys
from pathlib import Path

source, adapter, app_id, route, native_id = sys.argv[1:]
path = Path(source).absolute()
if '..' in path.parts or any(p.is_symlink() for p in reversed((path, *path.parents))):
    raise SystemExit('Source path must not traverse symlinks or parent references')
try:
    mode = path.lstat().st_mode
except OSError:
    raise SystemExit('Cannot access the credential file') from None
if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
    raise SystemExit('Expected a private regular credential file')
invalid_format = 'Unsupported credential format'
try:
    credential = json.loads(path.read_bytes())
except OSError:
    raise SystemExit('Cannot access the credential file') from None
except (ValueError, RecursionError):
    raise SystemExit(invalid_format) from None
value = credential.get('appSecret') if isinstance(credential, dict) else None
if not isinstance(value, str) or not value or any(c in value for c in '\r\n\0'):
    raise SystemExit(invalid_format)
try:
    payload = (value + '\n').encode()
except UnicodeError:
    raise SystemExit(invalid_format) from None
result = subprocess.run(
    ['mobe', 'adapter', 'add', adapter, '--app-id', app_id,
     '--route', route + '=' + native_id, '--default-route', route, '--json'],
    input=payload, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
if result.returncode:
    raise SystemExit('Registration failed; check adapter status privately before retrying')
PY
```

示例保留一条 direct 出站路由；有多条时按实际白名单重复 `--route`，把 `--default-route` 指到原默认项。若旧路由没有等价格式，单独记录，不能猜测聊天归属。0.5.6.3 的 `adapter add` 自己会尝试增量 reload。增量也不等于只处理本 adapter：在共享 daemon 上，注册前确认没有其他配置变更待加载，并获准执行这一步；不能保证其他 adapter 不受影响。默认流程不另外运行 `mobe adapter reload`。若注册后目标仍不可见，停止并核查；只有经 owner 另行授权、确认共享影响和操作窗口后，才考虑共享 reload，不用重启 daemon 代替。目标配置可见后，只启动目标 adapter：

```sh
mobe adapter start '<adapter-name>' --json
mobe adapter route list '<adapter-name>' --json
mobe adapter list --json
```

adapter `online` 只说明平台连接建立，**不代表来信会交给 Agent**。入站绑定通过 Agent Cell 设置，`adapter route` 只管理出站。执行 `mobe agent cell show '<agent-uri>' --json`，以当前 `cell.members` 和 `cell.params` 为模板写私有 JSON 文件（不是整个回执；不要复制 `cellId`、`revision` 或 `snapshot`）：

- 保留原有成员和全部参数；追加形如 `{"ref":"<adapter-member>","role":"adapter"}` 的成员。选择尚未使用的 `<adapter-member>`，不改原 harness 成员。
- 在 `params["cell.members"]["<adapter-member>"]` 中新增 `{"adapter":"<adapter-name>"}`，保留原来 `cell.members` 表中的其他项。此处是已经注册的 adapter 名，不是 App ID。若已有绑定指向另一 Agent，停下，不夺取绑定。

```sh
mobe agent cell apply '<agent-uri>' --expected-revision '<cell-revision>' \
  --file '<private-cell-fragment-file>' --json
mobe agent cell show '<agent-uri>' --json
mobe adapter list --json
```

发生 revision 冲突时，重新读取、合并本次最小改动后再提交，不覆盖并发更改。确认 Cell 新 revision 已生效、目标行 `online: true` 且 `agent` 精确等于新 URI，原有 adapter 的 PID、状态与绑定保持不变。核对默认路由仍正确。只在另有授权时用指定飞书聊天做实发测试；配置通过不能代替平台消息往返。

## 6. 配置 Magpie 并交互式启动

`magpie group '<configured-group>'` 查询本地已配置的组；找不到该组或网关未就绪时先解决网关配置，再启动，不要擅自替换模型。配置模型前，从 `mobe agent model status '<agent-uri>' --json` 和 `mobe agent cell show '<agent-uri>' --json` 读取当前 revision；没有 binding 时用 `0`。每次新操作用唯一的 `<operation-id>`；不确定结果时先读回，再以同一个 ID 和相同参数重试。

```sh
mobe agent model configure '<agent-uri>' --harness claude --mode interactive \
  --model 'group/<configured-group>' --binding-revision '<binding-revision>' \
  --cell-revision '<cell-revision>' --operation-id '<operation-id>' --json
mobe agent model status '<agent-uri>' --json
```

确认保存的 `harness`、`mode`、`model` 与预期一致。用 `hc` 为这次迁移开一个专用、可脱离的交互终端（也可在自己的交互终端中直接运行 `mobe agent start`）：

```sh
hc run --bg --outlive-parent --name '<terminal-name>' --cwd '<new-workspace>' \
  mobe agent start claude --name '<agent-name>'
mobe agent list --json
```

不加 `--headless`。核对 `mobe agent list` 的 `status`、`harness`、`model`、`cwd`；用 `hc get '<terminal-name>'` 和本机 TUI 核对终端确实存活。首次启动可能先出现主题、安全提示和目录信任；只确认新迁移工作区，拒绝未审查的外部指令导入，登录或其他授权由 owner 处理。在实测的 Claude Code / Magpie 组合中，第一次使用工具时还出现一次 Auto mode 公告，需由 owner 看清并确认，不能用 `--force` 向阻塞终端灌消息，也不能把公告当成对后续工具执行的批准。若确认后仍提示工具或模型不受支持，停止并记录，不切换到绕过权限的模式。`online` 可能早于 TUI 完成引导。

## 7. 用 owner 身份验证真实往返

等 TUI 完成引导，使用登录本机的 owner 发一条可识别的中文消息，不包含私有路径或凭据：

```sh
mobe message send --from 'user:<owner>' --to '<agent-uri>' \
  --summary 'Agent 迁移启动验收' --json \
  '请在此会话通过 mobe 回复：确认在线，报告当前工作目录，只读核对新工作区中的 AGENT.md 和 HANDOFF.md，并各用一句不含敏感信息的话说明角色和交接上下文。不要访问旧目录或读取凭据。'
mobe message delivery status --from 'user:<owner>' --message-id '<message-id>' --json
mobe message conversation list --from 'user:<owner>' --json
mobe message history --from 'user:<owner>' --conversation '<conversation-id>' --json
```

从发送回执记下 `messageId`。在此版本，直接发送回执可能返回旧 `dc.…` 句柄；用 `conversation list` 按 `legacyConversationId` 找对应的 `c.…`，再查 `history`。`queued`／`fetched` 不等于 Agent 已读或已回复。若信已入箱但首次引导没有唤醒 Agent，可在交互终端就绪后提示它检查**已有**收件箱，不替它读信、回信或反复重发；若用过人工提示，将这点如实记录，不宣称自动唤醒通过。

验收必须从 owner 的原会话读到一条由新 URI 发出的实际回复，核对收件人为原发件者，内容确认在线、实际工作目录及两份文档的上下文。实测已验证交互启动、本机 mobe 会话往返及 Lark adapter 在线和精确绑定；未验证真实飞书聊天往返，也未验证归档中的旧凭据能被交互工具使用。收尾重查组织列表、daemon PID 和原有 adapter 记录。保留新终端和旧目录，异常则停止并报告当前阶段，不重启共享服务或覆盖源数据。
