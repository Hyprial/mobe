/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Verifies that with both `groupPost` and `groupAdmin` wired, opening a group on `ChatView` renders both the
 *   composer and the subject pill (`打开对象面板`) without calling `conversations.get` or `conversations.post`.
 * - Opening `GroupPanel` issues exactly 1 `conversations.get` call and 0 `conversations.post` calls; sending a
 *   message issues exactly 1 `conversations.post` call and 0 additional `conversations.get` calls.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import {
  ChatView,
  ConnectedRecents,
  GroupPanel,
  useChatController,
  useGroupPanel,
} from '../../src/features/chat';
import type { GroupAdminApi, GroupPostApi } from '../../src/features/chat-channels';
import type { GuiRoute, ObjectPanelSubject } from '../../src/state/routes';

const OWNER = 'user:alice';
const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';

function PanelSlot({
  conversationId,
  capabilities,
  onClose,
}: {
  readonly conversationId: string;
  readonly capabilities: GuiCapabilities;
  readonly onClose: () => void;
}) {
  const view = useGroupPanel({
    conversationId,
    capabilities,
    ports: undefined,
    canCall: () => true,
    canChangeAvatar: false,
    navigate: vi.fn(),
    openPanel: (next) => { if (!next) onClose(); },
    notify: vi.fn(),
  });
  return <GroupPanel {...view} />;
}

function CombinedShell({ capabilities }: { readonly capabilities: GuiCapabilities }) {
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [panel, setPanel] = useState<ObjectPanelSubject | null>(null);
  const navigate = (route: GuiRoute) => {
    if (route.page === 'chat') setConversationId(route.conversationId ?? null);
  };
  const chat = useChatController({
    capabilities,
    route: conversationId ? { conversationId } : {},
    navigate,
    openPanel: (subject) => setPanel(subject),
  });
  return (
    <>
      <ConnectedRecents
        capabilities={capabilities}
        ports={{ avatar: {} }}
        selectedId={conversationId}
        onOpen={(id) => setConversationId(id)}
      />
      <ChatView {...chat} />
      {panel?.kind === 'group' && (
        <PanelSlot
          conversationId={panel.conversationId}
          capabilities={capabilities}
          onClose={() => setPanel(null)}
        />
      )}
    </>
  );
}

describe('ChatView and GroupPanel combined group send and admin', () => {
  it('shows both composer and object panel entry in a group and keeps conversations.get and conversations.post isolated 1:1', async () => {
    const user = userEvent.setup();
    const getGroupSpy = vi.fn<GroupAdminApi['getGroup']>(async (conversationId) => ({
      conversationId,
      title: 'release',
      createdBy: OWNER,
      createdAtMs: 1000,
      self: OWNER,
      canManageMembers: true,
      members: [
        { memberId: OWNER, kind: 'user', displayName: 'alice', manager: true, joinedAtMs: 1000, addedBy: OWNER },
        { memberId: WORKER_ID, kind: 'agent', displayName: 'worker', manager: false, joinedAtMs: 1001, addedBy: OWNER },
      ],
    }));
    const postSpy = vi.fn<GroupPostApi['post']>(async ({ conversationId }) => ({
      status: 'accepted',
      operationKey: 'k'.repeat(43),
      conversationId,
      messageId: 'm-new-1',
      duplicate: false,
      notice: '消息已提交。',
    }));

    const capabilities: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      chatTargets: async () => [],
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
      groupPost: {
        post: postSpy,
      },
      groupAdmin: {
        createGroup: async () => { throw new Error('unexpected createGroup'); },
        getGroup: getGroupSpy,
        addMember: async () => { throw new Error('unexpected addMember'); },
        removeMember: async () => { throw new Error('unexpected removeMember'); },
      },
      chatSession: { actor: OWNER, generation: 'g-1' },
    };

    render(<CombinedShell capabilities={capabilities} />);

    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    await user.click(within(nav).getByRole('button', { name: /release/ }));

    const panelButton = await screen.findByRole('button', { name: '打开对象面板' });
    const composerInput = screen.getByRole('textbox', { name: '发消息' });
    expect(panelButton).toBeVisible();
    expect(composerInput).toBeVisible();
    expect(getGroupSpy).not.toHaveBeenCalled();
    expect(postSpy).not.toHaveBeenCalled();

    await user.click(panelButton);
    expect(getGroupSpy).toHaveBeenCalledTimes(1);
    expect(getGroupSpy).toHaveBeenCalledWith(GROUP_ID);
    expect(postSpy).not.toHaveBeenCalled();
    const membersList = await screen.findByRole('list', { name: '群聊成员' });
    expect(within(membersList).getByText('alice')).toBeVisible();
    expect(within(membersList).getByText('worker')).toBeVisible();

    await user.type(composerInput, 'hello merged group');
    await user.click(screen.getByRole('button', { name: '发送' }));
    expect(postSpy).toHaveBeenCalledTimes(1);
    expect(postSpy).toHaveBeenCalledWith({
      conversationId: GROUP_ID,
      message: 'hello merged group',
    });
    expect(getGroupSpy).toHaveBeenCalledTimes(1);
    expect(await screen.findByText('hello merged group')).toBeVisible();
  });
});
