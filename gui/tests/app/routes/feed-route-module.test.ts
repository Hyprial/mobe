/*
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §2, F-interfaces §8.3, §9.16):
 * - The feed module owns exactly the feed and notifications pages, the notifications popover and the two sidebar
 *   values; it registers no panel and no organisation pill.
 * - A connected route remains visible when its list is declined. Absence of the port still hides it.
 * - The viewed organisation is the shell current organisation until resolveViewedOrgId reaches intg.
 */
import { describe, expect, it } from 'vitest';
import { feedModule, viewedOrg, type FeedPorts } from '../../../src/app/routes/feed';
import type { AvailabilityContext, RouteContext } from '../../../src/app/routes/types';

const PORTS = { feed: {}, notifications: {}, avatar: {} } as unknown as FeedPorts;

function availability(ports: FeedPorts | undefined, served: readonly string[]): AvailabilityContext<FeedPorts> {
  return { ports, authenticated: true, canCall: (method: string) => served.includes(method) } as unknown as AvailabilityContext<FeedPorts>;
}

function shown(ports: FeedPorts | undefined, served: readonly string[]) {
  const ctx = availability(ports, served) as AvailabilityContext;
  return {
    feed: feedModule.available?.feed?.(ctx),
    notifications: feedModule.available?.notifications?.(ctx),
  };
}

describe('feed route module', () => {
  it('offers only the feed and notifications pages, the notifications popover and the two sidebar values', () => {
    expect(feedModule.id).toBe('feed');
    expect(Object.keys(feedModule.pages).sort()).toEqual(['feed', 'notifications']);
    expect(Object.keys(feedModule.available ?? {}).sort()).toEqual(['feed', 'notifications']);
    expect(Object.keys(feedModule.popovers ?? {})).toEqual(['notifications']);
    expect(Object.keys(feedModule.sidebar ?? {}).sort()).toEqual(['feedUnread', 'notificationsUnread']);
    expect(feedModule.panels).toBeUndefined();
    expect(feedModule.objectOrgPill).toBeUndefined();
  });

  it('shows no page without ports, even when every list method is served', () => {
    expect(shown(undefined, ['feed.blocks.list', 'notifications.list'])).toEqual({ feed: false, notifications: false });
  });

  it('retains both connected pages when either list method is declined', () => {
    expect(shown(PORTS, [])).toEqual({ feed: true, notifications: true });
    expect(shown(PORTS, ['feed.blocks.list'])).toEqual({ feed: true, notifications: true });
    expect(shown(PORTS, ['notifications.list'])).toEqual({ feed: true, notifications: true });
    expect(shown(PORTS, ['feed.blocks.list', 'notifications.list'])).toEqual({ feed: true, notifications: true });
  });

  it('reads the viewed organisation from the shell current organisation', () => {
    const ctx = (currentOrgId: string | null) => ({ shell: { currentOrgId } }) as unknown as RouteContext<FeedPorts>;
    expect(viewedOrg(ctx('group-mobe-dev'))).toBe('group-mobe-dev');
    expect(viewedOrg(ctx(null))).toBeNull();
  });
});
