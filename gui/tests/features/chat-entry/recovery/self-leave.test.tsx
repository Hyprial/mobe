import { useState } from 'react';
import { DomainError, HttpError, TransportError } from '../../../../src/client';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../../src/app/capabilities';
import type { GeneratedClient } from '../../../../src/client/generated';
import type { ConversationsMembersLeaveResult } from '../../../../src/client/generated/types';
import { ConnectedRecents, GroupPanel, MemberPanelGuard, MembershipGuard, useConversationDirectory, useGroupPanel } from '../../../../src/features/chat';
import { GroupSendController, TabDrafts } from '../../../../src/features/chat-channels';
import { renderWithNotifications } from '../../../support/notify-harness';

type Item = ConversationsMembersLeaveResult['item'];
const id = 'g.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const other = 'g.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const account = 'user:alice';
const target = { conversationId: id, joinId: 'join-1', version: 'v1' };
const member: Item = {
  ...target, account, available: true, organization: '设计组', phase: 'member', operationId: null, needsHelp: false,
};
const waiting: Item = { ...member, available: false, phase: 'waiting', operationId: 'op' };

function session(initial = member, manager = false) {
  let item = initial;
  const watchers = new Set<() => void>();
  const status = vi.fn(async (_params: object) => ({ items: [item], next: null as string | null }));
  const cancel = vi.fn(async (_params: object) => ({ item: item = { ...member, version: 'v2', available: false } }));
  const send = vi.fn(async (_params: object) => ({ item: item = waiting }));
  const leave = Object.assign(send, { status, cancel });
  const detail = {
    conversationId: id, createdBy: 'user:owner', createdAtMs: 1, title: '新同事',
    self: account, canManageMembers: manager, members: [account, 'user:owner'].map(memberId => ({
      memberId, kind: 'user' as const, displayName: memberId, manager: memberId !== account, addedBy: 'user:owner', joinedAtMs: 1,
    })),
  };
  const caps: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    client: { conversations: { members: { leave } } } as unknown as GeneratedClient,
    methodAccess: () => ({ available: true }),
    chatSession: { actor: account, generation: 'one' },
    watchGroupList: listener => { watchers.add(listener); return () => { watchers.delete(listener); }; },
    groupAdmin: { getGroup: async conversationId => ({ ...detail, conversationId }),
      addMember: vi.fn(), removeMember: vi.fn(), createGroup: vi.fn() },
    groupChatRead: { history: async () => ({ entries: [], nextCursor: null }) },
    messageRead: {
      query: async () => [], history: async () => ({ entries: [], nextCursor: null }),
      lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
      conversations: async () => ({
        entries: [], nextCursor: null, recordAvailable: true,
        groups: [id, other].map(conversationId => ({
          conversationId, title: conversationId === id ? '新同事' : '安全讨论', memberCount: 2, lastMessageAtMs: 1,
        })),
      }),
    },
  };
  const publish = (next: Item) => act(() => {
    item = next;
    [...watchers].forEach(listener => listener());
  });
  return { caps, send, cancel, status, publish };
}

const panelPorts = { canCall: () => true, navigate: vi.fn(), openPanel: vi.fn(), notify: vi.fn() };

function Panel({ caps, group = id, close = panelPorts.openPanel }: { caps: GuiCapabilities; group?: string; close?: () => void }) {
  return <MemberPanelGuard capabilities={caps} id={group} onClose={close}>
    <PanelContent caps={caps} group={group} />
  </MemberPanelGuard>;
}

function PanelContent({ caps, group }: { caps: GuiCapabilities; group: string }) {
  const panel = useGroupPanel({
    conversationId: group, capabilities: caps, ports: undefined, canChangeAvatar: false, ...panelPorts,
  });
  return <GroupPanel {...panel} />;
}

