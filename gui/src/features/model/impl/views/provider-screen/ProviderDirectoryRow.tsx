/**
 * Decision record (ppx-v1, 2026-12-12; ppx-p4-view, 2026-12-12; docs/design/provider-proxy-magpie-2026-12-12.md §4):
 * - Reusable provider disclosure row keeping the provider switch outside the disclosure button.
 * - Connects provider and API-key switches to `actions.onSetEnabled` only when BOTH catalog capabilities and
 *   method access allow that exact target; subscription accounts never switch.
 * - Enforces per-row `canAddAccount`/`canImportKey` and per-child `canRemove` via `catalogAllows`, denying
 *   mutations on `catalog: null` until refresh while preserving legacy `catalog: undefined` port-gated actions.
 */
import { useState } from 'react';
import type { UserProviderCatalogResult, UserProviderSetEnabledParams } from '../../../../../client/generated/types';
import { Button, Icon, Switch } from '../../../../../components/primitives';
import type { ProviderKeysActions } from '../../use-provider-keys-controller';
import type { ProviderKeysViewModel, ProviderRowModel } from '../../provider-keys-view-model';
import { PiSetup } from './PiSetup';
import { ProviderEditor } from './settings/ProviderEditor';
import { CredentialRow } from './CredentialRow';
import { canSwitchTarget, catalogAllows } from './provider-capabilities';

const PROTOCOLS = { chat: 'OpenAI 兼容', responses: 'OpenAI Responses', anthropic: 'Anthropic 兼容', gemini: 'Gemini 兼容', decide: 'System One' };

const icons = import.meta.glob<string>('/src/assets/magpie/*.svg', {
  eager: true,
  import: 'default',
  query: '?url&no-inline',
});

export function ProviderIcon({ icon, initial }: Pick<ProviderRowModel, 'icon' | 'initial'>) {
  const [failed, setFailed] = useState(false);
  const src = icon && icons[`/src/assets/magpie/${icon}.svg`];
  if (!src || failed) return <span className="model-provider__initial" aria-hidden="true">{initial}</span>;
  return <img className="model-provider__logo" src={src} alt="" draggable={false} onError={() => setFailed(true)} />;
}

export interface ProviderDirectoryRowProps {
  readonly row: ProviderRowModel;
  readonly masked: boolean;
  readonly selected?: boolean;
  readonly onSelect: () => void;
  readonly model: ProviderKeysViewModel;
  readonly actions: ProviderKeysActions;
  readonly catalog: UserProviderCatalogResult | null | undefined;
  readonly switchBusy: boolean;
  readonly onSetEnabled?: (target: UserProviderSetEnabledParams) => void;
  readonly writeBlocked: boolean;
  readonly onUnavailable: (subject: string, source: string) => void;
}

