import {
  backToChatRoute,
  DEFAULT_ROUTE,
  GUI_PAGES,
  isShellModal,
  landingRoute,
  pageRoute,
  routeEquals,
  routeOf,
  type GuiPage,
} from '../../src/state/routes';
import { appReducer, createEmptyState } from '../../src/state/appReducer';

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

  it('builds a route from a page name only for a page that needs no parameters', () => {
    expect(pageRoute('settings')).toEqual({ page: 'settings' });
    expect(pageRoute('org-manage')).toEqual({ page: 'org-manage' });
    // @ts-expect-error agent-edit needs agentId: it cannot be built from its name
    pageRoute('agent-edit');
    // @ts-expect-error avatar needs subject: it cannot be built from its name
    pageRoute('avatar');
  });

  it('lands on the chat page where only the name of a page that needs parameters is known', () => {
    expect(landingRoute('agent-edit')).toEqual({ page: 'chat' });
    expect(landingRoute('avatar')).toEqual({ page: 'chat' });
    expect(landingRoute('settings')).toEqual({ page: 'settings' });
    expect(landingRoute('org-manage')).toEqual({ page: 'org-manage' });
  });
});

const TARGETS = [
  { id: 'a', kind: 'agent', displayName: 'A', status: 'online' },
  { id: 'b', kind: 'agent', displayName: 'B', status: 'online' },
] as never;

function stateWithTargets() {
  const state = createEmptyState();
  return { ...state, targets: TARGETS } as typeof state;
}

describe('the route a target selection writes', () => {
  it('puts the selected target in the route and in the last chat record, at once', () => {
    const selected = appReducer(stateWithTargets(), { type: 'select-target', targetId: 'a' });
    expect(selected.activeTargetId).toBe('a');
    expect(selected.route).toEqual({ page: 'chat', conversationId: 'a' });
    expect(selected.shell?.lastChat).toEqual({ page: 'chat', conversationId: 'a' });
  });

  it('follows the new selection instead of the previous one', () => {
    const first = appReducer(stateWithTargets(), { type: 'select-target', targetId: 'a' });
    const second = appReducer(first, { type: 'select-target', targetId: 'b' });
    expect(second.route).toEqual({ page: 'chat', conversationId: 'b' });
    expect(second.shell?.lastChat).toEqual({ page: 'chat', conversationId: 'b' });
  });

  it.each(['open-agent-chat', 'open-chat'] as const)('%s names the target as targetUri, not as a conversation id', (type) => {
    const first = appReducer(stateWithTargets(), { type: 'select-target', targetId: 'b' });
    const opened = appReducer(first, { type, targetId: 'a' });
    expect(opened.activeTargetId).toBe('a');
    expect(opened.route).toEqual({ page: 'chat', targetUri: 'a' });
    expect(opened.shell?.lastChat).toEqual({ page: 'chat', targetUri: 'a' });
  });

  it.each(['open-chat-draft'] as const)('%s names the target it opens', (type) => {
    const first = appReducer(stateWithTargets(), { type: 'select-target', targetId: 'b' });
    const draft = type === 'open-chat-draft' ? { draft: '你好' } : {};
    const opened = appReducer(first, { type, targetId: 'a', ...draft } as never);
    expect(opened.activeTargetId).toBe('a');
    expect(opened.route).toEqual({ page: 'chat', conversationId: 'a' });
    expect(opened.shell?.lastChat).toEqual({ page: 'chat', conversationId: 'a' });
  });
});

describe('shell state across an identity change', () => {
  const withShell = () => {
    const withPanel = appReducer(stateWithTargets(), { type: 'shell-panel', subject: { kind: 'agent', agentId: 'a' } });
    const withOrg = appReducer(withPanel, { type: 'shell-current-org', orgId: 'org.x' });
    return appReducer(withOrg, { type: 'navigate', page: 'chat', conversationId: 'a' });
  };

  it('records the organisation, the panel and the last chat', () => {
    expect(withShell().shell).toMatchObject({ currentOrgId: 'org.x', panel: { kind: 'agent', agentId: 'a' }, lastChat: { page: 'chat', conversationId: 'a' } });
  });

  it.each([['user-a', 'user-b'], ['user-a', null]] as const)('clears them when the identity changes from %s to %s', (from, to) => {
    const before = appReducer(withShell(), { type: 'session-identity', identity: from });
    expect(before.shell).toMatchObject({ currentOrgId: 'org.x', panel: { kind: 'agent', agentId: 'a' } });
    const after = appReducer(before, { type: 'session-identity', identity: to });
    expect(after.shell).toMatchObject({ currentOrgId: null, panel: null, lastChat: null, popover: null });
  });

  it('keeps them while the identity is only confirmed or first learned', () => {
    const unknown = withShell();
    expect(appReducer(unknown, { type: 'session-identity', identity: 'user-a' }).shell).toMatchObject({ currentOrgId: 'org.x', panel: { kind: 'agent', agentId: 'a' } });
    const known = appReducer(unknown, { type: 'session-identity', identity: 'user-a' });
    expect(appReducer(known, { type: 'session-identity', identity: '' }).shell).toMatchObject({ currentOrgId: 'org.x' });
    expect(appReducer(known, { type: 'session-identity', identity: 'user-a' }).shell).toBe(known.shell);
  });
});
