/**
 * implG2 (2026-11-02) 决策记录：
 * - 写侧数据层：agent.create / agent.stop 经生成 client，组件不接触传输细节。
 *   错误统一归一为 AgentRequestError（契约 code、dispatch 三态、error.data），
 *   文案映射在本层完成，组件只渲染 tone+text。
 * - dispatch=unknown 一律「结果未知」，不显示成功、不自动重试（retry=never
 *   由生成 client 与传输层保证，本层不再叠加重试）。
 * - providerDefault 三个契约分支如实区分：对象=已捕获凭据信息（captured=true），
 *   字符串=历史 provider 名（不得当作已捕获凭据），null=无。
 * - agent.stop 的 LIFECYCLE_OPERATION_UNSETTLED 表示指令已发出但结果未知，
 *   文案保留「结果未知」语义；空 removed 是合法结果（没有在运行的运行项），
 *   不显示为失败。
 * implG3 (2026-11-02) 决策记录：
 * - agent.start 已从契约/目录/生成 client 移除（implBc rework @ 966709bdab），
 *   本层不再提供任何 start 数据路径；启动入口一律「暂不可用」且零请求。
 * - create/stop 错误文案覆盖合并后契约声明的全部错误码（create 30、stop 48），
 *   映射表 CREATE_DECLARED_ERROR_TEXT / STOP_DECLARED_ERROR_TEXT 导出供
 *   覆盖测试对照 openapi.json 机械核验；未声明 code 才走通用兜底文案。
 *   表结构：SHARED_DECLARED_ERROR_TEXT（两方法共同声明码）+
 *   CREATE_ONLY_ERROR_TEXT / STOP_ONLY_ERROR_TEXT（各自独有声明码）合成。
 *   create 独有四码沿用 implG2 已验收文案；stop 独有码按生命周期 saga 语义
 *   措辞（管理器不可用/超时未结算/领域步骤失败/路由与 harness 步骤失败）。
 * - 结算未知类 code（SUBMIT_OUTCOME_UNKNOWN、LIFECYCLE_OPERATION_UNSETTLED、
 *   LIFECYCLE_OPERATION_TIMEOUT、LIFECYCLE_COMPENSATION_TIMEOUT、
 *   DOMAIN_COMMAND_TIMEOUT、AGENT_DESTROY_SETTLEMENT_UNKNOWN）一律「结果未知」；未送达类
 *   （PORT_CLOSING、PORT_OVERLOADED、SENDER_UNRESOLVED、
 *   ACTOR_*_UNDELIVERED）一律「未执行/未送达」；其余如实「未完成/未执行」，
 *   绝不显示成功。SUBMIT_OUTCOME_UNKNOWN 的 operationId 出现在文案中。
 * implS2 (2026-11-02, second submission) 决策记录：
 * - agent.start 重新进入契约（合并 4235a9d61c），START_DECLARED_ERROR_TEXT
 *   覆盖其全部 66 个声明码：SHARED ∪ CREATE_ONLY（start 复用 create 前置的
 *   四码）∪ STOP_ONLY（start 与 stop 共享同一生命周期 saga 词汇）∪
 *   START_ONLY（前向 launch 家族 14 码 + 启动专属 SUBMIT_OUTCOME_UNKNOWN
 *   改写）。startFailureMessage 的 operationId 文案用「启动受理结果未知」，
 *   不再沿用 stop 的专属前缀；AGENT_ALREADY_RUNNING 的运行绑定（existing）
 *   结构化返回给组件展示。
 * - 读方法（routine.list/status、workflow.list、agent.home-census）的失败文案表与
 *   readFailureMessage 已删除（2026-11-14）：读取它们的运行页签从未挂载，没有消费者；
 *   待有真实页面再按那时的需要重写，不保留无人读取的文案表。
 * - USER_AGENT_IMMUTABLE（2026-11-18）：daemon 为本机 owner 建的用户 agent（代表本人，
 *   无 harness）拒绝管理类操作；该码声明在 start/stop 及 rename、provider、secret 等
 *   管理方法上，这些方法的失败都经本文件的映射表，故只在 SHARED 表加一条文案。
 *   文案按本表惯例写出操作结果（操作未执行）；用"不接受"而非"不支持"，因为后者属于
 *   不可用文案词表，check_gui_unavailable_copy 只许该台账收缩。
 * 2026-12-03 A8：三个 harness 命名码合并为两个中性码，名称来自 data.harness。
 * P2 (2026-12-09) 决策记录：
 * - 补齐 START_ONLY_ERROR_TEXT 缺失的 10 个 agent.start 声明码文案；措辞避开
 *   check_gui_unavailable_copy 词表（如「不可用」「不支持」），且 MODEL_CONFIGURATION_INCOMPLETE
 *   不写按钮名（由页面渲染跳转控件）。
 * - 新增 7 张方法声明码映射表（CELL_GET / CELL_UPDATE / RENAME / DESTROY / LIST / ADAPTER /
 *   LIBRARY），均由 SHARED_DECLARED_ERROR_TEXT 展开并叠加方法专属覆盖：
 *   agent.rename 的 AGENT_ERROR 按契约描述覆写为含「结果未知」；
 *   agent.destroy(.preview) 的 MODEL_CONFIGURATION_INCOMPLETE 按契约反映清理未确认/结果未知；
 *   DAEMON_NOT_READY 仅映射在 ADAPTER_DECLARED_ERROR_TEXT 中，不进入 create/stop/start 表。
 * - 新增 methodFailureMessage(map, error) 统一做单表投影（非 AgentRequestError 或
 *   dispatch=unknown 一律 UNKNOWN_OUTCOME_TEXT，其余 declaredErrorText → TRANSPORT_ERROR_TEXT →
 *   通用兜底，保留 SUBMIT_OUTCOME_UNKNOWN 的 operationId 透出）。
 * - 新增 cellUpdateFailureMessage(error) 在查表前仅特判版本冲突（INVALID_ARGUMENT 且
 *   data.expected/current 均为正整数），其余 INVALID_ARGUMENT 一律落表文案、不回显 message。
 *   按 2026-12-09 契约片结论（契约对），职责超长时 daemon 回无 data 的 INVALID_ARGUMENT，
 *   不按 data.field/maxLength 识别；另导出 RESPONSIBILITY_MAX_LENGTH = 500 与
 *   RESPONSIBILITY_TOO_LONG_TEXT 供页面在发布前校验。
 */

