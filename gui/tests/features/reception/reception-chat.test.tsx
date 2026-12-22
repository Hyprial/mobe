import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { ChatView, useChatController, type ChatControllerInput } from '../../../src/features/chat';
import { createChatSendApi, type MessageReadApi } from '../../../src/features/chat-channels';
import { createUnwiredGateway, OrgDomainProvider, UNWIRED_SNAPSHOT, type OrgDomainSource } from '../../../src/features/org';

const actor = 'user:visitor';
const id = 'a.' + 'b'.repeat(26);
const peer = 'agent:alice:node:' + id;
const doc = 'c.' + 'c'.repeat(26);
const dc = 'dc.' + 'd'.repeat(26);
const org = 'group-support';
const name = '青禾服务群';
const prompt = '请告诉我群的完整名称';
const offer = '你想加入青禾组织的「青禾服务群」，创建者是 @alice。回复“确认”后提交。';
const ask = '我想进群';
const primary = '请拉我进' + name;
const firstReply = 'e'.repeat(32);
const nextReply = 'f'.repeat(32);
const recipient = { recipient: peer, org };
type Query = { action: string; text?: string; operation?: string; replyId?: string; document?: string; receipt?: string };
type Page = Awaited<ReturnType<MessageReadApi['history']>>;
type Config = {
  frames?: (() => void)[];
  multi?: boolean;
  self?: boolean;
  partial?: boolean;
  unavailable?: boolean;
  old?: boolean;
  empty?: boolean;
  missing?: boolean;
  malformed?: boolean;
  fault?: 'unknown' | 'throw' | 'invalid' | 'ordinary';
  document?: string;
  clock?: number;
  join?: boolean;
  separate?: boolean;
  interrupted?: boolean;
  waitConfirm?: Promise<void>;
  waitLookup?: Promise<void>;
  lookup?: string;
  waitDisplay?: Promise<void>;
  waitSend?: Promise<void>;
  failQuestion?: boolean;
};

function Chat({ frames, ...props }: ChatControllerInput & Pick<Config, 'frames'>) {
  const view = useChatController(props);
  if (!frames || !view.actions.onLatestVisible) return <ChatView {...view} />;
  frames.push(view.actions.onLatestVisible);
  return <ChatView {...view} actions={{ ...view.actions, onLatestVisible: undefined }} />;
}

