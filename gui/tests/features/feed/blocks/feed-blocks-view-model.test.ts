import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { defaultMobeLook } from '../../../../src/components/avatar';
import { contractExamples } from '../../../../src/dev/contract-mock';
import { avatarKey } from '../../../../src/features/avatar';
import { feedBlockKey } from '../../../../src/features/feed/impl/blocks/feed-blocks-filter';
import {
  bylineText,
  feedAvatarKey,
  feedAvatarKeys,
  feedTimeLabel,
  relatedPhrase,
  toCardViewModel,
  toRelatedItem,
  toReplyItem,
  replyItems,
  type FeedItem,
  type FeedRelatedEvent,
  type FeedReply,
} from '../../../../src/features/feed/impl/blocks/feed-blocks-view-model';

const firstSuccess = (method: string) =>
  contractExamples(method).find((example) => example.kind === 'success')?.result as Record<string, unknown>;
it('groups replies by visible message identity, retaining peer order and broken reference rows', () => {
  const row = (id: string, parent: string): FeedReply => ({
    messageId: id, message: '相同正文', createdAtMs: 1,
    from: { id: 'user:owner', kind: 'user', displayName: '本人' },
    replyTo: { messageId: parent, authorName: '本人', excerpt: '引用' },
  });
  const result = replyItems([row('a', 'post'), row('b', 'post'), row('c', 'a'), row('d', 'c'),
    row('e', 'a'), row('f', 'missing'), row('g', 'h'), row('h', 'g')], new Map());
  expect(result.map(r => [r.messageId, r.nested])).toEqual([
    ['a', false], ['c', true], ['d', true], ['e', true], ['b', false], ['f', false], ['g', false], ['h', true],
  ]);
  expect(result[1]!.quote).toBe('本人：引用');
});

const ITEMS = firstSuccess('feed.blocks.list').items as FeedItem[];
const REPLIES = firstSuccess('feed.blocks.replies.list').replies as FeedReply[];
const RELATED = firstSuccess('feed.blocks.related.list').items as FeedRelatedEvent[];
const NOW = (ITEMS[0]?.publishedAtMs ?? Date.now()) + 60_000;
const NO_AVATARS = new Map();
const AGENT_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';

describe('feed view model', () => {
  it('writes a group byline as 「X 在 Y」 and a direct one as the author alone', () => {
    const group = ITEMS.find((item) => item.conversationKind === 'group');
    const direct = ITEMS.find((item) => item.conversationKind === 'direct');
    expect(group && direct).toBeTruthy();
    const groupCard = toCardViewModel(group!, { list: 'all', nowMs: NOW, avatars: NO_AVATARS });
    expect(bylineText(groupCard)).toBe(`${group!.author.displayName} 在 ${group!.conversationTitle ?? '对话'}`);
    expect(bylineText(toCardViewModel(direct!, { list: 'all', nowMs: NOW, avatars: NO_AVATARS })))
      .toBe(direct!.author.displayName);
    expect(bylineText({ author: groupCard.author, source: { ...groupCard.source, title: null } }))
      .toBe(`${group!.author.displayName} 在 对话`);
  });

  it('carries live block identity, edited time, canUnpublish, counts and flags as the daemon gave them', () => {
    const item = ITEMS[0];
    const editedAtMs = NOW - 30_000;
    const card = toCardViewModel({ ...item, editedAtMs }, { list: 'all', nowMs: NOW, avatars: NO_AVATARS });
    expect(card).toMatchObject({
      blockKey: feedBlockKey(item),
      conversationId: item.conversationId,
      blockId: item.blockId,
      message: item.message,
      tags: item.tags,
      canUnpublish: item.canUnpublish,
      likeCount: item.likeCount,
      liked: item.liked,
      saved: item.saved,
      replyCount: item.replyCount,
      unread: item.unread,
      editedLabel: `编辑于 ${feedTimeLabel(editedAtMs, NOW)}`,
      source: { kind: item.conversationKind, title: item.conversationTitle },
      pending: { like: false, save: false, unpublish: false },
      replies: null,
    });
  });

  it('makes a card a link only in the liked and saved lists', () => {
    const item = ITEMS[0];
    expect(toCardViewModel(item, { list: 'all', nowMs: NOW, avatars: NO_AVATARS }).asLink).toBe(false);
    expect(toCardViewModel(item, { list: 'liked', nowMs: NOW, avatars: NO_AVATARS }).asLink).toBe(true);
    expect(toCardViewModel(item, { list: 'saved', nowMs: NOW, avatars: NO_AVATARS }).asLink).toBe(true);
  });

  it('labels times as today, yesterday or a date', () => {
    const now = new Date(2026, 11, 9, 18, 30).getTime();
    expect(feedTimeLabel(new Date(2026, 11, 9, 8, 5).getTime(), now)).toBe('08:05');
    expect(feedTimeLabel(new Date(2026, 11, 8, 22, 10).getTime(), now)).toBe('昨天 22:10');
    expect(feedTimeLabel(new Date(2026, 10, 30, 9, 0).getTime(), now)).toBe('11月30日');
  });

  it('maps flat related events and replies with their phrase and quote', () => {
    const event = toRelatedItem(RELATED[0], NOW, NO_AVATARS);
    expect(event).toMatchObject({
      eventId: RELATED[0].eventId,
      kind: RELATED[0].kind,
      conversationId: RELATED[0].conversationId,
      blockId: RELATED[0].blockId,
      blockExcerpt: RELATED[0].blockExcerpt,
      messageId: RELATED[0].messageId,
    });
    expect(relatedPhrase('reply')).toBe('回复了你');
    expect(relatedPhrase('mention')).toBe('提到了你');
    const quoted = REPLIES.find((reply) => reply.replyTo !== null);
    if (quoted) {
      expect(toReplyItem(quoted, NO_AVATARS).quote).toBe(`${quoted.replyTo!.authorName}：${quoted.replyTo!.excerpt}`);
    }
    expect(toReplyItem({ ...REPLIES[0], replyTo: null }, NO_AVATARS).quote).toBeNull();
  });
});

