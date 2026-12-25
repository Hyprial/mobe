# mobe 怎样启动 agent：现状、hc 已有的能力、可以删掉的环节（#2578 调查）

采用的设计见 [hc 设计第 4.1 节](../../design/hc-only-agents/design.md#41-启动)。以下是调查原文，和设计不同处以设计为准。

读的是 origin/dev `ebb8fbd642`（2026-12-24；少数行号读自稍早的 `284754f46f`）。只读代码、文档和已有实测，没有运行 agent。
证据标记：**〔实测〕** 仓库、#2578 评论或试验报告里真跑过；**〔文档〕** 官方文档或命令帮助；**〔源码〕** 读 Codex 0.144.4 与 0.180.0、hc v0.1.22 源码，没跑过；**〔推断〕** 由代码推出。


## 主写人更正（2026-12-24，先读这一节）

读完本调查后，用真实 Codex 终端试了另一种写法，**以下几处以这里为准**：

1. **不重写 `config.toml`，也不点名删文件、不保留指定的键。** 那两份名单和今天的检查是同一类东西，版本一变就会错。改为：mobe 的设置写进 `mobe.config.toml`，用 `--profile mobe` 叠加在 Codex 自己的 `config.toml` 之上。第 2 节 A、B 的「建议」列，第 7 节第 2 步和两行差别表，都由此取代。
2. 〔实测，0.178.0，macOS 终端〕两份冲突时 mobe 的模型生效，`config.toml` 原样不动；`-c projects={…}` 后不弹信任框，不给就弹。0.144.4、0.171.0、0.180.0 的帮助里都有同样的 `--profile`，Linux 终端里都能用。
3. 〔实测，Linux〕第 8 节第 3、4 项：升级后原会话能接上；0.180.0 降到 0.144.4，新开会话正常，接旧会话时 Codex 报 `paginated_threads is not supported yet`。残留的 `tmp/path` 链接不影响。每格一次运行。
4. 第 2 节「仍会生效」的内容确实会生效。按裁定「Codex 自己写的一律不管」，这是接受的代价，写在设计第 4.1 节。
5. 结论 6（旧式 agent 直接用用户的 `~/.codex`）存疑：#2602 的实测里，用 `agent start codex --provider …` 建的 agent 用的是私有目录。不带 `--provider` 的没有试。新写法不改 `config.toml`，这个风险也小得多。
6. 第 9 节的四个问题：`personality`、「以后都允许」和自己装的 skills 都不动，不用再问；只剩 Pi 扩展的信任，和旧式 agent 的登录。
7. 环节 7（Pi 批准）和第 6 节表后①：建议改为「不批准也启动，只是不加载项目自带的扩展」，不是「启动即信任」。依据是 Pi 1.9.0 自带文档 `security.md`：没有界面时，默认设置会跳过这些内容并照常运行。
8. 〔实测，0.144.4 和 0.180.0，Linux 终端〕同一个键：启动参数 > 已信任项目的 `.codex/config.toml` > `--profile` 的文件 > `config.toml`。项目文件能把沙箱改成完全访问。所以沙箱、审批、审批人、模型、服务商、mobe 的 MCP、指令一律走参数。每格一次运行。0.144.4 的终端里 `--profile` 有效（服务商来自那份文件），`resume` 时也有效。文件名用 `mobe-managed`。
9. 环节 35（同时启动的上限）先留；48 要先试「目录里有 ChatGPT 登录、模型走 Magpie」时请求只去 Magpie；18 要和「没有状态就不打字」同时上线（评审意见）。统计改为：删 27，hc 已有 5，留 30。
10. 〔实测，0.144.4、0.171.0、0.180.0，Linux〕`codex --profile … app-server` 会被拒绝，这个参数只给终端等命令用。切换前的无头 Codex 因此只去掉目录检查，不用单独的文件。
11. 〔实测，Pi 1.9.0，macOS 终端；1.5.0，Linux〕什么都不传会弹信任框，光标停在「信任」上；`--no-approve` 不弹框、项目扩展不运行、`AGENTS.md` 仍会读；`--approve` 扩展运行。
12. 实测都用真实程序和本机假模型，没有登录，没有经过 mobe。

## 结论

1. 整个目录的检查可以删。四种程序里只有 Codex 有这种检查，没找到它拦住过什么的记录，它却多次把正常 agent 锁死。
2. 不能只删检查、什么都不补。Codex 的启动参数只能**加或改**设置，不能**删**设置；`config.toml` 里多出的外部程序、附加指令会照样生效。
3. 所以每次启动**整份重写** `config.toml` 等 mobe 自己的文件，再清掉第 2 节点名的几个文件；其余文件一律不看。
4. Codex 的终端界面没有「忽略用户配置」的开关，只有 `codex exec` 有。每次换新目录可行但不划算，不建议。
5. 重写会抹掉 Codex 记下的「这个提示看过了」，提示框可能重新弹出，而 Codex 弹框时 hc 不知道。**这是新流程最大的风险，要先真跑。**
6. 没有配置源的旧式 agent，Codex、Pi 可能直接用用户本人的 `~/.codex` 等目录〔推断〕，**绝不能重写**；要先给它们建私有目录。
7. hc 已经管：起程序、报错、重名、状态、终端保活。hc 不管：目录信任、恢复哪个会话、配置、登录、程序退出后重启。
8. 今天启动前后共列出 62 个环节：必须留 29 个，hc 已有 5 个，说不出原因 28 个。留下的合成 5 步（第 7 节）。
9. 决策索引里没有一条要求做目录检查；要改的是两份契约（第 6 节末）。

## 名词

- **私有目录**：mobe 给每个 agent 单独准备的程序配置目录（Codex 叫 `CODEX_HOME`），在 `<agent 目录>/secrets/native/<程序>`。
- **配置源**：用户为该 agent 写的设定（`<agent 目录>/config`）。**冻结副本**：今天每次启动先把配置源复制成一份带校验值的只读副本，再复制进私有目录。
- **无头**：没有画面，daemon 直接用管道控制。hc 迁移后不再有，全部在终端里跑。
- **Magpie**：本机的模型网关，key 只放在它那里。

路径缩写：`H`=`src/mobe/core/edge/adapters/harness`，`APP`=`src/mobe/core/app/application`，`ACT`=`APP/actors`，`TERM`=`src/mobe/core/app/terminals`，`RT`=`src/mobe/core/runtime`，`CTX`=`src/mobe/core/domain/cells/kinds/agent/runtime/context.py`。

## 1. 每种程序今天的设置，能不能改用启动参数

### 1.1 Codex

优先级从低到高〔源码，两个版本相同〕：系统配置 < 企业 < 用户 `config.toml` < 项目 `.codex/config.toml` < `-c` 参数 < 受管配置（`managed_config.toml`、MDM）。**`-c` 同时压过用户和项目两份配置。** 表会合并，单值和数组会替换。

| 设置 | 今天在哪里 | 启动参数可以吗 | 证据 |
|---|---|---|---|
| `config.toml`（来自配置源） | `H/codex/native_env.py:249-337`；`projection/files.py:78-185` | 逐项可以用 `-c`；删不掉多余项 | 〔源码〕 |
| `AGENTS.md`（来自配置源） | 同上 | 路径固定在私有目录；可用 `developer_instructions` 另加，不能阻止读文件 | 〔源码〕 |
| skills | 配置源里的走复制；额外目录走 `H/codex/app_server.py:366-375` | 额外目录是 app-server 的请求，终端没有对应参数；要写成文件或 `skills.config` | 〔源码〕，要试 |
| mobe 的 MCP 服务 | `native_env.py:546-581`，`-c mcp_servers.mobe…` | 可以，已这样做 | 〔实测〕 |
| 插件带来的 MCP | `src/mobe/core/app/plugins.py:340-351`，`-c` | 可以 | 〔源码〕 |
| hooks | mobe 不给 Codex 写 hooks | 可用 `-c features.hooks=false` 整体关 | 〔源码〕 |
| 登录文件 `auth.json` | 私有目录内，或链接到共享登录 | 不可以，只能是文件 | 〔源码〕 |
| 登录存放方式 | `projection/config.py:29-63`；`RT/ports/model_provider/selection.py:444-483` | 可以：`-c cli_auth_credentials_store=…` | 〔源码〕 |
| 会话目录 | `native_env.py:309-330`，把 `sessions` 链接到 `state/sessions/codex` | 不可以，位置固定 | 〔源码〕 |
| 沙箱、审批 | `app_server.py:822-915`；校验 `src/mobe/kernel/impl/facts/launch_spec/args.py:378-434` | 可以：`--sandbox`、`--ask-for-approval` 或 `-c` | 〔文档〕 |
| 工作区沙箱允许写 `.git` | `native_env.py:583-680` | 可以：`-c sandbox_workspace_write.writable_roots=…` | 0.153.4 不加就写不了〔实测〕 |
| 审批人 | `native_env.py:546-581`，固定 `approvals_reviewer="user"` | 可以，已这样做 | 自动审批在 DeepSeek 上失败〔实测〕 |
| 主 Agent 不进沙箱（#1652） | `app_server.py:812` | 可以 | 〔源码〕 |
| 模型、思考强度 | `selection.py:444-483`；开会话时 `client.py:479-502` | 可以。恢复会话时**不传就沿用旧会话的值**，所以每次都要传 | 〔源码〕 |
| 模型服务商、地址、key | `selection.py:444-483`，key 只走环境变量 | 可以；迁移后 key 只经 Magpie | 〔源码〕 |
| Magpie 模型 | `launch/gateway.py:9-28`：**另用一个目录，每次启动整份重写 `config.toml` 和 `models.json`，没有目录检查** | 可以 | 〔源码〕；正是本提案的先例 |
| 目录信任 | mobe 不写；app-server 自己写进 `config.toml` | 看来可以：`-c 'projects={"/路径"={trust_level="trusted"}}'`；已有值时 Codex 不再问也不再写 | 〔源码〕，要试 |
| shell 环境 | `native_env.py:682-715` | 可以：`-c shell_environment_policy…` | 〔源码〕 |
| 更新提示 | `H/codex/interface/__init__.py:40-106` | 可以，已传 `check_for_update_on_startup=false` | 〔源码〕 |

无头与终端的差别：今天两者都先起 `codex … app-server`，`-c` 给的是它（`client.py:209-222`；终端见 `interface/__init__.py:40-106`），画面只是用 `--remote` 连上去；沙箱、审批、指令等再随「开会话」请求发送。迁移后没有 app-server，所有值都改放在 `codex` 命令本身。

**参数做不到的事**〔源码〕：删除一个键、清空一张表（`mcp_servers={}` 不会移除已有服务）。知道名字时可以逐个 `enabled=false`；`notify=[]` 能使通知程序失效。

### 1.2 Claude

| 设置 | 今天在哪里 | 启动参数可以吗 | 证据 |
|---|---|---|---|
| 设定文件（配置源复制） | `H/claude/runtime.py:106-172` | 指令可用 `--append-system-prompt`，设置可用 `--settings` | 〔文档〕，终端成员已用 |
| 会话 | `H/claude/terminal.py:105-185` | 可以：`--session-id`、`--resume` | 〔实测〕 |
| MCP | 同上 | 可以，且 `--strict-mcp-config` 会**忽略**其他来源 | 〔文档〕 |
| 权限、hooks、插件 | 同上，`--settings`、`--plugin-dir` | 可以；但 `--settings` 是合并，不去掉目录里已有的 hooks | 〔推断〕 |
| 关掉自动记忆 | `H/agent_sdk/__init__.py:113-208`（无头） | 环境变量 | 〔源码〕 |
| 登录 | 私有目录内，`runtime.py:205-251` | 不可以 | 〔推断〕 |
| 目录信任 | 私有目录的 `.claude.json` | 没找到只管信任的参数；写文件 | 弹框时 hc 状态是 `blocked`〔实测〕 |

### 1.3 Pi

| 设置 | 今天在哪里 | 启动参数可以吗 | 证据 |
|---|---|---|---|
| 设定、skills、扩展、指令 | `H/pi/loader.py:840-934` 交给自带加载器 | 终端命令行有对应参数 | 〔推断〕 |
| 会话 | 同上 | 可以，由 mobe 指定 | 〔实测〕 |
| 项目信任 | 批准记录 `loader.py:399-460`、`:601` | 可由参数或自己的配置预先写好 | hc 设计第 3 节 |
| 模型 | `loader.py:840-934` | 可以；迁移后经 Magpie | 〔推断〕 |
| 登录 | 私有目录内 | 不可以 | 〔推断〕 |

### 1.4 agy

| 设置 | 今天在哪里 | 启动参数可以吗 | 证据 |
|---|---|---|---|
| 工作目录 | `H/agy/projection.py:140-251`，`--gemini-dir` | 可以，已这样做 | 〔源码〕 |
| 模型、强度、模式、MCP、指令 | 同上，今天走 ACP 协议 | 没有 ACP 后要改成参数或文件 | **UNKNOWN**，mobe 还没有 agy 终端启动器 |
| 登录令牌 | `H/agy/native_env.py:51-107`，每次从私有目录复制到工作目录 | 不可以 | 〔源码〕 |
| 目录信任 | mobe 不处理 | UNKNOWN | 弹框时 `blocked`〔实测〕 |

## 2. 关键问题：不检查以后，目录里还有什么能起作用

假设 mobe 照样传自己的参数，但不看目录。下面的内容仍会生效〔源码，除注明外两个版本都有〕。

**A. `config.toml` 里的项。整份重写就全部消失。**

| 能做什么 | 键 |
|---|---|
| 运行外部程序 | 其他名字的 `mcp_servers.*`；`notify`；`[hooks]` 和 `hooks.state` 的已信任标记；`plugins`、`marketplaces`；`model_providers.*.auth`（取令牌的命令）；`js_repl_node_path` |
| 改指令 | `developer_instructions`、`instructions`、`model_instructions_file`、`compact_prompt`、`personality`、`project_doc_fallback_filenames`、`skills.config`、`[agents]` |
| 改权限 | `sandbox_mode`、`approval_policy`、`sandbox_workspace_write.*`（联网、可写目录）、`permissions`、`default_permissions`、`projects`、`shell_environment_policy`、`features.*`、`web_search` |
| 换模型或把内容送往别处 | `model`、`model_provider`、`model_providers.*`（含附加请求头）、`openai_base_url`、`chatgpt_base_url`、`model_catalog_json`、`otel`、`experimental_*_endpoint`、`forced_login_*`、`profile` |

mobe 已用参数传的单值（模型、沙箱、审批）会压过文件；其余不会。

**B. 单独的文件。重写 `config.toml` 管不到，要点名处理。**

| 文件 | 作用 | 建议 |
|---|---|---|
| `AGENTS.override.md` | 优先于 `AGENTS.md` | 配置源没有就删 |
| `AGENTS.md` | 指令 | 由 mobe 重写；配置源没有就删 |
| `.env` | 启动时载入环境变量，只挡 `CODEX_` 开头的；能改 `PATH`、代理、服务地址 | 删 |
| `hooks.json` | 运行程序；要 `config.toml` 有信任标记才不问就跑 | 配置源没有就删 |
| `rules/*.rules` | 免询问的命令。`default.rules` 由 Codex 在用户点「以后都允许」时写入 | **要决定**：删会丢用户的选择。建议留 `default.rules`，删其他 |
| `skills/`（除 `.system`）、`agents/*.toml` | 指令、子 agent | 只留配置源里有的；agent 自己装的会丢，**要决定** |
| `environments.toml` | 远程执行环境 | 删 |
| `managed_config.toml` | **压过 `-c`**；这个位置只在 Windows 的旧版（0.144.4）生效，0.180.0 已忽略 | 删 |
| `plugins/`、`.tmp/`、`cache/`、`skills/.system/` | 插件内容。**今天的检查本来就跳过它们**（`native_env.py:111-123`） | 不看；没有配置启用就不加载 |
| `models_cache.json` | Codex 自己下载的模型清单，里面带每个模型的基础指令。今天也不查（`native_env.py:104`） | 不看；它会自己刷新 |
| `memories/` | 作为背景读入 | 不看；不想要就 `-c features.memories=false` |
| `auth.json` | 决定用哪个账号 | 不碰 |
| `<名字>.config.toml` | 只在传 `--profile` 时用 | 不看 |

目录外还有 `$HOME/.agents/skills`（今天也不查，HOME 已指向 agent 自己的工具目录）和项目自己的 `.codex/`、`AGENTS.md`（按设计照常读取）。

**能不能让 Codex 忽略用户配置？** 终端界面和 app-server 都没有这个开关；`--ignore-user-config` 只在 `codex exec`〔源码，两个版本〕。`--strict-config` 只是遇到不认识的键就报错，不是忽略；升降级时它会造成新的锁死，**不要用**。

**每次新建目录，只把会话和登录链接进去？** 登录链接可行：0.144.4 顺着链接原地写，0.180.0 先找到链接的真实文件再替换，两者都不会弄断链接〔源码〕。但会丢掉状态数据库、会话索引、历史和各种「已看过」标记，每次都像第一次使用。比「重写＋点名清理」多出很多要试的东西，**不建议**。

**重写 `config.toml` 的代价。** Codex 自己也写这个文件：目录信任、「提示已看过」（`[notice]`）、换模型提示、画面设置（`[tui]`）、旧版的 `personality`、用户在画面里改的模型和 MCP。处理办法：
- 信任、模型、沙箱由 mobe 每次给出，不必保留。
- `personality`：0.144.4 自己写入 `"pragmatic"`〔实测〕。重写后消失，但同一次运行里旧版仍可能加回。它改变 agent 的语气，是否固定由产品决定。
- **建议只保留两处**：`[notice]`（两个版本里都只记提示是否看过、是否自动选快速模式）和 `tui.screen_reader_detection_done`（新版每次开画面时写）。不要整张保留 `[tui]`：0.180.0 的这张表还有默认远程主机等项〔源码〕。其他全部以 mobe 为准。文件读不懂时丢掉旧的，照常启动。
- 旧文件不另存：里面可能有附加请求头等私密内容。

**旧式 agent。** 没有配置源的 agent（`agent start` 直接建出来的就是，`ACT/agents_registry.py:434-457`）不走这套准备（`CTX:96-108`）。Claude 已另有私有目录（`RT/agent/home/environment.py:346-354`）；Codex、Pi 看来仍用用户自己的目录〔推断〕，重写就会改坏用户本人的配置。第一次按新流程启动前要给它们建私有目录，登录怎样带过去要单独决定。

## 3. Claude、Pi、agy 有没有同样的检查

没有一家像 Codex 那样扫整个私有目录。有的是范围较小的检查：

| 检查 | 位置 | 拒绝什么 | 程序自己写的文件会锁死 agent 吗 |
|---|---|---|---|
| ① 冻结副本核对（四种都有） | `RT/ports/agent_runtime/config.py:331-363` | 副本多、少、改了任何文件或权限；Claude 的 `.claude.json` 例外 | 会，只要程序能写到副本。Pi 发生过 |
| ② Codex 整目录清单 | `H/codex/native_env.py:152-247` | 不认识的文件、链接、特殊文件 | **会，多次发生** |
| ③ Codex 已复制文件核对 | `H/codex/projection/files.py:78-185` | 内容不同就报 `drifted`，只容忍 `tui` 和登录方式 | 会：信任、`personality` 写进配置源提供的 `config.toml` |
| ④ Claude 已复制文件核对 | `H/claude/runtime.py:380-415`、`:418-460` | 复制过去的文件被改；`.claude.json` 例外；**不认识的文件不管** | 可能：配置源带 `settings.json` 而 Claude 改了它〔推断〕，没有记录 |
| ⑤ Pi 设置检查 | `H/pi/resources/pi_controlled_loader.mjs:215-291` | 副本或项目里的动态包、扩展、链接 | 现在不会，Pi 的设置只放内存 |
| ⑥ agy 令牌检查 | `H/agy/native_env.py:45-91` | 令牌是链接或特殊文件 | 没有记录 |
| ⑦ git 身份等小文件（四种都有） | `CTX:443-486` | 与预期不同就报 `drifted` | 可能：agent 执行 `git config --global` 若改到该文件〔推断〕 |

有记录的锁死：

| 事件 | 触发的检查 | 证据 |
|---|---|---|
| `session_index.jsonl`（KP-310） | ② | 已登记，已加名单 |
| 0.178.0 的新数据库和 `tmp/arg0-macos`（#1663） | ② | 〔实测，macOS〕，已加名单 |
| 0.144.4 的 `.personality_migration`（KP-480）；只升级到 0.180.0 救不回来 | ② | 〔实测〕 |
| 从 0.180.0 降到 0.144.4：第一次能启动，约 1.4 秒后写入两处，第二次被拒，重启 daemon 无用 | ②，以及③ | 〔实测，Linux〕 |
| 用过 0.93.0，留下 `tmp/path/…/applypatch` 链接，换回新版仍被拒 | ② | 〔实测，Linux〕 |
| Codex 写入目录信任（#2602） | ③；配置源没有 `config.toml` 时是② | 〔实测〕 |
| Pi 把 `settings.json` 写进冻结副本 | ① | `docs/guides/pi-projection-recovery.md`，已修 |

另外，**用户改了 Codex 的配置源也会触发③**：新内容和私有目录里的旧内容不同就被拒；从配置源删掉的文件则触发②〔推断〕。正式的改法是走重新绑定。Claude 会直接接受新内容。新流程对四种都直接接受。

## 4. 今天的检查保护了什么，谁能写这个目录

找不到专门写明「为什么扫整个 Codex 目录」的决定；代码最早出现在 2026-09-24 的发布里，没有说明。最近的依据是 `docs/design/design-agent-home-dirs.md:161-171`：个性只来自配置源，启动后配置源变化要报错。

| 谁能写 | 今天的检查有用吗 |
|---|---|
| Codex 自己 | 只造成误拒 |
| 沙箱内的 agent | 目录不在工作区里，一般写不到〔推断〕 |
| 不进沙箱的 agent（主 Agent），以及由 MCP、hooks 起的程序 | 能写。检查会发现多出的 `.env`、`AGENTS.override.md`。但它们同样能改**配置源**、共享登录或 mobe 的数据，检查挡不住 |
| 用户本人、同一系统账号的任何程序 | 同上。`d-agent-acts-as-user`：同账号的 agent 视同用户 |
| 旧版 mobe 或旧版 Codex 的残留 | 只造成误拒 |
| 其他系统账号 | 靠目录权限 0700 挡住，与检查无关；**权限要保留** |

**删掉以后失去的**：有程序往目录放了会生效的文件时，今天下次启动会报错停住。新做法对第 2 节 A、B 点名的内容改为直接覆盖或删除，**不报错，但也不生效**。真正失去的是：(a) 未来版本 Codex 新增一种会生效的文件时，mobe 不会自动发现；(b) 出事的痕迹只剩一行日志。(a) 应靠升级 Codex 时核对一次名单，不靠锁死用户的 agent。

## 5. A 部分：hc 启动 agent 时已经做了什么

mobe 用的是固定版本 0.1.22 的私有 hc，通过接口直接给程序和参数，**不用模板**。所以「模板」和「第一条消息」两行目前帮不上 mobe。

| 事项 | hc 做什么 | 不做什么 | 证据 |
|---|---|---|---|
| 起程序 | 按程序、参数、工作目录开终端；找不到程序或目录就返回 `spawn_failed` | 不安装程序 | 帮助可见；源码 |
| 重名 | 同名终端还活着就拒绝（`name_taken`）；名字最长 32 字 | 不知道哪个是哪个 agent，要靠标签 | 帮助可见；源码 |
| 环境 | 用 hc 自己的环境，加终端类型，再叠加调用者给的变量 | **不隔离，不清理**；叠加的变量会**写进磁盘** | 源码；落盘为〔实测〕 |
| 目录信任 | 无 | 不回答。Codex、Pi 弹框时**没有状态**，hc 照样打字，回车等于点了信任、消息丢失 | 〔实测〕 |
| 恢复会话 | 无 | 不知道程序的会话编号 | 文档；源码 |
| 状态 | 程序上报空闲、忙、完成、等人、出错及原因；进程退出、退出码 | 程序不报就是空，**不看屏幕猜** | 文档 |
| 第一条消息 | 模板才有：等程序第一次上报再打，没等到就不打并说明「可能停在对话框」。默认等 60 秒（文档写 30 秒，源码是 60 秒） | 不重试 | 文档；源码 |
| 模板 | Markdown 文件，只有命令、说明、就绪方式、提交键等几项 | 没有环境、目录、信任、会话 | 文档 |
| 打字 | 按状态拒绝；`blocked` 时拒绝；草稿未清时等待 | 状态为空时不拒绝 | 帮助可见；〔实测〕 |
| 保活 | 客户端断开、hc 更新后终端还在 | 机器重启后不重跑原命令；`keep` 只换成一个空 shell | 帮助可见 |
| 程序退出 | 报告退出码 | 不重启程序 | 文档 |
| 配置、登录、权限 | 无 | 文档明说不是沙箱，也不管权限 | 文档 |

## 6. B 部分：今天启动前后的每一个环节

「类型」：全＝四种都有。未逐行走过的来源：组织变更触发的自动启动和 PAC 派单触发的启动；它们最后都进入 `ACT/lifecycle_ops.py`。

| # | 环节 | 位置 | 类型 | 判定 |
|---|---|---|---|---|
| 1 | 找到这个 agent；不归本机管的拒绝 | `ACT/agent_start/__init__.py:109-113` | 全 | 必须留，原因：否则不知道启动谁，或抢了别处在管的 agent |
| 2 | 在下一层再找一遍、再拒绝一遍 | `ACT/lifecycle_ops.py:621-638` | 全 | 说不出原因，删 |
| 3 | 每个成员一把锁 | `ACT/agent_start/orchestrator.py:41` | 全 | 必须留，原因：同时「启动」和「停止」会留下没人管的程序；停止和销毁也要用同一把 |
| 4 | 读上次的程序类型、会话、目录、参数 | `ACT/agent_start/__init__.py:129-153` | 全 | 必须留，原因：没有它接不回原会话 |
| 5 | 确定用哪个模型 | 同上 `:164` | 全 | 必须留，原因：恢复会话不传模型就会沿用旧模型 |
| 6 | 再确定两遍模型 | `ACT/lifecycle_ops.py:644`；`APP/netendpoints/endpoints.py:126-177` | 全 | 说不出原因，删 |
| 7 | Pi 项目批准记录及 git 核对 | `ACT/agent_start/__init__.py:166-182`、`:246-257`；`H/pi/loader.py:399-460`、`:601` | Pi | 说不出原因，删（害处有，但 Codex 今天已经不问；见表后①） |
| 8 | 检查程序类型是否登记 | `ACT/agent_start/__init__.py:183-194` | 全 | 说不出原因，删（没有启动器自然会报错） |
| 9 | 在 PATH 里找程序 | 同上 `:204-213` | 全 | hc 已有，删 |
| 10 | 检查工作目录存在 | 同上 `:231-242`；`RT/harness/actor/io_port.py:54` | 全 | hc 已有，删 |
| 11 | 没有指定目录时建默认工作区 | 同上 `:243` | 全 | 必须留，原因：没有目录就开不了终端 |
| 12 | 比较旧会话的模型与现在的模型 | 同上 `:278-283` | 全 | 说不出原因，删（每次明确传模型） |
| 13 | 拒绝把 key 带进终端 | `ACT/agent_start/preflight.py:164`；`RT/harness/runtime/launcher.py:420-437` | 全 | 必须留，原因：hc 会把终端变量写进磁盘〔实测〕；R10；两处合成一处 |
| 14 | 查这个成员是否已在运行 | `preflight.py:170-219`；`orchestrator.py:52-56` | 全 | 必须留，原因：两个程序会写同一个会话；合成一次查询，`name_taken` 作最后防线 |
| 15 | hc 通信文件路径长度 | `preflight.py:183-185` | 终端 | 说不出原因，删（超长时启动 hc 本身就失败） |
| 16 | 检查用户的启动参数 | `args.py:378-451` | 全 | 必须留，原因：`d-agent-acts-as-user` 写明普通成员的限制不变，`--yolo` 会取消它 |
| 17 | 读插件清单，变成参数 | `src/mobe/core/app/plugins.py:317-369` | 全 | 必须留，原因：否则用户装的 MCP 和 skills 不出现；只读一次 |
| 18 | 启动前检查登录文件（最多三次） | `preflight.py:60-93`；`CTX:308`；`H/codex/native_env.py:125` | Codex | 说不出原因，删（见表后②） |
| 19 | 核对共享登录链接指向 | `CTX:111-114`、`:399` | Codex、agy、Claude | 说不出原因，删（能改链接的程序本来就能读登录；见表后③） |
| 20 | 换程序类型时先停旧程序 | `orchestrator.py:57-78` | 全 | 必须留，原因：两个程序会抢同一个收件箱；仅换类型时 |
| 21 | 启动前拍快照、失败时回滚 | `orchestrator.py:116`、`:149-150` | 全 | 说不出原因，删（失败就显示失败；换类型失败后不再自动退回旧的） |
| 22 | agent 不存在就新建 | `orchestrator.py:98-115`；`ACT/agents_registry.py:434` | 全 | 必须留，原因：没有身份就收不到消息；应同时建配置源 |
| 23 | 多次核对 agent 没被换掉 | `lifecycle_ops.py:674`、`:719` | 全 | 说不出原因，删（写文件到开终端都在第 3 行的锁里） |
| 24 | 为检查旧会话先完整准备一遍目录 | `ACT/resume_support.py:24-106` | 全 | 说不出原因，删（受决策约束，见下） |
| 25 | 建 agent 目录，权限 0700 | `ACT/agents_registry.py:424`；`CTX:335-347` | 全 | 必须留，原因：没有目录程序就写不了；0700 挡住其他账号读登录 |
| 26 | 每次核对目录回执、位置和权限 | `CTX:280-300`；`RT/agent/home/effects.py:310-322` | 全 | 说不出原因，删（见表后④） |
| 27 | 读成员权限策略，限时等待 | `lifecycle_ops.py:708`；`src/mobe/core/app/composition/cells/reconcile.py:205-240` | 全 | 必须留，原因：组织对成员工具的限制靠它（R15）；直接读，不用等线程 |
| 28 | 清旧恢复标记、旧会话引用 | `lifecycle_ops.py:718-731`、`:767` | 全 | 说不出原因，删（写一条新记录即可） |
| 29 | 记下「应当运行」 | 同上 `:705`、`:735-772` | 全 | 必须留，原因：机器重启后靠它决定启动谁（R7） |
| 30 | 五步带日志、可回滚的流程 | `src/mobe/core/app/lifecycle_manager/steps.py:83-107` | 全 | 说不出原因，删（只剩一个外部动作：开终端） |
| 31 | 登记消息路由 | 同上，`route.*` 两步 | 全 | 必须留，原因：没有路由消息送不到；放在新建时，不必每次启动 |
| 32 | 启动后观察 1 秒 | `lifecycle_ops.py:766`、`:828` | 全 | hc 已有，删 |
| 33 | 启动后核对接上的是不是原会话 | `resume_support.py:108` | 全 | 说不出原因，删（会话编号由参数指定） |
| 34 | 记下会话编号 | `lifecycle_ops.py:772`；`TERM/connector/codex.py:211` | 全 | 必须留，原因：hc 不知道会话；没有它下次变成新会话 |
| 35 | 同时最多启动几个 | `RT/harness/actor/behaviors/process_events.py:43-138` | 全 | 说不出原因，删（没找到记录的理由；要试一次几十个同时启动） |
| 36 | 启动编号、认领、计时 | 同上 | 全 | 说不出原因，删 |
| 37 | 失败次数和等待时间 | `RT/harness/actor/behaviors/reconcile.py:60-325` | 全 | 必须留，原因：hc 不重启程序；没有上限会无限重启。只留设计里的 3 次 |
| 38 | 登记孤儿进程 | `RT/harness/actor/` | 无头 | hc 已有，删 |
| 39 | 第二把启动锁 | `ACT/agents_admin/registry_ops.py:682-709` | 全 | 说不出原因，删（与第 3 行合并） |
| 40 | 冻结配置源并算校验值 | `RT/agent/home/config.py:183-209` | 全 | 说不出原因，删（见表后⑤） |
| 41 | 生成冻结副本并整份核对 | `config.py:279-411`；`RT/ports/agent_runtime/config.py:331-363` | 全 | 说不出原因，删（见表后⑤） |
| 42 | 不从配置源复制登录文件 | `config.py:54-57`、`:295` | 全 | 必须留，原因：否则配置源里的 `auth.json` 会盖掉 agent 的登录；改为跳过，不报错 |
| 43 | 写 git 身份等小文件 | `CTX:370`、`:443-486` | 全 | 必须留，原因：提交作者靠它；改为直接覆盖。终端里今天已不传 `GIT_*`（`RT/harness/runtime/interactive_env.py:12-63`），要确认是否还生效 |
| 44 | 把 mobe 的文件写进私有目录 | `H/codex/native_env.py:302`；`H/claude/runtime.py:155-172` | Codex、Claude、Pi | 必须留，原因：指令和设置靠它；改为每次覆盖 |
| 45 | 核对已写的文件没变 | `projection/files.py:78-185`；`runtime.py:380-460` | Codex、Claude | 说不出原因，删（见表后⑤） |
| 46 | 扫描整个 Codex 目录 | `H/codex/native_env.py:152-247` | Codex | 说不出原因，删（见表后⑥） |
| 47 | 会话目录链接 | `native_env.py:309-330`；`runtime.py:152`、`:172` | Codex、Claude | 必须留，原因：旧会话都在链接后面，没有就接不上；缺了才建 |
| 48 | 备份自定义服务商的登录 | `native_env.py:367` | Codex | 说不出原因，删（key 只经 Magpie） |
| 49 | Pi 版本、安装包和加载器检查 | `H/pi/loader.py:220-236`、`:484`、`:840-934` | Pi 无头 | 说不出原因，删（终端直接运行 `pi`） |
| 50 | 复制 agy 登录令牌 | `H/agy/native_env.py:51-107` | agy | 必须留，原因：agy 只在工作目录找令牌，不复制就是未登录 |
| 51 | 按名单组出环境变量 | `RT/agent/home/environment.py:193-417` | 全 | 必须留，原因：程序要靠它找到自己的目录和身份；按名单给，daemon 的凭据才不会被带进去 |
| 52 | 把自己的 `mobe` 放在 PATH 最前 | 同上 `:11-18` | 全 | 必须留，原因：否则 agent 可能调用另一个旧版（#1584） |
| 53 | 取出授权的 key 放进环境 | 同上 `:274-394` | 无头 | 说不出原因，删（`d-hc-only`：key 只经 Magpie） |
| 54 | 写 Magpie 的模型配置 | `H/codex/launch/gateway.py:9-28` | 用 Magpie 的 | 必须留，原因：否则连不上网关。今天另用一个目录，配置源在那里不生效；应并入第 44 行的同一份 `config.toml` |
| 55 | 下载并启动固定版本的 hc | `TERM/supervisor/supervisor.py:229-307` | 全 | 必须留，原因：没有 hc 就没有终端（R2、R8、R19）。启动 hc 时要用去掉凭据的环境（`supervisor/environment.py:30-67`）：hc 会把自己的环境传给每个终端 |
| 56 | 启动摘要、令牌、终端快照的核对 | `TERM/connector/__init__.py:60-155`；`TERM/members.py:47-73` | 终端 | 说不出原因，删（用固定名字和标签认领） |
| 57 | 写 MCP、权限设置文件，组成命令 | `H/claude/terminal.py:105-185`；`TERM/connector/prepare.py:27-90` | 全 | 必须留，原因：没有 MCP 就读不了收件箱；没有权限设置，第 27 行的限制不生效 |
| 58 | 起 app-server、连接、核对配置、等会话 | `TERM/connector/codex.py:238-339`；`H/codex/launch/validation.py:137` | Codex | 说不出原因，删（见表后⑦） |
| 59 | 允许沙箱写 `.git` | `H/codex/native_env.py:583-680` | Codex | 必须留，原因：0.153.4 不加就不能提交〔实测〕 |
| 60 | 各类型自己的就绪等待 | `RT/harness/runtime/launcher.py:467-561` | 全 | hc 已有，删（状态上报；一直没有状态就按设计通知人） |
| 61 | daemon 重启：恢复准入、不活跃分类、过期流程清理 | `APP/restore.py:661-865`；`APP/startup.py:343-378`、`:678-708` | 全 | 说不出原因，删（受决策约束，见下） |
| 62 | 新消息唤醒，daemon 重启后认领或重启 | `APP/restore.py:473-556`；`APP/messaging/maintenance.py:299` | 全 | 必须留，原因：hc 不重启程序，也不知道有消息；裁定要求只有 `agent stop` 算停止。今天只能唤醒「因久未活动没恢复」的 agent |

**涉及安全的删除，失去什么：**

- ①（7）Pi 项目里的扩展是代码，今天要用户先批准一次。删后，在某目录启动 Pi 就等于信任它。Codex 今天已经如此。**请负责人明确同意这一条。**
- ②（18）不保护凭据，只是提前告诉用户「没登录」。删后要等程序自己显示登录页；Windows 上 hc 的回车曾误点「开始登录」〔实测〕，所以**状态为空时不能打字**。
- ③（19）链接被改到另一个账号时不再报错，agent 会用那个账号。能改链接的程序本来就能直接读两份登录。
- ④（26）目录权限被放宽后不再拒绝启动。改为每次把 mobe 建的目录设回 0700，不用检查。
- ⑤（40、41、45）配置源被改时不再报错，新指令下次启动生效。能改配置源的程序视同用户。
- ⑥（46）见第 4 节。
- ⑦（58）不再启动后向 Codex 核对「实际用的服务商、账号、设置来源」。今天的核对也不比较用户配置的内容。失去的是企业受管配置改掉 mobe 参数时的提示。

**要改决策或契约才能删的（单列）：**

| 环节 | 出处 | 要做什么 |
|---|---|---|
| 40、41、45 | `contract/identity/native-projection.md`、`contract/identity/config-binding.md`；`docs/design/design-agent-home-dirs.md:161-171` | 契约改为「每次启动覆盖」；决策索引没有对应条目 |
| 46 | 没有决策；契约只管冻结副本，不管整个目录 | 可直接删，建议同时登记新决定 |
| 24 | `d-claude-missing-session`：无头 Claude 会话不见时新建一个 | 与 hc 设计「会话找不到存为失败」不同，要由新决定取代 |
| 58 | `d-codex-idle`、`d-sdk-first-start`、`d-member` | 随 `d-hc-only` 一起取代；第 34 行保留，但做法跟着变 |
| 61 | `d-boot-without-agents`：daemon 先可用，agent 后台恢复 | 新流程仍满足它，只删旧的分类和流程清理 |
| 7 | `d-hc-only` 裁定 1 允许目录信任自动确认 | 说明它包含 Pi 项目扩展 |

## 7. C 部分：建议的新启动流程

三个入口（用户启动、daemon 重启、新消息到了但 agent 没在跑）走同一条路，四种程序相同：

1. **拿锁，看是否已在运行。** 读该成员的记录；按固定名字问 hc。程序活着就认领并结束，什么文件都不改；程序已退出、终端还留着，就先移除旧终端再往下走。名字由 agent 和成员算出（hc 只收 32 字以内的小写字母、数字、`-`、`_`；今天已这样做）。
2. **写自己的文件。** 缺目录就建（0700）。整份覆盖 mobe 的配置、指令、skills；删掉第 2 节 B 点名的文件；登录、会话、其他文件不看不动。删除只针对这个固定名单，遇到链接只删链接本身。
3. **组命令和环境。** 身份、MCP、权限、模型、目录信任、会话编号全用参数；环境按名单给，不含 key。
4. **记下「应当运行」，让 hc 开终端。** 失败就直接显示 hc 的原因。
5. **等程序第一次上报空闲。** 之后才送消息通知。会话编号：Claude、Pi 在第 3 步已定；Codex、agy 要等会话文件出现才记，Codex 可能到第一轮对话才有。没有状态就不打字，按 hc 设计通知人；连续 3 次没到空闲就停。

放锁在第 5 步开始等待之前，这样「停止」不会被卡住。

| 差别 | Codex | Claude | Pi | agy |
|---|---|---|---|---|
| 私有目录 | `CODEX_HOME` | `CLAUDE_CONFIG_DIR` | `PI_CODING_AGENT_DIR` | `--gemini-dir` |
| 会话 | `resume <编号>`；新会话启动后从自己目录找 | 参数指定 | 参数指定 | 启动后从自己目录找 |
| 目录信任 | `-c projects={…}` | 写 `.claude.json` 里该目录一项 | 参数 | UNKNOWN |
| mobe 重写的文件 | `config.toml`（保留两处，见第 2 节；含 Magpie）、`AGENTS.md`、skills | `settings.json`、`CLAUDE.md`、skills；**不整份重写 `.claude.json`** | `settings.json`、指令、skills | UNKNOWN |
| 点名删除 | 第 2 节 B | 要另列一份 | 要另列一份 | 要另列一份 |
| 特别一项 | 沙箱允许写 `.git` | 忽略其他 MCP 来源 | 无 | 复制登录令牌 |

**逐个情况走一遍**（都是按代码推断，要真跑）：

| 情况 | 今天 | 新流程 |
|---|---|---|
| Codex 升级，多出新文件 | 不在名单就锁死 | 不看，正常启动 |
| 0.180.0 降到 0.144.4 | 第二次启动被拒〔实测〕 | `.personality_migration` 不看；`personality` 被重写抹掉。旧版能否读新版的数据库和会话，与 mobe 无关但要试 |
| 0.144.4 升到 0.180.0 | 已锁死的救不回来〔实测〕 | 正常启动，不用清理 |
| 残留 `tmp/path/…/applypatch` 链接 | 换回好版本仍被拒〔实测〕 | 不看。两个版本只在 `tmp/arg0`、`tmp/arg0-<系统>` 下新建自己的目录，不使用 `tmp/path`〔源码〕，留着无害 |
| 太旧的 Codex（0.93.0） | 启动失败并留下链接 | 程序退出，hc 报退出码；换好版本后直接能启动 |
| Codex 写入目录信任 | #2602 之前被拒 | 参数已给信任，应不再写；写了也会被下次覆盖 |

与 #2602 共用一条规则：**`config.toml` 以 mobe 为准，多出来的不是拒绝的理由。** #2602 照常用于 0.5.7，新流程上线后它的放行名单随目录检查一起删。

## 8. 定设计之前要用真 Codex 试的

用隔离目录，0.144.4 和 0.180.0 各跑一遍；**第 1、2 项不过，第 7 节第 2 步就要改**。

1. 每次重写 `config.toml` 后启动终端界面：有没有任何提示框出现（完全访问警告、换模型、信任、更新、hooks、额度）；只保留第 2 节说的两处是否足够。
2. `-c projects={…}` 后终端界面是否不问信任、不写文件；分别试仓库根、子目录、另一个工作树、经过链接的路径、非 git 目录。源码显示会先按当前目录、再按主仓库根查找；实测的写入位置来自 app-server，不能代替终端界面。
3. 验收一：升级一次、降级一次，每次都要「启动、停止、再启动」成功，原会话还在。
4. 验收二：先用一次 0.93.0，留下 `tmp/path` 链接，再换好版本启动。
5. 逐个放入第 2 节 B 的文件和一个多余的 `mcp_servers`、`notify`，确认重写和清理后都不生效，参数也确实压过项目 `.codex/config.toml`。
6. 没登录、登录过期时终端界面显示什么，hc 有没有状态。
7. 登录是链接时刷新一次令牌，链接是否还在。
8. 新会话的编号在终端里何时出现、写在哪里；恢复旧会话时换模型、沙箱、审批，新值是否生效；额外 skills 目录在终端里怎样给。
9. Windows：旧版是否真会读私有目录里的 `managed_config.toml`；程序还开着文件时能否覆盖。
10. 其他三种各试一次：重写自己的文件后启动两次，不弹框、会话还在。agy 的参数要从头查。

## 9. 要由人决定的

- `personality` 是固定，还是不管（产品）。
- 用户在 Codex 画面里点的「以后都允许」和自己装的 skills，要不要跨启动保留。
- Pi 项目扩展是否同样「启动即信任」。
- 旧式 agent 转到私有目录时，登录怎么带过去。
