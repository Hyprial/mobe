/**
 * P2 model binding (2026-12-09, #546): the daemon's status supplies both revisions for a configure request.
 * The 0.5.6 editor takes a model ID and sends the logical selection only when the user publishes. Prepared and
 * uncertain outcomes stay attached to the original operation ID for explicit status readback. Both logical
 * schema version 2 and older connection bindings can be read.
 */
import { accessRefusal, type MethodAccess } from '../../../../client';
import type { UserProviderModelsResult } from '../../../../client/generated/types';
import { magpieProblemText, methodFailureMessage, terminalUnsupportedText, toAgentRequestError } from './agent-writes';
import { callAgentMethod } from './client';

export type AgentModelHarness = 'claude' | 'codex' | 'pi' | 'jev';
export type AgentModelMode = 'headless' | 'interactive';

export type AgentModelConfiguration = { readonly model: string } & (
  | { readonly harness: 'jev'; readonly mode: 'headless' }
  | { readonly harness: Exclude<AgentModelHarness, 'jev'>; readonly mode: AgentModelMode }
);

export interface AgentModelBinding {
  readonly bindingRef: string;
  readonly bindingRevision: number;
  readonly configuration: AgentModelConfiguration & {
    readonly intentDigest: string;
    readonly schemaVersion?: 2;
    readonly authKind?: 'connection';
  };
}

export interface AgentModelOperation {
  readonly operationId: string;
  readonly phase: 'prepared' | 'finalized' | 'cancelled';
  readonly expectedBindingRevision: number;
  readonly expectedCellRevision: number | null;
  readonly resultBindingRevision: number | null;
}

export interface AgentModelStatus {
  readonly agentId: string;
  readonly member: string;
  readonly binding: AgentModelBinding | null;
  readonly operation: AgentModelOperation | null;
  readonly cell: { readonly revision: number | null; readonly intentMatches: boolean | null };
  readonly cleanupPending: boolean;
}

export interface AgentModelConfigureRequest {
  readonly name: string;
  readonly member: string;
  readonly operationId: string;
  readonly expectedBindingRevision: number;
  readonly expectedCellRevision: number;
  readonly configuration: AgentModelConfiguration;
}

export interface AgentModelListEntry {
  readonly state: 'configured' | 'pending' | 'unbound';
  readonly binding: AgentModelBinding | null;
}

export interface AgentModelStatusRequest {
  readonly name: string;
  readonly member: string;
  readonly operationId?: string;
}

export interface HarnessModelPorts {
  readonly readModelChoices?: (harness: AgentModelHarness, signal: AbortSignal, permission?: 'allow-start') => Promise<UserProviderModelsResult>;
  readonly readMember?: (request: AgentModelStatusRequest) => Promise<AgentModelStatus>;
  readonly configureMember?: (request: AgentModelConfigureRequest) => Promise<AgentModelStatus>;
}

interface ModelBindingMethods {
  readonly status?: (request: AgentModelStatusRequest) => Promise<AgentModelStatus>;
  readonly configure?: (request: AgentModelConfigureRequest) => Promise<AgentModelStatus>;
}

export type AgentModelBindingState =
  | { readonly kind: 'unbound' }
  | { readonly kind: 'configuring'; readonly operationId: string | null }
  | { readonly kind: 'configured'; readonly configuration: AgentModelConfiguration; readonly bindingRevision: number }
  | {
      readonly kind: 'failed';
      readonly code: string;
      readonly text: string;
      readonly gatewayStatus: number | null;
      readonly sameOperation: boolean;
    }
  | { readonly kind: 'conflict'; readonly text: string };

export const MODEL_UNBOUND_TEXT = '还没有选模型';
export const MODEL_CONFIGURING_TEXT = '模型配置中';
export const MODEL_INTENT_CHANGED_TEXT = '成员设置在绑定后已变，请重新选择模型';
export const MODEL_CONFLICT_TEXT = '模型配置已被其他操作改动，未执行。请刷新后重新选择模型。';