import { ClientError, DomainError, MethodRefusedError } from '../../../../client';
import type { DispatchState, RequestDiagnostics } from '../../../../client';
import type { AgentDirectoryRow } from './index';
import { codexVersionText } from './codex-version';
import { piVersionText } from './pi-version';

export interface AgentStartOptions {
  readonly member?: string;
  readonly mode?: 'headless' | 'interactive';
  readonly harness?: string | null;
  readonly provider?: string | null;
  readonly model?: string | null;
  readonly cwd?: string | null;
  readonly approve?: boolean;
}

/** One write attempt that did not end in a contract success result. */
export class AgentRequestError extends Error {
  readonly code: string;
  readonly dispatch: DispatchState;
  readonly domain: boolean;
  readonly data: unknown;
  readonly diagnostics: RequestDiagnostics | null;

  constructor(
    code: string,
    message: string,
    dispatch: DispatchState,
    data: unknown = null,
    domain = true,
    diagnostics: RequestDiagnostics | null = null,
  ) {
    super(message);
    this.name = 'AgentRequestError';
    this.code = code;
    this.dispatch = dispatch;
    this.domain = domain;
    this.data = data;
    this.diagnostics = diagnostics;
  }
}

export function isAgentRequestError(error: unknown): error is AgentRequestError {
  return error instanceof AgentRequestError;
}

/** Normalize any client failure into the feature's one error shape. */
export function toAgentRequestError(error: unknown): AgentRequestError {
  if (error instanceof AgentRequestError) {
    return error;
  }
  if (error instanceof MethodRefusedError) {
    return new AgentRequestError(
      error.code,
      error.message,
      error.dispatch,
      { method: error.method },
      false,
    );
  }
  if (error instanceof ClientError) {
    const data = error instanceof DomainError ? error.data : null;
    const domain = error instanceof DomainError;
    return new AgentRequestError(error.code, error.message, error.dispatch, data, domain, error.diagnostics);
  }
  return new AgentRequestError(
    'AGENT_REQUEST_FAILED',
    error instanceof Error ? error.message : String(error),
    'unknown',
    null,
    false,
  );
}

