/**
 * implG2 (2026-11-02)：创建/停止走生成 client 的行为测试。
 * 数据全部来自 MethodSpec examples 派生的 fixtures；写操作 retry=never，
 * 断言不自动重试、unknown 显示结果未知。
 * implG4 (2026-11-02)：四页签详情落地，管理面板并入页签；运行控制迁移为
 * 详情头部的启动/停止。
 * 2026-11-14：契约网关不定义 update/delete，没有对应控件；被目录拒绝的调用
 * 以 refused 结果或 outcome.refusal 返回，由页面发出通知。
 * Retired input (GUI rework F-d1, 2026-12-08): the Agent 设置 jump callback
 * (onNavigateConnections) left with the connections page; the prop is gone from
 * AgentDetail.
 */
import { createTestAgentsApi as createAgentsApi } from '../../../unified-backend/agents-test-client';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import {
  AgentRequestError,
  createContractAgentGateway,
  createRuntimeActionHandler,
} from '../../../../src/features/agents/impl/api';

import { AgentDetail } from '../../../../src/features/agents/impl/AgentDetail';
import { getAgentExtension } from '../../../../src/features/agents/impl/agent-extensions';
import {
  CREATE_NEW_AGENT,
  EXAMPLE_AGENT_NAME,
  STOP_RUNNING_AGENT,
  STOP_UNSETTLED,
} from '../../../fixtures/agents/agent-mutations';

function domainError(
  code: string,
  message: string,
  dispatch: 'not-dispatched' | 'dispatched' | 'unknown' = 'dispatched',
  data?: unknown,
) {
  return new AgentRequestError(code, message, dispatch, data, true);
}

interface WriteOptions {
  readonly createError?: Error;
  readonly stopResult?: Record<string, unknown>;
  readonly stopError?: Error;
  readonly startResult?: Record<string, unknown>;
  readonly startError?: unknown;
}

function fixtureApiWithWrites(options: WriteOptions = {}) {
  const calls: Array<{ method: string; params: Record<string, unknown> }> = [];
  const api = createAgentsApi({
    async request(method, params) {
      calls.push({ method, params });
      if (method === 'agent.create') {
        if (options.createError) throw options.createError;
        return CREATE_NEW_AGENT.result;
      }
      if (method === 'agent.stop') {
        if (options.stopError) throw options.stopError;
        return options.stopResult ?? STOP_RUNNING_AGENT.result;
      }
      if (method === 'agent.start') {
        if (options.startError) throw options.startError;
        return options.startResult ?? { ok: true, accepted: true, running: true };
      }
      throw new Error(`unexpected method ${method}`);
    },
  });
  return { api, calls };
}

