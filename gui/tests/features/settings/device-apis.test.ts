// @vitest-environment node
/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §2.2, §3.1, §3.3): the device ports are built in the
 * route's createPorts from the connection. Each port exists only when the catalog admits its method; a refused
 * method leaves the port absent and never turns into a not-ready sentence. The validator assertions are carried
 * over from the retired read-adapters test unchanged.
 */
import { describe, expect, it, vi } from 'vitest';
import { DomainError, TransportError, type MethodAccess } from '../../../src/client';
import { createGeneratedClient } from '../../../src/client/generated';
import { connectContractMock } from '../../../src/dev/contract-mock/index.ts';
import { createDeviceApis } from '../../../src/features/settings';

const open: MethodAccess = () => ({ available: true });

function clientFor(results: Record<string, unknown>) {
  const invoke = vi.fn().mockImplementation(async (method: string) => results[method]);
  return { client: createGeneratedClient({ invoke }), invoke };
}

describe('device ports against the Contract Mock', () => {
  it('reads the device list, the daemon, agents, updates and diagnostics', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success', cases: { 'user.device.list': 'three-devices', 'autoupdate.history': 'install-update-migration' } });
    const apis = createDeviceApis({ client: bootstrap.connection.client, methodAccess: bootstrap.connection.methodAccess });
    const devices = await apis.devices!();
    expect(devices).toHaveLength(3);
    expect(devices[0]).toMatchObject({ deviceId: 'host-studio-0001', name: 'studio', current: true, presence: 'online', platform: 'macos', agentCount: 3 });
    expect(await apis.status!()).toEqual({ phase: 'serving', running: true, version: '0.5.5.3' });
    expect((await apis.agents!()).map((agent) => agent.agentId)).toEqual(['a.mobe' + 'a'.repeat(22), 'a.worker' + 'a'.repeat(20), 'a.pair' + 'a'.repeat(22)]);
    expect((await apis.history!()).map((entry) => entry.kind)).toEqual(['migration', 'auto-update', 'install']);
    expect(await apis.diagnostic!()).toEqual({ observedAtMs: 1762075800000, actorCount: 0, strandedCount: 0 });
    expect((await apis.logs!()).entries).toHaveLength(1);
    const receipt = await apis.restart!();
    expect(receipt.replayed).toBe(false);
    expect(receipt.operationId).toMatch(/^[A-Za-z0-9_-]{22,128}$/);
  });
});

describe('ports and the served catalog', () => {
  it('leaves the device list, restart and history absent when the catalog refuses them, with no not-ready copy', () => {
    const refused = new Set(['user.device.list', 'daemon.restart', 'autoupdate.history']);
    const access: MethodAccess = (method) => (refused.has(method) ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true });
    const apis = createDeviceApis({ client: clientFor({}).client, methodAccess: access });
    expect(apis.devices).toBeUndefined();
    expect(apis.restart).toBeUndefined();
    expect(apis.history).toBeUndefined();
    expect(apis.status).toBeTypeOf('function');
    expect(apis.agents).toBeTypeOf('function');
    expect(apis.autoupdate).toBeTypeOf('function');
    expect(JSON.stringify(Object.keys(apis))).not.toMatch(/恢复|就绪/);
  });
});

describe('daemon restart', () => {
  it('sends a fresh well-formed key for each confirmation', async () => {
    const { client, invoke } = clientFor({ 'daemon.restart': { operationId: 'op', replayed: false, state: 'accepted' } });
    const apis = createDeviceApis({ client, methodAccess: open });
    await apis.restart!();
    await apis.restart!();
    const keys = invoke.mock.calls.map(([, params]) => (params as { idempotencyKey: string }).idempotencyKey);
    expect(keys).toHaveLength(2);
    expect(keys[0]).not.toBe(keys[1]);
    for (const key of keys) expect(key).toMatch(/^[A-Za-z0-9_-]{22,128}$/);
  });

  it('resends once with the same key when the outcome is unknown and reports the replay', async () => {
    const invoke = vi.fn()
      .mockRejectedValueOnce(new TransportError('timeout', 'NETWORK_ERROR', 'lost', { dispatch: 'unknown' } as never))
      .mockResolvedValueOnce({ operationId: 'op', replayed: true, state: 'accepted' });
    const apis = createDeviceApis({ client: createGeneratedClient({ invoke }), methodAccess: open });
    expect(await apis.restart!()).toEqual({ operationId: 'op', replayed: true });
    expect(invoke).toHaveBeenCalledTimes(2);
    expect(invoke.mock.calls[0]![1]).toEqual(invoke.mock.calls[1]![1]);
  });

  it('reports a malformed answer as an unknown outcome and does not resend', async () => {
    const { client, invoke } = clientFor({ 'daemon.restart': { operationId: 'op', state: 'queued' } });
    const apis = createDeviceApis({ client, methodAccess: open });
    await expect(apis.restart!()).rejects.toMatchObject({ code: 'DAEMON_RESTART_RESULT_INVALID', dispatch: 'unknown' });
    expect(invoke).toHaveBeenCalledTimes(1);
  });

  it('does not resend after a dispatched refusal', async () => {
    const invoke = vi.fn().mockRejectedValue(new DomainError('CALLER_NOT_AUTHORIZED', 'no', null, { dispatch: 'dispatched' } as never));
    const apis = createDeviceApis({ client: createGeneratedClient({ invoke }), methodAccess: open });
    await expect(apis.restart!()).rejects.toMatchObject({ code: 'CALLER_NOT_AUTHORIZED' });
    expect(invoke).toHaveBeenCalledTimes(1);
  });
});

