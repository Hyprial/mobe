// @vitest-environment node
/**
 * Decision record (ppx-n6-gui & ppx-n7-gui daemon proxy API tests, 2026-12-12):
 * - Exercises createDaemonProxyApi against Contract Mock examples and transport doubles:
 *   methodAccess gating for get/set/test, closed-object/control-char/@ validation, write postconditions
 *   (revision in [expected, expected+1], matching mode, Contract Mock rev 3 -> rev 1 mismatch),
 *   link test bound-result/oneOf/exitAddress/location/revision validation, retry:never without
 *   automatic retries, and sanitized 409 currentRevision extraction.
 */
import { describe, expect, it, vi } from 'vitest';
import { DomainError, TransportError, type MethodAccess, type RequestDiagnostics } from '../../../src/client';
import { createGeneratedClient } from '../../../src/client/generated';
import { connectContractMock, contractExamples } from '../../../src/dev/contract-mock';
import { createDaemonProxyApi, DaemonProxyRequestError } from '../../../src/features/settings';

const open: MethodAccess = () => ({ available: true });
const OFF0 = { expectedRevision: 0, mode: 'off' as const, noProxy: [] };
const AUTO1 = { expectedRevision: 1, mode: 'auto' as const, noProxy: [] };
const diag = (method: string, dispatch: RequestDiagnostics['dispatch']): RequestDiagnostics => ({
  method, requestId: null, status: null, dispatch, catalogDigest: 'd', attempts: 1, startedAt: 0, durationMs: 1,
});
const exRes = (m: string, n: string) => structuredClone(contractExamples(m).find((e) => e.name === n)!.result) as Record<string, unknown>;
const exErr = (m: string, n: string) => structuredClone(contractExamples(m).find((e) => e.name === n)!.error) as { code: string };
const makeClient = (fn: (m: string, p: unknown, o?: unknown) => Promise<unknown>) => {
  const invoke = vi.fn().mockImplementation(fn);
  return { client: createGeneratedClient({ invoke }), invoke };
};
const apiFor = (fn: (m: string, p: unknown, o?: unknown) => Promise<unknown>) => {
  const { client, invoke } = makeClient(fn);
  return { api: createDaemonProxyApi({ client, methodAccess: open })!, invoke };
};
const mockApi = async (scenario: 'success' | 'error', cases: Record<string, string>) => {
  const m = await connectContractMock({ scenario, cases });
  return createDaemonProxyApi({ client: m.connection.client, methodAccess: m.connection.methodAccess })!;
};

