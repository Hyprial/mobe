/**
 * Decision record 2026-11-10 (平台接入).
 *
 * - 本模块只管理 adapter 生命周期：添加/授权/启动/停止/身份同步/删除。
 * - Agent 绑定（cell 文档 adapter 成员）和 route 选择属于 Agent 配置，不在本页。
 * - 调用面使用 provider-neutral API；UI 不出现 `lark.*` 方法名。
 * - daemon 尚缺 register/onboard/authorization/identities/remove 时按能力 fail-close，
 *   不伪造成功；不可用不在页面上写说明（决策 PR 1f/F4）：
 *   端口上不存在的方法不渲染对应控件（没有 register 与 onboard 就没有添加入口，
 *   没有 removePreview/remove 就没有删除）；
 *   列表被目录拒绝（未派发）等于没有端口，整个模块不渲染，不显示为空；
 *   用户触发的刷新被拒绝只发通知，保留原有数据；
 *   写操作被拒绝时控件保持可用，在用户操作时发一次通知，不留下窗口、对话框或忙碌状态；
 *   已知被拒绝的添加在打开对话框之前判断；通知主题就是被操作控件的可见文案。
 * - 平台身份明细只展示已记录数据（observed/verified），mobe 不判定 owner（2026-11-19 决策）。
 *
 * Decision record (GUI rework P4, 2026-12-09):
 * - Split the platform integrations state machine out of PlatformIntegrationsSection
 *   and PlatformIntegrationDetail into usePlatformsController, usePlatformsAdd, and
 *   usePlatformsDetail, returning a pure { model, actions } pair for PlatformsView
 *   so the view layer holds no client, capability checks, or data hooks.
 * - Start, stop and refresh hold the generation they run in, like the other writes: an answer from before a
 *   connection change or unmount reads nothing, says nothing and leaves `busy` alone (critic-509 M4).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ClientError, methodRefusal, type MethodRefusal } from '../../../client';
import { useNotifyUnavailable } from '../../../components/notifications';
import type {
  PlatformIntegration,
  PlatformIntegrationsApi,
  RemovePreview,
} from '../platform-integrations-api';
import {
  buildPlatformsViewModel,
  type PlatformNoticeModel,
  type PlatformsActions,
  type PlatformsViewModel,
} from './platforms-view-model';
import { usePlatformsAdd } from './use-platforms-add';
import { usePlatformsDetail } from './use-platforms-detail';

type ViewState = 'loading' | 'absent' | 'error' | 'ready';

type ReloadOutcome =
  | { readonly ok: true; readonly refusal: null }
  | { readonly ok: false; readonly refusal: MethodRefusal | null };

const REFRESH_LABEL = '刷新';
const RELOAD_LABEL = '重新加载全部配置';
const REMOVE_CONFIRM_LABEL = '确认删除';

/** Runs the platform integrations state machine and returns the pure view model and actions. */
export function usePlatformsController(api: PlatformIntegrationsApi): {
  readonly model: PlatformsViewModel;
  readonly actions: PlatformsActions;
} {
  const notifyUnavailable = useNotifyUnavailable();
  const notifyRef = useRef(notifyUnavailable);
  useEffect(() => {
    notifyRef.current = notifyUnavailable;
  });

  const notify = useCallback((subject: string, refusal: MethodRefusal) => {
    notifyRef.current(subject, refusal);
  }, []);

  const generation = useRef(0);
  const [viewState, setViewState] = useState<ViewState>('loading');
  const [rows, setRows] = useState<readonly PlatformIntegration[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<PlatformNoticeModel | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [pendingReload, setPendingReload] = useState(false);
  const [removeTarget, setRemoveTarget] = useState<PlatformIntegration | null>(null);
  const [removePreview, setRemovePreview] = useState<RemovePreview | null>(null);
  const [removeSubmitted, setRemoveSubmitted] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);

  const expandedRow = useMemo(
    () => (expanded ? rows.find((item) => item.name === expanded) ?? null : null),
    [rows, expanded],
  );

  const applyRows = useCallback((next: readonly PlatformIntegration[]): void => {
    setRows(next);
    setViewState('ready');
  }, []);

  const reload = useCallback(async (current = ++generation.current): Promise<ReloadOutcome> => {
    try {
      const next = await api.list();
      if (generation.current !== current) return { ok: false, refusal: null };
      applyRows(next);
      return { ok: true, refusal: null };
    } catch (error) {
      const refusal = methodRefusal(error);
      if (generation.current === current && !refusal) setViewState('error');
      return { ok: false, refusal };
    }
  }, [api, applyRows]);

  const add = usePlatformsAdd({
    api,
    generation,
    busy,
    setBusy,
    setNotice,
    setPendingReload,
    reload,
    notifyUnavailable: notify,
  });

  const detail = usePlatformsDetail({
    api,
    rows,
    expanded,
    expandedRow,
    generation,
    busy,
    setBusy,
    setNotice,
    reload,
    notifyUnavailable: notify,
  });

  useEffect(() => {
    const current = ++generation.current;
    setBusy(null);
    setNotice(null);
    setExpanded(null);
    setPendingReload(false);
    setRemoveTarget(null);
    setRemovePreview(null);
    setRemoveSubmitted(false);
    setRemoveError(null);
    setViewState('loading');
    void reload(current).then((result) => {
      if (!result.ok && result.refusal && generation.current === current) setViewState('absent');
    });
    return () => {
      generation.current += 1;
    };
  }, [api, reload]);

  async function refresh(): Promise<void> {
    if (busy) return;
    const previous = viewState;
    setBusy('refresh');
    setViewState('loading');
    const current = ++generation.current;
    try {
      const result = await reload(current);
      if (generation.current !== current) return;
      if (!result.ok && result.refusal) {
        setViewState(previous);
        notify(REFRESH_LABEL, result.refusal);
      } else setNotice(null);
    } finally {
      if (generation.current === current) setBusy(null);
    }
  }

  async function reloadConfig(): Promise<void> {
    if (busy) return;
    const current = generation.current;
    setBusy('reload-config');
    try {
      await api.reload();
      if (generation.current !== current) return;
      const readBack = await reload(current);
      if (generation.current !== current) return;
      if (!readBack.ok) {
        setNotice({ tone: 'warning', text: '配置已重新加载，列表读取失败，请刷新。' });
        return;
      }
      setPendingReload(false);
      add.clearRegistrationUnknown();
      setNotice({ tone: 'info', text: '已重新加载接入配置。' });
    } catch (error) {
      if (generation.current !== current) return;
      const refusal = methodRefusal(error);
      if (refusal) {
        notify(RELOAD_LABEL, refusal);
        return;
      }
      setNotice({ tone: 'warning', text: '重新加载结果尚未确认，请刷新后重试。' });
    } finally {
      if (generation.current === current) setBusy(null);
    }
  }

  function toggleRow(name: string): void {
    const next = expanded === name ? null : name;
    if (next && api.currentAuthorization) detail.markAuthorizationRead(next);
    if (!next) detail.markAuthorizationRead(null);
    if (busy?.startsWith('identities:')) setBusy(null);
    setExpanded(next);
  }

  async function runStartStop(name: string, action: 'start' | 'stop'): Promise<void> {
    if (busy) return;
    let current = generation.current;
    setBusy(`${action}:${name}`);
    try {
      if (action === 'start') await api.start(name);
      else await api.stop(name);
      if (generation.current !== current) return;
      current = ++generation.current;
      await reload(current);
      if (generation.current !== current) return;
      setNotice({ tone: 'info', text: action === 'start' ? '已启动。' : '已停止。' });
    } catch (error) {
      if (generation.current !== current) return;
      const refusal = methodRefusal(error);
      if (refusal) {
        notify(action === 'start' ? '启动' : '停止', refusal);
        return;
      }
      setNotice({ tone: 'warning', text: '操作结果尚未确认，请刷新平台接入状态。' });
      current = ++generation.current;
      await reload(current);
    } finally {
      if (generation.current === current) setBusy(null);
    }
  }

  async function prepareRemove(name: string): Promise<void> {
    const row = rows.find((item) => item.name === name);
    if (!row || !api.removePreview || busy) return;
    const current = generation.current;
    setBusy(`remove-preview:${name}`);
    try {
      const preview = await api.removePreview(name);
      if (current !== generation.current) return;
      setRemovePreview(preview);
      setRemoveTarget(row);
      setRemoveSubmitted(false);
      setRemoveError(null);
      setNotice(null);
    } catch (error) {
      if (current !== generation.current) return;
      const refusal = methodRefusal(error);
      if (refusal) notify('删除接入', refusal);
      else setNotice({ tone: 'warning', text: '删除预览尚未确认。' });
    } finally {
      if (current === generation.current) setBusy(null);
    }
  }

  async function confirmRemove(): Promise<void> {
    if (!api.remove || !removePreview || !removeTarget || busy || removeSubmitted || removePreview.processRunning) {
      return;
    }
    const target = removePreview;
    const current = generation.current;
    setBusy('remove');
    setRemoveSubmitted(true);
    try {
      await api.remove(target.name, target);
      if (current !== generation.current) return;
      const remaining = await api.list();
      if (current !== generation.current) return;
      if (remaining.some((row) => row.name === target.name)) throw new Error('删除后仍在列表中');
      setRemoveTarget(null);
      setRemovePreview(null);
      applyRows(remaining);
      setNotice({ tone: 'info', text: '平台接入已删除。' });
    } catch (error) {
      if (current !== generation.current) return;
      const refusal = methodRefusal(error);
      if (refusal) {
        setRemoveSubmitted(false);
        notify(REMOVE_CONFIRM_LABEL, refusal);
      } else if (error instanceof ClientError && ['PREVIEW_STALE', 'PREVIEW_EXPIRED', 'PREVIEW_UNKNOWN'].includes(error.code)) {
        setRemoveError('删除预览已失效，请关闭后刷新并重新预览。');
      } else if (error instanceof ClientError && error.code === 'OPERATION_IN_PROGRESS') {
        setRemoveError('平台接入仍在运行或处理中，请关闭后刷新，停止接入后重新预览。');
      } else {
        setRemoveError('删除结果尚未确认，已暂停重复提交。请关闭后刷新列表，核对状态再重新预览。');
      }
    } finally {
      if (current === generation.current) setBusy(null);
    }
  }

  function closeDialog(): void {
    if (removeTarget !== null) {
      if (busy !== 'remove') {
        setRemoveTarget(null);
        setRemovePreview(null);
      }
      return;
    }
    add.closeAdd();
  }

  const model = buildPlatformsViewModel({
    viewState,
    rows,
    busy,
    notice,
    expanded,
    authorizationOperations: detail.authorizationOperations,
    authorizationRead: detail.authorizationRead,
    detailAuthorization: detail.detailAuthorization,
    detailPermissionRead: detail.detailPermissionRead,
    detailIdentities: detail.detailIdentities,
    syncingRow: detail.syncingRow,
    pendingReload,
    addOpen: add.addOpen,
    addPlatform: add.addPlatform,
    addMode: add.addMode,
    addName: add.addName,
    addAppId: add.addAppId,
    addOperation: add.addOperation,
    addError: add.addError,
    addReadPending: add.addReadPending,
    addReadFailed: add.addReadFailed,
    registrationUnknown: add.registrationUnknown,
    removePreview: removeTarget ? removePreview : null,
    removeSubmitted,
    removeError,
  });

  const canAdd = Boolean(api.register || api.beginAdd);
  const canRemove = Boolean(api.removePreview && api.remove);

  const actions: PlatformsActions = {
    onRefresh: () => void refresh(),
    onReloadConfig: () => void reloadConfig(),
    onToggle: toggleRow,
    ...(canAdd ? { onOpenAdd: add.openAdd } : {}),
    onCloseDialog: closeDialog,
    onChangeAddPlatform: add.changeAddPlatform,
    onChangeAddMode: add.changeAddMode,
    onChangeAddName: add.changeAddName,
    onChangeAddAppId: add.changeAddAppId,
    onRetryAddRead: add.retryAddRead,
    ...(api.beginAdd ? { onBeginAdd: () => void add.beginAdd() } : {}),
    ...(api.register ? { onRegister: (takeSecret: () => string) => void add.register(takeSecret) } : {}),
    ...(api.addOperation ? { onPollAdd: () => void add.pollAdd() } : {}),
    ...(api.cancelAdd ? { onCancelAdd: () => void add.cancelAdd() } : {}),
    onStart: (name) => void runStartStop(name, 'start'),
    onStop: (name) => void runStartStop(name, 'stop'),
    ...(api.authorizationStatus ? { onRefreshAuthorization: detail.refreshAuthorization } : {}),
    ...(api.beginAuthorization ? { onAuthorize: (name, label) => void detail.beginAuthorization(name, label) } : {}),
    ...(api.authorizationOperation ? { onPollAuthorization: (name) => void detail.pollAuthorization(name) } : {}),
    ...(api.cancelAuthorization ? { onCancelOperation: (name) => void detail.cancelAuthorization(name) } : {}),
    ...(api.syncIdentities ? { onSyncIdentities: (name) => void detail.syncIdentities(name) } : {}),
    ...(canRemove
      ? {
          onPreviewRemove: (name) => void prepareRemove(name),
          onConfirmRemove: () => void confirmRemove(),
        }
      : {}),
  };

  return { model, actions };
}
