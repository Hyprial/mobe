/**
 * Mounts the phone and the computer over one method table (#2429, 2026-12-24).
 *
 * - The table and the examples come from the daemon contract through `contract-mock`; `cases` names published examples.
 *   Where no example has the people a row needs, `answers` replaces the result of one method. It is typed by the
 *   generated client and starts from an example where there is one. `undefined` leaves the call to the mock.
 * - `mountPhone` renders the real `MobileShellRoot` with a recording bridge, `mountComputer` renders the app over the
 *   in-browser mock. The full phone table is the table that mock advertises, so both sides see the same methods.
 * - `oldComputer` reads the method list a computer without #2429 sends from the daemon's `admission.py`.
 * - Parameters cross the bridge as JSON, as they do in the native shell, so a key holding `undefined` is not sent.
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
import type {
  AuthOperationGetParams, AuthOperationGetResult, AuthReloginParams, AuthReloginResult,
  ConversationsAdmissionParams, ConversationsAdmissionResult, ConversationsGetResult, ConversationsHistoryParams,
  ConversationsGroupListResult, ConversationsHistoryResult, ConversationsListParams, ConversationsListResult,
  ConversationsMembersLeaveStatusResult, ConversationsPostParams, ConversationsPostResult,
  DaemonProxySetParams,
  DaemonProxySetResult, IdentityUsersListResult, MessageSendParams, MessageSendResult, OrgListResult,
  OnboardingStatusResult, OrgfsMembersParams, OrgfsMembersResult, TargetsParams, TargetsResult,
} from '../../../src/client/generated/types';
import type { GuiRoute } from '../../../src/state/routes';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..', '..', '..');
const read = (file: string) => readFileSync(resolve(ROOT, file), 'utf8');
const contract = (file: string) => JSON.parse(read(`contract/daemon-request/${file}`));
const openapi = contract('openapi.json');
const table = withDigest(projectContract(openapi, contract('http-envelope.schema.json')));

export const GROUP = 'g.5nwm5tv7i6fkxiryphjufinzvu';
export const DIRECT = 'c.defaultconversationaaaaaaa';
export const ORG = 'group-12345678-1234-4234-8234-123456789abc';
export const OWNER = 'u.00000000-0000-4000-8000-000000000001';

export const CONTACT = `user:u.ou_${'b'.repeat(32)}`;
export const CONTACT_CHAT = 'c.privateconversationaaaaaaa';

interface PublishedMethod {
  readonly name: string;
  readonly 'x-mobe-examples': readonly { readonly name: string; readonly params: object; readonly result: object }[];
}

/** A copy of one published example, to change only what a row needs. */
export function example<R, P = object>(method: string, name: string): { readonly params: P; readonly result: R } {
  const found = (openapi['x-mobe-methods'] as readonly PublishedMethod[]).find(row => row.name === method)
    ?.['x-mobe-examples'].find(row => row.name === name);
  if (!found) throw new Error(`${method} has no example ${name}`);
  return structuredClone({ params: found.params as P, result: found.result as R });
}

type Answer<P, R> = (params: P) => R | undefined;
export interface Answers {
  readonly 'auth.operation.get'?: Answer<AuthOperationGetParams, AuthOperationGetResult>;
  readonly 'auth.relogin'?: Answer<AuthReloginParams, AuthReloginResult>;
  readonly 'conversations.admission'?: Answer<ConversationsAdmissionParams, ConversationsAdmissionResult>;
  readonly 'conversations.get'?: Answer<object, ConversationsGetResult>;
  readonly 'conversations.group.list'?: Answer<object, ConversationsGroupListResult>;
  readonly 'conversations.history'?: Answer<ConversationsHistoryParams, ConversationsHistoryResult>;
  readonly 'conversations.list'?: Answer<ConversationsListParams, ConversationsListResult>;
  readonly 'conversations.members.leave.status'?: Answer<object, ConversationsMembersLeaveStatusResult>;
  readonly 'conversations.post'?: Answer<ConversationsPostParams, ConversationsPostResult | Promise<ConversationsPostResult>>;
  readonly 'daemon.proxy.set'?: Answer<DaemonProxySetParams, DaemonProxySetResult>;
  readonly 'identity.users.list'?: Answer<object, IdentityUsersListResult>;
  readonly 'message.send'?: Answer<MessageSendParams, MessageSendResult | Promise<MessageSendResult>>;
  readonly 'onboarding.status'?: Answer<object, OnboardingStatusResult>;
  readonly 'org.list'?: Answer<object, OrgListResult>;
  readonly 'orgfs.members'?: Answer<OrgfsMembersParams, OrgfsMembersResult>;
  readonly targets?: Answer<TargetsParams, TargetsResult>;
}

/** The people directory: display names by account id. */
export function people(names: Readonly<Record<string, string>>): Answers['identity.users.list'] {
  return () => ({ users: Object.entries(names).map(([owner, displayName]) => ({
    createdAtMs: 1, displayName, kind: 'member' as const, nickname: null, owner, realName: null, updatedAtMs: 1, userKey: owner,
  })) });
}

