/**
 * Decision record (#2132 R4, 2026-12-24):
 * - The open group says "removed" only when the daemon answers `CONVERSATION_NOT_MEMBER` with `reason: "removed"`.
 *   Every other loss of access keeps the read failure, and so does a group that only left the list.
 * - jsdom evidence with hand-written ports: it proves neither a daemon that gives the reason nor a real browser.
 * - Leaving the list makes the page ask the history once; what it then says is still the history's answer (2026-12-24).
 */
import { useState } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../../src/app/capabilities';
import { DomainError, HttpError } from '../../../../src/client';
import type { GeneratedClient } from '../../../../src/client/generated';
import type { ConversationsMembersLeaveStatusResult } from '../../../../src/client/generated/types';
import { ChatView, useChatController, useRestrictedGroups } from '../../../../src/features/chat';
import { TabDrafts, type GroupChatReadApi, type GroupPostApi, type HistoryPage } from '../../../../src/features/chat-channels';

const OWNER = 'user:u.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const PEER = 'user:u.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const REMOVED = '你已被移出该群，无法继续在群内发言';
const FAILED = '暂时无法访问群聊。';
const diagnostics = {
  method: 'conversations.history', requestId: 'r-1', status: 403, dispatch: 'dispatched' as const,
  catalogDigest: 'd', attempts: 1, startedAt: 1, durationMs: 1,
};
const domain = (code: string, data: unknown) => new DomainError(code, code, data, diagnostics);
const removed = () => domain('CONVERSATION_NOT_MEMBER', { conversationId: GROUP_ID, reason: 'removed' });

const page: HistoryPage = {
  recordAvailable: true, pageCompleteness: 'complete',
  entries: [{
    kind: 'message', messageId: 'm-1', conversationId: GROUP_ID, from: PEER, to: GROUP_ID, intent: 'request',
    createdAtMs: 1000, message: 'shared draft', origin: {}, messageClass: 'interaction',
  }],
  nextCursor: null,
};

function membershipClient(status: () => Promise<ConversationsMembersLeaveStatusResult>, topic?: string) {
  const leave = Object.assign(vi.fn(), { status, cancel: vi.fn() });
  const conversations = [GROUP_ID, ...(topic ? [topic] : [])].map(conversationId => ({
    conversationId, groupId: GROUP_ID, createdBy: PEER, title: conversationId === GROUP_ID ? 'release' : 'topic',
  }));
  return { conversations: {
    members: { leave },
    get: async ({ conversationId }: { conversationId: string }) => ({
      conversationId, groupId: GROUP_ID, createdBy: PEER, self: OWNER,
      members: [{ kind: 'user', memberId: OWNER, joinedAtMs: 1 }],
    }),
    group: { list: async () => ({ groupId: GROUP_ID, conversations }) },
  } } as unknown as GeneratedClient;
}

