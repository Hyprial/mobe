/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Covers `useChatController` + `ChatView` composer `@` mention list + `GroupSendController` + `GroupAdminController`:
 *   1. Typing `@` issues at most 1 `conversations.get` when members are not yet cached, and 0 when already loaded
 *      via `GroupPanel`, a previous `@`, or `GroupNewView` group creation.
 *   2. Multi-selecting members (excluding the reader), removing a mention by editing the draft, sending `mentions`
 *      in `conversations.post`, and clearing selected mentions on acceptance.
 *   3. Pre-selecting the replied-to agent (inserting `@Name `) when quoting an agent message with removal support
 *      while keeping the quote, and pre-selecting no one on own messages or membership events.
 *   4. Keyboard operation inside the composer `@` list (`ArrowDown`, `Escape` closing while keeping focus in the
 *      input, and `Enter` choosing without sending).
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import type { AgentsApi } from '../../src/features/agents';
import {
  ChatView,
  GroupNewView,
  GroupPanel,
  useChatController,
  useGroupNewController,
  useGroupPanel,
} from '../../src/features/chat';
import {
  GroupSendController,
  type GroupAdminApi,
  type GroupDetail,
  type GroupHead,
  type GroupPostApi,
  type HistoryPage,
} from '../../src/features/chat-channels';
import type { GuiRoute, ObjectPanelSubject } from '../../src/state/routes';

const OWNER = 'user:alice';
const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const NEW_GROUP_ID = 'g.newgroupaaaaaaaaaaaaaaaaaa';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const REVIEWER_ID = 'a.revieweraaaaaaaaaaaaaaaaaa';
const WORKER_URI = 'agent:alice:node:worker';
const REVIEWER_URI = 'agent:alice:node:reviewer';

