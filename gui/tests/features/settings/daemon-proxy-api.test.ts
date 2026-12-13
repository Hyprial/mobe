// @vitest-environment node
/**
 * Decision record (ppx-n6-gui daemon proxy API tests, 2026-12-12):
 * - Exercises createDaemonProxyApi against Contract Mock examples and transport doubles:
 *   methodAccess gating, closed-object/control-char/@ validation, write postconditions
 *   (revision in [expected, expected+1], matching mode, Contract Mock rev 3 -> rev 1 mismatch),
 *   retry:never without automatic retries, and sanitized 409 currentRevision extraction.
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
});
