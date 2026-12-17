/**
 * Decision record (GUI rework P4 layer C, 2026-12-09):
 * - Separates the platform integrations view model and action port types from
 *   controller state and JSX presentation so PlatformsView consumes only
 *   { model, actions } without importing client, capabilities, or data hooks.
 * - Row titles follow the reworked prototype ("<providerLabel> · <name>") with
 *   subtitle "绑给 <agent>" or "空闲", while preserving all lifecycle state
 *   projections (runtime, authorization, identities, active operations).
 */
import type {
  AdapterAuthorization,
  AdapterIdentityRow,
  AdapterOperation,
  PlatformIntegration,
  PlatformProvider,
  RemovePreview,
} from '../platform-integrations-api';
import {
  active,
  identityLabel,
  providerLabel,
  runtimeLabel,
} from '../platform-integrations-view';

export interface PlatformNoticeModel {
  readonly tone: 'info' | 'warning' | 'danger';
  readonly text: string;
}

export type OperationModel = AdapterOperation;

export type PlatformIdentitiesModel =
  | { readonly state: 'absent' }
  | { readonly state: 'loading' }
  | { readonly state: 'error' }
  | {
      readonly state: 'ready';
      readonly rows: readonly AdapterIdentityRow[];
      readonly emptyMessage: string;
    };

export interface PlatformRowModel {
  readonly name: string;
  readonly provider: string;
  readonly providerLabel: string;
  readonly title: string;
  readonly boundAgent: string | null;
  readonly subtitle: string;
  readonly runtime: string;
  readonly history: { readonly label: string; readonly hint?: string };
  readonly running: boolean;
  readonly available: boolean;
  readonly error?: string;
  readonly expanded: boolean;
  readonly operation: OperationModel | null;
  readonly authorization: AdapterAuthorization;
  readonly permissionRead: 'ready' | 'loading' | 'failed';
  readonly authorizationReadPending: boolean;
  readonly identitiesSummary: string | null;
  readonly identities: PlatformIdentitiesModel;
  readonly syncingIdentities: boolean;
}

export interface AddPlatformModel {
  readonly platform: PlatformProvider;
  readonly mode: 'create' | 'adopt';
  readonly name: string;
  readonly appId: string;
  readonly operation: OperationModel | null;
  readonly active: boolean;
  readonly error: string | null;
  readonly readPending: boolean;
  readonly readFailed: boolean;
  readonly registrationUnknown: boolean;
  readonly submitting: boolean;
}

export interface RemovePlatformModel {
  readonly preview: RemovePreview;
  readonly providerLabel: string;
  readonly submitted: boolean;
  readonly error: string | null;
  readonly submitting: boolean;
}

export interface PlatformsViewModel {
  readonly status: 'loading' | 'ready' | 'empty' | 'error';
  readonly absent: boolean;
  readonly busy: string | null;
  readonly notice: PlatformNoticeModel | null;
  readonly rows: readonly PlatformRowModel[];
  readonly showReloadConfig: boolean;
  readonly addDialog: AddPlatformModel | null;
  readonly removeDialog: RemovePlatformModel | null;
}

export interface PlatformsActions {
  readonly onRefresh: () => void;
  readonly onReloadConfig: () => void;
  readonly onToggle: (name: string) => void;
  readonly onOpenAdd?: () => void;
  readonly onCloseDialog: () => void;
  readonly onChangeAddPlatform: (provider: PlatformProvider) => void;
  readonly onChangeAddMode: (mode: 'create' | 'adopt') => void;
  readonly onChangeAddName: (value: string) => void;
  readonly onChangeAddAppId: (value: string) => void;
  readonly onRetryAddRead: () => void;
  readonly onBeginAdd?: () => void;
  readonly onRegister?: (takeSecret: () => string) => void;
  readonly onPollAdd?: () => void;
  readonly onCancelAdd?: () => void;
  readonly onStart?: (name: string) => void;
  readonly onStop?: (name: string) => void;
  readonly onRefreshAuthorization?: (name: string) => void;
  readonly onAuthorize?: (name: string, label: string) => void;
  readonly onPollAuthorization?: (name: string) => void;
  readonly onCancelOperation?: (name: string) => void;
  readonly onSyncIdentities?: (name: string) => void;
  readonly onPreviewRemove?: (name: string) => void;
  readonly onConfirmRemove?: () => void;
}