function Directory({ caps }: { caps: GuiCapabilities }) {
  const { rows } = useConversationDirectory({ capabilities: caps });
  return <>
    <output aria-label="搜索范围">{rows.map(row => row.title).join('、')}</output>
    <ConnectedRecents capabilities={caps} selectedId={null} onOpen={vi.fn()} />
  </>;
}

const click = async (name: string) => userEvent.click(await screen.findByRole('button', { name }));

it('confirms the admission and the offline consequence, Escape writes nothing and confirmation is pinned', async () => {
  const { caps, send, cancel } = session();
  renderWithNotifications(<Panel caps={caps} />);
  await click('退出群聊');
  const dialog = screen.getByRole('dialog');
  for (const value of ['新同事', '设计组', account, '仍保留组织与私聊', '本机会先停止访问']) {
    expect(dialog).toHaveTextContent(value);
  }
  await userEvent.keyboard('{Escape}');
  expect(send).not.toHaveBeenCalled();
  expect(cancel).not.toHaveBeenCalled();
  await click('退出群聊');
  await click('确认退出');
  expect(send).toHaveBeenCalledTimes(1);
  expect(send.mock.calls[0][0]).toEqual(target);
});

it('never shows old group content from the directory during a pending or a confirmed departure', async () => {
  const { caps, publish, send } = session(waiting);
  renderWithNotifications(<Directory caps={caps} />);
  const button = await screen.findByRole('button', { name: /退出处理中/ });
  expect(button).toHaveTextContent(id);
  expect(screen.getByLabelText('搜索范围')).toHaveTextContent(/^安全讨论$/);
  publish({ ...waiting, phase: 'left', operationId: null });
  await waitFor(() => expect(screen.queryByText('退出处理中')).not.toBeInTheDocument());
  expect(screen.getByLabelText('搜索范围')).toHaveTextContent(/^安全讨论$/);
  expect(send).not.toHaveBeenCalled();
});

it('keeps a way to request departure after the group view expires', async () => {
  const { caps } = session({ ...member, available: false });
  renderWithNotifications(<Directory caps={caps} />);
  expect(await screen.findByRole('button', { name: /暂时无法访问/ })).toHaveTextContent(id);
  expect(screen.getByLabelText('搜索范围')).toHaveTextContent(/^安全讨论$/);
});

function Page({ caps, group = id }: { caps: GuiCapabilities; group?: string }) {
  return <MembershipGuard capabilities={caps} id={group} onBack={vi.fn()}>
    <div>群里原来的内容</div>
    <Panel caps={caps} group={group} />
  </MembershipGuard>;
}

it('keeps an unsent draft private until the same admission and the group directory both recover', async () => {
  const { caps, publish, send } = session();
  const store = new TabDrafts(sessionStorage, 'test-login', false);
  const post = vi.fn();
  const composer = new GroupSendController({ draftStore: store, identity: account, post: { post } });
  const scope = { ...caps, chatDrafts: { owner: 'alice', store } };
  renderWithNotifications(<Page caps={scope} />);
  await screen.findByRole('button', { name: '退出群聊' });
  store.allow([], [target]);
  composer.setDraft(id, 'not submitted');
  composer.setRecapDraft(id, { enabled: true, tags: 'later' });
  store.allow([], []);
  publish({ ...member, available: false });
  expect(await screen.findByText('暂时无法访问')).toBeInTheDocument();
  expect(composer.getSnapshot().drafts[id]).toBeUndefined();
  expect(store.read(['group', id])).toBeUndefined();
  expect(JSON.stringify(sessionStorage)).not.toContain('not submitted');
  store.allow([], [target]);
  composer.restore(id);
  expect(composer.getSnapshot().drafts[id]).toBeUndefined();
  publish(member);
  await screen.findByText('群里原来的内容');
  expect(composer.getSnapshot().drafts[id]).toBe('not submitted');
  expect(composer.getSnapshot().recapDrafts[id]?.tags).toBe('later');
  expect(post).not.toHaveBeenCalled();
  expect(send).not.toHaveBeenCalled();
  store.retire(true);
});

