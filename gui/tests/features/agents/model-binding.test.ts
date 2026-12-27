// @vitest-environment node
// GUI rework P2 layer 6 (2026-12-09): model binding port and state mapping (P2-plan §3.4, v2.12).
// Covers the model port and its state mapping, including both published binding shapes.
import { describe, expect, it, vi } from 'vitest';

import { connectContractMock } from '../../../src/dev/contract-mock/index';
import type { MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import {
  AgentRequestError,
  CREATE_DECLARED_ERROR_TEXT,
  methodFailureMessage,
  startFailureMessage,
} from '../../../src/features/agents/impl/api/agent-writes';
import {
  createModelBindingPorts,
  gatewayStatusOf,
  modelBindingFailureOf,
  modelBindingStateOf,
  modelBindingStatusText,
  modelConfigureRequest,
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
  it('stays empty without handlers so no model control renders', () => {
    expect(createModelBindingPorts()).toEqual({});
    expect(modelControlsAvailable(createModelBindingPorts())).toBe(false);
  });

  it('writes and reads the published logical model binding examples', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success', cases: {
      'agent.model.configure': 'logical-selection', 'agent.model.status': 'logical-bound',
    } });
    const { readMember, configureMember } = createAgentPorts(bootstrap.connection).model;
    expect(readMember).toBeDefined();
    expect(configureMember).toBeDefined();
    const target = { name: 'worker', member: 'member-example', operationId: 'configure-example' };
    const selection = { harness: 'pi', mode: 'headless', model: 'group/work' } as const;
    const result = await configureMember!({ ...target, expectedBindingRevision: 0, expectedCellRevision: 1, configuration: selection });
    expect(result).toMatchObject({
      member: target.member, binding: { bindingRevision: 1, configuration: { ...selection, schemaVersion: 2 } },
      operation: { operationId: target.operationId, phase: 'finalized' }, cell: { revision: 2, intentMatches: true },
    });
    const stored = await readMember!(target);
    expect(stored.binding).toEqual(result.binding);
    expect(stored.operation).toEqual(result.operation);
  });

  it('reads an older Pi connection binding from the published bound example', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success', cases: { 'agent.model.status': 'bound' } });
    const { readMember } = createAgentPorts(bootstrap.connection).model;
    expect(readMember).toBeDefined();
    const stored = await readMember!({ name: 'worker', member: 'member-example', operationId: 'configure-example' });
    expect(stored.binding?.configuration).toMatchObject({ authKind: 'connection', harness: 'pi', mode: 'headless', model: 'hy4-flash' });
    expect(modelBindingStateOf(stored)).toMatchObject({ kind: 'configured', configuration: { harness: 'pi', mode: 'headless', model: 'hy4-flash' } });
  });

  it('needs status and configure capabilities with no model catalog', () => {
    const readMember = async () => status();
    const configureMember = async () => status();
    expect(modelControlsAvailable({ readMember })).toBe(false);
    expect(modelControlsAvailable({ configureMember })).toBe(false);
    expect(modelControlsAvailable({ readMember, configureMember })).toBe(true);
  });
});

describe('modelConfigureRequest', () => {
  const pi = { harness: 'pi', mode: 'interactive', model: '  gateway/model  ' } as const;

  it('uses both observed revisions and preserves the ID text apart from surrounding whitespace', () => {
    expect(modelConfigureRequest('a.1', 'worker', 'op', status(), pi)).toEqual({
      name: 'a.1', member: 'worker', operationId: 'op', expectedBindingRevision: 3, expectedCellRevision: 7,
      configuration: { harness: 'pi', mode: 'interactive', model: 'gateway/model' },
    });
  });

  it('uses revision zero for an unbound member and refuses missing revisions or blank IDs', () => {
    expect(modelConfigureRequest('a.1', 'worker', 'op', status({ binding: null }), pi)?.expectedBindingRevision).toBe(0);
    expect(modelConfigureRequest('a.1', 'worker', 'op', status({ cell: { revision: null, intentMatches: null } }), pi)).toBeNull();
    expect(modelConfigureRequest('a.1', 'worker', 'op', status(), { ...pi, model: '  ' })).toBeNull();
  });
});

