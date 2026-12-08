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
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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
    case 'agent.list': return { ok: true, agents: AGENTS_LIST_ROWS_DATA, agentsWithoutRoutine: [] };
    default: throw new Error(`unexpected method ${method}`);
  }
}

function mount(methods: readonly string[], initialPage: 'chat' | 'device' | 'contacts' | 'settings', authenticated = true) {
  const connection = createBackendConnection({
    async invoke<TResult>(method: string): Promise<TResult> {
      return resultFor(method, authenticated) as TResult;
    },
  }, { ...DESCRIPTOR, methods: methods.map(entry) });
  render(<App initialPage={initialPage} backend={{ status: 'connected', connection }}
    capabilities={createConnectedGuiCapabilities(connection)} />);
}

function mountRecovery(message?: string) {
  const connection = createBackendConnection({
    async invoke<TResult>(): Promise<TResult> {
      return { operations: [], nextActions: [], ok: true, phase: 'serving', authenticated: true,
        owner: 'test@example.invalid', deviceReady: true, initialized: false } as TResult;
    },
  }, { ...DESCRIPTOR, methods: [entry('onboarding.status')] });
  const capabilities = createConnectedGuiCapabilities(connection);
  render(<App initialPage="device" backend={{ status: 'connected', connection }}
    capabilities={{ ...capabilities, account: {
      ...capabilities.account,
      getAccountState: async () => ({ account: { status: 'authenticated' as const, owner: 'test@example.invalid' },
        device: { status: 'not-ready' as const, ...(message === undefined ? {} : { message }) } }),
    } }} />);
}

describe('device page with no card ports', () => {
  it('has no sidebar entry and its route lands on the first shown destination', async () => {
    mount(['onboarding.status'], 'device');

    expect(await screen.findByRole('region', { name: '账号登录' })).toBeInTheDocument();
    expect(document.querySelector('[data-page="settings"]')).not.toBeNull();
    expect(document.querySelector('[data-page="device"]')).toBeNull();
    expect(screen.queryByRole('button', { name: '设备' })).toBeNull();
  });

  it('keeps the device destination visible for an authenticated recovery message', async () => {
    mountRecovery('设备已登录，但初始化状态尚未完成。');

    expect(await screen.findByRole('button', { name: '设备' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: '设备状态' })).toHaveTextContent('设备已登录，但初始化状态尚未完成。');
  });

  it('keeps the device destination for a device that is not initialised yet, whose status carries no message', async () => {
    mountRecovery();

    expect(await screen.findByRole('button', { name: '设备' })).toBeInTheDocument();
    expect(document.querySelector('[data-page="device"]')).not.toBeNull();
    expect(screen.getByRole('region', { name: '设备状态' })).toHaveTextContent('设备尚未初始化');
    expect(screen.queryByRole('button', { name: '初始化当前设备' })).toBeNull();
  });
});

describe('a hidden destination falls back to a page that is shown', () => {
  it('lands on the settings page when settings itself is requested, and shows no chat entry without a chat port', async () => {
    mount(['onboarding.status'], 'settings');

    expect(await screen.findByRole('region', { name: '账号登录' })).toBeInTheDocument();
    expect(document.querySelector('[data-page="settings"]')).not.toBeNull();
  });
});

describe('Agent detail without a chat destination', () => {
  it('offers no 开始对话 when 聊天 is hidden', async () => {
    mount(['onboarding.status', 'agent.list'], 'contacts');

    const user = userEvent.setup();
    await user.click(await screen.findByTestId('contact-squire'));
    expect(await screen.findByTestId('agent-detail-panel')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '开始对话' })).toBeNull();
  });
});
