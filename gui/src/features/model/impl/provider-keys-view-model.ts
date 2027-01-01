/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P1 provider intent & login fix, 2026-12-12; P4 catalog & switch, 2026-12-12):
 * - The gateway state keeps a failed read apart from an empty list: only `running` may draw the empty state.
 * - Keep the gateway order when directory metadata is available. Legacy rows sort by provider id.
 * - `catalog` distinguishes legacy/no-read (`undefined`), pending/unavailable (`null`) and verified catalog data;
 *   `switchBusy` guards duplicate switch activations until verified read-back and directory refresh settle.
 * - Target gating uses exact capability booleans from `catalog.capabilities` without inferring ownership.
 * - Dialog models carry no secret. The key and the callback address live only in uncontrolled inputs that the
 *   controller reads and clears; nothing here can hold them.
 * - A verification address is offered as a link only when it is a credential-free https URL; anything else is
 *   dropped. Callback addresses still allow http://localhost and https:// up to 16384 bytes.
 * - AddDialogModel replaces the ambiguous checkbox boolean with `pinned` (existing-row target) and `keyMode`
 *   (`create` vs `append`), so the dialog states what submitting will do without surprise.
 * - `writable` is true only for a running gateway: loading, a failed read, a silent service and a caller who may
 *   not manage providers all draw the add entries disabled (provider-settings.md §3.1; critic-509 M2,
 *   2026-12-09).
 */
import type { UserProviderCatalogResult } from '../../../client/generated/types';
import type { LoginState, ProviderCredential, ProviderEntry } from './provider-accounts-api';

export type GatewayState = 'loading' | 'running' | 'service-error' | 'forbidden' | 'read-failed';

export interface GatewayRecovery {
  readonly title: string;
  readonly hint: string;
  readonly retry: string;
  readonly checkTools?: boolean;
}

export interface CredentialRowModel {
  readonly kind: 'account' | 'key';
  readonly id: string;
  readonly enabled: boolean;
}

export interface ProviderRowModel {
  readonly provider: string;
  readonly detail?: NonNullable<UserProviderCatalogResult['directory']>['providers'][number];
  readonly icon?: string;
  readonly initial: string;
  readonly enabled: boolean;
  readonly accountCount: number;
  readonly keyCount: number;
  readonly summary: string;
  readonly expanded: boolean;
  readonly credentials: readonly CredentialRowModel[];
}

export type AddMethod = 'api-key' | 'subscription';
export type AddKeyMode = 'create' | 'append';

export interface AddDialogModel {
  readonly kind: 'add';
  readonly provider: string;
  readonly method: AddMethod;
  readonly pinned: boolean;
  readonly keyMode: AddKeyMode;
  readonly busy: boolean;
  readonly error: string | null;
  readonly canImportKey: boolean;
  readonly canLogin: boolean;
}

export type LoginPhase = 'starting' | 'stalled' | LoginState;

export interface LoginDialogModel {
  readonly kind: 'login';
  readonly provider: string;
  readonly phase: LoginPhase;
  readonly userCode: string | null;
  readonly verificationUrl: string | null;
  readonly error: string | null;
  readonly cancelRequested: boolean;
  readonly canCallback: boolean;
  readonly callbackBusy: boolean;
  readonly callbackError: string | null;
}

export interface RemoveDialogModel {
  readonly kind: 'remove';
  readonly displayLabel?: string;
  readonly returnOnly?: boolean;
  readonly provider: string;
  readonly credential: ProviderCredential;
  readonly impact: string;
  readonly busy: boolean;
  readonly error: string | null;
}

export type ProviderDialogModel = AddDialogModel | LoginDialogModel | RemoveDialogModel;

export interface ProviderKeysViewModel {
  readonly gateway: GatewayState;
  readonly recovery?: GatewayRecovery;
  readonly refreshing: boolean;
  readonly outcomeUnknown: boolean;
  readonly providers: readonly ProviderRowModel[];
  readonly catalog?: UserProviderCatalogResult | null;
  readonly switchBusy?: boolean;
  readonly dialog: ProviderDialogModel | null;
  readonly canAdd: boolean;
  readonly canImportKey: boolean;
  readonly canLogin: boolean;
  readonly writable: boolean;
  readonly canRemove: boolean;
}

const PROVIDER_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const CALLBACK_LIMIT = 16384;

export function validProviderName(name: string): boolean {
  return PROVIDER_NAME.test(name);
}

export function providerCapability(
  catalog: UserProviderCatalogResult | null | undefined,
  provider: string,
): UserProviderCatalogResult['capabilities'][number] | undefined {
  return catalog?.capabilities.find((item) => item.provider === provider);
}

function httpUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:';
  } catch {
    return false;
  }
}

function httpsVerificationUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && url.hostname.length > 0 && url.username === '' && url.password === '';
  } catch {
    return false;
  }
}

export function validCallbackUrl(value: string): boolean {
  return new TextEncoder().encode(value).length <= CALLBACK_LIMIT && httpUrl(value);
}

/** The verification address when it is a credential-free https URL, otherwise null. */
export function safeVerificationUrl(value: string | null): string | null {
  return value !== null && httpsVerificationUrl(value) ? value : null;
}

export function gatewayFromFailure(code: string): GatewayState {
  if (code === 'SERVICE_UNAVAILABLE') return 'service-error';
  if (code === 'CALLER_NOT_AUTHORIZED' || code === 'LOCAL_OPERATOR_REQUIRED') return 'forbidden';
  return 'read-failed';
}

function credentialsOf(entry: ProviderEntry): CredentialRowModel[] {
  return [
    ...entry.accounts.map((account) => ({ kind: 'account' as const, id: account.accountId, enabled: account.enabled })),
    ...entry.keys.map((key) => ({ kind: 'key' as const, id: key.keyId, enabled: key.enabled })),
  ];
}

export function toProviderRows(
  entries: readonly ProviderEntry[],
  expanded: ReadonlySet<string>,
  directory?: UserProviderCatalogResult['directory'],
): ProviderRowModel[] {
  const details = new Map(directory?.providers.map((row) => [row.provider, row]));
  const ordered = directory ? entries : [...entries].sort((a, b) => (a.provider < b.provider ? -1 : a.provider > b.provider ? 1 : 0));
  return ordered
    .map((entry) => ({
      provider: entry.provider,
      detail: details.get(entry.provider),
      icon: entry.icon,
      initial: entry.provider.charAt(0).toUpperCase(),
      enabled: entry.enabled,
      accountCount: entry.accounts.length,
      keyCount: entry.keys.length,
      summary: `账号登录 ${entry.accounts.length} · Key ${entry.keys.length}`,
      expanded: expanded.has(entry.provider),
      credentials: credentialsOf(entry),
    }));
}

/** What removing one credential does to the Agents that use this provider. */
export function removalImpact(entry: ProviderEntry, target: ProviderCredential): string {
  const others = credentialsOf(entry).filter((item) => !(item.kind === target.kind && item.id === target.id));
  const enabled = others.filter((item) => item.enabled).length;
  if (enabled > 0) return `使用 ${entry.provider} 的 Agent 会改用其余 ${enabled} 个已启用的账号或 Key。`;
  if (target.kind === 'key' && others.length > 0) return '网关会拒绝删除正在使用的最后一把 Key，请先启用另一把。';
  return '删除后 Agent 将不能调用它的模型。';
}