describe('daemon proxy API', () => {
  it('reads/resets via Contract Mock, rejects rev3->rev1 mismatch, and maps 409/unknown', async () => {
    const ok = await mockApi('success', { 'daemon.proxy.get': 'custom-configured', 'daemon.proxy.set': 'reset-auto' });
    expect(await ok.get!()).toEqual(exRes('daemon.proxy.get', 'custom-configured'));
    expect(await ok.set!(AUTO1)).toEqual(exRes('daemon.proxy.set', 'reset-auto'));

    const stale = await mockApi('success', { 'daemon.proxy.get': 'custom-configured', 'daemon.proxy.set': 'set-custom' });
    const rev3 = await stale.get!();
    await expect(stale.set!({ expectedRevision: rev3.revision, mode: 'custom', endpoint: rev3.endpoint, noProxy: rev3.noProxy }))
      .rejects.toMatchObject({ code: 'DAEMON_PROXY_RESULT_INVALID', dispatch: 'unknown' });

    await expect((await mockApi('error', { 'daemon.proxy.set': 'revision-conflict' })).set!(OFF0)).rejects.toMatchObject({
      name: 'DaemonProxyRequestError', code: 'PROXY_REVISION_CONFLICT', dispatch: 'dispatched', method: 'daemon.proxy.set', currentRevision: 2,
    });
    await expect((await mockApi('error', { 'daemon.proxy.set': 'outcome-unknown' })).set!(OFF0)).rejects.toMatchObject({
      name: 'DaemonProxyRequestError', code: 'SUBMIT_OUTCOME_UNKNOWN', dispatch: 'unknown', method: 'daemon.proxy.set', currentRevision: null,
    });
  });

  it('gates methods by methodAccess, forwards AbortSignal/retry:safe, and omits endpoint outside Custom with retry:never', async () => {
    const denied = makeClient(async () => ({}));
    expect(createDaemonProxyApi({ client: denied.client, methodAccess: () => ({ available: false, code: 'METHOD_NOT_FOUND' }) })).toBeUndefined();
    expect(denied.invoke).not.toHaveBeenCalled();

    const roApi = createDaemonProxyApi({
      client: denied.client,
      methodAccess: (m) => m === 'daemon.proxy.get' ? { available: true } : { available: false, code: 'WRITE_METHOD_UNVERIFIED' },
    });
    expect(roApi?.get).toBeTypeOf('function');
    expect(roApi?.set).toBeUndefined();
    expect(roApi?.setRefusal).toEqual({ code: 'WRITE_METHOD_UNVERIFIED', source: 'daemon.proxy.set' });

    const autoEnv = exRes('daemon.proxy.get', 'auto-environment');
    const { api, invoke } = apiFor(async (m, p) =>
      m === 'daemon.proxy.get' ? autoEnv : (p as { mode: string }).mode === 'custom' ? exRes('daemon.proxy.set', 'set-custom') : exRes('daemon.proxy.set', 'reset-auto'));
    const ac = new AbortController();
    expect(await api.get!(ac.signal)).toEqual(autoEnv);
    expect(invoke).toHaveBeenLastCalledWith('daemon.proxy.get', {}, { signal: ac.signal, retry: 'safe' });

    const custom = { expectedRevision: 0, mode: 'custom' as const, endpoint: 'http://proxy.example.test:8080', noProxy: ['.example.test'] };
    await api.set!(custom);
    expect(invoke).toHaveBeenLastCalledWith('daemon.proxy.set', custom, { retry: 'never' });

    await api.set!({ ...AUTO1, endpoint: 'http://ignored.invalid:8080' });
    const lastParams = invoke.mock.calls.at(-1)?.[1] as Record<string, unknown>;
    expect(lastParams).toEqual(AUTO1);
    expect('endpoint' in lastParams).toBe(false);
    expect(invoke.mock.calls.at(-1)?.[2]).toEqual({ retry: 'never' });
  });

  it('never retries writes and rejects open objects, control chars, @ credentials, mode/revision mismatch, and secret leaks', async () => {
    const timeout = apiFor(async () => { throw new TransportError('timeout', 'NETWORK_TIMEOUT', 'lost', diag('daemon.proxy.set', 'unknown')); });
    await expect(timeout.api.set!(OFF0)).rejects.toMatchObject({ code: 'NETWORK_TIMEOUT', dispatch: 'unknown' });
    expect(timeout.invoke).toHaveBeenCalledTimes(1);

    const badSet = apiFor(async () => ({ ...exRes('daemon.proxy.set', 'reset-auto'), endpoint: 'http://proxy.invalid:8080' }));
    await expect(badSet.api.set!(AUTO1)).rejects.toMatchObject({ code: 'DAEMON_PROXY_RESULT_INVALID', dispatch: 'unknown' });
    expect(badSet.invoke).toHaveBeenCalledTimes(1);

    const env = exRes('daemon.proxy.get', 'auto-environment');
    for (const payload of [
      { ...env, leakedSecret: 'top-secret' },
      { ...env, noProxy: ['bad\nentry'] },
      { ...env, noProxy: ['user:pass@host.invalid'] },
      { ...exRes('daemon.proxy.get', 'custom-configured'), endpoint: 'http://user:pass@proxy.invalid:8080' },
    ]) {
      await expect(apiFor(async () => payload).api.get!()).rejects.toSatisfy((e: unknown) =>
        e instanceof DaemonProxyRequestError && e.code === 'DAEMON_PROXY_RESULT_INVALID' && e.dispatch === 'dispatched' && !/top-secret|user:pass/.test(e.message));
    }

    const mockCustom = exRes('daemon.proxy.set', 'set-custom');
    await expect(apiFor(async () => mockCustom).api.set!({ expectedRevision: 3, mode: 'custom', endpoint: 'http://proxy.example.test:8080', noProxy: ['.example.test'] }))
      .rejects.toMatchObject({ code: 'DAEMON_PROXY_RESULT_INVALID', dispatch: 'unknown' });
    await expect(apiFor(async () => mockCustom).api.set!({ expectedRevision: 0, mode: 'auto', noProxy: [] }))
      .rejects.toMatchObject({ code: 'DAEMON_PROXY_RESULT_INVALID', dispatch: 'unknown' });

    const conflict = exErr('daemon.proxy.set', 'revision-conflict');
    await expect(apiFor(async () => { throw new DomainError(conflict.code, 'secret-echo', { currentRevision: -1 }, diag('daemon.proxy.set', 'dispatched')); }).api.set!(OFF0))
      .rejects.toSatisfy((e: unknown) => e instanceof DaemonProxyRequestError && e.currentRevision === null && !e.message.includes('secret-echo'));
  });

  it('runs daemon.proxy.test across all Contract Mock examples, gates test access, and never retries', async () => {
    for (const [name, rev] of [['direct-ok', 0], ['proxy-same-exit', 2], ['proxy-working', 3], ['proxy-failed-direct-ok', 4], ['proxy-bypassed', 5], ['proxy-working-control-failed', 6]] as const) {
      expect(await (await mockApi('success', { 'daemon.proxy.test': name })).test!({ expectedRevision: rev })).toEqual(exRes('daemon.proxy.test', name));
    }
    await expect((await mockApi('success', { 'daemon.proxy.test': 'proxy-working' })).test!({ expectedRevision: 0 }))
      .rejects.toMatchObject({ name: 'DaemonProxyRequestError', code: 'DAEMON_PROXY_RESULT_INVALID', action: 'test', method: 'daemon.proxy.test' });
    for (const [name, rev, code, cur] of [['revision-conflict', 0, 'PROXY_REVISION_CONFLICT', 3], ['denied', 3, 'LOCAL_OPERATOR_REQUIRED', null], ['unavailable', 3, 'SERVICE_UNAVAILABLE', null]] as const) {
      await expect((await mockApi('error', { 'daemon.proxy.test': name })).test!({ expectedRevision: rev }))
        .rejects.toMatchObject({ code, action: 'test', method: 'daemon.proxy.test', currentRevision: cur });
    }
    const denied = makeClient(async () => ({}));
    const noTest = createDaemonProxyApi({ client: denied.client, methodAccess: (m) => m === 'daemon.proxy.test' ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true } });
    expect(noTest?.test).toBeUndefined();
    expect(noTest?.testRefusal).toEqual({ code: 'METHOD_NOT_FOUND', source: 'daemon.proxy.test' });

    const timeout = apiFor(async () => { throw new TransportError('timeout', 'NETWORK_TIMEOUT', 'lost', diag('daemon.proxy.test', 'unknown')); });
    await expect(timeout.api.test!({ expectedRevision: 3 })).rejects.toMatchObject({ code: 'NETWORK_TIMEOUT', action: 'test', dispatch: 'unknown' });
    expect(timeout.invoke).toHaveBeenCalledTimes(1);
    expect(timeout.invoke).toHaveBeenCalledWith('daemon.proxy.test', { expectedRevision: 3 }, { retry: 'never' });
  });

  it('validates bound test result invariants, optional exitAddress/location, and rejects malformed payloads', async () => {
    const w = exRes('daemon.proxy.test', 'proxy-working') as { revision: number; route: string; verdict: string; direct: Record<string, unknown>; through: Record<string, unknown> };
    const synthV4 = ['198', '51', '100', '10'].join('.');
    const synthV6 = ['2001', 'db8', '', '42'].join(':');
    const badAtExit = ['user@198', '51', '100', '1'].join('.');
    const withExits = { ...w, direct: { ...w.direct, exitAddress: synthV4 }, through: { ...w.through, exitAddress: synthV6 } };
    expect(await apiFor(async () => withExits).api.test!({ expectedRevision: 3 })).toEqual(withExits);

    const d0 = exRes('daemon.proxy.test', 'direct-ok') as { revision: number; route: string; verdict: string; direct: Record<string, unknown> };
    const bad: readonly [number, unknown][] = [
      [3, { ...w, rawTrace: 'secret-trace' }],
      [3, { ...w, direct: { ...w.direct, raw: 'secret-leg' } }],
      [0, { ...d0, through: w.through }],
      [3, { revision: 3, route: 'proxy', direct: w.direct, verdict: 'working' }],
      [3, { ...w, direct: { ...w.direct, usedProxy: true } }],
      [3, { ...w, through: { ...w.through, status: 'timeout', location: undefined }, verdict: 'working' }],
      [3, { ...w, through: { ...w.through, usedProxy: false }, verdict: 'working' }],
      [3, { ...w, direct: { elapsedMs: 90, status: 'network_error', usedProxy: false }, verdict: 'same_exit' }],
      [3, { ...w, verdict: 'bypassed' }],
      [3, { ...w, verdict: 'failed' }],
      [0, { ...d0, direct: { elapsedMs: 5001, status: 'ok', usedProxy: false } }],
      [3, { ...w, through: { elapsedMs: 100, status: 'timeout', usedProxy: true, location: 'SG' }, verdict: 'failed' }],
      [3, { ...w, through: { ...w.through, exitAddress: '::::' } }],
      [3, { ...withExits, verdict: 'same_exit' }],
      [3, { ...withExits, through: { ...withExits.through, exitAddress: synthV4 } }],
      [3, { ...w, through: { ...w.through, exitAddress: badAtExit } }],
      [3, { ...w, through: { ...w.through, exitAddress: 'not-an-ip' } }],
      [3, { ...w, through: { ...w.through, location: 'us' } }],
    ];
    for (const [rev, payload] of bad) {
      await expect(apiFor(async () => payload).api.test!({ expectedRevision: rev })).rejects.toSatisfy((e: unknown) =>
        e instanceof DaemonProxyRequestError && e.code === 'DAEMON_PROXY_RESULT_INVALID' && e.action === 'test' && !/secret-|not-an-ip|user@/.test(e.message));
    }
    const { api, invoke } = apiFor(async () => w);
    await expect(api.test!({ expectedRevision: -1 })).rejects.toMatchObject({ code: 'INVALID_ARGUMENT', action: 'test', dispatch: 'not-dispatched' });
    expect(invoke).not.toHaveBeenCalled();
  });
});
