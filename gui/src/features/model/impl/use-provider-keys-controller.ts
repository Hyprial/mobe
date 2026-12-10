/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P4-plan §2.3, provider-settings.md v4.1 §3–§5):
 * - The controller turns the provider port into `{model, actions}`. An action exists only when its port exists,
 *   so the view draws no control for an absent port; a call refused at runtime keeps the control and toasts
 *   through useNotifyUnavailable (§4.7).
 * - Secrets arrive as a `take` function the view builds over an uncontrolled field: it reads the value and clears
 *   the field before anything is sent. The controller passes the value to the port and keeps it nowhere else.
 * - An unknown write outcome closes the dialog and latches the add button; only a successful list read clears
 *   the latch.
 * - The list read is aborted on unmount and a late answer is dropped by a sequence number.
 * - Writes carry an epoch that unmount and a connection change both advance; a write answering in a later epoch
 *   changes nothing and reads nothing. A connection change also closes the dialog and clears the unknown latch,
 *   which belonged to the old connection (critic-509 M4, 2026-12-09).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { methodRefusal } from '../../../client';
import { useNotify, useNotifyUnavailable } from '../../../components/notifications';
import {
  ProviderRequestError,
  type ProviderAccountsApi,
  type ProviderAction,
  type ProviderCredential,
  type ProviderEntry,
} from './provider-accounts-api';
import { failureCopy, LOGIN_COPY, PAGE_COPY, refusalSubject } from './provider-copy';
import {
  gatewayFromFailure,
  removalImpact,
  safeVerificationUrl,
  toProviderRows,
  validProviderName,
  type AddMethod,
  type GatewayState,
  type ProviderDialogModel,
  type ProviderKeysViewModel,
} from './provider-keys-view-model';
import { loginRunning, useSubscriptionLogin } from './use-subscription-login';

export type TakeSecret = () => string;

export interface AddPatch {
  readonly provider?: string;
  readonly method?: AddMethod;
  readonly keepExisting?: boolean;
}

export interface AddPreset {
  readonly provider: string;
  readonly method: AddMethod;
  readonly keepExisting?: boolean;
}

export interface ProviderKeysActions {
  readonly onRefresh: () => void;
  readonly onToggle: (provider: string) => void;
  readonly onOpenAdd?: (preset?: AddPreset) => void;
  readonly onChangeAdd: (patch: AddPatch) => void;
  readonly onSubmitKey?: (take: TakeSecret) => void;
  readonly onBeginLogin?: () => void;
  readonly onSubmitCallback?: (take: TakeSecret) => void;
  readonly onCancelLogin: () => void;
  readonly onRecheckLogin: () => void;
  readonly onRetryLogin: () => void;
  readonly onCopyCode: () => void;
  readonly onAskRemove?: (provider: string, credential: ProviderCredential) => void;
  readonly onConfirmRemove?: () => void;
  readonly onCloseDialog: () => void;
}

type DialogState =
  | { readonly kind: 'add'; readonly provider: string; readonly method: AddMethod; readonly keepExisting: boolean; readonly busy: boolean; readonly error: string | null }
  | { readonly kind: 'login' }
  | { readonly kind: 'remove'; readonly provider: string; readonly credential: ProviderCredential; readonly busy: boolean; readonly error: string | null };

function asFailure(error: unknown, action: ProviderAction): ProviderRequestError {
  return error instanceof ProviderRequestError ? error : new ProviderRequestError('CLIENT_ERROR', action, 'unknown');
}

function cleanSecret(value: string): string | null {
  const trimmed = value.trim();
  return trimmed.length > 0 && !/\s/.test(trimmed) ? trimmed : null;
}

