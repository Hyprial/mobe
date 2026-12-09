/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P4-plan §2.3):
 * - The view takes only `{model, actions}`. A control whose action is absent is not drawn (§4.7).
 * - A failed read draws its own state with a read-again button; the empty state appears only for a running
 *   gateway with no provider.
 * - The unknown-outcome bar sits above the list and disables the add button until a read succeeds.
 */
import { Button, EmptyState, ErrorState, LoadingState, Notice } from '../../../../components/primitives';
import type { ProviderKeysActions } from '../use-provider-keys-controller';
import type { ProviderKeysViewModel, ProviderRowModel } from '../provider-keys-view-model';
import { PAGE_COPY } from '../provider-copy';
import { AddProviderDialog } from './AddProviderDialog';
import { RemoveCredentialDialog } from './RemoveCredentialDialog';
import { SubscriptionLoginDialog } from './SubscriptionLoginDialog';
import './model-providers.css';

export interface ProviderKeysViewProps {
  readonly model: ProviderKeysViewModel;
  readonly actions: ProviderKeysActions;
}

function ProviderRow({ row, actions }: { readonly row: ProviderRowModel; readonly actions: ProviderKeysActions }) {
  const panelId = `provider-${row.provider}-credentials`;
  return (
    <li className="model-provider">
      <button
        type="button"
        className="model-provider__head disclosure-trigger"
        aria-expanded={row.expanded}
        aria-controls={panelId}
        onClick={() => actions.onToggle(row.provider)}
      >
        <span className="model-provider__initial" aria-hidden="true">{row.initial}</span>
        <span className="model-provider__name">{row.provider}</span>
        <span className="model-provider__summary">{row.summary}</span>
      </button>
      {row.expanded ? (
        <ul id={panelId} className="model-provider__credentials">
          {row.credentials.map((credential) => {
            const kindLabel = credential.kind === 'account' ? '订阅账号' : 'Key';
            const removeLabel = credential.kind === 'account' ? '退出账号' : '删除 Key';
            return (
              <li key={`${credential.kind}:${credential.id}`} className="model-credential">
                <span className="model-credential__kind">{kindLabel}</span>
                <code className="model-credential__id">{credential.id}</code>
                <span className="model-credential__state">{credential.enabled ? '已启用' : '已停用'}</span>
                {actions.onAskRemove ? (
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={`${removeLabel} ${credential.id}`}
                    onClick={() => actions.onAskRemove?.(row.provider, { kind: credential.kind, id: credential.id })}
                  >
                    {removeLabel}
                  </Button>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}
    </li>
  );
}

function Body({ model, actions }: ProviderKeysViewProps) {
  switch (model.gateway) {
    case 'loading':
      return <LoadingState title="正在读取 provider" />;
    case 'read-failed':
      return <ErrorState title={PAGE_COPY.readFailed} message="刷新后再核对账号和 Key。" retryable retryLabel="重新读取" onRetry={actions.onRefresh} />;
    case 'service-error':
      return <ErrorState title={PAGE_COPY.readFailed} message={PAGE_COPY.serviceError} retryable retryLabel="重新读取" onRetry={actions.onRefresh} />;
    case 'forbidden':
      return <ErrorState title={PAGE_COPY.readFailed} message={PAGE_COPY.forbidden} />;
    case 'running':
      if (model.providers.length === 0) return <EmptyState title="没有 provider" description={PAGE_COPY.empty} />;
      return (
        <ul className="model-providers__list">
          {model.providers.map((row) => <ProviderRow key={row.provider} row={row} actions={actions} />)}
        </ul>
      );
  }
}

export function ProviderKeysView({ model, actions }: ProviderKeysViewProps) {
  const dialog = model.dialog;
  return (
    <section className="model-providers" aria-busy={model.refreshing || model.gateway === 'loading'}>
      <p className="model-providers__intro">{PAGE_COPY.running}</p>
      <div className="model-providers__toolbar">
        {actions.onOpenAdd ? (
          <Button variant="primary" size="sm" disabled={model.outcomeUnknown} onClick={() => actions.onOpenAdd?.()}>
            添加
          </Button>
        ) : null}
        <Button variant="secondary" size="sm" loading={model.refreshing} onClick={actions.onRefresh}>
          刷新
        </Button>
      </div>
      {model.outcomeUnknown ? (
        <Notice tone="warning" role="alert" action={{ label: '刷新列表', onClick: actions.onRefresh }}>
          {PAGE_COPY.unknown}
        </Notice>
      ) : null}
      <Body model={model} actions={actions} />
      {dialog?.kind === 'add' ? <AddProviderDialog model={dialog} actions={actions} /> : null}
      {dialog?.kind === 'login' ? <SubscriptionLoginDialog model={dialog} actions={actions} /> : null}
      {dialog?.kind === 'remove' ? <RemoveCredentialDialog model={dialog} actions={actions} /> : null}
    </section>
  );
}
