/**
 * GUI rework P2 layer 7 (2026-12-09; P2-plan §1.9, §2.1): the avatar page from the agents route module inside the real
 * shell on the in-browser Contract Mock. The page replaces the placeholder; with the `stale-revision` case selected for
 * `avatar.set` the real ports surface the conflict, the choice stays, and back goes to the page the subject names. A new
 * agent's choice lands in the shell's draft store.
 * - `avatar.list` declares no selectors, so the mock answers any list with `three-subjects`, which holds worker at
 *   revision 1. `avatar.set` selects on `subject`, `look` and `imageId`: only the amber droplet (`set-look`) succeeds for
 *   worker, and any other look answers `MOCK_EXAMPLE_MISSING`. The success test picks that look (2026-12-09).
 * - Availability follows an authenticated principal with connected ports (DEV-UI-05, 2026-12-12).
 */
import { useReducer } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { AppShell } from '../../../src/app/AppShell';
import { createConnectedGuiCapabilities, GuiCapabilitiesProvider, type GuiCapabilities } from '../../../src/app/capabilities';
import { createRouteRegistry } from '../../../src/app/routes';
import { agentsModule } from '../../../src/app/routes/agents';
import { connectContractMock, type Selection } from '../../../src/dev/contract-mock/index';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import type { AppAction, AppState } from '../../../src/state/types';

const registry = createRouteRegistry([agentsModule]);
const WORKER = 'a.workeraaaaaaaaaaaaaaaaaaaa';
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

async function mount(path: readonly AppAction[], selection: Selection = { scenario: 'success' }) {
  const bootstrap = await connectContractMock(selection);
  render(<Harness capabilities={createConnectedGuiCapabilities(bootstrap.connection)} path={path} />);
}

describe('avatar page in the shell', () => {
  it('reads worker at revision 1 and saves the amber droplet through the set-look example', async () => {
    await mount([{ type: 'navigate', page: 'avatar', subject: { kind: 'agent', agentId: WORKER } }]);
    await screen.findByText('当前：mobé · 弯豆 · 蓝', undefined, { timeout: 5000 });
    fireEvent.click(screen.getByRole('button', { name: '偏斜水滴' }));
    fireEvent.click(screen.getByRole('button', { name: '琥珀' }));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '完成' })); });
    await waitFor(() => expect(latest?.notices.map((notice) => notice.text)).toContain('头像已更新'), { timeout: 3000 });
    expect(latest?.route).toEqual({ page: 'agent-edit', agentId: WORKER });
  });

  it('reports the mock stale-revision answer as a conflict, keeps the choice and goes back to the agent settings', async () => {
    await mount(
      [{ type: 'navigate', page: 'avatar', subject: { kind: 'agent', agentId: WORKER } }],
      { scenario: 'success', cases: { 'avatar.set': 'stale-revision' } },
    );
    await screen.findByRole('heading', { name: '头像' }, { timeout: 5000 });
    const done = await screen.findByRole('button', { name: '完成' }, { timeout: 5000 });
    fireEvent.click(screen.getByRole('button', { name: '矮椭圆' }));
    fireEvent.click(screen.getByRole('button', { name: '粉' }));
    await act(async () => { fireEvent.click(done); });
    await waitFor(() => expect(latest?.notices).toContainEqual(expect.objectContaining({ tone: 'warning', text: '头像刚被改过，已刷新' })), { timeout: 3000 });
    expect(latest?.route).toEqual({ page: 'avatar', subject: { kind: 'agent', agentId: WORKER } });
    expect(screen.getByText('当前：mobé · 矮椭圆 · 粉')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '返回 Agent 设置' }));
    await waitFor(() => expect(latest?.route).toEqual({ page: 'agent-edit', agentId: WORKER }));
  });

  it('keeps a new agent choice as a draft and returns to the create page', async () => {
    await mount([{ type: 'navigate', page: 'avatar', subject: { kind: 'agent', agentId: null } }]);
    await screen.findByRole('heading', { name: '头像' }, { timeout: 5000 });
    fireEvent.click(await screen.findByRole('button', { name: '圆角三角' }, { timeout: 5000 }));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '完成' })); });
    await waitFor(() => expect(latest?.route).toEqual({ page: 'agent-create' }));
  });
});

describe('avatar page availability', () => {
  const base = { capabilities: {} as never, authenticated: true, composition: {} as never };
  const ports = { agents: {} as never, avatar: {} };
  const avatar = agentsModule.available?.avatar;

  it('requires an authenticated principal and connected ports regardless of avatar method availability', () => {
    expect(avatar?.({ ...base, ports, canCall: (method) => method === 'avatar.list' || method === 'avatar.set' })).toBe(true);
    expect(avatar?.({ ...base, ports, canCall: (method) => method !== 'avatar.list' })).toBe(true);
    expect(avatar?.({ ...base, ports, canCall: (method) => method !== 'avatar.set' })).toBe(true);
    expect(avatar?.({ ...base, ports, canCall: () => false })).toBe(true);
    expect(avatar?.({ ...base, authenticated: false, ports, canCall: () => true })).toBe(false);
    expect(avatar?.({ ...base, ports: undefined, canCall: () => true })).toBe(false);
  });
});
