import { afterEach, beforeEach, expect, it, vi } from 'vitest';

// Inspect the actual composition choice without running App or performing a bootstrap request.
const entry = vi.hoisted(() => ({
  render: vi.fn(),
  drafts: vi.fn(),
  connect: vi.fn(() => new Promise<never>(() => {})),
}));
vi.mock('react-dom/client', () => ({ createRoot: () => ({ render: entry.render }) }));
vi.mock('../../src/app/browser-drafts', () => ({ browserDrafts: entry.drafts }));
vi.mock('../../src/app/backend/browser-session', async (original) => ({
  ...await original<typeof import('../../src/app/backend/browser-session')>(),
  connectBrowserBackend: entry.connect,
}));

const bridge = Object.freeze({
  shellState: vi.fn(), importIntro: vi.fn(), startPairing: vi.fn(), pollPairing: vi.fn(),
  connectHost: vi.fn(), disconnectHost: vi.fn(), switchHost: vi.fn(), invoke: vi.fn(),
  streamOpen: vi.fn(), streamRead: vi.fn(), streamClose: vi.fn(), suspend: vi.fn(),
});
const originalUrl = location.href;
beforeEach(() => {
  vi.resetModules();
  vi.clearAllMocks();
  vi.stubGlobal('__MOBE_PARITY__', false);
  document.body.appendChild(document.createElement('div')).id = 'root';
});
afterEach(() => {
  document.getElementById('root')?.remove();
  history.replaceState(null, '', originalUrl);
  vi.unstubAllGlobals();
});

it('keeps browser bootstrap when only the URL requests a Mac connection', async () => {
  history.replaceState(null, '', '?mode=mac-remote#remote');
  await import('../../src/main');
  expect(entry.drafts).toHaveBeenCalledTimes(1);
  expect(entry.connect).toHaveBeenCalledTimes(1);
});

it('keeps the phone bridge on the shared shell without Mac mode', async () => {
  vi.stubGlobal('__MOBE_MOBILE_BRIDGE__', bridge);
  await import('../../src/main');
  expect(entry.connect).not.toHaveBeenCalled();
  const props = entry.render.mock.calls[0][0].props.children.props;
  expect(props.bridge).toBe(bridge);
  expect(props.macRemote).toBeFalsy();
});

it.each([
  ['missing', undefined],
  ['incomplete', Object.freeze({ ...bridge, pollPairing: undefined })],
  ['missing invoke', Object.freeze({ ...bridge, invoke: undefined })],
  ['missing stream open', Object.freeze({ ...bridge, streamOpen: undefined })],
  ['mutable', { ...bridge }],
] as const)('blocks local bootstrap for a %s Mac bridge', async (_, candidate) => {
  vi.stubGlobal('__MOBE_MAC_REMOTE__', Object.freeze({ bridge: candidate }));
  await import('../../src/main');
  expect(entry.connect).not.toHaveBeenCalled();
  expect(entry.drafts).not.toHaveBeenCalled();
  expect(entry.render.mock.calls[0][0].props.role).toBe('alert');
});

it('never substitutes a phone bridge for a missing Mac bridge', async () => {
  vi.stubGlobal('__MOBE_MAC_REMOTE__', null);
  vi.stubGlobal('__MOBE_MOBILE_BRIDGE__', bridge);
  await import('../../src/main');
  expect(entry.render.mock.calls[0][0].props.role).toBe('alert');
  expect(entry.connect).not.toHaveBeenCalled();
});

it('passes Mac mode and the scoped drafts to the one connected App', async () => {
  vi.stubGlobal('__MOBE_MAC_REMOTE__', Object.freeze({ bridge }));
  await import('../../src/main');
  expect(entry.connect).not.toHaveBeenCalled();
  expect(entry.drafts).not.toHaveBeenCalled();
  const shell = entry.render.mock.calls[0][0].props.children;
  expect(shell.type).toBe((await import('../../src/app/backend')).MobileShellRoot);
  expect(shell.props.bridge).toBe(bridge);
  expect(shell.props.macRemote).toBe(true);
  const chatDrafts = {};
  const connection = {};
  const app = shell.props.renderConnected({ chatDrafts, connection });
  expect(app.type).toBe((await import('../../src/App')).App);
  expect(app.props.chatDrafts).toBe(chatDrafts);
  expect(app.props.backend.connection).toBe(connection);
});