describe('contract mutation gateway (create wired; no update or delete)', () => {
  it('create returns the created view, fires reload, and never invents fields', async () => {
    const { api, calls } = fixtureApiWithWrites();
    let reloads = 0;
    const gateway = createContractAgentGateway({
      api,
      afterCreate: () => {
        reloads += 1;
      },
    });

    const result = await gateway.create({
      displayName: EXAMPLE_AGENT_NAME,
      role: 'worker',
      modelServiceId: '',
      organizationId: 'group-team',
      provider: 'claude',
      model: 'claude-sonnet',
      preferredHarness: 'pi',
    });

    expect(result.kind).toBe('created');
    if (result.kind === 'created') {
      expect(result.agent.id).toBe('worker');
      expect(result.notice).toBeUndefined();
    }
    expect(calls[0]).toEqual({
      method: 'agent.create',
      params: {
        name: EXAMPLE_AGENT_NAME,
        provider: 'claude',
        model: 'claude-sonnet',
        preferredHarness: 'pi',
      },
    });
    expect(calls).toHaveLength(1);
    expect(reloads).toBe(1);
  });

  it('create maps AGENT_EXISTS to a failed result with the contract wording', async () => {
    const { api } = fixtureApiWithWrites({
      createError: domainError('AGENT_EXISTS', 'taken', 'dispatched', {
        agent: EXAMPLE_AGENT_NAME,
      }),
    });
    const gateway = createContractAgentGateway({ api });

    const result = await gateway.create({
      displayName: EXAMPLE_AGENT_NAME,
      role: 'worker',
      modelServiceId: '',
      organizationId: null,
    });

    expect(result.kind).toBe('failed');
    if (result.kind === 'failed') {
      expect(result.message).toContain('已被占用');
    }
  });

  it('create with unknown dispatch reports 结果未知 and never success', async () => {
    const { api } = fixtureApiWithWrites({
      createError: domainError('DAEMON_ERROR', 'lost', 'unknown'),
    });
    const gateway = createContractAgentGateway({ api });

    const result = await gateway.create({
      displayName: EXAMPLE_AGENT_NAME,
      role: 'worker',
      modelServiceId: '',
      organizationId: null,
    });

    expect(result.kind).toBe('unknown');
    if (result.kind === 'unknown') {
      expect(result.message).toContain('结果未知');
      expect(result.message).not.toContain('成功');
    }
  });

  it('defines no update or delete, so no edit or delete control exists for it', async () => {
    const { api } = fixtureApiWithWrites();
    const gateway = createContractAgentGateway({ api });

    expect(gateway.update).toBeUndefined();
    expect(gateway.delete).toBeUndefined();
  });

  it('create refused by the catalog resolves as a machine refusal and reloads nothing', async () => {
    let reloads = 0;
    const gateway = createContractAgentGateway({
      api: createAgentsApi({ request: async () => { throw new Error('must not call any method'); } },
        (method) => (method === 'agent.create'
          ? { available: false, code: 'METHOD_NOT_CALLABLE', reason: '目录声明 agent.create 不可调用。' }
          : { available: true })),
      afterCreate: () => { reloads += 1; },
    });

    const result = await gateway.create({ displayName: 'worker', role: '', modelServiceId: '', organizationId: null });

    expect(result).toEqual({ kind: 'refused', refusal: { code: 'METHOD_NOT_CALLABLE', source: 'agent.create' } });
    expect(reloads).toBe(0);
    expect(JSON.stringify(result)).not.toContain('目录声明');
  });
});

