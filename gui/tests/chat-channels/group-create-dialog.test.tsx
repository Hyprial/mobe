/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Complements `tests/features/chat-entry/new-pages.test.tsx` with `useGroupNewController` + `GroupNewView`
 *   behaviors not covered there: zero create requests on mount, local-agent candidate intersection when
 *   `capabilities.agents` is wired (excluding targets without `agentId` and remote agents), 201-character title
 *   rejection through the rendered form, back navigation, retaining an unsettled create key across remount plus
 *   refreshing the shared directory on retry success, and handling all five backend refusal codes.
 * - `GroupNewView` is a route page framed by `ShellPage` rather than a modal dialog, so modal Tab traps and
 *   Escape-to-close focus restoration no longer apply by design; group creation now navigates directly to the
 *   created conversation rather than leaving it unopened (layer E).
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { DomainError, TransportError } from '../../src/client';
import type { AgentsApi } from '../../src/features/agents';
import { GroupNewView, useGroupNewController } from '../../src/features/chat';
import type { GroupAdminApi, GroupChatReadApi, MessageReadApi } from '../../src/features/chat-channels';
import type { GuiRoute } from '../../src/state/routes';

const OWNER = 'user:alice';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const REVIEWER_ID = 'a.revieweraaaaaaaaaaaaaaaaaa';
const REMOTE_ID = 'a.remoteaaaaaaaaaaaaaaaaaaaa';
const WORKER_URI = 'agent:alice:node:worker';
const REVIEWER_URI = 'agent:alice:node:reviewer';
const LEGACY_URI = 'agent:alice:node:legacy';
const REMOTE_URI = 'agent:bob:node:remote';

function makeAgentRow(uri: string, actor: string, agentId: string | null) {
  return {
    actor,
    agentId,
    uri,
    displayName: actor,
    owner: 'alice',
    host: 'node',
    provider: null,
    model: null,
    harness: null,
    preferredHarness: null,
    capabilities: [],
    runState: { runtime: 'online' as const },
    cwd: null,
    homeMtimeMs: null,
    createdAtMs: null,
    hasLastSessionId: null,
    lastActiveAtMs: null,
  };
}

function makePageCapabilities(overrides: {
  createGroup?: GroupAdminApi['createGroup'];
  conversations?: MessageReadApi['conversations'];
  groupHistory?: GroupChatReadApi['history'];
  existingGroups?: Array<{ conversationId: string; title: string; memberCount: number; lastMessageAtMs: number }>;
} = {}): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(),
    agents: {
      list: async () => [
        makeAgentRow(WORKER_URI, 'worker', WORKER_ID),
        makeAgentRow(REVIEWER_URI, 'reviewer', REVIEWER_ID),
        makeAgentRow(LEGACY_URI, 'legacy', null),
      ],
    } as AgentsApi,
    chatTargets: async () => [
      { targetKind: 'agent', targetUri: WORKER_URI, actor: WORKER_URI, deliverable: true, agentId: WORKER_ID, displayName: 'worker' },
      { targetKind: 'agent', targetUri: REVIEWER_URI, actor: REVIEWER_URI, deliverable: true, agentId: REVIEWER_ID, displayName: 'reviewer' },
      { targetKind: 'agent', targetUri: LEGACY_URI, actor: LEGACY_URI, deliverable: true, agentId: null, displayName: 'legacy' },
      { targetKind: 'agent', targetUri: REMOTE_URI, actor: REMOTE_URI, deliverable: true, agentId: REMOTE_ID, displayName: 'remote' },
    ],
    messageRead: {
      query: async () => [],
      conversations: overrides.conversations ?? (async () => ({
        entries: [{ documentId: 'c.1', conversationId: 'conv-1', peer: WORKER_URI, lastMessageAtMs: 100 }],
        groups: overrides.existingGroups ?? [],
        nextCursor: null,
        recordAvailable: true,
      })),
      history: async () => ({ entries: [], nextCursor: null }),
      lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    },
    groupChatRead: {
      history: overrides.groupHistory ?? (async () => ({ entries: [], nextCursor: null })),
    },
    groupAdmin: {
      createGroup: overrides.createGroup ?? (async ({ title, members }) => ({
        conversationId: 'g.newgroupaaaaaaaaaaaaaaaaaa',
        title,
        createdBy: OWNER,
        createdAtMs: 9000,
        members: [
          { memberId: OWNER, kind: 'user', displayName: 'alice', manager: true, joinedAtMs: 9000, addedBy: OWNER },
          ...members.map((id, index) => ({
            memberId: id,
            kind: 'agent' as const,
            displayName: id === WORKER_ID ? 'worker' : 'reviewer',
            manager: false,
            joinedAtMs: 9001 + index,
            addedBy: OWNER,
          })),
        ],
      })),
      getGroup: async (conversationId) => ({
        conversationId,
        title: 'release',
        createdBy: OWNER,
        createdAtMs: 9000,
        members: [],
        self: OWNER,
        canManageMembers: true,
      }),
      addMember: async ({ conversationId }) => ({ conversationId, entryId: null, members: [] }),
      removeMember: async ({ conversationId }) => ({ conversationId, entryId: null, members: [] }),
    },
    chatSession: { actor: OWNER, generation: 'g-1' },
  };
}

