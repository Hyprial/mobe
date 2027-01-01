/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P1 provider intent & login fix, 2026-12-12; P4 catalog & switch, 2026-12-12):
 * - The controller turns the provider port into `{model, actions}`. An action exists only when its port exists,
 *   so the view draws no control for an absent port; a call refused at runtime keeps the control and toasts
 *   through useNotifyUnavailable (§4.7).
 * - Only an explicitly approved list may register or start Magpie. The directory always requires a running gateway.
 * - Each list read pairs with `api.catalog` when admitted, sharing an AbortController and generation sequence
 *   so `entries` and `catalog` commit atomically from the same generation. `model.catalog` is `undefined` when
 *   the port lacks `catalog`, `null` for a list-only compatibility read or unavailable directory, and the validated object on
 *   success.
 * - `onSetEnabled` dispatches only for `provider` or `key` targets (never `account`) advertised by both the
 *   port (`methodAccess`) and the current `catalog` capabilities, on a non-stale running gateway with no active
 *   unknown latch. When `catalog` is `null` (modern client with pending/failed catalog read), all target
 *   mutations and credential submissions fail closed while preserving the list and refresh; `undefined` retains
 *   legacy manual fallback. Target gating uses exact capability booleans without inferring ownership, with
 *   neutral copy and secrets cleared first.
 * - Duplicate switch clicks are blocked via `switchBusy` until both verified read-back and the post-write
 *   directory refresh settle; if the refreshed list still shows the old state or the target disappeared (such
 *   as against the stateless Contract Mock), the controller reports an unconfirmed/changed warning with refresh
 *   guidance instead of success and never auto-retries. Its refresh action expires with the originating view
 *   or connection, even when the shell still displays the notification.
 * - `onOpenAdd` preserves caller inputs for V1 compatibility: an existing row passes `keepExisting: true` (pins
 *   the provider name and appends by omitting `new`), a new preset intent passes `new: true` (create-only `new:
 *   true`), and a manual entry detects whether the typed ID is already listed so existing IDs append explicitly
 *   without surprise while unknown IDs send `new: true`.
 * - Secrets arrive as a `take` function the view builds over an uncontrolled field: it reads the value and clears
 *   the field before anything is sent. The controller passes the value to the port and keeps it nowhere else.
 * - An unknown write outcome closes the dialog and latches writes; only a successful list read clears the latch.
 * - The list read is aborted on unmount and a late answer is dropped by a sequence number.
 * - Writes carry an epoch that unmount and a connection change both advance; a write answering in a later epoch
 *   changes nothing and reads nothing. A connection change also closes the dialog and clears the unknown latch,
 *   catalog snapshot and switch busy flag, which belonged to the old connection (critic-509 M4, 2026-12-09).
 */
import { useCredentialCheck } from './use-credential-check';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { methodRefusal } from '../../../client';
import type { UserProviderCatalogResult, UserProviderSetEnabledParams, UserProviderUpdateParams } from '../../../client/generated/types';
import { useNotify, useNotifyUnavailable } from '../../../components/notifications';
import {
  ProviderRequestError,
  refusedReadParameter,
  type AccountChange,
  type ProviderAccountsApi,
  type ProviderAction,
  type ProviderCredential,
  type ProviderEntry,
} from './provider-accounts-api';
import { failureCopy, gatewayRecovery, LOGIN_COPY, PAGE_COPY, READ_PARAMETER_REFUSAL, refusalSubject } from './provider-copy';
import {
  gatewayFromFailure,
  providerCapability,
  removalImpact,
  safeVerificationUrl,
  toProviderRows,
  validProviderName,
  type AddKeyMode,
  type AddMethod,
  type GatewayRecovery,
  type GatewayState,
  type ProviderDialogModel,
  type RemoveDialogModel,
  type ProviderKeysViewModel,
} from './provider-keys-view-model';
import { loginRunning, useSubscriptionLogin } from './use-subscription-login';

export type TakeSecret = () => string;

export interface AddPatch {
  readonly provider?: string;
  readonly method?: AddMethod;
}

export interface AddPreset {
  readonly provider?: string;
  readonly method?: AddMethod;
  readonly keepExisting?: boolean;
  readonly new?: boolean;
}