describe('feed avatars', () => {
  it('keys a person and an Agent with avatarKey and gives other prefixes no key', () => {
    expect(feedAvatarKey('user:bob')).toBe(avatarKey({ kind: 'user', owner: 'bob' }));
    expect(feedAvatarKey(AGENT_ID)).toBe(avatarKey({ kind: 'agent', agentId: AGENT_ID }));
    expect(feedAvatarKey('g.room')).toBeNull();
  });

  it('collects person and Agent keys once and skips other prefixes', () => {
    const item = ITEMS[0];
    const userReply = { ...REPLIES[0], from: { id: 'user:bob', kind: 'user' as const, displayName: 'bob' } };
    const groupEvent = { ...RELATED[0], from: { id: 'g.room', kind: 'user' as const, displayName: 'room' } };
    expect(feedAvatarKeys([item, item], [userReply, userReply], [groupEvent]))
      .toEqual([feedAvatarKey(item.author.id), avatarKey({ kind: 'user', owner: 'bob' })]);
  });

  it('fills a loaded look and image and falls back to defaultMobeLook of the subject id', () => {
    const item = ITEMS[0];
    const fallback = toCardViewModel(item, { list: 'all', nowMs: NOW, avatars: NO_AVATARS }).author.avatar;
    expect(fallback).toEqual({
      kind: item.author.kind === 'agent' ? 'agent' : 'person',
      name: item.author.displayName,
      look: defaultMobeLook(item.author.id),
      image: null,
    });
    const loaded = new Map([[feedAvatarKey(item.author.id)!, { look: { shape: 'bean' as const, hue: 'pink' as const }, image: 'blob:x' }]]);
    expect(toCardViewModel(item, { list: 'all', nowMs: NOW, avatars: loaded }).author.avatar)
      .toMatchObject({ look: { shape: 'bean', hue: 'pink' }, image: 'blob:x' });
    const agent = toReplyItem({ ...REPLIES[0], from: { id: AGENT_ID, kind: 'agent', displayName: 'worker' } }, NO_AVATARS);
    expect(agent.avatar).toMatchObject({ kind: 'agent', look: defaultMobeLook(AGENT_ID) });
  });

  it('never names avatar methods or hand-writes avatar keys in the feed sources', () => {
    const root = resolve(dirname(fileURLToPath(import.meta.url)), '../../../../src/features/feed');
    const files: string[] = [];
    const walk = (dir: string) => {
      for (const name of readdirSync(dir)) {
        const path = join(dir, name);
        if (statSync(path).isDirectory()) walk(path);
        else if (/\.tsx?$/.test(name)) files.push(path);
      }
    };
    walk(root);
    expect(files.length).toBeGreaterThan(0);
    for (const file of files) {
      const text = readFileSync(file, 'utf8');
      expect(text, file).not.toMatch(/avatar\.(list|image\.read)/);
      expect(text, file).not.toMatch(/`(agent|user|group|org):\$\{|['"](agent|user|group|org):['"]\s*\+/);
    }
  });
});
