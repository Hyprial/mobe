/**
 * DEV-UI-05 behavior tests (2026-12-12): Agent library control when agent.library.list is declined vs served vs absent.
 * Verifies useNotifyUnavailable warning on tab activation, zero declined requests, no synthesized empty state,
 * hidden absent ports, and authoritative rendering when served.
 */
import { useReducer } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { AppShell } from '../../../src/app/AppShell';
import { createConnectedGuiCapabilities, GuiCapabilitiesProvider, type GuiCapabilities } from '../../../src/app/capabilities';
import { createRouteRegistry } from '../../../src/app/routes';
import { agentsModule } from '../../../src/app/routes/agents';
import { HttpTransport, MethodRefusedError, type MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import { connectContractMock } from '../../../src/dev/contract-mock/index';
import type { AgentDirectoryRow } from '../../../src/features/agents/impl/api';
import { AgentPanelView } from '../../../src/features/agents/impl/panel/AgentPanelView';
import { createLibraryPort } from '../../../src/features/agents/impl/panel/library-api';
import {
  useAgentPanelController,
  type AgentPanelControllerInput,
  type AgentPanelPorts,
} from '../../../src/features/agents/impl/panel/use-agent-panel-controller';
import { createAgentPorts } from '../../../src/features/agents/impl/ports/agent-ports';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import type { AppAction, AppState } from '../../../src/state/types';

const registry = createRouteRegistry([agentsModule]);
let latest: AppState | undefined;

function Harness({ capabilities, path }: { readonly capabilities: GuiCapabilities; readonly path: readonly AppAction[] }) {
  const [state, dispatch] = useReducer(appReducer, undefined, () => path.reduce(appReducer, createEmptyState()));
  latest = state;
  return (
    <GuiCapabilitiesProvider value={capabilities}>
      <AppShell state={state} dispatch={dispatch} registry={registry} />
    </GuiCapabilitiesProvider>
  );
}

function Panel(props: AgentPanelControllerInput) {
  const { model, actions, deleteDialog } = useAgentPanelController(props);
  return <AgentPanelView agentId={props.agentId} model={model} actions={actions} deleteDialog={deleteDialog} />;
}

function fakeRow(): AgentDirectoryRow {
  return {
    actor: 'worker',
    agentId: 'a.worker',
    uri: 'agent:acme:node-1:worker',
    displayName: 'Worker',
    owner: 'acme',
    host: 'node-1',
    provider: null,
    model: null,
    harness: 'claude',
    preferredHarness: null,
    capabilities: [],
    runState: { runtime: 'online' },
    cwd: '/work/worker',
    homeMtimeMs: null,
    createdAtMs: null,
    hasLastSessionId: null,
    lastActiveAtMs: null,
  };
}

afterEach(() => vi.restoreAllMocks());

describe('DEV-UI-05 Agent library control', () => {
  it('shows 资料库 tab when agent.library.list is declined, warns via useNotifyUnavailable, sends no request and does not synthesize empty', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success' });
    const invoke = vi.spyOn(HttpTransport.prototype, 'invoke');
    const baseAccess = bootstrap.connection.methodAccess;
    const methodAccess: MethodAccess = (method, params) => (
      method === 'agent.library.list'
        ? { available: false, code: 'METHOD_NOT_FOUND' }
        : baseAccess(method, params)
    );
    const connection = { ...bootstrap.connection, methodAccess };
    render(
      <Harness
        capabilities={createConnectedGuiCapabilities(connection)}
        path={[
          { type: 'navigate', page: 'chat' },
          { type: 'shell-panel', subject: { kind: 'agent', agentId: 'worker' } },
        ]}
      />,
    );

    const panel = await screen.findByRole('complementary', { name: 'worker' }, { timeout: 5000 });
    const tabs = await within(panel).findByRole('tablist', { name: 'Agent 面板' });
    expect(within(tabs).getAllByRole('tab').map((tab) => tab.textContent)).toEqual(['资料库', '设置']);
    expect(within(tabs).getByRole('tab', { name: '设置' }).getAttribute('aria-selected')).toBe('true');

    await act(async () => { fireEvent.click(within(tabs).getByRole('tab', { name: '资料库' })); });
    await waitFor(() => expect(latest?.notices).toContainEqual(expect.objectContaining({
      tone: 'warning',
      text: '资料库暂不可用。',
      source: 'agent.library.list · METHOD_NOT_FOUND',
      autoDismiss: true,
    })));
    expect(within(tabs).getByRole('tab', { name: '设置' }).getAttribute('aria-selected')).toBe('true');
    expect(within(panel).queryByText(/还没有资料|暂无资料/)).toBeNull();
    expect(within(panel).queryByRole('list', { name: '资料库' })).toBeNull();

    await act(async () => {
      fireEvent.keyDown(within(tabs).getByRole('tab', { name: '设置' }), { key: 'ArrowLeft' });
    });
    expect(within(tabs).getByRole('tab', { name: '设置' }).getAttribute('aria-selected')).toBe('true');
    expect(within(panel).queryByText(/还没有资料|暂无资料/)).toBeNull();

    const called = invoke.mock.calls.map(([method]) => String(method));
    expect(called).not.toContain('agent.library.list');
  });

  it('hides the library tab when the client lacks agent.library.list (absent port)', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success' });
    const client = {
      ...bootstrap.connection.client,
      agent: { ...bootstrap.connection.client.agent, library: undefined },
    } as unknown as GeneratedClient;
    expect(createLibraryPort(client, bootstrap.connection.methodAccess)).toBeUndefined();
    const ports = createAgentPorts({ client, methodAccess: bootstrap.connection.methodAccess }).panel;
    expect(ports.library).toBeUndefined();

    const shell = { toast: vi.fn(), notify: vi.fn(), close: vi.fn() };
    render(<Panel agentId="worker" ports={ports} shell={shell} avatar={{ look: null, image: null }} />);
    await screen.findByRole('heading', { name: 'worker' });
    expect(screen.queryByRole('tablist')).toBeNull();
  });

  it('wires authoritative data when agent.library.list is served', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success' });
    const ports = createAgentPorts(bootstrap.connection).panel;
    const shell = { toast: vi.fn(), notify: vi.fn(), close: vi.fn() };
    render(<Panel agentId="worker" ports={ports} shell={shell} avatar={{ look: null, image: null }} />);

    await screen.findByRole('heading', { name: 'worker' });
    fireEvent.click(screen.getByRole('tab', { name: '资料库' }));
    const list = await screen.findByRole('list', { name: '资料库' });
    expect(within(list).getAllByRole('listitem').length).toBeGreaterThan(0);
    expect(shell.notify).not.toHaveBeenCalled();
  });

  it('warns without synthesizing empty on a late pre-dispatch refusal from library port', async () => {
    const library = vi.fn(async () => {
      throw new MethodRefusedError('agent.library.list', 'METHOD_NOT_CALLABLE');
    });
    const ports: AgentPanelPorts = { list: async () => [fakeRow()], library };
    const shell = { toast: vi.fn(), notify: vi.fn(), close: vi.fn() };
    render(<Panel agentId="worker" ports={ports} shell={shell} avatar={{ look: null, image: null }} />);

    const tabs = await screen.findByRole('tablist', { name: 'Agent 面板' });
    await waitFor(() => expect(library).toHaveBeenCalledTimes(1));
    await act(async () => { fireEvent.click(within(tabs).getByRole('tab', { name: '资料库' })); });
    expect(shell.notify).toHaveBeenCalledWith(expect.objectContaining({
      tone: 'warning',
      text: '资料库暂不可用。',
      autoDismiss: true,
    }));
    expect(screen.queryByText(/还没有资料|暂无资料/)).toBeNull();
    expect(screen.queryByRole('list', { name: '资料库' })).toBeNull();
  });
});
