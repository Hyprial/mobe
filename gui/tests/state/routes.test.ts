import {
  backToChatRoute,
  DEFAULT_ROUTE,
  GUI_PAGES,
  isShellModal,
  routeEquals,
  routeOf,
  type GuiPage,
} from '../../src/state/routes';

describe('routes', () => {
  it('defaults to the chat route', () => {
    expect(DEFAULT_ROUTE).toEqual({ page: 'chat' });
  });

  it('lists every page once', () => {
    expect(new Set(GUI_PAGES).size).toBe(GUI_PAGES.length);
    const removed: readonly string[] = ['start', 'first-run', 'connections'];
    for (const page of removed) expect(GUI_PAGES).not.toContain(page as GuiPage);
  });

  it('compares routes by value regardless of key order and undefined fields', () => {
    expect(routeEquals({ page: 'org', orgId: 'o1', tab: 'members' }, { tab: 'members', page: 'org', orgId: 'o1' })).toBe(true);
    expect(routeEquals({ page: 'chat', conversationId: undefined }, { page: 'chat' })).toBe(true);
    expect(routeEquals({ page: 'chat', conversationId: 'c1' }, { page: 'chat', conversationId: 'c2' })).toBe(false);
    expect(routeEquals(
      { page: 'feed', filter: { kind: 'tag', tag: 'a' } },
      { page: 'feed', filter: { tag: 'a', kind: 'tag' } },
    )).toBe(true);
  });

  it('strips the action type from a navigate action', () => {
    expect(routeOf({ type: 'navigate', page: 'agent-edit', agentId: 'a.1', tab: 'run' })).toEqual({
      page: 'agent-edit',
      agentId: 'a.1',
      tab: 'run',
    });
  });

  it('returns to the last chat without the focused message', () => {
    expect(backToChatRoute(null)).toEqual({ page: 'chat' });
    expect(backToChatRoute({ page: 'chat', conversationId: 'c1', focusMessageId: 'm9' })).toEqual({
      page: 'chat',
      conversationId: 'c1',
    });
  });

  it('separates modal hosts from anchored popovers', () => {
    expect(isShellModal('logout-confirm')).toBe(true);
    expect(isShellModal('org-dialog')).toBe(true);
    expect(isShellModal('plus')).toBe(false);
  });
});