export interface AgentCreateInput {
  readonly name: string;
  readonly org?: string | null;
  readonly cwd?: string | null;
  readonly provider?: string | null;
  readonly model?: string | null;
  readonly preferredHarness?: string | null;
}

export interface AgentCreateOutcome {
  readonly created: boolean;
  readonly orgMembership?: { readonly state: 'pending' | 'approved' | 'unassigned'; readonly org: string };
  readonly actor: string;
  readonly entity: AgentDirectoryRow;
  readonly providerDefault: {
    readonly captured: boolean;
    readonly provider: string | null;
  };
}

export interface AgentStopOutcome {
  readonly removed: readonly string[];
}

/** One `agent.start` success result; running claims only positive evidence. */
export interface AgentStartOutcome {
  readonly accepted: boolean;
  readonly running: boolean;
  readonly warnings: readonly string[];
}

export interface AgentFailureMessage {
  readonly tone: 'error';
  readonly text: string;
  readonly dispatch: DispatchState;
}

const SHARED_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  INVALID_ARGUMENT: '参数未通过校验。',
  CALLER_NOT_AUTHORIZED: '当前身份无权执行该操作。',
  TARGET_NOT_AUTHORIZED: '目标 Agent 拒绝该操作。',
  AGENT_NOT_FOUND: '未找到该 Agent。',
  AGENT_ERROR: 'Agent 状态异常，操作未完成。',
  DAEMON_ERROR: 'daemon 返回错误，操作未完成。',
  AGENT_EXISTS: '名称已被占用：本机已有同名 Agent。',
  AGENT_ALREADY_RUNNING: '该 Agent 已在运行，请求被拒绝。',
  HARNESS_START_FAILED: 'harness 启动失败，操作未完成。',
  AGENT_DESTROY_SETTLEMENT_UNKNOWN: '销毁结算未确认；结果未知，请核对列表。',
  AGENT_VERSION_CONFLICT: 'Agent 状态代次冲突，操作未完成。',
  INVALID_AGENT_NAME: 'Agent 名称不符合要求，操作未执行。',
  SENDER_UNRESOLVED: '请求方身份未确认，操作未执行。',
  AGENT_HOME_ACCESS_FAILED: 'Agent 工作区访问失败，操作未完成。',
  AGENT_RUNTIME_CONTEXT_STALE: 'Agent 运行环境上下文已过期，操作未完成。',
  AGENT_RUNTIME_LAUNCH_MISMATCH: 'Agent 运行环境与请求不符，操作未完成。',
  AGENT_LAUNCH_IN_PROGRESS: 'Agent 启动正在进行，请稍后核对运行状态。',
  AGENT_MIGRATION_BUSY: 'Agent 迁移进行中，操作未执行。',
  USER_AGENT_IMMUTABLE: '此操作不适用于用户 Agent。',
  PORT_CLOSING: 'daemon 正在关闭，请求未执行。',
  PORT_OVERLOADED: 'daemon 过载，请求未执行。',
  DOMAIN_COMMAND_TIMEOUT: '指令处理超时；结果未知，请核对列表或运行状态。',
  ACTOR_STOPPED_UNDELIVERED: '目标进程已停止，指令未送达，操作未执行。',
  ACTOR_RESTARTED_UNDELIVERED: '目标进程正在重启，指令未送达，操作未执行。',
  ACTOR_QUARANTINED_UNDELIVERED: '目标进程已被隔离，指令未送达，操作未执行。',
};

const CREATE_ONLY_ERROR_TEXT: Readonly<Record<string, string>> = {
};

