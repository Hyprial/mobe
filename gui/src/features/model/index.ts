/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P4-plan §2.3):
 * - The model-provider Key page: one port over `user.provider.*`, a controller that turns it into
 *   `{model, actions}`, and a view that takes only those. The route module builds the port in its `createPorts`.
 * - The pure helpers are public so tests and the route can reason about copy and state without the view.
 */
export {
  createProviderAccountsApi,
  ProviderRequestError,
  type ImportKeyInput,
  type LoginFlow,
  type LoginState,
  type ProviderAccountsApi,
  type ProviderAccountsInput,
  type ProviderAction,
  type ProviderCredential,
  type ProviderEntry,
} from './impl/provider-accounts-api';
export { failureCopy, type FailureCopy, type ProviderFailure } from './impl/provider-copy';
export {
  gatewayFromFailure,
  removalImpact,
  toProviderRows,
  validCallbackUrl,
  validProviderName,
  type GatewayState,
  type ProviderKeysViewModel,
  type ProviderRowModel,
} from './impl/provider-keys-view-model';
export {
  useProviderKeysController,
  type ProviderKeysActions,
} from './impl/use-provider-keys-controller';
export { ProviderKeysView, type ProviderKeysViewProps } from './impl/views/ProviderKeysView';
export { CheckedProviderAccounts } from './impl/views/CheckedProviderAccounts';
export { LocalModelAccounts } from './impl/views/LocalModelAccounts';
export { engines } from './impl/views/SetupChoices';
export { EngineSetup } from './impl/views/EngineSetup';
export { INVALID_CATALOG, describeCatalogFailure } from './impl/catalog-failure';
export { GatewayConsent, useGatewayConsent } from './impl/views/GatewayConsent';
export { DeviceTools } from './impl/views/DeviceTools';
export { ProviderIcon } from './impl/views/provider-screen/ProviderDirectoryRow';
