import { EventEmitter } from 'node:events';
import { expect, test, vi } from 'vitest';

const probe = vi.hoisted(() => ({
  launch: vi.fn(),
  close: vi.fn(),
  startup: vi.fn(),
}));

vi.mock('../support/browser.mjs', () => ({
  launchBrowser: async () => ({
    newContext: async () => ({ setDefaultTimeout() {} }),
    close: probe.close,
  }),
}));
vi.mock('../support/cli.mjs', () => ({
  captureProcess: () => ({}),
  launch: probe.launch,
  waitForStartup: probe.startup,
}));
vi.mock('../support/home.mjs', () => ({ CONNECTED_READY: 'ready' }));
vi.mock('../support/ipc-proxy.mjs', () => ({ freePort: async () => 10 }));
vi.mock('./desktop.mjs', () => ({ settings: async () => {} }));

test.each(['expired', 'browser failure'])('reaps the channel host after %s', async failure => {
  vi.resetModules();
  vi.clearAllMocks();
  vi.stubEnv('MOBE_CHANNEL_TIMEOUT_MS', '50');
  const original = process.argv[2];
  process.argv[2] = 'channel-fixture';
  const host = Object.assign(new EventEmitter(), {
    exitCode: null,
    signalCode: null,
    kill: vi.fn(signal => queueMicrotask(() => {
      host.signalCode = signal;
      host.emit('exit');
    })),
  });
  probe.launch.mockReturnValue(host);
  if (failure === 'expired') {
    probe.startup.mockImplementationOnce(() => new Promise(() => {}));
  } else {
    probe.startup.mockRejectedValueOnce(new Error('startup failed'));
    probe.close.mockRejectedValueOnce(new Error('close failed'));
  }
  try {
    await expect(import('./channel.mjs')).rejects.toThrow(failure === 'expired' ? /timeout/ : /failed/);
    expect(probe.launch.mock.calls[0][2].detached).toBe(false);
    expect(probe.close).toHaveBeenCalledOnce();
    expect(host.kill).toHaveBeenCalledExactlyOnceWith('SIGTERM');
    expect(host.signalCode).toBe('SIGTERM');
  } finally {
    process.argv[2] = original;
    vi.unstubAllEnvs();
  }
}, 2000);
