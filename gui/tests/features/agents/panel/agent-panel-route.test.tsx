/**
 * GUI rework P2 layer 5 (2026-12-09; P2-plan §1.7, §1.8, §2.1): the agents route module inside the real shell on the
 * in-browser Contract Mock. The object panel opens in the shell's panel slot from `panels.agent`; 编辑 closes it and
 * opens the edit page; the edit page's 「删除 Agent」 uses the shared dialog and returns to chat after a deletion.
 */
import { useReducer } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { AppShell } from '../../../../src/app/AppShell';
import { createConnectedGuiCapabilities, GuiCapabilitiesProvider, type GuiCapabilities } from '../../../../src/app/capabilities';
import { createRouteRegistry } from '../../../../src/app/routes';
import { agentsModule } from '../../../../src/app/routes/agents';
import { connectContractMock } from '../../../../src/dev/contract-mock/index';
import { appReducer, createEmptyState } from '../../../../src/state/appReducer';
import type { AppAction, AppState } from '../../../../src/state/types';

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

async function mount(path: readonly AppAction[]) {
  const bootstrap = await connectContractMock({ scenario: 'success' });
  render(<Harness capabilities={createConnectedGuiCapabilities(bootstrap.connection)} path={path} />);
}

describe('agents route module in the shell', () => {
  it('opens the object panel from panels.agent and 编辑 closes it for the edit page', async () => {
    await mount([
      { type: 'navigate', page: 'chat' },
      { type: 'shell-panel', subject: { kind: 'agent', agentId: 'worker' } },
    ]);
    const panel = await screen.findByRole('complementary', { name: 'worker' }, { timeout: 5000 });
    await waitFor(() => expect(within(panel).getByRole('button', { name: '编辑' })).toBeTruthy());
    expect(within(panel).getByText('/work/worker')).toBeTruthy();

    await act(async () => { fireEvent.click(within(panel).getByRole('button', { name: '编辑' })); });
    await waitFor(() => expect(latest?.route).toEqual({ page: 'agent-edit', agentId: 'worker' }));
    expect(screen.queryByRole('complementary', { name: 'worker' })).toBeNull();
  });

  it('deletes from the edit page with the shared dialog and returns to chat', async () => {
    await mount([{ type: 'navigate', page: 'agent-edit', agentId: 'worker' }]);
    const page = await screen.findByRole('region', { name: /worker/ }, { timeout: 5000 });
    const remove = await within(page).findByRole('button', { name: '删除 Agent' }, { timeout: 5000 });
    fireEvent.click(remove);

    const dialog = await screen.findByRole('dialog', { name: /^删除 / });
    await waitFor(() => expect(within(dialog).getByText('解除 1 个')).toBeTruthy());
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '删除 Agent' })); });

    await waitFor(() => expect(latest?.route).toEqual({ page: 'chat' }));
  });
});