const STOP_ONLY_ERROR_TEXT: Readonly<Record<string, string>> = {
  LIFECYCLE_MANAGER_UNAVAILABLE: '生命周期管理器不可用，未执行停止。',
  LIFECYCLE_OPERATION_UNSETTLED:
    '停止指令已发出但结果未知；请核对运行状态，不要盲目重复停止。',
  SUBMIT_OUTCOME_UNKNOWN: '停止受理结果未知；请核对运行状态。',
  DAEMON_START_FAILED: '停止流程未正常完成；请核对运行状态后再决定是否重试。',
  LIFECYCLE_OPERATION_TIMEOUT: '停止操作超时未结算；结果未知，请核对运行状态。',
  LIFECYCLE_COMPENSATION_TIMEOUT: '停止补偿流程超时；结果未知，请核对运行状态。',
  LIFECYCLE_DOMAIN_FAILED: '停止流程中的领域步骤失败，停止未完成。',
  ROUTE_LEASE_STALE: '路由租约已过期，停止未完成。',
  ROUTE_IO_FAILED: '路由 I/O 失败，停止未完成。',
  ROUTE_CLOSED_BEFORE_COMPLETION: '路由在停止完成前关闭，停止未正常结束。',
  TRANSFER_CUSTODY_UNAVAILABLE: '托管转移不可用，停止未完成。',
  AGENT_INCARNATION_MISMATCH: 'Agent 代次不匹配，停止未执行。',
  LIFECYCLE_INCARNATION_UNSUPPORTED: '该 Agent 生命周期形态不支持此停止操作。',
  HARNESS_RUNTIME_CLOSING: '目标 harness 正在关闭，停止未执行。',
  HARNESS_LIFECYCLE_IN_PROGRESS: '还没停下：这个 Agent 的上一次启动还没结束，结束后通常会自动停下。请稍后查看，如果还在运行，再停止一次。',
  LIFECYCLE_ATTEMPT_SETTLED: '停止尝试已结算，未发起新的停止。',
  HARNESS_LIFECYCLE_RECEIPT_MISMATCH: 'harness 生命周期回执不匹配，停止未完成。',
  HARNESS_LIFECYCLE_STORE_MISSING: 'harness 生命周期记录缺失，停止未完成。',
  HARNESS_IO_FAILED: 'harness I/O 失败，停止未完成。',
  STALE_HARNESS_IO_COMPLETION: '收到过期的 harness 完成回报，停止未完成。',
  HARNESS_START_TIMEOUT: '补偿性 harness 启动超时，停止未完成。',
  HARNESS_COMPLETION_HANDOFF_FAILED: '停止完成交接失败，请核对运行状态。',
};

export const CREATE_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
  ...CREATE_ONLY_ERROR_TEXT,
};

export const STOP_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
  ...STOP_ONLY_ERROR_TEXT,
};

const START_ONLY_ERROR_TEXT: Readonly<Record<string, string>> = {
  LOCAL_OPERATOR_REQUIRED: '外部连接需由本机操作者确认，请从本机终端发起。',
  MODEL_SESSION_BUSY: '该会话正在使用或保留占用，启动未完成。请确认运行状态，或新建会话。',
  MODEL_RESUME_MISMATCH: '启动未完成，接不回原来的对话：它保存的模型配置与当前配置不一致，或已没有记录。如果换过模型，换回原来的模型再启动就能接回。要开新对话，请先在终端运行 mobe agent stop <名字> 再启动，之后就接不回原来的对话了。',
  MODEL_COMBINATION_UNSUPPORTED: '当前运行程序、运行方式与模型连接的组合不受支持，启动未完成。请调整配置。',
  MODEL_AUTH_UNAVAILABLE: '无法取得所选模型连接的凭据，启动未完成。请检查凭据和授权。',
  HARNESS_BINARY_MISSING: '当前设备未找到所选运行程序，启动未执行。请确认已安装，并检查 daemon 启动时的 PATH。',
  SUBMIT_OUTCOME_UNKNOWN: '启动受理结果未知；请核对运行状态。',
  USE_ADAPTER_COMMAND: '该 agent 需经 adapter 启动，本次请求未执行。',
  HARNESS_CWD_MISSING: '工作目录不存在或不是文件夹。',
  HARNESS_ARGS_INVALID: 'harness 参数未通过校验，启动未执行。',
  HARNESS_CREDENTIAL_MISSING: '运行程序凭据缺失，启动未完成。',
  HARNESS_LAUNCH_UNTRUSTED: '运行程序的项目目录未被信任，启动未完成。',
  AGENT_SECRET_RESOLUTION_FAILED: '启动所需服务秘钥解析失败，启动未完成。',
  AGENT_RUNTIME_LAUNCH_NOT_ACQUIRED: '运行启动托管租约未取得，启动未执行。',
  SHARED_CREDENTIAL_CONFLICT: '共享凭据环境冲突，启动未完成。',
  PROVIDER_UNSAFE_PATH: 'provider 原生目录路径不安全，启动未完成。',
  UNSUPPORTED: '本机不支持该 provider 的原生目录形态，启动未执行。',
  INTERACTIVE_KEY_CONNECTION_UNSUPPORTED: '交互式运行需要本机登录或网关账号，启动未完成。',
  TERMINAL_STILL_FINISHING: '上一个终端仍在退出，启动未完成。请稍后再试。',
  TERMINAL_HOST_UNAVAILABLE: '终端宿主未能承接本次启动，启动未完成。请稍后再试或重启 daemon。',
  TERMINAL_SOCKET_PATH_TOO_LONG: '终端连接路径过长，启动未完成。请缩短 mobe home 的路径。',
  RESUME_AGENT_RESTORE_FAILED: '无法恢复到原 Agent，启动未完成。',
  RESUME_SESSION_NOT_FOUND: '要恢复的会话记录不存在或已失效，启动未完成。可改为新建会话。',
  STRICT_RESUME_FAILED: '进程没有恢复到指定会话，启动未完成。',
  MODEL_CONFIGURATION_INCOMPLETE: '这个 Agent 还没有选模型，启动未完成。',
  MODEL_CONFIGURATION_CONFLICT: '模型配置与当前会话冲突，启动未完成。请在成员页签重新选择模型。',
  MODEL_CONFIGURATION_INVALID: '模型配置无效，启动未完成。请在成员页签重新选择模型。',
};