const MODEL_CONFIGURE_ERROR_TEXT: Readonly<Record<string, string>> = {
  INVALID_ARGUMENT: '请填写 harness、运行方式和模型 ID。',
  AGENT_NOT_FOUND: '这个 Agent 已不存在，模型设置未执行。',
  TARGET_NOT_FOUND: '这个成员已不存在，模型设置未执行。请刷新成员列表。',
  USER_AGENT_IMMUTABLE: '用户 Agent 不允许修改模型，未执行。',
  ORG_SOURCE_UNREACHABLE: 'OrgFS 已断开，模型设置未执行。请恢复连接后重试。',
  SERVICE_UNAVAILABLE: '本机服务无法处理这次模型设置，未执行。请稍后重试。',
  MODEL_CONFIGURATION_INVALID: '模型设置无效，未执行。请重新选择模型。',
  MODEL_CONFIGURATION_CONFLICT: MODEL_CONFLICT_TEXT,
  MODEL_CONFIGURATION_INCOMPLETE: '模型绑定没有完成，请重试。',
  MODEL_AUTH_UNAVAILABLE: '网关里没有可用的登录，模型设置未执行。请先在设备页登录网关账号。',
  MODEL_COMBINATION_UNSUPPORTED: '所选模型或运行方式与这个 harness 不兼容，未执行。',
  MODEL_OPERATION_CAPACITY_EXCEEDED: '进行中的模型设置过多，未执行。请稍后重试。',
};

const MODEL_STATUS_ERROR_TEXT: Readonly<Record<string, string>> = {
  AGENT_NOT_FOUND: '这个 Agent 已不存在。',
  TARGET_NOT_FOUND: '未找到该成员，请刷新成员列表。',
  USER_AGENT_IMMUTABLE: '此操作不适用于用户 Agent。',
  MODEL_CONFIGURATION_INVALID: '无法读取模型状态：绑定记录无效。',
  MODEL_CONFIGURATION_CONFLICT: '无法读取模型状态：绑定记录已变化。',
  MODEL_CONFIGURATION_INCOMPLETE: '模型状态尚未完整，请刷新后再核对。',
};

export function modelReadFailureText(error: unknown): string {
  const request = toAgentRequestError(error);
  const text = Object.hasOwn(MODEL_STATUS_ERROR_TEXT, request.code) ? MODEL_STATUS_ERROR_TEXT[request.code] : undefined;
  return request.dispatch !== 'unknown' && text ? text : '无法读取模型状态，请刷新后重试。';
}

const OPERATION_ID_BYTES = 16;

