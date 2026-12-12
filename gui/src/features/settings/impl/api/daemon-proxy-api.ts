/**
 * Decision record (ppx-n6-gui daemon proxy API port, 2026-12-12):
 * - Single GUI adapter for daemon.proxy.get/set built from the admitted connection outside views,
 *   guarded by methodAccess. Absent when both methods are refused; read-only keeps setRefusal.
 * - Validates closed contract/daemon-request/daemon-proxy.md shapes (no extra keys, no `@`/control
 *   chars in endpoint/noProxy) and write postconditions (matching mode, revision in
 *   [expected, expected+1], no spurious exclusions on empty write, same-revision unchanged fields).
 * - Malformed reads are dispatched; malformed/mismatched writes are unknown and never retry.
 *   Machine-only error text (no secrets); extracts currentRevision on 409 only.
 * - N7: adds methodAccess-gated daemon.proxy.test with closed bound-result validation and retry:never.
 */
import { ClientError, DomainError, accessRefusal, type MethodAccess, type MethodRefusal } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';
import type { DaemonProxySetParams, DaemonProxyTestParams } from '../../../../client/generated/types';

export type DaemonProxyMode = 'auto' | 'off' | 'custom';
export type DaemonProxySource = 'environment' | 'system' | 'direct' | 'unavailable' | 'custom';
export type DaemonProxyAction = 'get' | 'set' | 'test';
export type DaemonProxyDispatch = 'not-dispatched' | 'dispatched' | 'unknown';
export type DaemonProxyTestRoute = 'direct' | 'proxy';
export type DaemonProxyTestVerdict = 'direct' | 'working' | 'same_exit' | 'bypassed' | 'failed';
export type DaemonProxyTestLegStatus = 'ok' | 'timeout' | 'tls_error' | 'http_error' | 'invalid_response' | 'network_error';

export interface DaemonProxySettings {
  readonly revision: number;
  readonly mode: DaemonProxyMode;
  readonly source: DaemonProxySource;
  readonly endpoint?: string;
  readonly noProxy: readonly string[];
}

export interface DaemonProxySetInput {
  readonly expectedRevision: number;
  readonly mode: DaemonProxyMode;
  readonly endpoint?: string;
  readonly noProxy: readonly string[];
}

export interface DaemonProxyTestInput { readonly expectedRevision: number; }
export interface DaemonProxyTestLeg { readonly status: DaemonProxyTestLegStatus; readonly elapsedMs: number; readonly usedProxy: boolean; readonly exitAddress?: string; readonly location?: string; }
export interface DaemonProxyTestResult { readonly revision: number; readonly route: DaemonProxyTestRoute; readonly direct: DaemonProxyTestLeg & { readonly usedProxy: false }; readonly through?: DaemonProxyTestLeg; readonly verdict: DaemonProxyTestVerdict; }

export class DaemonProxyRequestError extends Error {
  constructor(
    readonly code: string,
    readonly action: DaemonProxyAction,
    readonly dispatch: DaemonProxyDispatch,
    readonly method: string,
    readonly currentRevision: number | null = null,
  ) {
    super(`${code}: ${action}`);
    this.name = 'DaemonProxyRequestError';
    Object.setPrototypeOf(this, new.target.prototype);
  }
}

export interface DaemonProxyApi {
  readonly get?: (signal?: AbortSignal) => Promise<DaemonProxySettings>;
  readonly set?: (input: DaemonProxySetInput) => Promise<DaemonProxySettings>;
  readonly test?: (input: DaemonProxyTestInput) => Promise<DaemonProxyTestResult>;
  readonly getRefusal?: MethodRefusal;
  readonly setRefusal?: MethodRefusal;
  readonly testRefusal?: MethodRefusal;
}

export interface DaemonProxyApiInput {
  readonly client: Pick<GeneratedClient, 'daemon'>;
  readonly methodAccess?: MethodAccess;
}

const AUTO_SOURCES = new Set<string>(['environment', 'system', 'direct', 'unavailable']);
const BASE_KEYS = new Set(['revision', 'mode', 'source', 'noProxy']);
const CUSTOM_KEYS = new Set(['revision', 'mode', 'source', 'noProxy', 'endpoint']);
const TEST_KEYS = { direct: new Set(['revision', 'route', 'direct', 'verdict']), proxy: new Set(['revision', 'route', 'direct', 'through', 'verdict']), leg: new Set(['status', 'elapsedMs', 'usedProxy', 'exitAddress', 'location']) };
const TEST_STATUSES = new Set<string>(['ok', 'timeout', 'tls_error', 'http_error', 'invalid_response', 'network_error']);
const TEST_VERDICTS = new Set<string>(['direct', 'working', 'same_exit', 'bypassed', 'failed']);
const CTRL = /[\u0000-\u001F\u007F]/;