export const START_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
  ...CREATE_ONLY_ERROR_TEXT,
  ...STOP_ONLY_ERROR_TEXT,
  ...START_ONLY_ERROR_TEXT,
  SERVICE_UNAVAILABLE: '启动未执行：模型网关当前无法接收启动请求。请检查网关状态后重试。',
  TARGET_NOT_FOUND: '启动未执行：模型网关未找到所选模型。请重新选择模型。',
};

const CELL_UPDATE_ONLY_ERROR_TEXT: Readonly<Record<string, string>> = {
  INVALID_ARGUMENT: '参数或 cell 结构未通过校验，修改未执行。',
  USER_AGENT_IMMUTABLE: '用户 Agent 不允许修改核心结构，本次修改未执行。',
  ORG_SOURCE_UNREACHABLE: 'OrgFS 已断开，cell 修改未执行。请恢复连接后重试。',
};

const RENAME_ONLY_ERROR_TEXT: Readonly<Record<string, string>> = {
  AGENT_ERROR: '重命名未正常完成或结果未知；请刷新 Agent 列表核对当前名称。',
};

const DESTROY_ONLY_ERROR_TEXT: Readonly<Record<string, string>> = {
  LOCAL_OPERATOR_REQUIRED: '删除只能在这台电脑上发起，删除未执行。请在本机终端或桌面应用中操作。',
  PREVIEW_UNKNOWN: '未找到该删除预览，删除未执行。请重新打开删除预览。',
  PREVIEW_EXPIRED: '删除预览已过期，删除未执行。请重新生成预览后再确认。',
  PREVIEW_STALE: 'Agent 状态在预览后已变化，删除未执行。请重新生成预览后再确认。',
  OPERATION_IN_PROGRESS: '该删除操作正在进行，结果未知；请核对 Agent 列表，不要重复提交。',
  RATE_LIMITED: '删除请求过于频繁，操作未执行。请稍后再试。',
  SUBMIT_OUTCOME_UNKNOWN: '删除受理结果未知；请核对 Agent 列表。',
  LIFECYCLE_OPERATION_UNSETTLED: '删除指令已发出但结果未知；请核对 Agent 列表，不要盲目重试。',
  MODEL_CONFIGURATION_INCOMPLETE: '删除时的模型绑定清理未确认，删除结果未知；请核对 Agent 列表。',
  MAIN_AGENT_UNDELETABLE: '主 Agent 不能删除，删除未执行。可以停用或重置它。',
  ROUTINE_UNAVAILABLE: '无法读取这个 Agent 的定时任务，删除没有完成。请恢复定时任务服务后重试。',
  TARGET_UNRESOLVED: '找不到这个 Agent（可能已删除），删除未执行。请刷新 Agent 列表。',
};