export function useProviderKeysController(api: ProviderAccountsApi): {
  readonly model: ProviderKeysViewModel;
  readonly actions: ProviderKeysActions;
} {
  const notify = useNotify();
  const notifyUnavailable = useNotifyUnavailable();
  const [gateway, setGateway] = useState<GatewayState>('loading');
  const [entries, setEntries] = useState<readonly ProviderEntry[]>([]);
  const [refreshing, setRefreshing] = useState(false);
  const [outcomeUnknown, setOutcomeUnknown] = useState(false);
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());
  const [dialog, setDialog] = useState<DialogState | null>(null);
  const sequence = useRef(0);
  const reader = useRef<AbortController | null>(null);
  const epoch = useRef(0);

  const refused = useCallback((failure: ProviderRequestError) => {
    const refusal = methodRefusal(failure);
    notifyUnavailable(refusalSubject(failure.action), refusal ?? { code: failure.code });
  }, [notifyUnavailable]);

  const refresh = useCallback((reveal?: string) => {
    reader.current?.abort();
    const controller = new AbortController();
    reader.current = controller;
    const mine = ++sequence.current;
    setRefreshing(true);
    api.list(controller.signal).then(
      (next) => {
        if (mine !== sequence.current) return;
        setEntries(next);
        setGateway('running');
        setOutcomeUnknown(false);
        setRefreshing(false);
        if (reveal) setExpanded((current) => new Set(current).add(reveal));
      },
      (error: unknown) => {
        if (mine !== sequence.current) return;
        const failure = asFailure(error, 'list');
        setRefreshing(false);
        setGateway(gatewayFromFailure(failure.code));
        if (methodRefusal(failure)) refused(failure);
      },
    );
  }, [api, refused]);

  useEffect(() => {
    refresh();
    return () => {
      sequence.current += 1;
      reader.current?.abort();
    };
  }, [refresh]);

  useEffect(() => {
    setDialog(null);
    setOutcomeUnknown(false);
    return () => { epoch.current += 1; };
  }, [api]);

  const latchUnknown = useCallback(() => {
    setOutcomeUnknown(true);
    setDialog(null);
  }, []);

  const subscription = useSubscriptionLogin(api, {
    onDone: (provider) => refresh(provider),
    onRefused: refused,
    onUnknown: latchUnknown,
  });

  const openAdd = useCallback((preset?: AddPreset) => {
    const method: AddMethod = preset?.method ?? (api.importKey ? 'api-key' : 'subscription');
    setDialog({ kind: 'add', provider: preset?.provider ?? '', method, keepExisting: preset?.keepExisting ?? false, busy: false, error: null });
  }, [api.importKey]);

  const changeAdd = useCallback((patch: AddPatch) => {
    setDialog((current) => (current?.kind === 'add' ? { ...current, ...patch, error: null } : current));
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
    const raw = take();
    const importKey = api.importKey;
    if (!importKey || dialog?.kind !== 'add' || dialog.busy) return;
    const provider = dialog.provider.trim();
    if (!validProviderName(provider)) {
      setDialog({ ...dialog, error: PAGE_COPY.badProviderName });
      return;
    }
    const secret = cleanSecret(raw);
    if (secret === null) {
      setDialog({ ...dialog, error: PAGE_COPY.badKey });
      return;
    }
    const keepExisting = dialog.keepExisting;
    const mine = epoch.current;
    setDialog({ ...dialog, busy: true, error: null });
    importKey({ provider, secret, keepExisting }).then(
      () => {
        if (mine !== epoch.current) return;
        setDialog(null);
        notify({ tone: 'success', text: PAGE_COPY.keySaved, autoDismiss: true });
        refresh(provider);
      },
      (error: unknown) => {
        if (mine === epoch.current) addFailed(asFailure(error, 'import-key'));
      },
    );
  }, [addFailed, api.importKey, dialog, notify, refresh]);

  const beginLogin = useCallback(() => {
    if (dialog?.kind !== 'add') return;
    const provider = dialog.provider.trim();
    if (!validProviderName(provider)) {
      setDialog({ ...dialog, error: PAGE_COPY.badProviderName });
      return;
    }
    setDialog({ kind: 'login' });
    subscription.begin(provider);
  }, [dialog, subscription]);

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

  const askRemove = useCallback((provider: string, credential: ProviderCredential) => {
    setDialog({ kind: 'remove', provider, credential, busy: false, error: null });
  }, []);

  const confirmRemove = useCallback(() => {
    const remove = api.removeCredential;
    if (!remove || dialog?.kind !== 'remove' || dialog.busy) return;
    const mine = epoch.current;
    setDialog({ ...dialog, busy: true, error: null });
    remove(dialog.provider, dialog.credential).then(
      () => {
        if (mine !== epoch.current) return;
        setDialog(null);
        notify({ tone: 'success', text: PAGE_COPY.removed, autoDismiss: true });
        refresh();
      },
      (error: unknown) => {
        if (mine !== epoch.current) return;
        const failure = asFailure(error, 'remove');
        if (methodRefusal(failure)) {
          setDialog((current) => (current?.kind === 'remove' ? { ...current, busy: false } : current));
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
          refresh();
          return;
        }
        setDialog((current) => (current?.kind === 'remove' ? { ...current, busy: false, error: copy.text } : current));
      },
    );
  }, [api.removeCredential, dialog, latchUnknown, notify, refresh, refused]);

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
      dialogModel = { ...dialog, canImportKey: api.importKey !== undefined, canLogin: api.beginLogin !== undefined };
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
        canCallback: api.submitCallback !== undefined,
        callbackBusy: login.callbackBusy,
        callbackError: login.callbackError,
      };
    }
    return {
      gateway,
      refreshing,
      outcomeUnknown,
      providers: gateway === 'running' ? toProviderRows(entries, expanded) : [],
      dialog: dialogModel,
      canAdd: api.importKey !== undefined || api.beginLogin !== undefined,
      canImportKey: api.importKey !== undefined,
      canLogin: api.beginLogin !== undefined,
      writable: gateway === 'running',
      canRemove: api.removeCredential !== undefined,
    };
  }, [api, dialog, entries, expanded, gateway, outcomeUnknown, refreshing, subscription.login]);

  const actions = useMemo<ProviderKeysActions>(() => ({
    onRefresh: () => refresh(),
    onToggle: (provider) => setExpanded((current) => {
      const next = new Set(current);
      if (next.has(provider)) next.delete(provider);
      else next.add(provider);
      return next;
    }),
    ...(api.importKey || api.beginLogin ? { onOpenAdd: openAdd } : {}),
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
  }), [api, askRemove, beginLogin, changeAdd, closeDialog, confirmRemove, copyCode, openAdd, refresh, retryLogin, submitKey, subscription]);

  return { model, actions };
}