function fixture(config: Config = {}) {
  const who = config.self ? 'user:alice' : actor;
  const scope = config.multi ? [org, 'other'] : [org];
  const directory = { id, name: '小青', ownerLabel: 'user:alice', machineLabel: 'node',
    runState: 'unknown' as const, orgIds: [org], chatTargetId: peer };
  const source: OrgDomainSource = {
    initial: { ...UNWIRED_SNAPSHOT, currentOrgId: org, status: 'ready',
      orgs: scope.map(key => ({ id: key, name: '青禾组织', spaceId: 's1', kind: 'work', role: 'member',
        lifecycle: 'active', authorityDevice: false, ownerLabel: null, deviceCount: 2, parentId: null, tailnetId: 'desk' })),
      orgAgentDirectory: { [org]: [directory], other: [directory] },
      orgAgentDirectoryStatus: { [org]: config.unavailable ? 'unavailable' : config.partial ? 'partial' : 'ok', other: 'ok' } },
    createGateway: () => createUnwiredGateway(),
  };
  const history: Page['entries'] = [];
  const at = Date.now() - 2000;
  function add(mine: boolean, text: string, messageId: string) {
    history.push({ from: mine ? who : peer, to: mine ? peer : who, kind: 'message', message: text,
      conversationId: dc, messageId, intent: mine ? 'request' : 'reply', origin: {}, createdAtMs: at + history.length * 10 });
  }
  let lookup = config.lookup ?? 'none';
  const receive = vi.fn(async (params: Query) => {
    const { action, text, operation: op, replyId } = params;
    if (action === 'result') {
      const value = lookup;
      await config.waitLookup;
      if (value === 'throw') throw new Error('private diagnostic');
      return { ok: true, phase: value, ...(value === 'consumed' ? { groupId: 'g.' + 'q'.repeat(26) } : {}) };
    }
    if (action === 'forget') return { ok: true, phase: 'forgotten' };
    if (action === 'displayed') {
      await config.waitDisplay;
      return { ok: true, phase: 'displayed' };
    }
    await config.waitSend;
    if (config.failQuestion) throw new Error('private diagnostic');
    if (config.fault === 'ordinary') return { ok: true, phase: 'ordinary' };
    const base = { ok: true, messageId: op, conversationId: dc, document: config.document ?? doc };
    if (text === '确认' || text === '确认加入') {
      await config.waitConfirm;
      if (config.fault === 'throw') throw new Error('private diagnostic');
      if (config.fault === 'invalid') return { ok: true, phase: 'invalid' };
      if (config.fault !== 'unknown') add(true, text, op!);
      lookup = config.fault ?? 'pending';
      return { ...base, phase: lookup, replyId };
    }
    const phase = text === ask ? 'prompt' : text === '取消' ? 'canceled' : 'offered';
    const reply = replyId ? nextReply : firstReply;
    add(true, text!, op!);
    if (!config.missing) add(false, phase === 'prompt' ? prompt : phase === 'canceled' ? '已取消。' : offer, reply);
    if (config.interrupted) add(false, '今天要开会吗？', '3'.repeat(32));
    if (config.malformed) history.at(-1)!.editedAtMs = Date.now();
    return { ...base, phase, replyId: reply, expiresAt: Date.now() + (config.clock ?? 300_000) };
  });
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({ entries: config.empty && !history.length ? []
      : [{ documentId: doc, conversationId: config.separate ? 'standalone' : dc, peer, lastMessageAtMs: at + history.length * 10 }],
      groups: [], nextCursor: null, recordAvailable: true }),
    history: async () => ({ entries: [...history], nextCursor: null, recordAvailable: true, pageCompleteness: 'complete' }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const ordinaryId = config.separate ? 'standalone' : dc;
  const send = vi.fn(async (params: { idempotencyKey: string }) => ({
    ok: true, operationId: params.idempotencyKey, messageId: 'ordinary', conversationId: ordinaryId,
    deliveries: [{ target: peer, messageId: 'ordinary', conversationId: ordinaryId }],
  }));
  const caps: GuiCapabilities = {
    ...createWebGuiCapabilities(), messageRead: read,
    chatSession: { actor: who, generation: 'one' },
    chatTargets: async kind => kind === 'agent' ? [{ targetKind: 'agent', targetUri: peer, agentId: id,
      orgs: scope, actor: peer, displayName: '小青', deliverable: true, status: 'online' }] : [],
    chatSend: createChatSendApi({ send: send as never, keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }) }),
    groupAdmin: { reception: config.old ? undefined : receive } as unknown as GuiCapabilities['groupAdmin'],
  };
  const navigate = vi.fn();
  const view = (route: ChatControllerInput['route'] = config.empty ? { targetUri: peer } : { conversationId: doc }) =>
    <OrgDomainProvider source={source}><Chat frames={config.frames} capabilities={caps} route={route} navigate={navigate} /></OrgDomainProvider>;
  const requests = (action: string) => receive.mock.calls.map(([q]) => q).filter(q => q.action === action);
  return { view, requests, send, add, navigate, caps, setStatus: (value: string) => { lookup = value; } };
}

async function type(text: string) {
  const area = await screen.findByRole('textbox');
  fireEvent.change(area, { target: { value: text } });
  return area;
}

async function post(text: string) {
  const area = await type(text);
  fireEvent.keyDown(area, { key: 'Enter', code: 'Enter' });
}