describe('the Magpie check (#2994)', () => {
  const sentences = [
    ['not-installed', /^还没有安装 Magpie，Agent 需要它才能使用模型。.*「第三方依赖」/],
    ['not-running', /^Magpie 没有运行。.*「第三方依赖」/],
    ['no-models', /^Magpie 里还没有可用的模型，请先添加账号或 Key。$/],
    ['unknown', /^没能确认 Magpie 的状态。/],
  ] as const;

  it.each(sentences)('says the same sentence for %s when saving, starting and creating', (problem, sentence) => {
    const code = problem === 'no-models' ? 'TARGET_NOT_FOUND' : 'SERVICE_UNAVAILABLE';
    const error = new AgentRequestError(code, 'raw daemon message', 'dispatched', { phase: 'validate', reason: 'x', problem });
    const start = startFailureMessage(error).text;
    expect(start).toMatch(sentence);
    expect(modelBindingStatusText(modelBindingFailureOf(error))).toBe(start);
    expect(methodFailureMessage(CREATE_DECLARED_ERROR_TEXT, error).text).toBe(start);
  });

  it('keeps the earlier text for a problem it does not know and never hides an unknown outcome', () => {
    const start = (data: unknown, dispatch: 'dispatched' | 'unknown') =>
      startFailureMessage(new AgentRequestError('SERVICE_UNAVAILABLE', 'raw', dispatch, data)).text;
    expect(start({ problem: 'toString' }, 'dispatched')).toBe(start(null, 'dispatched'));
    expect(start({ problem: 'not-running' }, 'unknown')).toContain('结果未知');
  });

  const ports = (answer: () => Promise<object>, available = true) => {
    const create = vi.fn(async () => { throw new AgentRequestError('INVALID_ARGUMENT', 'sent', 'dispatched'); });
    const modelCatalog = vi.fn(answer);
    const client = { agent: { create }, doctor: { modelCatalog } } as unknown as GeneratedClient;
    const methodAccess: MethodAccess = (method) => method === 'doctor.model-catalog' && !available
      ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true };
    return { create, modelCatalog, send: createAgentPorts({ client, methodAccess }).edit.create! };
  };
  const input = { name: 'Ops', cwd: null };

  it.each(sentences)('sends no create when the check answers %s', async (problem) => {
    const { create, send } = ports(async () => ({ catalog: 'unavailable', members: [], problem }));
    await expect(send({ ...input, checkModels: true })).rejects.toMatchObject({ dispatch: 'not-dispatched', data: { problem } });
    expect(create).not.toHaveBeenCalled();
  });

  it('counts a check that fails as unknown', async () => {
    const { create, send } = ports(async () => { throw new Error('lost'); });
    await expect(send({ ...input, checkModels: true })).rejects.toMatchObject({ data: { problem: 'unknown' } });
    expect(create).not.toHaveBeenCalled();
  });

  it('counts an unavailable catalog without a problem field as unknown', async () => {
    const { create, send } = ports(async () => ({ catalog: 'unavailable', members: [] }));
    await expect(send({ ...input, checkModels: true })).rejects.toMatchObject({ dispatch: 'not-dispatched', data: { problem: 'unknown' } });
    expect(create).not.toHaveBeenCalled();
  });

  it('creates after a clean check, and without a check when no Magpie model was chosen or the check is refused', async () => {
    const clean = ports(async () => ({ catalog: 'available', members: [] }));
    await expect(clean.send({ ...input, checkModels: true })).rejects.toMatchObject({ code: 'INVALID_ARGUMENT' });
    expect(clean.modelCatalog).toHaveBeenCalledTimes(1);
    expect(clean.create).toHaveBeenCalledTimes(1);
    await expect(clean.send(input)).rejects.toMatchObject({ code: 'INVALID_ARGUMENT' });
    expect(clean.modelCatalog).toHaveBeenCalledTimes(1);
    const refused = ports(async () => ({ catalog: 'unavailable', members: [], problem: 'unknown' }), false);
    await expect(refused.send({ ...input, checkModels: true })).rejects.toMatchObject({ code: 'INVALID_ARGUMENT' });
    expect(refused.modelCatalog).not.toHaveBeenCalled();
  });

  it('reads the problem from the published example', async () => {
    const { connection } = await connectContractMock({ scenario: 'success', cases: { 'doctor.model-catalog': 'not-running' } });
    await expect(createAgentPorts(connection).edit.create!({ ...input, checkModels: true }))
      .rejects.toMatchObject({ data: { problem: 'not-running' } });
  });
});

describe('model configuration validation refusals', () => {
  it.each([
    ['TARGET_NOT_FOUND', 'model-not-found', '目录里没有这个模型 ID。'],
    ['SERVICE_UNAVAILABLE', 'gateway-unavailable', '暂时无法读取模型目录，请稍后重试。'],
    ['MODEL_CONFIGURATION_INVALID', 'invalid-selection', '模型 ID 无效。Jev 请使用实例限定 ID，例如 typesafe/jev-latest。'],
    ['SERVICE_UNAVAILABLE', 'gateway-refused', '网关拒绝了模型设置。（网关状态 403）'],
    ['INVALID_ARGUMENT', '', '请填写 harness、运行方式和模型 ID。'],
  ])('distinguishes %s / %s', (code, reason, text) => {
    const error = new AgentRequestError(code, 'raw gateway message', 'dispatched', { phase: 'validate', reason, gatewayStatus: 403 });
    expect(modelBindingStatusText(modelBindingFailureOf(error))).toBe(text);
  });

  it.each([
    ['Windows does not support terminal Agents yet. Use background (headless) mode.', 'Windows 上的 Agent 只能用后台方式运行。请在成员页签把运行方式改成 headless（后台）。'],
    ['MODEL_COMBINATION_UNSUPPORTED: admission/mode', '所选模型或运行方式与这个 harness 不兼容，未执行。'],
  ])('saving terminal mode refused with "%s"', (message, text) => {
    const error = new AgentRequestError('MODEL_COMBINATION_UNSUPPORTED', message, 'dispatched', { phase: 'admission', reason: 'mode' });
    expect(modelBindingFailureOf(error)).toMatchObject({ kind: 'failed', sameOperation: false });
    expect(modelBindingStatusText(modelBindingFailureOf(error))).toBe(text);
  });

  it('requires readback when the daemon cannot observe the cell outcome', () => {
    const error = new AgentRequestError('MODEL_CONFIGURATION_INCOMPLETE', 'unknown', 'dispatched', { phase: 'bind', reason: 'cell-outcome-unknown' });
    expect(modelBindingFailureOf(error)).toMatchObject({ kind: 'failed', sameOperation: true });
  });
});
