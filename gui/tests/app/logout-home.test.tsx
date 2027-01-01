import { afterEach, expect, it, vi } from 'vitest';

const entry = vi.hoisted(() => ({
  render: vi.fn(),
  watch: vi.fn<typeof import('../../src/app/backend').watchBrowserSession>(() => vi.fn()),
}));
vi.mock('react-dom/client', () => ({ createRoot: () => ({ render: entry.render }) }));
vi.mock('../../src/app/browser-drafts', () => ({ browserDrafts: () => undefined }));
vi.mock('../../src/app/backend', async original => ({
  ...await original<typeof import('../../src/app/backend')>(),
  connectBrowserBackend: async () => ({ session: { generation: 'one', phase: 'ready' }, connection: {} }),
  watchBrowserSession: entry.watch,
}));

afterEach(() => {
  document.getElementById('root')?.remove();
  vi.unstubAllGlobals();
});

it('restores settings on reconnect but drops the route when the desktop signs out', async () => {
  vi.stubGlobal('__MOBE_PARITY__', false);
  document.body.appendChild(document.createElement('div')).id = 'root';
  await import('../../src/main');
  await vi.waitFor(() => expect(entry.watch).toHaveBeenCalledTimes(1));
  const [initial, callbacks] = entry.watch.mock.calls[0];
  const app = () => entry.render.mock.calls.at(-1)?.[0].props.children.props;
  const settings = { page: 'settings' };
  app().onRouteChange(settings);
  callbacks.changing('reconnect');
  callbacks.connected(initial, true);
  expect(app().initialRoute).toEqual(settings);
  app().onRouteChange(settings);
  const signedOut = {
    ...initial,
    session: {
      ...initial.session, phase: 'bootstrap' as const, generation: 'two',
      principal: { owner: null, actor: null, node: null },
    },
  };
  callbacks.changing('reconnect');
  callbacks.connected(signedOut, false);
  expect(app().initialRoute).toEqual({ page: 'chat' });
  app().onRouteChange(settings);
  callbacks.changing('reconnect');
  callbacks.connected(signedOut, false);
  expect(app().initialRoute).toEqual(settings);
  callbacks.connected(initial, false);
  app().onRouteChange(settings);
  callbacks.changing('logout');
  callbacks.connected(initial, false);
  expect(app().initialRoute).toEqual({ page: 'chat' });
});
