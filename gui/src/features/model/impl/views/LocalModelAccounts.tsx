/**
 * Decision record (本机模型账号, journey M1–M3, #1521, 2026-12-20):
 * - One surface for this device's model accounts and keys: the provider controller over `user.provider.*` and
 *   the shared provider view. Settings → 本机, the first-use card and the device page all mount this, so desktop
 *   and phone draw the same list; it carries no harness choice.
 * - It reads the list as soon as it is mounted. Callers mount it only when the person opens it.
 */
import { useState } from 'react';
import { Dialog } from '../../../../components/primitives';
import { useProviderKeysController } from '../use-provider-keys-controller';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import { DeviceTools } from './DeviceTools';
import { ProviderKeysView } from './ProviderKeysView';

export function LocalModelAccounts({ api, setup }: {
  readonly api: ProviderAccountsApi;
  readonly setup?: 'api-key' | 'subscription';
}) {
  const { model, actions } = useProviderKeysController(api);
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