const RESET_ONLY_ERROR_TEXT: Readonly<Record<string, string>> = {
  PREVIEW_UNKNOWN: '未找到该重置预览，重置未执行。请重新打开重置预览。',
  PREVIEW_EXPIRED: '重置预览已过期，重置未执行。请重新生成预览后再确认。',
  PREVIEW_STALE: 'Agent 状态在预览后已变化，重置没有完成，Agent 可能已经停止运行。请重新生成预览后再确认。',
  OPERATION_IN_PROGRESS: '该重置操作正在进行，结果未知；请核对 Agent 状态，不要重复提交。',
  RATE_LIMITED: '重置请求过于频繁，操作未执行。请稍后再试。',
  SUBMIT_OUTCOME_UNKNOWN: '重置受理结果未知；请核对 Agent 状态。',
  LIFECYCLE_OPERATION_UNSETTLED: '重置时的停止指令已发出但结果未知；请核对 Agent 状态，不要盲目重试。',
  USER_AGENT_IMMUTABLE: '用户 Agent 不能重置，操作未执行。',
  AGENT_HOME_ACCESS_FAILED: 'Agent 的工作区检查未通过，重置未执行，设置没有改动。具体原因见 daemon 日志，处理后再重试。',
  ORG_SOURCE_UNREACHABLE: 'OrgFS 已断开，重置未执行，设置没有改动。请恢复连接后重试。',
  LOCAL_OPERATOR_REQUIRED: '重置只能在这台电脑上发起，重置未执行。请在本机终端或桌面应用中操作。',
};

const ADAPTER_ONLY_ERROR_TEXT: Readonly<Record<string, string>> = {
  DAEMON_NOT_READY: '本机平台接入服务未就绪，操作未执行。请稍后刷新重试。',
  ADAPTER_NOT_FOUND: '未找到该平台接入，操作未完成。请刷新平台接入列表。',
  ADAPTER_CONFIG_CONFLICT: '平台接入配置已变化，操作未完成。请刷新后重试。',
  ROUTE_EXISTS: '路由名称已存在，操作未执行。',
  ROUTE_NOT_FOUND: '未找到该路由，操作未完成。请刷新路由列表。',
  ROUTE_IN_USE: '该路由仍被引用，操作未执行。请刷新路由列表。',
  SUBMIT_OUTCOME_UNKNOWN: '路由操作受理结果未知；请刷新路由列表确认状态。',
};

const LIBRARY_ONLY_ERROR_TEXT: Readonly<Record<string, string>> = {
  DAEMON_UNAVAILABLE: '本机服务当前无法读写资料库状态，读取未完成。请稍后重试。',
  METHOD_NOT_FOUND: '当前 daemon 没有启用该操作，请求未执行。',
};

export const CELL_GET_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
};

export const CELL_UPDATE_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
  ...CELL_UPDATE_ONLY_ERROR_TEXT,
};

export const RENAME_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
  ...RENAME_ONLY_ERROR_TEXT,
};

export const DESTROY_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
  ...DESTROY_ONLY_ERROR_TEXT,
};

export const RESET_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
  ...RESET_ONLY_ERROR_TEXT,
};

export const LIST_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
};

export const ADAPTER_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
  ...ADAPTER_ONLY_ERROR_TEXT,
};

export const LIBRARY_DECLARED_ERROR_TEXT: Readonly<Record<string, string>> = {
  ...SHARED_DECLARED_ERROR_TEXT,
  ...LIBRARY_ONLY_ERROR_TEXT,
};

const TRANSPORT_ERROR_TEXT: Readonly<Record<string, string>> = {
  REQUEST_ABORTED: '请求已取消，未完成。',
  HTTP_UNAUTHORIZED: '当前身份无权执行该操作。',
  HTTP_FORBIDDEN: '当前身份无权执行该操作。',
  CATALOG_DRIFT: '服务目录已变化，请求被拒绝；请刷新后重试。',
};

const UNKNOWN_OUTCOME_TEXT =
  '请求已发出但结果未知；不会自动重试，请核对列表确认实际状态。';

const MAGPIE_PROBLEM_TEXT = new Map<unknown, string>([
  ['not-installed', '还没有安装 Magpie，Agent 需要它才能使用模型。请在「第三方依赖」里安装。'],
  ['not-running', 'Magpie 没有运行。请打开 Magpie 再试；如果已经卸载，请在「第三方依赖」里重新安装。'],
  ['no-models', 'Magpie 里还没有可用的模型，请先添加账号或 Key。'],
  ['unknown', '没能确认 Magpie 的状态。请稍后再试。'],
]);

/** The one sentence for a refusal that names what to fix in Magpie (#2994), whatever was being done. */
export function magpieProblemText(error: AgentRequestError): string | undefined {
  return MAGPIE_PROBLEM_TEXT.get((error.data as { problem?: unknown } | null)?.problem);
}

