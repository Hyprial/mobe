/**
 * Decision record (ppx-n6-gui daemon proxy controller, 2026-12-12):
 * - Calls daemon.proxy.get only on open (and on connection rebind while open). Aborts in-flight
 *   reads and fences late read/write replies by generation token on dismissal and rebind.
 * - Single shared write path for Save/Reset with synchronous inFlightRef double-submit guard.
 * - Rejects/clears `@` in endpoint and exclusions before dispatch; verifies write postconditions
 *   (mode, revision in [expected, expected+1], same-revision unchanged fields), preserving draft
 *   with Reload and no success toast on mismatch/conflict/unknown outcome.
 * - N7: explicit daemon.proxy.test on saved revision only (no auto-dispatch/retry/draft save/toasts),
 *   fenced by generation token, validated against bound revision, cleared on edit/reload/write/error/close.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { methodRefusal } from '../../../../client';
import { useNotify, useNotifyUnavailable } from '../../../../components/notifications';
import {
  DaemonProxyRequestError,
  matchesWritePostcondition,
  validateTestResult,
  type DaemonProxyApi,
  type DaemonProxyMode,
  type DaemonProxySetInput,
  type DaemonProxySettings,
  type DaemonProxyTestResult,
} from '../api/daemon-proxy-api';

export const MODE_OPTIONS: readonly { readonly id: DaemonProxyMode; readonly label: string; readonly hint: string }[] = [
  { id: 'auto', label: '自动', hint: '跟随启动环境与系统代理。' },
  { id: 'off', label: '关闭', hint: '不经代理，直连网络。' },
  { id: 'custom', label: '自定义', hint: '使用下方 HTTP 代理地址。' },
];

type BusyKind = 'idle' | 'loading' | 'saving' | 'resetting' | 'testing';
interface Feedback {
  readonly kind: 'read-error' | 'conflict' | 'outcome-unknown' | 'write-error' | 'test-error';
  readonly tone: 'warning' | 'danger';
  readonly message: string;
  readonly offerReload: boolean;
}

const UNREAD_HINT = '选择模式后可填写配置。';
const ENDPOINT_AT_ERR = '已清除包含凭据的地址，代理地址不能包含用户名或密码。';
const NO_PROXY_AT_ERR = '已清除包含凭据的排除地址，排除地址不能包含用户名或密码。';
const MODE_LABELS: Readonly<Record<DaemonProxyMode, string>> = { auto: '自动', off: '关闭', custom: '自定义' };
const READ_ERRORS: Readonly<Record<string, string>> = {
  CALLER_NOT_AUTHORIZED: '当前会话没有读取本机代理设置的权限，请在本机操作入口重试。',
  LOCAL_OPERATOR_REQUIRED: '当前会话没有读取本机代理设置的权限，请在本机操作入口重试。',
  SERVICE_UNAVAILABLE: '代理配置存储当前无法读取，请检查本机服务状态后重新读取。',
  DAEMON_PROXY_RESULT_INVALID: '代理设置返回格式异常，请稍后重新读取。',
};
const SOURCE_HINTS: Readonly<Record<string, string>> = {
  environment: '当前来源：启动环境变量代理。',
  system: '当前来源：系统代理设置。',
  custom: '当前来源：自定义 HTTP 代理。',
  unavailable: '当前来源：未生效（检测到无效代理，不会回退直连）。',
};
const isRefused = (code: string) => code === 'CALLER_NOT_AUTHORIZED' || code === 'LOCAL_OPERATOR_REQUIRED';
const hasAt = (v: string) => v.includes('@');
const parseNoProxy = (raw: string) => raw.split(/[\r\n,]+/).map((s) => s.trim()).filter(Boolean);
const sourceHintFor = (s: DaemonProxySettings) =>
  SOURCE_HINTS[s.source] ?? (s.mode === 'off' ? '当前来源：直连（已关闭代理）。' : '当前来源：直连（未检测到代理）。');

function writeErrorFeedback(error: unknown, action: 'save' | 'reset', mode: DaemonProxyMode | null, canReload: boolean): Feedback {
  const err = error instanceof DaemonProxyRequestError ? error : null;
  const verb = action === 'reset' ? '重置' : '保存';
  if (err?.code === 'PROXY_REVISION_CONFLICT') {
    const rev = err.currentRevision !== null ? `（当前修订 #${err.currentRevision}）` : '';
    return { kind: 'conflict', tone: 'warning', message: `代理设置已在其他位置更新${rev}，当前草稿已保留。请先重新读取最新设置。`, offerReload: canReload };
  }
  if (err?.code === 'DAEMON_PROXY_RESULT_INVALID') {
    return { kind: 'outcome-unknown', tone: 'warning', message: `${verb}返回结果与当前请求不一致，当前草稿已保留。请先重新读取当前设置核对，不会自动重试。`, offerReload: canReload };
  }
  if (err?.code === 'SUBMIT_OUTCOME_UNKNOWN' || !err || err.dispatch === 'unknown') {
    return { kind: 'outcome-unknown', tone: 'warning', message: `${verb}结果未知，当前草稿已保留。请先重新读取当前设置核对，不会自动重试。`, offerReload: canReload };
  }
  const msg = err.code === 'INVALID_ARGUMENT'
    ? (mode === 'custom' ? '代理设置格式不符合要求，请检查代理地址与排除地址后重试。' : '排除地址格式不符合要求，请检查后重试。')
    : isRefused(err.code) ? '当前会话没有修改本机代理设置的权限，请在本机操作入口重试。'
    : err.code === 'SERVICE_UNAVAILABLE' ? '代理配置存储当前无法写入，原有配置已保留，请检查本机服务状态后重新读取。'
    : `${verb}代理设置失败，当前草稿已保留，请稍后重试。`;
  return { kind: 'write-error', tone: 'danger', message: msg, offerReload: canReload && err.code !== 'INVALID_ARGUMENT' && !isRefused(err.code) };
}

const TEST_ERRORS: Readonly<Record<string, string>> = {
  DAEMON_PROXY_RESULT_INVALID: '连接测试返回结果异常或与当前已保存修订不一致，请重新读取设置后再试。',
  CALLER_NOT_AUTHORIZED: '当前会话没有测试本机代理连接的权限，请在本机操作入口重试。',
  LOCAL_OPERATOR_REQUIRED: '当前会话没有测试本机代理连接的权限，请在本机操作入口重试。',
  SERVICE_UNAVAILABLE: '当前无法执行连接测试（可能处于网络隔离、策略未生效或本机已有测试正在进行），请稍后重试。',
  INVALID_ARGUMENT: '连接测试请求参数无效，请重新读取设置后再试。',
};

function testErrorFeedback(error: unknown, canReload: boolean): Feedback {
  const err = error instanceof DaemonProxyRequestError ? error : null;
  if (err?.code === 'PROXY_REVISION_CONFLICT') {
    const rev = err.currentRevision !== null ? `（当前修订 #${err.currentRevision}）` : '';
    return { kind: 'conflict', tone: 'warning', message: `代理设置已在其他位置更新${rev}，请先重新读取最新设置后再测试。`, offerReload: canReload };
  }
  const code = err?.code ?? '';
  return {
    kind: 'test-error',
    tone: 'danger',
    message: TEST_ERRORS[code] ?? '连接测试请求未能完成，未自动重试，请稍后重试。',
    offerReload: canReload && (code === 'DAEMON_PROXY_RESULT_INVALID' || code === 'SERVICE_UNAVAILABLE' || code === 'INVALID_ARGUMENT'),
  };
}

export function useDaemonProxyController({ open, api }: { readonly open: boolean; readonly api?: DaemonProxyApi }) {
  const notify = useNotify();
  const notifyUnavailable = useNotifyUnavailable();
  const [saved, setSaved] = useState<DaemonProxySettings | null>(null);
  const [mode, setMode] = useState<DaemonProxyMode | null>(null);
  const [endpoint, setEndpoint] = useState('');
  const [noProxyText, setNoProxyText] = useState('');
  const [endpointError, setEndpointError] = useState<string | undefined>(undefined);
  const [noProxyError, setNoProxyError] = useState<string | undefined>(undefined);
  const [busyKind, setBusyKind] = useState<BusyKind>('idle');
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [testResult, setTestResult] = useState<DaemonProxyTestResult | null>(null);

  const genRef = useRef(0);
  const inFlightRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const unavailableRef = useRef(notifyUnavailable);
  unavailableRef.current = notifyUnavailable;

  const hydrate = useCallback((next: DaemonProxySettings | null) => {
    setSaved(next);
    setMode(next ? next.mode : null);
    setEndpoint(next?.mode === 'custom' ? (next.endpoint ?? '') : '');
    setNoProxyText(next ? next.noProxy.join('\n') : '');
    setEndpointError(undefined);
    setNoProxyError(undefined);
    setFeedback(null);
    setTestResult(null);
  }, []);

  const runRead = useCallback((getPort: NonNullable<DaemonProxyApi['get']>) => {
    const token = ++genRef.current;
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    inFlightRef.current = true;
    setBusyKind('loading');
    setFeedback(null);
    setTestResult(null);
    void getPort(ac.signal).then(
      (res) => {
        if (token !== genRef.current || ac.signal.aborted) return;
        abortRef.current = null;
        inFlightRef.current = false;
        hydrate(res);
        setBusyKind('idle');
      },
      (err: unknown) => {
        if (token !== genRef.current || ac.signal.aborted) return;
        abortRef.current = null;
        inFlightRef.current = false;
        setBusyKind('idle');
        const refusal = methodRefusal(err);
        if (refusal) { unavailableRef.current('读取代理设置', refusal); return; }
        const code = err instanceof DaemonProxyRequestError ? err.code : '';
        setFeedback({ kind: 'read-error', tone: 'danger', message: READ_ERRORS[code] ?? '读取代理设置失败，请稍后重新读取。', offerReload: true });
      },
    );
  }, [hydrate]);

  useEffect(() => {
    const invalidate = () => { genRef.current += 1; inFlightRef.current = false; abortRef.current?.abort(); abortRef.current = null; };
    invalidate();
    hydrate(null);
    if (open && api?.get) runRead(api.get);
    else setBusyKind('idle');
    return invalidate;
  }, [open, api, hydrate, runRead]);

  const selectMode = useCallback((next: DaemonProxyMode) => {
    setMode(next);
    setTestResult(null);
    if (next !== 'custom') setEndpointError(undefined);
  }, []);

  const rejectCredentialPaste = useCallback((target: 'endpoint' | 'noProxy', v: string) => {
    if (!hasAt(v)) return false;
    setTestResult(null);
    if (target === 'endpoint') { setEndpoint(''); setEndpointError(ENDPOINT_AT_ERR); }
    else { setNoProxyText(''); setNoProxyError(NO_PROXY_AT_ERR); }
    return true;
  }, []);
  const changeEndpoint = useCallback((v: string) => {
    if (rejectCredentialPaste('endpoint', v)) return;
    setEndpoint(v);
    setTestResult(null);
    setEndpointError((p) => (p ? undefined : p));
  }, [rejectCredentialPaste]);
  const changeNoProxyText = useCallback((v: string) => {
    if (rejectCredentialPaste('noProxy', v)) return;
    setNoProxyText(v);
    setTestResult(null);
    setNoProxyError((p) => (p ? undefined : p));
  }, [rejectCredentialPaste]);

  const reload = useCallback(() => {
    if (open && api?.get && !inFlightRef.current && busyKind === 'idle') runRead(api.get);
  }, [open, api, busyKind, runRead]);

  const writeDisabled =
    busyKind !== 'idle' ||
    (Boolean(api?.set) && ((Boolean(api?.get) && saved === null) || feedback?.kind === 'conflict' || feedback?.kind === 'outcome-unknown'));
  const testDisabled =
    busyKind !== 'idle' ||
    (Boolean(api?.test) && ((Boolean(api?.get) && saved === null) || feedback?.kind === 'conflict' || feedback?.kind === 'outcome-unknown'));

  const submit = useCallback((action: 'save' | 'reset') => {
    if (inFlightRef.current) return;
    if (action === 'save') {
      if (noProxyError) return;
      if (mode === 'custom') {
        if (rejectCredentialPaste('endpoint', endpoint)) return;
        if (!endpoint.trim()) { setEndpointError('请填写代理地址。'); return; }
      }
      if (rejectCredentialPaste('noProxy', noProxyText)) return;
    }
    const subject = action === 'reset' ? '重置代理设置' : '保存代理设置';
    const fallback = action === 'reset' ? 'daemon-proxy-reset' : 'daemon-proxy-save';
    if (!api?.set) { notifyUnavailable(subject, api?.setRefusal ?? { source: fallback }); return; }
    if (!api.get && saved === null) { notifyUnavailable(subject, api.getRefusal ?? { source: fallback }); return; }
    if (writeDisabled || saved === null || (action === 'save' && mode === null)) return;

    const previous = saved;
    const payload: DaemonProxySetInput = action === 'reset'
      ? { expectedRevision: previous.revision, mode: 'auto', noProxy: [] }
      : mode === 'custom'
        ? { expectedRevision: previous.revision, mode: 'custom', endpoint: endpoint.trim(), noProxy: parseNoProxy(noProxyText) }
        : { expectedRevision: previous.revision, mode: mode!, noProxy: parseNoProxy(noProxyText) };

    const token = genRef.current;
    inFlightRef.current = true;
    setBusyKind(action === 'reset' ? 'resetting' : 'saving');
    setFeedback(null);
    setTestResult(null);
    setEndpointError(undefined);
    setNoProxyError(undefined);
    void api.set(payload).then(
      (res) => {
        if (token !== genRef.current) return;
        inFlightRef.current = false;
        setBusyKind('idle');
        if (!matchesWritePostcondition(res, payload, previous)) {
          setFeedback(writeErrorFeedback(new DaemonProxyRequestError('DAEMON_PROXY_RESULT_INVALID', 'set', 'unknown', 'daemon.proxy.set'), action, mode, Boolean(api.get)));
          return;
        }
        hydrate(res);
        notify({ tone: 'success', text: action === 'reset' ? '已重置代理设置。' : '已保存代理设置。' });
      },
      (err: unknown) => {
        if (token !== genRef.current) return;
        inFlightRef.current = false;
        setBusyKind('idle');
        const refusal = methodRefusal(err);
        if (refusal) { notifyUnavailable(subject, refusal); return; }
        setFeedback(writeErrorFeedback(err, action, mode, Boolean(api.get)));
      },
    );
  }, [api, endpoint, hydrate, mode, noProxyError, noProxyText, notify, notifyUnavailable, rejectCredentialPaste, saved, writeDisabled]);

  const save = useCallback(() => submit('save'), [submit]);
  const reset = useCallback(() => submit('reset'), [submit]);
  const testConnection = useCallback(() => {
    if (inFlightRef.current || busyKind !== 'idle') return;
    if (!api?.test) { notifyUnavailable('测试代理连接', api?.testRefusal ?? { source: 'daemon-proxy-test' }); return; }
    if (!api.get && saved === null) { notifyUnavailable('测试代理连接', api.getRefusal ?? { source: 'daemon-proxy-test' }); return; }
    if (testDisabled || saved === null) return;
    const expectedRevision = saved.revision;
    const token = genRef.current;
    inFlightRef.current = true;
    setBusyKind('testing');
    setFeedback(null);
    setTestResult(null);
    void api.test({ expectedRevision }).then(
      (res) => {
        if (token !== genRef.current) return;
        inFlightRef.current = false;
        setBusyKind('idle');
        const checked = validateTestResult(res, expectedRevision);
        if (!checked) setFeedback(testErrorFeedback(new DaemonProxyRequestError('DAEMON_PROXY_RESULT_INVALID', 'test', 'dispatched', 'daemon.proxy.test'), Boolean(api.get)));
        else setTestResult(checked);
      },
      (err: unknown) => {
        if (token !== genRef.current) return;
        inFlightRef.current = false;
        setBusyKind('idle');
        const refusal = methodRefusal(err);
        if (refusal) notifyUnavailable('测试代理连接', refusal);
        else setFeedback(testErrorFeedback(err, Boolean(api.get)));
      },
    );
  }, [api, busyKind, notifyUnavailable, saved, testDisabled]);

  const statusSummary = busyKind === 'loading' ? '正在读取…'
    : saved !== null ? `${MODE_LABELS[saved.mode]} · 修订 #${saved.revision}`
    : feedback?.kind === 'read-error' ? '读取失败'
    : '尚未读取';
  const modeHint = saved !== null && mode === saved.mode ? sourceHintFor(saved)
    : mode === null ? UNREAD_HINT
    : (MODE_OPTIONS.find((o) => o.id === mode)?.hint ?? UNREAD_HINT);

  return {
    statusSummary, savedRevision: saved?.revision ?? null, mode, modeHint, endpoint, noProxyText,
    endpointError, noProxyError, busyKind, feedback, testResult, writeDisabled, testDisabled,
    selectMode, changeEndpoint, rejectCredentialPaste, changeNoProxyText, reload, save, reset, testConnection,
  };
}