function makeAgentRow(uri: string, actor: string, agentId: string) {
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

function makeDetail(conversationId = GROUP_ID): GroupDetail {
  return {
    conversationId,
    title: 'release',
    createdBy: OWNER,
    createdAtMs: 1000,
    self: OWNER,
    canManageMembers: true,
    members: [
      { memberId: OWNER, kind: 'user', displayName: 'alice', manager: true, joinedAtMs: 1000, addedBy: OWNER },
      { memberId: WORKER_ID, kind: 'agent', displayName: 'worker', manager: false, joinedAtMs: 1001, addedBy: OWNER },
      { memberId: REVIEWER_ID, kind: 'agent', displayName: 'reviewer', manager: false, joinedAtMs: 1002, addedBy: OWNER },
    ],
  };
}

const sampleEntries: HistoryPage['entries'] = [
  {
    kind: 'message',
    messageId: 'm-sys-1',
    conversationId: GROUP_ID,
    from: OWNER,
    to: GROUP_ID,
    intent: 'request',
    createdAtMs: 1000,
    message: 'alice created the group "release"',
    origin: {},
    messageClass: 'system',
    system: { event: 'created', memberId: OWNER },
  },
  {
    kind: 'message',
    messageId: 'm-owner-1',
    conversationId: GROUP_ID,
    from: OWNER,
    to: GROUP_ID,
    intent: 'request',
    createdAtMs: 1500,
    message: 'please check release',
    origin: {},
    messageClass: 'interaction',
  },
  {
    kind: 'message',
    messageId: 'm-worker-1',
    conversationId: GROUP_ID,
    from: WORKER_ID,
    to: GROUP_ID,
    intent: 'reply',
    createdAtMs: 2000,
    message: 'ready to tag',
    origin: {},
    messageClass: 'interaction',
  },
];

function makeCapabilities(options: {
  reviewerName?: string;
  getGroup?: GroupAdminApi['getGroup'];
  createGroup?: GroupAdminApi['createGroup'];
  post?: GroupPostApi['post'];
  entries?: HistoryPage['entries'];
  groups?: () => GroupHead[];
} = {}): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(),
    agents: {
      list: async () => [
        makeAgentRow(WORKER_URI, 'worker', WORKER_ID),
        makeAgentRow(REVIEWER_URI, options.reviewerName ?? 'reviewer', REVIEWER_ID),
      ],
    } as AgentsApi,
    chatTargets: async () => [
      { targetKind: 'agent', targetUri: WORKER_URI, actor: WORKER_URI, deliverable: true, agentId: WORKER_ID, displayName: 'worker' },
      { targetKind: 'agent', targetUri: REVIEWER_URI, actor: REVIEWER_URI, deliverable: true, agentId: REVIEWER_ID, displayName: options.reviewerName ?? 'reviewer' },
    ],
    messageRead: {
      query: async () => [],
      conversations: async () => ({
        entries: [],
        groups: options.groups ? options.groups() : [{ conversationId: GROUP_ID, title: 'release', memberCount: 3, lastMessageAtMs: 3000 }],
        nextCursor: null,
        recordAvailable: true,
      }),
      history: async () => ({ entries: [], nextCursor: null }),
      lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    },
    groupChatRead: {
      history: async (conversationId) => ({
        entries: conversationId === GROUP_ID ? (options.entries ?? sampleEntries) : [],
        nextCursor: null,
        memberNames: {
          [OWNER]: 'alice',
          [WORKER_ID]: 'worker',
          [REVIEWER_ID]: options.reviewerName ?? 'reviewer',
        },
      }),
    },
    groupPost: {
      post: options.post ?? (async ({ conversationId }) => ({
        status: 'accepted',
        operationKey: 'k'.repeat(43),
        conversationId,
        messageId: 'm-sent-1',
        duplicate: false,
        notice: '消息已提交。',
      })),
    },
    groupAdmin: {
      createGroup: options.createGroup ?? (async ({ title, members }) => ({
        conversationId: NEW_GROUP_ID,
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
      getGroup: options.getGroup ?? (async (conversationId) => makeDetail(conversationId)),
      addMember: async ({ conversationId }) => ({ conversationId, entryId: null, members: makeDetail(conversationId).members }),
      removeMember: async ({ conversationId }) => ({ conversationId, entryId: null, members: makeDetail(conversationId).members }),
    },
    chatSession: { actor: OWNER, generation: 'g-1' },
  };
}

function GroupPanelSlot({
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

function GroupNewSlot({
  capabilities,
  navigate,
}: {
  readonly capabilities: GuiCapabilities;
  readonly navigate: (route: GuiRoute) => void;
}) {
  const view = useGroupNewController({ capabilities, navigate, notify: vi.fn() });
  return <GroupNewView {...view} />;
}

function MentionShell({ capabilities }: { readonly capabilities: GuiCapabilities }) {
  const [route, setRoute] = useState<GuiRoute>({ page: 'chat', conversationId: GROUP_ID });
  const [panel, setPanel] = useState<ObjectPanelSubject | null>(null);
  const chat = useChatController({
    capabilities,
    route: route.page === 'chat' ? { conversationId: route.conversationId } : {},
    navigate: setRoute,
    openPanel: setPanel,
  });
  return (
    <>
      <button type="button" onClick={() => setRoute({ page: 'group-new' })}>进入新建群聊</button>
      {route.page === 'group-new'
        ? <GroupNewSlot capabilities={capabilities} navigate={setRoute} />
        : <ChatView {...chat} />}
      {panel?.kind === 'group' && (
        <GroupPanelSlot
          conversationId={panel.conversationId}
          capabilities={capabilities}
          onClose={() => setPanel(null)}
        />
      )}
    </>
  );
}

describe('GroupSendController mentions budget and pre-selection', () => {
  it('issues 0 port calls on mention toggle/remove/reply and sends non-empty mentions', async () => {
    const postSpy = vi.fn<GroupPostApi['post']>(async ({ conversationId }) => ({
      status: 'accepted',
      operationKey: 'k'.repeat(43),
      conversationId,
      messageId: 'm-1',
      duplicate: false,
      notice: '消息已提交。',
    }));
    const controller = new GroupSendController({ post: { post: postSpy }, identity: OWNER });

    controller.setReplyTarget(GROUP_ID, {
      id: 'm-sys',
      targetId: GROUP_ID,
      author: 'system',
      text: 'alice created',
      membershipEvent: true,
    });
    expect(controller.getSnapshot().mentions[GROUP_ID]).toBeUndefined();

    controller.setReplyTarget(GROUP_ID, {
      id: 'm-own',
      targetId: GROUP_ID,
      author: 'user',
      text: 'self message',
    });
    expect(controller.getSnapshot().mentions[GROUP_ID]).toBeUndefined();

    controller.setReplyTarget(GROUP_ID, {
      id: 'm-agent',
      targetId: GROUP_ID,
      author: 'assistant',
      authorId: WORKER_ID,
      authorName: 'worker',
      text: 'ready',
    });
    expect(controller.getSnapshot().mentions[GROUP_ID]).toEqual([WORKER_ID]);

    controller.toggleMention(GROUP_ID, REVIEWER_ID);
    expect(controller.getSnapshot().mentions[GROUP_ID]).toEqual([WORKER_ID, REVIEWER_ID]);

    controller.removeMention(GROUP_ID, WORKER_ID);
    expect(controller.getSnapshot().mentions[GROUP_ID]).toEqual([REVIEWER_ID]);
    expect(postSpy).not.toHaveBeenCalled();

    await controller.send(GROUP_ID, 'please review');
    expect(postSpy).toHaveBeenCalledTimes(1);
    expect(postSpy).toHaveBeenCalledWith({
      conversationId: GROUP_ID,
      message: 'please review',
      replyTo: 'm-agent',
      mentions: [REVIEWER_ID],
    });
    expect(controller.getSnapshot().mentions[GROUP_ID]).toEqual([]);
  });
});

function acceptedPost() {
  return vi.fn<GroupPostApi['post']>(async ({ conversationId }) => ({
    status: 'accepted', operationKey: 'k'.repeat(43), conversationId,
    messageId: 'm-sent', duplicate: false, notice: '消息已提交。',
  }));
}

describe('ChatView composer @ mentions', () => {
  describe.each(['cancel', 'replace'] as const)('editing before quote %s', action => {
    function finish() {
      fireEvent.click(screen.getByRole('button', {
        name: action === 'cancel' ? '取消引用' : '回复：please check release',
      }));
      fireEvent.click(screen.getByRole('button', { name: '发送' }));
    }

    const reply = action === 'replace' ? { replyTo: 'm-owner-1' } : {};

    it.each([false, true])('requires explicit reselection after choosing a longer name (reselect=%s)', async reselect => {
      const post = acceptedPost();
      const detail = makeDetail();
      const getGroup = async () => ({ ...detail, members: detail.members.map(m =>
        m.memberId === REVIEWER_ID ? { ...m, displayName: 'worker2' } : m) });
      render(<MentionShell capabilities={makeCapabilities({ post, getGroup, reviewerName: 'worker2' })} />);
      fireEvent.click(await screen.findByRole('button', { name: '回复：ready to tag' }));
      const input = screen.getByRole<HTMLTextAreaElement>('textbox', { name: '发消息' });
      fireEvent.change(input, { target: { value: '@worker review @' } });
      fireEvent.click(await screen.findByRole('option', { name: '提及 worker，Agent' }));
      const before = '@worker review @worker';
      input.setSelectionRange(before.length, before.length);
      fireEvent.select(input);
      fireEvent.click(await screen.findByRole('option', { name: '提及 worker2，Agent' }));
      expect(input).toHaveValue(before + '2 ');
      fireEvent.change(input, { target: { value: before + ' ', selectionStart: before.length, selectionEnd: before.length } });
      if (reselect) fireEvent.click(await screen.findByRole('option', { name: '提及 worker，Agent' }));
      finish();
      await waitFor(() => expect(post).toHaveBeenCalledExactlyOnceWith({
        conversationId: GROUP_ID, message: 'review @worker ', ...reply, ...(reselect ? { mentions: [WORKER_ID] } : {}),
      }));
    });

    it.each([
      ['paste all', 0, 11, '@worker new', 11, '@worker new'],
      ['replace suffix', 8, 11, '@worker new', 11, 'new'],
      ['insert space', 7, 7, '@worker  old', 8, ' old'],
    ] as const)('respects the prior selection on %s', async (_, start, end, value, caret, message) => {
      const post = acceptedPost();
      render(<MentionShell capabilities={makeCapabilities({ post })} />);
      fireEvent.click(await screen.findByRole('button', { name: '回复：ready to tag' }));
      const input = screen.getByRole<HTMLTextAreaElement>('textbox', { name: '发消息' });
      fireEvent.change(input, { target: { value: '@worker old' } });
      input.setSelectionRange(start, end);
      fireEvent(input, new InputEvent('beforeinput', { bubbles: true, inputType: start === end ? 'insertText' : 'insertFromPaste' }));
      fireEvent.change(input, { target: { value, selectionStart: caret, selectionEnd: caret } });
      finish();
      await waitFor(() => expect(post).toHaveBeenCalledExactlyOnceWith({ conversationId: GROUP_ID, message, ...reply }));
    });
  });

  it.each(['cancel', 'replace'] as const)('moves a manual mention past an inserted mention on quote %s', async action => {
    const post = acceptedPost();
    render(<MentionShell capabilities={makeCapabilities({ post })} />);
    fireEvent.click(await screen.findByRole('button', { name: '回复：ready to tag' }));
    const input = screen.getByRole('textbox', { name: '发消息' });
    const prefix = '@worker review ';
    fireEvent.change(input, { target: { value: prefix + '@' } });
    fireEvent.click(await screen.findByRole('option', { name: '提及 worker，Agent' }));
    const caret = prefix.length + 1;
    fireEvent.change(input, { target: {
      value: prefix + '@@worker ', selectionStart: caret, selectionEnd: caret,
    } });
    fireEvent.click(await screen.findByRole('option', { name: '提及 reviewer，Agent' }));
    fireEvent.click(screen.getByRole('button', {
      name: action === 'cancel' ? '取消引用' : '回复：please check release',
    }));
    expect(input).toHaveValue('review @reviewer @worker ');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(post).toHaveBeenCalledExactlyOnceWith({
      conversationId: GROUP_ID, message: 'review @reviewer @worker ', mentions: [WORKER_ID, REVIEWER_ID],
      ...(action === 'replace' ? { replyTo: 'm-owner-1' } : {}),
    }));
  });

  it.each(['cancel', 'replace'] as const)('removes only the name after separate space deletion and newline insertion on %s', async action => {
    const post = acceptedPost();
    render(<MentionShell capabilities={makeCapabilities({ post })} />);
    fireEvent.click(await screen.findByRole('button', { name: '回复：ready to tag' }));
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '@worker after' } });
    fireEvent.change(input, { target: { value: '@workerafter', selectionStart: 7, selectionEnd: 7 } });
    fireEvent.change(input, { target: { value: '@worker\nafter', selectionStart: 8, selectionEnd: 8 } });
    fireEvent.click(screen.getByRole('button', {
      name: action === 'cancel' ? '取消引用' : '回复：please check release',
    }));
    expect(input).toHaveValue('\nafter');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(post).toHaveBeenCalledExactlyOnceWith({
      conversationId: GROUP_ID, message: '\nafter',
      ...(action === 'replace' ? { replyTo: 'm-owner-1' } : {}),
    }));
  });

  it.each([
    ['cancel', null, 0], ['replace', null, 0],
    ['cancel', 'historyUndo', 0], ['replace', 'historyUndo', 0],
    ['cancel', 'historyUndo', 8], ['replace', 'historyUndo', 8],
    ['cancel', 'historyRedo', 0], ['replace', 'historyRedo', 0],
    ['cancel', 'historyRedo', 8], ['replace', 'historyRedo', 8],
  ] as const)('keeps a manual worker on %s after %s at cursor %s', async (action, history, cursor) => {
    const post = acceptedPost();
    render(<MentionShell capabilities={makeCapabilities({ post })} />);
    fireEvent.click(await screen.findByRole('button', { name: '回复：ready to tag' }));
    const input = screen.getByRole<HTMLTextAreaElement>('textbox', { name: '发消息' });
    expect(input).toHaveValue('@worker ');
    fireEvent.change(input, { target: { value: '@worker review @' } });
    fireEvent.click(await screen.findByRole('option', { name: '提及 worker，Agent' }));
    const text = '@worker review @worker ';
    expect(input).toHaveValue(text);
    const edit = (inputType: string, position: number, value: string) => {
      input.setSelectionRange(position, position);
      fireEvent(input, new InputEvent('beforeinput', { bubbles: true, inputType }));
      fireEvent.change(input, { target: { value, selectionStart: value.length, selectionEnd: value.length } });
    };
    if (history) {
      edit('insertFromPaste', text.length, text + '!');
      edit('historyUndo', history === 'historyUndo' ? cursor : text.length + 1, text);
      if (history === 'historyRedo') edit('historyRedo', cursor, text + '!');
    }
    const expected = history === 'historyRedo' ? 'review @worker !' : 'review @worker ';
    fireEvent.click(screen.getByRole('button', {
      name: action === 'cancel' ? '取消引用' : '回复：please check release',
    }));
    expect(input).toHaveValue(expected);
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(post).toHaveBeenCalledExactlyOnceWith({
      conversationId: GROUP_ID, message: expected, mentions: [WORKER_ID],
      ...(action === 'replace' ? { replyTo: 'm-owner-1' } : {}),
    }));
  });

  it.each([
    ['cancel', ''], ['replace', ''], ['cancel', 'first '], ['replace', 'first '],
  ])('drops only the automatic mention on quote %s with prefix "%s"', async (action, prefix) => {
    const post = acceptedPost();
    render(<MentionShell capabilities={makeCapabilities({ post })} />);
    const quote = await screen.findByRole('button', { name: '回复：ready to tag' });
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '@' } });
    fireEvent.click(await screen.findByRole('option', { name: '提及 reviewer，Agent' }));
    fireEvent.click(quote);
    expect(input).toHaveValue('@worker @reviewer ');
    if (prefix) fireEvent.change(input, { target: { value: prefix + '@worker @reviewer ' } });
    fireEvent.change(input, { target: { value: prefix + '@worker @reviewer please review' } });
    fireEvent.click(screen.getByRole('button', {
      name: action === 'cancel' ? '取消引用' : '回复：please check release',
    }));
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post).toHaveBeenCalledWith({
      conversationId: GROUP_ID, message: prefix + '@reviewer please review', mentions: [REVIEWER_ID],
      ...(action === 'replace' ? { replyTo: 'm-owner-1' } : {}),
    });
  });

  it.each([
    ['cancel', '@worker ', 0], ['replace', '@worker ', 0],
    ['cancel', '@worker2 review @worker ', 8], ['replace', '@worker2 review @worker ', 8],
  ] as const)('keeps the manual token on %s after editing the automatic mention to "%s"', async (action, value, caret) => {
    const post = acceptedPost();
    render(<MentionShell capabilities={makeCapabilities({ post })} />);
    fireEvent.click(await screen.findByRole('button', { name: '回复：ready to tag' }));
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '@worker review @' } });
    fireEvent.click(await screen.findByRole('option', { name: '提及 worker，Agent' }));
    fireEvent.change(input, { target: { value, selectionStart: caret, selectionEnd: caret } });
    fireEvent.click(screen.getByRole('button', {
      name: action === 'cancel' ? '取消引用' : '回复：please check release',
    }));
    expect(input).toHaveValue(value);
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(post).toHaveBeenCalledExactlyOnceWith({
      conversationId: GROUP_ID, message: value, mentions: [WORKER_ID],
      ...(action === 'replace' ? { replyTo: 'm-owner-1' } : {}),
    }));
  });

  it.each(['cancel', 'replace'] as const)('keeps edited whitespace but drops the automatic name on %s', async action => {
    const post = acceptedPost();
    render(<MentionShell capabilities={makeCapabilities({ post })} />);
    fireEvent.click(await screen.findByRole('button', { name: '回复：ready to tag' }));
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: 'before @worker ' } });
    fireEvent.change(input, { target: { value: 'before @worker\nafter' } });
    fireEvent.click(screen.getByRole('button', {
      name: action === 'cancel' ? '取消引用' : '回复：please check release',
    }));
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(post).toHaveBeenCalledExactlyOnceWith({
      conversationId: GROUP_ID, message: 'before \nafter',
      ...(action === 'replace' ? { replyTo: 'm-owner-1' } : {}),
    }));
  });

  it('does not retain the removed manual name as a substring of a new member name', async () => {
    const post = acceptedPost();
    const detail = makeDetail();
    const getGroup = async () => ({ ...detail, members: detail.members.map(m =>
      m.memberId === REVIEWER_ID ? { ...m, displayName: 'worker2' } : m) });
    render(<MentionShell capabilities={makeCapabilities({ post, getGroup, reviewerName: 'worker2' })} />);
    fireEvent.click(await screen.findByRole('button', { name: '回复：ready to tag' }));
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '@worker review @' } });
    fireEvent.click(await screen.findByRole('option', { name: '提及 worker，Agent' }));
    fireEvent.change(input, { target: { value: '@worker review @' } });
    fireEvent.click(await screen.findByRole('option', { name: '提及 worker2，Agent' }));
    fireEvent.click(screen.getByRole('button', { name: '取消引用' }));
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(post).toHaveBeenCalledExactlyOnceWith({
      conversationId: GROUP_ID, message: 'review @worker2 ', mentions: [REVIEWER_ID],
    }));
  });

  it('keeps a manual mention of the same agent after cancelling the quote', async () => {
    render(<MentionShell capabilities={makeCapabilities()} />);
    const quote = await screen.findByRole('button', { name: '回复：ready to tag' });
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.click(quote);
    fireEvent.change(input, { target: { value: '@' } });
    fireEvent.click(await screen.findByRole('option', { name: '提及 worker，Agent' }));
    fireEvent.click(screen.getByRole('button', { name: '取消引用' }));
    expect(input).toHaveValue('@worker ');
  });

  it('fetches conversations.get at most once on @, supports multi-select, remove by edit, send, and clears on success', async () => {
    const getGroupSpy = vi.fn<GroupAdminApi['getGroup']>(async (id) => makeDetail(id));
    let sentCount = 0;
    const postSpy = vi.fn<GroupPostApi['post']>(async ({ conversationId }) => {
      sentCount += 1;
      return {
        status: 'accepted',
        operationKey: 'k'.repeat(43),
        conversationId,
        messageId: `m-sent-${sentCount}`,
        duplicate: false,
        notice: '消息已提交。',
      };
    });

    render(<MentionShell capabilities={makeCapabilities({ getGroup: getGroupSpy, post: postSpy })} />);
    await screen.findByText('ready to tag');
    expect(getGroupSpy).not.toHaveBeenCalled();

    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '@' } });
    const listbox = await screen.findByRole('listbox', { name: '可提及的成员' });
    expect(await within(listbox).findByRole('option', { name: '提及 worker，Agent' })).toBeVisible();
    expect(within(listbox).getByRole('option', { name: '提及 reviewer，Agent' })).toBeVisible();
    expect(within(listbox).queryByRole('option', { name: /alice/ })).not.toBeInTheDocument();
    expect(getGroupSpy).toHaveBeenCalledTimes(1);
    expect(getGroupSpy).toHaveBeenCalledWith(GROUP_ID);

    fireEvent.click(within(listbox).getByRole('option', { name: '提及 worker，Agent' }));
    expect(input).toHaveValue('@worker ');

    fireEvent.change(input, { target: { value: '@worker @' } });
    const secondList = await screen.findByRole('listbox', { name: '可提及的成员' });
    fireEvent.click(within(secondList).getByRole('option', { name: '提及 reviewer，Agent' }));
    expect(input).toHaveValue('@worker @reviewer ');
    expect(getGroupSpy).toHaveBeenCalledTimes(1);

    fireEvent.change(input, { target: { value: '@reviewer please review now' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(1));
    expect(postSpy).toHaveBeenCalledWith({
      conversationId: GROUP_ID,
      message: '@reviewer please review now',
      mentions: [REVIEWER_ID],
    });
    expect(input).toHaveValue('');

    fireEvent.change(input, { target: { value: 'follow up' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2));
    expect(postSpy).toHaveBeenLastCalledWith({
      conversationId: GROUP_ID,
      message: 'follow up',
    });
  });

  it('skips conversations.get on @ when members were already loaded via GroupPanel or GroupNewView', async () => {
    const user = userEvent.setup();
    const groups: GroupHead[] = [{ conversationId: GROUP_ID, title: 'release', memberCount: 3, lastMessageAtMs: 3000 }];
    const getGroupSpy = vi.fn<GroupAdminApi['getGroup']>(async (id) => makeDetail(id));
    const createSpy = vi.fn<GroupAdminApi['createGroup']>(async ({ title, members }) => {
      groups.unshift({ conversationId: NEW_GROUP_ID, title, memberCount: members.length + 1, lastMessageAtMs: 9000 });
      return {
        conversationId: NEW_GROUP_ID,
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
      };
    });

    render(
      <MentionShell
        capabilities={makeCapabilities({ getGroup: getGroupSpy, createGroup: createSpy, groups: () => [...groups] })}
      />,
    );

    await screen.findByText('ready to tag');
    await user.click(screen.getByRole('button', { name: '打开对象面板' }));
    await screen.findByRole('list', { name: '群聊成员' });
    expect(getGroupSpy).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole('button', { name: '关闭面板' }));

    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '@' } });
    const listbox = await screen.findByRole('listbox', { name: '可提及的成员' });
    expect(within(listbox).getByRole('option', { name: '提及 worker，Agent' })).toBeVisible();
    expect(getGroupSpy).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: '进入新建群聊' }));
    const workerSwitch = await screen.findByRole('switch', { name: 'worker · Agent' });
    await user.type(screen.getByLabelText('群聊名称'), 'fresh-group');
    await user.click(workerSwitch);
    await user.click(screen.getByRole('button', { name: '创建群聊' }));

    const newInput = await screen.findByRole('textbox', { name: '发消息' });
    await waitFor(() => expect(newInput).toHaveAttribute('placeholder', '给 fresh-group 发消息，@ 提及成员'));
    fireEvent.change(newInput, { target: { value: '@' } });
    const newListbox = await screen.findByRole('listbox', { name: '可提及的成员' });
    expect(await within(newListbox).findByRole('option', { name: '提及 worker，Agent' })).toBeVisible();
    expect(getGroupSpy).toHaveBeenCalledTimes(1);
  });

  it('pre-selects replied agent with removal support, ignores own/system messages, and works via keyboard', async () => {
    const postSpy = vi.fn<GroupPostApi['post']>(async ({ conversationId }) => ({
      status: 'accepted',
      operationKey: 'k'.repeat(43),
      conversationId,
      messageId: 'm-sent-2',
      duplicate: false,
      notice: '消息已提交。',
    }));

    render(<MentionShell capabilities={makeCapabilities({ post: postSpy })} />);
    const list = await screen.findByRole('list', { name: '消息' });
    await within(list).findByText('ready to tag');

    const sysRow = list.querySelector<HTMLLIElement>('[data-message-id="m-sys-1"]')!;
    expect(within(sysRow).queryByRole('button', { name: /^回复/ })).not.toBeInTheDocument();

    const ownRow = list.querySelector<HTMLLIElement>('[data-message-id="m-owner-1"]')!;
    fireEvent.click(within(ownRow).getByRole('button', { name: '回复：please check release' }));
    expect(screen.getByRole('group', { name: '回复 你' })).toBeVisible();
    const input = screen.getByRole('textbox', { name: '发消息' });
    expect(input).toHaveValue('');

    const workerRow = list.querySelector<HTMLLIElement>('[data-message-id="m-worker-1"]')!;
    fireEvent.click(within(workerRow).getByRole('button', { name: '回复：ready to tag' }));
    expect(screen.getByRole('group', { name: '回复 worker' })).toBeVisible();
    expect(input).toHaveValue('@worker ');
    expect(input).toHaveFocus();

    fireEvent.change(input, { target: { value: 'ack without ping' } });
    expect(screen.getByRole('group', { name: '回复 worker' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(1));
    expect(postSpy).toHaveBeenCalledWith({
      conversationId: GROUP_ID,
      message: 'ack without ping',
      replyTo: 'm-worker-1',
    });

    input.focus();
    fireEvent.change(input, { target: { value: '@' } });
    const listbox = await screen.findByRole('listbox', { name: '可提及的成员' });
    const workerOpt = await within(listbox).findByRole('option', { name: '提及 worker，Agent' });
    const reviewerOpt = within(listbox).getByRole('option', { name: '提及 reviewer，Agent' });
    expect(workerOpt).toHaveAttribute('aria-selected', 'true');
    expect(input).toHaveAttribute('aria-activedescendant', workerOpt.id);

    fireEvent.keyDown(input, { key: 'ArrowDown' });
    expect(reviewerOpt).toHaveAttribute('aria-selected', 'true');
    expect(input).toHaveAttribute('aria-activedescendant', reviewerOpt.id);

    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByRole('listbox', { name: '可提及的成员' })).not.toBeInTheDocument();
    expect(input).toHaveFocus();

    fireEvent.change(input, { target: { value: '' } });
    fireEvent.change(input, { target: { value: '@' } });
    await screen.findByRole('option', { name: '提及 worker，Agent' });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input).toHaveValue('@worker ');
    expect(screen.queryByRole('listbox', { name: '可提及的成员' })).not.toBeInTheDocument();
    expect(postSpy).toHaveBeenCalledTimes(1);
  });
});
