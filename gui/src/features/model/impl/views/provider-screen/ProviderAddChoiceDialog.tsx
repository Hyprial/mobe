/**
 * Decision record (ppx-v1, 2026-12-12; ppx-p4-view, 2026-12-12; docs/design/provider-proxy-magpie-2026-12-12.md §4):
 * - Searchable Add choice sheet presenting Subscription and API key sections over the shared Dialog primitive.
 * - Renders grouped catalog tiles from `catalog.choices` plus manual fallback without hardcoded providers.
 * - Configured API-key presets append via `keepExisting: true`; unconfigured presets create via `new: true`;
 *   subscriptions omit `new`. Respects capabilities and ports via `canChooseTarget`, notifying unavailable
 *   without collecting secrets when denied or when `catalog === null`.
 */
import { useId, useRef, type KeyboardEvent } from 'react';
import type { UserProviderCatalogResult } from '../../../../../client/generated/types';
import { Button, Dialog, Icon, IconButton, ListRow, type IconName } from '../../../../../components/primitives';
import type { AddPreset } from '../../use-provider-keys-controller';
import { validProviderName, type AddMethod } from '../../provider-keys-view-model';
import { canChooseTarget, filterCatalogChoices } from './provider-capabilities';

export interface ProviderAddChoiceDialogProps {
  readonly open: boolean;
  readonly query: string;
  readonly catalog: UserProviderCatalogResult | null | undefined;
  readonly configuredProviders: ReadonlySet<string>;
  readonly canLogin: boolean;
  readonly canImportKey: boolean;
  readonly onChangeQuery: (query: string) => void;
  readonly onChoose: (preset: AddPreset) => void;
  readonly onUnavailable: (subject: string, source: string) => void;
  readonly onClose: () => void;
}

const SECTIONS: readonly {
  readonly kind: AddMethod;
  readonly label: string;
  readonly icon: IconName;
  readonly subject: string;
  readonly emptyHint: string;
  readonly prefillHint: (provider: string) => string;
}[] = [
  {
    kind: 'subscription',
    label: '订阅账号',
    icon: 'user',
    subject: '订阅账号登录',
    emptyHint: '发起浏览器或设备码订阅登录',
    prefillHint: (provider) => `使用「${provider}」开始订阅登录`,
  },
  {
    kind: 'api-key',
    label: 'API Key',
    icon: 'plugs-connected',
    subject: '添加 Key',
    emptyHint: '输入服务商名称与 API Key',
    prefillHint: (provider) => `为「${provider}」添加 API Key`,
  },
];

