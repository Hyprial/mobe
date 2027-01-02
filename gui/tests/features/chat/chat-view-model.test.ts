/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §5.1, layer A):
 * - Pure view-model functions of the chat view: message rows, time separators, author runs, delivery and the
 *   operation line, `replyLabel` and `mobe://` splitting. They run without React, ports or a daemon.
 */
import {
  chatItems,
  chatViewModel,
  replyLabel,
  splitReferences,
  timeSeparatorLabel,
  type ChatItem,
} from '../../../src/features/chat';
import type { ConversationMessage } from '../../../src/state/gui-view-model';

const NOW = new Date(2026, 11, 9, 21, 0).getTime();

function at(day: number, hour: number, minute: number): string {
  return new Date(2026, 11, day, hour, minute).toISOString();
}

function msg(id: string, author: ConversationMessage['author'], createdAt?: string, extra: Partial<ConversationMessage> = {}): ConversationMessage {
  return { id, targetId: 't', author, text: `text ${id}`, createdAt, ...extra };
}

function kinds(items: readonly ChatItem[]): string[] {
  return items.map(item => item.kind === 'time' ? `time:${item.label}` : `${item.kind}:${item.id}`);
}

describe('time separators', () => {
  it('labels today, yesterday, this year and earlier', () => {
    expect(timeSeparatorLabel(new Date(2026, 11, 9, 20, 40).getTime(), NOW)).toBe('今天 20:40');
    expect(timeSeparatorLabel(new Date(2026, 11, 8, 15, 30).getTime(), NOW)).toBe('昨天 15:30');
    expect(timeSeparatorLabel(new Date(2026, 2, 3, 9, 5).getTime(), NOW)).toBe('3/3 09:05');
    expect(timeSeparatorLabel(new Date(2025, 11, 3, 9, 5).getTime(), NOW)).toBe('2025/12/3 09:05');
  });

  it('opens a run with a separator and starts a new one after five quiet minutes', () => {
    const items = chatItems([
      msg('a', 'user', at(8, 15, 30)),
      msg('b', 'assistant', at(8, 15, 33)),
      msg('c', 'assistant', at(9, 20, 40)),
      msg('d', 'user', at(9, 20, 44)),
    ], { kind: 'direct', now: NOW, peerName: 'Worker' });
    expect(kinds(items)).toEqual(['time:昨天 15:30', 'message:a', 'message:b', 'time:今天 20:40', 'message:c', 'message:d']);
  });

  it('puts no separator on a message without a time', () => {
    expect(kinds(chatItems([msg('a', 'user'), msg('b', 'assistant')], { kind: 'direct', now: NOW, peerName: 'W' })))
      .toEqual(['message:a', 'message:b']);
  });
});

