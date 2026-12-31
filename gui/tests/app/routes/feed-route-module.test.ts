/*
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §2, F-interfaces §8.3, §9.16):
 * - The feed module owns exactly the feed and notifications pages, the notifications popover and the two sidebar
 *   values; it registers no panel and no organisation pill.
 * - A connected route remains visible when its list is declined. Absence of the port still hides it.
 * - The feed follows the organisation switcher, even when the user keeps the daemon default.
 */
import { renderHook } from '@testing-library/react';
import { createElement } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { OrgDomainProvider, UNWIRED_SNAPSHOT, UNWIRED_SOURCE, type OrgDomainSnapshot } from '../../../src/features/org';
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

  const snapshot: OrgDomainSnapshot = {
    ...UNWIRED_SNAPSHOT, status: 'ready', currentOrgId: 'b',
    orgs: ['a', 'b'].map(id => ({
      id, name: id, kind: 'work', lifecycle: 'active', role: null, ownerLabel: null, authorityDevice: null,
      deviceCount: null, parentId: null, tailnetId: null,
    })),
  };

  it('uses the same listed organisation as the switcher, including the daemon default', () => {
    const ctx = (currentOrgId: string | null) => ({ shell: { currentOrgId } }) as unknown as RouteContext<FeedPorts>;
    expect(viewedOrg(ctx(null), snapshot)).toBe('b');
    expect(viewedOrg(ctx('a'), snapshot)).toBe('a');
    expect(viewedOrg(ctx('gone'), snapshot)).toBe('b');
    expect(viewedOrg(ctx(null), { ...snapshot, currentOrgId: null })).toBe('a');
    expect(viewedOrg(ctx(null), { ...snapshot, orgs: [] })).toBeNull();
    for (const status of ['loading', 'error'] as const) {
      expect(viewedOrg(ctx(null), { ...snapshot, orgs: null, status })).toBeUndefined();
    }
  });

  it('honours an explicit source organisation when a chat deep-link opens a post', () => {
    const ctx = (currentOrgId: string | null) => ({ shell: { currentOrgId } }) as unknown as RouteContext<FeedPorts>;
    expect(viewedOrg(ctx('b'), snapshot, 'a')).toBe('a');
    expect(viewedOrg(ctx(null), snapshot, 'a')).toBe('a');
  });

  it('waits for the organisation list before reading the default organisation badge', () => {
    const status = vi.fn(() => new Promise<never>(() => {}));
    const ctx = {
      shell: { currentOrgId: null }, ports: { feed: { status } }, canCall: () => true,
    } as unknown as RouteContext<FeedPorts>;
    let current: OrgDomainSnapshot = { ...snapshot, status: 'loading', orgs: null };
    const source = { ...UNWIRED_SOURCE, initial: current };
    const badge = renderHook(() => feedModule.sidebar?.feedUnread?.(ctx), {
      wrapper: ({ children }) => createElement(OrgDomainProvider, { source, externalSnapshot: current, children }),
    });
    expect(status).not.toHaveBeenCalled();
    current = snapshot;
    badge.rerender();
    expect(status.mock.calls).toEqual([['b']]);
    badge.unmount();
  });

  it('keeps the shell selection when the organisation source is unwired', () => {
    const ctx = (currentOrgId: string | null) => ({ shell: { currentOrgId } }) as unknown as RouteContext<FeedPorts>;
    expect(viewedOrg(ctx('group-mobe-dev'), UNWIRED_SNAPSHOT)).toBe('group-mobe-dev');
    expect(viewedOrg(ctx(null), UNWIRED_SNAPSHOT)).toBeNull();
  });
});
