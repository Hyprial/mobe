/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; ppx-v1, 2026-12-12; docs/design/provider-proxy-magpie-2026-12-12.md §4):
 * - Shared provider screen built over the existing six daemon methods, keeping existing compatibility labels
 *   while adding search, state filtering, a folded disabled section, separated account/key groups, safe label
 *   masking, accessible switches and action menus, an Add choice sheet handing off to AddProviderDialog,
 *   visible stale-read retention on refresh failure, and an unqueried state when the list port is absent.
 * - Missing capabilities stay visible and keyboard reachable on the authorized page and report via
 *   useNotifyUnavailable without sending refused requests, collecting secrets or inventing synthetic rows.
 * - Denied access (forbidden) immediately clears any prior directory snapshot.
 */
import { useCallback, useEffect, useId, useState } from 'react';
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
import type { ProviderKeysActions } from '../use-provider-keys-controller';
import type { AddMethod, ProviderKeysViewModel, ProviderRowModel } from '../provider-keys-view-model';
import { PAGE_COPY } from '../provider-copy';
import { AddProviderDialog } from './AddProviderDialog';
import { RemoveCredentialDialog } from './RemoveCredentialDialog';
import { SubscriptionLoginDialog } from './SubscriptionLoginDialog';
import { ProviderAddChoiceDialog } from './provider-screen/ProviderAddChoiceDialog';
import { ProviderDirectoryRow } from './provider-screen/ProviderDirectoryRow';
import { filterProviders, maskCredentialLabel, type ProviderFilter } from './provider-screen/provider-mask';
import './model-providers.css';

export type ProviderKeysViewProps =
  | {
      readonly model: ProviderKeysViewModel;
      readonly actions: ProviderKeysActions;
      readonly listAvailable?: true;
    }
  | {
      readonly listAvailable: false;
      readonly model?: undefined;
      readonly actions?: undefined;
    };

const FILTER_OPTIONS: readonly { readonly id: ProviderFilter; readonly label: string }[] = [
  { id: 'all', label: '全部' },
  { id: 'enabled', label: '已启用' },
  { id: 'disabled', label: '已停用' },
];

function UnqueriedProviderView() {
  const notifyUnavailable = useNotifyUnavailable();
  const [choiceOpen, setChoiceOpen] = useState(false);
  const [choiceQuery, setChoiceQuery] = useState('');

  const handleUnavailable = useCallback((subject: string, source: string) => {
    notifyUnavailable(subject, { source });
  }, [notifyUnavailable]);

  return (
    <section className="model-providers" data-state="unqueried">
      <div className="model-providers__toolbar">
        <div className="model-providers__actions">
          <Button
            variant="primary"
            size="sm"
            onClick={() => handleUnavailable('添加模型服务商', 'user.provider.login')}
          >
            添加
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setChoiceOpen(true)}
          >
            选择服务商
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => handleUnavailable('读取模型服务商列表', 'user.provider.list')}
          >
            刷新
          </Button>
        </div>
      </div>
      <EmptyState
        title="尚未读取模型服务商列表"
        description="当前没有模型服务商列表数据。可点击「刷新」再次尝试，或按需选择添加方式。"
      />
      <ProviderAddChoiceDialog
        open={choiceOpen}
        query={choiceQuery}
        canLogin={false}
        canImportKey={false}
        onChangeQuery={setChoiceQuery}
        onChoose={() => handleUnavailable('添加模型服务商', 'user.provider.login')}
        onUnavailable={handleUnavailable}
        onClose={() => setChoiceOpen(false)}
      />
    </section>
  );
}

interface ConnectedViewProps {
  readonly model: ProviderKeysViewModel;
  readonly actions: ProviderKeysActions;
}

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