export interface PlatformsViewModelInput {
  readonly viewState: 'loading' | 'absent' | 'error' | 'ready';
  readonly rows: readonly PlatformIntegration[];
  readonly busy: string | null;
  readonly notice: PlatformNoticeModel | null;
  readonly expanded: string | null;
  readonly authorizationOperations: Readonly<Record<string, AdapterOperation>>;
  readonly authorizationRead: string | null;
  readonly detailAuthorization: AdapterAuthorization | null;
  readonly detailPermissionRead: 'ready' | 'loading' | 'failed';
  readonly detailIdentities:
    | { readonly state: 'loading' }
    | { readonly state: 'ready'; readonly rows: readonly AdapterIdentityRow[] }
    | { readonly state: 'error' }
    | { readonly state: 'absent' };
  readonly syncingRow: string | null;
  readonly pendingReload: boolean;
  readonly addOpen: boolean;
  readonly addPlatform: PlatformProvider;
  readonly addMode: 'create' | 'adopt';
  readonly addName: string;
  readonly addAppId: string;
  readonly addOperation: AdapterOperation | null;
  readonly addError: string | null;
  readonly addReadPending: boolean;
  readonly addReadFailed: boolean;
  readonly registrationUnknown: boolean;
  readonly removePreview: RemovePreview | null;
  readonly removeSubmitted: boolean;
  readonly removeError: string | null;
}

function describeHistory(row: PlatformIntegration): PlatformRowModel['history'] {
  switch (row.processRunning && row.desired && row.configured && row.historyHealth) {
    case 'restricted': return {
      label: '有会话的历史消息无法读取',
      hint: '请确认机器人是否仍在会话中，以及应用的历史消息读取权限是否已生效。下次补读后，点「刷新」查看结果。',
    };
    case 'checking': return { label: '正在检查' };
    case 'complete': return { label: '本轮检查已完成', hint: '结果仅涵盖本轮检查的会话和时间范围。' };
    case 'incomplete': return { label: '本轮补读未完成', hint: '请检查连接，稍后点「刷新」查看结果。' };
    default: return { label: '暂无检查结果' };
  }
}

function buildIdentitiesModel(
  row: PlatformIntegration,
  detailIdentities: PlatformsViewModelInput['detailIdentities'],
): PlatformIdentitiesModel {
  if (detailIdentities.state !== 'ready') return detailIdentities;
  return {
    state: 'ready',
    rows: detailIdentities.rows,
    emptyMessage: row.identities.state === 'not-synced'
      ? '尚未同步平台身份。'
      : '没有可显示的平台身份。',
  };
}

/** Projects raw controller state into the pure PlatformsViewModel consumed by views. */
export function buildPlatformsViewModel(input: PlatformsViewModelInput): PlatformsViewModel {
  const status: PlatformsViewModel['status'] =
    input.viewState === 'loading'
      ? 'loading'
      : input.viewState === 'error'
        ? 'error'
        : input.rows.length === 0
          ? 'empty'
          : 'ready';

  const rows: PlatformRowModel[] = input.rows.map((row) => {
    const label = providerLabel(row.provider);
    const expanded = input.expanded === row.name;
    const authorization =
      expanded && input.detailAuthorization && input.detailAuthorization.adapter === row.name
        ? input.detailAuthorization
        : row.authorization;
    const operation = input.authorizationOperations[row.name] ?? null;
    return {
      name: row.name,
      provider: row.provider,
      providerLabel: label,
      title: `${label} · ${row.name}`,
      boundAgent: row.boundAgent,
      subtitle: row.boundAgent ? `绑给 ${row.boundAgent}` : '空闲',
      runtime: runtimeLabel(row),
      history: describeHistory(row),
      running: row.processRunning || row.desired,
      available: authorization.state === 'authorized' && row.online,
      error: row.error,
      expanded,
      operation,
      authorization,
      permissionRead: expanded ? input.detailPermissionRead : 'ready',
      authorizationReadPending: input.authorizationRead === row.name,
      identitiesSummary: row.identities.state === 'synced' ? identityLabel(row) : null,
      identities: expanded ? buildIdentitiesModel(row, input.detailIdentities) : { state: 'absent' },
      syncingIdentities: input.syncingRow === row.name,
    };
  });

  const addDialog: AddPlatformModel | null = input.addOpen
    ? {
        platform: input.addPlatform,
        mode: input.addMode,
        name: input.addName,
        appId: input.addAppId,
        operation: input.addOperation,
        active: input.addOperation !== null && active(input.addOperation),
        error: input.addError,
        readPending: input.addReadPending,
        readFailed: input.addReadFailed,
        registrationUnknown: input.registrationUnknown,
        submitting: input.busy === 'add',
      }
    : null;

  const removeDialog: RemovePlatformModel | null = input.removePreview
    ? {
        preview: input.removePreview,
        providerLabel: providerLabel(input.removePreview.provider),
        submitted: input.removeSubmitted,
        error: input.removeError,
        submitting: input.busy === 'remove',
      }
    : null;

  return {
    status,
    absent: input.viewState === 'absent',
    busy: input.busy,
    notice: input.notice,
    rows,
    showReloadConfig: (status === 'ready' && rows.length > 0) || input.pendingReload,
    addDialog,
    removeDialog,
  };
}
