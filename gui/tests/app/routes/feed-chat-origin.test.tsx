import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { conversationsModule } from '../../../src/app/routes/conversations';
import { feedModule, viewedOrg, type FeedPorts } from '../../../src/app/routes/feed';
import type { RouteContext } from '../../../src/app/routes/types';
import { connectContractMock } from '../../../src/dev/contract-mock/index.ts';
import { useChatController } from '../../../src/features/chat';
import { OrgDomainProvider, UNWIRED_SNAPSHOT, UNWIRED_SOURCE, type OrgDomainSnapshot } from '../../../src/features/org';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import type { ChatRoute, GuiRoute } from '../../../src/state/routes';
import type { NoticeAction } from '../../../src/state/types';
import { connectFeed, GROUP_ID as GROUP, RELEASE_REF } from '../../features/feed/blocks/controller/feed-blocks-harness';
import { renderWithNotifications } from '../../support/notify-harness';

const ORIGIN = 'group-origin';
const OTHER = 'group-other';
const DOCUMENT = 'c.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const WORKER = 'agent:owner:node:worker';
const OWNER = 'user:owner';
const BLOCK = 'original-summary';
const missing: OrgDomainSnapshot = {
  ...UNWIRED_SNAPSHOT, status: 'ready', currentOrgId: OTHER,
  orgs: [{ id: OTHER, name: OTHER, kind: 'work', lifecycle: 'active', role: null, ownerLabel: null,
    authorityDevice: null, deviceCount: null, parentId: null, tailnetId: null }],
};

async function openFeed(route: GuiRoute, snapshot: OrgDomainSnapshot) {
  if (route.page !== 'feed') throw new Error('Expected navigation to a feed post');
  const { feed, calls } = await connectFeed({ without: ['feed.blocks.recover'] });
  const ctx = {
    shell: { navigate: vi.fn(), toast: vi.fn(), currentOrgId: OTHER }, state: {}, route,
    ports: { feed }, capabilities: {}, canCall: () => true, authenticated: true,
  };
  renderWithNotifications(<OrgDomainProvider source={{ ...UNWIRED_SOURCE, initial: snapshot }} externalSnapshot={snapshot}>
    {feedModule.pages.feed!(ctx as never)}
  </OrgDomainProvider>);
  await waitFor(() => expect(calls.some(call => call.method === 'feed.blocks.get')).toBe(true));
  const requests = calls.filter(call => ['feed.blocks.list', 'feed.blocks.get'].includes(call.method));
  expect(requests).toEqual([
    { method: 'feed.blocks.list', params: { list: 'all', limit: 20, org: ORIGIN } },
    { method: 'feed.blocks.get', params: { ...route.block, org: ORIGIN } },
  ]);
}

describe('opening a published block in its source organisation', () => {
  it.each(['loading', 'error'] as const)('uses the explicit source while the switcher is %s', async status => {
    const snapshot = { ...missing, status, orgs: null };
    const ctx = { shell: { currentOrgId: OTHER } } as unknown as RouteContext<FeedPorts>;
    expect(viewedOrg(ctx, snapshot)).toBeUndefined();
    expect(viewedOrg(ctx, snapshot, ORIGIN)).toBe(ORIGIN);
    await openFeed({ page: 'feed', orgId: ORIGIN, block: { conversationId: GROUP, blockId: BLOCK } }, snapshot);
  });

  it('never retries an unlisted source in the current organisation', async () => {
    await openFeed({ page: 'feed', orgId: ORIGIN, block: { conversationId: GROUP, blockId: BLOCK } }, missing);
  });

  it('rejects a blank explicit source without reading another organisation', async () => {
    const { feed, calls } = await connectFeed();
    const route = { page: 'feed', orgId: '  ', block: { conversationId: GROUP, blockId: BLOCK } };
    const ctx = { shell: { navigate: vi.fn(), toast: vi.fn(), currentOrgId: OTHER }, route,
      ports: { feed }, state: { sessionIdentity: OWNER }, capabilities: {}, canCall: () => true };
    renderWithNotifications(<OrgDomainProvider source={{ ...UNWIRED_SOURCE, initial: missing }}>
      {feedModule.pages.feed!(ctx as never)}
    </OrgDomainProvider>);
    expect(screen.getByText('无法识别这条动态的来源组织。')).toBeTruthy();
    expect(calls).toHaveLength(0);
  });

  it('keeps a signed-in recovery on the original organisation even with an empty directory', async () => {
    const { feed, calls } = await connectFeed();
    const snapshot = { ...missing, orgs: [] };
    const route = { page: 'feed', orgId: ORIGIN, block: { conversationId: GROUP, blockId: BLOCK } };
    const ctx = { shell: { navigate: vi.fn(), toast: vi.fn(), currentOrgId: OTHER }, route,
      ports: { feed }, state: { sessionIdentity: OWNER }, capabilities: {}, canCall: () => true };
    renderWithNotifications(<OrgDomainProvider source={{ ...UNWIRED_SOURCE, initial: snapshot }}>
      {feedModule.pages.feed!(ctx as never)}
    </OrgDomainProvider>);
    await waitFor(() => expect(calls.some(call => call.method === 'feed.blocks.recover')).toBe(true));
    for (const call of calls.filter(call => ['feed.blocks.recover', 'feed.blocks.list', 'feed.blocks.get'].includes(call.method))) {
      expect(call.params).toMatchObject({ org: ORIGIN });
    }
  });
});