it('does not announce an earlier rejoin when the same membership becomes readable again', async () => {
  const existing: Item = { ...member, phase: 'rejoined', available: false };
  const { caps, publish } = session(existing);
  renderWithNotifications(<Page caps={caps} />);
  await screen.findByText('暂时无法访问');
  publish({ ...existing, available: true });
  await screen.findByText('群里原来的内容');
  expect(screen.queryByText('你已重新加入，之前的退出请求已失效')).toBeNull();
});

it('does not treat a local action in another group as fresh membership evidence', async () => {
  const { caps, send, status } = session();
  const second = { ...member, conversationId: other };
  status.mockResolvedValue({ items: [member, second], next: null });
  let answer!: (value: { item: Item }) => void;
  send.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  const store = new TabDrafts(sessionStorage, 'test-login', false);
  renderWithNotifications(<Page caps={{ ...caps, chatDrafts: { owner: 'alice', store } }} />);
  await screen.findByRole('button', { name: '退出群聊' });
  store.allow([], [target, second]);
  store.save(['group', other], 'still hidden');
  store.allow([], [target]);
  store.allow([], [target, second]);
  await confirm();
  expect(send).toHaveBeenCalledTimes(1);
  expect(store.read(['group', other])).toBeUndefined();
  await act(async () => { answer({ item: waiting }); });
  store.retire(true);
});

it.each(['removed', 'left', 'waiting', 'rejoined'] as const)(
  'forgets a hidden draft after the original membership changes to %s', async phase => {
    const { caps, publish } = session();
    const store = new TabDrafts(sessionStorage, 'test-login', false);
    renderWithNotifications(<Page caps={{ ...caps, chatDrafts: { owner: 'alice', store } }} />);
    await screen.findByRole('button', { name: '退出群聊' });
    store.allow([], [target]);
    store.save(['group', id], 'previous admission');
    publish({ ...member, available: false });
    await screen.findByText('暂时无法访问');
    store.allow([], []);
    const next: Item = { ...member, joinId: 'join-2', version: 'v2', phase: 'rejoined' };
    if (phase !== 'rejoined') {
      publish({ ...waiting, phase });
      await waitFor(() => expect(screen.queryByText('暂时无法访问')).toBeNull());
    }
    publish(next);
    await screen.findByText('群里原来的内容');
    store.allow([], [target]);
    expect(store.read(['group', id])).toBeUndefined();
    expect(JSON.stringify(sessionStorage)).not.toContain('previous admission');
    store.retire(true);
  },
);

it('waits for an available admission after cancelling, even when the roster is unchanged and has no notice', async () => {
  const { caps, cancel, send, status } = session(waiting);
  renderWithNotifications(<Page caps={caps} />);
  const button = await screen.findByRole('button', { name: '取消等待' });
  vi.useFakeTimers();
  try {
    await act(async () => { button.click(); });
    expect(cancel.mock.calls[0][0]).toEqual(target);
    expect(screen.getByText('暂时无法访问')).toBeInTheDocument();
    expect(screen.queryByText('群里原来的内容')).toBeNull();
    status.mockResolvedValue({ items: [{ ...member, version: 'v2' }], next: null });
    await act(() => vi.advanceTimersByTimeAsync(4_000));
    expect(screen.getByText('群里原来的内容')).toBeInTheDocument();
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(send).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
  }
});

const deny = (code = 'DAEMON_UNAVAILABLE') => new DomainError(code, code, undefined, {
  method: 'conversations.members.leave', requestId: 'id', status: 503, dispatch: 'dispatched',
  attempts: 1, catalogDigest: null, startedAt: 0, durationMs: 10,
});

async function confirm() {
  await click('退出群聊');
  await click('确认退出');
}