function ConnectedProviderView({ model, actions }: ConnectedViewProps) {
  const notifyUnavailable = useNotifyUnavailable();
  const searchId = useId();
  const disabledFoldId = useId();
  const [searchQuery, setSearchQuery] = useState('');
  const [stateFilter, setStateFilter] = useState<ProviderFilter>('all');
  const [disabledExpanded, setDisabledExpanded] = useState(false);
  const [choiceOpen, setChoiceOpen] = useState(false);
  const [choiceQuery, setChoiceQuery] = useState('');
  const [lastGoodProviders, setLastGoodProviders] = useState<readonly ProviderRowModel[] | null>(null);
  const [staleExpanded, setStaleExpanded] = useState<ReadonlySet<string>>(() => new Set());

  useEffect(() => {
    if (model.gateway === 'running') {
      setLastGoodProviders(model.providers);
      setStaleExpanded(new Set(model.providers.filter((item) => item.expanded).map((item) => item.provider)));
    } else if (model.gateway === 'forbidden') {
      setLastGoodProviders(null);
      setStaleExpanded(new Set());
    }
  }, [model.gateway, model.providers]);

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
    if (writeBlocked) setChoiceOpen(false);
  }, [writeBlocked]);

  const handleOpenAdd = () => {
    if (writeBlocked) return;
    if (actions.onOpenAdd) {
      actions.onOpenAdd();
      return;
    }
    handleUnavailable('添加模型服务商', 'user.provider.login');
  };

  const handleChooseMethod = (method: AddMethod, provider: string) => {
    setChoiceOpen(false);
    if (writeBlocked) return;
    if (actions.onOpenAdd) {
      actions.onOpenAdd({ provider, method });
      return;
    }
    handleUnavailable(method === 'subscription' ? '订阅账号登录' : '添加 Key', 'user.provider.login');
  };

  const clearFilters = () => {
    setSearchQuery('');
    setStateFilter('all');
  };

  const showFilterBar = (model.gateway === 'running' || isStale) && (displayProviders.length > 0 || searchQuery.length > 0 || stateFilter !== 'all');
  const filtered = filterProviders(displayProviders, searchQuery, stateFilter);
  const directDisabled = searchQuery.trim().length > 0 || stateFilter === 'disabled';

  const renderDirectory = () => {
    if (model.gateway === 'running' && displayProviders.length === 0) {
      return <EmptyState title="没有 provider" description={PAGE_COPY.empty} />;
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
            {filtered.active.map((row) => (
              <ProviderDirectoryRow
                key={row.provider}
                row={row}
                model={model}
                actions={effectiveActions}
                writeBlocked={writeBlocked}
                onUnavailable={handleUnavailable}
              />
            ))}
          </ul>
        ) : null}
        {filtered.disabled.length > 0 && directDisabled ? (
          <ul className="model-providers__list model-providers__list--disabled">
            {filtered.disabled.map((row) => (
              <ProviderDirectoryRow
                key={row.provider}
                row={row}
                model={model}
                actions={effectiveActions}
                writeBlocked={writeBlocked}
                onUnavailable={handleUnavailable}
              />
            ))}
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
                {filtered.disabled.map((row) => (
                  <ProviderDirectoryRow
                    key={row.provider}
                    row={row}
                    model={model}
                    actions={effectiveActions}
                    writeBlocked={writeBlocked}
                    onUnavailable={handleUnavailable}
                  />
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  };

  const renderBody = () => {
    if (isStale) {
      const title = model.gateway === 'service-error' ? PAGE_COPY.serviceErrorTitle : PAGE_COPY.readFailed;
      return (
        <>
          <Notice tone="warning" role="alert" action={{ label: '重新读取', onClick: actions.onRefresh }}>
            {`${title}。当前显示上次读取结果，写入操作已暂停。`}
          </Notice>
          {renderDirectory()}
        </>
      );
    }
    switch (model.gateway) {
      case 'loading':
        return <LoadingState title="正在读取 provider" />;
      case 'read-failed':
        return <ErrorState title={PAGE_COPY.readFailed} message="刷新后再核对账号和 Key。" retryable retryLabel="重新读取" onRetry={actions.onRefresh} />;
      case 'service-error':
        return <ErrorState title={PAGE_COPY.serviceErrorTitle} message={PAGE_COPY.serviceErrorHint} retryable retryLabel="重新读取" onRetry={actions.onRefresh} />;
      case 'forbidden':
        return <ErrorState title={PAGE_COPY.forbiddenTitle} message={PAGE_COPY.forbidden} />;
      case 'running':
        return renderDirectory();
    }
  };

  return (
    <section className="model-providers" aria-busy={model.refreshing || model.gateway === 'loading'}>
      {model.gateway === 'running' ? <p className="model-providers__intro">{PAGE_COPY.running}</p> : null}
      <div className="model-providers__toolbar">
        <div className="model-providers__actions">
          <Button variant="primary" size="sm" disabled={writeBlocked} onClick={handleOpenAdd}>
            添加
          </Button>
          <Button variant="secondary" size="sm" disabled={writeBlocked} onClick={() => setChoiceOpen(true)}>
            选择服务商
          </Button>
          <Button variant="secondary" size="sm" loading={model.refreshing} onClick={actions.onRefresh}>
            刷新
          </Button>
        </div>
      </div>
      {showFilterBar ? (
        <div className="model-providers__controls">
          <div className="model-providers__search-wrap">
            <label className="ui-visually-hidden" htmlFor={searchId}>搜索已配置的服务商</label>
            <input
              id={searchId}
              type="search"
              className="ui-native-control model-providers__search-input"
              value={searchQuery}
              placeholder="搜索服务商名称"
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => setSearchQuery(event.target.value)}
            />
            {searchQuery.length > 0 ? (
              <IconButton icon="x" label="清空搜索" className="model-providers__search-clear" onClick={() => setSearchQuery('')} />
            ) : null}
          </div>
          <div className="model-providers__filters" role="group" aria-label="按状态筛选">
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
          </div>
        </div>
      ) : null}
      {model.outcomeUnknown ? (
        <Notice tone="warning" role="alert" action={{ label: '刷新列表', onClick: actions.onRefresh }}>
          {PAGE_COPY.unknown}
        </Notice>
      ) : null}
      {renderBody()}
      <ProviderAddChoiceDialog
        open={choiceOpen}
        query={choiceQuery}
        canLogin={Boolean(actions.onOpenAdd && model.canLogin)}
        canImportKey={Boolean(actions.onOpenAdd && model.canImportKey)}
        onChangeQuery={setChoiceQuery}
        onChoose={handleChooseMethod}
        onUnavailable={handleUnavailable}
        onClose={() => setChoiceOpen(false)}
      />
      {dialog?.kind === 'add' ? <AddProviderDialog model={dialog} actions={actions} /> : null}
      {dialog?.kind === 'login' ? <SubscriptionLoginDialog model={dialog} actions={actions} /> : null}
      {dialog?.kind === 'remove' ? (
        <RemoveCredentialDialog
          model={dialog}
          actions={actions}
          displayLabel={removeDisplayLabel(displayProviders, dialog.provider, dialog.credential)}
        />
      ) : null}
    </section>
  );
}

export function ProviderKeysView(props: ProviderKeysViewProps) {
  if (props.listAvailable === false) {
    return <UnqueriedProviderView />;
  }
  return <ConnectedProviderView model={props.model} actions={props.actions} />;
}
