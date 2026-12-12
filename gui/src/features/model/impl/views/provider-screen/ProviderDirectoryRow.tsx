/**
 * Decision record (ppx-v1, 2026-12-12; docs/design/provider-proxy-magpie-2026-12-12.md §4):
 * - Reusable provider disclosure row keeping the provider switch outside the disclosure button so clicking
 *   either control has unambiguous focus and activation semantics.
 * - Expanded panel separates 订阅账号 and API Key sections, explains shared gateway impact, preserves the
 *   existing onOpenAdd({provider, method: 'api-key', keepExisting: true}) contract, and reports unavailable
 *   feedback when a write port is absent rather than hiding the entry.
 */
import { Button, Icon, Switch } from '../../../../../components/primitives';
import type { ProviderKeysActions } from '../../use-provider-keys-controller';
import type { ProviderKeysViewModel, ProviderRowModel } from '../../provider-keys-view-model';
import { CredentialRow } from './CredentialRow';

export interface ProviderDirectoryRowProps {
  readonly row: ProviderRowModel;
  readonly model: ProviderKeysViewModel;
  readonly actions: ProviderKeysActions;
  readonly writeBlocked: boolean;
  readonly onUnavailable: (subject: string, source: string) => void;
}

export function ProviderDirectoryRow({
  row,
  model,
  actions,
  writeBlocked,
  onUnavailable,
}: ProviderDirectoryRowProps) {
  const panelId = `provider-${row.provider}-credentials`;
  const accounts = row.credentials.filter((item) => item.kind === 'account');
  const keys = row.credentials.filter((item) => item.kind === 'key');

  const openAddAccount = () => {
    if (actions.onOpenAdd && model.canLogin) {
      actions.onOpenAdd({ provider: row.provider, method: 'subscription' });
      return;
    }
    onUnavailable('订阅账号登录', 'user.provider.login');
  };

  const openAddKey = () => {
    if (actions.onOpenAdd && model.canImportKey) {
      actions.onOpenAdd({ provider: row.provider, method: 'api-key', keepExisting: true });
      return;
    }
    onUnavailable('添加 Key', 'user.provider.login');
  };

  return (
    <li className={`model-provider${row.expanded ? ' model-provider--expanded' : ''}`}>
      <div className="model-provider__row">
        <button
          type="button"
          className="model-provider__head disclosure-trigger"
          aria-expanded={row.expanded}
          aria-controls={panelId}
          onClick={() => actions.onToggle(row.provider)}
        >
          <span className="model-provider__initial" aria-hidden="true">{row.initial}</span>
          <span className="model-provider__identity">
            <span className="model-provider__name">{row.provider}</span>
            <span className="model-provider__summary">
              <span>{row.summary}</span>
              <span className={`model-status-pill model-status-pill--${row.enabled ? 'positive' : 'neutral'}`}>
                <span className="model-status-pill__dot" aria-hidden="true" />
                {row.enabled ? '已启用' : '已停用'}
              </span>
            </span>
          </span>
          <span className="model-provider__chevron" aria-hidden="true">
            <Icon name={row.expanded ? 'caret-up' : 'caret-down'} size="sm" />
          </span>
        </button>
        <div className="model-provider__control">
          <Switch
            hideLabel
            label={`切换 ${row.provider} 启用状态`}
            checked={row.enabled}
            disabled={writeBlocked}
            onChange={() => onUnavailable(`切换 ${row.provider} 状态`, 'user.provider.setEnabled')}
          />
        </div>
      </div>
      {row.expanded ? (
        <div id={panelId} className="model-provider__panel">
          <p className="model-provider__scope-note">更改会影响共用本机模型网关的全部客户端。</p>
          <section className="model-provider__group" aria-label={`订阅账号（${accounts.length}）`}>
            <div className="model-provider__group-head">
              <h3 className="model-provider__group-title">订阅账号</h3>
              <span className="model-provider__group-count">{accounts.length}</span>
            </div>
            {accounts.length > 0 ? (
              <ul className="model-provider__credentials">
                {accounts.map((credential, index) => (
                  <CredentialRow
                    key={`account:${credential.id}`}
                    provider={row.provider}
                    providerEnabled={row.enabled}
                    credential={credential}
                    index={index}
                    writeBlocked={writeBlocked}
                    onAskRemove={actions.onAskRemove}
                    onUnavailable={onUnavailable}
                  />
                ))}
              </ul>
            ) : (
              <p className="model-provider__group-empty">暂无订阅账号</p>
            )}
            <div className="model-provider__group-footer">
              <Button variant="ghost" size="sm" disabled={writeBlocked} onClick={openAddAccount}>
                再登录一个账号
              </Button>
            </div>
          </section>
          <section className="model-provider__group" aria-label={`API Key（${keys.length}）`}>
            <div className="model-provider__group-head">
              <h3 className="model-provider__group-title">API Key</h3>
              <span className="model-provider__group-count">{keys.length}</span>
            </div>
            {keys.length > 0 ? (
              <ul className="model-provider__credentials">
                {keys.map((credential, index) => (
                  <CredentialRow
                    key={`key:${credential.id}`}
                    provider={row.provider}
                    providerEnabled={row.enabled}
                    credential={credential}
                    index={index}
                    writeBlocked={writeBlocked}
                    onAskRemove={actions.onAskRemove}
                    onUnavailable={onUnavailable}
                  />
                ))}
              </ul>
            ) : (
              <p className="model-provider__group-empty">暂无 API Key</p>
            )}
            <div className="model-provider__group-footer">
              <Button variant="ghost" size="sm" disabled={writeBlocked} onClick={openAddKey}>
                再添加一把 Key
              </Button>
            </div>
          </section>
        </div>
      ) : null}
    </li>
  );
}
