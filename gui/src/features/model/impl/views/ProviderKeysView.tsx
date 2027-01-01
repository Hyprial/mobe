/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; ppx-v1, 2026-12-12; ppx-p4-view, 2026-12-12):
 * - Shared provider screen connecting the V1 visual-first layout to `model.catalog`, `model.switchBusy` and
 *   `actions.onSetEnabled`:
 *   - `catalog === undefined`: legacy client without catalog read; manual login/removal stay supported, switches notify unavailable.
 *   - `catalog === null`: modern client with pending/failed catalog read; denies target mutations and credential collection
 *     with unavailable feedback until refresh, never downgrading missing authority into legacy.
 *   - loaded `catalog`: single primary Add button opens searchable grouped catalog tiles with exact per-target capability gating.
 * - Denied access (forbidden) immediately clears any prior directory snapshot; stale refresh failures retain
 *   the last directory snapshot with all writes disabled.
 */
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useNotifyUnavailable } from '../../../../components/notifications';
import {
  Button,
  EmptyState,
  ErrorState,
  Icon,
  IconButton,
  LoadingState,
  Notice,
} from '../../../../components/primitives';
import type { ProviderCredential } from '../provider-accounts-api';
import type { AddPreset, ProviderKeysActions } from '../use-provider-keys-controller';
import type { ProviderKeysViewModel, ProviderRowModel } from '../provider-keys-view-model';
import { PAGE_COPY } from '../provider-copy';
import { AddProviderDialog } from './AddProviderDialog';
import { RemoveCredentialDialog } from './RemoveCredentialDialog';
import { SubscriptionLoginDialog } from './SubscriptionLoginDialog';
import { ProviderAddChoiceDialog } from './provider-screen/ProviderAddChoiceDialog';
import { ProviderDirectoryRow } from './provider-screen/ProviderDirectoryRow';
import { filterProviders, maskCredentialLabel, type ProviderFilter } from './provider-screen/provider-mask';
import './model-providers.css';

export interface ProviderKeysViewProps {
  readonly setup?: 'api-key' | 'subscription';
  readonly onOpenTools?: () => void;
  readonly model: ProviderKeysViewModel;
  readonly actions: ProviderKeysActions;
}

const FILTER_OPTIONS: readonly { readonly id: ProviderFilter; readonly label: string }[] = [
  { id: 'all', label: '全部' },
  { id: 'enabled', label: '已启用' },
  { id: 'disabled', label: '已停用' },
];

function removeDisplayLabel(
  providers: readonly ProviderRowModel[],
  provider: string,
  credential: ProviderCredential,
): string {
  const row = providers.find((item) => item.provider === provider);
  const siblings = row?.credentials.filter((item) => item.kind === credential.kind) ?? [];
  const index = siblings.findIndex((item) => item.id === credential.id);
  return maskCredentialLabel(credential.id, credential.kind, index >= 0 ? index : 0).label;
}