function setup(phone = false, topic?: string, client?: GeneratedClient) {
  const store = phone ? new TabDrafts(sessionStorage, 'phone', false, true) : undefined;
  if (client) store?.confirmOwner(OWNER);
  else store?.groupAccess(GROUP_ID, 'first', true);
  const state = { listed: true, fail: null as Error | null };
  const history = vi.fn<GroupChatReadApi['history']>(async conversationId => {
    if (state.fail) throw state.fail;
    if (conversationId === GROUP_ID) return page;
    return { ...page, entries: page.entries.map(entry => ({ ...entry, conversationId, to: conversationId })) };
  });
  const post = vi.fn<GroupPostApi['post']>(async ({ conversationId }) => ({
    status: 'accepted', conversationId, messageId: 'sent', operationKey: 'op', duplicate: false, notice: '已提交',
  }));
  let notifyHistory: (kind: 'history' | 'reset' | 'interrupted') => void = () => {};
  const listWatchers = new Set<() => void>();
  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    ...(client && { client, methodAccess: () => ({ available: true }) }),
    chatDrafts: store && { owner: OWNER, store },
    chatTargets: async () => [],
    messageRead: {
      conversations: async () => ({
        entries: [],
        groups: state.listed ? [
          { conversationId: GROUP_ID, title: 'release', memberCount: 3, lastMessageAtMs: 5000 },
          ...(topic ? [{ conversationId: topic, groupId: GROUP_ID, title: 'topic', memberCount: 3, lastMessageAtMs: 5000 }] : []),
        ] : [],
        nextCursor: null, recordAvailable: true,
      }),
      history: async () => ({ entries: [], nextCursor: null }),
      query: async () => [],
      lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    },
    groupChatRead: { history },
    groupPost: { post },
    watchHistory: (_document, notify) => {
      notifyHistory = notify;
      return () => {};
    },
    watchGroupList: notify => {
      listWatchers.add(notify);
      return () => { listWatchers.delete(notify); };
    },
    chatSession: { actor: OWNER, generation: 'g-1' },
  };
  const navigate = vi.fn();
  let show: (route: { conversationId?: string }) => void = () => {};
  function WatchMembership() {
    useRestrictedGroups(capabilities);
    return null;
  }
  function Page() {
    const [route, setRoute] = useState<{ conversationId?: string }>({ conversationId: GROUP_ID });
    show = setRoute;
    const chat = useChatController({ capabilities, route, navigate, openPanel: vi.fn(), draftOrg: 'team' });
    return <>{client && <WatchMembership />}<ChatView {...chat} /></>;
  }
  const view = render(<Page />);
  return {
    state, history, navigate, store, post,
    leavePage: () => act(async () => { view.rerender(<p>通讯录</p>); }),
    returnToPage: () => act(async () => { view.rerender(<Page />); }),
    show: (conversationId?: string) => act(async () => { show({ conversationId }); }),
    historyNotice: () => act(async () => { notifyHistory('reset'); }),
    listNotice: () => act(async () => { for (const notify of listWatchers) notify(); }),
  };
}

const composer = () => screen.queryByRole('textbox', { name: '发消息' });