export interface ProviderKeysActions {
  readonly credentialCheck?: ReturnType<typeof useCredentialCheck>;
  readonly onRefresh: () => void;
  readonly onToggle: (provider: string) => void;
  readonly onSetEnabled?: (target: UserProviderSetEnabledParams, displayLabel?: string) => void;
  readonly onUpdate?: (target: UserProviderUpdateParams) => void;
  readonly onOpenAdd?: (preset?: AddPreset) => void;
  readonly onChangeAdd: (patch: AddPatch) => void;
  readonly onSubmitKey?: (take: TakeSecret) => void;
  readonly onBeginLogin?: () => void;
  readonly onSubmitCallback?: (take: TakeSecret) => void;
  readonly onCancelLogin: () => void;
  readonly onRecheckLogin: () => void;
  readonly onRetryLogin: () => void;
  readonly onCopyCode: () => void;
  readonly onAskRemove?: (provider: string, credential: ProviderCredential, displayLabel?: string) => void;
  readonly onConfirmRemove?: (impactVersion?: string) => void;
  readonly pi?: Pick<ProviderAccountsApi, 'tools' | 'models'>;
  readonly onCloseDialog: () => void;
}

type AddIntent = 'auto' | 'append' | 'create-only';

type DialogState =
  | {
      readonly kind: 'add';
      readonly provider: string;
      readonly method: AddMethod;
      readonly pinned: boolean;
      readonly intent: AddIntent;
      readonly busy: boolean;
      readonly error: string | null;
    }
  | { readonly kind: 'login' }
  | Omit<RemoveDialogModel, 'impact'>;

function resolveKeyMode(intent: AddIntent, provider: string, entries: readonly ProviderEntry[]): AddKeyMode {
  if (intent === 'append') return 'append';
  if (intent === 'create-only') return 'create';
  const trimmed = provider.trim();
  if (trimmed.length > 0 && entries.some((entry) => entry.provider === trimmed)) return 'append';
  return 'create';
}

function asFailure(error: unknown, action: ProviderAction): ProviderRequestError {
  return error instanceof ProviderRequestError ? error : new ProviderRequestError('CLIENT_ERROR', action, 'unknown');
}

async function diagnoseGateway(api: ProviderAccountsApi, { reason }: ProviderRequestError) {
  if (!api.tools || (reason !== 'service-unavailable' && reason !== 'gateway-offline' && reason !== 'gateway-identity')) {
    return gatewayRecovery(reason);
  }
  try {
    return gatewayRecovery(reason, await api.tools.inspect({ tool: 'magpie' }) ?? null);
  } catch {
    return gatewayRecovery(reason, null);
  }
}

function cleanSecret(value: string): string | null {
  const trimmed = value.trim();
  return trimmed.length > 0 && !/\s/.test(trimmed) ? trimmed : null;
}

function afterCopy(result: void | AccountChange, text: string) {
  if (result?.impactAfter === 'unknown') return text + ' 写入成功，模型可用性尚未核实。';
  if (result?.unavailable?.length) {
    return text + ' 以下成员已失去所选模型，请重新选择。' + result.unavailable.map(
      row => [row.agentId, row.member, row.model].join(' · '),
    ).join('、');
  }
  return text;
}

function switchSubject(target: unknown): string {
  if (target !== null && typeof target === 'object') {
    const record = target as Readonly<Record<string, unknown>>;
    if (record.scope === 'key') return '切换 Key 状态';
    if (record.scope === 'provider' && typeof record.provider === 'string' && validProviderName(record.provider)) {
      return `切换 ${record.provider} 状态`;
    }
    if (record.scope === 'account') return '切换账号状态';
  }
  return refusalSubject('set-enabled');
}

function canRemoveFromCatalog(
  catalog: UserProviderCatalogResult | null | undefined,
  provider: string,
  credential: ProviderCredential,
): boolean {
  const cap = providerCapability(catalog, provider);
  if (!cap) return true;
  if (credential.kind === 'key') {
    const keyCap = cap.keys.find((item) => item.keyId === credential.id);
    return keyCap ? keyCap.canRemove : false;
  }
  const acctCap = cap.accounts.find((item) => item.accountId === credential.id);
  return acctCap ? acctCap.canRemove : false;
}

function observeSwitchResult(
  entries: readonly ProviderEntry[],
  catalog: UserProviderCatalogResult | null | undefined,
  target: UserProviderSetEnabledParams,
): 'matched' | 'unchanged' | 'missing' {
  const entry = entries.find((item) => item.provider === target.provider);
  if (!entry) return 'missing';
  const cap = providerCapability(catalog, target.provider);
  if (target.scope === 'provider') {
    return entry.enabled === target.enabled && cap?.canSetEnabled === true ? 'matched' : 'unchanged';
  }
  const key = entry.keys.find((item) => item.keyId === target.keyId);
  if (!key) return 'missing';
  const keyCap = cap?.keys.find((item) => item.keyId === target.keyId);
  return key.enabled === target.enabled && keyCap?.canSetEnabled === true ? 'matched' : 'unchanged';
}