function declaredErrorText(
  error: AgentRequestError,
  map: Readonly<Record<string, string>>,
  outcomeUnknownLabel: string,
): string | undefined {
  const problem = magpieProblemText(error);
  if (problem) return problem;
  const mapped = map[error.code];
  if (mapped === undefined) {
    return undefined;
  }
  if (error.code === 'INVALID_ARGUMENT' && error.dispatch === 'not-dispatched') {
    return '参数未通过校验，请求未发送。';
  }
  if (error.code === 'SUBMIT_OUTCOME_UNKNOWN') {
    const data = error.data as { operationId?: unknown } | null;
    if (typeof data?.operationId === 'string' && data.operationId !== '') {
      return `${outcomeUnknownLabel}受理结果未知（操作 ${data.operationId}）；请核对运行状态。`;
    }
  }
  return mapped;
}

function outcomeUnknownLabelFor(map: Readonly<Record<string, string>>): string {
  if (map === DESTROY_DECLARED_ERROR_TEXT) {
    return '删除';
  }
  if (map === RESET_DECLARED_ERROR_TEXT) {
    return '重置';
  }
  if (map === ADAPTER_DECLARED_ERROR_TEXT) {
    return '路由操作';
  }
  return '操作';
}

function isPositiveInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value > 0;
}

/** Project one method failure through its declared error map without inventing certainty. */
export function methodFailureMessage(
  map: Readonly<Record<string, string>>,
  error: unknown,
  outcomeUnknownLabel = outcomeUnknownLabelFor(map),
): AgentFailureMessage {
  if (!(error instanceof AgentRequestError)) {
    return { tone: 'error', text: UNKNOWN_OUTCOME_TEXT, dispatch: 'unknown' };
  }
  if (error.dispatch === 'unknown') {
    return { tone: 'error', text: UNKNOWN_OUTCOME_TEXT, dispatch: 'unknown' };
  }
  const specific =
    declaredErrorText(error, map, outcomeUnknownLabel) ??
    TRANSPORT_ERROR_TEXT[error.code];
  if (specific) {
    return { tone: 'error', text: specific, dispatch: error.dispatch };
  }
  return {
    tone: 'error',
    text: `操作未完成（${error.code}）。`,
    dispatch: error.dispatch,
  };
}

export const RESPONSIBILITY_MAX_LENGTH = 500;
export const RESPONSIBILITY_TOO_LONG_TEXT = `职责最多 ${RESPONSIBILITY_MAX_LENGTH} 个字，发布未执行。`;

/** Project `agent.cell.update` failures, surfacing revision conflict before table fallback. */
export function cellUpdateFailureMessage(error: unknown): AgentFailureMessage {
  if (
    error instanceof AgentRequestError &&
    error.dispatch !== 'unknown' &&
    error.code === 'INVALID_ARGUMENT' &&
    error.data &&
    typeof error.data === 'object'
  ) {
    const data = error.data as {
      expected?: unknown;
      current?: unknown;
    };
    if (isPositiveInteger(data.expected) && isPositiveInteger(data.current)) {
      return {
        tone: 'error',
        text: `发布失败：cell 已是 r${data.current}。刷新后草稿还在，请重新确认。`,
        dispatch: error.dispatch,
      };
    }
  }
  return methodFailureMessage(CELL_UPDATE_DECLARED_ERROR_TEXT, error);
}

export function agentFailureMessage(error: unknown): AgentFailureMessage {
  if (!(error instanceof AgentRequestError)) {
    return { tone: 'error', text: UNKNOWN_OUTCOME_TEXT, dispatch: 'unknown' };
  }
  if (error.dispatch === 'unknown') {
    return { tone: 'error', text: UNKNOWN_OUTCOME_TEXT, dispatch: 'unknown' };
  }
  const specific =
    declaredErrorText(error, CREATE_DECLARED_ERROR_TEXT, '停止') ??
    declaredErrorText(error, STOP_DECLARED_ERROR_TEXT, '停止') ??
    TRANSPORT_ERROR_TEXT[error.code];
  if (specific) {
    return { tone: 'error', text: specific, dispatch: error.dispatch };
  }
  return {
    tone: 'error',
    text: `操作未完成（${error.code}）。`,
    dispatch: error.dispatch,
  };
}

