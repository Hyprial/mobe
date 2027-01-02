import { useReducer } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import { AppShell } from '../../../src/app/AppShell';
import { GuiCapabilitiesProvider } from '../../../src/app/capabilities';
import { createRouteRegistry } from '../../../src/app/routes';
import { feedModule, type FeedPorts } from '../../../src/app/routes/feed';
import { orgModule } from '../../../src/app/routes/org';
import { createOrgLiveSource } from '../../../src/features/org';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../../support/demo-baseline';
import { connectFeedMock } from '../../support/feed/feed-contract-mock';
import { orgBackendFor } from '../../support/org-backend';
import { domainError, notServed, orgList, orgPortDouble } from '../../support/org/shell-harness';

const org = 'group-mobe-dev';
const spaceId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const account = 'user:test@example.invalid';

async function openMemberNotification(options: { readonly networkSelfOwner?: string; readonly networkOrgs?: readonly string[] } = {}) {
  const { connection, calls } = await connectFeedMock({
    scenario: 'success', cases: { 'notifications.list': 'three-kinds', 'notifications.seen': 'see-all' },
  });
  let show!: (rows: unknown) => void;
  let fail!: (error: Error) => void;
  let memberReads = 0;
  const memberRead = new Promise<unknown>((resolve, reject) => { show = resolve; fail = reject; });
  const port = orgPortDouble((method) => {
    switch (method) {
      case 'org.list': return orgList([{ org, spaceId, current: true }]);
      case 'org.network': return {
        orgs: options.networkOrgs ?? [org], unavailableOrgs: [], dataProblems: [], directory: { [org]: [] },
        self: { deviceId: 'dev-self', owner: options.networkSelfOwner ?? account },
      };
      case 'targets': return { targets: [] };
      case 'hosts': return { hosts: [] };
      case 'orgfs.spaces': return {
        spaces: [{ space_id: spaceId, name: org, owner: account, created_at: '2026-12-09T09:30:00Z' }],
      };
      case 'orgfs.members':
        memberReads += 1;
        return memberReads === 1 ? {
          members: [
            { user: account, mode: 'ro', space_id: spaceId, added_by: account, added_at: '2026-12-09T09:30:00Z' },
          ],
        } : memberRead;
      default: return notServed(method);
    }
  });
  const registry = createRouteRegistry([orgModule, {
    ...feedModule,
    createPorts(input) {
      const ports = feedModule.createPorts!(input) as FeedPorts;
      const list: FeedPorts['notifications']['list'] = async params => {
        const response = await ports.notifications.list(params);
        if (response.status !== 'ok') return response;
        const items = response.value.items.map(row => ({ ...row, unseen: true }));
        return { ...response, value: { ...response.value, items } };
      };
      return { ...ports, notifications: { ...ports.notifications, list } };
    },
  }]);
  const capabilities = {
    ...AUTHENTICATED_TEST_CAPABILITIES,
    chatSession: { actor: account, generation: 'generation-1' },
    client: connection.client,
    methodAccess: connection.methodAccess,
    orgSource: createOrgLiveSource(orgBackendFor(port), () => ({ available: true })),
  };
  function Window() {
    const [state, dispatch] = useReducer(appReducer, undefined, () =>
      appReducer(createEmptyState(), { type: 'navigate', page: 'notifications' }));
    return <AppShell state={state} dispatch={dispatch} registry={registry} />;
  }
  render(<GuiCapabilitiesProvider value={capabilities}><Window /></GuiCapabilitiesProvider>);
  const seen = () => calls.filter(call => call.method === 'notifications.seen').map(call => call.params);
  const row = await screen.findByRole('button', { name: /bob joined group-mobe-dev/ });
  await waitFor(() => expect(port.calls.some(call => call.method === 'orgfs.members')).toBe(true));
  expect(seen()).toEqual([]);
  fireEvent.click(row);
  await waitFor(() => expect(port.calls).toContainEqual({ method: 'orgfs.members', params: { spaceId } }));
  expect(screen.queryByText(/test@example\.invalid/)).toBeNull();
  expect(seen()).toEqual([]);
  return { show, fail, seen };
}

it('only acknowledges the original notification after rendering its members tab', async () => {
  const { show, seen } = await openMemberNotification();
  await act(async () => show({ members: [
    { user: account, mode: 'ro', space_id: spaceId, added_by: account, added_at: '2026-12-09T09:30:00Z' },
    { user: 'user:visible-member', mode: 'ro', space_id: spaceId, added_by: account, added_at: '2026-12-09T09:31:00Z' },
  ] }));
  expect(await screen.findByText(/visible-member/)).toBeVisible();
  await waitFor(() => expect(seen()).toEqual([{ eventId: 'notification-0001' }]));
});

it('keeps the notification unread when the requested member list fails', async () => {
  const { fail, seen } = await openMemberNotification();
  await act(async () => fail(domainError('IPC_TIMEOUT', 'orgfs.members')));
  expect(await screen.findByText(/读取成员身份超时/)).toBeVisible();
  expect(seen()).toEqual([]);
});

it('keeps the notification unread when the roster contradicts the signed-in account', async () => {
  const { show, seen } = await openMemberNotification({ networkSelfOwner: 'user:other@example.invalid' });
  await act(async () => show({ members: [
    { user: account, mode: 'ro', space_id: spaceId, added_by: account, added_at: '2026-12-09T09:30:00Z' },
  ] }));
  await waitFor(() => expect(screen.queryByText(/test@example.invalid/)).toBeNull());
  expect(seen()).toEqual([]);
});

it('keeps the notification unread when identity and isMe belong to different roster rows', async () => {
  for (const members of [
    [
      { user: account, mode: 'ro', space_id: spaceId, added_by: account, added_at: '2026-12-09T09:30:00Z' },
      { user: 'user:other@example.invalid', mode: 'ro', space_id: spaceId, added_by: account, added_at: '2026-12-09T09:31:00Z' },
    ],
    [
      { user: 'user:other@example.invalid', mode: 'ro', space_id: spaceId, added_by: account, added_at: '2026-12-09T09:31:00Z' },
      { user: account, mode: 'ro', space_id: spaceId, added_by: account, added_at: '2026-12-09T09:30:00Z' },
    ],
  ]) {
    const { show, seen } = await openMemberNotification({ networkSelfOwner: 'user:other@example.invalid' });
    await act(async () => show({ members }));
    await waitFor(() => expect(screen.queryByText(/test@example.invalid/)).toBeNull());
    expect(seen()).toEqual([]);
    cleanup();
  }
});

it('keeps the notification unread when the network snapshot excludes the target organisation', async () => {
  const { show, seen } = await openMemberNotification({ networkOrgs: [] });
  await act(async () => show({ members: [
    { user: account, mode: 'ro', space_id: spaceId, added_by: account, added_at: '2026-12-09T09:30:00Z' },
  ] }));
  await waitFor(() => expect(screen.queryByText(/test@example.invalid/)).toBeNull());
  expect(seen()).toEqual([]);
});

it('keeps the notification unread when the presented roster belongs to another space', async () => {
  const { show, seen } = await openMemberNotification();
  await act(async () => show({ members: [
    { user: account, mode: 'ro', space_id: 'space-other', added_by: account, added_at: '2026-12-09T09:30:00Z' },
  ] }));
  await waitFor(() => expect(screen.queryByText(/test@example\.invalid/)).toBeNull());
  expect(seen()).toEqual([]);
});