describe('message rows', () => {
  it('marks mine and others and shows a name only on the first of a group run', () => {
    const items = chatItems([
      msg('a', 'assistant', at(9, 20, 0), { authorId: 'a.x', authorName: 'Writer' }),
      msg('b', 'assistant', at(9, 20, 1), { authorId: 'a.x', authorName: 'Writer' }),
      msg('c', 'assistant', at(9, 20, 2), { authorId: 'a.y', authorName: 'Coder' }),
      msg('d', 'user', at(9, 20, 3)),
    ], { kind: 'group', now: NOW, peerName: '项目群' }).filter(item => item.kind === 'message');
    expect(items.map(item => item.kind === 'message' && [item.author, item.authorName, item.showAuthor])).toEqual([
      ['other', 'Writer', true],
      ['other', 'Writer', false],
      ['other', 'Coder', true],
      ['me', '我', false],
    ]);
  });

  it('names the peer in a direct chat and never shows the name line', () => {
    const [row] = chatItems([msg('a', 'assistant')], { kind: 'direct', now: NOW, peerName: 'Worker' });
    expect(row).toMatchObject({ kind: 'message', author: 'other', authorName: 'Worker', showAuthor: false });
  });

  it('turns membership events and system rows into event lines', () => {
    const items = chatItems([
      msg('a', 'system', undefined, { text: 'Writer 加入了群聊', membershipEvent: true }),
    ], { kind: 'group', now: NOW, peerName: '群' });
    expect(items).toEqual([{ kind: 'event', id: 'a', text: 'Writer 加入了群聊' }]);
  });

  it('keeps device receipts separate from send state, other authors, groups and assistant messages', () => {
    const targetId = 'user:u.ou_aaaaaaaaaaaaaaaa';
    const context = { kind: 'direct' as const, now: NOW, peerName: 'Peer' };
    const mine = msg('one', 'user', undefined, { targetId, deliveryReceipt: 'delivered' });
    const rows = chatItems([
      mine, { ...mine, id: 'two', deliveryReceipt: undefined, delivery: 'sent' },
      { ...mine, id: 'pending', delivery: 'pending' }, { ...mine, id: 'failed', delivery: 'failed' },
      { ...mine, id: 'unknown', delivery: 'unknown' }, { ...mine, id: 'other', author: 'assistant' },
      { ...mine, id: 'agent', targetId: 'agent:alice:node:worker' }, { ...mine, id: 'recap', blockKind: 'recap' },
      { ...mine, id: 'body', bodyNotRecorded: true },
    ], context);
    expect(rows.filter(row => row.kind === 'message' && row.receipt)).toMatchObject([
      { id: 'one', receipt: 'delivered', delivery: null }, { id: 'two', receipt: 'unconfirmed', delivery: null },
    ]);
    expect(chatItems([mine], { ...context, kind: 'group' })[0]).not.toHaveProperty('receipt');
  });

  it('maps delivery to pending, failed, unknown or nothing', () => {
    const rows = chatItems([
      msg('a', 'user', undefined, { delivery: 'not-sent' }),
      msg('b', 'user', undefined, { delivery: 'pending' }),
      msg('c', 'user', undefined, { delivery: 'sent' }),
      msg('d', 'user', undefined, { delivery: 'failed' }),
      msg('e', 'user', undefined, { delivery: 'unknown' }),
      msg('f', 'assistant'),
    ], { kind: 'direct', now: NOW, peerName: 'W' });
    expect(rows.map(row => row.kind === 'message' ? row.delivery : 'x'))
      .toEqual(['pending', 'pending', null, 'failed', 'unknown', null]);
  });

  it('keeps a message held without its body apart from an empty one', () => {
    const [row] = chatItems([msg('a', 'assistant', undefined, { text: '', bodyNotRecorded: true })],
      { kind: 'direct', now: NOW, peerName: 'W' });
    expect(row).toMatchObject({ bodyNotRecorded: true, segments: [] });
  });

  it('carries the quoted message of a group reply', () => {
    const [row] = chatItems([msg('a', 'assistant', undefined, {
      replyTo: { messageId: 'm0', authorName: 'Coder', excerpt: '先看测试' },
    })], { kind: 'group', now: NOW, peerName: '群' });
    expect(row).toMatchObject({ quote: { messageId: 'm0', authorName: 'Coder', excerpt: '先看测试' } });
  });

  it('projects a typed recap block directly from history with editedAtMs and tags', () => {
    const editedAtMs = new Date(2026, 11, 9, 20, 45).getTime();
    const [, row] = chatItems([msg('b.recap1', 'assistant', at(9, 20, 30), {
      authorId: 'a.research',
      authorName: 'Research',
      text: '已完成对比分析',
      blockKind: 'recap',
      tags: ['架构', '结论'],
      editedAtMs,
      published: true,
      publishedBy: 'user:owner',
      publishedAtMs: editedAtMs,
    } as Partial<ConversationMessage>)], { kind: 'group', now: NOW, peerName: '项目群' });
    expect(row).toMatchObject({
      kind: 'message',
      id: 'b.recap1',
      text: '已完成对比分析',
      recap: {
        blockId: 'b.recap1',
        authorId: 'a.research',
        tags: ['架构', '结论'],
        editedAtMs,
        editedLabel: '今天 20:45',
        published: true,
        publishedBy: 'user:owner',
        publishedAtMs: editedAtMs,
      },
    });
  });

  it('takes recap text, tags and publication version from one current overlay snapshot', () => {
    const message = msg('b.recap-overlay', 'assistant', at(9, 20, 30), {
      blockKind: 'recap',
      text: '当前正文',
      tags: ['当前标签'],
      editedAtMs: 20,
      published: true,
      publishedVersionMs: 20,
    });
    const [row] = chatItems([message], {
      kind: 'group', now: NOW, peerName: '项目群',
      recapOverlays: new Map([['b.recap-overlay', {
        text: '旧正文', tags: ['旧标签'], editedAtMs: 10, publishedVersionMs: 10,
      }]]),
    }).filter(item => item.kind === 'message');
    expect(row).toMatchObject({
      text: '当前正文',
      recap: { tags: ['当前标签'], editedAtMs: 20, publishedVersionMs: 20 },
    });
  });

  it.each([
    ['the reader', 'user:alice', 'user:alice', () => 'Alice', null],
    ['a named member', 'user:bob', 'user:alice', () => 'Bob', 'Bob'],
    ['an address the resolver repeats', 'user:alice', 'u.00000000-0000-4000-8000-000000000001', (id: string) => id, null],
    ['an address without a resolver', 'user:alice', 'user:owner', undefined, null],
  ])('never shows an address as the publisher: %s', (_case, publishedBy, selfId, resolveName, label) => {
    const row = chatItems([msg('b.recap1', 'assistant', at(9, 20, 30), {
      blockKind: 'recap', published: true, publishedBy,
    } as Partial<ConversationMessage>)], { kind: 'direct', now: NOW, peerName: 'worker', selfId, resolveName }).at(-1);
    expect(row).toMatchObject({ recap: { publishedByLabel: label } });
  });

  it.each([
    ['a real name', 'user:bob', 'Bob', 'Bob'],
    ['the member id', 'a.researchaaaaaaaaaaaaaaaaaa', 'a.researchaaaaaaaaaaaaaaaaaa', null],
    ['an agent address', 'a.researchaaaaaaaaaaaaaaaaaa', 'agent:owner:node:research', null],
    ['a bare account id', 'user:u.00000000-0000-4000-8000-000000000001', 'u.00000000-0000-4000-8000-000000000001', null],
  ])('filters the name a publish answer carries: %s', (_case, publishedBy, publishedByLabel, label) => {
    const row = chatItems([msg('b.recap1', 'assistant', at(9, 20, 30), {
      blockKind: 'recap',
    } as Partial<ConversationMessage>)], {
      kind: 'group', now: NOW, peerName: '项目群', selfId: 'user:alice',
      recapOverlays: new Map([['b.recap1', { published: true, publishedBy, publishedByLabel }]]),
    }).at(-1);
    expect(row).toMatchObject({ recap: { published: true, publishedByLabel: label } });
  });
});