/** agent.start 已在运行时的运行绑定（契约 data.existing），供组件展示。 */
export interface AgentRunningBinding {
  readonly actor: string;
  readonly harness: string | null;
  readonly runtime: string | null;
  readonly sessionId: string | null;
  readonly boundAtMs: number | null;
}

export interface AgentStartFailureMessage {
  readonly tone: 'error';
  readonly text: string;
  readonly dispatch: DispatchState;
  readonly runningBinding: AgentRunningBinding | null;
}

function runningBindingOf(data: unknown): AgentRunningBinding | null {
  if (!data || typeof data !== 'object') {
    return null;
  }
  const existing = (data as { existing?: unknown }).existing;
  if (!existing || typeof existing !== 'object') {
    return null;
  }
  const row = existing as Record<string, unknown>;
  const actor = asNonEmptyString(row.actor);
  if (actor === null) {
    return null;
  }
  return {
    actor,
    harness: asNonEmptyString(row.harness),
    runtime: asNonEmptyString(row.runtime),
    sessionId: asNonEmptyString(row.sessionId),
    boundAtMs: typeof row.boundAtMs === 'number' ? row.boundAtMs : null,
  };
}

function asNonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

/** The daemon refused terminal mode (#2772). The code is shared with other refusals; the wording needs no entry in the unavailable-copy ledger, which may not grow. */
export function terminalUnsupportedText(error: AgentRequestError): string | null {
  return error.code === 'MODEL_COMBINATION_UNSUPPORTED' && error.message.startsWith('Windows does not support terminal Agents')
    ? 'Windows 上的 Agent 只能用后台方式运行。请在成员页签把运行方式改成 headless（后台）。' : null;
}

/**
 * agent.start 的失败文案：声明码专属映射 + AGENT_ALREADY_RUNNING 的运行
 * 绑定结构化透出；dispatch=unknown 一律「结果未知」，绝不自动重试。
 * 说明里带有 Codex 版本太旧的提示时，接在文案后面。
 */
export function startFailureMessage(error: unknown): AgentStartFailureMessage {
  const failure = startFailureOf(error);
  const oldCodex = error instanceof AgentRequestError ? codexVersionText(error.message) : null;
  return oldCodex ? { ...failure, text: `${failure.text}${oldCodex}` } : failure;
}

function startFailureOf(error: unknown): AgentStartFailureMessage {
  if (!(error instanceof AgentRequestError)) {
    return { tone: 'error', text: UNKNOWN_OUTCOME_TEXT, dispatch: 'unknown', runningBinding: null };
  }
  if (error.dispatch === 'unknown') {
    return { tone: 'error', text: UNKNOWN_OUTCOME_TEXT, dispatch: 'unknown', runningBinding: null };
  }
  const piVersion = piVersionText(error.message, (error.data as { lastError?: unknown } | null)?.lastError);
  if (piVersion) {
    return { tone: 'error', text: piVersion, dispatch: error.dispatch, runningBinding: null };
  }
  if (error.code === 'HARNESS_START_FAILED') {
    const detail = (error.data as { lastError?: unknown } | null)?.lastError;
    const modelUnavailable = [error.message, detail].some(value => typeof value === 'string' && value.includes('configured Pi model'));
    return { tone: 'error', text: modelUnavailable
      ? '启动失败：未找到所选模型，请修改模型配置后重新启动。'
      : '启动失败：运行程序未就绪，请检查配置后重新启动。', dispatch: error.dispatch, runningBinding: null };
  }
  const specific =
    declaredErrorText(error, START_DECLARED_ERROR_TEXT, '启动') ??
    TRANSPORT_ERROR_TEXT[error.code];
  const harness = asNonEmptyString((error.data as { harness?: unknown } | null)?.harness);
  let text = terminalUnsupportedText(error) ?? specific ?? `启动未完成（${error.code}）。`;
  if (harness && error.code === 'HARNESS_CREDENTIAL_MISSING') {
    text = `${harness} 凭据缺失，启动未完成。`;
  } else if (harness && error.code === 'HARNESS_LAUNCH_UNTRUSTED') {
    text = `${harness} 项目目录未被信任，启动未完成。`;
  }
  return {
    tone: 'error',
    text,
    dispatch: error.dispatch,
    runningBinding:
      error.code === 'AGENT_ALREADY_RUNNING' ? runningBindingOf(error.data) : null,
  };
}
