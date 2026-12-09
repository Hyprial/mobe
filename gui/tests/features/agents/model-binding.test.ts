// @vitest-environment node
// GUI rework P2 layer 6 (2026-12-09): model binding port and state mapping (P2-plan §3.4, v2.12).
// Ports stay empty until the binding contract reaches intg; these cases pin the pure state mapping
// and that no model control can render from the module's ports.
import { describe, expect, it } from 'vitest';

import { connectContractMock } from '../../../src/dev/contract-mock/index';
import { AgentRequestError } from '../../../src/features/agents/impl/api/agent-writes';
import {
  createModelBindingPorts,
  gatewayStatusOf,
  modelBindingFailureOf,
  modelBindingStateOf,
  modelBindingStatusText,
  modelControlsAvailable,
  modelListStateOf,
  newModelOperationId,
  MODEL_CONFIGURING_TEXT,
  MODEL_CONFLICT_TEXT,
  MODEL_INTENT_CHANGED_TEXT,
  MODEL_UNBOUND_TEXT,
  type AgentModelBinding,
  type AgentModelStatus,
} from '../../../src/features/agents/impl/api/model-binding';
import { createAgentPorts } from '../../../src/features/agents/impl/ports/agent-ports';

const binding: AgentModelBinding = {
  bindingRef: 'b-1',
  bindingRevision: 3,
  configuration: { harness: 'pi', mode: 'headless', model: 'gpt-x', intentDigest: 'sha256:aa' },
};

function status(overrides: Partial<AgentModelStatus> = {}): AgentModelStatus {
  return {
    agentId: 'a.1',
    member: 'worker',
    binding,
    operation: null,
    cell: { revision: 7, intentMatches: true },
    cleanupPending: false,
    ...overrides,
  };
}

describe('modelBindingStateOf', () => {
  it('reads a binding as configured', () => {
    expect(modelBindingStateOf(status())).toEqual({
      kind: 'configured',
      configuration: { harness: 'pi', mode: 'headless', model: 'gpt-x' },
      bindingRevision: 3,
    });
  });

  it('reads no binding as unbound', () => {
    expect(modelBindingStateOf(status({ binding: null }))).toEqual({ kind: 'unbound' });
  });

  it('reads a prepared operation as configuring before the binding', () => {
    const operation = {
      operationId: 'op-1',
      phase: 'prepared' as const,
      expectedBindingRevision: 3,
      expectedCellRevision: 7,
      resultBindingRevision: null,
    };
    expect(modelBindingStateOf(status({ operation }))).toEqual({ kind: 'configuring', operationId: 'op-1' });
    expect(modelBindingStateOf(status({ operation: { ...operation, phase: 'finalized' } })).kind).toBe('configured');
    expect(modelBindingStateOf(status({ binding: null, operation: { ...operation, phase: 'cancelled' } }))).toEqual({
      kind: 'unbound',
    });
  });

  it('reads a binding whose cell intent changed as a conflict', () => {
    expect(modelBindingStateOf(status({ cell: { revision: 8, intentMatches: false } }))).toEqual({
      kind: 'conflict',
      text: MODEL_INTENT_CHANGED_TEXT,
    });
    expect(modelBindingStateOf(status({ cell: { revision: null, intentMatches: null } })).kind).toBe('configured');
  });
});

describe('modelListStateOf', () => {
  it('maps the agent.list model configuration states', () => {
    expect(modelListStateOf(undefined)).toBeNull();
    expect(modelListStateOf(null)).toBeNull();
    expect(modelListStateOf({ state: 'unbound', binding: null })).toEqual({ kind: 'unbound' });
    expect(modelListStateOf({ state: 'pending', binding })).toEqual({ kind: 'configuring', operationId: null });
    expect(modelListStateOf({ state: 'configured', binding })).toEqual({
      kind: 'configured',
      configuration: { harness: 'pi', mode: 'headless', model: 'gpt-x' },
      bindingRevision: 3,
    });
    expect(modelListStateOf({ state: 'configured', binding: null })).toEqual({ kind: 'unbound' });
  });
});

