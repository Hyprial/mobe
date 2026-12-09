/**
 * Layer 3 runtime regression guard for mobile GUI mode.
 *
 * Decision record (2026-12-09, mobile regression guard CI):
 * - Reads MOBILE_WHITELIST and VERIFIED_WRITES directly from
 *   src/mobe/core/edge/api/request_catalog/mobile/admission.py so runtime
 *   checks stay bound to the daemon single source of truth.
 * - Mounts the real MobileShellRoot and App with a spy MobileShellBridge
 *   advertising only MOBILE_WHITELIST methods, traverses visible mobile pages,
 *   and proves:
 *   1. Every bridge.invoke call emitted in mobile mode is a subset of
 *      MOBILE_WHITELIST.
 *   2. PC-only destinations (Agents/Contacts, Connections/Credentials, Org,
 *      First-Run Harness Wizard) are hidden and unreachable.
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
  it('emits only MOBILE_WHITELIST methods, hides PC-only flows, and fails closed on PC RPCs', async () => {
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
      ownerScope: 'u:mobile-guard-owner',
      daemonVersion: '0.5.5.5',
      methods: methods.map(name => ({
        name,
        callable: true,
        state: 'available',
        mutates: verifiedSet.has(name),
      })),
      verifiedWrites,
    };

    const initialState: MobileShellState = {
      status: 'connected',
      targetHost: host,
      hosts: [{ targetHost: host, label: 'Target PC', port: 7448, active: true, paired: true }],
      descriptor,
    };

    const invokedMethods: string[] = [];
    let capturedConnection: ManagedBackendConnection | null = null;

    const invokeSpy = vi.fn(async (_targetHost: string, _gen: string, method: string) => {
      invokedMethods.push(method);
      if (method === 'conversations.list') {
        return {
          ok: true,
          participant: 'u:mobile-guard-owner',
          conversations: [
            {
              conversationId: 'c.doc-1',
              legacyConversationId: 'conv-1',
              peer: 'a.assistant',
              lastMessageAtMs: 1794412800000,
            },
          ],
          nextCursor: null,
        };
      }
      if (method === 'conversations.history') {
        return {
          ok: true,
          conversationId: 'c.doc-1',
          entries: [],
          nextCursor: null,
        };
      }
      if (method === 'daemon.status') {
        return {
          running: true,
          phase: 'serving',
          version: '0.5.5.5',
        };
      }
      return { ok: true };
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

    await waitFor(() => {
      expect(capturedConnection).not.toBeNull();
      expect(invokedMethods).toContain('conversations.list');
    });

    const sidebar = screen.getByRole('navigation', { name: '侧栏' });
    const navButtons = Array.from(sidebar.querySelectorAll('button'));
    const navLabels = navButtons.map(btn => btn.textContent?.trim() ?? '');

    expect(navLabels.join('|')).not.toMatch(/Agent|凭据|接入|组织|首次设置/);
    expect(screen.queryByRole('heading', { name: /首次设置|创建 Agent/ })).toBeNull();

    const recents = within(sidebar).getByRole('navigation', { name: '最近对话' });
    fireEvent.click(within(recents).getByRole('button', { name: /a\.assistant/ }));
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
      expect(capturedConnection!.methodAccess(pcMethod).available).toBe(false);
    }
    await expect(capturedConnection!.client.agent.list({})).rejects.toThrow(/METHOD_NOT_FOUND|不可用|没有声明/);
    await expect(capturedConnection!.client.onboarding.status({})).rejects.toThrow(/METHOD_NOT_FOUND|不可用|没有声明/);
    expect(invokeSpy.mock.calls.length).toBe(countBeforeNegative);
  });
});
