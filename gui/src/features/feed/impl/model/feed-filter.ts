/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.3, §1.4, §3):
 * - The route's `FeedFilter` is the only filter state; nothing here is stored. `feed.list` takes the organisation
 *   as `org` (the `org.list` key), never `orgId`, and omits it when no organisation is being viewed.
 * - `tag` and `conversationId` are exclusive in the contract and in the route, so one filter maps to one of them.
 * - 「与我有关」 is not a `feed.list` view: it reads `feed.related.list`, so it has no list parameters.
 * - Titles follow the prototype (`#<tag>`, 「来自…」, 「与我有关」); the liked and saved lists take their menu
 *   label as title so the page says which list it shows. Every filtered post list has the subtitle
 *   「筛选 · N 条动态」 from the daemon's `total`; 「与我有关」 has none.
 * - A conversation filter is titled from the posts' own source: a group by its name, a direct conversation as
 *   「与 X 的对话」. Before any post names it the title is 「来自这段对话」.
 */
import type {
  FeedListParams,
} from '../../../../client/generated/types';
import type { FeedFilter, GuiRoute } from '../../../../state/routes';

export type FeedList = 'all' | 'liked' | 'saved' | 'related';

export interface FeedHeader {
  readonly title: string;
  readonly subtitle: string | null;
  readonly list: FeedList;
  readonly filtered: boolean;
}

export interface FeedSourceName {
  readonly kind: 'group' | 'direct';
  readonly title: string | null;
}

export const FEED_PAGE_SIZE = 20;

export const FEED_LIST_LABELS: Readonly<Record<FeedList, string>> = {
  all: '全部',
  liked: '我赞过的',
  saved: '我的收藏',
  related: '与我有关',
};

export function feedListOf(filter: FeedFilter | undefined): FeedList {
  if (filter?.kind === 'liked' || filter?.kind === 'saved' || filter?.kind === 'related') return filter.kind;
  return 'all';
}

/** `feed.list` parameters for a filter, or null for 「与我有关」 which reads `feed.related.list`. */
export function feedListParams(filter: FeedFilter | undefined, org: string | null, cursor?: string | null): FeedListParams | null {
  if (filter?.kind === 'related') return null;
  const list = filter?.kind === 'liked' || filter?.kind === 'saved' ? filter.kind : 'all';
  return {
    list,
    limit: FEED_PAGE_SIZE,
    ...(org === null ? {} : { org }),
    ...(filter?.kind === 'tag' ? { tag: filter.tag } : {}),
    ...(filter?.kind === 'conversation' ? { conversationId: filter.conversationId } : {}),
    ...(cursor ? { cursor } : {}),
  };
}

/** The route a 「筛选」 menu item opens. */
export function feedRoute(filter?: FeedFilter, postId?: string): GuiRoute {
  return {
    page: 'feed',
    ...(filter === undefined ? {} : { filter }),
    ...(postId === undefined ? {} : { postId }),
  };
}

export function routeForList(list: FeedList): GuiRoute {
  return list === 'all' ? feedRoute() : feedRoute({ kind: list });
}

function conversationTitle(source: FeedSourceName | null): string {
  if (source === null || source.title === null) return '来自这段对话';
  return source.kind === 'group' ? `来自${source.title}` : `来自与 ${source.title} 的对话`;
}

export function feedHeader(filter: FeedFilter | undefined, total: number | null, source: FeedSourceName | null = null): FeedHeader {
  const list = feedListOf(filter);
  const filtered = filter !== undefined;
  const subtitle = filtered && list !== 'related' && total !== null ? `筛选 · ${total} 条动态` : null;
  if (filter === undefined) return { title: '动态', subtitle: null, list, filtered };
  switch (filter.kind) {
    case 'tag': return { title: `#${filter.tag}`, subtitle, list, filtered };
    case 'conversation': return { title: conversationTitle(source), subtitle, list, filtered };
    case 'related': return { title: FEED_LIST_LABELS.related, subtitle: null, list, filtered };
    default: return { title: FEED_LIST_LABELS[filter.kind], subtitle, list, filtered };
  }
}