const isRec = (v: unknown): v is Readonly<Record<string, unknown>> => v !== null && typeof v === 'object' && !Array.isArray(v);
const isRev = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
const isSafe = (v: unknown, max: number): v is string =>
  typeof v === 'string' && v.trim().length > 0 && v.length <= max && !v.includes('@') && !CTRL.test(v);
function isExitAddress(v: unknown): v is string {
  if (typeof v !== 'string' || v.length < 3 || v.length > 45) return false;
  if (!v.includes(':')) return v.split('.').length === 4 && v.split('.').every(
    (part) => /^(0|[1-9][0-9]{0,2})$/.test(part) && Number(part) < 256,
  );
  if (!/^[0-9a-f:]+$/.test(v)) return false;
  try {
    const host = '[' + v + ']';
    return new URL('https://' + host).hostname === host;
  } catch {
    return false;
  }
}

const badResult = (action: DaemonProxyAction, method: string) =>
  new DaemonProxyRequestError('DAEMON_PROXY_RESULT_INVALID', action, action === 'set' ? 'unknown' : 'dispatched', method);

export function sameSavedFields(a: DaemonProxySettings, b: DaemonProxySettings): boolean {
  return a.mode === b.mode && (a.endpoint ?? undefined) === (b.endpoint ?? undefined)
    && a.noProxy.length === b.noProxy.length && a.noProxy.every((item, i) => item === b.noProxy[i]);
}

export function matchesWritePostcondition(result: DaemonProxySettings, input: DaemonProxySetInput, previous?: DaemonProxySettings): boolean {
  if (result.mode !== input.mode) return false;
  if (result.revision !== input.expectedRevision && result.revision !== input.expectedRevision + 1) return false;
  if (input.noProxy.length === 0 && result.noProxy.length !== 0) return false;
  return result.revision !== input.expectedRevision || !previous || sameSavedFields(result, previous);
}

function checkTestLeg(v: unknown, directOnly: boolean): DaemonProxyTestLeg | null {
  if (!isRec(v) || Object.keys(v).some((k) => !TEST_KEYS.leg.has(k))) return null;
  const { status, elapsedMs, usedProxy, exitAddress, location } = v;
  if (typeof status !== 'string' || !TEST_STATUSES.has(status) || typeof elapsedMs !== 'number' || !Number.isSafeInteger(elapsedMs) || elapsedMs < 0 || elapsedMs > 5000) return null;
  if (typeof usedProxy !== 'boolean' || (directOnly && usedProxy)) return null;
  if (status !== 'ok' && (exitAddress !== undefined || location !== undefined)) return null;
  if ((exitAddress !== undefined && !isExitAddress(exitAddress)) || (location !== undefined && (typeof location !== 'string' || !/^[A-Z]{2}$/.test(location)))) return null;
  return { status: status as DaemonProxyTestLegStatus, elapsedMs, usedProxy, ...(exitAddress !== undefined ? { exitAddress } : {}), ...(location !== undefined ? { location } : {}) };
}

export function validateTestResult(v: unknown, expectedRevision: number): DaemonProxyTestResult | null {
  if (!isRev(expectedRevision) || !isRec(v) || v.revision !== expectedRevision) return null;
  const { route, verdict } = v;
  if ((route !== 'direct' && route !== 'proxy') || typeof verdict !== 'string' || !TEST_VERDICTS.has(verdict) || Object.keys(v).some((k) => !TEST_KEYS[route].has(k))) return null;
  const direct = checkTestLeg(v.direct, true) as (DaemonProxyTestLeg & { readonly usedProxy: false }) | null;
  if (!direct) return null;
  if (route === 'direct') {
    return v.through === undefined && (verdict === 'direct' || verdict === 'failed') && (verdict === 'direct') === (direct.status === 'ok')
      ? { revision: v.revision, route, direct, verdict } : null;
  }
  const through = checkTestLeg(v.through, false);
  if (!through || verdict === 'direct') return null;
  if ((verdict === 'failed') !== (through.status !== 'ok')) return null;
  if (through.status === 'ok' && (verdict === 'bypassed') !== !through.usedProxy) return null;
  if (verdict === 'same_exit' && direct.status !== 'ok') return null;
  if (through.usedProxy && direct.exitAddress && through.exitAddress) {
    if ((verdict === 'same_exit') !== (direct.exitAddress === through.exitAddress)) return null;
  }
  return { revision: v.revision, route, direct, through, verdict: verdict as DaemonProxyTestVerdict };
}

