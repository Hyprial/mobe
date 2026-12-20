/**
 * Decision record (本机模型账号, journey M1–M3, #1521, 2026-12-20):
 * - One surface for this device's model accounts and keys: the provider controller over `user.provider.*` and
 *   the shared provider view. Settings → 本机, the first-use card and the device page all mount this, so desktop
 *   and phone draw the same list; it carries no harness choice.
 * - It reads the list as soon as it is mounted. Callers mount it only when the person opens it.
 */
import { useProviderKeysController } from '../use-provider-keys-controller';
import type { ProviderAccountsApi } from '../provider-accounts-api';
import { ProviderKeysView } from './ProviderKeysView';

export function LocalModelAccounts({ api, setup }: {
  readonly api: ProviderAccountsApi;
  readonly setup?: 'api-key' | 'subscription';
}) {
  const { model, actions } = useProviderKeysController(api);
  return <ProviderKeysView model={model} actions={actions} setup={setup} />;
}