describe('replyLabel', () => {
  it('uses the first 30 characters of the collapsed text', () => {
    expect(replyLabel('  你好\n  世界  ')).toBe('回复：你好 世界');
    const long = '一二三四五六七八九十'.repeat(4);
    expect(replyLabel(long)).toBe(`回复：${long.slice(0, 30)}`);
    expect(replyLabel('😀'.repeat(31))).toBe(`回复：${'😀'.repeat(30)}`);
  });
});

describe('splitReferences', () => {
  it('finds a reference at the start, middle and end', () => {
    expect(splitReferences('mobe://share/a 看看')).toEqual([
      { kind: 'reference', ref: 'mobe://share/a' }, { kind: 'text', text: ' 看看' }]);
    expect(splitReferences('看 mobe://share/b 这个')).toEqual([
      { kind: 'text', text: '看 ' }, { kind: 'reference', ref: 'mobe://share/b' }, { kind: 'text', text: ' 这个' }]);
    expect(splitReferences('链接 mobe://share/c')).toEqual([
      { kind: 'text', text: '链接 ' }, { kind: 'reference', ref: 'mobe://share/c' }]);
  });

  it('leaves trailing Chinese and English punctuation outside the link', () => {
    expect(splitReferences('见mobe://share/d。')).toEqual([
      { kind: 'text', text: '见' }, { kind: 'reference', ref: 'mobe://share/d' }, { kind: 'text', text: '。' }]);
    expect(splitReferences('see mobe://share/e.p.1, ok')).toEqual([
      { kind: 'text', text: 'see ' }, { kind: 'reference', ref: 'mobe://share/e.p.1' }, { kind: 'text', text: ', ok' }]);
    expect(splitReferences('(mobe://share/f)')).toEqual([
      { kind: 'text', text: '(' }, { kind: 'reference', ref: 'mobe://share/f' }, { kind: 'text', text: ')' }]);
  });

  it('finds several references and ignores other schemes', () => {
    expect(splitReferences('mobe://a/1 and mobe://a/2')).toEqual([
      { kind: 'reference', ref: 'mobe://a/1' }, { kind: 'text', text: ' and ' }, { kind: 'reference', ref: 'mobe://a/2' }]);
    expect(splitReferences('https://example.test/x mobex://y')).toEqual([
      { kind: 'text', text: 'https://example.test/x mobex://y' }]);
    expect(splitReferences('')).toEqual([]);
  });
});