describe('runtime action handler (start dispatch honesty, stop honesty)', () => {
  it('start dispatches agent.start once and reports the accepted outcome', async () => {
    const { api, calls } = fixtureApiWithWrites({
      startResult: { ok: true, accepted: true, running: false },
    });
    let settled = 0;
    const handler = createRuntimeActionHandler(api, () => {
      settled += 1;
    });

    const outcome = await handler('start', EXAMPLE_AGENT_NAME);

    expect(outcome.tone).toBe('status');
    expect(outcome.text).toContain('启动已受理');
    expect(outcome.text).toContain('尚未观察到运行状态');
    expect(outcome.dispatched).toBe(true);
    expect(settled).toBe(1);
    expect(calls).toEqual([
      { method: 'agent.start', params: { name: EXAMPLE_AGENT_NAME } },
    ]);
  });

  it('AGENT_ALREADY_RUNNING keeps the running binding in the outcome', async () => {
    const { api, calls } = fixtureApiWithWrites({
      startError: domainError(
        'AGENT_ALREADY_RUNNING',
        'agent is already being served',
        'dispatched',
        {
          actor: 'agent:acme:node-1:worker',
          existing: {
            actor: 'agent:acme:node-1:worker',
            harness: 'claude',
            runtime: 'headless',
            sessionId: 'sess-1',
            boundAtMs: 1793604000000,
          },
          requestedHarness: 'claude',
          requestedRuntime: 'headless',
        },
      ),
    });
    const handler = createRuntimeActionHandler(api, () => {});

    const outcome = await handler('start', EXAMPLE_AGENT_NAME);

    expect(outcome.tone).toBe('error');
    expect(outcome.text).toContain('已在运行');
    expect(outcome.dispatched).toBe(true);
    expect(outcome.runningBinding).toMatchObject({
      actor: 'agent:acme:node-1:worker',
      harness: 'claude',
      runtime: 'headless',
      sessionId: 'sess-1',
    });
    expect(calls).toHaveLength(1);
  });

  it('unknown start outcome reports 结果未知, refreshes, never retries', async () => {
    const { api, calls } = fixtureApiWithWrites({
      startError: domainError(
        'SUBMIT_OUTCOME_UNKNOWN',
        'lifecycle reservation outcome is unknown: lifecycle-down:example',
        'dispatched',
        { operationId: 'lifecycle-start:example' },
      ),
    });
    let settled = 0;
    const handler = createRuntimeActionHandler(api, () => {
      settled += 1;
    });

    const outcome = await handler('start', EXAMPLE_AGENT_NAME);

    expect(outcome.tone).toBe('error');
    expect(outcome.text).toContain('启动受理结果未知');
    expect(outcome.text).toContain('lifecycle-start:example');
    expect(outcome.dispatched).toBe(true);
    expect(settled).toBe(1);
    expect(calls).toHaveLength(1);
  });

  it('a not-dispatched start refusal does not refresh the directory', async () => {
    const { api, calls } = fixtureApiWithWrites({
      startError: domainError(
        'METHOD_NOT_FOUND',
        'method not served',
        'not-dispatched',
      ),
    });
    let settled = 0;
    const handler = createRuntimeActionHandler(api, () => {
      settled += 1;
    });

    const outcome = await handler('start', EXAMPLE_AGENT_NAME);

    expect(outcome.dispatched).toBe(false);
    expect(settled).toBe(0);
    expect(calls).toHaveLength(1);
  });

  it('stop success reports the removal, empty removal stays a normal status', async () => {
    const removed = fixtureApiWithWrites();
    const idle = fixtureApiWithWrites({
      stopResult: { ok: true, removed: [] },
    });
    const handlerRemoved = createRuntimeActionHandler(removed.api, () => {});
    const handlerIdle = createRuntimeActionHandler(idle.api, () => {});

    const done = await handlerRemoved('stop', EXAMPLE_AGENT_NAME);
    expect(done.tone).toBe('status');
    expect(done.text).toContain('停止已完成');
    expect(done.awaitingObservation).toBe(false);

    const nothing = await handlerIdle('stop', EXAMPLE_AGENT_NAME);
    expect(nothing.tone).toBe('status');
    expect(nothing.text).toContain('没有需要停止');
    expect(nothing.awaitingObservation).toBe(false);
  });

  it.each(['LIFECYCLE_OPERATION_UNSETTLED', 'SUBMIT_OUTCOME_UNKNOWN', 'DOMAIN_COMMAND_TIMEOUT'])('unsettled stop %s waits for observation and refreshes the directory', async code => {
    const { api } = fixtureApiWithWrites({
      stopError: domainError(
        code,
        STOP_UNSETTLED.error?.message ?? 'wait elapsed',
      ),
    });
    let settled = 0;
    const handler = createRuntimeActionHandler(api, () => {
      settled += 1;
    });

    const outcome = await handler('stop', EXAMPLE_AGENT_NAME);

    expect(outcome.tone).toBe('error');
    expect(outcome.text).toContain('结果未知');
    expect(outcome.dispatched).toBe(true);
    expect(outcome.awaitingObservation).toBe(true);
    expect(settled).toBe(1);
  });

  it('a not-dispatched refusal does not claim a refresh', async () => {
    const { api } = fixtureApiWithWrites({
      createError: domainError('INVALID_ARGUMENT', 'bad params', 'not-dispatched'),
    });
    let reloads = 0;
    const gateway = createContractAgentGateway({
      api,
      afterCreate: () => {
        reloads += 1;
      },
    });

    const result = await gateway.create({
      displayName: '',
      role: '',
      modelServiceId: '',
      organizationId: null,
    });
    expect(result.kind).toBe('failed');
    if (result.kind === 'failed') {
      expect(result.message).toContain('未发送');
    }
    expect(reloads).toBe(0);
  });
});

describe('AgentDetail runtime controls (implG4 tabs)', () => {
  function detailAgentView() {
    return {
      id: 'worker',
      displayName: 'worker',
      role: '',
      avatarTone: 'green' as const,
      modelServiceId: null,
      channelServiceId: null,
      organizationId: null,
      modelLabel: '未指定模型',
      capabilities: [],
      organizationLabel: '组织状态未确认',
      ownerLabel: '我',
      host: '本机',
      availability: 'unknown' as const,
      model: { kind: 'unknown' as const, label: '状态未确认', sourceLabel: '状态未确认' },
      channel: { kind: 'unknown' as const, label: '状态未确认', sourceLabel: '状态未确认' },
    };
  }

  it('hides the page-level stop action when no runtime handler is wired', () => {
    renderDetail();
    expect(screen.queryByRole('button', { name: '停止' })).toBeNull();
  });

  function renderDetail() {
    const user = userEvent.setup();
    render(
      <AgentDetail
        agent={detailAgentView()}
        extension={getAgentExtension(undefined, 'worker')}
        organizations={[]}
      />,
    );
    return { user };
  }



});
