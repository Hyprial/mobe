import { useState, type ReactNode } from 'react';
import type { UserProviderSetEnabledParams } from '../../../../client/generated/types';
import { ReviewImpact } from './ReviewImpact';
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
  const { read, pending } = useGatewayConsent(api.tools);
  const [disable, setDisable] = useState<{ target: UserProviderSetEnabledParams; displayLabel?: string }>();
  const { model, actions } = useProviderKeysController(api, read);
  if (pending) return <>
    {intent}
    <GatewayConsent pending={pending} showTool={!!showTool} />
  </>;
  const removal = model.dialog?.kind === 'remove' ? model.dialog : null;
  const switchTarget = actions.onSetEnabled;
  const guarded = switchTarget ? {
    ...actions,
    onSetEnabled: (target: UserProviderSetEnabledParams, displayLabel?: string) => {
      if (model.refreshing) return;
      if (target.enabled) switchTarget(target);
      else if (!disable && !removal && !model.switchBusy && !model.outcomeUnknown) setDisable({ target, displayLabel });
    },
  } : actions;
  return <>
    {children({ model: removal ? { ...model, dialog: null } : model, actions: guarded })}
    {removal ? <ReviewImpact api={api}
      target={{
        action: 'logout', provider: removal.provider, scope: removal.credential.kind,
        ...(removal.credential.kind === 'key' ? { keyId: removal.credential.id } : { accountId: removal.credential.id }),
      }}
      displayLabel={removal.displayLabel} returnOnly={removal.returnOnly} refreshing={model.refreshing}
      onCancel={actions.onCloseDialog} busy={removal.busy} error={removal.error}
      onConfirm={version => actions.onConfirmRemove?.(version)}
    /> : disable && <ReviewImpact api={api}
      target={{ action: 'disable', provider: disable.target.provider, scope: disable.target.scope, keyId: disable.target.keyId }}
      displayLabel={disable.displayLabel} refreshing={model.refreshing}
      onCancel={() => setDisable(undefined)}
      onConfirm={impactVersion => {
        setDisable(undefined);
        switchTarget?.({ ...disable.target, impactVersion });
      }}
    />}
  </>;
}
