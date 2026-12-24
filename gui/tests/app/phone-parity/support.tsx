/**
 * Mounts the phone and the computer over one method table (#2429, 2026-12-24).
 *
 * - The table, the examples and the answers come from the daemon contract through `contract-mock`. No answer is
 *   written here: `cases` only names published examples.
 * - `mountPhone` renders the real `MobileShellRoot` with a recording bridge, `mountComputer` renders the app over the
 *   in-browser mock. The full phone table is the table that mock advertises, so both sides see the same methods.
 * - `oldComputer` reads the method list a computer without #2429 sends from the daemon's `admission.py`.
 * - A refused answer reaches the phone as a dispatched error, as the native bridge reports it. Any other shape would
 *   count as a lost connection and drop the page under test.
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { expect } from 'vitest';
import { createContractMock, projectContract, withDigest } from '../../../contract-mock/index.ts';
import { App } from '../../../src/App';
import { MobileShellRoot, type MobileShellBridge, type MobileShellState } from '../../../src/app/backend';
import { connectContractMock } from '../../../src/dev/contract-mock';
import type { GuiRoute } from '../../../src/state/routes';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..', '..', '..');
const read = (file: string) => readFileSync(resolve(ROOT, file), 'utf8');
const contract = (file: string) => JSON.parse(read(`contract/daemon-request/${file}`));
const table = withDigest(projectContract(contract('openapi.json'), contract('http-envelope.schema.json')));

export const GROUP = 'g.5nwm5tv7i6fkxiryphjufinzvu';
export const DIRECT = 'c.defaultconversationaaaaaaa';
export const ORG = 'group-12345678-1234-4234-8234-123456789abc';
export const OWNER = 'u.00000000-0000-4000-8000-000000000001';

const CASES: Readonly<Record<string, string>> = {
  'onboarding.status': 'first-run-recorded',
  'org.list': 'multi-org-with-sub-org',
  'orgfs.members': 'mobe-dev-members',
  'org.network': 'sub-org-network',
  'agent.list': 'with-main-agent',
  'user.provider.list': 'accepted',
  'user.provider.catalog': 'directory',
};

export interface MountOptions {
  readonly cases?: Readonly<Record<string, string>>;
  readonly route?: GuiRoute;
  readonly ownerName?: string;
  readonly oldComputer?: boolean;
}

function admitted(name: string): readonly string[] {
  const source = read('src/mobe/core/edge/api/request_catalog/mobile/admission.py');
  const body = source.match(new RegExp(`${name}\\s*(?::[^=]+)?=\\s*(?:frozenset\\s*\\(\\s*\\{|\\(|\\[)([\\s\\S]*?)[)\\]}]`))?.[1];
  if (!body) throw new Error(`${name} not found in admission.py`);
  return [...body.replace(/#[^\n]*/g, '').matchAll(/["']([^"']+)["']/g)].map(entry => entry[1]);
}

export function oldMethods(): readonly string[] {
  return [...admitted('MOBILE_WHITELIST'), ...admitted('MOBILE_STREAM_WHITELIST')];
}

export async function mountPhone({ cases, route, ownerName = 'alice', oldComputer = false }: MountOptions = {}) {
  const selection = { scenario: 'success' as const, cases: { ...CASES, ...cases } };
  const { descriptor } = (await connectContractMock(selection)).connection;
  const old = new Set(oldComputer ? oldMethods() : []);
  const kept = (name: string) => !oldComputer || old.has(name);
  const mock = createContractMock(table, selection);
  const calls: { readonly method: string; readonly params: object }[] = [];
  const host = 'h.phoneparitytarget00000001';
  const state: MobileShellState = {
    status: 'connected',
    targetHost: host,
    hosts: [{ targetHost: host, label: 'Target PC', port: 7448, active: true, paired: true }],
    descriptor: {
      interfaceVersion: 1, driver: 'daemon', phase: 'ready', generation: '1:1', catalogDigest: table.digest,
      ownerScope: OWNER, ownerName, daemonVersion: '0.5.5.5',
      methods: descriptor.methods!.filter(({ name }) => kept(name)),
      verifiedWrites: descriptor.verifiedWrites!.filter(kept),
    },
  };
  const same = async () => state;
  const bridge: MobileShellBridge = {
    shellState: same, importIntro: same, startPairing: same, pollPairing: same, connectHost: same, switchHost: same,
    disconnectHost: same,
    async invoke<TResult>(_host: string, _generation: string, method: string, params: object): Promise<TResult> {
      calls.push({ method, params });
      const { payload } = mock.handle(method, params);
      if (!payload.ok) throw { code: String(payload.code), message: String(payload.message), dispatch: 'dispatched' };
      return payload.result as TResult;
    },
  };
  render(
    <MobileShellRoot
      bridge={bridge}
      pollIntervalMs={60000}
      renderConnected={({ hostKey, connection, capabilities, onPageChange }) => (
        <App key={hostKey} backend={{ status: 'connected', connection }} capabilities={capabilities}
          initialRoute={route} onPageChange={onPageChange} />
      )}
    />,
  );
  await screen.findByRole('navigation', { name: '侧栏' });
  const called = (method: string) => calls.filter(call => call.method === method).map(call => call.params);
  return {
    calls,
    called,
    methods: state.descriptor.methods.map(({ name }) => name),
    async expectCall(method: string, params: object = {}) {
      await waitFor(() => expect(called(method)).toContainEqual(expect.objectContaining(params)));
    },
  };
}

export async function mountComputer({ cases, route }: MountOptions = {}) {
  const { connection } = await connectContractMock({ scenario: 'success', cases: { ...CASES, ...cases } });
  render(<App backend={{ status: 'connected', connection }} initialRoute={route} />);
  await screen.findByRole('navigation', { name: '侧栏' });
  return { methods: connection.descriptor.methods!.map(({ name }) => name) };
}

export const shownPage = () => document.querySelector('.app-frame')?.getAttribute('data-shell-page') ?? null;
export const sidebar = () => within(screen.getByRole('navigation', { name: '侧栏' }));

export async function press(name: string | RegExp, role = 'button') {
  fireEvent.click(await screen.findByRole(role, { name }));
}

export async function openMenu(name: '新建' | '我的账号') {
  fireEvent.click(await sidebar().findByRole('button', { name }));
  return within(await screen.findByRole('menu', { name: name === '新建' ? '新建' : '账号' }));
}

export async function openConversation(id: string) {
  const row = await waitFor(() => {
    const button = document.querySelector(`[data-conversation-id="${id}"] button`);
    expect(button).not.toBeNull();
    return button!;
  });
  fireEvent.click(row);
  return within(await screen.findByRole('list', { name: '消息' }));
}
