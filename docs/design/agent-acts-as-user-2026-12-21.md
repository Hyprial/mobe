# 本机 Agent 以用户身份行事：决定记录

当前状态：未实现（准入与 CLI 改动见 #1637）

2026-12-21 · 负责人裁定（协调者转达），细则由协调者补充 · 议题 #1579 · 决策行 [d-agent-acts-as-user](../reference/decisions.md#d-agent-acts-as-user)

## 裁定

1. 本机同一系统用户的调用方，包括 Agent 会话，可以以用户身份行事。系统不区分本机同用户的 Agent 与用户本人。
2. 不做委托机制。权限控制留给以后的 Auto 机制（[ROADMAP G8](../../ROADMAP.md)）。

## 细则

- **本机**：同一系统用户经本机 IPC 的调用方，对所有按进程拓扑准入的方法都视为运维者。范围是 #1593 的服务商、模型、`userKey.*` 与经预览确认的删除和重置，加上 [2026-12-09 拓扑设计](owner-device-approval-process-topology-2026-12-09.md)一批：`user.device.*`、手机配对、`message.member_delivery.retry`、`daemon.proxy.*`、`autoupdate.configure`、`config.get`、`user.profile.*`、`daemon.subscribe`。
- **不在上述清单**：成员终端 attach 的检查是防止终端接到自己的自环保护，是否改动由 #1637 确认。
- **远程**：不是从本机 IPC 来的请求（手机通道、组织对端与转发）仍被拒绝，错误码为 `LOCAL_OPERATOR_REQUIRED`。
- **CLI**：`require_operator_shell` 全部去掉，包括 `mobe user device` 与 `mobe daemon proxy`。
- **手机配对**：[d-pairing-allow-on-computer](../reference/decisions.md#d-pairing-allow-on-computer) 的含义是「在电脑上，不在手机上」。电脑上的 Agent 满足它。
- **对话里先问**：mobe 删除东西或改动账号前，仍先在对话里问用户，不擅自加 `--yes`。这是 `skills/mobe/` 的行为约定，daemon 不把关。
- **受管 Claude 模板**：普通成员 Agent 的模板不改，仍拒绝 `mobe agent destroy`、`mobe daemon`、`mobe init` 与 `mobe org fs`；主 Agent 已去掉这些拒绝规则（#1652，负责人「先做功能，权限以后再管」）。按注册表的 main 标记在每次解析启动策略时派生，不存状态、不改写 cell 文档；用户自己加的拒绝规则仍生效。
- **受管 Codex 沙箱**：主 Agent 的 Codex 会话不加沙箱（`danger-full-access`），因为沙箱会拦住 daemon 的 socket，daemon 类 `mobe` 命令都跑不了（#1652）。启动与恢复、交互与无界面都按 main 标记派生，不存状态；用户在启动参数里自己指定的沙箱优先。因此它的命令能访问外网和工作区外的文件。审批策略是 `on-request`：普通命令不再请求审批，也不改为 `never`，因为那样 Codex 会拒绝所有 MCP 工具调用。普通成员 Agent 的沙箱不变。

## 撤销的内容

- S7 委托设计（#1581 的早期版本）：确认请求、委托方法名单、审计链。它的两个待决问题 H1（人类在场方案）与 H2（审计密钥保管）一并撤销。
- [d-local-operator-topology](../reference/decisions.md#d-local-operator-topology)：不再按进程拓扑区分本机调用方，只按来源区分。
- [d-confirm-request](../reference/decisions.md#d-confirm-request) 中的系统确认卡片与终端提示；「对话里先问」保留。

## 落地

#1637 实现，并同步请求契约、错误声明、KP-308、术语表「本机运维者判定」、skill 文案，以及本机与远程两侧的测试。它合入前，daemon 与 CLI 仍按旧规则拒绝。