it('restores the group with a warning on a definite local save failure and submits nothing else', async () => {
  const { caps, send } = session();
  send.mockRejectedValueOnce(deny());
  renderWithNotifications(<Page caps={caps} />);
  await confirm();
  expect((await screen.findAllByText('未能保存退出请求，请重试')).length).toBeGreaterThan(0);
  expect(screen.getByText('群里原来的内容')).toBeInTheDocument();
  expect(screen.queryByText(/本机已停止访问/)).toBeNull();
  expect(send).toHaveBeenCalledTimes(1);
});

it('keeps an unconfirmed local answer hidden across reopening and cancels at the original version', async () => {
  const a = session();
  a.send.mockRejectedValueOnce(new Error('lost'));
  const view = renderWithNotifications(<Page caps={a.caps} />);
  await confirm();
  await click('重新核实');
  expect(a.send).toHaveBeenCalledTimes(1);
  expect(screen.queryByText('群里原来的内容')).toBeNull();
  expect(screen.queryByText(/本机已停止访问/)).toBeNull();
  view.unmount();
  const b = session();
  renderWithNotifications(<Page caps={b.caps} />);
  expect(await screen.findByText('正在核实本机退出进度')).toBeInTheDocument();
  expect(screen.queryByText('群里原来的内容')).toBeNull();
  await click('取消等待');
  expect(b.cancel).toHaveBeenCalledWith(target);
  expect(await screen.findByText('暂时无法访问')).toBeInTheDocument();
  b.publish({ ...member, version: 'v2' });
  expect(await screen.findByText('群里原来的内容')).toBeInTheDocument();
  expect(b.send).not.toHaveBeenCalled();
});

it('never silently resubmits, even after a lost save response and failed status read', async () => {
  const { caps, send, status } = session();
  renderWithNotifications(<Page caps={caps} />);
  await click('退出群聊');
  status.mockRejectedValueOnce(new Error('unreachable'));
  send.mockRejectedValueOnce(new Error('lost'));
  await click('确认退出');
  expect(await screen.findByText('暂时无法读取本机进度，请检查连接。')).toBeInTheDocument();
  expect(screen.queryByText('重试这次退出')).toBeNull();
  expect(screen.queryByText('群里原来的内容')).toBeNull();
  await click('重新核实');
  expect(send).toHaveBeenCalledTimes(1);
  await click('重试这次退出');
  expect(send.mock.calls.map(([args]) => args)).toEqual([target, target]);
  expect(await screen.findByText('本机已停止访问，等待连接后退出')).toBeInTheDocument();
});

it('cannot cancel after sending, reads only on recheck and retries with the supplied operation once', async () => {
  const verifying = { ...waiting, phase: 'verifying', needsHelp: true } as const;
  const { caps, send, cancel, status, publish } = session(verifying);
  renderWithNotifications(<Page caps={caps} />);
  expect(await screen.findByText(/请让群主的管理设备上线/)).toBeInTheDocument();
  expect(screen.queryByText('取消等待')).toBeNull();
  expect(screen.queryByText('重试这次退出')).toBeNull();
  await click('重新核实');
  expect(status.mock.calls.some(([arg]) => 'recheck' in arg && arg.recheck)).toBe(true);
  expect(send).not.toHaveBeenCalled();
  publish({ ...waiting, phase: 'retry' });
  const retry = await screen.findByRole('button', { name: '重试这次退出' });
  send.mockRejectedValueOnce(new Error('lost'));
  act(() => { retry.click(); retry.click(); });
  expect(await screen.findByText('暂时无法确认退出结果，请重新核实。')).toBeInTheDocument();
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith({ ...target, operationId: 'op' });
  publish({ ...waiting, phase: 'removed', operationId: null });
  expect(await screen.findByText('你已被移出该群')).toBeInTheDocument();
  expect(screen.queryByText('已退出群聊')).toBeNull();
  expect(screen.queryByText('重新核实')).toBeNull();
  expect(cancel).not.toHaveBeenCalled();
});

