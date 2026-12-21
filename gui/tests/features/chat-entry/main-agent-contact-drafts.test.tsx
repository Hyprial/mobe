/**
 * Decision record (main-agent line S3a, 2026-12-20; ported from the #1451 home contact draft tests):
 * - The contact quick action moved from the old card dialog into the main Agent's conversation. These tests drive
 *   the same `PersonPicker` through that conversation: typing a contact heading and pressing 发送 opens the picker
 *   automatically, 「给联系人发消息」 opens it by hand. Every privacy and staleness pin from #1451 is kept; the main
 *   Agent never receives the text (`send` is never called for it), and a completed hand-off clears its draft.
 * - The main Agent is a listed session so the conversation also opens when `chat.targets` is not served.
 * - jsdom evidence with injected ports only; proves neither a real daemon nor the Contract Mock runtime.
 */
import { renderWithNotifications } from '../../support/notify-harness';
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react';
import { GuiCapabilitiesProvider, createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { DomainError } from '../../../src/client';
import type { AgentDirectoryRow } from '../../../src/features/agents';
import { ChatView, useChatController, useSharedConnectedChat, type ChatControllerInput } from '../../../src/features/chat';
import { createChatSendApi, type MessageReadApi } from '../../../src/features/chat-channels';
import { OrgDomainProvider, createUnwiredGateway, UNWIRED_SNAPSHOT, type OrgDetail, type OrgDomainSource, type OrgPerson } from '../../../src/features/org';
type ChatRoute = ChatControllerInput['route'];

const OWNER = 'user:owner';
const MAIN = 'agent:owner:node:mobe';
const MAIN_ID = 'a.mainaaaaaaaaaaaaaaaaaaaaaa';
const DOC_MAIN = 'c.mmmmmmmmmmmmmmmmmmmmmmmmmm';
const SEND_ID = 'dc.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const SELF = 'user:u.ou_aaaaaaaaaaaaaaaa';
const LIN = 'user:u.ou_bbbbbbbbbbbbbbbb';
const LI = 'user:u.ou_cccccccccccccccc';
const SPACE = 'paper';

const MAIN_ROW: AgentDirectoryRow & { readonly main: true } = {
  actor: 'mobe', agentId: MAIN_ID, uri: MAIN, displayName: 'mobe', owner: 'owner', host: 'node', provider: null,
  model: null, harness: 'codex', preferredHarness: null, capabilities: [], runState: { runtime: 'online' }, cwd: null,
  homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null, main: true,
};

function person(account: string, displayName: string, chatTargetId?: string, isMe = false): OrgPerson {
  return { id: 'user:' + account, account, displayName, isMe, role: 'member', source: 'orgfs',
    sync: 'synced', machineIds: [], agentIds: [], chatTargetId };
}

function RouteChat({ capabilities, route, navigate }: { capabilities: GuiCapabilities; route: ChatRoute; navigate: (route: unknown) => void }) {
  const chat = useChatController({ capabilities, route, navigate });
  return <ChatView {...chat} />;
}

async function openPeople(input: string, options: { noTargets?: boolean; noSend?: boolean; alias?: boolean; second?: OrgPerson[]; setup?: boolean } = {}) {
  const setting = {
    rows: [person('owner', '本人', SELF, true), person('lin', '小林', LIN)],
    cell: 'c.cc5vdqtv6mwgsdklq47quyrllu', owner: 'owner', authenticated: true,
    issue: undefined as string | undefined,
    targets: [LIN, LI], fail: false, wait: undefined as Promise<void> | undefined,
  };
  const reads = vi.fn();
  const send = vi.fn();
  const login = vi.fn(async () => ({
    owner: setting.owner, ok: true as const, phase: 'serving' as const, authenticated: setting.authenticated,
    userCell: setting.cell ? { cellId: setting.cell, replication: 'pending' as const, localRevision: 0 } : undefined,
  }));
  const lookup = vi.fn(async () => ({ status: 'unknown' as const, reason: 'not-found' as const }));
  const navigate = vi.fn();
  const source: OrgDomainSource = {
    initial: {
      ...UNWIRED_SNAPSHOT, currentOrgId: SPACE, status: 'ready',
      orgs: [{ id: SPACE, name: '校样室', spaceId: 's-paper', kind: 'work', role: 'member', lifecycle: 'active',
        authorityDevice: false, ownerLabel: null, deviceCount: 3, parentId: null, tailnetId: 's' },
      ...options.second ? [{ id: 'extra', name: '工作小组', spaceId: 's-extra', kind: 'work' as const, role: 'member' as const,
        lifecycle: 'active' as const, authorityDevice: false, ownerLabel: null, deviceCount: 2, parentId: null, tailnetId: 'e' }] : []],
    },
    createGateway: store => ({
      ...createUnwiredGateway(),
      async loadOrgDetail(id) {
        reads(id);
        await setting.wait;
        if (setting.fail) throw new Error('org unavailable');
        const detail: OrgDetail = { identityIssue: setting.issue, people: id === SPACE ? setting.rows : options.second!, agents: [], machines: [], files: {}, trash: {}, config: null,
          routes: null, stats: null, spaces: [], updatedAt: null };
        store.update(state => ({ ...state, details: { ...state.details, [id]: detail } }));
        return { kind: 'ok', value: undefined };
      },
    }),
  };
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: [{ documentId: DOC_MAIN, conversationId: 'dc.main', peer: MAIN, lastMessageAtMs: Date.now() }],
      groups: [], nextCursor: null, recordAvailable: true,
    }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    messageRead: read,
    agents: options.setup ? {
      list: async () => [{ ...MAIN_ROW, harness: null, lastHarness: null, runState: { runtime: 'offline' as const } }],
      cellGet: vi.fn(async () => ({ ok: true, snapshot: null, cell: {
        cellId: 'c.example000000000000000003', revision: 1, members: [{ ref: MAIN, role: 'harness' }], params: {},
      } })) as never,
    } : { list: async () => [MAIN_ROW] },
    chatSession: { actor: options.alias ? OWNER : SELF, generation: 'people' },
    ...(options.alias ? { chatLogin: login } : {}),
    chatTargets: options.noTargets ? undefined : async kind => kind === 'agent'
      ? [{ targetKind: 'agent', targetUri: MAIN, actor: MAIN, deliverable: true, agentId: MAIN_ID, displayName: 'mobe' }]
      : [SELF, ...setting.targets].map(uri => ({
        targetKind: 'user', actor: uri, targetUri: uri, deliverable: true, orgs: [SPACE],
        status: uri === SELF ? 'local-inbox' : 'unknown',
      })),
    chatSend: options.noSend ? undefined : createChatSendApi({ send, keyLookup: lookup }),
  };
  const probe = renderHook(() => useSharedConnectedChat(capabilities));
  const view = (value: GuiCapabilities, route: ChatRoute) => <OrgDomainProvider source={source}>
    <GuiCapabilitiesProvider value={value}><RouteChat key={JSON.stringify(route)} capabilities={value} route={route} navigate={navigate} /></GuiCapabilitiesProvider>
  </OrgDomainProvider>;
  const { rerender } = renderWithNotifications(view(capabilities, { conversationId: DOC_MAIN }));
  const enterMain = async (text: string) => {
    await waitFor(() => expect(document.querySelector('[data-main-agent-assist]')).not.toBeNull());
    if (options.noSend || options.setup) return;
    fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: text } });
  };
  await enterMain(input);
  const pick = (label = '发送') => fireEvent.click(screen.getByRole('button', { name: label }));
  const reset = () => rerender(view({ ...capabilities, chatSession: { actor: SELF, generation: 'later' } }, { conversationId: DOC_MAIN }));
  const openChat = () => rerender(view(capabilities, { targetUri: LIN, orgId: SPACE }));
  const openMain = async (text: string) => {
    rerender(view(capabilities, { conversationId: DOC_MAIN }));
    await enterMain(text);
  };
  return { pick, reset, openChat, openMain, reads, navigate, send, lookup, login, chat: probe.result.current!, setting };
}

