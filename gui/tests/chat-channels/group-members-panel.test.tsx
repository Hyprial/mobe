/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Complements `tests/features/chat-entry/group-panels.test.tsx` with `useGroupPanel` + `GroupPanel` behaviors
 *   not covered there: lazy `conversations.get` only when opening the panel from `ChatView`, local-agent candidate
 *   filtering (`capabilities.agents` intersection), updating members from `addMember` without re-reading
 *   `conversations.get`, gating `＋ 添加成员` on `canCall('conversations.members.add')`, localized refusal copy on
 *   the add row, and retaining an unsettled `addMember` idempotency key across panel close and reopen.
 * - Member-removal UI is intentionally absent from `GroupPanel` per owner decision #4 (controller coverage stays
 *   in `group-admin-api.test.ts`).
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { DomainError, TransportError } from '../../src/client';
import type { AgentsApi } from '../../src/features/agents';
import { ChatView, GroupNewView, GroupPanel, useChatController, useGroupNewController, useGroupPanel } from '../../src/features/chat';
import type { GroupAdminApi, GroupDetail } from '../../src/features/chat-channels';
import type { ObjectPanelSubject } from '../../src/state/routes';

const OWNER = 'user:alice';
const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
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

function makeDetail(canManageMembers = true): GroupDetail {
  return {
    conversationId: GROUP_ID,
    title: 'release',
    createdBy: OWNER,
    createdAtMs: 1000,
    self: OWNER,
    canManageMembers,
    members: [
      { memberId: OWNER, kind: 'user', displayName: 'alice', manager: true, joinedAtMs: 1000, addedBy: OWNER },
      { memberId: WORKER_ID, kind: 'agent', displayName: 'worker', manager: false, joinedAtMs: 1001, addedBy: OWNER },
    ],
  };
}

function makeCapabilities(overrides: Partial<GroupAdminApi> = {}): GuiCapabilities {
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
      conversations: async () => ({
        entries: [],
        groups: [{ conversationId: GROUP_ID, title: 'release', memberCount: 2, lastMessageAtMs: 2000 }],
        nextCursor: null,
        recordAvailable: true,
      }),
      history: async () => ({ entries: [], nextCursor: null }),
      lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    },
    groupChatRead: {
      history: async () => ({ entries: [], nextCursor: null }),
    },
    groupAdmin: {
      createGroup: overrides.createGroup ?? (async () => makeDetail()),
      getGroup: overrides.getGroup ?? (async () => makeDetail()),
      addMember: overrides.addMember ?? (async ({ conversationId }) => ({
        conversationId,
        entryId: 'e-add',
        members: [
          ...makeDetail().members,
          { memberId: REVIEWER_ID, kind: 'agent', displayName: 'reviewer', manager: false, joinedAtMs: 3000, addedBy: OWNER },
        ],
      })),
      removeMember: overrides.removeMember ?? (async ({ conversationId }) => ({
        conversationId,
        entryId: 'e-rem',
        members: [makeDetail().members[0]],
      })),
    },
    chatSession: { actor: OWNER, generation: 'g-1' },
  };
}

function PanelSlot({
  conversationId,
  capabilities,
  canCall,
  onClose,
}: {
  readonly conversationId: string;
  readonly capabilities: GuiCapabilities;
  readonly canCall: (method: string) => boolean;
  readonly onClose: () => void;
}) {
  const view = useGroupPanel({
    conversationId,
    capabilities,
    ports: undefined,
    canCall,
    canChangeAvatar: false,
    navigate: vi.fn(),
    openPanel: (next) => { if (!next) onClose(); },
    notify: vi.fn(),
  });
  return <GroupPanel {...view} />;
}

function ChatWithPanel({
  capabilities,
  canCall = () => true,
}: {
  readonly capabilities: GuiCapabilities;
  readonly canCall?: (method: string) => boolean;
}) {
  const [panel, setPanel] = useState<ObjectPanelSubject | null>(null);
  const chat = useChatController({
    capabilities,
    route: { conversationId: GROUP_ID },
    navigate: vi.fn(),
    openPanel: setPanel,
  });
  return (
    <>
      <ChatView {...chat} />
      {panel?.kind === 'group' && (
        <PanelSlot
          conversationId={panel.conversationId}
          capabilities={capabilities}
          canCall={canCall}
          onClose={() => setPanel(null)}
        />
      )}
    </>
  );
}

function CreateGroup({ capabilities, navigate }: {
  readonly capabilities: GuiCapabilities;
  readonly navigate: () => void;
}) {
  const view = useGroupNewController({ capabilities, navigate, notify: vi.fn() });
  return <GroupNewView {...view} />;
}

