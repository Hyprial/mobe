import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { defaultMobeLook } from '../../../src/components/avatar';
import { contractExamples } from '../../../src/dev/contract-mock';
import { avatarKey } from '../../../src/features/avatar';
import {
  bylineText,
  feedAvatarKey,
  feedAvatarKeys,
  feedTimeLabel,
  relatedPhrase,
  toCardViewModel,
  toRelatedItem,
  toReplyItem,
  type FeedPost,
  type FeedRelatedEvent,
  type FeedReply,
} from '../../../src/features/feed/impl/model/feed-view-model';

const result = (method: string, name: string) =>
  contractExamples(method).find((example) => example.name === name)?.result as Record<string, unknown>;
const POSTS = result('feed.list', 'all-posts').posts as FeedPost[];
const REPLIES = result('feed.replies.list', 'release-comments').replies as FeedReply[];
const RELATED = result('feed.related.list', 'replies-and-mentions').items as FeedRelatedEvent[];
const NOW = POSTS[0].createdAtMs + 60_000;
const NO_AVATARS = new Map();
const AGENT_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';

describe('feed view model', () => {
  it('writes a group byline as 「X 在 Y」 and a direct one as the publisher alone', () => {
    const group = POSTS.find((post) => post.source.kind === 'group');
    const direct = POSTS.find((post) => post.source.kind === 'direct');
    expect(group && direct).toBeTruthy();
    const groupCard = toCardViewModel(group!, { list: 'all', nowMs: NOW, avatars: NO_AVATARS });
    expect(bylineText(groupCard)).toBe(`${group!.publisher.displayName} 在 ${group!.source.title ?? '对话'}`);
    expect(bylineText(toCardViewModel(direct!, { list: 'all', nowMs: NOW, avatars: NO_AVATARS })))
      .toBe(direct!.publisher.displayName);
    expect(bylineText({ publisher: groupCard.publisher, source: { ...groupCard.source, title: null } }))
      .toBe(`${group!.publisher.displayName} 在 对话`);
  });

  it('carries the parent post, counts, flags and openable source as the daemon gave them', () => {
    const withParent = POSTS.find((post) => post.parent !== null)!;
    const card = toCardViewModel(withParent, { list: 'all', nowMs: NOW, avatars: NO_AVATARS });
    expect(card).toMatchObject({
      postId: withParent.postId,
      parent: withParent.parent,
      likeCount: withParent.likeCount,
      liked: withParent.liked,
      saved: withParent.saved,
      replyCount: withParent.replyCount,
      unread: withParent.unread,
      tags: withParent.tags,
      source: { kind: withParent.source.kind, title: withParent.source.title, openable: withParent.source.openable },
      pending: { like: false, save: false },
      replies: null,
    });
  });

  it('makes a card a link only in the liked and saved lists', () => {
    const post = POSTS[0];
    expect(toCardViewModel(post, { list: 'all', nowMs: NOW, avatars: NO_AVATARS }).asLink).toBe(false);
    expect(toCardViewModel(post, { list: 'liked', nowMs: NOW, avatars: NO_AVATARS }).asLink).toBe(true);
    expect(toCardViewModel(post, { list: 'saved', nowMs: NOW, avatars: NO_AVATARS }).asLink).toBe(true);
  });

  it('labels times as today, yesterday or a date', () => {
    const now = new Date(2026, 11, 9, 18, 30).getTime();
    expect(feedTimeLabel(new Date(2026, 11, 9, 8, 5).getTime(), now)).toBe('08:05');
    expect(feedTimeLabel(new Date(2026, 11, 8, 22, 10).getTime(), now)).toBe('昨天 22:10');
    expect(feedTimeLabel(new Date(2026, 10, 30, 9, 0).getTime(), now)).toBe('11月30日');
  });

  it('maps related events and replies with their phrase and quote', () => {
    const event = toRelatedItem(RELATED[0], NOW, NO_AVATARS);
    expect(event).toMatchObject({ eventId: RELATED[0].eventId, kind: RELATED[0].kind, messageId: RELATED[0].messageId, post: RELATED[0].post });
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
    const post = POSTS[0];
    const agentReply = { ...REPLIES[0], from: { id: AGENT_ID, kind: 'agent' as const, displayName: 'worker' } };
    const groupEvent = { ...RELATED[0], from: { id: 'g.room', kind: 'user' as const, displayName: 'room' } };
    expect(feedAvatarKeys([post, post], [agentReply, agentReply], [groupEvent]))
      .toEqual([feedAvatarKey(post.publisher.id), avatarKey({ kind: 'agent', agentId: AGENT_ID })]);
  });

  it('fills a loaded look and image and falls back to defaultMobeLook of the subject id', () => {
    const post = POSTS[0];
    const fallback = toCardViewModel(post, { list: 'all', nowMs: NOW, avatars: NO_AVATARS }).publisher.avatar;
    expect(fallback).toEqual({ kind: 'person', name: post.publisher.displayName, look: defaultMobeLook(post.publisher.id), image: null });
    const loaded = new Map([[feedAvatarKey(post.publisher.id)!, { look: { shape: 'bean' as const, hue: 'pink' as const }, image: 'blob:x' }]]);
    expect(toCardViewModel(post, { list: 'all', nowMs: NOW, avatars: loaded }).publisher.avatar)
      .toMatchObject({ look: { shape: 'bean', hue: 'pink' }, image: 'blob:x' });
    const agent = toReplyItem({ ...REPLIES[0], from: { id: AGENT_ID, kind: 'agent', displayName: 'worker' } }, NO_AVATARS);
    expect(agent.avatar).toMatchObject({ kind: 'agent', look: defaultMobeLook(AGENT_ID) });
  });

  it('never names avatar methods or hand-writes avatar keys in the feed sources', () => {
    const root = resolve(dirname(fileURLToPath(import.meta.url)), '../../../src/features/feed');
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
