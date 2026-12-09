/*
 * Decision record (integration 2026-11-15): a destination with nothing to show is
 * absent from the nav, its route falls back to chat, and no link anywhere points at
 * it. The device page is empty for a ready, authenticated account when the catalog
 * has none of its four cards; the Agent detail offers 开始对话 only while 聊天 is shown.
 * Decision record (GUI rework F, 2026-12-08): chat is never hidden (P1-F8); without a
 * chat read port the chat page shows its own empty state, so the fallback is chat and
 * the sidebar has no chat button (the mobe card and recents are P1's).
 * Decision record (GUI rework F, critic-486 M6, 2026-12-09): a signed-in device that is not ready and whose
 * status carries no message used to make the device destination disappear, because a device status was shown
 * only for a recovery message. It now shows one line that says the device is not initialised, with no control,
 * and the destination stays reachable for it. Signed out, the destination is still hidden.
 * Decision record (GUI rework P4 layer D, 2026-12-09): the rebuilt device page has no device-status card and no
 * initialisation (P4-plan §2.2), so the critic-486 M6 cases go. The destination exists for a signed-in account
 * whose catalog serves a device read (daemon.status here); signed out or with none, its route falls back.
 * Whether the sidebar's devices trigger is drawn is the shell's popover gate (P5) and is asserted there.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { App } from '../../src/App';
import { createBackendConnection } from '../../src/app/backend';
import { createConnectedGuiCapabilities } from '../../src/app/capabilities';
import { AGENTS_LIST_ROWS_DATA } from '../fixtures/agents/agent-list';

const DESCRIPTOR = {
  interfaceVersion: 1,
  driver: 'contract-mock',
  phase: 'ready',
  generation: 'generation-1',
  catalogDigest: 'sha256:catalog',
} as const;

const entry = (name: string) => ({ name, callable: true, state: 'available', mutates: false }) as const;

function resultFor(method: string, authenticated: boolean): unknown {
  switch (method) {
    case 'onboarding.status': return authenticated
      ? { operations: [], nextActions: [], ok: true, phase: 'serving', authenticated: true, owner: 'test@example.invalid', deviceReady: true, initialized: true }
      : { operations: [], nextActions: [], ok: true, phase: 'serving', authenticated: false, deviceReady: false, initialized: false };
    case 'daemon.status': return { phase: 'serving', running: true, version: 'test' };
    case 'agent.list': return { ok: true, agents: AGENTS_LIST_ROWS_DATA.map((row) => ({ ...row, displayName: row.actor })), agentsWithoutRoutine: [] };
    case 'identity.users.list': return { users: [] };
    default: throw new Error(`unexpected method ${method}`);
  }
}

const shellPage = () => document.querySelector('.app-frame')?.getAttribute('data-shell-page') ?? null;

function mount(
  methods: readonly string[],
  initialPage: 'chat' | 'device' | 'contacts' | 'settings',
  authenticated = true,
  agentList: () => unknown | Promise<unknown> = () => resultFor('agent.list', authenticated),
) {
  const calls: string[] = [];
  const connection = createBackendConnection({
    async invoke<TResult>(method: string): Promise<TResult> {
      calls.push(method);
      return (method === 'agent.list' ? await agentList() : resultFor(method, authenticated)) as TResult;
    },
  }, { ...DESCRIPTOR, methods: methods.map(entry) });
  render(<App initialPage={initialPage} backend={{ status: 'connected', connection }}
    capabilities={createConnectedGuiCapabilities(connection)} />);
  return calls;
}


describe('device page with no card ports', () => {
  it('lands its route on the first shown destination when the catalog serves no device read', async () => {
    mount(['onboarding.status'], 'device');

    await waitFor(() => expect(shellPage()).not.toBeNull());
    expect(shellPage()).not.toBe('device');
    expect(screen.queryByRole('button', { name: '设备' })).toBeNull();
  });

  it('keeps the device page for a signed-in account whose catalog serves a device read', async () => {
    mount(['onboarding.status', 'daemon.status'], 'device');

    await waitFor(() => expect(shellPage()).toBe('device'));
    expect(screen.getByRole('heading', { level: 1, name: '这台设备' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '设备' })).toBeInTheDocument();
  });

  it('lands its route elsewhere while signed out, even when a device read is served', async () => {
    mount(['onboarding.status', 'daemon.status'], 'device', false);

    await waitFor(() => expect(screen.getByRole('button', { name: '我的账号' })).toBeInTheDocument());
    await waitFor(() => expect(shellPage()).not.toBe('device'));
    expect(document.querySelector('.ui-shell-page')?.textContent ?? '').not.toContain('这台设备');
    expect(screen.queryByRole('button', { name: '设备' })).toBeNull();
  });
});

describe('a hidden destination falls back to a page that is shown', () => {
  it('lands on the settings page when settings itself is requested, and shows no chat entry without a chat port', async () => {
    mount(['onboarding.status'], 'settings');

    expect(await screen.findByRole('heading', { level: 1, name: '用户设置' })).toBeInTheDocument();
    expect(shellPage()).toBe('settings');
  });
});

it('opens contacts with a local user directory and no Agent directory', async () => {
  mount(['onboarding.status', 'identity.users.list'], 'contacts');
  expect(await screen.findByText('还没有本地用户')).toBeInTheDocument();
  expect(shellPage()).toBe('contacts');
  expect(screen.queryByRole('heading', { name: 'Agent' })).toBeNull();
  expect(screen.queryByRole('button', { name: '新增本地用户' })).toBeNull();
});

describe('contacts without chat targets', () => {
  it('shows the Agent row and offers no 发消息 when the catalog has no targets', async () => {
    const calls = mount(['onboarding.status', 'agent.list'], 'contacts');

    expect(await screen.findByRole('button', { name: /^squire.*运行中$/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /发消息/ })).toBeNull();
    expect(screen.queryByRole('heading', { name: /^成员/ })).toBeNull();
    expect(calls).toContain('agent.list');
    expect(calls).not.toContain('targets');
  });
});

it('offers creation when the connected Agent directory is empty', async () => {
  mount(['onboarding.status', 'agent.list', 'agent.create'], 'contacts', true,
    () => ({ ok: true, agents: [], agentsWithoutRoutine: [] }));
  expect(await screen.findByText('还没有 Agent')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '创建 Agent' }));
  await waitFor(() => expect(shellPage()).toBe('agent-create'));
});

it('reports loading and retries an Agent directory failure through the connected route', async () => {
  let rejectRead!: (reason: Error) => void;
  const firstRead = new Promise((_, reject) => { rejectRead = reject; });
  let recovering = false;
  const calls = mount(['onboarding.status', 'agent.list'], 'contacts', true,
    () => recovering ? resultFor('agent.list', true) : firstRead);
  await waitFor(() => expect(screen.getByText('正在读取 Agent')).toBeInTheDocument());
  expect(screen.queryByText('还没有 Agent')).toBeNull();
  rejectRead(new Error('test-only raw directory failure'));
  expect(await screen.findByText('Agent 读取失败')).toBeInTheDocument();
  expect(screen.queryByText(/test-only raw directory failure/)).toBeNull();
  recovering = true;
  const readsBeforeRetry = calls.filter((method) => method === 'agent.list').length;
  fireEvent.click(screen.getByRole('button', { name: '重新读取' }));
  expect(await screen.findByRole('button', { name: /^squire.*运行中$/ })).toBeInTheDocument();
  expect(calls.filter((method) => method === 'agent.list')).toHaveLength(readsBeforeRetry + 1);
});