function chatPorts() {
  const recap = (conversationId: string, to: string) => ({
    kind: 'recap' as const, messageId: BLOCK, blockId: BLOCK, conversationId, from: OWNER, author: OWNER,
    to, message: '原帖', tags: [], intent: 'request' as const, createdAtMs: 1000, origin: {},
    messageClass: 'interaction' as const, published: false,
  });
  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    chatSession: { actor: OWNER, generation: '1' },
    chatSend: {
      storageName: 'isolated', pendingOperationKey: () => null, send: vi.fn(), sendWithKey: vi.fn(),
      recover: async () => ({ status: 'idle', notice: '' }), recoverKey: vi.fn(), clear: vi.fn(),
    },
    chatTargets: async () => [{
      targetKind: 'agent', targetUri: WORKER, actor: WORKER, deliverable: true, status: 'online',
      agentId: 'a.workeraaaaaaaaaaaaaaaaaaaa', displayName: 'Worker',
    }],
    messageRead: {
      conversations: async () => ({
        entries: [{ documentId: DOCUMENT, conversationId: 'dc.one', peer: WORKER, lastMessageAtMs: 1000 }],
        groups: [{ conversationId: GROUP, title: '项目群', memberCount: 2, lastMessageAtMs: 1200 }],
        nextCursor: null, recordAvailable: true,
      }),
      query: async () => [],
      history: async () => ({ entries: [recap('dc.one', WORKER)], nextCursor: null, recordAvailable: true }),
      lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    },
    groupChatRead: { history: async () => ({ entries: [recap(GROUP, GROUP)], nextCursor: null }) },
    groupAdmin: {
      getGroup: async conversationId => ({
        conversationId, title: '项目群', createdAtMs: 100, createdBy: OWNER, self: OWNER,
        members: [{ memberId: OWNER, kind: 'user', displayName: 'Owner', manager: true, joinedAtMs: 100, addedBy: OWNER }],
      }),
      createGroup: vi.fn(), addMember: vi.fn(), removeMember: vi.fn(),
    },
  };
  const setPublished = vi.fn(async (value: { conversationId: string; blockId: string; published: boolean }) => ({
    status: 'accepted' as const, value: { ...value, publishedBy: null, publishedAtMs: 1001 },
  }));
  const ports = { recap: { setPublished }, find: vi.fn(async () => DOCUMENT) };
  const navigate = vi.fn<(next: GuiRoute) => void>();
  const moveChat = vi.fn<(next: ChatRoute) => void>();
  const toast = vi.fn<(title: string, action?: NoticeAction) => void>();
  const shell = { navigate, moveChat, toast, currentOrgId: ORIGIN, route: { page: 'chat' } };
  const context = { shell, capabilities, ports, state: createEmptyState(), canCall: () => true, authenticated: true };
  return { context, navigate, moveChat, toast, setPublished };
}