describe('the verified private chat turn', () => {
  it('asks for a title, shows the exact originals, then submits a fresh confirmation only once', async () => {
    const { view, requests, send, setStatus } = fixture();
    render(view());
    await post(ask);
    await screen.findByText(prompt);
    await waitFor(() => expect(requests('displayed')).toEqual([{ ...recipient, action: 'displayed', replyId: firstReply, document: doc }]));
    await post(name);
    await screen.findByText(offer);
    await waitFor(() => expect(requests('displayed')).toHaveLength(2));
    const expected = { ...recipient, action: 'send', operation: expect.stringMatching(/^[0-9a-f]{32}$/) };
    expect(requests('send')).toEqual([{ ...expected, text: ask }, { ...expected, text: name, document: doc, replyId: firstReply }]);
    const area = await type('确认加入');
    fireEvent.keyDown(area, { key: 'Enter' });
    fireEvent.keyDown(area, { key: 'Enter' });
    await screen.findByText(/等待创建者审批/);
    expect(requests('send')).toEqual([expect.anything(), expect.anything(),
      { ...expected, text: '确认加入', document: doc, replyId: nextReply }]);
    expect(new Set(requests('send').map(q => q.operation)).size).toBe(3);
    expect(send).not.toHaveBeenCalled();
    setStatus('approved');
    fireEvent.click(screen.getByRole('button', { name: '核对申请进度' }));
    await screen.findByText(/创建者已批准.*尚未加入/);
    expect(requests('result').at(-1)).toEqual({ ...recipient, action: 'result', document: doc, replyId: nextReply });
    expect(requests('send')).toHaveLength(3);
  });

  it.each(['ordinary', 'offered'] as const)('asks the daemon for a scoped check on partial listings (%s)', async outcome => {
    const { view, requests, send } = fixture({ partial: true, fault: outcome === 'ordinary' ? 'ordinary' : undefined });
    render(view());
    await post(primary);
    await waitFor(() => expect(requests('send')).toHaveLength(1));
    if (outcome === 'ordinary') {
      await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
      expect(requests('displayed')).toHaveLength(0);
    } else {
      await screen.findByText(offer);
      await waitFor(() => expect(requests('displayed')).toHaveLength(1));
      expect(send).not.toHaveBeenCalled();
    }
  });

  it.each([{ old: true }, { self: true }, { separate: true }, { unavailable: true }, { multi: true }])(
    'preserves ordinary chat on an ineligible or ambiguous connection %o', async options => {
      const { view, requests, send } = fixture(options);
      render(view());
      await post(ask);
      await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
      expect(requests('send')).toHaveLength(0);
    });

  it('uses ordinary sending only after an explicit ordinary outcome for an unpublished peer', async () => {
    const { view, requests, send } = fixture({ fault: 'ordinary' });
    render(view());
    await post(primary);
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(requests('send')).toHaveLength(1);
    expect(requests('displayed')).toHaveLength(0);
  });
});

function pause() {
  let resume!: () => void;
  const promise = new Promise<void>(resolve => { resume = resolve; });
  return { promise, resume };
}

async function offered(config: Config = {}) {
  const f = fixture(config);
  const view = render(f.view());
  await post(primary);
  await screen.findByText(offer);
  await waitFor(() => expect(f.requests('displayed')).toHaveLength(1));
  return { ...f, panel: view };
}