export function ProviderAddChoiceDialog({
  open,
  query,
  catalog,
  configuredProviders,
  canLogin,
  canImportKey,
  onChangeQuery,
  onChoose,
  onUnavailable,
  onClose,
}: ProviderAddChoiceDialogProps) {
  const searchId = useId();
  const searchRef = useRef<HTMLInputElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const trimmed = query.trim();
  const prefill = validProviderName(trimmed) ? trimmed : '';
  const catalogLoaded = catalog !== undefined && catalog !== null;
  const filtered = catalogLoaded ? filterCatalogChoices(catalog.choices, query) : null;

  const choiceButtons = () =>
    Array.from(scrollRef.current?.querySelectorAll<HTMLButtonElement>('button.model-choice-tile') ?? []);

  const handleSearchKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key !== 'ArrowDown') return;
    const first = choiceButtons()[0];
    if (!first) return;
    event.preventDefault();
    first.focus();
  };

  const handleListKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const buttons = choiceButtons();
    const active = document.activeElement instanceof HTMLButtonElement ? document.activeElement : null;
    const index = active ? buttons.indexOf(active) : -1;
    if (index < 0) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      buttons[(index + 1) % buttons.length]?.focus();
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      if (index === 0) searchRef.current?.focus();
      else buttons[index - 1]?.focus();
    } else if (event.key === 'Home') {
      event.preventDefault();
      buttons[0]?.focus();
    } else if (event.key === 'End') {
      event.preventDefault();
      buttons[buttons.length - 1]?.focus();
    }
  };

  const portFor = (kind: AddMethod) => (kind === 'subscription' ? canLogin : canImportKey);

  const selectTarget = (kind: AddMethod, provider: string, fromPreset: boolean) => {
    if (!canChooseTarget(catalog, kind, provider, configuredProviders, portFor(kind))) {
      onUnavailable(
        kind === 'subscription' ? '订阅账号登录' : '添加 Key',
        catalog === null ? 'user.provider.catalog' : 'user.provider.login',
      );
      return;
    }
    if (kind === 'subscription') {
      onChoose({ provider, method: 'subscription' });
    } else if (provider && configuredProviders.has(provider)) {
      onChoose({ provider, method: 'api-key', keepExisting: true });
    } else if (fromPreset) {
      onChoose({ provider, method: 'api-key', new: true });
    } else {
      onChoose({ provider, method: 'api-key' });
    }
  };

  const tileMeta = (kind: AddMethod, provider: string): string => {
    const configured = configuredProviders.has(provider);
    if (kind === 'subscription') return configured ? '已配置' : '订阅登录';
    if (!configured) return '新建预设';
    const entry = catalog?.capabilities.find((item) => item.provider === provider);
    return entry && !entry.canImportKey ? '已配置' : '已配置 · 追加 Key';
  };

  return (
    <Dialog
      open={open}
      title="选择模型服务商"
      onClose={onClose}
      closeOnBackdrop={false}
      initialFocusRef={searchRef}
      className="model-choice-dialog"
      actions={[{ label: '取消', onClick: onClose, variant: 'secondary' }]}
    >
      <div className="model-choice">
        <div className="model-choice__search-row">
          <div className="model-choice__search-wrap">
            <label className="ui-visually-hidden" htmlFor={searchId}>搜索服务商</label>
            <input
              ref={searchRef}
              id={searchId}
              type="search"
              className="ui-native-control model-choice__search"
              value={query}
              placeholder={catalogLoaded ? '搜索服务商或预设名称' : '输入服务商名称'}
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => onChangeQuery(event.target.value)}
              onKeyDown={handleSearchKeyDown}
            />
            {query.length > 0 ? (
              <IconButton
                icon="x"
                label="清空服务商搜索"
                className="model-choice__search-clear"
                onClick={() => onChangeQuery('')}
              />
            ) : null}
          </div>
          {!catalogLoaded ? (
            <Button
              variant="secondary"
              size="sm"
              onClick={() => onUnavailable('读取预设服务商目录', 'user.provider.catalog')}
            >
              读取预设目录
            </Button>
          ) : null}
        </div>
        {!catalogLoaded ? (
          <p className="model-choice__hint">当前未读取预设目录，可直接选择方式并手动输入服务商名。</p>
        ) : catalog.choices.length === 0 ? (
          <p className="model-choice__hint">当前目录没有可选预设，可手动输入服务商名。</p>
        ) : trimmed.length > 0 && filtered && filtered.totalMatches === 0 ? (
          <div className="model-choice__empty-row">
            <p className="model-choice__hint">没有匹配的预设服务商，可清除搜索或手动输入服务商名。</p>
            <Button variant="ghost" size="sm" onClick={() => onChangeQuery('')}>
              清除搜索
            </Button>
          </div>
        ) : null}
        <div ref={scrollRef} className="model-choice__scroll" onKeyDown={handleListKeyDown}>
          {SECTIONS.map((section) => {
            const items = filtered?.[section.kind] ?? [];
            return (
              <section key={section.kind} className="model-choice__section" aria-label={section.label}>
                <h3 className="model-choice__heading">{section.label}</h3>
                {items.length > 0 ? (
                  <div className="model-choice__grid">
                    {items.map((choice) => (
                      <ListRow
                        key={`${choice.kind}:${choice.provider}`}
                        title={choice.label}
                        subtitle={choice.provider}
                        meta={tileMeta(choice.kind, choice.provider)}
                        leading={
                          <span className="model-choice-tile__initial" aria-hidden="true">
                            {(choice.label.trim() || choice.provider.trim()).charAt(0).toUpperCase() || '?'}
                          </span>
                        }
                        trailing={<Icon name="arrow-right" size="sm" />}
                        className="model-choice-tile"
                        onClick={() => selectTarget(choice.kind, choice.provider, true)}
                      />
                    ))}
                  </div>
                ) : null}
                <ListRow
                  title="手动输入服务商名"
                  subtitle={prefill ? section.prefillHint(prefill) : section.emptyHint}
                  leading={<Icon name={section.icon} size="sm" />}
                  trailing={<Icon name="arrow-right" size="sm" />}
                  className="model-choice-tile"
                  onClick={() => selectTarget(section.kind, prefill, false)}
                />
              </section>
            );
          })}
        </div>
      </div>
    </Dialog>
  );
}
