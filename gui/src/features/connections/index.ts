import './impl/styles/agent-settings.css';

export { PlatformsView } from './impl/views/PlatformsView';
export { usePlatformsController } from './impl/use-platforms-controller';
export type { PlatformsViewModel, PlatformsActions } from './impl/platforms-view-model';
export {
  createPlatformIntegrationsApiFromClient,
  PLATFORM_PROVIDERS,
  type PlatformIntegrationsApi,
  type PlatformIntegration,
  type AdapterAuthorization,
  type AdapterIdentityRow,
  type AdapterOperation,
  type AdapterOperationStatus,
  type AddPlatformInput,
  type RegisterPlatformInput,
  type AdapterRegistration,
} from './platform-integrations-api';
export {
  SECRET_PROVIDER_ENVIRONMENTS,
  secretEntryReference,
  parseSecretEntryReference,
  secretProviderForEnvironments,
} from './impl/secret-entries';