/** A fresh idempotency key for one configure attempt: 22 base64url characters. */
export function newModelOperationId(
  randomBytes: (count: number) => Uint8Array = (count) => globalThis.crypto.getRandomValues(new Uint8Array(count)),
): string {
  let binary = '';
  for (const byte of randomBytes(OPERATION_ID_BYTES)) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/** The optional numeric gateway status carried in a model error's data. */
export function gatewayStatusOf(data: unknown): number | null {
  if (data === null || typeof data !== 'object') return null;
  const value = (data as { gatewayStatus?: unknown }).gatewayStatus;
  return typeof value === 'number' && Number.isInteger(value) && value >= 100 && value <= 599 ? value : null;
}

/** The page state of one member's binding from a status snapshot. */
export function modelBindingStateOf(status: AgentModelStatus): AgentModelBindingState {
  if (status.operation?.phase === 'prepared') {
    return { kind: 'configuring', operationId: status.operation.operationId };
  }
  if (status.binding === null) return { kind: 'unbound' };
  if (status.cell.intentMatches === false) return { kind: 'conflict', text: MODEL_INTENT_CHANGED_TEXT };
  return { kind: 'configured', configuration: selectionOf(status.binding.configuration), bindingRevision: status.binding.bindingRevision };
}

/** The page state of an `agent.list` row's model configuration; no entry shows no state. */
export function modelListStateOf(entry: AgentModelListEntry | null | undefined): AgentModelBindingState | null {
  if (!entry) return null;
  if (entry.state === 'pending') return { kind: 'configuring', operationId: null };
  if (entry.state === 'unbound' || entry.binding === null) return { kind: 'unbound' };
  return { kind: 'configured', configuration: selectionOf(entry.binding.configuration), bindingRevision: entry.binding.bindingRevision };
}

/** The page state after a configure or status call failed. */
export function modelBindingFailureOf(error: unknown): AgentModelBindingState {
  const failure = toAgentRequestError(error);
  if (failure.code === 'MODEL_CONFIGURATION_CONFLICT' && failure.dispatch !== 'unknown') {
    return { kind: 'conflict', text: MODEL_CONFLICT_TEXT };
  }
  const message = methodFailureMessage(MODEL_CONFIGURE_ERROR_TEXT, failure, '模型设置');
  const reason = (failure.data as { reason?: unknown } | null)?.reason;
  const requiresReadback = message.dispatch === 'unknown' || failure.code === 'DAEMON_ERROR'
    || (failure.code === 'MODEL_CONFIGURATION_INCOMPLETE'
      && ['cell-outcome-unknown', 'operation-in-progress', 'coordination-unavailable', 'state-unreadable'].includes(String(reason)));
  const validation = requiresReadback ? null : terminalUnsupportedText(failure) ?? magpieProblemText(failure) ?? modelValidationText(failure.code, reason);
  const cleanup = failure.code === 'MODEL_CONFIGURATION_INCOMPLETE' && reason === 'destroy-cleanup-pending';
  return {
    kind: 'failed',
    code: failure.code,
    text: requiresReadback ? '模型设置结果未确认，请刷新核对。'
      : cleanup ? 'Agent 正在清理模型绑定，未执行这次设置。' : validation ?? message.text,
    gatewayStatus: validation === null || reason === 'gateway-refused' ? gatewayStatusOf(failure.data) : null,
    sameOperation: requiresReadback,
  };
}

/** The member row's one-line text for a binding state. */
export function modelBindingStatusText(state: AgentModelBindingState): string {
  switch (state.kind) {
    case 'unbound':
      return MODEL_UNBOUND_TEXT;
    case 'configuring':
      return MODEL_CONFIGURING_TEXT;
    case 'configured':
      return state.configuration.model;
    case 'conflict':
      return state.text;
    case 'failed':
      return state.gatewayStatus === null ? state.text : `${state.text}（网关状态 ${state.gatewayStatus}）`;
  }
}

function modelValidationText(code: string, reason: unknown): string | null {
  if (code === 'TARGET_NOT_FOUND' && reason === 'model-not-found') return '目录里没有这个模型 ID。';
  if (code === 'SERVICE_UNAVAILABLE' && reason === 'gateway-unavailable') return '暂时无法读取模型目录，请稍后重试。';
  if (code === 'SERVICE_UNAVAILABLE' && reason === 'gateway-refused') return '网关拒绝了模型设置。';
  if (code === 'MODEL_CONFIGURATION_INVALID' && reason === 'invalid-selection') return '模型 ID 无效。Jev 请使用实例限定 ID，例如 typesafe/jev-latest。';
  if (code === 'INVALID_ARGUMENT') return MODEL_CONFIGURE_ERROR_TEXT.INVALID_ARGUMENT!;
  return null;
}

export function selectionOf({ harness, mode, model }: AgentModelConfiguration): AgentModelConfiguration {
  return harness === 'jev' ? { harness, mode: 'headless', model } : { harness, mode, model };
}

export function usableModelCellRevision(revision: number | null): revision is number {
  return revision !== null && Number.isInteger(revision) && revision > 0;
}

export function modelConfigureRequest(
  name: string, member: string, operationId: string, status: AgentModelStatus, selection: AgentModelConfiguration,
): AgentModelConfigureRequest | null {
  const model = selection.model.trim();
  if (!model || !usableModelCellRevision(status.cell.revision) || status.operation?.phase === 'prepared' || status.cleanupPending) return null;
  return {
    name, member, operationId, expectedBindingRevision: status.binding?.bindingRevision ?? 0,
    expectedCellRevision: status.cell.revision, configuration: selectionOf({ ...selection, model }),
  };
}

export function modelControlsAvailable(ports: HarnessModelPorts | undefined): boolean {
  return ports?.readMember !== undefined && ports.configureMember !== undefined;
}

export function createModelBindingPorts(methods: ModelBindingMethods = {}, access?: MethodAccess): HarnessModelPorts {
  const { status, configure } = methods;
  return {
    ...(status && accessRefusal(access, 'agent.model.status') === null ? {
      readMember: (request: AgentModelStatusRequest) => callAgentMethod('agent.model.status', status, request, access),
    } : {}),
    ...(configure && accessRefusal(access, 'agent.model.configure') === null ? {
      configureMember: (request: AgentModelConfigureRequest) => callAgentMethod('agent.model.configure', configure, request, access),
    } : {}),
  };
}