function settingsObserved(
  directory: UserProviderCatalogResult['directory'] | null | undefined,
  target: UserProviderUpdateParams,
): boolean {
  const row = directory?.providers.find((item) => item.provider === target.provider);
  const settings = target.settings;
  if (!row || !settings) return false;
  const selected = row.selected ?? [];
  const picks = settings.mode === 'best' ? JSON.stringify(selected) === JSON.stringify(settings.models)
    : settings.mode === 'selected' ? selected.length === settings.models.length && settings.models.every((id) => selected.includes(id))
    : true;
  return row.mode === settings.mode && row.unlisted === settings.unlisted
    && JSON.stringify(row.fallback ?? []) === JSON.stringify(settings.fallback) && picks;
}

type CheckedList = (
  signal: AbortSignal,
  request: (permission?: 'allow-start') => Promise<readonly ProviderEntry[]>,
) => Promise<{ value: readonly ProviderEntry[]; listOnly: boolean } | null>;

async function directoryRecovery(api: ProviderAccountsApi, listOnly: boolean, failure?: ProviderRequestError) {
  const hint = '本次仅显示账号列表，请更新客户端和后台后再添加或修改账号。';
  if (listOnly) return { title: '未读取服务商目录', hint, retry: PAGE_COPY.recheck };
  if (!failure) return undefined;
  if (refusedReadParameter(failure, 'user.provider.catalog')) {
    return { title: READ_PARAMETER_REFUSAL, hint, retry: PAGE_COPY.recheck };
  }
  return catalogReadFailure(await diagnoseGateway(api, failure));
}

function catalogReadFailure(recovery?: GatewayRecovery): GatewayRecovery {
  return {
    ...recovery,
    title: '服务商目录读取失败',
    hint: recovery ? `${recovery.title}。${recovery.hint}` : '当前仅可查看账号，请核对网关和访问权限后重新检查。',
    retry: recovery?.retry ?? PAGE_COPY.recheck,
  };
}

