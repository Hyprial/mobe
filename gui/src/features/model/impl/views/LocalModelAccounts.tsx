/**
 * Decision record (本机模型账号, journey M1–M3, #1521, 2026-12-20):
 * - One surface for this device's model accounts and keys: the provider controller over `user.provider.*` and
 *   the shared provider view. Settings → 本机, the first-use card and the device page all mount this, so desktop
 *   and phone draw the same list; it carries no harness choice.
 * - Check the service before reading. Scope the recovery dialog to the current account list and connection.
 */
import { useState } from 'react';
import { Dialog } from '../../../../components/primitives';
import { CheckedProviderAccounts } from './CheckedProviderAccounts';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import { DeviceTools } from './DeviceTools';
import { ProviderKeysView, type ProviderKeysViewProps } from './ProviderKeysView';

interface Props {
  readonly api: ProviderAccountsApi;
  readonly setup?: 'api-key' | 'subscription';
}

export function LocalModelAccounts(props: Props) {
  return <CheckedProviderAccounts api={props.api} showTool>{controller =>
    <AccountList {...props} {...controller} />}</CheckedProviderAccounts>;
}

function AccountList({ api, setup, model, actions }: Props & ProviderKeysViewProps) {
  const [checking, setChecking] = useState<typeof model.recovery>();
  const tools = api.tools && model.recovery?.checkTools ? model.recovery : undefined;
  const close = () => setChecking(undefined);
  return <>
    <ProviderKeysView model={model} actions={actions} setup={setup}
      onOpenTools={tools ? () => setChecking(tools) : undefined} />
    {tools && checking === tools && (
      <Dialog open title="第三方依赖" className="device-tools-dialog" onClose={close}
        actions={[{ label: '返回本机模型账号', onClick: close }]}>
        <DeviceTools api={api} magpieOnly />
      </Dialog>
    )}
  </>;
}