describe('result checks carried over from the read adapters', () => {
  it('uses the injected client for the reads, forwarding cancellation and selectors', async () => {
    const results: Record<string, unknown> = {
      'daemon.status': { running: true, version: 'test', phase: 'serving' },
      'upgrade.steps.status': { steps: [
        { id: 'future-step', state: 'future-state', attempts: 2, updatedAt: null, detail: 'private', data: {} },
      ], legacyArgvFiles: ['/private'], legacyProcesses: [{}], pending: [] },
      'log.page': { entries: [], nextCursor: null, order: 'file-offset', partial: true,
        partialReasons: ['logs-unavailable'], skippedLines: 0, snapshotExpiresInSeconds: 60 },
    };
    const { client, invoke } = clientFor(results);
    const apis = createDeviceApis({ client, methodAccess: open });
    const signal = new AbortController().signal;
    expect(await apis.status!(signal)).toEqual(results['daemon.status']);
    expect(await apis.steps!(signal)).toEqual({ steps: [
      { id: 'other', key: 'future-step', state: 'unknown', attempts: 2, updatedAt: null, hasDetail: true },
    ], legacyFileCount: 1, legacyProcessCount: 1 });
    expect(await apis.logs!('opaque-cursor', signal)).toEqual(results['log.page']);
    expect(invoke).toHaveBeenCalledWith('daemon.status', {}, { signal, retry: 'safe' });
    expect(invoke).toHaveBeenCalledWith('upgrade.steps.status', {}, { signal, retry: 'safe' });
    expect(invoke).toHaveBeenCalledWith('log.page', { cursor: 'opaque-cursor', limit: 20 }, { signal, retry: 'safe' });
  });

  it('rejects a malformed daemon status without inferring that the daemon stopped', async () => {
    const apis = createDeviceApis({ client: clientFor({ 'daemon.status': { running: false } }).client, methodAccess: open });
    await expect(apis.status!()).rejects.toThrow('DAEMON_STATUS_RESULT_INVALID');
  });

  it('omits an absent log cursor', async () => {
    const { client, invoke } = clientFor({ 'log.page': { entries: [], nextCursor: null, partial: false, partialReasons: [] } });
    await createDeviceApis({ client, methodAccess: open }).logs!();
    expect(invoke).toHaveBeenCalledExactlyOnceWith('log.page', { limit: 20 }, { signal: undefined, retry: 'safe' });
  });

  it('rejects a malformed diagnostic snapshot and a malformed device list', async () => {
    const apis = createDeviceApis({ client: clientFor({ 'top.snapshot': { actors: 'x' }, 'user.device.list': { devices: [{ deviceId: 1 }] } }).client, methodAccess: open });
    await expect(apis.diagnostic!()).rejects.toThrow('DIAGNOSTIC_RESULT_INVALID');
    await expect(apis.devices!()).rejects.toThrow('DEVICE_LIST_RESULT_INVALID');
  });

  it('projects agents to id, name and whether they run', async () => {
    const apis = createDeviceApis({ client: clientFor({ 'agent.list': { ok: true, agentsWithoutRoutine: [], agents: [
      { actor: 'mobe', agentId: 'a-1', displayName: 'Research', status: 'ready', runState: { baseState: 'idle' } },
      { actor: 'writer', agentId: null, displayName: null, status: 'ready', runState: { baseState: 'not-running' } },
    ] } }).client, methodAccess: open });
    expect(await apis.agents!()).toEqual([
      { agentId: 'a-1', name: 'Research', running: true },
      { agentId: 'writer', name: 'writer', running: false },
    ]);
  });
});

it('sends update preferences only when the served catalog admits writes', async () => {
  const { client, invoke } = clientFor({});
  const readonly = createDeviceApis({
    client,
    methodAccess: (method) => method === 'autoupdate.configure'
      ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true },
  });
  expect(readonly.configureUpdate).toBeUndefined();
  const writable = createDeviceApis({ client, methodAccess: open });
  await writable.configureUpdate!({ enabled: false });
  expect(invoke).toHaveBeenCalledTimes(1);
  expect(invoke.mock.calls[0]?.slice(0, 2)).toEqual(['autoupdate.configure', { enabled: false }]);
});

it('admits the configure port independently of the status port', () => {
  const { client } = clientFor({});
  const ports = createDeviceApis({
    client,
    methodAccess: (method) => method === 'autoupdate.configure'
      ? { available: true } : { available: false, code: 'METHOD_NOT_FOUND' },
  });
  expect(ports.autoupdate).toBeUndefined();
  expect(ports.configureUpdate).toBeTypeOf('function');
});

it('requires the check capability and sends no supplied track or version', async () => {
  const { client, invoke } = clientFor({});
  const denied = createDeviceApis({
    client,
    methodAccess: (method) => method === 'autoupdate.check'
      ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true },
  });
  expect(denied.checkUpdate).toBeUndefined();
  const signal = new AbortController().signal;
  await createDeviceApis({ client, methodAccess: open }).checkUpdate!(signal);
  expect(invoke.mock.calls[0]?.slice(0, 2)).toEqual(['autoupdate.check', {}]);
  expect(invoke.mock.calls[0]?.[2]).toMatchObject({ signal });
});
