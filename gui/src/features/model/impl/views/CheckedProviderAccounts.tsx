import { useState, type ReactNode } from 'react';
import { GatewayConsent, useGatewayConsent } from './GatewayConsent';
import { useProviderKeysController } from '../use-provider-keys-controller';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import type { ProviderKeysViewProps } from './ProviderKeysView';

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