export function ProviderKeysView({ model, actions, setup, onOpenTools }: ProviderKeysViewProps) {
  const notifyUnavailable = useNotifyUnavailable();
  const searchId = useId();
  const disabledFoldId = useId();
  const [searchQuery, setSearchQuery] = useState('');
  const [stateFilter, setStateFilter] = useState<ProviderFilter>('all');
  const [disabledExpanded, setDisabledExpanded] = useState(false);
  const [choiceOpen, setChoiceOpen] = useState(false);
  const setupPending = useRef(Boolean(setup));
  const connectTrigger = useRef<HTMLButtonElement>(null);
  const fromConnect = useRef(false);
  const addTrigger = useRef<HTMLButtonElement>(null);
  const [preferred, setPreferred] = useState(setup);
  const [masked, setMasked] = useState(false);
  const [selection, setSelection] = useState<ReadonlySet<string> | null>(null);
  const [choiceQuery, setChoiceQuery] = useState('');
  const [openedFromChoice, setOpenedFromChoice] = useState(false);
  const [lastGoodProviders, setLastGoodProviders] = useState<readonly ProviderRowModel[] | null>(null);
  const [staleExpanded, setStaleExpanded] = useState<ReadonlySet<string>>(() => new Set());

  const catalog = model.catalog;
  const directory = catalog?.directory;
  const switchBusy = Boolean(model.switchBusy);
  const onSetEnabled = actions.onSetEnabled;
  const legacyNoCatalog = catalog === undefined;

  useEffect(() => {
    if (model.gateway === 'running') {
      setLastGoodProviders(model.providers);
      setStaleExpanded(new Set(model.providers.filter((item) => item.expanded).map((item) => item.provider)));
    } else if (model.gateway === 'forbidden') {
      setLastGoodProviders(null);
      setStaleExpanded(new Set());
    }
  }, [model.gateway, model.providers]);

  useLayoutEffect(() => {
    setSelection(null);
  }, [directory, model.gateway]);

  const handleUnavailable = useCallback((subject: string, source: string) => {
    notifyUnavailable(subject, { source });
  }, [notifyUnavailable]);

  const isStale =
    (model.gateway === 'read-failed' || model.gateway === 'service-error')
    && lastGoodProviders !== null
    && lastGoodProviders.length > 0;

  const displayProviders: readonly ProviderRowModel[] = model.gateway === 'running'
    ? model.providers
    : isStale
      ? lastGoodProviders.map((row) => ({ ...row, expanded: staleExpanded.has(row.provider) }))
      : [];

  const configuredProviders = useMemo(
    () => new Set(displayProviders.map((row) => row.provider)),
    [displayProviders],
  );

  const effectiveActions: ProviderKeysActions = isStale
    ? {
        ...actions,
        onToggle: (provider) => {
          setStaleExpanded((current) => {
            const next = new Set(current);
            if (next.has(provider)) next.delete(provider);
            else next.add(provider);
            return next;
          });
        },
      }
    : actions;

  const writeBlocked = !model.writable || model.outcomeUnknown || isStale;
  const dialog = model.dialog;

  useEffect(() => {
    if (!setupPending.current || !setup || writeBlocked || catalog === null || model.refreshing) return;
    setupPending.current = false;
    if (catalog) setChoiceOpen(true);
    else actions.onOpenAdd?.({ provider: '', method: setup });
  }, [actions, catalog, model.refreshing, setup, writeBlocked]);

  useEffect(() => {
    if (writeBlocked || catalog === null) {
      setChoiceOpen(false);
      setOpenedFromChoice(false);
    }
  }, [writeBlocked, catalog]);

  useEffect(() => {
    if (dialog === null) {
      setOpenedFromChoice(false);
    }
  }, [dialog]);

  const handleOpenAdd = () => {
    setPreferred(undefined);
    if (writeBlocked) return;
    if (catalog === null) {
      handleUnavailable('添加本机模型账号', 'user.provider.catalog');
      return;
    }
    if (catalog !== undefined) {
      setChoiceOpen(true);
      return;
    }
    setOpenedFromChoice(false);
    if (actions.onOpenAdd) {
      actions.onOpenAdd();
      return;
    }
    handleUnavailable('添加本机模型账号', 'user.provider.login');
  };

  const handleChoose = (preset: AddPreset) => {
    setChoiceOpen(false);
    if (writeBlocked) return;
    if (catalog === null) {
      handleUnavailable(preset.method === 'subscription' ? '账号登录' : '添加 Key', 'user.provider.catalog');
      return;
    }
    if (actions.onOpenAdd) {
      setOpenedFromChoice(true);
      actions.onOpenAdd(preset);
      return;
    }
    handleUnavailable(preset.method === 'subscription' ? '账号登录' : '添加 Key', 'user.provider.login');
  };

  const handleBackFromAdd = () => {
    setOpenedFromChoice(false);
    actions.onCloseDialog();
    setChoiceOpen(true);
  };

  const clearFilters = () => {
    setSearchQuery('');
    setStateFilter('all');
  };

  const showFilterBar = (model.gateway === 'running' || isStale) && (displayProviders.length > 0 || searchQuery.length > 0 || stateFilter !== 'all');
  const filtered = filterProviders(displayProviders, searchQuery, stateFilter);
  const directDisabled = searchQuery.trim().length > 0 || stateFilter === 'disabled';

  const renderRow = (row: ProviderRowModel) => (
    <ProviderDirectoryRow
      key={row.provider}
      row={row}
      model={model}
      actions={effectiveActions}
      catalog={catalog}
      switchBusy={switchBusy}
      onSetEnabled={onSetEnabled}
      writeBlocked={writeBlocked || model.refreshing}
      masked={masked}
      selected={selection?.has(row.provider)}
      onSelect={() => setSelection((current) => {
        const next = new Set(current);
        if (!next.delete(row.provider)) next.add(row.provider);
        return next;
      })}
      onUnavailable={handleUnavailable}
    />
  );

  const renderDirectory = () => {
    if (model.gateway === 'running' && displayProviders.length === 0) {
      return <EmptyState title={PAGE_COPY.emptyTitle} description={PAGE_COPY.empty} />;
    }
    if (filtered.totalMatches === 0) {
      return (
        <EmptyState
          title="没有匹配的服务商"
          description="没有找到与当前筛选条件匹配的服务商。"
          action={{ label: '清除筛选', onClick: clearFilters }}
        />
      );
    }
    return (
      <div className="model-providers__directory" data-stale={isStale ? 'true' : undefined}>
        {filtered.active.length > 0 ? (
          <ul className="model-providers__list">
            {filtered.active.map(renderRow)}
          </ul>
        ) : null}
        {filtered.disabled.length > 0 && directDisabled ? (
          <ul className="model-providers__list model-providers__list--disabled">
            {filtered.disabled.map(renderRow)}
          </ul>
        ) : null}
        {filtered.disabled.length > 0 && !directDisabled ? (
          <div className="model-providers__fold">
            <button
              type="button"
              className="model-providers__fold-trigger disclosure-trigger"
              aria-expanded={disabledExpanded}
              aria-controls={disabledFoldId}
              onClick={() => setDisabledExpanded((open) => !open)}
            >
              <Icon name={disabledExpanded ? 'caret-up' : 'caret-down'} size="sm" />
              <span>{`已停用（${filtered.disabled.length}）`}</span>
            </button>
            {disabledExpanded ? (
              <ul id={disabledFoldId} className="model-providers__list model-providers__list--disabled">
                {filtered.disabled.map(renderRow)}
              </ul>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  };

  const renderBody = () => {
    const { recovery } = model;
    if (isStale) {
      const title = recovery?.title ?? (model.gateway === 'service-error' ? PAGE_COPY.serviceErrorTitle : PAGE_COPY.readFailed);
      const retry = recovery?.retry ?? (model.gateway === 'service-error' ? PAGE_COPY.recheck : '重新读取');
      return (
        <>
          <Notice tone="warning" role="alert" action={{ label: retry, onClick: actions.onRefresh }}>
            {`${title}。当前显示上次读取结果，写入操作已暂停。`}
            {recovery?.hint}
          </Notice>
          {renderDirectory()}
        </>
      );
    }
    switch (model.gateway) {
      case 'loading':
        return <LoadingState title={PAGE_COPY.loading} />;
      case 'read-failed':
        return <ErrorState title={PAGE_COPY.readFailed} message="刷新后再核对账号和 Key。" retryable retryLabel="重新读取" onRetry={actions.onRefresh} />;
      case 'service-error':
        return <ErrorState title={recovery?.title ?? PAGE_COPY.serviceErrorTitle} message={recovery?.hint ?? PAGE_COPY.serviceErrorHint}
          retryable retryLabel={recovery?.retry ?? PAGE_COPY.recheck} onRetry={actions.onRefresh} />;
      case 'forbidden':
        return <ErrorState title={PAGE_COPY.forbiddenTitle} message={PAGE_COPY.forbidden} />;
      case 'running':
        if (recovery) return <>
          <Notice tone="warning" role="alert" action={{ label: recovery.retry, onClick: actions.onRefresh }}>
            {recovery.title}。{recovery.hint}
          </Notice>
          {displayProviders.length > 0 && renderDirectory()}
        </>;
        return renderDirectory();
    }
  };

  return (
    <section className="model-providers" data-directory={directory ? 'true' : undefined} aria-busy={model.refreshing || model.gateway === 'loading' || switchBusy}>
      {directory && !selection && (
        <div className="model-providers__toolbar">
          <h2>接入 AI</h2>
          <Button ref={connectTrigger} variant="primary" size="sm" disabled={writeBlocked || choiceOpen}
            onClick={() => { fromConnect.current = true; handleOpenAdd(); }}>接入新的 AI</Button>
        </div>
      )}
      {model.gateway === 'running' && !directory ? <p className="model-providers__intro">{PAGE_COPY.running}</p> : null}
      {!directory && <div className="model-providers__toolbar">
        <div className="model-providers__actions">
          <Button variant="primary" size="sm" disabled={writeBlocked} onClick={handleOpenAdd}>
            添加
          </Button>
          {legacyNoCatalog ? (
            <Button variant="secondary" size="sm" disabled={writeBlocked} onClick={() => setChoiceOpen(true)}>
              选择服务商
            </Button>
          ) : null}
          <Button variant="secondary" size="sm" loading={model.refreshing} onClick={actions.onRefresh}>
            刷新
          </Button>
          {onOpenTools && <Button variant="secondary" size="sm" disabled={model.refreshing} onClick={onOpenTools}>
            第三方依赖
          </Button>}
        </div>
      </div>}
      {showFilterBar || directory ? (
        <div className="model-providers__controls">
          <div className="model-providers__search-wrap">
            <label className="ui-visually-hidden" htmlFor={searchId}>搜索已配置的服务商</label>
            <input
              id={searchId}
              type="search"
              className="ui-native-control model-providers__search-input"
              value={searchQuery}
              placeholder="查找供应商"
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => setSearchQuery(event.target.value)}
            />
            {searchQuery.length > 0 ? (
              <IconButton icon="x" label="清空搜索" className="model-providers__search-clear" onClick={() => setSearchQuery('')} />
            ) : null}
          </div>
          {directory ? (
            <div className="provider-directory__tools">
              {!selection && displayProviders.length > 1 && (
                <Button size="compact" variant="ghost" onClick={() => setSelection(new Set())}>选择</Button>
              )}
              <Button size="compact" variant="ghost" aria-pressed={masked} onClick={() => setMasked(!masked)}>
                <Icon name={masked ? 'eye-slash' : 'eye'} size="sm" />账号打码
              </Button>
              <IconButton icon="arrow-clockwise" label="刷新" disabled={model.refreshing} onClick={actions.onRefresh} />
            </div>
          ) : <div className="model-providers__filters" role="group" aria-label="按状态筛选">
            {FILTER_OPTIONS.map((option) => (
              <button
                key={option.id}
                type="button"
                className="model-providers__filter filter-chip"
                aria-pressed={stateFilter === option.id}
                onClick={() => setStateFilter(option.id)}
              >
                {option.label}
              </button>
            ))}
          </div>}
        </div>
      ) : null}
      {directory && selection && (
        <div className="provider-directory__selection">
          <label>
            <input
              type="checkbox"
              checked={filtered.totalMatches > 0 && [...filtered.active, ...filtered.disabled].every((r) => selection.has(r.provider))}
              onChange={(e) => setSelection(new Set(e.target.checked ? [...filtered.active, ...filtered.disabled].map((r) => r.provider) : []))}
            />
            {selection.size ? `已选择 ${selection.size} 个供应商` : '勾选要移动或移除的供应商'}
          </label>
          {['移到分组', '移除'].map((label) => (
            <Button key={label} size="compact" variant="ghost" disabled={!selection.size}
              onClick={() => handleUnavailable(label, 'user.provider.catalog')}>{label}</Button>
          ))}
          <Button size="compact" variant="ghost" onClick={() => setSelection(null)}>完成</Button>
        </div>
      )}
      {model.outcomeUnknown ? (
        <Notice tone="warning" role="alert" action={{ label: '刷新列表', onClick: actions.onRefresh }}>
          {PAGE_COPY.unknown}
        </Notice>
      ) : null}
      {renderBody()}
      {directory && !selection && !choiceOpen && (
        <Button ref={addTrigger} variant="ghost" size="sm" disabled={writeBlocked}
          onClick={() => { fromConnect.current = false; handleOpenAdd(); }}>
          <Icon name="plus" size="sm" />添加供应商
        </Button>
      )}
      <ProviderAddChoiceDialog
        onCreate={writeBlocked || switchBusy || model.refreshing ? undefined : actions.onUpdate}
        preferred={preferred}
        open={choiceOpen && dialog === null && catalog !== null}
        query={choiceQuery}
        catalog={catalog}
        configuredProviders={configuredProviders}
        canLogin={Boolean(actions.onOpenAdd && model.canLogin)}
        canImportKey={Boolean(actions.onOpenAdd && model.canImportKey)}
        onChangeQuery={setChoiceQuery}
        onChoose={handleChoose}
        onUnavailable={handleUnavailable}
        onClose={() => {
          setChoiceOpen(false);
          if (directory) {
            const trigger = fromConnect.current ? connectTrigger : addTrigger;
            requestAnimationFrame(() => trigger.current?.focus());
          }
        }}
      />
      {dialog?.kind === 'add' ? (
        <AddProviderDialog
          directory={Boolean(directory)}
          preset={directory?.presets.find((item) => item.provider === dialog.provider)}
          model={dialog}
          actions={actions}
          onBack={openedFromChoice ? handleBackFromAdd : undefined}
        />
      ) : null}
      {dialog?.kind === 'login' ? <SubscriptionLoginDialog model={dialog} actions={actions} /> : null}
      {dialog?.kind === 'remove' ? (
        <RemoveCredentialDialog
          model={dialog}
          actions={actions}
          displayLabel={masked ? (dialog.credential.kind === 'account' ? '所选账号' : '所选 Key')
            : removeDisplayLabel(displayProviders, dialog.provider, dialog.credential)}
        />
      ) : null}
    </section>
  );
}