function checkSettings(value: unknown, action: DaemonProxyAction, method: string): DaemonProxySettings {
  if (!isRec(value) || !isRev(value.revision) || !Array.isArray(value.noProxy) || value.noProxy.length > 128) throw badResult(action, method);
  const { mode, source, endpoint } = value;
  if ((mode !== 'auto' && mode !== 'off' && mode !== 'custom') || typeof source !== 'string') throw badResult(action, method);
  const allowed = mode === 'custom' ? CUSTOM_KEYS : BASE_KEYS;
  if (Object.keys(value).some((k) => !allowed.has(k))) throw badResult(action, method);
  if (mode === 'auto' && (!AUTO_SOURCES.has(source) || endpoint !== undefined)) throw badResult(action, method);
  if (mode === 'off' && (source !== 'direct' || endpoint !== undefined)) throw badResult(action, method);
  if (mode === 'custom' && (source !== 'custom' || !isSafe(endpoint, 512))) throw badResult(action, method);
  const noProxy = value.noProxy.map((item) => {
    if (!isSafe(item, 255)) throw badResult(action, method);
    return item;
  });
  return { revision: value.revision, mode, source: source as DaemonProxySource, ...(mode === 'custom' ? { endpoint: endpoint as string } : {}), noProxy };
}

function normalizeError(error: unknown, action: DaemonProxyAction, method: string): DaemonProxyRequestError {
  if (error instanceof DaemonProxyRequestError) return error;
  if (error instanceof ClientError) {
    const dispatch: DaemonProxyDispatch = error.code === 'SUBMIT_OUTCOME_UNKNOWN' ? 'unknown' : error.dispatch;
    const rev = error instanceof DomainError && error.code === 'PROXY_REVISION_CONFLICT' && isRec(error.data) && isRev(error.data.currentRevision)
      ? error.data.currentRevision : null;
    return new DaemonProxyRequestError(error.code, action, dispatch, method, rev);
  }
  const c = isRec(error) ? error : {};
  const code = typeof c.code === 'string' ? c.code : 'CLIENT_ERROR';
  const dispatch: DaemonProxyDispatch = code === 'SUBMIT_OUTCOME_UNKNOWN' ? 'unknown'
    : c.dispatch === 'not-dispatched' || c.dispatch === 'dispatched' ? c.dispatch : 'unknown';
  return new DaemonProxyRequestError(code, action, dispatch, method);
}

export function createDaemonProxyApi(input: DaemonProxyApiInput): DaemonProxyApi | undefined {
  const proxy = input.client.daemon?.proxy;
  const getRefusal = accessRefusal(input.methodAccess, 'daemon.proxy.get');
  const setRefusal = accessRefusal(input.methodAccess, 'daemon.proxy.set');
  const testRefusal = accessRefusal(input.methodAccess, 'daemon.proxy.test');
  const canGet = typeof proxy?.get === 'function' && getRefusal === null;
  const canSet = typeof proxy?.set === 'function' && setRefusal === null;
  const canTest = typeof proxy?.test === 'function' && testRefusal === null;
  if (!canGet && !canSet && !canTest) return undefined;

  return {
    ...(canGet ? {
      get: async (signal?: AbortSignal) => {
        try { return checkSettings(await proxy.get({}, signal ? { signal } : undefined), 'get', 'daemon.proxy.get'); }
        catch (e) { throw normalizeError(e, 'get', 'daemon.proxy.get'); }
      },
    } : getRefusal ? { getRefusal } : {}),
    ...(canSet ? {
      set: async (next: DaemonProxySetInput) => {
        const params: DaemonProxySetParams = next.mode === 'custom'
          ? { expectedRevision: next.expectedRevision, mode: 'custom', endpoint: next.endpoint ?? '', noProxy: [...next.noProxy] }
          : { expectedRevision: next.expectedRevision, mode: next.mode, noProxy: [...next.noProxy] };
        try {
          const checked = checkSettings(await proxy.set(params), 'set', 'daemon.proxy.set');
          if (!matchesWritePostcondition(checked, next)) throw badResult('set', 'daemon.proxy.set');
          return checked;
        } catch (e) { throw normalizeError(e, 'set', 'daemon.proxy.set'); }
      },
    } : setRefusal ? { setRefusal } : {}),
    ...(canTest ? {
      test: async (next: DaemonProxyTestInput) => {
        if (!isRev(next.expectedRevision)) {
          throw new DaemonProxyRequestError('INVALID_ARGUMENT', 'test', 'not-dispatched', 'daemon.proxy.test');
        }
        const params: DaemonProxyTestParams = { expectedRevision: next.expectedRevision };
        try {
          const checked = validateTestResult(await proxy.test(params), next.expectedRevision);
          if (!checked) throw badResult('test', 'daemon.proxy.test');
          return checked;
        } catch (e) { throw normalizeError(e, 'test', 'daemon.proxy.test'); }
      },
    } : testRefusal ? { testRefusal } : {}),
  };
}
