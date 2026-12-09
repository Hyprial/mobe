/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Rewrites the deleted `ChatComposer` tests onto `ChatView` (`gui/src/features/chat/impl/composer/Composer.tsx`)
 *   using `useChatController` (`world()`/`Harness`) and controlled `chatViewModel` projections.
 * - Covers IME composition (`compositionStart`/`compositionEnd`, native `isComposing`/`keyCode: 229`),
 *   `Shift+Enter` newline editing, synchronous in-flight guard against rapid repeat intents, blank-draft blocking,
 *   landing without a target, raw-text preservation across Enter/button/form submit, non-locking no-op callback,
 *   `in-flight`/`unknown`/`definitive-failure` operation isolation, controlled `success` revisions, and `ready` to
 *   `readonly` capability transitions.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { DomainError } from '../../src/client';
import {
  ChatView,
  chatViewModel,
  useChatController,
  type ChatActions,
  type ChatSubjectModel,
} from '../../src/features/chat';
import {
  GROUP_POST_UNKNOWN_NOTICE,
  createChatSendApi,
  type ChatSendParams,
  type ChatSendStorage,
  type GroupPostIntent,
  type GroupPostOutcome,
  type MessageReadApi,
} from '../../src/features/chat-channels';
import type { GuiRoute } from '../../src/state/routes';

const OWNER = 'user:owner';
const WORKER_A = 'agent:owner:node:worker-a';
const WORKER_B = 'agent:owner:node:worker-b';
const SEND_A = 'dc.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const SEND_B = 'dc.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const DOC_A = 'c.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const DOC_B = 'c.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const GROUP_ID = 'g.cccccccccccccccccccccccccc';
const NOW = new Date(2026, 11, 9, 21, 0).getTime();
const RAW_DRAFT = '  原样消息\n第二行  ';

const SUBJECT: ChatSubjectModel = {
  kind: 'direct',
  id: DOC_A,
  title: '研究者',
  avatar: { kind: 'agent', name: '研究者' },
  panel: null,
};

function memory(initial: string | null = null) {
  let value = initial;
  const storage: ChatSendStorage = {
    getItem: () => value,
    setItem: (_name, next) => { value = next; },
    removeItem: () => { value = null; },
  };
  return { storage, read: () => value };
}

interface WorldOptions {
  readonly sendImpl?: (params: ChatSendParams) => Promise<unknown>;
  readonly groupPost?: (intent: GroupPostIntent) => Promise<GroupPostOutcome>;
  readonly withSend?: boolean;
}

function world(options: WorldOptions = {}) {
  const calls = { sent: [] as ChatSendParams[], posts: [] as GroupPostIntent[] };
  const keyStore = memory();
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: [
        { documentId: DOC_A, conversationId: SEND_A, peer: WORKER_A, lastMessageAtMs: NOW },
        { documentId: DOC_B, conversationId: SEND_B, peer: WORKER_B, lastMessageAtMs: NOW - 1000 },
      ],
      groups: [{ conversationId: GROUP_ID, title: '项目群', memberCount: 2, lastMessageAtMs: NOW - 2000 }],
      nextCursor: null,
      recordAvailable: true,
    }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const send = createChatSendApi({
    send: async (params) => {
      calls.sent.push(params);
      if (options.sendImpl) return options.sendImpl(params);
      const convId = params.conversationId ?? SEND_A;
      return {
        ok: true,
        actingPrincipal: OWNER,
        operationId: params.idempotencyKey,
        conversationId: convId,
        messageId: `m-${calls.sent.length}`,
        deliveries: [{ target: params.to[0], messageId: `m-${calls.sent.length}`, accepted: true, queued: false }],
      };
    },
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage: keyStore.storage, randomBytes: () => new Uint8Array(32).fill(7) });

  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatTargets: async () => [
      { targetKind: 'agent', targetUri: WORKER_A, actor: WORKER_A, deliverable: true, displayName: '研究者', status: 'online' },
      { targetKind: 'agent', targetUri: WORKER_B, actor: WORKER_B, deliverable: true, displayName: '编辑', status: 'online' },
    ],
    groupChatRead: {
      history: async () => ({ entries: [], nextCursor: null }),
    },
    groupPost: {
      post: async (intent) => {
        calls.posts.push(intent);
        if (options.groupPost) return options.groupPost(intent);
        return { status: 'accepted', operationKey: 'k'.repeat(43), conversationId: GROUP_ID, messageId: 'g-1', duplicate: false, notice: '已发送' };
      },
    },
    ...(options.withSend === false ? {} : { chatSend: send }),
    chatSession: { actor: OWNER, generation: 'one' },
  };
  return { capabilities, calls };
}

