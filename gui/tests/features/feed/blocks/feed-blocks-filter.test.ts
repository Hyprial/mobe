import { describe, expect, it } from 'vitest';
import {
  feedHeader,
  feedListOf,
  feedListParams,
  feedRoute,
  routeForList,
} from '../../../../src/features/feed/impl/blocks/feed-blocks-filter';

describe('feed filters', () => {
  it('maps each filter to feed.blocks.list parameters with org, never orgId', () => {
    expect(feedListParams(undefined, 'group-mobe-dev')).toEqual({ list: 'all', limit: 20, org: 'group-mobe-dev' });
    expect(feedListParams({ kind: 'tag', tag: 'design' }, null)).toEqual({ list: 'all', limit: 20, tag: 'design' });
    expect(feedListParams({ kind: 'conversation', conversationId: 'g.x' }, 'o')).toEqual({
      list: 'all', limit: 20, org: 'o', conversationId: 'g.x',
    });
    expect(feedListParams({ kind: 'liked' }, null, 'cursor-2')).toEqual({ list: 'liked', limit: 20, cursor: 'cursor-2' });
    expect(feedListParams({ kind: 'saved' }, null)).toEqual({ list: 'saved', limit: 20 });
    expect(feedListParams({ kind: 'related' }, 'o')).toBeNull();
    for (const params of [feedListParams(undefined, 'o'), feedListParams({ kind: 'tag', tag: 't' }, 'o')]) {
      expect(params).not.toHaveProperty('orgId');
    }
  });

  it('names the list of each filter and the route of each menu item', () => {
    expect(feedListOf(undefined)).toBe('all');
    expect(feedListOf({ kind: 'tag', tag: 'x' })).toBe('all');
    expect(feedListOf({ kind: 'related' })).toBe('related');
    expect(routeForList('all')).toEqual({ page: 'feed' });
    expect(routeForList('liked')).toEqual({ page: 'feed', filter: { kind: 'liked' } });
    expect(routeForList('related')).toEqual({ page: 'feed', filter: { kind: 'related' } });
    expect(feedRoute({ kind: 'conversation', conversationId: 'g.x' })).toEqual({
      page: 'feed', filter: { kind: 'conversation', conversationId: 'g.x' },
    });
    expect(feedRoute(undefined, { conversationId: 'g.x', blockId: 'b.1' } as never)).toEqual({
      page: 'feed',
      block: { conversationId: 'g.x', blockId: 'b.1' },
    });
  });

  it('writes titles and subtitles as the prototype does', () => {
    expect(feedHeader(undefined, 7)).toEqual({ title: '动态', subtitle: null, list: 'all', filtered: false });
    expect(feedHeader({ kind: 'tag', tag: '网络架构优化' }, 3)).toEqual({
      title: '#网络架构优化', subtitle: '筛选 · 3 条动态', list: 'all', filtered: true,
    });
    expect(feedHeader({ kind: 'conversation', conversationId: 'c.x' }, 1, { kind: 'direct', title: 'Research' }).title)
      .toBe('来自与 Research 的对话');
    expect(feedHeader({ kind: 'conversation', conversationId: 'g.x' }, 1, { kind: 'group', title: 'mobe 开发' }).title)
      .toBe('来自mobe 开发');
    expect(feedHeader({ kind: 'conversation', conversationId: 'g.x' }, null).title).toBe('来自这段对话');
    expect(feedHeader({ kind: 'liked' }, 0)).toEqual({ title: '我赞过的', subtitle: '筛选 · 0 条动态', list: 'liked', filtered: true });
    expect(feedHeader({ kind: 'saved' }, 2).title).toBe('我的收藏');
    expect(feedHeader({ kind: 'related' }, 5)).toEqual({ title: '与我有关', subtitle: null, list: 'related', filtered: true });
  });
});