describe('boundaries of a private request', () => {
  it('attaches the first turn to the new document and resumes there without losing the reference', async () => {
    const { view, requests, send, navigate, panel } = await offered({ empty: true });
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: doc }));
    panel.rerender(view({ conversationId: doc }));
    await post('确认');
    await screen.findByText(/等待创建者审批/);
    expect(requests('send')[1]).toMatchObject({ replyId: firstReply, document: doc });
    expect(send).not.toHaveBeenCalled();
  });

  it('retains the explicit organisation while creating and selecting private chat tabs', async () => {
    const { view, navigate, requests } = fixture({ multi: true });
    const { rerender } = render(view({ conversationId: doc, orgId: 'other' }));
    const add = await screen.findByRole('button', { name: /与 小青 新建对话$/ });
    fireEvent.click(add);
    expect(navigate).toHaveBeenCalledWith({ page: 'chat', targetUri: peer, draftId: expect.any(String), orgId: 'other' });
    rerender(view(navigate.mock.calls.at(-1)![0]));
    const [original] = await screen.findAllByRole('tab');
    fireEvent.click(original);
    expect(navigate).toHaveBeenLastCalledWith({ page: 'chat', conversationId: doc, orgId: 'other' });
    expect(requests('send')).toHaveLength(0);
  });

  it('allows a deliberate organization but does not fall back to the first for multi-org targets', async () => {
    const { view, requests } = fixture({ multi: true });
    const { rerender } = render(view({ conversationId: doc, orgId: org }));
    await post(primary);
    await screen.findByText(offer);
    await waitFor(() => expect(requests('displayed')).toHaveLength(1));
    rerender(view({ conversationId: doc, orgId: 'other' }));
    await waitFor(() => expect(requests('forget')).toHaveLength(1));
    await post('确认');
    expect(requests('send')).toHaveLength(1);
    expect(requests('forget')[0]).toEqual({ ...recipient, action: 'forget', replyId: firstReply, document: doc });
  });

  it.each(['unknown', 'throw', 'invalid'] as const)('does not silently retry %s or use ordinary chat', async fault => {
    const { requests, send, setStatus } = await offered({ fault });
    await post('确认');
    if (fault !== 'invalid') {
      await screen.findByText(/请先让创建者核对本次申请/);
      expect(screen.queryByText(/private diagnostic/)).toBeNull();
      setStatus('pending');
      fireEvent.click(screen.getByRole('button', { name: '核对申请进度' }));
      await screen.findByText(/等待创建者审批/);
    } else await screen.findByText(/本次核对已失效/);
    expect(requests('send')).toHaveLength(2);
    expect(send).not.toHaveBeenCalled();
  });

  it('checks the prior receipt after reopening but never offers a new confirmation from history', async () => {
    const { view, requests, send, add } = fixture({ lookup: 'pending' });
    add(true, primary, 'a'.repeat(32));
    add(false, offer, firstReply);
    render(view());
    await screen.findByText(/等待创建者审批/);
    await screen.findByText(offer);
    await post('确认');
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(requests('displayed')).toHaveLength(0);
    expect(requests('send')).toHaveLength(0);
    expect(requests('result')).toHaveLength(1);
  });

  it('waits for the display check and discards it on leaving the chat', async () => {
    const delayed = pause();
    const { requests, send, panel } = await offered({ waitDisplay: delayed.promise });
    await post('确认');
    expect(requests('send')).toHaveLength(1);
    panel.unmount();
    await act(async () => delayed.resume());
    expect(send).not.toHaveBeenCalled();
    expect(requests('send')).toHaveLength(1);
    expect(requests('forget')).toHaveLength(1);
  });

  it('never associates an old draft typed before the reply appeared', async () => {
    const delayed = pause();
    const { view, requests, send } = fixture({ waitSend: delayed.promise });
    render(view());
    await post(primary);
    await waitFor(() => expect(requests('send')).toHaveLength(1));
    await type('确认');
    await act(async () => delayed.resume());
    await screen.findByText(offer);
    await waitFor(() => expect(requests('displayed')).toHaveLength(1));
    const input = screen.getByRole('textbox');
    expect(input).toHaveValue('确认');
    fireEvent.keyDown(input, { key: 'Enter' });
    await screen.findByText(/本次核对已失效/);
    expect(send).not.toHaveBeenCalled();
    expect(requests('send')).toHaveLength(1);
  });

  it.each([{ missing: true }, { malformed: true }, { interrupted: true }, { document: 'c.' + 'o'.repeat(26) }])(
    'does not register an unverified or edited original %o', async config => {
      const { view, requests } = fixture(config);
      render(view());
      await post(primary);
      await waitFor(() => expect(requests('send')).toHaveLength(1));
      await waitFor(() => expect(screen.getByRole('textbox')).toHaveValue(''));
      expect(requests('displayed')).toHaveLength(0);
      await post('确认');
      expect(requests('send')).toHaveLength(1);
    });

  it('does not start an application from a quoted or forwarded reply', async () => {
    const { requests, send } = await offered();
    await post('> 确认加入');
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(requests('send')).toHaveLength(1);
    expect(requests('forget')).toHaveLength(1);
  });

  it('clears the context after an explicit cancellation', async () => {
    const { requests, send } = await offered();
    await post('取消');
    await screen.findByText('已取消。');
    expect(requests('send')[1]).toMatchObject({ text: '取消', document: doc, replyId: firstReply });
    await post('确认');
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(requests('send')).toHaveLength(2);
    expect(requests('displayed')).toHaveLength(1);
  });

  it('rejects an expired confirmation, including a draft typed before expiry', async () => {
    const { requests } = await offered({ clock: 250 });
    const area = await type('确认');
    await screen.findByText(/本次核对已失效/);
    fireEvent.keyDown(area, { key: 'Enter' });
    expect(requests('forget')).toHaveLength(1);
    expect(requests('send')).toHaveLength(1);
  });

  it('only reports completion after seeing the group, not the approval', async () => {
    const { setStatus, requests } = await offered();
    await post('确认');
    await screen.findByText(/等待创建者审批/);
    setStatus('consumed');
    fireEvent.click(screen.getByRole('button', { name: '核对申请进度' }));
    await screen.findByText(/尚未在本机列表/);
    expect(requests('send')).toHaveLength(2);
  });

  it('never attaches confirmation to a hidden document', async () => {
    const { view, requests } = fixture();
    render(view());
    const prior = Object.getOwnPropertyDescriptor(document, 'visibilityState');
    try {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      await post(primary);
      expect(requests('send')).toHaveLength(0);
    } finally {
      if (prior) Object.defineProperty(document, 'visibilityState', prior);
      else Reflect.deleteProperty(document, 'visibilityState');
    }
  });
});