function GroupNewHarness({
  capabilities,
  navigate = vi.fn(),
  toast = vi.fn(),
  backToChat,
}: {
  readonly capabilities: GuiCapabilities;
  readonly navigate?: (route: GuiRoute) => void;
  readonly toast?: Parameters<typeof useGroupNewController>[0]['notify'];
  readonly backToChat?: () => void;
}) {
  const view = useGroupNewController({ capabilities, navigate, notify: toast, backToChat });
  return <GroupNewView {...view} />;
}

describe('GroupNewView and useGroupNewController extended group creation', () => {
  it('opens with zero create requests, intersects candidates with local agents, rejects >200-char titles, and supports back navigation', async () => {
    const user = userEvent.setup();
    const createSpy = vi.fn<GroupAdminApi['createGroup']>();
    const toast = vi.fn();
    const backToChat = vi.fn();

    render(
      <GroupNewHarness
        capabilities={makePageCapabilities({ createGroup: createSpy })}
        toast={toast}
        backToChat={backToChat}
      />,
    );

    const workerSwitch = await screen.findByRole('switch', { name: 'worker · Agent' });
    expect(screen.getByRole('switch', { name: 'reviewer · Agent' })).toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: /legacy/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: /remote/ })).not.toBeInTheDocument();
    expect(createSpy).not.toHaveBeenCalled();

    const titleInput = screen.getByLabelText('群聊名称');
    expect(titleInput).toHaveAttribute('maxlength', '200');
    fireEvent.change(titleInput, { target: { value: 'x'.repeat(201) } });
    await user.click(workerSwitch);
    await user.click(screen.getByRole('button', { name: '创建群聊' }));

    expect(toast).toHaveBeenCalledWith({ tone: 'warning', text: '群聊名称最多 200 个字符' });
    expect(createSpy).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: '返回对话' }));
    expect(backToChat).toHaveBeenCalledTimes(1);
  });

  it('retains unknown create state and idempotencyKey across remount, refreshes shared directory on retry success, and navigates to the new group', async () => {
    const user = userEvent.setup();
    const seenKeys: string[] = [];
    let shouldFailUnknown = true;
    const conversationsSpy = vi.fn<MessageReadApi['conversations']>(async () => ({
      entries: [{ documentId: 'c.1', conversationId: 'conv-1', peer: WORKER_URI, lastMessageAtMs: 100 }],
      groups: [{ conversationId: 'g.old', title: 'older-group', memberCount: 2, lastMessageAtMs: 1000 }],
      nextCursor: null,
      recordAvailable: true,
    }));
    const createGroup: GroupAdminApi['createGroup'] = async ({ title, members, idempotencyKey }) => {
      seenKeys.push(idempotencyKey);
      if (shouldFailUnknown) {
        throw new TransportError('network', 'NETWORK_ERROR', 'lost', {
          method: 'conversations.create',
          requestId: null,
          status: null,
          dispatch: 'unknown',
          catalogDigest: null,
          attempts: 1,
          startedAt: 1,
          durationMs: 1,
        });
      }
      return {
        conversationId: 'g.newgroupaaaaaaaaaaaaaaaaaa',
        title,
        createdBy: OWNER,
        createdAtMs: 9000,
        members: [
          { memberId: OWNER, kind: 'user', displayName: 'alice', manager: true, joinedAtMs: 9000, addedBy: OWNER },
          ...members.map((id, index) => ({
            memberId: id,
            kind: 'agent' as const,
            displayName: 'worker',
            manager: false,
            joinedAtMs: 9001 + index,
            addedBy: OWNER,
          })),
        ],
      };
    };

    const capabilities = makePageCapabilities({ createGroup, conversations: conversationsSpy });
    const navigate = vi.fn();
    const first = render(<GroupNewHarness capabilities={capabilities} navigate={navigate} />);

    const workerSwitch = await screen.findByRole('switch', { name: 'worker · Agent' });
    await user.type(screen.getByLabelText('群聊名称'), 'release-v2');
    await user.click(workerSwitch);
    await user.click(screen.getByRole('button', { name: '创建群聊' }));

    expect(await screen.findByText(/建群结果未知/)).toBeVisible();
    expect(seenKeys).toHaveLength(1);
    const readsBeforeRetry = conversationsSpy.mock.calls.length;
    first.unmount();

    render(<GroupNewHarness capabilities={capabilities} navigate={navigate} />);
    expect(await screen.findByText(/建群结果未知/)).toBeVisible();
    expect(screen.getByLabelText('群聊名称')).toHaveValue('release-v2');
    expect(screen.getByRole('switch', { name: 'worker · Agent' })).toHaveAttribute('aria-checked', 'true');

    shouldFailUnknown = false;
    await user.click(screen.getByRole('button', { name: '重试建群' }));
    expect(seenKeys).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: '确认重试' }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({
      page: 'chat',
      conversationId: 'g.newgroupaaaaaaaaaaaaaaaaaa',
    }));
    expect(seenKeys).toHaveLength(2);
    expect(seenKeys[1]).toBe(seenKeys[0]);
    await waitFor(() => expect(conversationsSpy.mock.calls.length).toBeGreaterThan(readsBeforeRetry));
  });

  it.each([
    'AGENT_NOT_FOUND',
    'UNSUPPORTED_TARGET',
    'INVALID_ARGUMENT',
    'CALLER_NOT_AUTHORIZED',
    'MOCK_EXAMPLE_MISSING',
  ])('emits unavailable toast and preserves form when creation is rejected with %s', async (code) => {
    const createGroup: GroupAdminApi['createGroup'] = async () => {
      throw new DomainError(code, 'rejected', {}, {
        method: 'conversations.create',
        requestId: 'req-refuse',
        status: 400,
        dispatch: 'dispatched',
        catalogDigest: 'd',
        attempts: 1,
        startedAt: 1,
        durationMs: 1,
      });
    };
    const toast = vi.fn();
    const navigate = vi.fn();

    render(<GroupNewHarness capabilities={makePageCapabilities({ createGroup })} navigate={navigate} toast={toast} />);
    const workerSwitch = await screen.findByRole('switch', { name: 'worker · Agent' });
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: 'release' } });
    fireEvent.click(workerSwitch);
    fireEvent.click(screen.getByRole('button', { name: '创建群聊' }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith({ tone: 'error', text: '创建群聊暂不可用。' }));
    expect(screen.getByLabelText('群聊名称')).toHaveValue('release');
    expect(workerSwitch).toHaveAttribute('aria-checked', 'true');
    expect(navigate).not.toHaveBeenCalled();
  });
});
