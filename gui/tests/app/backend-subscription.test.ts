// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { createBackendConnection } from '../../src/app/backend/connection';
import { createConnectedGuiCapabilities } from '../../src/app/capabilities';

const doc = `g.${'a'.repeat(26)}`;
const descriptor = {
  interfaceVersion: 1, driver: 'daemon', phase: 'ready', generation: 'one', catalogDigest: 'pin',
  methods: [{ name: 'daemon.subscribe', mode: 'server-stream', mutates: false, state: 'available', callable: true }],
} as const;
function fixture() {
  const streams: { signal: AbortSignal; params: object; emit: (notice: object) => void }[] = [];
  const observeCatalog = vi.fn((epoch: unknown) => epoch !== 'e1');
  const connection = createBackendConnection({ invoke: vi.fn(), observeCatalog,
    stream(method, params, signal, receive, pin) {
      expect([method, pin]).toEqual(['daemon.subscribe', 'pin']);
      streams.push({ signal, params, emit(notice) {
        const data = { type: 'reset', seq: 1, reason: 'open', epoch: 'e1', phase: 'serving', ...notice };
        if (data.type !== 'reset') Reflect.deleteProperty(data, 'reason');
        receive(new TextEncoder().encode(`event: ${data.type}\ndata: ${JSON.stringify(data)}\n\n`));
      } });
      return new Promise(resolve => signal.addEventListener('abort', () => resolve('disconnected')));
    },
  }, descriptor);
  return { connection, streams, observeCatalog };
}
afterEach(() => { vi.restoreAllMocks(); });

it('replaces catalog scope with the active document and ignores frames after retirement', async () => {
  const { connection, streams, observeCatalog } = fixture();
  await Promise.resolve();
  expect(streams[0].params).toEqual({});
  const notify = vi.fn();
  const stop = createConnectedGuiCapabilities(connection).watchHistory!(doc, notify);
  await Promise.resolve();
  expect(streams[0].signal.aborted).toBe(true);
  expect(streams[1].params).toEqual({ conversationId: doc });
  streams[0].emit({ epoch: 'old' });
  streams[1].emit({});
  streams[1].emit({ type: 'history', conversationId: doc, version: 'v', seq: 2 });
  expect(notify.mock.calls).toEqual([['reset'], ['history']]);
  expect(observeCatalog).toHaveBeenCalledTimes(2);
  stop();
  await Promise.resolve();
  expect(streams[2].params).toEqual({});
  connection.retire();
  streams[2].emit({});
  expect(streams.every(s => s.signal.aborted)).toBe(true);
  expect(observeCatalog).toHaveBeenCalledTimes(2);
  expect(streams.some(s => 'agents' in s.params)).toBe(false);
});

it('opens once per visible scope and stops on a mismatched opening epoch', async () => {
  const visible = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
  const { connection, streams, observeCatalog } = fixture();
  const notify = vi.fn();
  const old = connection.watchHistory!(doc, notify);
  connection.watchHistory!(doc, notify);
  old();
  await Promise.resolve();
  expect(streams).toHaveLength(0);
  for (const state of ['visible', 'hidden', 'visible'] as const) {
    visible.mockReturnValue(state);
    document.dispatchEvent(new Event('visibilitychange'));
    await Promise.resolve();
  }
  expect(streams).toHaveLength(2);
  expect(streams[0].signal.aborted).toBe(true);
  streams[1].emit({ epoch: 'e2' });
  expect(observeCatalog).toHaveBeenCalledWith('e2', 'serving');
  expect(streams[1].signal.aborted).toBe(true);
  expect(notify).not.toHaveBeenCalled();
  connection.retire();
});

it('does not subscribe through an absent or write-only declaration', async () => {
  for (const methods of [[], [{ ...descriptor.methods[0], mutates: true }],
    [{ ...descriptor.methods[0], callable: false }], [{ ...descriptor.methods[0], mode: undefined }]]) {
    const stream = vi.fn();
    const connection = createBackendConnection({ invoke: vi.fn(), stream }, { ...descriptor, methods });
    expect(createConnectedGuiCapabilities(connection).watchHistory).toBeUndefined();
    expect(connection.watchHistory).toBeUndefined();
    expect(await connection.client.daemon.subscribe({}, new AbortController().signal, vi.fn())).toBe('refused');
    await Promise.resolve();
    expect(stream).not.toHaveBeenCalled();
    connection.retire();
  }
});

it('reports interruption if a negotiated stream transport is missing', async () => {
  const connection = createBackendConnection({ invoke: vi.fn() }, descriptor);
  const notify = vi.fn();
  connection.watchHistory!(doc, notify);
  await Promise.resolve();
  expect(notify).toHaveBeenCalledWith('interrupted');
  connection.retire();
});

it('streams on WebViews without AbortSignal.any and still aborts on retirement', async () => {
  const original = Object.getOwnPropertyDescriptor(AbortSignal, 'any');
  Object.defineProperty(AbortSignal, 'any', { value: undefined, configurable: true, writable: true });
  try {
    const { connection, streams } = fixture();
    const notify = vi.fn();
    createConnectedGuiCapabilities(connection).watchHistory!(doc, notify);
    await Promise.resolve();
    expect(streams.map(s => s.params)).toEqual([{ conversationId: doc }]);
    streams[0].emit({});
    expect(notify.mock.calls).toEqual([['reset']]);
    connection.retire();
    expect(streams.every(s => s.signal.aborted)).toBe(true);
  } finally {
    if (original) Object.defineProperty(AbortSignal, 'any', original);
  }
});

it('watches one direct peer until its document opens and ignores late peer notices', async () => {
  const { connection, streams } = fixture();
  const notify = vi.fn();
  const directPeer = 'user:u.ou_aaaaaaaaaaaaaaaa';
  const releasePeer = connection.watchHistory!(directPeer, notify);
  try {
    await Promise.resolve();
    expect(streams[0].params).toEqual({ directPeer });
    streams[0].emit({});
    streams[0].emit({ type: 'reset', reason: 'resync', seq: 2 });
    connection.watchHistory!(doc, notify);
    releasePeer();
    await Promise.resolve();
    expect(streams[0].signal.aborted).toBe(true);
    expect(streams[1].params).toEqual({ conversationId: doc });
    streams[0].emit({ type: 'reset', reason: 'resync', seq: 3 });
    streams[1].emit({});
    expect(notify.mock.calls).toEqual([['reset'], ['reset'], ['reset']]);
  } finally {
    connection.retire();
  }
});
