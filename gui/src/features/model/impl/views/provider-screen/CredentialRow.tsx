/**
 * Decision record (ppx-v1, 2026-12-12; ppx-p4-view, 2026-12-12; docs/design/provider-proxy-magpie-2026-12-12.md §4):
 * - Reusable credential row shared by Accounts and API keys inside an expanded provider.
 * - Shows a safely masked label, clear status distinguishing parent-disabled from individually-off, an
 *   accessible switch that dispatches desired state via `onSetEnabled` only for supported API keys (never for
 *   subscription accounts and never without both target capability and method access), and a labeled action menu
 *   housing quota/usage, optional subscription refresh and capability-gated confirmation removal.
 */
import { useEffect, useId, useRef, useState } from 'react';
import type { UserProviderSetEnabledParams } from '../../../../../client/generated/types';
import { IconButton, Menu, Switch, type MenuItem } from '../../../../../components/primitives';
import type { CredentialRowModel } from '../../provider-keys-view-model';
import type { ProviderCredential } from '../../provider-accounts-api';
import { maskCredentialLabel } from './provider-mask';

export interface CredentialRowProps {
  readonly masked?: boolean;
  readonly provider: string;
  readonly providerEnabled: boolean;
  readonly credential: CredentialRowModel;
  readonly stateUnknown?: boolean;
  readonly index: number;
  readonly writeBlocked: boolean;
  readonly switchDisabled: boolean;
  readonly canSwitch: boolean;
  readonly canRemove: boolean;
  readonly onSetEnabled?: (target: UserProviderSetEnabledParams) => void;
  readonly onCheck?: (provider: string, target: ProviderCredential) => void;
  readonly stale?: boolean;
  readonly checkStatus?: string;
  readonly onAskRemove?: (provider: string, credential: ProviderCredential) => void;
  readonly onUnavailable: (subject: string, source: string) => void;
}

function stateBadge(providerEnabled: boolean, credentialEnabled: boolean, stateUnknown?: boolean): { readonly label: string; readonly tone: 'positive' | 'warning' | 'neutral' } {
  if (stateUnknown) return { label: '状态未知', tone: 'neutral' };
  if (!providerEnabled && credentialEnabled) {
    return { label: '随服务商停用', tone: 'warning' };
  }
  if (credentialEnabled) {
    return { label: '已启用', tone: 'positive' };
  }
  return { label: '已停用', tone: 'neutral' };
}

export function CredentialRow({
  masked,
  provider,
  providerEnabled,
  credential,
  stateUnknown,
  index,
  writeBlocked,
  switchDisabled,
  canSwitch,
  canRemove,
  onSetEnabled,
  onCheck,
  stale,
  checkStatus,
  onAskRemove,
  onUnavailable,
}: CredentialRowProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const menuWrapRef = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const kindLabel = credential.kind === 'account' ? '账号登录' : 'Key';
  const removeLabel = credential.kind === 'account' ? '退出账号' : '删除 Key';
  const displayLabel = masked ? `${kindLabel} ${index + 1}` : maskCredentialLabel(credential.id, credential.kind, index).label;
  const status = stateBadge(providerEnabled, credential.enabled, stateUnknown);
  const menuLabel = `${kindLabel} ${displayLabel} 操作菜单`;

  useEffect(() => {
    if (!menuOpen) return undefined;
    const onPointerDown = (event: MouseEvent) => {
      if (menuWrapRef.current && !menuWrapRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setMenuOpen(false);
        menuWrapRef.current?.querySelector<HTMLButtonElement>('.ui-icon-button')?.focus();
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [menuOpen]);

  const handleToggleSwitch = (nextEnabled: boolean) => {
    if (stale || switchDisabled) return;
    if (credential.kind === 'key' && canSwitch && onSetEnabled) {
      onSetEnabled({
        provider,
        scope: 'key',
        keyId: credential.id,
        enabled: nextEnabled,
      });
      return;
    }
    onUnavailable(`切换 ${kindLabel} 状态`, 'user.provider.setEnabled');
  };

  const menuItems: MenuItem[] = [
    ...(onCheck ? [{
      id: 'check',
      label: '检查账号连接',
      icon: 'arrow-clockwise' as const,
      onSelect: () => {
        setMenuOpen(false);
        onCheck(provider, { kind: credential.kind, id: credential.id });
      },
    }] : []),
    {
      id: 'quota',
      label: '查看配额与用量',
      icon: 'chart-bar',
      onSelect: () => {
        setMenuOpen(false);
        onUnavailable('查看配额与用量', 'user.provider.quota');
      },
    },
    ...(!stale && !writeBlocked && credential.kind === 'account'
      ? [{
          id: 'refresh-subscription',
          label: '刷新订阅授权',
          icon: 'arrow-clockwise' as const,
          onSelect: () => {
            setMenuOpen(false);
            onUnavailable('刷新订阅授权', 'user.provider.refresh');
          },
        }]
      : []),
    ...(!stale && !writeBlocked
      ? [{
          id: 'remove',
          label: removeLabel,
          icon: 'trash' as const,
          tone: 'danger' as const,
          separatorBefore: true,
          onSelect: () => {
            setMenuOpen(false);
            if (canRemove && onAskRemove) {
              onAskRemove(provider, { kind: credential.kind, id: credential.id });
            } else {
              onUnavailable('删除账号或 Key', 'user.provider.logout');
            }
          },
        }]
      : []),
  ];

  return (
    <li className="model-credential">
      <div className="model-credential__main">
        <code className="model-credential__id">{displayLabel}</code>
        <span className={`model-status-pill model-status-pill--${stale ? 'warning' : status.tone}`}>
          <span className="model-status-pill__dot" aria-hidden="true" />
          {stale ? '列表已失效' : status.label}
        </span>
        {checkStatus && <span className="model-credential__check" role="status">{checkStatus}</span>}
      </div>
      <div className="model-credential__actions">
        {!stale && <Switch
          hideLabel
          label={`切换 ${provider} ${kindLabel} ${displayLabel} 启用状态`}
          checked={credential.enabled}
          disabled={switchDisabled}
          onChange={handleToggleSwitch}
        />}
        <div ref={menuWrapRef} className="model-credential__menu-wrap">
          <IconButton
            icon="dots-three"
            label={menuLabel}
            expanded={menuOpen}
            controls={menuId}
            onClick={() => setMenuOpen((open) => !open)}
          />
          {menuOpen ? (
            <div id={menuId} className="model-credential__menu-popover">
              <Menu label={menuLabel} items={menuItems} autoFocus />
            </div>
          ) : null}
        </div>
      </div>
    </li>
  );
}
