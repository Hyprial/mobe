/**
 * Decision record (ppx-n6-gui daemon proxy API port, 2026-12-12):
 * - Single GUI adapter for daemon.proxy.get/set built from the admitted connection outside views,
 *   guarded by methodAccess. Absent when both methods are refused; read-only keeps setRefusal.
 * - Validates closed contract/daemon-request/daemon-proxy.md shapes (no extra keys, no `@`/control
 *   chars in endpoint/noProxy) and write postconditions (matching mode, revision in
 *   [expected, expected+1], no spurious exclusions on empty write, same-revision unchanged fields).
 * - Malformed reads are dispatched; malformed/mismatched writes are unknown and never retry.
 *   Machine-only error text (no secrets); extracts currentRevision on 409 only.
 */
import { ClientError, DomainError, accessRefusal, type MethodAccess, type MethodRefusal } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';
import type { DaemonProxySetParams } from '../../../../client/generated/types';

export type DaemonProxyMode = 'auto' | 'off' | 'custom';
export type DaemonProxySource = 'environment' | 'system' | 'direct' | 'unavailable' | 'custom';
export type DaemonProxyAction = 'get' | 'set';
export type DaemonProxyDispatch = 'not-dispatched' | 'dispatched' | 'unknown';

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
  readonly getRefusal?: MethodRefusal;
  readonly setRefusal?: MethodRefusal;
}

export interface DaemonProxyApiInput {
  readonly client: Pick<GeneratedClient, 'daemon'>;
  readonly methodAccess?: MethodAccess;
}

const AUTO_SOURCES = new Set<string>(['environment', 'system', 'direct', 'unavailable']);
const BASE_KEYS = new Set(['revision', 'mode', 'source', 'noProxy']);
const CUSTOM_KEYS = new Set(['revision', 'mode', 'source', 'noProxy', 'endpoint']);
const CTRL = /[\u0000-\u001F\u007F]/;

const isRec = (v: unknown): v is Readonly<Record<string, unknown>> => v !== null && typeof v === 'object' && !Array.isArray(v);
const isRev = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
const isSafe = (v: unknown, max: number): v is string =>
  typeof v === 'string' && v.trim().length > 0 && v.length <= max && !v.includes('@') && !CTRL.test(v);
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
  const canGet = typeof proxy?.get === 'function' && getRefusal === null;
  const canSet = typeof proxy?.set === 'function' && setRefusal === null;
  if (!canGet && !canSet) return undefined;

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
  };
}
