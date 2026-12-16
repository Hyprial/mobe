import type { DeviceApisInput } from '../api/device-apis';

export interface ShareSelection {
  org: string;
  device: string;
  expiresAtMs: number | null;
}

export interface GrantRow {
  org: string;
  grantId: string;
  grantor: string;
  effective: boolean;
  expiresAtMs: number | null;
  recipient: '@members' | { owner: string; deviceId: string } | null;
  service: { name: string | null; port: number; kind?: string; protocol: string } | null;
}

export interface ReceivedRow extends GrantRow {
  serviceName: string | null;
  connected: boolean;
}

export interface ServiceModel {
  gateway?: { ready: boolean; port: number | null; exposurePort: number | null };
  exposures?: readonly { port: number; kind?: string }[];
  granted?: readonly GrantRow[];
  received?: readonly ReceivedRow[];
  mappings?: readonly { name: string; state: string; localPort: number | null; errorCode: string | null }[];
  loading?: boolean;
  busy?: boolean;
  partial?: boolean;
  error?: string;
  notice?: string;
}

export interface ServiceActions {
  onRefresh?: () => void;
  onShareGateway?: (selection: ShareSelection) => Promise<boolean>;
  onSharePort?: (port: number, selection: ShareSelection) => Promise<boolean>;
  onRevoke?: (org: string, grantId: string) => Promise<boolean>;
  onConnect?: (name: string) => void;
  onDisconnect?: (name: string) => Promise<boolean>;
  onGuide?: (name: string) => void;
}

export interface ServicesController {
  model?: ServiceModel;
  actions?: ServiceActions;
}

export function useServicesController(_input: DeviceApisInput, _currentOrgId: string | null): ServicesController {
  return {};
}