describe('GroupPanel integration with ChatView and GroupAdminController', () => {
  it.each([true, false])('reads management permission (%s) on first panel open after creation', async (permitted) => {
    const user = userEvent.setup();
    const { conversationId, title, createdBy, createdAtMs, members } = makeDetail();
    const getGroup = vi.fn(async () => makeDetail(permitted));
    const capabilities = makeCapabilities({
      createGroup: async () => ({ conversationId, title, createdBy, createdAtMs, members }),
      getGroup,
    });
    const navigate = vi.fn();
    const view = render(<CreateGroup capabilities={capabilities} navigate={navigate} />);

    await user.click(await screen.findByRole('switch', { name: 'worker · Agent' }));
    await user.type(screen.getByRole('textbox', { name: '群聊名称' }), title);
    await user.click(screen.getByRole('button', { name: '创建群聊' }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId }));
    expect(getGroup).not.toHaveBeenCalled();

    view.rerender(<ChatWithPanel capabilities={capabilities} />);
    const open = await screen.findByRole('button', { name: '打开对象面板' });
    await user.click(open);
    await waitFor(() => expect(getGroup).toHaveBeenCalledWith(conversationId));
    const add = screen.queryByRole('button', { name: '＋ 添加成员' });
    if (permitted) expect(add).toBeVisible();
    else expect(add).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '关闭面板' }));
    await user.click(open);
    expect(getGroup).toHaveBeenCalledTimes(1);
  });
  it('loads members lazily on opening GroupPanel, omits remove controls, filters candidates to local agents, and updates without re-reading getGroup', async () => {
    const user = userEvent.setup();
    const getGroupSpy = vi.fn(async () => makeDetail(true));
    const addSpy = vi.fn<GroupAdminApi['addMember']>(async ({ conversationId }) => ({
      conversationId,
      entryId: 'e-add',
      members: [
        ...makeDetail().members,
        { memberId: REVIEWER_ID, kind: 'agent', displayName: 'reviewer', manager: false, joinedAtMs: 3000, addedBy: OWNER },
      ],
    }));

    render(<ChatWithPanel capabilities={makeCapabilities({ getGroup: getGroupSpy, addMember: addSpy })} />);

    const openButton = await screen.findByRole('button', { name: '打开对象面板' });
    expect(getGroupSpy).not.toHaveBeenCalled();

    await user.click(openButton);
    expect(getGroupSpy).toHaveBeenCalledTimes(1);
    expect(getGroupSpy).toHaveBeenCalledWith(GROUP_ID);

    expect(await screen.findByText('2 位成员')).toBeVisible();
    const list = screen.getByRole('list', { name: '群聊成员' });
    expect(within(list).getByText('alice')).toBeVisible();
    expect(within(list).getByText('worker')).toBeVisible();
    expect(screen.queryByRole('button', { name: /移除/ })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '＋ 添加成员' }));
    const reviewerSwitch = await screen.findByRole('switch', { name: 'reviewer' });
    expect(screen.queryByRole('switch', { name: 'worker' })).not.toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: 'legacy' })).not.toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: 'remote' })).not.toBeInTheDocument();

    await user.click(reviewerSwitch);
    await user.click(screen.getByRole('button', { name: '添加' }));

    expect(addSpy).toHaveBeenCalledTimes(1);
    expect(addSpy).toHaveBeenCalledWith(expect.objectContaining({
      conversationId: GROUP_ID,
      member: REVIEWER_ID,
    }));
    expect(await screen.findByText('3 位成员')).toBeVisible();
    expect(within(screen.getByRole('list', { name: '群聊成员' })).getByText('reviewer')).toBeVisible();
    expect(getGroupSpy).toHaveBeenCalledTimes(1);
  });

  it('hides ＋ 添加成员 when conversations.members.add is not callable even if canManageMembers is true', async () => {
    const user = userEvent.setup();
    render(
      <ChatWithPanel
        capabilities={makeCapabilities({ getGroup: async () => makeDetail(true) })}
        canCall={(method) => method !== 'conversations.members.add'}
      />,
    );

    await user.click(await screen.findByRole('button', { name: '打开对象面板' }));
    expect(await screen.findByText('2 位成员')).toBeVisible();
    expect(screen.queryByRole('button', { name: '＋ 添加成员' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /移除/ })).not.toBeInTheDocument();
  });

  it('shows localized refusal copy on addMember and retains an unsettled key across closing and reopening GroupPanel', async () => {
    const user = userEvent.setup();
    const getGroupSpy = vi.fn(async () => makeDetail(true));
    const addKeys: string[] = [];
    let mode: 'refused' | 'unknown' | 'ok' = 'refused';

    render(
      <ChatWithPanel
        capabilities={makeCapabilities({
          getGroup: getGroupSpy,
          addMember: async ({ conversationId, idempotencyKey }) => {
            if (mode === 'refused') {
              throw new DomainError('AGENT_NOT_FOUND', 'missing', {}, {
                method: 'conversations.members.add',
                requestId: 'r-1',
                status: 404,
                dispatch: 'dispatched',
                catalogDigest: 'd',
                attempts: 1,
                startedAt: 1,
                durationMs: 1,
              });
            }
            addKeys.push(idempotencyKey);
            if (mode === 'unknown') {
              throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timeout', {
                method: 'conversations.members.add',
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
              conversationId,
              entryId: 'e-add',
              members: [
                ...makeDetail().members,
                { memberId: REVIEWER_ID, kind: 'agent', displayName: 'reviewer', manager: false, joinedAtMs: 3000, addedBy: OWNER },
              ],
            };
          },
        })}
      />,
    );

    await user.click(await screen.findByRole('button', { name: '打开对象面板' }));
    await user.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    await user.click(await screen.findByRole('switch', { name: 'reviewer' }));
    await user.click(screen.getByRole('button', { name: '添加' }));
    expect(await screen.findByText(/找不到这个 Agent/)).toBeVisible();
    await user.click(screen.getByRole('button', { name: '放弃' }));

    mode = 'unknown';
    await user.click(screen.getByRole('switch', { name: 'reviewer' }));
    await user.click(screen.getByRole('button', { name: '添加' }));
    expect(await screen.findByText('结果未知。')).toBeVisible();
    expect(addKeys).toHaveLength(1);

    await user.click(screen.getByRole('button', { name: '关闭面板' }));
    await user.click(screen.getByRole('button', { name: '打开对象面板' }));
    await user.click(await screen.findByRole('button', { name: '＋ 添加成员' }));
    expect(await screen.findByText('结果未知。')).toBeVisible();

    mode = 'ok';
    await user.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(addKeys).toHaveLength(2));
    expect(addKeys[1]).toBe(addKeys[0]);
    expect(await screen.findByText('3 位成员')).toBeVisible();
    expect(getGroupSpy).toHaveBeenCalledTimes(1);
  });
});