export function useProviderKeysController(
  api: ProviderAccountsApi,
  checkedList?: CheckedList,
): {
  readonly model: ProviderKeysViewModel;
  readonly actions: ProviderKeysActions;
} {
  const notify = useNotify();
  const notifyUnavailable = useNotifyUnavailable();
  const [gateway, setGateway] = useState<GatewayState>('loading');
  const [entries, setEntries] = useState<readonly ProviderEntry[]>([]);
  const [catalogState, setCatalogState] = useState<{
    readonly api: ProviderAccountsApi;
    readonly value: UserProviderCatalogResult | null | undefined;
    readonly recovery?: GatewayRecovery;
  }>(() => ({ api, value: api.catalog ? null : undefined }));
  const [refreshing, setRefreshing] = useState(false);
  const [switchBusyState, setSwitchBusyState] = useState<{
    readonly api: ProviderAccountsApi;
    readonly busy: boolean;
  }>(() => ({ api, busy: false }));
  const [outcomeUnknown, setOutcomeUnknown] = useState(false);
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());
  const [dialog, setDialog] = useState<DialogState | null>(null);
  const sequence = useRef(0);
  const reader = useRef<AbortController | null>(null);
  const epoch = useRef(0);
  const switchBusyRef = useRef(false);
  const refreshingRef = useRef(false);

  const currentCatalog = catalogState.api === api ? catalogState.value : null;
  const recovery = catalogState.api === api ? catalogState.recovery : undefined;
  const isSwitchBusy = switchBusyState.api === api && switchBusyState.busy;

  const setSwitchBusyFor = useCallback((busy: boolean) => {
    switchBusyRef.current = busy;
    setSwitchBusyState({ api, busy });
  }, [api]);

  const refused = useCallback((failure: ProviderRequestError) => {
    const refusal = methodRefusal(failure);
    notifyUnavailable(refusalSubject(failure.action), refusal ?? { code: failure.code });
  }, [notifyUnavailable]);

  const refresh = useCallback(async (reveal?: string): Promise<{ readonly entries: readonly ProviderEntry[]; readonly catalog: UserProviderCatalogResult | null | undefined } | null> => {
    reader.current?.abort();
    const controller = new AbortController();
    reader.current = controller;
    const mine = ++sequence.current;
    refreshingRef.current = true;
    setRefreshing(true);
    const { signal } = controller;
    const read = checkedList
      ? checkedList(signal, permission => permission ? api.list(signal, permission) : api.list(signal))
      : api.list(signal).then(value => ({ value, listOnly: false }));
    return read.then(
      async result => {
        if (!result || signal.aborted || mine !== sequence.current) return null;
        const { value: next, listOnly } = result;
        const catalogOutcome = !listOnly && api.catalog
          ? await api.catalog(controller.signal).then(
              (value) => ({ ok: true as const, value }),
              (error: unknown) => ({ ok: false as const, failure: asFailure(error, 'catalog') }),
            )
          : null;
        if (mine !== sequence.current) return null;
        const recovery = await directoryRecovery(api, listOnly, catalogOutcome && !catalogOutcome.ok ? catalogOutcome.failure : undefined);
        if (mine !== sequence.current) return null;
        setEntries(next);
        const value = catalogOutcome?.ok ? catalogOutcome.value : listOnly || api.catalog ? null : undefined;
        if (value === null) setDialog(previous => previous?.kind === 'login' ? previous : null);
        setCatalogState({ api, value, recovery });
        setGateway('running');
        setOutcomeUnknown(false);
        refreshingRef.current = false;
        setRefreshing(false);
        if (reveal) setExpanded(new Set([reveal]));
        return { entries: next, catalog: value };
      },
      async (error: unknown) => {
        controller.abort();
        if (mine !== sequence.current) return null;
        const failure = asFailure(error, 'list');
        const recovery = await diagnoseGateway(api, failure);
        if (mine !== sequence.current) return null;
        setCatalogState({ api, value: api.catalog ? null : undefined, recovery });
        setDialog(previous => previous?.kind === 'login' ? previous : null);
        refreshingRef.current = false;
        setRefreshing(false);
        setGateway(gatewayFromFailure(failure.code));
        if (methodRefusal(failure)) refused(failure);
        return null;
      },
    );
  }, [api, checkedList, refused]);

  useEffect(() => {
    void refresh();
    return () => {
      sequence.current += 1;
      refreshingRef.current = false;
      reader.current?.abort();
    };
  }, [refresh]);

  useEffect(() => {
    setDialog(null);
    setOutcomeUnknown(false);
    setCatalogState({ api, value: api.catalog ? null : undefined });
    switchBusyRef.current = false;
    setSwitchBusyState({ api, busy: false });
    return () => {
      epoch.current += 1;
      switchBusyRef.current = false;
    };
  }, [api]);

  const latchUnknown = useCallback(() => {
    setOutcomeUnknown(true);
    setDialog(null);
  }, []);

  const subscription = useSubscriptionLogin(api, {
    onDone: (provider) => { void refresh(provider); },
    onCanceled: () => { void refresh(); },
    onRefused: refused,
    onUnknown: latchUnknown,
  });

  const openAdd = useCallback((preset?: AddPreset) => {
    const method: AddMethod = preset?.method ?? (api.importKey ? 'api-key' : 'subscription');
    if (currentCatalog === null) {
      notifyUnavailable(refusalSubject(method === 'subscription' ? 'begin-login' : 'import-key'), {
        source: 'user.provider.catalog',
      });
      return;
    }
    const provider = preset?.provider ?? '';
    if (provider.length > 0) {
      const cap = providerCapability(currentCatalog, provider);
      if (cap && ((method === 'api-key' && !cap.canImportKey) || (method === 'subscription' && !cap.canAddAccount))) {
        notify({ tone: 'warning', text: PAGE_COPY.actionDisallowed });
        return;
      }
    }
    const explicitAppend = preset?.keepExisting === true;
    const explicitCreate = !explicitAppend && preset?.new === true;
    const pinned = explicitAppend || (provider.length > 0 && !explicitCreate);
    const intent: AddIntent = explicitAppend ? 'append' : explicitCreate ? 'create-only' : 'auto';
    setDialog({ kind: 'add', provider, method, pinned, intent, busy: false, error: null });
  }, [api.importKey, currentCatalog, notify, notifyUnavailable]);

  const changeAdd = useCallback((patch: AddPatch) => {
    setDialog((current) => {
      if (current?.kind !== 'add') return current;
      const provider = current.pinned ? current.provider : (patch.provider ?? current.provider);
      const method = patch.method ?? current.method;
      return { ...current, provider, method, error: null };
    });
  }, []);

  const addFailed = useCallback((failure: ProviderRequestError) => {
    if (methodRefusal(failure)) {
      setDialog((current) => (current?.kind === 'add' ? { ...current, busy: false } : current));
      refused(failure);
      return;
    }
    const copy = failureCopy(failure);
    if (copy.kind === 'unknown') {
      latchUnknown();
      return;
    }
    setDialog((current) => (current?.kind === 'add' ? { ...current, busy: false, error: copy.text } : current));
  }, [latchUnknown, refused]);

  const submitKey = useCallback((take: TakeSecret) => {
    const importKey = api.importKey;
    if (!importKey || dialog?.kind !== 'add' || dialog.busy || gateway !== 'running' || outcomeUnknown) return;
    if (currentCatalog === null) {
      notifyUnavailable(refusalSubject('import-key'), { source: 'user.provider.catalog' });
      return;
    }
    const raw = take();
    const provider = dialog.provider.trim();
    if (!validProviderName(provider)) {
      setDialog({ ...dialog, error: PAGE_COPY.badProviderName });
      return;
    }
    const cap = providerCapability(currentCatalog, provider);
    if (cap && !cap.canImportKey) {
      setDialog({ ...dialog, error: PAGE_COPY.actionDisallowed });
      return;
    }
    const secret = cleanSecret(raw);
    if (secret === null) {
      setDialog({ ...dialog, error: PAGE_COPY.badKey });
      return;
    }
    const createOnly = resolveKeyMode(dialog.intent, provider, entries) === 'create';
    const mine = epoch.current;
    setDialog({ ...dialog, busy: true, error: null });
    importKey({ provider, secret, createOnly }).then(
      () => {
        if (mine !== epoch.current) return;
        setDialog(null);
        notify({ tone: 'success', text: PAGE_COPY.keySaved, autoDismiss: true });
        void refresh(provider);
      },
      (error: unknown) => {
        if (mine !== epoch.current) return;
        const failure = asFailure(error, 'import-key');
        if (!createOnly && failure.code === 'MODEL_CONFIGURATION_CONFLICT') {
          setDialog((current) => (current?.kind === 'add' ? { ...current, busy: false, error: PAGE_COPY.actionDisallowed } : current));
          void refresh();
          return;
        }
        addFailed(failure);
      },
    );
  }, [addFailed, api.importKey, currentCatalog, dialog, entries, gateway, notify, notifyUnavailable, outcomeUnknown, refresh]);

  const beginLogin = useCallback(() => {
    if (!api.beginLogin || dialog?.kind !== 'add' || dialog.busy || gateway !== 'running' || outcomeUnknown) return;
    if (currentCatalog === null) {
      notifyUnavailable(refusalSubject('begin-login'), { source: 'user.provider.catalog' });
      return;
    }
    const provider = dialog.provider.trim();
    if (!validProviderName(provider)) {
      setDialog({ ...dialog, error: PAGE_COPY.badProviderName });
      return;
    }
    const cap = providerCapability(currentCatalog, provider);
    if (cap && !cap.canAddAccount) {
      setDialog({ ...dialog, error: PAGE_COPY.actionDisallowed });
      return;
    }
    setDialog({ kind: 'login' });
    subscription.begin(provider);
  }, [api.beginLogin, currentCatalog, dialog, gateway, notifyUnavailable, outcomeUnknown, subscription]);

  const closeDialog = useCallback(() => {
    if (dialog?.kind === 'login') {
      if (subscription.login && loginRunning(subscription.login.phase)) {
        subscription.cancel();
        return;
      }
      subscription.close();
    }
    if (dialog && 'busy' in dialog && dialog.busy) return;
    setDialog(null);
  }, [dialog, subscription]);

  const askRemove = useCallback((provider: string, credential: ProviderCredential, displayLabel?: string) => {
    if (currentCatalog === null) {
      notifyUnavailable(refusalSubject('remove'), { source: 'user.provider.catalog' });
      return;
    }
    if (!canRemoveFromCatalog(currentCatalog, provider, credential)) {
      notify({ tone: 'warning', text: PAGE_COPY.actionDisallowed });
      return;
    }
    setDialog({ kind: 'remove', provider, credential, displayLabel, busy: false, error: null });
  }, [currentCatalog, notify, notifyUnavailable]);

  const confirmRemove = useCallback((impactVersion?: string) => {
    const remove = api.removeCredential;
    if (!remove || dialog?.kind !== 'remove' || dialog.busy || dialog.returnOnly || refreshingRef.current
      || gateway !== 'running' || outcomeUnknown) return;
    if (currentCatalog === null) {
      notifyUnavailable(refusalSubject('remove'), { source: 'user.provider.catalog' });
      return;
    }
    if (!canRemoveFromCatalog(currentCatalog, dialog.provider, dialog.credential)) {
      setDialog({ ...dialog, busy: false, error: PAGE_COPY.actionDisallowed });
      return;
    }
    const mine = epoch.current;
    setDialog({ ...dialog, busy: true, error: null });
    const request = impactVersion === undefined ? remove(dialog.provider, dialog.credential)
      : remove(dialog.provider, dialog.credential, impactVersion);
    request.then(
      (result) => {
        if (mine !== epoch.current) return;
        setDialog(null);
        notify({ tone: 'success', text: afterCopy(result, PAGE_COPY.removed), autoDismiss: true });
        void refresh();
      },
      (error: unknown) => {
        if (mine !== epoch.current) return;
        const failure = asFailure(error, 'remove');
        if (failure.code === 'PREVIEW_STALE') {
          setDialog(null);
          notify({ tone: 'warning', text: '影响范围已变化，请重新核对后再确认。' });
          void refresh();
          return;
        }
        if (methodRefusal(failure)) {
          setDialog((current) => (current?.kind === 'remove' ? { ...current, busy: false, returnOnly: true } : current));
          refused(failure);
          return;
        }
        const copy = failureCopy(failure);
        if (copy.kind === 'unknown') {
          latchUnknown();
          return;
        }
        if (copy.kind === 'refresh') {
          setDialog(null);
          notify({ tone: 'info', text: copy.text, autoDismiss: true });
          void refresh();
          return;
        }
        setDialog((current) => (current?.kind === 'remove' ? { ...current, busy: false, error: copy.text } : current));
      },
    );
  }, [api.removeCredential, currentCatalog, dialog, gateway, latchUnknown, notify, notifyUnavailable, outcomeUnknown, refresh, refused]);

  const setEnabled = useCallback((target: UserProviderSetEnabledParams) => {
    if (switchBusyRef.current || gateway !== 'running' || outcomeUnknown || refreshingRef.current) return;
    const write = api.setEnabled;
    if (!write) {
      notifyUnavailable(switchSubject(target), { source: 'user.provider.setEnabled' });
      return;
    }
    if (!target || typeof target !== 'object') return;
    if (target.scope !== 'provider' && target.scope !== 'key') {
      notifyUnavailable(switchSubject(target), { source: 'user.provider.setEnabled', code: 'UNSUPPORTED_CAPABILITY' });
      return;
    }
    if (typeof target.provider !== 'string' || !validProviderName(target.provider) || typeof target.enabled !== 'boolean') {
      return;
    }
    if (target.scope === 'provider' && target.keyId !== undefined) {
      notifyUnavailable(switchSubject(target), { source: 'user.provider.setEnabled', code: 'UNSUPPORTED_CAPABILITY' });
      return;
    }
    if (target.scope === 'key' && (typeof target.keyId !== 'string' || target.keyId.length === 0 || target.keyId.length > 512)) {
      notifyUnavailable(switchSubject(target), { source: 'user.provider.setEnabled', code: 'UNSUPPORTED_CAPABILITY' });
      return;
    }
    if (!currentCatalog) {
      notifyUnavailable(switchSubject(target), { source: 'user.provider.setEnabled' });
      return;
    }
    const entry = entries.find((item) => item.provider === target.provider);
    const cap = providerCapability(currentCatalog, target.provider);
    if (!entry || !cap) {
      notifyUnavailable(switchSubject(target), { source: 'user.provider.setEnabled', code: 'UNSUPPORTED_CAPABILITY' });
      return;
    }
    if (target.scope === 'provider') {
      if (!cap.canSetEnabled) {
        notifyUnavailable(switchSubject(target), { source: 'user.provider.setEnabled', code: 'UNSUPPORTED_CAPABILITY' });
        return;
      }
    } else {
      const hasKey = entry.keys.some((item) => item.keyId === target.keyId);
      const keyCap = cap.keys.find((item) => item.keyId === target.keyId);
      if (!hasKey || !keyCap || !keyCap.canSetEnabled) {
        notifyUnavailable(switchSubject(target), { source: 'user.provider.setEnabled', code: 'UNSUPPORTED_CAPABILITY' });
        return;
      }
    }

    const payload: UserProviderSetEnabledParams = target.scope === 'key'
      ? { provider: target.provider, scope: 'key', keyId: target.keyId!, enabled: target.enabled }
      : { provider: target.provider, scope: 'provider', enabled: target.enabled };
    const mine = epoch.current;
    setSwitchBusyFor(true);
    if (!payload.enabled && target.impactVersion !== undefined) payload.impactVersion = target.impactVersion;
    write(payload).then(
      (result) => {
        if (mine !== epoch.current) return;
        void refresh().then((refreshed) => {
          if (mine !== epoch.current) return;
          setSwitchBusyFor(false);
          if (!refreshed && !result) return;
          const observed = refreshed && observeSwitchResult(refreshed.entries, refreshed.catalog, payload);
          if (observed === 'matched') {
            notify({
              tone: 'success',
              text: payload.enabled ? PAGE_COPY.enabledSaved : afterCopy(result, PAGE_COPY.disabledSaved),
              autoDismiss: true,
            });
            return;
          }
          const status = !refreshed?.catalog
            ? '当前开关状态未确认，请刷新列表核对。'
            : observed === 'missing' ? PAGE_COPY.switchTargetChanged : PAGE_COPY.switchStateUnconfirmed;
          notify({
            tone: 'warning',
            text: payload.enabled || !result ? status : afterCopy(result, '停用请求已成功。' + status),
            action: {
              label: '刷新列表',
              onSelect: () => {
                if (mine !== epoch.current) {
                  notifyUnavailable('刷新列表', { source: 'user.provider.list' });
                  return;
                }
                void refresh();
              },
            },
          });
        });
      },
      (error: unknown) => {
        if (mine !== epoch.current) return;
        const failure = asFailure(error, 'set-enabled');
        if (failure.code === 'PREVIEW_STALE') {
          notify({ tone: 'warning', text: '影响范围已变化，请重新核对后再确认。' });
          void refresh().finally(() => {
            if (mine === epoch.current) setSwitchBusyFor(false);
          });
          return;
        }
        const refusal = methodRefusal(failure);
        if (refusal) {
          setSwitchBusyFor(false);
          notifyUnavailable(switchSubject(payload), refusal);
          return;
        }
        const copy = failureCopy(failure);
        if (copy.kind === 'unknown') {
          setSwitchBusyFor(false);
          latchUnknown();
          return;
        }
        if (copy.kind === 'refresh') {
          const isConflict = failure.code === 'MODEL_CONFIGURATION_CONFLICT';
          notify({
            tone: isConflict ? 'warning' : 'info',
            text: copy.text,
            autoDismiss: !isConflict,
          });
          void refresh().finally(() => {
            if (mine === epoch.current) setSwitchBusyFor(false);
          });
          return;
        }
        setSwitchBusyFor(false);
        notify({ tone: 'error', text: copy.text });
      },
    );
  }, [api.setEnabled, currentCatalog, entries, gateway, latchUnknown, notify, notifyUnavailable, outcomeUnknown, refresh, setSwitchBusyFor]);

  const updateProvider = useCallback(async (target: UserProviderUpdateParams) => {
    if (switchBusyRef.current || refreshingRef.current || outcomeUnknown || gateway !== 'running') return;
    const row = currentCatalog?.directory?.providers.find((item) => item.provider === target.provider);
    const exists = entries.some((item) => item.provider === target.provider);
    const allowed = target.action === 'create'
      ? currentCatalog?.directory && !row && !exists && target.custom && validProviderName(target.provider)
      : exists && row?.revision && row.revision === target.expectedRevision
        && currentCatalog?.capabilities.some((item) => item.provider === target.provider && item.canSetEnabled)
        && (target.action === 'save' ? row.canEditModels && target.settings : target.confirm === true);
    if (!api.update || !allowed) {
      notify({ tone: 'warning', text: PAGE_COPY.actionDisallowed });
      return;
    }
    const mine = epoch.current;
    setSwitchBusyFor(true);
    try {
      await api.update(target);
      if (mine !== epoch.current) return;
      setExpanded(new Set());
      const updated = await refresh();
      if (mine !== epoch.current) return;
      const after = updated?.entries ?? null;
      if (!after || after.some((item) => item.provider === target.provider) !== (target.action !== 'remove')) {
        latchUnknown();
        return;
      }
      if (target.action === 'save' && !settingsObserved(updated?.catalog?.directory, target)) {
        notify({ tone: 'warning', text: PAGE_COPY.unknown });
        return;
      }
      const messages = { save: '已保存模型设置。', remove: '已移除供应商。', create: '已添加供应商。' };
      notify({ tone: 'success', text: messages[target.action], autoDismiss: true });
    } catch (error) {
      if (mine !== epoch.current) return;
      const failure = asFailure(error, 'update');
      const copy = failureCopy(failure);
      if (copy.kind === 'unknown' || failure.code === 'RESULT_INVALID') {
        setExpanded(new Set());
        latchUnknown();
      } else if (copy.kind === 'refresh') {
        setExpanded(new Set());
        notify({ tone: 'warning', text: copy.text });
        await refresh();
      } else if (methodRefusal(failure)) {
        refused(failure);
      } else {
        notify({ tone: 'error', text: copy.text });
      }
    } finally {
      if (mine === epoch.current) setSwitchBusyFor(false);
    }
  }, [api.update, currentCatalog, entries, gateway, latchUnknown, notify, outcomeUnknown, refresh, refused, setSwitchBusyFor]);

  const copyCode = useCallback(() => {
    const code = subscription.login?.userCode;
    if (!code) return;
    const clipboard = typeof navigator === 'undefined' ? undefined : navigator.clipboard;
    if (!clipboard) return;
    clipboard.writeText(code).then(
      () => notify({ tone: 'success', text: LOGIN_COPY.codeCopied, autoDismiss: true }),
      () => undefined,
    );
  }, [notify, subscription.login?.userCode]);

  const retryLogin = useCallback(() => {
    if (subscription.login) subscription.begin(subscription.login.provider);
  }, [subscription]);

  const model = useMemo<ProviderKeysViewModel>(() => {
    let dialogModel: ProviderDialogModel | null = null;
    if (dialog?.kind === 'add') {
      dialogModel = {
        kind: 'add',
        provider: dialog.provider,
        method: dialog.method,
        pinned: dialog.pinned,
        keyMode: resolveKeyMode(dialog.intent, dialog.provider, entries),
        busy: dialog.busy,
        error: dialog.error,
        canImportKey: api.importKey !== undefined,
        canLogin: api.beginLogin !== undefined,
      };
    } else if (dialog?.kind === 'remove') {
      const entry = entries.find((item) => item.provider === dialog.provider);
      dialogModel = { ...dialog, impact: entry ? removalImpact(entry, dialog.credential) : '' };
    } else if (dialog?.kind === 'login' && subscription.login) {
      const login = subscription.login;
      dialogModel = {
        kind: 'login',
        provider: login.provider,
        phase: login.phase,
        userCode: login.userCode,
        verificationUrl: safeVerificationUrl(login.verificationUrl),
        error: login.error,
        cancelRequested: login.cancelRequested,
        canCallback: api.submitCallback !== undefined,
        callbackBusy: login.callbackBusy,
        callbackError: login.callbackError,
      };
    }
    return {
      gateway,
      recovery,
      refreshing,
      outcomeUnknown,
      providers: gateway === 'running' ? toProviderRows(entries, expanded, currentCatalog?.directory) : [],
      ...(currentCatalog !== undefined ? { catalog: currentCatalog } : {}),
      switchBusy: isSwitchBusy,
      dialog: dialogModel,
      canAdd: api.importKey !== undefined || api.beginLogin !== undefined,
      canImportKey: api.importKey !== undefined,
      canLogin: api.beginLogin !== undefined,
      writable: gateway === 'running' && currentCatalog !== null,
      canRemove: api.removeCredential !== undefined,
    };
  }, [api, currentCatalog, dialog, entries, expanded, gateway, isSwitchBusy, outcomeUnknown, recovery, refreshing, subscription.login]);

  const credentialCheck = useCredentialCheck(api, entries, currentCatalog, expanded,
    refreshing || gateway !== 'running' || isSwitchBusy || outcomeUnknown || dialog !== null, (next, error) => {
      if (refreshingRef.current) return;
      const failed = { api, value: null, recovery: catalogReadFailure() };
      setEntries(next);
      setCatalogState(failed);
      void directoryRecovery(api, false, asFailure(error, 'catalog')).then(recovery => {
        setCatalogState(current => current === failed && recovery ? { ...failed, recovery } : current);
      });
    });
  const actions = useMemo<ProviderKeysActions>(() => ({
    credentialCheck,
    onRefresh: () => {
      if (recovery && refreshingRef.current) return;
      void refresh();
    },
    onToggle: (provider) => setExpanded((current) => {
      return current.has(provider) ? new Set() : new Set([provider]);
    }),
    ...(api.setEnabled ? { onSetEnabled: setEnabled } : {}),
    ...(api.update ? { onUpdate: updateProvider } : {}),
    ...(api.importKey || api.beginLogin ? { onOpenAdd: openAdd } : {}),
    pi: api.tools ? api : undefined,
    onChangeAdd: changeAdd,
    ...(api.importKey ? { onSubmitKey: submitKey } : {}),
    ...(api.beginLogin ? { onBeginLogin: beginLogin } : {}),
    ...(api.submitCallback ? { onSubmitCallback: subscription.submitCallback } : {}),
    onCancelLogin: subscription.cancel,
    onRecheckLogin: subscription.recheck,
    onRetryLogin: retryLogin,
    onCopyCode: copyCode,
    ...(api.removeCredential ? { onAskRemove: askRemove, onConfirmRemove: confirmRemove } : {}),
    onCloseDialog: closeDialog,
  }), [api, credentialCheck, askRemove, beginLogin, changeAdd, closeDialog, confirmRemove, copyCode, openAdd, recovery, refresh, retryLogin, setEnabled, submitKey, subscription, updateProvider]);

  return { model, actions };
}
