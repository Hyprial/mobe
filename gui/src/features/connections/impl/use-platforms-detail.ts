/**
 * Decision record (GUI rework P4 layer C, 2026-12-09):
 * - Extracted expanded-row detail state (authorization status, authorization
 *   operations, identity listing, and identity sync) out of
 *   use-platforms-controller.ts so every controller file stays well under 600
 *   lines while keeping generation guards for stale-switch protection.
 */
import { useCallback, useEffect, useRef, useState, type MutableRefObject } from 'react';
import { ClientError, methodRefusal, type MethodRefusal } from '../../../client';
import {
  capabilityRefusal,
  type AdapterAuthorization,
  type AdapterIdentityRow,
  type AdapterOperation,
  type PlatformIntegration,
  type PlatformIntegrationsApi,
} from '../platform-integrations-api';
import { active } from '../platform-integrations-view';
import type { PlatformNoticeModel } from './platforms-view-model';

export type DetailIdentitiesState =
  | { readonly state: 'loading' }
  | { readonly state: 'ready'; readonly rows: readonly AdapterIdentityRow[] }
  | { readonly state: 'error' }
  | { readonly state: 'absent' };

export interface UsePlatformsDetailOptions {
  readonly api: PlatformIntegrationsApi;
  readonly rows: readonly PlatformIntegration[];
  readonly expanded: string | null;
  readonly expandedRow: PlatformIntegration | null;
  readonly generation: MutableRefObject<number>;
  readonly busy: string | null;
  readonly setBusy: (next: string | null) => void;
  readonly setNotice: (next: PlatformNoticeModel | null) => void;
  readonly reload: (current?: number) => Promise<{ readonly ok: boolean; readonly refusal: MethodRefusal | null }>;
  readonly notifyUnavailable: (subject: string, refusal: MethodRefusal) => void;
}

export interface PlatformsDetailState {
  readonly authorizationOperations: Readonly<Record<string, AdapterOperation>>;
  readonly authorizationRead: string | null;
  readonly detailAuthorization: AdapterAuthorization | null;
  readonly detailPermissionRead: 'ready' | 'loading' | 'failed';
  readonly detailIdentities: DetailIdentitiesState;
  readonly syncingRow: string | null;
  readonly markAuthorizationRead: (name: string | null) => void;
  readonly refreshAuthorization: (name: string) => void;
  readonly beginAuthorization: (name: string, label: string) => Promise<void>;
  readonly pollAuthorization: (name: string) => Promise<void>;
  readonly cancelAuthorization: (name: string) => Promise<void>;
  readonly syncIdentities: (name: string) => Promise<void>;
}