function Harness({
  capabilities,
  route = { conversationId: DOC_A },
  navigate = vi.fn(),
}: {
  readonly capabilities: GuiCapabilities;
  readonly route?: { readonly conversationId?: string; readonly targetUri?: string };
  readonly navigate?: (route: GuiRoute) => void;
}) {
  const chat = useChatController({ capabilities, route, navigate });
  return <ChatView {...chat} />;
}

function input() {
  return screen.getByRole('textbox', { name: '发消息' });
}

function submitForm() {
  fireEvent.submit(screen.getByRole('form', { name: '发送消息' }));
}

describe('ChatView composer through useChatController', () => {
  it('keeps Chinese composition Enter from submitting, including direct form submit', async () => {
    const { capabilities, calls } = world();
    render(<Harness capabilities={capabilities} />);
    const box = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(box, { target: { value: RAW_DRAFT } });

    fireEvent.compositionStart(box);
    fireEvent.keyDown(box, { key: 'Enter' });
    submitForm();
    expect(calls.sent).toHaveLength(0);

    fireEvent.compositionEnd(box);
    fireEvent.keyDown(box, { key: 'Enter' });
    await waitFor(() => expect(calls.sent).toHaveLength(1));
    expect(calls.sent[0]).toMatchObject({ to: [WORKER_A], conversationId: SEND_A, message: RAW_DRAFT });
  });

  it.each([{ isComposing: true }, { keyCode: 229 }])('ignores native IME Enter %j', async (nativeProps) => {
    const { capabilities, calls } = world();
    render(<Harness capabilities={capabilities} />);
    const box = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(box, { target: { value: RAW_DRAFT } });

    fireEvent.keyDown(box, { key: 'Enter', ...nativeProps });
    expect(calls.sent).toHaveLength(0);
    expect(box).toHaveValue(RAW_DRAFT);
  });

  it('leaves Shift+Enter to textarea newline editing', async () => {
    const user = userEvent.setup();
    const { capabilities, calls } = world();
    render(<Harness capabilities={capabilities} />);
    const box = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(box, { target: { value: '第一行' } });

    await user.click(box);
    await user.keyboard('{End}{Shift>}{Enter}{/Shift}');
    expect(box).toHaveValue('第一行\n');
    expect(calls.sent).toHaveLength(0);
  });

  it('uses synchronous controller pending to stop rapid repeat intents', async () => {
    let resolveSend!: (value: unknown) => void;
    const { capabilities, calls } = world({
      sendImpl: () => new Promise((resolve) => { resolveSend = resolve; }),
    });
    render(<Harness capabilities={capabilities} />);
    const box = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(box, { target: { value: RAW_DRAFT } });

    fireEvent.keyDown(box, { key: 'Enter' });
    fireEvent.keyDown(box, { key: 'Enter' });
    submitForm();
    fireEvent.click(screen.getByRole('button', { name: '发送中' }));

    expect(calls.sent).toHaveLength(1);
    expect(box).toHaveValue(RAW_DRAFT);
    expect(screen.getByText('发送中…')).toHaveAttribute('role', 'status');

    await act(async () => {
      resolveSend({
        ok: true,
        actingPrincipal: OWNER,
        operationId: calls.sent[0].idempotencyKey,
        conversationId: SEND_A,
        messageId: 'm-done',
        deliveries: [{ target: WORKER_A, messageId: 'm-done', accepted: true, queued: false }],
      });
    });
    await waitFor(() => expect(box).toHaveValue(''));
  });

  it.each(['', ' \n\t '])('blocks blank draft %j even on direct submit', async (draft) => {
    const { capabilities, calls } = world();
    render(<Harness capabilities={capabilities} />);
    const box = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(box, { target: { value: draft } });

    expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument();
    fireEvent.keyDown(box, { key: 'Enter' });
    submitForm();
    expect(calls.sent).toHaveLength(0);
  });

  it('handles bare landing route without any composer or send intent', async () => {
    const { capabilities, calls } = world();
    render(<Harness capabilities={capabilities} route={{}} />);
    expect(await screen.findByText('选择一个对话')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(calls.sent).toHaveLength(0);
  });

  it('closes the composer with a read-only note when send capability is absent', async () => {
    const { capabilities, calls } = world({ withSend: false });
    render(<Harness capabilities={capabilities} />);
    expect(await screen.findByText('当前连接不能发消息，只能查看。')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument();
    expect(calls.sent).toHaveLength(0);
  });

  it('blocks repeat sends without a retry button when direct or group send enters unknown', async () => {
    const direct = world({
      sendImpl: async () => { throw new Error('socket closed'); },
    });
    const view = render(<Harness capabilities={direct.capabilities} route={{ conversationId: DOC_A }} />);
    const directBox = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(directBox, { target: { value: RAW_DRAFT } });
    fireEvent.keyDown(directBox, { key: 'Enter' });

    expect(await screen.findByRole('button', { name: '查询原消息结果' })).toBeVisible();
    expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument();
    expect(directBox).toHaveValue(RAW_DRAFT);
    fireEvent.keyDown(directBox, { key: 'Enter' });
    submitForm();
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    expect(direct.calls.sent).toHaveLength(1);
    view.unmount();

    const group = world({
      groupPost: async () => ({
        status: 'unknown',
        operationKey: 'k'.repeat(43),
        reason: 'dispatch-unknown',
        notice: GROUP_POST_UNKNOWN_NOTICE,
      }),
    });
    render(<Harness capabilities={group.capabilities} route={{ conversationId: GROUP_ID }} />);
    const groupBox = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(groupBox, { target: { value: RAW_DRAFT } });
    fireEvent.keyDown(groupBox, { key: 'Enter' });

    expect(await screen.findByText(GROUP_POST_UNKNOWN_NOTICE)).toBeVisible();
    expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument();
    expect(groupBox).toHaveValue(RAW_DRAFT);
    fireEvent.keyDown(groupBox, { key: 'Enter' });
    submitForm();
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    expect(group.calls.posts).toHaveLength(1);
  });

  it('preserves draft and shows alert on definitive failure without a retry button', async () => {
    const { capabilities, calls } = world({
      sendImpl: async () => {
        throw new DomainError('AGENT_ADDRESS_RETIRED', 'retired', null, {
          method: 'message.send',
          requestId: 'r-1',
          status: 400,
          dispatch: 'dispatched',
          catalogDigest: 'd',
          attempts: 1,
          startedAt: 1,
          durationMs: 1,
        });
      },
    });
    render(<Harness capabilities={capabilities} />);
    const box = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(box, { target: { value: RAW_DRAFT } });
    fireEvent.keyDown(box, { key: 'Enter' });

    expect(await screen.findByRole('alert')).toHaveTextContent('发送失败');
    expect(box).toHaveValue(RAW_DRAFT);
    expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument();
    expect(calls.sent).toHaveLength(1);
  });

  it('isolates another conversation’s failed operation when switching routes', async () => {
    let failA = true;
    const { capabilities, calls } = world({
      sendImpl: async (params) => {
        if (params.conversationId === SEND_A && failA) {
          throw new DomainError('AGENT_ADDRESS_RETIRED', 'retired', null, {
            method: 'message.send',
            requestId: 'r-a',
            status: 400,
            dispatch: 'dispatched',
            catalogDigest: 'd',
            attempts: 1,
            startedAt: 1,
            durationMs: 1,
          });
        }
        return {
          ok: true,
          actingPrincipal: OWNER,
          operationId: params.idempotencyKey,
          conversationId: params.conversationId,
          messageId: 'm-b',
          deliveries: [{ target: params.to[0], messageId: 'm-b', accepted: true, queued: false }],
        };
      },
    });
    const view = render(<Harness capabilities={capabilities} route={{ conversationId: DOC_A }} />);
    const boxA = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(boxA, { target: { value: '给 A' } });
    fireEvent.keyDown(boxA, { key: 'Enter' });
    expect(await screen.findByRole('alert')).toHaveTextContent('发送失败');

    failA = false;
    view.rerender(<Harness capabilities={capabilities} route={{ conversationId: DOC_B }} />);
    const boxB = await screen.findByRole('textbox', { name: '发消息' });
    await waitFor(() => expect(boxB).toHaveAttribute('placeholder', '给 编辑 发消息'));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    fireEvent.change(boxB, { target: { value: '给 B' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(calls.sent).toHaveLength(2));
    expect(calls.sent[1]).toMatchObject({ to: [WORKER_B], conversationId: SEND_B, message: '给 B' });
  });
});

describe('controlled ChatView composer invariants', () => {
  function controlledActions(overrides: Partial<ChatActions> = {}): ChatActions {
    return { onDraftChange: vi.fn(), onSend: vi.fn(), onOpenReference: vi.fn(), ...overrides };
  }

  it.each(['enter', 'button', 'submit'] as const)('%s sends the original text without clearing the draft', async (method) => {
    const user = userEvent.setup();
    const actions = controlledActions();
    const model = chatViewModel({
      subject: SUBJECT,
      now: NOW,
      composer: 'ready',
      draft: RAW_DRAFT,
      history: { status: 'ready', messages: [] },
    });
    render(<ChatView model={model} actions={actions} />);

    if (method === 'enter') fireEvent.keyDown(input(), { key: 'Enter' });
    if (method === 'button') await user.click(screen.getByRole('button', { name: '发送' }));
    if (method === 'submit') submitForm();

    expect(actions.onSend).toHaveBeenCalledExactlyOnceWith(RAW_DRAFT);
    expect(actions.onDraftChange).not.toHaveBeenCalled();
    expect(input()).toHaveValue(RAW_DRAFT);
  });

  it('does not permanently lock a no-op controller callback', async () => {
    const actions = controlledActions();
    const model = chatViewModel({
      subject: SUBJECT,
      now: NOW,
      composer: 'ready',
      draft: RAW_DRAFT,
      history: { status: 'ready', messages: [] },
    });
    render(<ChatView model={model} actions={actions} />);
    fireEvent.keyDown(input(), { key: 'Enter' });
    await act(async () => {});
    submitForm();
    expect(actions.onSend).toHaveBeenCalledTimes(2);
  });

  it('projects authoritative success without clearing and accepts later controlled revisions', () => {
    const actions = controlledActions();
    const base = {
      subject: SUBJECT,
      now: NOW,
      composer: 'ready' as const,
      history: { status: 'ready' as const, messages: [] },
      operation: { status: 'success' as const },
    };
    const { rerender } = render(<ChatView model={chatViewModel({ ...base, draft: RAW_DRAFT })} actions={actions} />);
    expect(screen.queryByText(/发送中|发送失败|结果未知/)).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(input()).toHaveValue(RAW_DRAFT);

    rerender(<ChatView model={chatViewModel({ ...base, draft: '控制器更新' })} actions={actions} />);
    expect(input()).toHaveValue('控制器更新');
    expect(actions.onDraftChange).not.toHaveBeenCalled();
  });

  it.each([
    ['in-flight', '发送中…', 'status'],
    ['unknown', '结果未知', 'status'],
    ['definitive-failure', '发送失败：明确拒绝', 'alert'],
    ['success', '', null],
  ] as const)('downgrading from ready to readonly retains the %s outcome and removes write controls', (status, label, role) => {
    const actions = controlledActions();
    const base = {
      subject: SUBJECT,
      now: NOW,
      draft: RAW_DRAFT,
      history: { status: 'ready' as const, messages: [] },
      operation: { status, error: status === 'definitive-failure' ? '明确拒绝' : undefined },
    };
    const { rerender } = render(<ChatView model={chatViewModel({ ...base, composer: 'ready' })} actions={actions} />);
    if (role) expect(screen.getByText(label).closest(`[role="${role}"]`)).not.toBeNull();
    else expect(screen.queryByText(/发送中|发送失败|结果未知/)).not.toBeInTheDocument();

    rerender(<ChatView model={chatViewModel({ ...base, composer: 'readonly' })} actions={actions} />);
    if (role) expect(screen.getByText(label).closest(`[role="${role}"]`)).not.toBeNull();
    else expect(screen.queryByText(/发送中|发送失败|结果未知/)).not.toBeInTheDocument();
    expect(screen.getByText('当前连接不能发消息，只能查看。')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument();
    expect(actions.onSend).not.toHaveBeenCalled();
    expect(actions.onDraftChange).not.toHaveBeenCalled();
  });
});