/** One chat with another member of the organisation; `name` is what the target directory calls that person. */
export function contactAnswers(name: string | null): Answers {
  return {
    targets: ({ kind }) => (kind === 'user' ? { targets: [
      { actor: `user:${OWNER}`, targetUri: `user:${OWNER}`, targetKind: 'user', deliverable: true, status: 'local-inbox' },
      { actor: CONTACT, targetUri: CONTACT, targetKind: 'user', deliverable: true, status: 'unknown', displayName: name, orgs: [ORG] },
    ] } : undefined),
    'conversations.list': ({ kinds }) => {
      const { result } = example<ConversationsListResult>('conversations.list', 'with-groups');
      const rows: ConversationsListResult['conversations'] = [...result.conversations, {
        conversationId: CONTACT_CHAT, kind: 'user', lastMessageAtMs: 1790000000000, lastMessageId: 'direct-message-1',
        legacyConversationId: 'dc.private-conversation', messageClass: 'interaction', messages: 1, peer: CONTACT,
      }];
      const asked = (row: (typeof rows)[number]) => !kinds || kinds.includes(row.kind === 'group' ? 'group' : 'direct');
      return { ...result, conversations: rows.filter(asked) };
    },
    'conversations.history': ({ conversationId }) => {
      if (conversationId !== CONTACT_CHAT) return undefined;
      const { result } = example<ConversationsHistoryResult>('conversations.history', 'direct-device-delivery');
      return { ...result, entries: result.entries.map(row => ({ ...row, from: `user:${OWNER}`, to: CONTACT })) };
    },
  };
}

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
  readonly answers?: Answers;
  readonly route?: GuiRoute;
  readonly ownerName?: string;
  readonly oldComputer?: boolean;
  readonly bindingScope?: string;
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

export async function mountPhone({ cases, answers = {}, route, ownerName = 'alice', oldComputer = false, bindingScope }: MountOptions = {}) {
  const selection = { scenario: 'success' as const, cases: { ...CASES, ...cases } };
  const { descriptor } = (await connectContractMock(selection)).connection;
  const old = new Set(oldComputer ? oldMethods() : []);
  const kept = (name: string) => !oldComputer || old.has(name);
  const mock = createContractMock(table, selection);
  const own = answers as Readonly<Record<string, ((params: never) => unknown) | undefined>>;
  const calls: { readonly method: string; readonly params: object }[] = [];
  const host = 'h.phoneparitytarget00000001';
  const state: MobileShellState = {
    status: 'connected',
    bindingScope,
    targetHost: host,
    hosts: [{ targetHost: host, label: 'Target PC', port: 7448, active: true, paired: true }],
    descriptor: {
      interfaceVersion: 1, driver: 'daemon', phase: 'ready', generation: '1:1', catalogDigest: table.digest,
      ownerScope: OWNER, ownerName, daemonVersion: '0.5.5.5',
      methods: descriptor.methods!.filter(({ name }) => kept(name)),
      verifiedWrites: descriptor.verifiedWrites!.filter(kept),
    },
  };
  let snapshot: MobileShellState = state;
  const same = async () => snapshot;
  const bridge: MobileShellBridge = {
    shellState: same, importIntro: same, startPairing: same, pollPairing: same, switchHost: same,
    connectHost: async () => snapshot = { ...state, descriptor: { ...state.descriptor, generation: '2:2' } },
    disconnectHost: same,
    async invoke<TResult>(_host: string, _generation: string, method: string, input: object): Promise<TResult> {
      if (snapshot.status === 'disconnected') throw snapshot.error;
      const params = JSON.parse(JSON.stringify(input)) as object;
      calls.push({ method, params });
      const answer = own[method]?.(params as never);
      if (answer !== undefined) return answer as TResult;
      const { payload } = mock.handle(method, params);
      if (!payload.ok) throw { code: String(payload.code), message: String(payload.message), dispatch: 'dispatched' };
      return payload.result as TResult;
    },
  };
  render(
    <MobileShellRoot
      bridge={bridge}
      pollIntervalMs={60000}
      renderConnected={({ hostKey, connection, capabilities, onPageChange, chatDrafts, initialRoute, onRouteChange }) => (
        <App key={hostKey} backend={{ status: 'connected', connection }} capabilities={capabilities}
          chatDrafts={chatDrafts} initialRoute={initialRoute ?? route} onRouteChange={onRouteChange} onPageChange={onPageChange} />
      )}
    />,
  );
  await screen.findByRole('navigation', { name: '侧栏' });
  const called = (method: string) => calls.filter(call => call.method === method).map(call => call.params);
  return {
    calls,
    called,
    lose() {
      snapshot = {
        status: 'disconnected', targetHost: host, hosts: [{ ...state.hosts[0], active: false }],
        error: { code: 'IPC_TIMEOUT', dispatch: 'not-dispatched', message: 'offline' },
      };
      window.dispatchEvent(new Event('pageshow'));
    },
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