describe('main Agent contact drafts', () => {
  it('can still open a verified person during AI setup without moving or clearing the hidden draft', async () => {
    const { pick, navigate, chat, send } = await openPeople('', { setup: true });
    await screen.findByRole('button', { name: '给 mobe 选一个 harness' });
    act(() => {
      chat.setDraft(MAIN, '只给主助手的旧问题');
      chat.setRecapDraft(MAIN, { enabled: true, tags: '原草稿标签' });
    });
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    pick('给联系人发消息');
    expect(await screen.findByText('选好联系人后，在私聊里写消息。')).toBeVisible();
    expect(screen.queryByText(/只给主助手的旧问题|原草稿标签/)).toBeNull();
    fireEvent.click(await screen.findByRole('button', { name: /小林.*lin/ }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', orgId: SPACE, targetUri: LIN }));
    expect(chat.getSnapshot().drafts[MAIN]).toBe('只给主助手的旧问题');
    expect(chat.getSnapshot().recapDrafts[MAIN]).toEqual({ enabled: true, tags: '原草稿标签' });
    expect(chat.getSnapshot().drafts[LIN] ?? '').toBe('');
    expect(chat.getSnapshot().recapDrafts[LIN]?.enabled).not.toBe(true);
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['duplicate owner', 'duplicate account', 'duplicate address', 'other organization'] as const)(
    'refuses a conflicting identity across active organizations including %s', async reason => {
      const local = person(reason === 'duplicate owner' ? 'lin' : 'owner', '本人', SELF, true);
      const other = reason === 'duplicate address' ? person('li', '小李', LIN) : person('lin', '小林', LI);
      const second = reason === 'duplicate owner' ? [local] : [local, {
        ...other, sync: reason === 'other organization' ? 'synced' as const : 'syncing' as const,
      }];
      const { pick, navigate, chat, send } = await openPeople('告诉小林：核对', { noTargets: true, second });
      pick();
      await screen.findByText(/组织信息待核对/);
      expect(navigate).not.toHaveBeenCalled();
      expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
      expect(send).not.toHaveBeenCalled();
    },
  );

  it('merges the same verified account and address across active organizations', async () => {
    const second = [person('owner', '本人', SELF, true), person('lin', '小林', LIN)];
    const { pick, navigate, chat, send } = await openPeople('告诉小林：核对', { noTargets: true, second });
    pick();
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    expect(chat.getSnapshot().drafts[LIN]).toBe('核对');
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['cancel', 'close', 'again'])('keeps the staged private draft when a later picker exits via %s', async action => {
    const { pick, openChat, openMain, navigate, send, chat, login } = await openPeople('告诉小林：核对', {
      noTargets: true, alias: action !== 'close',
    });
    send.mockImplementationOnce(async params => ({
      ok: true, operationId: params.idempotencyKey, messageId: 'mine', conversationId: SEND_ID,
      deliveries: [{ target: LIN, messageId: 'mine', conversationId: SEND_ID }],
    }));
    pick();
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    expect(chat.getSnapshot().drafts[MAIN]).toBe('');
    openChat();
    expect(await screen.findByRole('textbox', { name: '发消息' })).toHaveValue('核对');
    await openMain('补充');
    fireEvent.click(screen.getByRole('button', { name: '给联系人发消息' }));
    const dialog = within(await screen.findByRole('dialog'));
    const contact = await dialog.findByRole('button', { name: /小林/ });
    if (action === 'again') {
      fireEvent.click(contact);
      fireEvent.click(await dialog.findByRole('button', { name: '接在原草稿后' }));
      await waitFor(() => expect(navigate).toHaveBeenCalledTimes(2));
      expect(chat.getSnapshot().drafts[MAIN]).toBe('');
    } else {
      fireEvent.click(dialog.getByRole('button', { name: action === 'cancel' ? '返回修改' : '关闭对话框' }));
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
      expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('补充');
      expect(navigate).toHaveBeenCalledTimes(1);
    }
    expect(send).not.toHaveBeenCalled();
    openChat();
    const input = await screen.findByRole('textbox', { name: '发消息' });
    await waitFor(() => expect(input).toHaveValue(action === 'again' ? '核对\n补充' : '核对'));
    fireEvent.change(input, { target: { value: '仍可编辑' } });
    expect(chat.getSnapshot().drafts[LIN]).toBe('仍可编辑');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(send.mock.calls[0][0]).toMatchObject({ to: [LIN], message: '仍可编辑' });
    if (action === 'close') expect(login).not.toHaveBeenCalled();
  });

  it.each([['owner alias', SELF, 'c.cc5vdqtv6mwgsdklq47quyrllu'],
    ['stable subject', 'user:u.00000000-0000-4000-8000-000000000001', 'c.4cnbnvj5pbgxi4rc5enqkcax5q']])(
    'checks the signed-in User Cell independently before selecting and sending for %s', async (_, uid, cellId) => {
      const { pick, openChat, navigate, send, chat, setting, login } = await openPeople('告诉小林：核对', { noTargets: true, alias: true });
      setting.rows[0] = person('owner', '本人', uid, true);
      setting.cell = cellId;
      pick();
      await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
      expect(chat.getSnapshot().drafts[LIN]).toBe('核对');
      expect(login).toHaveBeenCalledTimes(2);
      openChat();
      await screen.findByRole('textbox', { name: '发消息' });
      setting.cell = 'c.zzzzzzzzzzzzzzzzzzzzzzzzzz';
      fireEvent.click(screen.getByRole('button', { name: '发送' }));
      await screen.findByText(/组织信息待核对/);
      expect(login).toHaveBeenCalledTimes(4);
      expect(send).not.toHaveBeenCalled();
      expect(chat.getSnapshot().drafts[LIN]).toBe('核对');
    },
  );

  it.each(['missing', 'unbound', 'wrong-owner', 'wrong-cell', 'logout', 'failed'])(
    'never trusts an owner label by itself if the login evidence is %s', async reason => {
      const { setting, pick, chat, send, navigate, login } = await openPeople('告诉小林：核对', { noTargets: true, alias: true });
      if (reason === 'missing') setting.rows[0] = person('owner', '本人', undefined, true);
      if (reason === 'unbound') setting.cell = '';
      if (reason === 'wrong-owner') setting.owner = 'someone-else';
      if (reason === 'wrong-cell') setting.cell = 'c.4cnbnvj5pbgxi4rc5enqkcax5q';
      if (reason === 'logout') setting.authenticated = false;
      if (reason === 'failed') login.mockRejectedValueOnce(new Error('unavailable'));
      pick();
      await screen.findByText(/组织信息待核对/);
      expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
      expect(navigate).not.toHaveBeenCalled();
      expect(send).not.toHaveBeenCalled();
    },
  );

  it.each(['本人缺失', '本人地址', '同一地址', '同一账号', '未同步', '核验错误', '非规范地址', '空账号', '空名字'])(
    'does not turn an unverified contact into a draft without targets (%s)', async condition => {
      const { setting, pick, navigate, chat, send } = await openPeople('告诉小林：核对', { noTargets: true });
      if (condition === '本人缺失') setting.rows.shift();
      if (condition === '本人地址') setting.rows[0] = person('owner', '本人', LI, true);
      if (condition === '同一地址') setting.rows.push(person('li', '小李', LIN));
      if (condition === '同一账号') setting.rows.push(person('lin', '小李', LI));
      if (condition === '未同步') setting.rows[1] = { ...setting.rows[1], sync: 'syncing' };
      if (condition === '核验错误') setting.issue = '待核实';
      if (condition === '非规范地址') setting.rows[1] = person('lin', '小林', 'user:lin');
      if (condition === '空账号') setting.rows[1] = person(' ', '小林', LIN);
      if (condition === '空名字') setting.rows[1] = person('lin', ' ', LIN);
      pick();
      await screen.findByText(/组织信息待核对/);
      expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
      expect(navigate).not.toHaveBeenCalled();
      expect(send).not.toHaveBeenCalled();
    },
  );

  it.each([
    ['UNSUPPORTED_TARGET', 'dispatched'],
    ['TARGET_UNRESOLVED', 'dispatched'],
    ['TARGET_UNRESOLVED', 'not-dispatched'],
    ['accepted', 'dispatched'],
  ] as const)('checks a contact before sending once and handles %s (%s)', async (code, dispatch) => {
    const { pick, openChat, reads, navigate, send, lookup, chat } = await openPeople('告诉小林：核对', { noTargets: true });
    if (code === 'accepted') {
      send.mockImplementationOnce(async params => ({
        ok: true, operationId: params.idempotencyKey, messageId: 'mine', conversationId: SEND_ID,
        deliveries: [{ target: LIN, messageId: 'mine', conversationId: SEND_ID }],
      }));
    } else {
      send.mockRejectedValueOnce(new DomainError(code, 'refused', null, {
        method: 'message.send', requestId: 'request-9', status: dispatch === 'dispatched' ? 409 : 500, dispatch,
        catalogDigest: null, attempts: 1, startedAt: Date.now(), durationMs: 2,
      }));
    }
    pick();
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    await act(() => chat.send(LIN, '未打开页面'));
    expect(send).not.toHaveBeenCalled();
    openChat();
    const input = await screen.findByRole('textbox', { name: '发消息' });
    expect(input).toHaveValue('核对');
    expect(reads).toHaveBeenCalledTimes(3);
    expect(send).not.toHaveBeenCalled();
    const button = screen.getByRole('button', { name: '发送' });
    fireEvent.click(button);
    fireEvent.click(button);
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(send.mock.calls[0][0]).toMatchObject({ to: [LIN], message: '核对' });
    expect(reads.mock.calls).toEqual([[SPACE], [SPACE], [SPACE], [SPACE]]);
    if (code === 'accepted') await waitFor(() => expect(input).toHaveValue(''));
    else {
      await screen.findByText(/本次未发送/);
      expect(input).toHaveValue('核对');
    }
    expect(lookup).not.toHaveBeenCalled();
    expect(chat.getSnapshot().targets).toEqual([]);
  });

  it.each(['removed', 'failed', 'renamed', 'identity', 'relogin', 'closed', 'edited'])(
    'drops stale contact reads at send time after %s', async reason => {
      const { pick, openChat, reads, navigate, send, chat, setting, reset } = await openPeople('告诉小林：核对', { noTargets: true });
      pick();
      await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
      openChat();
      const input = await screen.findByRole('textbox', { name: '发消息' });
      let resolve!: () => void;
      setting.wait = new Promise<void>(done => { resolve = done; });
      fireEvent.click(screen.getByRole('button', { name: '发送' }));
      await waitFor(() => expect(reads).toHaveBeenCalledTimes(4));
      if (reason === 'removed') setting.rows = setting.rows.slice(0, 1);
      if (reason === 'failed') setting.fail = true;
      if (reason === 'renamed') setting.rows = [setting.rows[0], person('lin', '小王', LIN)];
      if (reason === 'identity') setting.issue = '待核对';
      if (reason === 'relogin') reset();
      if (reason === 'closed') act(() => { chat.close(); });
      if (reason === 'edited') fireEvent.change(input, { target: { value: '变更' } });
      await act(async () => { resolve(); await setting.wait; });
      expect(send).not.toHaveBeenCalled();
      expect(chat.getSnapshot().drafts[LIN]).toBe(reason === 'edited' ? '变更' : '核对');
      if (!['relogin', 'closed', 'edited'].includes(reason)) await screen.findByText(/组织信息待核对/);
    },
  );

  it('opens a verified human draft when targets is not served and never asks an Agent', async () => {
    const { pick, navigate, chat, send, reads } = await openPeople('给小林发消息：核对', { noTargets: true });
    pick();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', orgId: SPACE, targetUri: LIN }));
    expect(reads.mock.calls).toEqual([[SPACE], [SPACE]]);
    expect(chat.getSnapshot().drafts[LIN]).toBe('核对');
    expect(chat.getSnapshot().targets).toEqual([]);
    expect(send).not.toHaveBeenCalled();
  });

  it('offers no contact entry when a named person cannot be messaged', async () => {
    const { navigate, send, reads } = await openPeople('告诉小林：校稿', { noSend: true });
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByRole('button', { name: '给联系人发消息' })).toBeNull();
    expect(reads).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['给小林发消息：', '告诉lin:'])('opens the addressed user directly for %s without an Agent or send', async prefix => {
    const body = '明天十点见：带样张。\n附注：🙂';
    const { pick, navigate, chat, send, reads } = await openPeople(prefix + body);
    pick();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', orgId: SPACE, targetUri: LIN }));
    expect(reads.mock.calls).toEqual([[SPACE], [SPACE]]);
    expect(chat.getSnapshot().drafts[LIN]).toBe(body);
    expect(chat.getSnapshot().drafts[MAIN]).toBe('');
    expect(chat.getSnapshot().entries[LIN]?.conversationId).toBeNull();
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(send).not.toHaveBeenCalled();
  });

  it('disambiguates the same name by verified account and organization', async () => {
    const { setting, pick, navigate, chat, send } = await openPeople('给小林发消息：对稿');
    setting.rows.push(person('li', '小林', LI));
    pick();
    const option = await screen.findByRole('button', { name: /小林.*li · 校样室/ });
    expect(navigate).not.toHaveBeenCalled();
    fireEvent.click(option);
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', orgId: SPACE, targetUri: LI }));
    expect(chat.getSnapshot().drafts[LI]).toBe('对稿');
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['给小林发消息：', '告诉自己：明天', '给小林、小李发消息：明天', '告诉小：查收', '告诉他：明天'])(
    'asks for a person instead of asking an Agent for %s', async text => {
      const { pick, navigate, send } = await openPeople(text);
      pick();
      expect(await screen.findByRole('button', { name: /小林.*lin/ })).toBeInTheDocument();
      expect(navigate).not.toHaveBeenCalled();
      expect(send).not.toHaveBeenCalled();
    },
  );

  it('keeps manual text editable and requires consent before appending it to an existing draft', async () => {
    const { pick, navigate, chat, send, openMain } = await openPeople('请转交：原文');
    await act(() => chat.start());
    act(() => { chat.select(LIN); chat.setDraft(LIN, '原草稿'); });
    await openMain('请转交：原文');
    pick('给联系人发消息');
    fireEvent.click(await screen.findByRole('button', { name: /小林.*lin/ }));
    const append = await screen.findByRole('button', { name: '接在原草稿后' });
    expect(navigate).not.toHaveBeenCalled();
    expect(chat.getSnapshot().drafts[LIN]).toBe('原草稿');
    fireEvent.click(append);
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    expect(chat.getSnapshot().drafts[LIN]).toBe('原草稿\n请转交：原文');
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['removed', 'unverified', 'failed', 'renamed', 'duplicate', 'different self', 'ambiguous account'])('blocks a stale choice after %s', async condition => {
    const { setting, pick, navigate, chat, send } = await openPeople('请转交：原文');
    pick('给联系人发消息');
    const option = await screen.findByRole('button', { name: /小林.*lin/ });
    if (condition === 'removed') setting.targets = [];
    if (condition === 'unverified') setting.rows[1] = person('lin', '小林');
    if (condition === 'failed') setting.fail = true;
    if (condition === 'renamed') setting.rows[1] = person('lin', '小王', LIN);
    if (condition === 'duplicate') setting.targets.push(LIN);
    if (condition === 'different self') setting.rows[0] = person('owner', '本人', LI, true);
    if (condition === 'ambiguous account') setting.rows.push(person('lin', '小林', LI));
    fireEvent.click(option);
    expect(await screen.findByText('未打开私聊')).toBeInTheDocument();
    expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
    expect(navigate).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '返回修改' }));
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('请转交：原文');
  });

  it('keeps an ambiguous original intact on explicit selection', async () => {
    const text = '告诉他：消息里的冒号：别丢';
    const { pick, navigate, chat, send } = await openPeople(text);
    pick('给联系人发消息');
    fireEvent.click(await screen.findByRole('button', { name: /小林.*lin/ }));
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    expect(chat.getSnapshot().drafts[LIN]).toBe(text);
    expect(send).not.toHaveBeenCalled();
  });

  it('does not overwrite tags on a textless recap draft', async () => {
    const { pick, navigate, chat, send, openMain } = await openPeople('告诉小林：明天十点见');
    await act(() => chat.start());
    const recap = { enabled: true, tags: '校样' };
    act(() => { chat.select(LIN); chat.setRecapDraft(LIN, recap); });
    await openMain('告诉小林：明天十点见');
    pick();
    const append = await screen.findByRole('button', { name: '接在原草稿后' });
    expect(navigate).not.toHaveBeenCalled();
    fireEvent.click(append);
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    expect(chat.getSnapshot().drafts[LIN]).toBe('明天十点见');
    expect(chat.getSnapshot().recapDrafts[LIN]).toEqual(recap);
    expect(send).not.toHaveBeenCalled();
  });

  it('cancels a late automatic read on return and retains the input', async () => {
    const { setting, pick, navigate, chat, reads } = await openPeople('给小林发消息：草稿');
    let release!: () => void;
    setting.wait = new Promise(resolve => { release = resolve; });
    pick();
    await waitFor(() => expect(reads).toHaveBeenCalled());
    pick('返回修改');
    await act(async () => { release(); await setting.wait; });
    expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
    expect(navigate).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('给小林发消息：草稿');
  });

  it('ignores a response after the account generation changed', async () => {
    const { setting, pick, navigate, chat, reset, reads } = await openPeople('告诉小林：原文');
    let release!: () => void;
    setting.wait = new Promise(resolve => { release = resolve; });
    pick();
    await waitFor(() => expect(reads).toHaveBeenCalled());
    reset();
    await act(async () => { release(); await setting.wait; });
    expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
    expect(navigate).not.toHaveBeenCalled();
  });
});