describe('from a conversation entry to the live feed', () => {
  it('passes the group organisation to the feed before resolving a shared reference', async () => {
    const { context, navigate } = chatPorts();
    const route = { page: 'chat', conversationId: GROUP, orgId: ORIGIN } as const;
    const hook = renderHook(() => useChatController({ capabilities: context.capabilities, route, navigate }));
    await waitFor(() => expect(hook.result.current.model.subject?.id).toBe(GROUP));
    act(() => hook.result.current.actions.onOpenReference(RELEASE_REF));
    expect(navigate).toHaveBeenCalledExactlyOnceWith({ page: 'feed', shareLink: RELEASE_REF, orgId: ORIGIN });
  });

  it('keeps the source organisation when selecting another conversation in the group', async () => {
    const { context, navigate } = chatPorts();
    const { connection } = await connectContractMock({ scenario: 'success' });
    const capabilities = { ...context.capabilities, client: connection.client, methodAccess: connection.methodAccess };
    const route = { page: 'chat', conversationId: GROUP, orgId: ORIGIN } as const;
    const hook = renderHook(() => useChatController({ capabilities, route, navigate }));
    await waitFor(() => expect(hook.result.current.actions.tabs?.items.length).toBeGreaterThan(1));
    const child = hook.result.current.actions.tabs!.items[1].id;
    act(() => hook.result.current.actions.tabs!.select(child));
    expect(navigate).toHaveBeenCalledExactlyOnceWith({ page: 'chat', conversationId: child, orgId: ORIGIN });
  });

  it('keeps a direct conversation in scope across new drafts and tab changes', async () => {
    const { context, navigate } = chatPorts();
    const existing: ChatRoute = { page: 'chat', conversationId: DOCUMENT, orgId: ORIGIN };
    const hook = renderHook((route: ChatRoute) => useChatController({
      capabilities: context.capabilities, route, navigate,
    }), { initialProps: existing });
    await waitFor(() => expect(hook.result.current.actions.tabs?.add).toBeTypeOf('function'));
    act(() => hook.result.current.actions.tabs!.add!());
    const draft = navigate.mock.lastCall![0] as ChatRoute;
    expect(draft).toMatchObject({ targetUri: WORKER, draftId: expect.any(String), orgId: ORIGIN });
    hook.rerender(draft);
    await waitFor(() => expect(hook.result.current.actions.tabs?.selected).toBe(draft.draftId));
    act(() => hook.result.current.actions.tabs!.select(DOCUMENT));
    expect(navigate.mock.lastCall![0]).toEqual(existing);
    hook.rerender(existing);
    await waitFor(() => expect(hook.result.current.actions.tabs?.selected).toBe(DOCUMENT));
    act(() => hook.result.current.actions.tabs!.select(draft.draftId!));
    expect(navigate.mock.lastCall![0]).toEqual(draft);
  });

  it.each(['address', 'group'] as const)('retains the %s origin through publication after the switcher changes', async entry => {
    const { context, navigate, moveChat, toast, setPublished } = chatPorts();
    const conversationId = entry === 'group' ? GROUP : DOCUMENT;
    const chat = (route: ChatRoute) => <>{conversationsModule.pages.chat!({ ...context, route } as never)}</>;
    if (entry === 'group') {
      const recents = render(<>{conversationsModule.sidebar!.recents!(context as never)}</>);
      fireEvent.click(await screen.findByRole('button', { name: /项目群/ }));
      recents.unmount();
    } else {
      const address = render(chat({ page: 'chat', targetUri: WORKER, orgId: ORIGIN }));
      await waitFor(() => expect(moveChat).toHaveBeenCalledTimes(1));
      address.unmount();
    }
    const initial = createEmptyState();
    const state = entry === 'group'
      ? appReducer(initial, { type: 'navigate', ...navigate.mock.calls[0][0] })
      : appReducer(initial, { type: 'move-chat', route: moveChat.mock.calls[0][0] });
    expect(state.shell?.lastChat).toMatchObject({ conversationId, orgId: ORIGIN });
    const view = render(chat(state.shell!.lastChat!));
    const card = await screen.findByRole('article', { name: 'Recap' });
    fireEvent.click(await within(card).findByRole('button', { name: '发布到动态' }));
    await waitFor(() => expect(toast).toHaveBeenCalledWith('已发布到动态', expect.objectContaining({ label: '立即查看' })));
    expect(setPublished).toHaveBeenCalledExactlyOnceWith({
      conversationId,
      blockId: BLOCK,
      published: true,
      expectedMessage: '原帖',
      expectedTags: [],
      expectedEditedAtMs: null,
      expectedPublishedAtMs: null,
      expectedPublishedVersionMs: null,
    });
    context.shell.currentOrgId = OTHER;
    toast.mock.lastCall![1]!.onSelect();
    const destination = navigate.mock.lastCall![0];
    expect(destination).toEqual({ page: 'feed', orgId: ORIGIN, block: { conversationId, blockId: BLOCK } });
    fireEvent.click(within(card).getByRole('button', { name: '查看动态' }));
    expect(navigate.mock.lastCall![0]).toEqual(destination);
    view.unmount();
    await openFeed(destination, missing);
  });
});