export function ProviderDirectoryRow({
  row,
  masked,
  selected,
  onSelect,
  model,
  actions,
  catalog,
  switchBusy,
  onSetEnabled,
  writeBlocked,
  onUnavailable,
}: ProviderDirectoryRowProps) {
  const panelId = `provider-${row.provider}-credentials`;
  const accounts = row.credentials.filter((item) => item.kind === 'account');
  const keys = row.credentials.filter((item) => item.kind === 'key');
  const capability = catalog?.capabilities.find(item => item.provider === row.provider);
  const providerUnknown = !row.enabled && capability?.canSetEnabled === false && capability?.canImportKey === true;
  const stale = actions.credentialCheck?.providerStale(row.provider);
  const providerWriteBlocked = stale || writeBlocked || switchBusy;
  const switchDisabled = providerWriteBlocked || capability?.canSetEnabled === false;
  const hasRemovePort = Boolean(actions.onAskRemove && model.canRemove);
  const canSwitchProvider = canSwitchTarget(catalog, Boolean(onSetEnabled), row.provider);
  const canAddAccount = catalogAllows(
    catalog,
    Boolean(actions.onOpenAdd && model.canLogin),
    (loaded) => loaded.capabilities.find((c) => c.provider === row.provider)?.canAddAccount === true,
  );
  const canImportKey = catalogAllows(
    catalog,
    Boolean(actions.onOpenAdd && model.canImportKey),
    (loaded) => loaded.capabilities.find((c) => c.provider === row.provider)?.canImportKey === true,
  );
  const canRemoveChild = (kind: 'account' | 'key', id: string) =>
    catalogAllows(catalog, hasRemovePort, (loaded) => {
      const entry = loaded.capabilities.find((c) => c.provider === row.provider);
      if (!entry) return false;
      return kind === 'key'
        ? entry.keys.some((k) => k.keyId === id && k.canRemove)
        : entry.accounts.some((a) => a.accountId === id && a.canRemove);
    });

  const handleToggleProvider = (nextEnabled: boolean) => {
    if (switchDisabled) return;
    if (canSwitchProvider && onSetEnabled) {
      onSetEnabled({ provider: row.provider, scope: 'provider', enabled: nextEnabled });
      return;
    }
    onUnavailable(`切换 ${row.provider} 状态`, 'user.provider.setEnabled');
  };

  const openAddAccount = () => {
    if (writeBlocked) return;
    if (canAddAccount && actions.onOpenAdd) {
      actions.onOpenAdd({ provider: row.provider, method: 'subscription' });
      return;
    }
    onUnavailable('账号登录', catalog === null ? 'user.provider.catalog' : 'user.provider.login');
  };

  const openAddKey = () => {
    if (providerWriteBlocked) return;
    if (canImportKey && actions.onOpenAdd) {
      actions.onOpenAdd({ provider: row.provider, method: 'api-key', keepExisting: true });
      return;
    }
    onUnavailable('添加 Key', catalog === null ? 'user.provider.catalog' : 'user.provider.login');
  };

  const detail = row.detail;
  const toggle = stale ? <span>请刷新列表</span> : (
    <Switch
      hideLabel
      label={`切换 ${row.provider} 启用状态`}
      checked={row.enabled}
      disabled={switchDisabled}
      onChange={handleToggleProvider}
    />
  );
  const panel = row.expanded && (
    <div id={panelId} className="model-provider__panel">
      <p className="model-provider__scope-note">更改会影响共用本机模型网关的全部客户端。</p>
      {(!detail || detail.subscription || accounts.length > 0) && <section className="model-provider__group" aria-label={`账号登录（${accounts.length}）`}>
        <div className="model-provider__group-head">
          <h3 className="model-provider__group-title">账号登录</h3>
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
                masked={masked}
                index={index}
                writeBlocked={writeBlocked}
                switchDisabled={writeBlocked || switchBusy}
                canSwitch={false}
                canRemove={canRemoveChild('account', credential.id)}
                onSetEnabled={onSetEnabled}
                onCheck={actions.credentialCheck?.check}
                stale={actions.credentialCheck?.stale(row.provider, credential)}
                checkStatus={actions.credentialCheck?.status(row.provider, credential)}
                onAskRemove={actions.onAskRemove}
                onUnavailable={onUnavailable}
              />
            ))}
          </ul>
        ) : (
          <p className="model-provider__group-empty">还没有账号登录</p>
        )}
        <div className="model-provider__group-footer">
          <Button variant="ghost" size="sm" disabled={writeBlocked} onClick={openAddAccount}>
            再登录一个账号
          </Button>
        </div>
      </section>}
      {(!detail?.subscription || keys.length > 0) && <section className="model-provider__group" aria-label={`API Key（${keys.length}）`}>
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
                stateUnknown={!credential.enabled && (
                  catalog === null ||
                  (capability?.canImportKey === true && capability.keys.some(key => key.keyId === credential.id && !key.canSetEnabled))
                )}
                masked={masked}
                index={index}
                writeBlocked={writeBlocked}
                switchDisabled={writeBlocked || switchBusy || capability?.keys.some(
                  key => key.keyId === credential.id && !key.canSetEnabled,
                ) === true}
                canSwitch={canSwitchTarget(catalog, Boolean(onSetEnabled), row.provider, credential.id)}
                canRemove={canRemoveChild('key', credential.id)}
                onSetEnabled={onSetEnabled}
                onCheck={actions.credentialCheck?.check}
                stale={actions.credentialCheck?.stale(row.provider, credential)}
                checkStatus={actions.credentialCheck?.status(row.provider, credential)}
                onAskRemove={actions.onAskRemove}
                onUnavailable={onUnavailable}
              />
            ))}
          </ul>
        ) : (
          <p className="model-provider__group-empty">暂无 API Key</p>
        )}
        <div className="model-provider__group-footer">
          <Button variant="ghost" size="sm" disabled={providerWriteBlocked} onClick={openAddKey}>
            再添加一把 Key
          </Button>
        </div>
      </section>}
    </div>
  );

  return (
    <li className={`model-provider${row.expanded ? ' model-provider--expanded' : ''}`}>
      <div className="model-provider__row">
        {selected !== undefined && (
          <input type="checkbox" checked={selected} aria-label={`选择 ${detail?.name ?? row.provider}`} onChange={onSelect} />
        )}
        <button
          type="button"
          className="model-provider__head disclosure-trigger"
          aria-expanded={row.expanded}
          aria-controls={row.expanded ? panelId : undefined}
          aria-haspopup={detail ? 'dialog' : undefined}
          onClick={selected === undefined ? () => actions.onToggle(row.provider) : onSelect}
        >
          <ProviderIcon key={row.icon} icon={row.icon} initial={row.initial} />
          <span className="model-provider__identity">
            <span className="model-provider__name">{detail?.name ?? row.provider}</span>
            <span className="model-provider__summary">
              <span>{detail ? [
                masked ? undefined : detail.host || row.provider,
                detail.models ? `${detail.models.filter((item) => item.on).length} 个模型` : '模型数量未知',
              ].filter(Boolean).join(' · ') : row.summary}</span>
              {!detail && <span className={`model-status-pill model-status-pill--${stale ? 'warning' : row.enabled ? 'positive' : 'neutral'}`}>
                <span className="model-status-pill__dot" aria-hidden="true" />
                {stale ? '列表已失效' : row.enabled ? '已启用' : providerUnknown ? '状态未知' : '已停用'}
              </span>}
            </span>
          </span>
          {selected !== undefined ? null : detail ? (
            <span className="provider-directory__status">
              {stale ? '列表已失效' : providerUnknown ? '状态未知' : !row.enabled ? '已停用' : detail.subscription ? `${row.accountCount} 个账号`
                : detail.hasKey ? `${row.keyCount} 把密钥` : detail.keyOptional ? '无需密钥'
                  : detail.ready === false ? '未就绪' : '状态未知'}
            </span>
          ) : <span className="model-provider__chevron" aria-hidden="true">
            <Icon name={row.expanded ? 'caret-up' : 'caret-down'} size="sm" />
          </span>}
        </button>
        {selected === undefined && <div className="model-provider__control">
          {toggle}
          {detail && <Icon name="caret-right" size="sm" />}
        </div>}
      </div>
      {row.expanded ? (
        detail ? (
          <ProviderEditor
            key={detail.revision ?? row.provider}
            open={model.dialog === null}
            detail={detail}
            directory={catalog?.directory}
            enabled={new Set(model.providers.filter((item) => item.enabled).map((item) => item.provider))}
            busy={switchBusy || model.refreshing}
            onUpdate={writeBlocked || !catalog?.capabilities.some((item) => item.provider === row.provider && item.canSetEnabled)
              ? undefined : actions.onUpdate}
            onClose={() => actions.onToggle(row.provider)}
          >
            <div className="provider-editor__head">
              <ProviderIcon key={row.icon} icon={row.icon} initial={row.initial} />
              <span>{masked ? null : detail.host}</span>
              {toggle}
            </div>
            <dl className="provider-editor__fields">
              <dt>名称</dt><dd>{detail.name}</dd>
              <dt>ID</dt><dd>{row.provider}</dd>
              {detail.protocols?.length ? <><dt>协议</dt><dd>{detail.protocols.map((id) => PROTOCOLS[id]).join(' · ')}</dd></> : null}
            </dl>
            {actions.pi && !detail.subscription && model.dialog === null && !model.refreshing && (
              <PiSetup key={row.provider} ports={actions.pi} provider={row.provider}
                authorize={canImportKey && !providerWriteBlocked ? openAddKey : undefined} />
            )}
            {panel}
          </ProviderEditor>
        ) : panel
      ) : null}
    </li>
  );
}