describe('out-of-order and stale views', () => {
  it('never registers the reply on a delayed visibility signal from a previous render', async () => {
    const frames: (() => void)[] = [];
    const { view, requests } = fixture({ frames });
    render(view());
    await screen.findByRole('textbox');
    const old = frames.at(-1)!;
    await post(primary);
    await screen.findByText(offer);
    expect(old).toBeTypeOf('function');
    await act(async () => old());
    expect(requests('displayed')).toHaveLength(0);
    await act(async () => frames.at(-1)!());
    expect(requests('displayed')).toHaveLength(1);
  });

  it('does not use a late ordinary decision to send from a view that has gone away', async () => {
    const waiting = pause();
    const { requests, view, send } = fixture({ waitSend: waiting.promise, fault: 'ordinary' });
    const panel = render(view());
    await post(primary);
    await waitFor(() => expect(requests('send')).toHaveLength(1));
    panel.unmount();
    await act(async () => waiting.resume());
    expect(send).not.toHaveBeenCalled();
  });

  it('waits for the original status before accepting a fresh request', async () => {
    const waiting = pause();
    const { view, requests, send } = fixture({ waitLookup: waiting.promise, lookup: 'revoked' });
    render(view());
    await waitFor(() => expect(requests('result')).toHaveLength(1));
    await post(primary);
    await screen.findByText(/请先核对申请进度/);
    expect(requests('send')).toHaveLength(0);
    expect(send).not.toHaveBeenCalled();
    await act(async () => waiting.resume());
    await screen.findByText(/已撤销/);
    expect(requests('send')).toHaveLength(0);
    await post(primary);
    await screen.findByText(offer);
    expect(requests('send')).toHaveLength(1);
  });

  it('offers a lookup if a different tab has submitted since opening this chat', async () => {
    const { view, requests, send, setStatus } = fixture({ failQuestion: true });
    render(view());
    await post(primary);
    await screen.findByText(/未能核实消息是否送达/);
    setStatus('pending');
    fireEvent.click(screen.getByRole('button', { name: '核对申请进度' }));
    await screen.findByText(/等待创建者审批/);
    expect(requests('send')).toHaveLength(1);
    expect(send).not.toHaveBeenCalled();
    expect(screen.queryByText(/private diagnostic/)).toBeNull();
  });

  it('surfaces a failed lookup on reopen and only resumes on a verified empty lookup', async () => {
    const { view, requests, send, setStatus } = fixture({ lookup: 'throw' });
    render(view());
    await screen.findByText(/请先让创建者核对本次申请/);
    expect(screen.queryByText(/private diagnostic/)).toBeNull();
    await post('你好');
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    await post(primary);
    await screen.findByText(/请先核对申请进度/);
    expect(requests('send')).toHaveLength(0);
    expect(send).toHaveBeenCalledTimes(1);
    setStatus('none');
    fireEvent.click(screen.getByRole('button', { name: '核对申请进度' }));
    await waitFor(() => expect(screen.queryByText(/请先让创建者核对本次申请/)).toBeNull());
    expect(requests('result')).toHaveLength(2);
    expect(requests('send')).toHaveLength(0);
    await post(primary);
    await screen.findByText(offer);
    expect(requests('send')).toHaveLength(1);
  });

  it('does not clear an unknown submission on a later missing status after reopening', async () => {
    const { view, requests, send, setStatus } = fixture({ lookup: 'unknown' });
    render(view());
    await screen.findByText(/请先让创建者核对本次申请/);
    setStatus('none');
    fireEvent.click(screen.getByRole('button', { name: '核对申请进度' }));
    await waitFor(() => expect(requests('result')).toHaveLength(2));
    await post(primary);
    await screen.findByText(/请先核对申请进度/);
    expect(requests('send')).toHaveLength(0);
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['unknown', 'throw'] as const)('blocks a second reception turn after %s even when a specific receipt is missing', async fault => {
    const { requests, send, setStatus } = await offered({ fault });
    await post('确认加入');
    await screen.findByText(/请先让创建者核对本次申请/);
    setStatus('none');
    fireEvent.click(screen.getByRole('button', { name: '核对申请进度' }));
    await waitFor(() => expect(requests('result').at(-1)).toMatchObject({ replyId: firstReply, document: doc }));
    await post(ask);
    await screen.findByText(/请先核对申请进度/);
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(ask);
    expect(requests('send')).toHaveLength(2);
    expect(send).not.toHaveBeenCalled();
    setStatus('revoked');
    fireEvent.click(screen.getByRole('button', { name: '核对申请进度' }));
    await screen.findByText(/已撤销/);
    expect(requests('send')).toHaveLength(2);
    await post(ask);
    await screen.findByText(prompt);
    expect(requests('send')).toHaveLength(3);
  });

  it('accepts only one submission during an unresolved approval request', async () => {
    const waiting = pause();
    const { requests, send } = await offered({ waitConfirm: waiting.promise });
    await post('确认');
    await waitFor(() => expect(requests('send')).toHaveLength(2));
    await post('确认加入');
    await act(async () => waiting.resume());
    await screen.findByText(/等待创建者审批/);
    expect(requests('send')).toHaveLength(2);
    expect(send).not.toHaveBeenCalled();
  });

  it('requires a new question when the login generation changes', async () => {
    const { caps, panel, view, requests } = await offered();
    Object.assign(caps, { chatSession: { actor, generation: 'other' } });
    panel.rerender(view());
    await waitFor(() => expect(requests('forget')).toHaveLength(1));
    await post('确认');
    expect(requests('send')).toHaveLength(1);
  });

  it('checks visibility again after the display request but before dispatch', async () => {
    const waiting = pause();
    const { requests } = await offered({ waitDisplay: waiting.promise });
    await post('确认');
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    try {
      await act(async () => waiting.resume());
      expect(requests('send')).toHaveLength(1);
    } finally {
      Reflect.deleteProperty(document, 'visibilityState');
    }
  });
});