describe('chatViewModel', () => {
  const subject = { kind: 'direct' as const, id: 'c.1', title: 'Worker', avatar: { kind: 'agent' as const, name: 'Worker' }, panel: null };

  it('is the landing without a subject, loading while a named one opens and an error when it cannot', () => {
    expect(chatViewModel({ subject: null, now: NOW }).status).toBe('landing');
    expect(chatViewModel({ subject: null, now: NOW, opening: true }).status).toBe('loading');
    expect(chatViewModel({ subject: null, now: NOW, opening: true, openError: '找不到这个对话。' }))
      .toMatchObject({ status: 'error', error: '找不到这个对话。' });
  });

  it('shows loading, error and empty from the history state', () => {
    const base = { subject, now: NOW, composer: 'ready' as const };
    expect(chatViewModel({ ...base, history: { status: 'loading', messages: [] } }).status).toBe('loading');
    expect(chatViewModel({ ...base, history: { status: 'error', error: '拒绝', messages: [] } }))
      .toMatchObject({ status: 'error', error: '拒绝' });
    expect(chatViewModel({ ...base, history: { status: 'ready', messages: [] } }).status).toBe('empty');
    expect(chatViewModel({ ...base, history: { status: 'new', messages: [] } }).status).toBe('empty');
  });

  it('keeps old messages and marks them stale when a later read fails', () => {
    const model = chatViewModel({ subject, now: NOW, composer: 'ready',
      history: { status: 'error', error: '超时', stale: true, messages: [msg('a', 'assistant')] } });
    expect(model).toMatchObject({ status: 'ready', staleNotice: '超时' });
    expect(model.items).toHaveLength(1);
  });

  it('closes the composer for a group the reader is not in', () => {
    const group = { ...subject, kind: 'group' as const, id: 'g.1' };
    const model = chatViewModel({ subject: group, now: NOW, composer: 'ready', membership: 'not-member',
      history: { status: 'ready', messages: [] } });
    expect(model.composer.capability).toBe('readonly');
    expect(model.membership).toBe('not-member');
  });

  it('writes the placeholder from the subject', () => {
    expect(chatViewModel({ subject, now: NOW, composer: 'ready', history: { status: 'ready', messages: [] } })
      .composer.placeholder).toBe('给 Worker 发消息');
    expect(chatViewModel({ subject: { ...subject, kind: 'group', title: '项目群' }, now: NOW, composer: 'ready',
      history: { status: 'ready', messages: [] } }).composer.placeholder).toBe('给 项目群 发消息，@ 提及成员');
  });

  it('projects the operation of the open conversation into one line', () => {
    const base = { subject, now: NOW, composer: 'ready' as const, history: { status: 'ready' as const, messages: [] } };
    expect(chatViewModel({ ...base, operation: { status: 'in-flight' } }).outgoing).toEqual({ status: 'pending' });
    expect(chatViewModel({ ...base, operation: { status: 'definitive-failure', error: '拒绝' } }).outgoing)
      .toEqual({ status: 'failed', error: '拒绝' });
    expect(chatViewModel({ ...base, operation: { status: 'unknown', error: '超时' } }).outgoing)
      .toEqual({ status: 'unknown', error: '超时' });
    expect(chatViewModel({ ...base, operation: { status: 'success' } }).outgoing).toBeNull();
  });

  it('blocks the composer while a send is pending, and a group post until its unknown result is dismissed', () => {
    const base = { subject, now: NOW, composer: 'ready' as const, history: { status: 'ready' as const, messages: [] } };
    const group = { ...base, subject: { ...subject, kind: 'group' as const } };
    const blocked = (input: Parameters<typeof chatViewModel>[0]) => chatViewModel(input).composer.blocked;
    expect(blocked(base)).toBe(false);
    expect(blocked({ ...base, operation: { status: 'in-flight' } })).toBe(true);
    expect(blocked({ ...group, operation: { status: 'in-flight' } })).toBe(true);
    expect(blocked({ ...group, operation: { status: 'unknown' } })).toBe(true);
    expect(blocked({ ...base, operation: { status: 'unknown' } })).toBe(false);
    expect(blocked({ ...group, operation: { status: 'definitive-failure', error: '拒绝' } })).toBe(false);
  });
});
