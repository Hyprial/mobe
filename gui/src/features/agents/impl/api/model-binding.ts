/**
 * Decision record (GUI rework P2 layer 6, 2026-12-09; P2-plan §3.4 adjusted by v2.12):
 * - Setting a member's model follows the agent-provider-retirement contract direction: read `agent.model.status`,
 *   then call `agent.model.configure` with `expectedBindingRevision`, `expectedCellRevision`, `operationId` and
 *   `configuration {harness, mode, model}`. That contract is not in intg yet (intg still carries the older
 *   `authKind`/`connectionRef` shape), so this file declares the port and state types only and
 *   `createModelBindingPorts` returns `{}`. Every port is absent, the model picker and 「＋ 添加 harness 成员」 are not
 *   rendered, and nothing here calls the daemon.
 * - The types are declared here, not copied from the contract or the generated client; wiring replaces the factory
 *   with projections of the generated types once the contract lands, keeping these shapes.
 * - §3.4's receipt with a `state` field becomes the status snapshot both methods return; the page state comes from
 *   `modelBindingStateOf`: an operation still `prepared` is configuring, no binding is unbound, a binding whose cell
 *   intent no longer matches is a revision conflict, otherwise configured.
 * - A refused configure maps through `modelBindingFailureOf`: `MODEL_CONFIGURATION_CONFLICT` is a revision conflict,
 *   any other code is failed with its text and the optional numeric `gatewayStatus` (100–599) from the error data,
 *   shown after the text. An unknown outcome keeps `sameOperation` so the retry reuses the operationId.
 * - `agent.list` rows' `modelConfiguration.state` (configured / pending / unbound) maps through `modelListStateOf`.
 * - Ports hand back what the daemon says: pending is not success, and ports do not retry or poll. No provider, key or
 *   credential is passed, and `agent.provider.*` / `agent.secret.*` are never used.
 */
import { methodFailureMessage, toAgentRequestError } from './agent-writes';

export type AgentModelHarness = 'claude' | 'codex' | 'pi' | 'jev';
export type AgentModelMode = 'headless' | 'interactive';

export interface AgentModelOption {
  readonly id: string;
  readonly label: string;
  readonly harnesses: readonly AgentModelHarness[];
  readonly modes: readonly AgentModelMode[];
}

export interface AgentModelConfiguration {
  readonly harness: AgentModelHarness;
  readonly mode: AgentModelMode;
  readonly model: string;
}

export interface AgentModelBinding {
  readonly bindingRef: string;
  readonly bindingRevision: number;
  readonly configuration: AgentModelConfiguration & { readonly intentDigest: string };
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

export interface HarnessModelPorts {
  readonly listModels?: (signal?: AbortSignal) => Promise<readonly AgentModelOption[]>;
  readonly readMember?: (request: { readonly name: string; readonly member: string }) => Promise<AgentModelStatus>;
  readonly configureMember?: (request: AgentModelConfigureRequest) => Promise<AgentModelStatus>;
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
  INVALID_ARGUMENT: '模型设置未通过校验，未执行。',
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
  const { harness, mode, model } = status.binding.configuration;
  return { kind: 'configured', configuration: { harness, mode, model }, bindingRevision: status.binding.bindingRevision };
}

/** The page state of an `agent.list` row's model configuration; no entry shows no state. */
export function modelListStateOf(entry: AgentModelListEntry | null | undefined): AgentModelBindingState | null {
  if (!entry) return null;
  if (entry.state === 'pending') return { kind: 'configuring', operationId: null };
  if (entry.state === 'unbound' || entry.binding === null) return { kind: 'unbound' };
  const { harness, mode, model } = entry.binding.configuration;
  return { kind: 'configured', configuration: { harness, mode, model }, bindingRevision: entry.binding.bindingRevision };
}

/** The page state after a configure or status call failed. */
export function modelBindingFailureOf(error: unknown): AgentModelBindingState {
  const failure = toAgentRequestError(error);
  if (failure.code === 'MODEL_CONFIGURATION_CONFLICT' && failure.dispatch !== 'unknown') {
    return { kind: 'conflict', text: MODEL_CONFLICT_TEXT };
  }
  const message = methodFailureMessage(MODEL_CONFIGURE_ERROR_TEXT, failure, '模型设置');
  return {
    kind: 'failed',
    code: failure.code,
    text: message.text,
    gatewayStatus: gatewayStatusOf(failure.data),
    sameOperation: message.dispatch === 'unknown',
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

/** The model picker and 「＋ 添加 harness 成员」 render only when both the catalog and configure ports exist. */
export function modelControlsAvailable(ports: HarnessModelPorts): boolean {
  return ports.listModels !== undefined && ports.configureMember !== undefined;
}

/** Model binding ports for one connection; empty until the binding contract reaches intg. */
export function createModelBindingPorts(): HarnessModelPorts {
  return {};
}
