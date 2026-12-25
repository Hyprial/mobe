/**
 * Layer 3 runtime regression guard for mobile GUI mode.
 *
 * Decision record (2026-12-09, mobile regression guard CI):
 * - Reads MOBILE_WHITELIST and VERIFIED_WRITES directly from
 *   src/mobe/core/edge/api/request_catalog/mobile/admission.py. Since #2429
 *   (2026-12-24) that list is what an old computer sends, not a rule about the
 *   phone: a phone shows what the served catalog has. The full catalog is
 *   covered in `phone-parity/`.
 * - Mounts the real MobileShellRoot and App with a spy MobileShellBridge
 *   advertising only MOBILE_WHITELIST methods, traverses visible mobile pages,
 *   and proves:
 *   1. Every bridge.invoke call emitted in mobile mode is a subset of
 *      MOBILE_WHITELIST.
 *   2. PC-only destinations (Agent management, Connections/Credentials, Org,
 *      First-Run Harness Wizard) are hidden and unreachable. The agent picker and new chat with an agent
 *      read the admitted agent-only `targets` directory (#1487, 2026-12-20);
 *      contacts stay hidden.
 *   3. Negative control: attempting to invoke PC-only daemon methods
 *      (agent.start, agent.create, agent.tui.attach, onboarding.initialize,
 *      auth.login.begin, auth.logout) through the mobile connection fails
 *      closed before dispatch and never reaches bridge.invoke.
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createContractMock, projectContract, withDigest } from '../../contract-mock/index.ts';
import { App } from '../../src/App';
import {
  MobileShellRoot,
  type ManagedBackendConnection,
  type MobilePublicDescriptor,
  type MobileShellBridge,
  type MobileShellState,
} from '../../src/app/backend';

const TEST_DIR = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(TEST_DIR, '..', '..', '..');
const ADMISSION_PATH = resolve(
  REPO_ROOT,
  'src/mobe/core/edge/api/request_catalog/mobile/admission.py',
);

function loadAdmissionWhitelist(): {
  readonly methods: readonly string[];
  readonly verifiedWrites: readonly string[];
} {
  const source = readFileSync(ADMISSION_PATH, 'utf8');
  const parseTuple = (name: string): string[] => {
    const match = source.match(
      new RegExp(`${name}\\s*(?::[^=]+)?=\\s*(?:frozenset\\s*\\(\\s*\\{([\\s\\S]*?)\\}\\s*\\)|\\(([\\s\\S]*?)\\)|\\[([\\s\\S]*?)\\])`),
    );
    if (!match) throw new Error(`${name} not found in admission.py`);
    const body = (match[1] ?? match[2] ?? match[3] ?? '').replace(/#[^\n]*/g, '');
    return [...body.matchAll(/["']([^"']+)["']/g)].map(entry => entry[1]);
  };
  return {
    methods: parseTuple('MOBILE_WHITELIST'),
    verifiedWrites: parseTuple('VERIFIED_WRITES'),
  };
}

afterEach(() => {
  delete (globalThis as { __MOBE_MOBILE_BRIDGE__?: unknown }).__MOBE_MOBILE_BRIDGE__;
});

