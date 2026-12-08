/**
 * Decision record (GUI rework F-d1, 2026-12-08): moved here unchanged from the
 * retired shared-credentials adapter in `features/connections`, because the
 * Agent form and credentials tab still type their optional `credentialsApi`
 * prop with it. Only the types moved: the daemon-backed factories and the
 * endpoint validator had no remaining product caller and are deleted. The
 * per-Agent credential views are not part of the new prototype; this module
 * goes with them when that page is rebuilt.
 */
import type { MethodRefusal } from '../../../../client';
import type { AgentSecretProviderTestResult } from '../../../../client/generated/types';
import type { NativeAuthApi } from './native-auth';

export interface SharedGrantRow {
  readonly grantId: string;
  readonly actor: string;
  readonly source: string;
  readonly entryId: string;
  readonly fieldName: string | null;
  readonly environments: readonly string[];
  readonly ownerActor: string | null;
  readonly revision: number;
}

export interface CredentialGrant {
  readonly agent: string;
  readonly agentId: string | null;
  readonly grantId: string;
  readonly provider: string;
  readonly state: string;
}

export type CredentialProtocol = 'openai-completions' | 'anthropic-messages';

export interface CredentialTestRequest {
  readonly provider: string;
  readonly secret: string;
  readonly model: string;
  readonly endpoint?: string;
  readonly protocol?: CredentialProtocol;
}

export interface CredentialEntry {
  readonly keyId: string;
  readonly provider: string;
  readonly endpoint?: string;
  readonly protocol?: CredentialProtocol;
  readonly label: string;
  readonly state: string;
  readonly createdAt: number | null;
  readonly grantsKnown?: boolean;
  readonly lastUsedAt: number | null;
  readonly grants: readonly CredentialGrant[];
}

export type SharedCredentialWrite =
  | { readonly status: 'saved'; readonly message?: string }
  | { readonly status: 'failed'; readonly message: string }
  | { readonly status: 'unknown'; readonly message: string }
  | { readonly status: 'unavailable'; readonly refusal: MethodRefusal };

export type SharedCredentialAction = 'add' | 'replace' | 'delete' | 'revoke';

export interface CredentialProbe {
  readonly kind: 'model' | 'blocked';
  readonly status: number | null;
  readonly ok: boolean | null;
  readonly latencyMs: number;
  readonly simulated?: boolean;
  readonly outcome?: AgentSecretProviderTestResult['outcome'];
}

export interface ConfiguredKeyInput {
  readonly provider: string;
  readonly label: string;
  readonly value: string;
  readonly endpoint: string;
}

export interface SharedCredentialsApi {
  readonly nativeAuth?: NativeAuthApi;
  listKeys(): Promise<readonly CredentialEntry[]>;
  listSecretGrants(): Promise<readonly SharedGrantRow[]>;
  addKey(provider: string, label: string, value: string): Promise<SharedCredentialWrite>;
  configureKey?(input: ConfiguredKeyInput): Promise<SharedCredentialWrite>;
  testKey?(request: CredentialTestRequest): Promise<CredentialProbe>;
  readonly testProviders?: readonly string[];
  refusal?(action: SharedCredentialAction): MethodRefusal | null;
  replaceKey(keyId: string, value: string): Promise<SharedCredentialWrite>;
  deleteKey?(keyId: string): Promise<SharedCredentialWrite>;
  revokeGrant(agent: string, grantId: string): Promise<SharedCredentialWrite>;
}