describe('modelBindingFailureOf', () => {
  it('reads MODEL_CONFIGURATION_CONFLICT as a revision conflict', () => {
    const error = new AgentRequestError('MODEL_CONFIGURATION_CONFLICT', 'conflict', 'dispatched');
    expect(modelBindingFailureOf(error)).toEqual({ kind: 'conflict', text: MODEL_CONFLICT_TEXT });
  });

  it('keeps a numeric gateway status from the error data', () => {
    const error = new AgentRequestError('MODEL_CONFIGURATION_INCOMPLETE', 'x', 'dispatched', {
      phase: 'validate',
      reason: 'gateway-refused',
      gatewayStatus: 403,
    });
    const state = modelBindingFailureOf(error);
    expect(state).toEqual({
      kind: 'failed',
      code: 'MODEL_CONFIGURATION_INCOMPLETE',
      text: '模型绑定没有完成，请重试。',
      gatewayStatus: 403,
      sameOperation: false,
    });
    expect(modelBindingStatusText(state)).toBe('模型绑定没有完成，请重试。（网关状态 403）');
  });

  it('shows a failure without a gateway status as its text only', () => {
    const state = modelBindingFailureOf(new AgentRequestError('MODEL_AUTH_UNAVAILABLE', 'x', 'dispatched'));
    expect(state.kind).toBe('failed');
    expect(modelBindingStatusText(state)).toBe('网关里没有可用的登录，模型设置未执行。请先在设备页登录网关账号。');
  });

  it('keeps the same operation after an unknown outcome and never reads it as a conflict', () => {
    const lost = modelBindingFailureOf(new AgentRequestError('TRANSPORT_FAILED', 'x', 'unknown'));
    expect(lost).toMatchObject({ kind: 'failed', sameOperation: true });
    const conflictUnknown = modelBindingFailureOf(
      new AgentRequestError('MODEL_CONFIGURATION_CONFLICT', 'x', 'unknown'),
    );
    expect(conflictUnknown).toMatchObject({ kind: 'failed', sameOperation: true });
    expect(modelBindingFailureOf(new Error('boom'))).toMatchObject({ kind: 'failed', sameOperation: true });
  });

  it('names an undeclared code instead of claiming success', () => {
    const state = modelBindingFailureOf(new AgentRequestError('SOMETHING_NEW', 'x', 'dispatched'));
    expect(modelBindingStatusText(state)).toBe('操作未完成（SOMETHING_NEW）。');
  });
});

describe('gatewayStatusOf', () => {
  it('accepts only an integer HTTP status', () => {
    expect(gatewayStatusOf({ gatewayStatus: 502 })).toBe(502);
    expect(gatewayStatusOf({ gatewayStatus: 100 })).toBe(100);
    expect(gatewayStatusOf({ gatewayStatus: 599 })).toBe(599);
    expect(gatewayStatusOf({ gatewayStatus: 99 })).toBeNull();
    expect(gatewayStatusOf({ gatewayStatus: 600 })).toBeNull();
    expect(gatewayStatusOf({ gatewayStatus: 502.5 })).toBeNull();
    expect(gatewayStatusOf({ gatewayStatus: '502' })).toBeNull();
    expect(gatewayStatusOf(null)).toBeNull();
    expect(gatewayStatusOf('x')).toBeNull();
  });
});

describe('modelBindingStatusText', () => {
  it('names each state', () => {
    expect(modelBindingStatusText({ kind: 'unbound' })).toBe(MODEL_UNBOUND_TEXT);
    expect(modelBindingStatusText({ kind: 'configuring', operationId: null })).toBe(MODEL_CONFIGURING_TEXT);
    expect(modelBindingStatusText(modelBindingStateOf(status()))).toBe('gpt-x');
  });
});

describe('newModelOperationId', () => {
  it('encodes 16 random bytes as 22 base64url characters', () => {
    const id = newModelOperationId(() => new Uint8Array(16).fill(0xfb));
    expect(id).toMatch(/^[A-Za-z0-9_-]{22}$/);
    expect(id).toContain('-');
    expect(id).toContain('_');
    expect(newModelOperationId()).not.toBe(newModelOperationId());
  });
});

describe('model binding ports', () => {
  it('stay empty so no model control renders', async () => {
    expect(createModelBindingPorts()).toEqual({});
    expect(modelControlsAvailable(createModelBindingPorts())).toBe(false);
    const bootstrap = await connectContractMock({ scenario: 'success' });
    expect(createAgentPorts(bootstrap.connection).model).toEqual({});
  });

  it('need both the catalog and configure ports for the controls', () => {
    const listModels = async () => [];
    const configureMember = async () => ({}) as AgentModelStatus;
    expect(modelControlsAvailable({ listModels })).toBe(false);
    expect(modelControlsAvailable({ configureMember })).toBe(false);
    expect(modelControlsAvailable({ listModels, configureMember })).toBe(true);
  });
});