it('closes a stale confirmation when a trusted new admission supersedes it', async () => {
  const { caps, send, publish } = session();
  renderWithNotifications(<Page caps={caps} />);
  await click('退出群聊');
  const old = screen.getByRole('button', { name: '确认退出' });
  publish({ ...member, joinId: 'join-2', version: 'v2', phase: 'rejoined' });
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(await screen.findByText('你已重新加入，之前的退出请求已失效')).toBeInTheDocument();
  old.click();
  expect(send).not.toHaveBeenCalled();
  await confirm();
  expect(send).toHaveBeenCalledWith({ ...target, joinId: 'join-2', version: 'v2' });
});

it('discards the open confirmation when switching sessions, even for the same admission', async () => {
  const first = session();
  const second = session();
  let swap: () => void;
  function Switch() {
    const [caps, set] = useState(first.caps);
    swap = () => set(second.caps);
    return <Page caps={caps} />;
  }
  renderWithNotifications(<Switch />);
  await click('退出群聊');
  act(() => swap());
  expect(await screen.findByRole('button', { name: '退出群聊' })).toBeInTheDocument();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(first.send).not.toHaveBeenCalled();
  expect(second.send).not.toHaveBeenCalled();
});

it('gives old records a reconnect path and paginates past an empty first page', async () => {
  const { caps, status, send, publish } = session({ ...member, available: false, phase: 'unverified',
    joinId: null, version: null, organization: null });
  status.mockResolvedValueOnce({ items: [], next: other });
  renderWithNotifications(<Page caps={caps} />);
  expect(await screen.findByText('请先连接以核实你在这个群的身份')).toBeInTheDocument();
  expect(status.mock.calls[1][0]).toEqual({ after: other, limit: 100 });
  expect(screen.queryByRole('button', { name: '退出群聊' })).toBeNull();
  publish(member);
  expect(await screen.findByRole('button', { name: '退出群聊' })).toBeInTheDocument();
  expect(send).not.toHaveBeenCalled();
});

it.each(['manager', 'agent', 'old client'])('has no exit action for %s', async mode => {
  const { caps, status, send } = session(member, mode === 'manager');
  const actor = mode === 'agent' ? 'agent:b' : account;
  const methodAccess = (name: string) => ({ available: mode !== 'old client' || !name.startsWith('conversations.members.leave') });
  renderWithNotifications(<Panel caps={{ ...caps, chatSession: { actor, generation: 'two' }, methodAccess }} />);
  expect(await screen.findByRole('list', { name: '群聊成员' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '退出群聊' })).toBeNull();
  if (mode !== 'manager') expect(status).not.toHaveBeenCalled();
  expect(send).not.toHaveBeenCalled();
});

it('accepts a fresh rejoin snapshot while a confirmation is still in flight, and ignores its late response', async () => {
  const { caps, send, publish } = session();
  let answer!: (value: { item: Item }) => void;
  send.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  renderWithNotifications(<Page caps={caps} />);
  await confirm();
  expect(screen.queryByText('群里原来的内容')).toBeNull();
  publish({ ...member, phase: 'rejoined', joinId: 'j2', version: 'second' });
  expect(await screen.findByText('你已重新加入，之前的退出请求已失效')).toBeInTheDocument();
  await act(async () => { answer({ item: { ...waiting, phase: 'left', operationId: null } }); });
  expect(screen.queryByText('已退出群聊')).toBeNull();
  expect(screen.getByText('群里原来的内容')).toBeInTheDocument();
  expect(send).toHaveBeenCalledTimes(1);
});

it('stops showing a known remote view until the local status database can be read again', async () => {
  const { caps, send, publish, status } = session();
  renderWithNotifications(<Page caps={caps} />);
  await click('退出群聊');
  status.mockRejectedValueOnce(deny());
  publish(member);
  expect(await screen.findByText('暂时无法读取本机进度，请检查连接。')).toBeInTheDocument();
  expect(screen.queryByText('群里原来的内容')).toBeNull();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByText('已退出群聊')).toBeNull();
  expect(screen.queryByText('取消等待')).toBeNull();
  await click('重新核实');
  expect(await screen.findByText('群里原来的内容')).toBeInTheDocument();
  expect(send).not.toHaveBeenCalled();
});