/** Manages expanded-row authorization and identity state for usePlatformsController. */
export function usePlatformsDetail({
  api,
  rows,
  expanded,
  expandedRow,
  generation,
  busy,
  setBusy,
  setNotice,
  reload,
  notifyUnavailable,
}: UsePlatformsDetailOptions): PlatformsDetailState {
  const permissionGeneration = useRef(0);
  const identityGeneration = useRef(0);
  const syncGeneration = useRef(0);
  const syncActive = useRef(false);

  const [authorizationOperations, setAuthorizationOperations] = useState<Readonly<Record<string, AdapterOperation>>>({});
  const [authorizationRead, setAuthorizationRead] = useState<string | null>(null);
  const [detailAuthorization, setDetailAuthorization] = useState<AdapterAuthorization | null>(null);
  const [detailPermissionRead, setDetailPermissionRead] = useState<'ready' | 'loading' | 'failed'>('ready');
  const [detailIdentities, setDetailIdentities] = useState<DetailIdentitiesState>({ state: 'absent' });
  const [syncingRow, setSyncingRow] = useState<string | null>(null);

  useEffect(() => {
    permissionGeneration.current += 1;
    identityGeneration.current += 1;
    syncGeneration.current += 1;
    syncActive.current = false;
    setAuthorizationOperations({});
    setAuthorizationRead(null);
    setDetailAuthorization(null);
    setDetailPermissionRead('ready');
    setDetailIdentities({ state: 'absent' });
    setSyncingRow(null);
    return () => {
      permissionGeneration.current += 1;
      identityGeneration.current += 1;
      syncGeneration.current += 1;
      syncActive.current = false;
    };
  }, [api]);

  useEffect(() => {
    if (!api.currentAuthorization || !expanded) return;
    const name = expanded;
    let cancelled = false;
    setAuthorizationRead(name);
    void api.currentAuthorization(name).then((operation) => {
      if (cancelled) return;
      setAuthorizationOperations((current) => {
        const next = { ...current };
        if (operation) next[name] = operation;
        else delete next[name];
        return next;
      });
      setAuthorizationRead(null);
    }).catch((error: unknown) => {
      if (cancelled) return;
      if (methodRefusal(error)) setAuthorizationRead(null);
      else setNotice({ tone: 'warning', text: '授权记录读取失败，请收起后重试。' });
    });
    return () => {
      cancelled = true;
    };
  }, [api, expanded]);

  const loadAuthorization = useCallback(async (
    name: string,
    fallback: AdapterAuthorization,
    userInitiated = false,
  ): Promise<void> => {
    const current = ++permissionGeneration.current;
    if (!api.authorizationStatus) {
      setDetailAuthorization(fallback);
      setDetailPermissionRead('ready');
      return;
    }
    setDetailPermissionRead('loading');
    try {
      const result = await api.authorizationStatus(name);
      if (current !== permissionGeneration.current) return;
      setDetailAuthorization(result);
      setDetailPermissionRead('ready');
    } catch (error) {
      if (current !== permissionGeneration.current) return;
      const refusal = methodRefusal(error);
      if (refusal) {
        setDetailPermissionRead('ready');
        if (userInitiated) notifyUnavailable('刷新权限', refusal);
        return;
      }
      setDetailAuthorization({
        adapter: name,
        appId: null,
        state: 'unconfirmed',
        capabilities: [],
        missingCapabilities: [],
        checkedAt: null,
      });
      setDetailPermissionRead('failed');
    }
  }, [api, notifyUnavailable]);

  useEffect(() => {
    if (!expandedRow) {
      permissionGeneration.current += 1;
      setDetailAuthorization(null);
      setDetailPermissionRead('ready');
      return;
    }
    setDetailAuthorization(expandedRow.authorization);
    void loadAuthorization(expandedRow.name, expandedRow.authorization, false);
    return () => {
      permissionGeneration.current += 1;
    };
  }, [expandedRow?.name, expandedRow?.authorization, loadAuthorization]);

  const loadIdentities = useCallback(async (name: string): Promise<void> => {
    const current = ++identityGeneration.current;
    if (!api.listIdentities) {
      setDetailIdentities({ state: 'absent' });
      return;
    }
    setDetailIdentities({ state: 'loading' });
    try {
      const result = await api.listIdentities(name);
      if (current !== identityGeneration.current) return;
      setDetailIdentities({ state: 'ready', rows: result.identities });
    } catch (error) {
      if (current === identityGeneration.current) {
        setDetailIdentities(methodRefusal(error) ? { state: 'absent' } : { state: 'error' });
      }
    }
  }, [api]);

  useEffect(() => {
    syncGeneration.current += 1;
    syncActive.current = false;
    setSyncingRow(null);
    if (!expanded) {
      identityGeneration.current += 1;
      setDetailIdentities({ state: 'absent' });
      return;
    }
    void loadIdentities(expanded);
    return () => {
      identityGeneration.current += 1;
      syncGeneration.current += 1;
      syncActive.current = false;
    };
  }, [api, expanded, loadIdentities]);

  async function beginAuthorization(name: string, label: string): Promise<void> {
    const refusal = capabilityRefusal(api.capabilities?.authorization);
    if (refusal) {
      notifyUnavailable(label, refusal);
      return;
    }
    const row = rows.find((item) => item.name === name);
    if (!row || !api.beginAuthorization || busy || authorizationRead === name || active(authorizationOperations[name])) {
      return;
    }
    const current = generation.current;
    setBusy(`authorize:${name}`);
    try {
      const operation = await api.beginAuthorization(name);
      if (current !== generation.current) return;
      setAuthorizationOperations((prev) => ({ ...prev, [name]: operation }));
      setNotice(null);
      if (operation.status === 'succeeded') {
        await reload(current);
      }
    } catch (error) {
      if (current !== generation.current) return;
      const refused = methodRefusal(error);
      if (refused) {
        notifyUnavailable(label, refused);
        return;
      }
      if (!(error instanceof ClientError && error.dispatch === 'not-dispatched')) {
        setAuthorizationOperations((prev) => ({
          ...prev,
          [name]: {
            operationId: '',
            adapter: name,
            provider: row.provider,
            kind: 'authorization',
            status: 'unknown',
          },
        }));
      }
      setNotice({ tone: 'warning', text: '授权结果未确认，请刷新授权状态。' });
    } finally {
      if (current === generation.current) setBusy(null);
    }
  }

  async function pollAuthorization(name: string): Promise<void> {
    const operation = authorizationOperations[name];
    if (!api.authorizationOperation || !operation || busy) return;
    const current = generation.current;
    setBusy(`authorize-poll:${name}`);
    try {
      const next = operation.operationId
        ? await api.authorizationOperation(operation.operationId)
        : await api.currentAuthorization?.(name);
      if (current !== generation.current) return;
      setNotice(null);
      if (next) setAuthorizationOperations((prev) => ({ ...prev, [name]: next }));
      else if (next === null) {
        setAuthorizationOperations((prev) => {
          const updated = { ...prev };
          delete updated[name];
          return updated;
        });
      }
      if (next?.status === 'succeeded') await reload(current);
    } catch (error) {
      if (current !== generation.current) return;
      const refusal = methodRefusal(error);
      if (refusal) notifyUnavailable('刷新授权状态', refusal);
      else setNotice({ tone: 'warning', text: '授权记录读取失败。' });
    } finally {
      if (current === generation.current) setBusy(null);
    }
  }

  async function cancelAuthorization(name: string): Promise<void> {
    const operation = authorizationOperations[name];
    if (!api.cancelAuthorization || !operation?.operationId || busy) return;
    const current = generation.current;
    setBusy(`authorize-cancel:${name}`);
    try {
      const next = await api.cancelAuthorization(operation.operationId);
      if (current !== generation.current) return;
      setAuthorizationOperations((prev) => ({ ...prev, [name]: next }));
      setNotice(null);
    } catch (error) {
      if (current !== generation.current) return;
      const refusal = methodRefusal(error);
      if (refusal) notifyUnavailable('取消授权', refusal);
      else setNotice({ tone: 'warning', text: '取消结果未确认，请刷新授权状态。' });
    } finally {
      if (current === generation.current) setBusy(null);
    }
  }

  async function syncIdentities(name: string): Promise<void> {
    const refusal = capabilityRefusal(api.capabilities?.identities);
    if (refusal) {
      notifyUnavailable('同步平台身份', refusal);
      return;
    }
    if (!api.syncIdentities || syncActive.current || busy !== null) return;
    const current = ++syncGeneration.current;
    syncActive.current = true;
    setSyncingRow(name);
    setBusy(`identities:${name}`);
    let shouldReloadIdentities = true;
    try {
      const result = await api.syncIdentities(name);
      if (current !== syncGeneration.current) return;
      await reload();
      if (current !== syncGeneration.current) return;
      setNotice(result.ok && result.errors.length === 0
        ? { tone: 'info', text: `平台身份已同步：${result.identitiesRecorded} 个。` }
        : {
            tone: 'warning',
            text: `平台身份同步未完成：已记录 ${result.identitiesRecorded} 个，${result.errors.length} 个错误。`,
          });
    } catch (error) {
      if (current !== syncGeneration.current) return;
      const refused = methodRefusal(error);
      if (refused) {
        shouldReloadIdentities = false;
        notifyUnavailable('同步平台身份', refused);
      } else {
        setNotice({ tone: 'warning', text: '平台身份同步结果尚未确认，请刷新后重试。' });
      }
    } finally {
      if (current === syncGeneration.current) {
        setBusy(null);
        if (shouldReloadIdentities) await loadIdentities(name);
      }
      if (current === syncGeneration.current) {
        syncActive.current = false;
        setSyncingRow(null);
      }
    }
  }

  return {
    authorizationOperations,
    authorizationRead,
    detailAuthorization,
    detailPermissionRead,
    detailIdentities,
    syncingRow,
    markAuthorizationRead: setAuthorizationRead,
    refreshAuthorization: (name) => {
      const target = rows.find((item) => item.name === name);
      if (target) void loadAuthorization(name, target.authorization, true);
    },
    beginAuthorization,
    pollAuthorization,
    cancelAuthorization,
    syncIdentities,
  };
}