describe('the open group after the reader was removed', () => {
  async function withTopicDraft() {
    const topic = 'g.5nwm5tv7i6fkxiryphjufinzva';
    const chat = setup(false, topic);
    const click = (name: string) => {
      const button = screen.queryByRole('button', { name });
      fireEvent.click(button ?? screen.getByRole('menuitem', { name }));
    };
    await screen.findByText('shared draft');
    await chat.show(topic);
    await screen.findByText('shared draft');
    fireEvent.change(composer()!, { target: { value: 'topic draft' } });
    await chat.show(GROUP_ID);
    await screen.findByText('shared draft');
    return { chat, click, topic };
  }

  const nextPage: HistoryPage = {
    ...page, entries: [{ ...page.entries[0]!, messageId: 'm-2' }], nextOlderCursor: 'older',
  };

  it.each(['closed checks', 'refresh in progress'])('records a readable page before a late removal: %s', async order => {
    const { chat, click, topic } = await withTopicDraft();
    let deny!: () => void;
    chat.history.mockImplementationOnce(() => new Promise((_, reject) => { deny = () => reject(removed()); }));
    click('消息操作');
    click('消息详情');
    click('重新核实');
    click('关闭对话框');
    fireEvent.change(composer()!, { target: { value: 'root draft' } });
    let resolve!: (value: HistoryPage) => void;
    const pending = new Promise<HistoryPage>(done => { resolve = done; });
    if (order === 'closed checks') {
      chat.history.mockReturnValueOnce(pending);
      click('消息操作');
      click('消息详情');
      click('重新核实');
      click('关闭对话框');
      const before = chat.history.mock.calls.length;
      await act(async () => resolve(nextPage));
      expect(chat.history).toHaveBeenCalledTimes(before);
    } else {
      chat.history.mockResolvedValueOnce(nextPage).mockReturnValueOnce(pending);
      await chat.historyNotice();
      expect(chat.history).toHaveBeenLastCalledWith(GROUP_ID, 'older', 'older');
    }
    const count = chat.history.mock.calls.length;
    await act(async () => deny());
    expect(chat.history).toHaveBeenCalledTimes(count);
    if (order === 'refresh in progress') await act(async () => resolve(page));
    expect(composer()).toHaveValue('root draft');
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
    await chat.show(topic);
    await screen.findByText('shared draft');
    expect(composer()).toHaveValue('topic draft');
  });

  it.each(['details', 'refresh'])('honors removal on the page requested after a newer success: %s', async order => {
    const { chat, click, topic } = await withTopicDraft();
    fireEvent.change(composer()!, { target: { value: 'root draft' } });
    let resolve!: (value: HistoryPage) => void;
    chat.history.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
    if (order === 'details') {
      click('消息操作');
      click('消息详情');
      click('重新核实');
      await chat.historyNotice();
    } else {
      await chat.historyNotice();
      click('消息操作');
      click('消息详情');
      click('重新核实');
      await screen.findByText('已写入原对话');
    }
    chat.state.fail = removed();
    await act(async () => resolve(nextPage));
    expect(chat.history).toHaveBeenCalledWith(GROUP_ID, 'older', 'older');
    expect(await screen.findByText(REMOVED)).toBeVisible();
    expect(composer()).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
    chat.state.fail = null;
    await chat.listNotice();
    await screen.findByText('shared draft');
    expect(composer()).toHaveValue('');
    await chat.show(topic);
    await screen.findByText('shared draft');
    expect(composer()).toHaveValue('');
  });

  it.each(['reopen', 'refresh', 'older refresh'])('keeps details and both drafts after a newer success: %s', async order => {
    const { chat, click, topic } = await withTopicDraft();
    let deny!: () => void;
    chat.history.mockImplementationOnce(() => new Promise((_, reject) => { deny = () => reject(removed()); }));
    if (order === 'older refresh') await chat.historyNotice();
    else {
      click('消息操作');
      click('消息详情');
      click('重新核实');
      if (order === 'reopen') click('关闭对话框');
    }
    expect(deny).toBeDefined();
    fireEvent.change(screen.getByRole('textbox', { name: '发消息', hidden: true }), { target: { value: 'new root draft' } });
    if (order === 'refresh') await chat.historyNotice();
    else {
      click('消息操作');
      click('消息详情');
      click('重新核实');
      await screen.findByText('已写入原对话');
    }
    const count = chat.history.mock.calls.length;
    await act(async () => deny());
    expect(chat.history).toHaveBeenCalledTimes(count);
    expect(screen.getByRole('dialog', { name: '消息详情' })).toBeVisible();
    expect(screen.getByRole('button', { name: '重新核实' })).toBeEnabled();
    click('关闭对话框');
    expect(screen.getByText('shared draft')).toBeVisible();
    expect(composer()).toHaveValue('new root draft');
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
    await chat.show(topic);
    await screen.findByText('shared draft');
    expect(composer()).toHaveValue('topic draft');
  });

  it.each(['timeout', 'syncing', 'local'])('still honors removal after a newer incomplete read: %s', async kind => {
    const chat = setup();
    await screen.findByText('shared draft');
    fireEvent.change(composer()!, { target: { value: 'remove me' } });
    let deny!: () => void;
    chat.history.mockImplementationOnce(() => new Promise((_, reject) => { deny = () => reject(removed()); }));
    fireEvent.click(screen.getByRole('button', { name: '消息操作' }));
    fireEvent.click(screen.getByRole('menuitem', { name: '消息详情' }));
    fireEvent.click(screen.getByRole('button', { name: '重新核实' }));
    fireEvent.click(screen.getByRole('button', { name: '关闭对话框' }));
    if (kind === 'timeout') chat.history.mockRejectedValueOnce(domain('REQUEST_TIMEOUT', {}));
    else chat.history.mockResolvedValueOnce(kind === 'syncing'
      ? { ...page, pageCompleteness: 'syncing' }
      : { ...page, recordAvailable: false });
    await chat.historyNotice();
    chat.state.fail = removed();
    await act(async () => deny());
    expect(await screen.findByText(REMOVED)).toBeVisible();
    expect(composer()).toBeNull();
    chat.state.fail = null;
    await chat.listNotice();
    await screen.findByText('shared draft');
    expect(composer()).toHaveValue('');
  });

  it('says so, takes the composer away and leads to the contacts', async () => {
    const chat = setup();
    expect(await screen.findByText('shared draft')).toBeVisible();
    expect(composer()).not.toBeNull();
    chat.state.fail = removed();
    await chat.historyNotice();
    expect(await screen.findByText(REMOVED)).toBeVisible();
    expect(screen.getByText('你仍是组织成员。')).toBeVisible();
    expect(composer()).toBeNull();
    expect(screen.queryByText(FAILED)).toBeNull();
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '组织通讯录' }));
    expect(chat.navigate).toHaveBeenLastCalledWith({ page: 'contacts' });
  });

  it('stays on the group when the list drops it before the history answers', async () => {
    const chat = setup();
    expect(await screen.findByText('shared draft')).toBeVisible();
    chat.state.listed = false;
    await chat.listNotice();
    await waitFor(() => expect(screen.getByRole('heading', { name: 'release', level: 1 })).toBeInTheDocument());
    chat.state.fail = removed();
    await chat.historyNotice();
    expect(await screen.findByText(REMOVED)).toBeVisible();
    expect(screen.getByRole('heading', { name: 'release', level: 1 })).toBeInTheDocument();
  });

  it('learns it after a time without access', async () => {
    const chat = setup();
    expect(await screen.findByText('shared draft')).toBeVisible();
    chat.state.listed = false;
    chat.state.fail = domain('CONVERSATION_NOT_FOUND', { conversationId: GROUP_ID });
    await chat.historyNotice();
    expect(await screen.findByText(FAILED)).toBeVisible();
    expect(screen.queryByText(REMOVED)).toBeNull();
    chat.state.fail = removed();
    await chat.listNotice();
    expect(await screen.findByText(REMOVED)).toBeVisible();
  });

  it.each([false, true])('forgets a removed group before history returns ahead of membership (phone %s)', async phone => {
    const chat = setup(phone);
    await screen.findByText('shared draft');
    fireEvent.change(composer()!, { target: { value: '移除前的输入' } });
    expect(composer()).toHaveValue('移除前的输入');
    if (phone) expect(chat.store?.read(['group', GROUP_ID])?.text).toBe('移除前的输入');
    chat.state.fail = removed();
    await chat.historyNotice();
    expect(await screen.findByText(REMOVED)).toBeVisible();
    chat.state.fail = null;
    await chat.listNotice();
    await screen.findByText('shared draft');
    expect(composer()).toHaveValue('');
    expect(chat.store?.read(['group', GROUP_ID])).toBeUndefined();
    if (chat.store) {
      await act(async () => chat.store?.groupAccess(GROUP_ID, 'second', true));
      expect(composer()).toHaveValue('');
      fireEvent.change(composer()!, { target: { value: '重新入群后' } });
      await waitFor(() => expect(chat.store?.read(['group', GROUP_ID])?.text).toBe('重新入群后'));
    }
  });

  it.each([false, true])('clears the root if the first read of another topic reports removal (phone %s)', async phone => {
    const topic = 'g.5nwm5tv7i6fkxiryphjufinzva';
    const chat = setup(phone, topic);
    await screen.findByText('shared draft');
    fireEvent.change(composer()!, { target: { value: '原群留稿' } });
    expect(composer()).toHaveValue('原群留稿');
    chat.state.fail = domain('CONVERSATION_NOT_MEMBER', { conversationId: topic, reason: 'removed' });
    await chat.show(topic);
    expect(await screen.findByText(REMOVED)).toBeVisible();
    chat.state.fail = null;
    await chat.show(GROUP_ID);
    await screen.findByText('shared draft');
    expect(composer()).toHaveValue('');
    expect(chat.store?.read(['group', GROUP_ID])).toBeUndefined();
  });

  it.each([
    ['answer', 'root'], ['answer', 'topic'], ['failure', 'root'], ['failure', 'topic'],
  ])('ignores a delayed membership %s after removal from the %s', async (outcome, kind) => {
    const topic = kind === 'topic' ? 'g.5nwm5tv7i6fkxiryphjufinzva' : undefined;
    const selected = topic ?? GROUP_ID;
    const admission = (joinId: string): ConversationsMembersLeaveStatusResult => ({
      items: [{
        conversationId: GROUP_ID, account: OWNER, organization: 'team', joinId, version: joinId,
        available: true, phase: joinId === 'first' ? 'member' : 'rejoined', needsHelp: false, operationId: null,
      }],
      next: null,
    });
    let finishOld!: (value: ConversationsMembersLeaveStatusResult) => void;
    let failOld!: (error: Error) => void;
    let finishNew!: (value: ConversationsMembersLeaveStatusResult) => void;
    const fresh = new Promise<ConversationsMembersLeaveStatusResult>(resolve => { finishNew = resolve; });
    const status = vi.fn(() => fresh).mockResolvedValueOnce(admission('first'))
      .mockImplementationOnce(() => new Promise((resolve, reject) => { finishOld = resolve; failOld = reject; }));
    const chat = setup(true, topic, membershipClient(status, topic));
    await screen.findByText('shared draft');
    if (topic) await chat.show(topic);
    fireEvent.change(composer()!, { target: { value: '移除前的输入' } });
    await waitFor(() => expect(chat.store?.read(['group', selected])?.text).toBe('移除前的输入'));
    await chat.listNotice();
    expect(status).toHaveBeenCalledTimes(2);
    chat.state.fail = domain('CONVERSATION_NOT_MEMBER', { conversationId: selected, reason: 'removed' });
    await chat.historyNotice();
    expect(await screen.findByText(REMOVED)).toBeVisible();
    chat.state.fail = null;
    await chat.listNotice();
    await screen.findByText('shared draft');
    expect(composer()).toHaveValue('');
    if (outcome === 'answer') await act(async () => { finishOld(admission('first')); });
    const message = '重入后等待核实的新输入';
    fireEvent.change(composer()!, { target: { value: message } });
    await act(async () => { fireEvent.keyDown(composer()!, { key: 'Enter' }); });
    expect(chat.post).not.toHaveBeenCalled();
    expect(chat.store?.read(['group', selected])).toBeUndefined();
    await act(async () => { finishNew(admission('second')); });
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
    if (outcome === 'failure') await act(async () => { failOld(new Error('late error')); });
    expect(composer()).toHaveValue(message);
    expect(chat.store?.read(['group', selected])?.text).toBe(message);
    expect(chat.post).not.toHaveBeenCalled();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    expect(chat.post).toHaveBeenCalledTimes(1);
    expect(chat.post).toHaveBeenCalledWith({ conversationId: selected, message });
  });

  it('keeps the draft when a missing history gives no evidence of removal', async () => {
    const chat = setup(true);
    await screen.findByText('shared draft');
    fireEvent.change(composer()!, { target: { value: '暂时离线' } });
    chat.state.fail = domain('CONVERSATION_NOT_FOUND', { conversationId: GROUP_ID });
    await chat.historyNotice();
    expect(await screen.findByText(FAILED)).toBeVisible();
    chat.state.fail = null;
    await chat.listNotice();
    await screen.findByText('shared draft');
    expect(composer()).toHaveValue('暂时离线');
  });

  it('opens again after the reader was added back', async () => {
    const chat = setup();
    expect(await screen.findByText('shared draft')).toBeVisible();
    chat.state.fail = removed();
    await chat.historyNotice();
    expect(await screen.findByText(REMOVED)).toBeVisible();
    chat.state.fail = null;
    await chat.listNotice();
    expect(await screen.findByText('shared draft')).toBeVisible();
    expect(composer()).not.toBeNull();
  });

  it('says so again after going elsewhere and back once the list dropped the group', async () => {
    const chat = setup();
    expect(await screen.findByText('shared draft')).toBeVisible();
    chat.state.listed = false;
    chat.state.fail = removed();
    await chat.listNotice();
    expect(await screen.findByText(REMOVED)).toBeVisible();
    await waitFor(() => expect(chat.history.mock.calls.length).toBeGreaterThan(1));
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 200)); });
    await chat.show();
    expect(await screen.findByText('选择一个对话')).toBeVisible();
    await chat.show(GROUP_ID);
    expect(await screen.findByText(REMOVED)).toBeVisible();
    expect(screen.getByRole('heading', { name: 'release', level: 1 })).toBeInTheDocument();
  });

  it.each([
    ['the removal', removed(), REMOVED],
    ['the read failure', domain('CONVERSATION_NOT_FOUND', { conversationId: GROUP_ID }), FAILED],
  ])('shows %s again after leaving the chat page and coming back', async (_name, error, text) => {
    const chat = setup();
    expect(await screen.findByText('shared draft')).toBeVisible();
    chat.state.listed = false;
    chat.state.fail = error;
    await chat.listNotice();
    expect(await screen.findByText(text)).toBeVisible();
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 200)); });
    await chat.leavePage();
    expect(screen.queryByText(text)).toBeNull();
    await chat.returnToPage();
    expect(await screen.findByText(text)).toBeVisible();
    expect(composer()).toBeNull();
    chat.state.listed = true;
    chat.state.fail = null;
    await chat.listNotice();
    expect(await screen.findByText('shared draft')).toBeVisible();
  });

  it('keeps the notice and tries again when the first read after being added back fails for now', async () => {
    const chat = setup();
    expect(await screen.findByText('shared draft')).toBeVisible();
    chat.state.fail = removed();
    await chat.historyNotice();
    expect(await screen.findByText(REMOVED)).toBeVisible();
    chat.state.fail = domain('DAEMON_UNAVAILABLE', {});
    const reads = chat.history.mock.calls.length;
    await chat.listNotice();
    await waitFor(() => expect(chat.history.mock.calls.length).toBeGreaterThan(reads));
    expect(screen.getByText(REMOVED)).toBeVisible();
    expect(screen.queryByText(/消息更新失败/)).toBeNull();
    chat.state.fail = null;
    expect(await screen.findByText('shared draft', undefined, { timeout: 4000 })).toBeVisible();
  });

  it('reads once more when the group is listed again after its history still refused', async () => {
    const chat = setup();
    expect(await screen.findByText('shared draft')).toBeVisible();
    chat.state.listed = false;
    chat.state.fail = removed();
    await chat.listNotice();
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 200)); });
    expect(await screen.findByText(REMOVED)).toBeVisible();
    chat.state.listed = true;
    chat.state.fail = null;
    chat.history.mockImplementationOnce(async () => { throw removed(); });
    await chat.listNotice();
    expect(await screen.findByText('shared draft')).toBeVisible();
    expect(composer()).not.toBeNull();
  });

  it('shows the read failure when the group leaves the list and the daemon gives no reason', async () => {
    const chat = setup();
    expect(await screen.findByText('shared draft')).toBeVisible();
    chat.state.listed = false;
    chat.state.fail = domain('CONVERSATION_NOT_MEMBER', { conversationId: GROUP_ID });
    await chat.listNotice();
    expect(await screen.findByText(FAILED)).toBeVisible();
    expect(composer()).toBeNull();
    expect(screen.queryByText(REMOVED)).toBeNull();
  });

  it.each([
    ['no reason', domain('CONVERSATION_NOT_MEMBER', { conversationId: GROUP_ID })],
    ['another reason', domain('CONVERSATION_NOT_MEMBER', { conversationId: GROUP_ID, reason: 'expired' })],
    ['a refusal without data', new HttpError('CONVERSATION_NOT_MEMBER', 'x', 403, diagnostics)],
    ['a missing group', domain('CONVERSATION_NOT_FOUND', { conversationId: GROUP_ID, reason: 'removed' })],
    ['a lost connection', domain('DAEMON_UNAVAILABLE', { reason: 'removed' })],
  ])('does not claim a removal for %s', async (_name, error) => {
    const chat = setup();
    expect(await screen.findByText('shared draft')).toBeVisible();
    chat.state.fail = error;
    await chat.historyNotice();
    await waitFor(() => expect(chat.history.mock.calls.length).toBeGreaterThan(1));
    expect(await screen.findByText(/暂时无法访问群聊|DAEMON_UNAVAILABLE/)).toBeVisible();
    expect(screen.queryByText(REMOVED)).toBeNull();
  });
});
