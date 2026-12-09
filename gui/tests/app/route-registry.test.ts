import { createRouteRegistry, type RouteModule } from '../../src/app/routes';

const page = () => null;

describe('route registry', () => {
  it('records which module owns each slot', () => {
    const registry = createRouteRegistry([
      { id: 'conversations', pages: { chat: page }, popovers: { search: page }, sidebar: { recents: page } },
      { id: 'org', pages: { org: page }, available: { org: () => true }, objectOrgPill: page },
    ]);
    expect(registry.pages).toEqual({ chat: 'conversations', org: 'org' });
    expect(registry.popovers).toEqual({ search: 'conversations' });
    expect(registry.sidebar).toEqual({ recents: 'conversations' });
    expect(registry.available).toEqual({ org: 'org' });
    expect(registry.objectOrgPill).toBe('org');
  });

  it('gates each popover on its gatedBy page, else on the page of the same name, else on nothing', () => {
    const registry = createRouteRegistry([
      { id: 'feed', pages: {}, popovers: { notifications: page, search: page } },
      { id: 'device', pages: {}, popovers: { devices: { render: page, gatedBy: 'device' } } },
    ]);
    expect(registry.popovers).toEqual({ notifications: 'feed', search: 'feed', devices: 'device' });
    expect(registry.popoverGates).toEqual({ notifications: 'notifications', devices: 'device' });
  });

  it('refuses a page offered by two modules', () => {
    expect(() => createRouteRegistry([
      { id: 'conversations', pages: { chat: page } },
      { id: 'feed', pages: { chat: page } },
    ])).toThrow('route slot pages.chat is offered by both conversations and feed');
  });

  it('refuses duplicate popovers, panels, sidebar slots and org pills', () => {
    const cases: readonly (readonly [RouteModule, RouteModule, string])[] = [
      [{ id: 'org', pages: {}, popovers: { devices: page } }, { id: 'device', pages: {}, popovers: { devices: page } }, 'popovers.devices'],
      [{ id: 'conversations', pages: {}, panels: { agent: page } }, { id: 'agents', pages: {}, panels: { agent: page } }, 'panels.agent'],
      [{ id: 'feed', pages: {}, sidebar: { feedUnread: () => 1 } }, { id: 'org', pages: {}, sidebar: { feedUnread: () => 2 } }, 'sidebar.feedUnread'],
      [{ id: 'org', pages: {}, objectOrgPill: page }, { id: 'agents', pages: {}, objectOrgPill: page }, 'objectOrgPill'],
    ];
    for (const [a, b, slot] of cases) expect(() => createRouteRegistry([a, b])).toThrow(slot);
  });

  it('refuses a module registered twice and availability for a page the module does not own', () => {
    expect(() => createRouteRegistry([{ id: 'feed', pages: {} }, { id: 'feed', pages: {} }])).toThrow('registered twice');
    expect(() => createRouteRegistry([
      { id: 'conversations', pages: { chat: page } },
      { id: 'feed', pages: {}, available: { chat: () => false } },
    ])).toThrow('available.chat belongs to feed');
  });

  it('ignores slots that are explicitly undefined', () => {
    const registry = createRouteRegistry([
      { id: 'conversations', pages: { chat: page }, popovers: { search: undefined } },
      { id: 'feed', pages: {}, popovers: { search: page } },
    ]);
    expect(registry.popovers.search).toBe('feed');
  });
});

describe('registered route modules', () => {
  it('merge without a duplicate key and give every page exactly one owner', async () => {
    const { ROUTE_REGISTRY } = await import('../../src/app/routes');
    const { GUI_PAGES } = await import('../../src/state/routes');
    for (const page of GUI_PAGES) expect(ROUTE_REGISTRY.pages[page], page).toBeDefined();
    expect(ROUTE_REGISTRY.pages).toMatchObject({
      chat: 'conversations', 'chat-new': 'conversations', 'group-new': 'conversations',
      'agent-create': 'agents', 'agent-edit': 'agents', avatar: 'agents',
      contacts: 'org', org: 'org', 'org-manage': 'org',
      device: 'device', settings: 'device',
      feed: 'feed', notifications: 'feed',
    });
  });
});

describe('registry tables', () => {
  it('name a defined owner for every key they hold', () => {
    const registry = createRouteRegistry([
      { id: 'conversations', pages: { chat: page, 'chat-new': page }, available: { chat: () => true }, popovers: { search: page }, panels: { agent: page }, sidebar: { recents: page }, objectOrgPill: page },
      { id: 'device', pages: { settings: page } },
    ]);
    for (const table of [registry.modules, registry.pages, registry.available, registry.popovers, registry.popoverGates, registry.panels, registry.sidebar]) {
      for (const [key, owner] of Object.entries(table)) expect(owner, key).toBeDefined();
    }
  });
});