describe('mobile GUI runtime boundary guard', () => {
  function mountPhone(verified?: readonly string[], unavailable?: string) {
    const { methods, verifiedWrites } = loadAdmissionWhitelist();
    const whitelist = new Set(methods);
    const verifiedSet = new Set(verifiedWrites);
    expect(methods.length).toBeGreaterThan(0);

    const host = 'h.mobileguardtesttarget0001';
    const descriptor: MobilePublicDescriptor = {
      interfaceVersion: 1,
      driver: 'daemon',
      phase: 'ready',
      generation: '1:1',
      catalogDigest: `sha256:${'b'.repeat(64)}`,
      ownerScope: 'u.00000000-0000-4000-8000-000000000001',
      daemonVersion: '0.5.5.5',
      methods: methods.map(name => ({
        name,
        callable: name !== unavailable,
        state: name === unavailable ? 'not-ready' : 'available',
        mutates: verifiedSet.has(name),
      })),
      verifiedWrites: verified ?? verifiedWrites,
    };

    const initialState: MobileShellState = {
      status: 'connected',
      targetHost: host,
      hosts: [{ targetHost: host, label: 'Target PC', port: 7448, active: true, paired: true }],
      descriptor,
    };

    const invokedMethods: string[] = [];
    let capturedConnection: ManagedBackendConnection | null = null;

    const contract = (file: string) => JSON.parse(readFileSync(resolve(REPO_ROOT, 'contract/daemon-request', file), 'utf8'));
    const table = withDigest(projectContract(contract('openapi.json'), contract('http-envelope.schema.json')));
    const mock = createContractMock(table, { scenario: 'success' });
    const invokeSpy = vi.fn(async (_host: string, _generation: string, method: string, params: object) => {
      invokedMethods.push(method);
      const { payload } = mock.handle(method, params);
      if (!payload.ok) throw new Error(String(payload.code));
      return payload.result;
    });

    const bridge: MobileShellBridge = {
      shellState: vi.fn(async () => initialState),
      importIntro: vi.fn(async () => initialState),
      startPairing: vi.fn(async () => initialState),
      pollPairing: vi.fn(async () => initialState),
      connectHost: vi.fn(async () => initialState),
      switchHost: vi.fn(async () => initialState),
      disconnectHost: vi.fn(async () => initialState),
      invoke: invokeSpy as MobileShellBridge['invoke'],
    };

    render(
      <MobileShellRoot
        bridge={bridge}
        pollIntervalMs={60000}
        renderConnected={({ hostKey, connection, capabilities, initialPage, onPageChange }) => {
          capturedConnection = connection;
          return (
            <App
              key={hostKey}
              backend={{ status: 'connected', connection }}
              capabilities={capabilities}
              initialPage={initialPage}
              onPageChange={onPageChange}
            />
          );
        }}
      />,
    );

    return { host, descriptor, whitelist, invokedMethods, invokeSpy, connection: () => capturedConnection! };
  }

  it('emits only MOBILE_WHITELIST methods, hides PC-only flows, and fails closed on PC RPCs', async () => {
    const { whitelist, invokedMethods, invokeSpy, connection } = mountPhone();
    await waitFor(() => {
      expect(connection()).not.toBeNull();
      expect(invokedMethods).toContain('conversations.list');
    });

    const sidebar = screen.getByRole('navigation', { name: '侧栏' });
    const navButtons = Array.from(sidebar.querySelectorAll('button'));
    const navLabels = navButtons.map(btn => btn.textContent?.trim() ?? '');

    expect(within(sidebar).queryByRole('button', { name: '服务' })).toBeNull();
    expect(navLabels.join('|')).not.toMatch(/Agent|凭据|接入|组织|首次设置/);
    expect(screen.queryByRole('heading', { name: /首次设置|创建 Agent/ })).toBeNull();

    const recents = within(sidebar).getByRole('navigation', { name: '最近对话' });
    fireEvent.click((await within(recents).findAllByRole('button', { name: /worker/ }))[0]);
    await waitFor(() => expect(invokedMethods).toContain('conversations.history'));

    for (const button of navButtons) {
      fireEvent.click(button);
      await waitFor(() => {
        expect(document.body.textContent).not.toContain('HARNESS_BINARY_MISSING');
      });
    }

    expect(invokedMethods.length).toBeGreaterThan(0);
    for (const method of invokedMethods) {
      expect(whitelist.has(method)).toBe(true);
    }

    const forbiddenPcMethods = [
      'message.query', 'conversations.create', 'conversations.members.add',
      'conversations.members.remove', 'conversations.title.set',
      'agent.start',
      'agent.create',
      'agent.list',
      'agent.tui.attach',
      'onboarding.initialize',
      'auth.login.begin',
      'auth.logout',
    ];
    const countBeforeNegative = invokeSpy.mock.calls.length;
    for (const pcMethod of forbiddenPcMethods) {
      expect(connection().methodAccess(pcMethod).available).toBe(false);
    }
    await expect(connection().client.agent.list({})).rejects.toThrow(/METHOD_NOT_FOUND|不可用|没有声明/);
    await expect(connection().client.onboarding.status({})).rejects.toThrow(/METHOD_NOT_FOUND|不可用|没有声明/);
    expect(invokeSpy.mock.calls.length).toBe(countBeforeNegative);
  });

  const direct = 'c.defaultconversationaaaaaaa';
  const group = 'g.5nwm5tv7i6fkxiryphjufinzvu';

  async function openRecent(id: string) {
    const row = await waitFor(() => {
      const button = document.querySelector(`[data-conversation-id="${id}"] button`);
      expect(button).not.toBeNull();
      return button!;
    });
    fireEvent.click(row);
    const history = await screen.findByRole('list', { name: '消息' });
    await within(history).findByText(id === group ? 'tag is pushed' : 'hello');
    const own = id === group ? '9d8a1d0a-a425-54aa-aa4e-cf4181c07c44' : 'message-1';
    expect(history.querySelector(`[data-message-id="${own}"]`)).toHaveAttribute('data-author', 'me');
  }

  it.each([
    [direct, 'message.send', { conversationId: 'dc.example-default-conversation', to: ['agent:alice:node:worker'] }],
    [group, 'conversations.post', { conversationId: group }],
  ] as const)('sends once via %s using the advertised catalog', async (id, method, destination) => {
    const { host, descriptor, whitelist, invokeSpy } = mountPhone();
    await openRecent(id);
    const request = (name: string, params: object) => [host, descriptor.generation, name, params];
    expect(invokeSpy.mock.calls).toContainEqual(request('conversations.list', { kinds: ['direct', 'group'] }));
    expect(invokeSpy.mock.calls).toContainEqual(request('conversations.history', { conversationId: id, mode: 'tail' }));
    if (id === group) {
      fireEvent.click(screen.getByRole('button', { name: '打开对象面板' }));
      const members = await screen.findByRole('list', { name: '群聊成员' });
      await within(members).findByText('worker');
      expect(invokeSpy.mock.calls).toContainEqual(request('conversations.get', { conversationId: group }));
      expect(screen.queryByRole('button', { name: /添加成员|管理成员/ })).toBeNull();
    }
    const composer = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(composer, { target: { value: 'hello' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(composer).toHaveValue(''));
    expect(invokeSpy.mock.calls.filter(call => call[2] === method)).toEqual([request(method, {
      ...destination, message: 'hello', summary: 'hello', idempotencyKey: expect.stringMatching(/^[A-Za-z0-9_-]{43}$/),
    })]);
    for (const call of invokeSpy.mock.calls) expect(whitelist.has(call[2])).toBe(true);
  });

  it.each([direct, group])('keeps %s readable when writes are unverified', async id => {
    const { invokedMethods } = mountPhone([]);
    await openRecent(id);
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(invokedMethods).not.toContain('message.send');
    expect(invokedMethods).not.toContain('conversations.post');
  });

  it.each(['message.send', 'message.send.key_lookup'])('keeps the direct composer read-only without %s', async name => {
    mountPhone(undefined, name);
    await openRecent(direct);
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });

  it('keeps existing direct chats writable when group reads are unavailable', async () => {
    const { invokedMethods } = mountPhone(undefined, 'conversations.get');
    await openRecent(direct);
    expect(screen.getByRole('textbox', { name: '发消息' })).toBeEnabled();
    expect(invokedMethods).not.toContain('conversations.get');
    expect(document.querySelector(`[data-conversation-id="${group}"]`)).toBeNull();
  });
});