it('keeps the offline confirmation bound to the same admission if access recovers before the click', async () => {
  const { caps, publish, send } = session({ ...member, available: false });
  renderWithNotifications(<Page caps={caps} />);
  await screen.findByText('暂时无法访问');
  await click('退出群聊');
  publish(member);
  expect(await screen.findByText('群里原来的内容')).toBeInTheDocument();
  expect(screen.getByRole('dialog')).toHaveTextContent(id);
  expect(send).not.toHaveBeenCalled();
  await click('确认退出');
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith(target);
});

it('hides the roster while access is lost but keeps the same admission and its open decision', async () => {
  const { caps, publish, send } = session();
  const close = vi.fn();
  renderWithNotifications(<Panel caps={caps} close={close} />);
  await click('退出群聊');
  publish({ ...member, available: false });
  await waitFor(() => expect(screen.queryByLabelText('群聊成员')).toBeNull());
  expect(close).not.toHaveBeenCalled();
  expect(screen.getByRole('dialog')).toHaveTextContent(account);
  expect(send).not.toHaveBeenCalled();
  publish(member);
  await waitFor(() => expect(screen.getByLabelText('群聊成员')).toBeInTheDocument());
  await click('确认退出');
  await waitFor(() => expect(close).toHaveBeenCalled());
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith(target);
});

it('restores the settings when a short loss of access ends before a decision', async () => {
  const { caps, publish, send } = session();
  const close = vi.fn();
  renderWithNotifications(<Panel caps={caps} close={close} />);
  await screen.findByRole('button', { name: '退出群聊' });
  publish({ ...member, available: false });
  await waitFor(() => expect(screen.queryByRole('list', { name: '群聊成员' })).toBeNull());
  expect(close).not.toHaveBeenCalled();
  expect(screen.queryByRole('dialog')).toBeNull();
  publish(member);
  expect(await screen.findByRole('button', { name: '退出群聊' })).toBeInTheDocument();
  expect(send).not.toHaveBeenCalled();
});

it('reports an explicitly undispatched confirmation and keeps access', async () => {
  const { caps, send } = session();
  const refusal = new HttpError('FORBIDDEN', 'forbidden', 403,
    { ...deny().diagnostics, status: 403, dispatch: 'not-dispatched' });
  send.mockRejectedValueOnce(refusal);
  renderWithNotifications(<Page caps={caps} />);
  await confirm();
  expect((await screen.findAllByText('未能保存退出请求，请重试')).length).toBeGreaterThan(0);
  expect(screen.getByText('群里原来的内容')).toBeInTheDocument();
  expect(send).toHaveBeenCalledTimes(1);
});

it('does not recast an unknown network timeout as an unsaved confirmation', async () => {
  const { caps, send } = session({ ...member, version: 'late-network' });
  send.mockRejectedValueOnce(new TransportError('timeout', 'TIMEOUT', 'timeout',
    { ...deny().diagnostics, status: null, dispatch: 'unknown' }));
  renderWithNotifications(<Page caps={caps} />);
  await confirm();
  await screen.findByText('正在核实本机退出进度');
  expect(screen.queryByText('未能保存退出请求，请重试')).toBeNull();
  expect(screen.queryByText('群里原来的内容')).toBeNull();
  expect(send).toHaveBeenCalledTimes(1);
});

it('does not poll a healthy active membership with a live group watcher', async () => {
  const { caps, status, send, publish } = session();
  vi.useFakeTimers();
  try {
    renderWithNotifications(<Directory caps={caps} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(180_001); });
    expect(status).toHaveBeenCalledTimes(1);
    publish(waiting);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(status).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('button', { name: /退出处理中/ })).toBeInTheDocument();
    expect(send).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
  }
});
