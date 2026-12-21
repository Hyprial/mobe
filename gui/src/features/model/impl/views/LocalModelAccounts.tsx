/**
 * Decision record (本机模型账号, journey M1–M3, #1521, 2026-12-20):
 * - One surface for this device's model accounts and keys: the provider controller over `user.provider.*` and
 *   the shared provider view. Settings → 本机, the first-use card and the device page all mount this, so desktop
 *   and phone draw the same list; it carries no harness choice.
 * - Reset the account list and its dialogs as soon as the connection changes, before inspection returns.
 * - Both account reads can start the local service. Check Magpie first
 *   and bind a single approval to this read and device, including after a failed read.
 */
import { useState, type ReactNode } from 'react';
import { GatewayConsent, useGatewayConsent } from './GatewayConsent';
import { useProviderKeysController } from '../use-provider-keys-controller';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import { ProviderKeysView, type ProviderKeysViewProps } from './ProviderKeysView';

interface Props {
  readonly api: ProviderAccountsApi;
  readonly setup?: 'api-key' | 'subscription';
}

export function LocalModelAccounts({ api, setup }: Props) {
  return <CheckedProviderAccounts api={api} showTool>{controller =>
    <ProviderKeysView {...controller} setup={setup} />}</CheckedProviderAccounts>;
}

interface ReadProps {
  readonly api: ProviderAccountsApi;
  readonly intent?: ReactNode;
  readonly showTool?: boolean;
  readonly children: (props: ProviderKeysViewProps) => ReactNode;
}

export function CheckedProviderAccounts(props: ReadProps) {
  const [source, setSource] = useState({ api: props.api, revision: 0 });
  if (source.api !== props.api) {
    setSource({ api: props.api, revision: source.revision + 1 });
    return null;
  }
  return <Accounts key={source.revision} {...props} />;
}

function Accounts({ api, intent, showTool, children }: ReadProps) {
  const { check, pending } = useGatewayConsent(api.tools);
  const { model, actions } = useProviderKeysController(api, check);
  if (pending) return <>
    {intent}
    <GatewayConsent pending={pending} showTool={!!showTool} onRecheck={actions.onRefresh} />
  </>;
  return children({ model, actions });
}
