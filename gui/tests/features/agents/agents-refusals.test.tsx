/*
 * Decision record (unavailable copy to notifications, PR 1f/F1, 2026-11-14):
 * - Agents area under the owner rule: no source -> nothing rendered (nav entry,
 *   tabs, controls); a call the catalog refuses -> the control stays enabled and
 *   the refusal is notified when the user operates it, with no side effect
 *   started and no inline sentence.
 * - Refusals reach the handler as something methodRefusal classifies; the
 *   catalog reason sentence never reaches the page.
 */
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { methodRefusal, type MethodAccess } from '../../../src/client';
import { type AgentsApi } from '../../../src/features/agents';
import { createAgentsApi } from '../../../src/features/agents/impl/api';
import { createAgentAdapterBindingsFromClient } from '../../../src/features/agents/impl/api/agent-adapter-bindings';
import { OverviewTab } from '../../../src/features/agents/impl/detail/OverviewTab';
import { createGeneratedClient } from '../../../src/client/generated';
import { agentsTestClient } from '../../unified-backend/agents-test-client';

describe('overview jumps only to tabs that exist', () => {
  it('suppresses jump controls when OverviewTab is told a tab does not exist', () => {
    render(
      <OverviewTab
        availableTabs={['overview']}
        onJumpTo={vi.fn()}
        notices={[
          {
            key: 'missing-tab',
            tone: 'warning',
            chip: '提示',
            text: '需要查看所属组织',
            jumpTo: 'relations',
          },
        ]}
      />,
    );
    const notices = screen.getByTestId('overview-notices');
    expect(within(notices).getByText('需要查看所属组织')).toBeInTheDocument();
    expect(within(notices).queryByRole('button', { name: /去所属组织/ })).toBeNull();
  });
});

describe('refusals reach the handler in a classifiable form', () => {
  const always: MethodAccess = (method) => ({ available: false, code: 'METHOD_NOT_AVAILABLE', reason: `${method} 的目录原因句` });

  async function failure(run: () => Promise<unknown>): Promise<unknown> {
    return await run().then(() => null, (error: unknown) => error);
  }

  it.each([
    ['list', (api: Required<AgentsApi>) => api.list(), 'agent.list'],
    ['create', (api: Required<AgentsApi>) => api.create({ name: 'w', provider: null, model: null, preferredHarness: null }), 'agent.create'],
    ['start', (api: Required<AgentsApi>) => api.start('w'), 'agent.start'],
    ['stop', (api: Required<AgentsApi>) => api.stop('w'), 'agent.stop'],
    ['rename', (api: Required<AgentsApi>) => api.rename('w', 'x'), 'agent.rename'],
    ['providerStatus', (api: Required<AgentsApi>) => api.providerStatus('w', null), 'agent.secret.list'],
    ['loginNative', (api: Required<AgentsApi>) => api.loginNative('w', 'claude', []), 'agent.provider.login'],
    ['logoutNative', (api: Required<AgentsApi>) => api.logoutNative('w', 'claude'), 'agent.provider.logout'],
  ] as const)('agents api %s', async (_name, call, method) => {
    const { client, calls } = agentsTestClient(async () => ({ ok: true }));
    const error = await failure(() => call(createAgentsApi(client, always)));
    expect(methodRefusal(error)).toEqual({ code: 'METHOD_NOT_AVAILABLE', source: method });
    expect((error as Error).message).toBe(`METHOD_NOT_AVAILABLE: ${method}`);
    expect(calls).toEqual([]);
  });

  it('adapter bindings and route calls', async () => {
    const { client, calls } = agentsTestClient(async () => ({ ok: true }));
    const api = createAgentAdapterBindingsFromClient(client as unknown as ReturnType<typeof createGeneratedClient>, always);
    for (const [run, method] of [
      [() => api.list(), 'adapter.list'],
      [() => api.bind('a', 'b'), 'agent.cell.get'],
      [() => api.unbind('a', 'b'), 'agent.cell.get'],
      [() => api.routes.api!.list('a'), 'adapter.routes.list'],
      [() => api.routes.api!.candidates('a'), 'adapter.routes.candidates'],
      [() => api.routes.api!.add('a', 'r', 'c', false, 'rev'), 'adapter.routes.add'],
      [() => api.routes.api!.remove('a', 'r', false, 'rev'), 'adapter.routes.remove'],
      [() => api.routes.api!.reload(), 'adapter.reload'],
    ] as const) {
      const error = await failure(run);
      expect(methodRefusal(error)).toEqual({ code: 'METHOD_NOT_AVAILABLE', source: method });
      expect((error as Error).message).toBe(`METHOD_NOT_AVAILABLE: ${method}`);
    }
    expect(calls).toEqual([]);
  });

  it('a dispatched failure is not a refusal', async () => {
    const { client } = agentsTestClient(async () => { throw new Error('daemon unreachable'); });
    const error = await failure(() => createAgentsApi(client).stop('w'));
    expect(methodRefusal(error)).toBeNull();
  });
});
